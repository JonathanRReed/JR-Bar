"""Whether one quota reading may be acted on, for the keep-awake quota hold."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final

from .capacity_types import (
    CapacityAccountBinding,
    CapacityEvidenceClass,
    ExecutionContext,
    LaneApplicability,
    ObservationState,
    QuotaEffect,
    QuotaLaneObservation,
    ResetState,
    SourceHealthKind,
)

MAX_CAPACITY_BINDING_AGE_SECONDS: Final = 900.0

_FRESH_STATES = {
    ObservationState.OBSERVED,
    ObservationState.OBSERVED_ZERO,
}
# The two states that mean "old but real".
FALLBACK_OBSERVATION_STATES: Final = frozenset(
    {
        ObservationState.STALE,
        ObservationState.LAST_KNOWN_GOOD,
    }
)
_DIRECT_HEALTH_KINDS = {
    SourceHealthKind.HEALTHY,
    SourceHealthKind.REFRESHING,
    SourceHealthKind.COOLDOWN,
}
# Health kinds that mean the source could not be read at all. STALE is
# deliberately not one of them: it is the honest "old but real" state, and a
# reading that is merely old is still a reading. These are the states where
# there IS no current reading, and a retained last-known-good is a memory
# rather than an observation.
_UNREACHABLE_HEALTH_KINDS = {
    SourceHealthKind.SIGN_IN_REQUIRED,
    SourceHealthKind.ACCESS_DENIED,
    SourceHealthKind.TIMED_OUT,
    SourceHealthKind.UNSUPPORTED,
    SourceHealthKind.PARTIAL,
    SourceHealthKind.FAILED,
}


@dataclass(frozen=True, slots=True)
class LaneAuthority:
    """One canonical lane plus its context-specific authority decision.

    ``bindable`` is permission to act on a reading. It requires a live source
    and a reset we can still believe.
    """

    lane: QuotaLaneObservation
    applicability: LaneApplicability
    bindable: bool
    reset_credible: bool
    freshness: ObservationState
    refusal_code: str | None


def _validated_now(now: float) -> float:
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise ValueError("now must be a finite nonnegative timestamp")
    value = float(now)
    if not math.isfinite(value) or value < 0.0:
        raise ValueError("now must be a finite nonnegative timestamp")
    return value


def _source_in_context(lane: QuotaLaneObservation, context: ExecutionContext) -> bool:
    source = lane.key.source
    # The WHOLE identity when the context knows it. A SourceKey has four
    # components and only two were compared, so a lane could name an adapter
    # or a capability this build never registered -- claude/transcripts/oauth
    # and claude/quota/oauth were one source to the authority layer -- and
    # still be authorised for display.
    if context.source_keys:
        return source in context.source_keys
    # A context that genuinely only knows pairs still gets one exact pair,
    # never two independent memberships. The independent form accepted every
    # provider crossed with every source instance, so adding a second
    # registered source silently widened what every OTHER provider could
    # speak for.
    return (source.provider_id, source.source_instance_id) in context.source_scopes


def _applicability_decision(
    lane: QuotaLaneObservation,
    context: ExecutionContext,
) -> tuple[LaneApplicability, str | None]:
    if not _source_in_context(lane, context):
        return LaneApplicability.INAPPLICABLE, "source_out_of_context"

    effect = lane.key.effect
    if effect is QuotaEffect.ALL_WORKLOADS:
        return LaneApplicability.APPLICABLE, None
    if effect is QuotaEffect.UNKNOWN:
        return LaneApplicability.INAPPLICABLE, "unknown_effect"
    if effect is QuotaEffect.MODEL:
        if context.selected_model is None:
            return LaneApplicability.AMBIGUOUS, "model_unknown"
        if context.selected_model != lane.key.model:
            return LaneApplicability.INAPPLICABLE, "model_mismatch"
        return LaneApplicability.APPLICABLE, None
    if effect is QuotaEffect.FEATURE:
        if context.selected_feature is None:
            return LaneApplicability.AMBIGUOUS, "feature_unknown"
        if context.selected_feature != lane.key.opaque_scope:
            return LaneApplicability.INAPPLICABLE, "feature_mismatch"
        return LaneApplicability.APPLICABLE, None
    return LaneApplicability.INAPPLICABLE, "unknown_effect"


def _effective_freshness(lane: QuotaLaneObservation) -> ObservationState:
    state = lane.value.state
    health = lane.source_health
    if state in FALLBACK_OBSERVATION_STATES:
        return state
    if health.kind is SourceHealthKind.STALE:
        return ObservationState.STALE
    if health.kind not in _DIRECT_HEALTH_KINDS and health.has_last_known_good:
        return ObservationState.LAST_KNOWN_GOOD
    return state


def _freshness_refusal(lane: QuotaLaneObservation) -> str | None:
    """Refuse BINDING on evidence a dead source can no longer stand behind.

    `_value_refusal` forgives an unreachable source that still holds a
    last-known-good reading. That made the lane BINDABLE too, so a source that
    had answered FAILED or ACCESS_DENIED still spoke with the authority of a
    live one. The forgiveness stops here.
    """
    kind = lane.source_health.kind
    if kind in _UNREACHABLE_HEALTH_KINDS:
        return f"source_{kind.value}"
    return None


def _value_refusal(lane: QuotaLaneObservation) -> str | None:
    state = lane.value.state
    if state is ObservationState.NULL:
        return "usage_missing"
    if state is ObservationState.UNAVAILABLE:
        return "usage_unavailable"
    if state is ObservationState.PARTIAL or lane.source_health.kind is SourceHealthKind.PARTIAL:
        return "usage_partial"
    if state not in _FRESH_STATES | FALLBACK_OBSERVATION_STATES:
        return "usage_invalid"
    if lane.value.remaining is None:
        return "usage_missing"

    health = lane.source_health
    if health.kind in _DIRECT_HEALTH_KINDS or health.kind is SourceHealthKind.STALE:
        return None
    if health.has_last_known_good:
        return None
    return f"source_{health.kind.value}"


def _binding_refusal(
    lane: QuotaLaneObservation,
    binding: CapacityAccountBinding | None,
    *,
    required: bool,
    now: float,
) -> str | None:
    if binding is None:
        return "account_binding_required" if required else None
    if binding.source != lane.key.source or binding.provider_id != lane.key.source.provider_id:
        return "source_binding_mismatch"
    if binding.pool_id != lane.key.pool:
        return "pool_binding_mismatch"
    if lane.account_discriminator != binding.opaque_account_id:
        return "account_binding_mismatch"
    if lane.auth_mode != binding.auth_mode:
        return "auth_mode_binding_mismatch"
    if binding.observed_at > now:
        return "binding_clock_uncertain"
    if now - binding.observed_at > MAX_CAPACITY_BINDING_AGE_SECONDS:
        return "binding_stale"
    if binding.evidence_class in {
        CapacityEvidenceClass.UI_LINK_ONLY,
        CapacityEvidenceClass.UNSUPPORTED,
    }:
        return "capacity_not_observable"
    return None


def evaluate_lane_authority(
    lane: QuotaLaneObservation,
    context: ExecutionContext,
    now: float,
    *,
    binding: CapacityAccountBinding | None = None,
    allow_unbound_legacy: bool = False,
) -> LaneAuthority:
    """Evaluate whether one already-normalized lane may bind."""
    reference = _validated_now(now)
    applicability, refusal = _applicability_decision(lane, context)
    reset = lane.reset
    reset_credible = bool(
        reset.state is ResetState.FUTURE
        and reset.reset_epoch is not None
        and reset.reset_epoch > reference
    )

    if refusal is None:
        # `reset_credible` was computed and then never consulted, which is how
        # a window with no reset at all -- and a source that had already
        # FAILED -- stayed bindable.
        refusal = (
            _binding_refusal(
                lane,
                binding,
                required=not allow_unbound_legacy,
                now=reference,
            )
            or _value_refusal(lane)
            or _freshness_refusal(lane)
            or (None if reset_credible else "reset_not_credible")
        )
    return LaneAuthority(
        lane=lane,
        applicability=applicability,
        bindable=applicability is LaneApplicability.APPLICABLE and refusal is None,
        reset_credible=reset_credible,
        freshness=_effective_freshness(lane),
        refusal_code=refusal,
    )


__all__ = [
    "FALLBACK_OBSERVATION_STATES",
    "MAX_CAPACITY_BINDING_AGE_SECONDS",
    "LaneAuthority",
    "evaluate_lane_authority",
]
