from __future__ import annotations

from dataclasses import replace

import pytest

from jrbar.capacity_authority import (
    MAX_CAPACITY_BINDING_AGE_SECONDS,
    evaluate_lane_authority,
)
from jrbar.capacity_types import (
    CapacityAccountBinding,
    CapacityEvidenceClass,
    CapacitySnapshot,
    CapacityValidationError,
    CapacitySourceHealth,
    CapacityUnit,
    CapacityValue,
    ExecutionContext,
    LaneApplicability,
    ObservationState,
    QuotaEffect,
    QuotaHorizon,
    QuotaLaneKey,
    QuotaLaneObservation,
    ResetFact,
    ResetState,
    SourceHealthKind,
    SourceKey,
)

NOW = 1_000.0


def _source(
    provider_id: str = "codex", source_instance_id: str = "local:primary"
) -> SourceKey:
    return SourceKey(
        provider_id,
        "quota",
        source_instance_id,
        "capacity.v1",
    )


def _health(
    source: SourceKey,
    *,
    kind: SourceHealthKind = SourceHealthKind.HEALTHY,
    has_last_known_good: bool = False,
) -> CapacitySourceHealth:
    return CapacitySourceHealth(
        source=source,
        kind=kind,
        observed_at=NOW,
        last_attempt_at=NOW,
        retry_at=None,
        reason_code=None,
        has_last_known_good=has_last_known_good,
    )


def _lane(
    *,
    provider_id: str = "codex",
    source_instance_id: str = "local:primary",
    opaque_scope: str = "all",
    pool: str = "general",
    model: str | None = None,
    window: str = "session",
    effect: QuotaEffect = QuotaEffect.ALL_WORKLOADS,
    horizon: QuotaHorizon = QuotaHorizon.SHORT,
    remaining: float | None = 50.0,
    state: ObservationState = ObservationState.OBSERVED,
    reset_epoch: float | None = 2_000.0,
    reset_state: ResetState = ResetState.FUTURE,
    health_kind: SourceHealthKind = SourceHealthKind.HEALTHY,
) -> QuotaLaneObservation:
    source = _source(provider_id, source_instance_id)
    return QuotaLaneObservation(
        key=QuotaLaneKey(
            source=source,
            opaque_scope=opaque_scope,
            pool=pool,
            model=model,
            window=window,
            effect=effect,
        ),
        semantic_name="Session window" if horizon is QuotaHorizon.SHORT else "Weekly window",
        horizon=horizon,
        value=CapacityValue(CapacityUnit.PERCENT_REMAINING, remaining, state),
        reset=ResetFact(reset_state, reset_epoch, 300.0, NOW),
        observed_at=NOW,
        source_health=_health(
            source,
            kind=health_kind,
            has_last_known_good=state
            in {ObservationState.STALE, ObservationState.LAST_KNOWN_GOOD},
        ),
        account_discriminator=None,
    )


def _snapshot(*lanes: QuotaLaneObservation) -> CapacitySnapshot:
    health_by_source = {lane.source_health.source: lane.source_health for lane in lanes}
    return CapacitySnapshot(NOW, tuple(lanes), tuple(health_by_source.values()))


def _context(
    *,
    providers: tuple[str, ...] = ("codex",),
    instances: tuple[str, ...] = ("local:primary",),
    model: str | None = "gpt-5",
    feature: str | None = None,
    scopes: tuple[tuple[str, str], ...] = (),
) -> ExecutionContext:
    return ExecutionContext(providers, instances, model, feature, scopes)


def _binding(*, pool: str = "general", account: str = "acct:primary") -> CapacityAccountBinding:
    return CapacityAccountBinding(
        source=_source(),
        provider_id="codex",
        auth_mode="chatgpt-plan",
        opaque_account_id=account,
        pool_id=pool,
        evidence_class=CapacityEvidenceClass.OFFICIAL_LOCAL,
        observed_at=NOW,
    )


def test_authority_refuses_a_bound_lane_when_its_account_or_pool_differs__and_1_more() -> None:
    # --- scenario: authority_refuses_a_bound_lane_when_its_account_or_pool_differs
    """Ignoring account or pool binding would release an unrelated account's quota."""
    lane = replace(_lane(), account_discriminator="acct:other")

    authority = evaluate_lane_authority(lane, _context(), NOW, binding=_binding())

    assert authority.bindable is False
    assert authority.refusal_code == "account_binding_mismatch"

    wrong_pool = evaluate_lane_authority(
        _lane(pool="api-org"), _context(), NOW, binding=_binding()
    )
    assert wrong_pool.bindable is False
    assert wrong_pool.refusal_code == "pool_binding_mismatch"

    # --- scenario: authority_never_releases_a_non_observable_bound_source
    """Treating a setup link as a measured source would fabricate capacity authority."""
    for evidence_class in (CapacityEvidenceClass.UI_LINK_ONLY, CapacityEvidenceClass.UNSUPPORTED):
        lane = replace(
            _lane(), account_discriminator="acct:primary", auth_mode="chatgpt-plan"
        )
        binding = replace(_binding(), evidence_class=evidence_class)

        authority = evaluate_lane_authority(lane, _context(), NOW, binding=binding)

        assert authority.bindable is False
        assert authority.refusal_code == "capacity_not_observable"


def test_authority_requires_exact_auth_mode_and_fresh_binding_time__and_2_more() -> None:
    # --- scenario: authority_requires_exact_auth_mode_and_fresh_binding_time
    """Ignoring auth or stale binding time could release capacity from another plan."""
    lane = replace(_lane(), account_discriminator="acct:primary", auth_mode="api-organization")
    wrong_auth = evaluate_lane_authority(lane, _context(), NOW, binding=_binding())
    exact_boundary = evaluate_lane_authority(
        replace(lane, auth_mode="chatgpt-plan"),
        _context(),
        NOW,
        binding=replace(_binding(), observed_at=NOW - MAX_CAPACITY_BINDING_AGE_SECONDS),
    )
    stale = evaluate_lane_authority(
        replace(lane, auth_mode="chatgpt-plan"),
        _context(),
        NOW,
        binding=replace(_binding(), observed_at=NOW - MAX_CAPACITY_BINDING_AGE_SECONDS - 1.0),
    )
    future = evaluate_lane_authority(
        replace(lane, auth_mode="chatgpt-plan"),
        _context(),
        NOW,
        binding=replace(_binding(), observed_at=NOW + 1.0),
    )

    assert wrong_auth.refusal_code == "auth_mode_binding_mismatch"
    assert exact_boundary.bindable is True
    assert stale.refusal_code == "binding_stale"
    assert future.refusal_code == "binding_clock_uncertain"

    # --- scenario: an_unbound_lane_needs_the_explicit_legacy_opt_in
    """An omitted bindings argument must not silently become capacity authority."""
    unbound = evaluate_lane_authority(_lane(), _context(), NOW)
    legacy = evaluate_lane_authority(_lane(), _context(), NOW, allow_unbound_legacy=True)

    assert unbound.bindable is False
    assert unbound.refusal_code == "account_binding_required"
    assert legacy.bindable is True

    # --- scenario: observed_zero_binds_but_missing_capacity_does_not
    for lane, expected_bindable, expected_reason in [
        (
            _lane(remaining=0.0, state=ObservationState.OBSERVED_ZERO),
            True,
            None,
        ),
        (
            _lane(remaining=None, state=ObservationState.NULL),
            False,
            "usage_missing",
        ),
        (
            _lane(remaining=None, state=ObservationState.UNAVAILABLE),
            False,
            "usage_unavailable",
        ),
    ]:
        authority = evaluate_lane_authority(lane, _context(), NOW, allow_unbound_legacy=True)

        assert authority.bindable is expected_bindable
        assert authority.refusal_code == expected_reason


def test_model_lane_requires_an_exact_selected_model__and_1_more() -> None:
    # --- scenario: model_lane_requires_an_exact_selected_model
    for selected_model, expected, reason in [
        (None, LaneApplicability.AMBIGUOUS, "model_unknown"),
        ("gpt-4.1", LaneApplicability.INAPPLICABLE, "model_mismatch"),
        ("gpt-5", LaneApplicability.APPLICABLE, None),
    ]:
        lane = _lane(
            opaque_scope="model:gpt-5",
            model="gpt-5",
            effect=QuotaEffect.MODEL,
        )
        context = _context(model=selected_model)

        authority = evaluate_lane_authority(lane, context, NOW, allow_unbound_legacy=True)
        assert authority.applicability is expected
        assert authority.bindable is (expected is LaneApplicability.APPLICABLE)
        assert authority.refusal_code == reason

    # --- scenario: feature_lane_matches_the_canonical_opaque_scope
    for selected_feature, expected, reason in [
        (None, LaneApplicability.AMBIGUOUS, "feature_unknown"),
        ("routines", LaneApplicability.INAPPLICABLE, "feature_mismatch"),
        ("fable", LaneApplicability.APPLICABLE, None),
    ]:
        lane = _lane(opaque_scope="fable", effect=QuotaEffect.FEATURE)
        context = _context(feature=selected_feature)

        authority = evaluate_lane_authority(lane, context, NOW, allow_unbound_legacy=True)
        assert authority.applicability is expected
        assert authority.refusal_code == reason


def test_all_workloads_lane_binds_only_for_its_execution_source() -> None:
    # --- scenario: all_workloads_lane_binds_only_for_its_execution_source
    lane = _lane()

    matching = evaluate_lane_authority(lane, _context(), NOW, allow_unbound_legacy=True)
    wrong_provider = evaluate_lane_authority(
        lane,
        _context(providers=("claude",)),
        NOW,
        allow_unbound_legacy=True,
    )
    wrong_instance = evaluate_lane_authority(
        lane,
        _context(instances=("remote:other",)),
        NOW,
        allow_unbound_legacy=True,
    )

    assert matching.bindable is True
    assert wrong_provider.refusal_code == "source_out_of_context"
    assert wrong_instance.refusal_code == "source_out_of_context"


def test_partial_quota_evidence_never_binds__and_2_more() -> None:
    # --- scenario: partial_quota_evidence_never_binds
    partial = _lane(
        remaining=20.0,
        state=ObservationState.PARTIAL,
        health_kind=SourceHealthKind.PARTIAL,
    )

    authority = evaluate_lane_authority(partial, _context(), NOW, allow_unbound_legacy=True)

    assert authority.bindable is False
    assert authority.refusal_code == "usage_partial"

    # --- scenario: failed_source_with_last_known_good_never_binds
    """A dead source's last good reading is not authority.

    `_value_refusal` forgives an unhealthy source that still holds a
    last-known-good number. That used to make the lane BINDABLE too, so a
    FAILED source could have acted on evidence it could no longer confirm.
    """
    lane = _lane(remaining=12.0, health_kind=SourceHealthKind.FAILED)
    lane = replace(
        lane,
        source_health=replace(lane.source_health, has_last_known_good=True),
    )

    authority = evaluate_lane_authority(lane, _context(), NOW, allow_unbound_legacy=True)

    assert authority.freshness is ObservationState.LAST_KNOWN_GOOD
    assert authority.bindable is False
    assert authority.refusal_code == "source_failed"

    # --- scenario: reset_credibility_uses_the_injected_clock
    """A reset we cannot believe blocks binding.

    `reset_credible` was computed and then never consulted by `bindable`, so a
    window with no reset at all -- and one whose boundary had already passed
    -- bound exactly like a live one. Both are refused now.
    """
    future = _lane(reset_epoch=1_100.0)
    unknown = replace(
        _lane(window="unknown-reset"),
        reset=ResetFact(ResetState.UNKNOWN, None, 300.0, NOW),
    )

    credible = evaluate_lane_authority(
        future, _context(), 1_050.0, allow_unbound_legacy=True
    )
    assert credible.reset_credible is True
    assert credible.bindable is True

    expired = evaluate_lane_authority(future, _context(), 1_100.0, allow_unbound_legacy=True)
    assert expired.reset_credible is False
    assert expired.bindable is False
    assert expired.refusal_code == "reset_not_credible"

    reset_less = evaluate_lane_authority(
        unknown, _context(), NOW, allow_unbound_legacy=True
    )
    assert reset_less.bindable is False
    assert reset_less.refusal_code == "reset_not_credible"


def test_a_dead_source_never_binds_even_with_a_perfectly_credible_reset__and_2_more() -> None:
    # --- scenario: a_dead_source_never_binds_even_with_a_perfectly_credible_reset
    """Isolate staleness: nothing else about this lane is refusable.

    The value is observed, the reset is in the future, the account binding is
    waived. The ONLY thing wrong is that the source answered FAILED and is
    speaking from a retained reading -- and that alone has to be enough.
    """
    lane = _lane(remaining=12.0, reset_epoch=2_000.0, health_kind=SourceHealthKind.FAILED)
    lane = replace(
        lane,
        source_health=replace(lane.source_health, has_last_known_good=True),
    )

    authority = evaluate_lane_authority(lane, _context(), NOW, allow_unbound_legacy=True)

    assert authority.reset_credible is True
    assert authority.bindable is False
    assert authority.refusal_code == "source_failed"

    # --- scenario: two_registered_sources_do_not_authorise_their_cross_product
    """Registering a second source must not widen what the first speaks for.

    `provider_ids` and `source_instances` were two independent membership
    tests, so a context built from codex/local plus claude/remote:primary also
    accepted codex/remote:primary and claude/local -- pairs no build has ever
    registered, arriving with full APPLICABLE authority.
    """
    context = _context(
        providers=("codex", "claude"),
        instances=("local:primary", "remote:primary"),
        model=None,
        scopes=(("codex", "local:primary"), ("claude", "remote:primary")),
    )
    registered = (
        _lane(provider_id="codex", source_instance_id="local:primary"),
        _lane(provider_id="claude", source_instance_id="remote:primary"),
    )
    # The two pairs the cross product invented.
    crossed = (
        _lane(provider_id="codex", source_instance_id="remote:primary"),
        _lane(provider_id="claude", source_instance_id="local:primary"),
    )

    for lane in registered:
        authority = evaluate_lane_authority(lane, context, NOW, allow_unbound_legacy=True)
        assert authority.applicability is LaneApplicability.APPLICABLE
    for lane in crossed:
        authority = evaluate_lane_authority(lane, context, NOW, allow_unbound_legacy=True)
        assert authority.applicability is LaneApplicability.INAPPLICABLE
        assert authority.refusal_code == "source_out_of_context"

    # --- scenario: a_context_naming_several_providers_and_instances_must_say_which_pairs
    """The flat form cannot express two sources, so it must not pretend to."""
    with pytest.raises(CapacityValidationError, match="ambiguous execution context"):
        ExecutionContext(
            ("codex", "claude"),
            ("local:primary", "remote:primary"),
            None,
            None,
        )

    # One dimension with a single member is not a cross product, so the pairs
    # are derived rather than demanded -- every single-source caller is
    # unaffected.
    assert ExecutionContext(("codex",), ("local:primary",), None, None).source_scopes == (
        ("codex", "local:primary"),
    )
    # And a declared pair has to be one the context actually names.
    with pytest.raises(CapacityValidationError, match="invalid execution context"):
        ExecutionContext(
            ("codex",),
            ("local:primary",),
            None,
            None,
            (("claude", "local:primary"),),
        )
