"""One account rule for every provider (``same_account``).

Threshold crossings never compared accounts, so switching from an account
at 80% left to one at 10% fired a low-quota alert. The reset detector, the
edge baseline, the reset-candidate judge, the last good reading and restored
state each named a different subset of providers (Claude and Grok here,
Claude, Grok and Factory there). These tests run over the provider registry
itself, so a provider added later is held to the same rule.

All readings are synthetic: made-up discriminators, ``example.invalid``
labels, temporary homes, fixed clocks.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from jrbar.provider_usage_platform import (
    ProviderSourceState,
    ProviderUsageSnapshot,
    UsageLane,
    provider_descriptor,
    provider_descriptors,
    same_account,
)
from jrbar.provider_usage_qol import (
    ResetCandidate,
    confirm_reset_events,
    detect_reset_events,
    merged_edge_baseline,
    threshold_crossings,
)
from jrbar.provider_usage_runtime import ProviderUsageService, ProviderUsageState
from jrbar.provider_usage_settings import default_provider_usage_settings

NOW = 1_780_000_000.0
WEEK = 7 * 86_400.0
PROVIDERS = [descriptor.provider_id for descriptor in provider_descriptors()]
NAMING = [p for p in PROVIDERS if provider_descriptor(p).names_account]


def _lane(provider_id: str, remaining: float, reset_at: float) -> UsageLane:
    return UsageLane(provider_id, "five-hour", "5-hour", remaining, reset_at, "all", None, None,
                     True, "synthetic-source", 300)


def _reading(provider_id: str, remaining: float, *, account: str | None, label: str | None,
             at: float = NOW, reset_at: float = NOW + 3600.0,
             state: ProviderSourceState = ProviderSourceState.READY) -> ProviderUsageSnapshot:
    failed = state not in {ProviderSourceState.READY, ProviderSourceState.STALE}
    return ProviderUsageSnapshot(
        provider_id=provider_id, account_label=label, account_discriminator=account,
        observed_at=at, state=state,
        reason_code="rate_limited" if failed else None,
        action_label="Retry" if failed else None,
        lanes=() if failed else (_lane(provider_id, remaining, reset_at),),
        input_tokens=0, cached_input_tokens=0, output_tokens=0, model_count=0,
        estimated_cost_usd=None, cache_savings_usd=None, credits_remaining=None, incident=None,
    )


def _accounts(provider_id: str) -> tuple[dict, dict]:
    """Two accounts as this provider names them: a private discriminator
    for one that always names its account, else what it shows (an email)."""
    if provider_id in NAMING:
        return ({"account": "synthetic-account-a", "label": None},
                {"account": "synthetic-account-b", "label": None})
    return ({"account": None, "label": "a@example.invalid"},
            {"account": None, "label": "b@example.invalid"})


# -- threshold crossings ------------------------------------------------------


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_switching_accounts_fires_no_low_quota_alert(provider_id: str) -> None:
    first, second = _accounts(provider_id)
    before = _reading(provider_id, 80.0, **first)
    after = _reading(provider_id, 10.0, **second, at=NOW + 60.0)
    assert threshold_crossings((before,), (after,), {provider_id: 20.0}) == ()


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_switching_discriminators_fires_no_low_quota_alert(provider_id: str) -> None:
    before = _reading(provider_id, 80.0, account="synthetic-account-a", label="same@example.invalid")
    after = _reading(provider_id, 10.0, account="synthetic-account-b", label="same@example.invalid",
                     at=NOW + 60.0)
    assert threshold_crossings((before,), (after,), {provider_id: 20.0}) == ()


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_the_same_account_still_crosses(provider_id: str) -> None:
    first, _second = _accounts(provider_id)
    before = _reading(provider_id, 80.0, **first)
    after = _reading(provider_id, 10.0, **first, at=NOW + 60.0)
    assert len(threshold_crossings((before,), (after,), {provider_id: 20.0})) == 1


@pytest.mark.parametrize("provider_id", NAMING)
def test_an_unnamed_reading_of_a_naming_provider_proves_nothing(provider_id: str) -> None:
    before = _reading(provider_id, 80.0, account=None, label=None)
    after = _reading(provider_id, 10.0, account=None, label=None, at=NOW + 60.0)
    assert not same_account(before, after)
    assert threshold_crossings((before,), (after,), {provider_id: 20.0}) == ()
    refill_before = _reading(provider_id, 10.0, account=None, label=None, reset_at=NOW + 100.0)
    refill_after = _reading(provider_id, 100.0, account=None, label=None, at=NOW + 200.0,
                            reset_at=NOW + WEEK)
    assert detect_reset_events((refill_before,), (refill_after,), seen_event_ids=frozenset()) == ()


def test_factory_names_its_account_by_descriptor_not_by_a_list() -> None:
    assert provider_descriptor("factory").names_account is True


# -- reset detection and confirmation -------------------------------------------


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_a_refill_across_an_account_switch_is_no_reset(provider_id: str) -> None:
    first, second = _accounts(provider_id)
    before = _reading(provider_id, 10.0, **first, reset_at=NOW + 100.0)
    after = _reading(provider_id, 100.0, **second, at=NOW + 200.0, reset_at=NOW + WEEK)
    assert detect_reset_events((before,), (after,), seen_event_ids=frozenset()) == ()


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_a_waiting_reset_is_dropped_when_the_account_changes(provider_id: str) -> None:
    first, second = _accounts(provider_id)
    candidate = ResetCandidate(
        "synthetic-event", provider_id, "default", "five-hour", "5-hour reset",
        NOW, NOW + WEEK, 100.0, 10.0, NOW, "jump", first["account"], "synthetic-source",
        first["label"],
    )
    switched = _reading(provider_id, 100.0, **second, at=NOW + 120.0, reset_at=NOW + WEEK)
    result = confirm_reset_events((), (switched,), candidates=(candidate,))
    assert result.events == () and result.candidates == ()


# -- the edge baseline ----------------------------------------------------------


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_a_degraded_read_keeps_the_baseline_unless_it_names_another_account(provider_id: str) -> None:
    first, second = _accounts(provider_id)
    good = _reading(provider_id, 40.0, **first)
    anonymous = _reading(provider_id, 0.0, account=None, label=None, at=NOW + 60.0,
                         state=ProviderSourceState.UNAVAILABLE)
    other = _reading(provider_id, 0.0, **second, at=NOW + 60.0, state=ProviderSourceState.UNAVAILABLE)
    held = merged_edge_baseline(ProviderUsageState((good,), None, None, False),
                                ProviderUsageState((anonymous,), None, None, False))
    assert held.snapshots == (good,)
    ended = merged_edge_baseline(ProviderUsageState((good,), None, None, False),
                                 ProviderUsageState((other,), None, None, False))
    assert ended.snapshots == (other,)


# -- the runtime: the last good reading and restored state ------------------------


def _shown(state: ProviderUsageState, provider_id: str) -> ProviderUsageSnapshot | None:
    return next((item for item in state.snapshots if item.provider_id == provider_id), None)


def _settings(provider_id: str):
    settings = default_provider_usage_settings()
    return settings.with_enabled(provider_id, True)


def _service(tmp_path, provider_id: str, script: list[ProviderUsageSnapshot], *,
             restored: ProviderUsageState | None = None) -> ProviderUsageService:
    answers = iter(script)
    settings = _settings(provider_id)
    return ProviderUsageService(
        settings_loader=lambda: settings,
        collectors={provider_id: lambda *_args: next(answers)},
        credentials=object(), home=tmp_path, clock=lambda: NOW + 500.0,
        state_loader=None if restored is None else (lambda: restored),
        incident_lookup=lambda *_args: None,
    )


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_a_failure_for_another_account_never_shows_the_old_numbers(tmp_path, provider_id: str) -> None:
    first, second = _accounts(provider_id)
    good = _reading(provider_id, 63.0, **first)
    failed = _reading(provider_id, 0.0, **second, at=NOW + 400.0, state=ProviderSourceState.RATE_LIMITED)
    service = _service(tmp_path, provider_id, [good, failed])
    try:
        service.refresh_now(force=True)
        shown = service.refresh_now(force=True).by_provider(provider_id)
        assert shown.state is ProviderSourceState.RATE_LIMITED
        assert shown.lanes == ()
    finally:
        service.close()


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_a_failure_for_the_same_account_keeps_its_last_good_reading(tmp_path, provider_id: str) -> None:
    first, _second = _accounts(provider_id)
    good = _reading(provider_id, 63.0, **first)
    failed = _reading(provider_id, 0.0, account=first["account"], label=None, at=NOW + 400.0,
                      state=ProviderSourceState.RATE_LIMITED)
    service = _service(tmp_path, provider_id, [good, failed])
    try:
        service.refresh_now(force=True)
        shown = service.refresh_now(force=True).by_provider(provider_id)
        assert shown.state is ProviderSourceState.STALE
        assert shown.lanes[0].remaining_percent == 63.0
    finally:
        service.close()


@pytest.mark.parametrize("provider_id", [p for p in NAMING if p not in {"claude", "grok"}])
def test_a_saved_reading_that_cannot_be_proved_waits_for_its_account(tmp_path, provider_id: str) -> None:
    """Factory, Kimi, Kilo and Kiro name their account only on a live read, so
    a saved reading is not shown at launch; it is kept for that account."""
    saved = _reading(provider_id, 37.0, account="synthetic-account-a", label=None, at=NOW - 600.0)
    restored = ProviderUsageState((saved,), NOW - 600.0, NOW, False)
    same = _reading(provider_id, 0.0, account="synthetic-account-a", label=None, at=NOW + 400.0,
                    state=ProviderSourceState.RATE_LIMITED)
    other = _reading(provider_id, 0.0, account="synthetic-account-b", label=None, at=NOW + 400.0,
                     state=ProviderSourceState.RATE_LIMITED)
    for answer, carried in ((same, True), (other, False)):
        service = _service(tmp_path, provider_id, [answer], restored=restored)
        try:
            assert _shown(service.snapshot(), provider_id) is None
            shown = service.refresh_now(force=True).by_provider(provider_id)
            assert bool(shown.lanes) is carried
        finally:
            service.close()


# -- Codex now names its account --------------------------------------------------


def _codex_auth(home, account_id: str) -> None:
    folder = home / ".codex"
    folder.mkdir(exist_ok=True)
    (folder / "auth.json").write_text(json.dumps({"tokens": {
        "access_token": "synthetic-access", "refresh_token": "synthetic-refresh",
        "id_token": "synthetic-id", "account_id": account_id,
    }}), encoding="utf-8")


def _collect_codex(home, account_id: str) -> ProviderUsageSnapshot:
    from jrbar.provider_usage_codex_claude import collect_codex

    _codex_auth(home, account_id)
    settings = default_provider_usage_settings()

    def scanner(path, observed):
        from jrbar.credentials import read_codex_tokens

        tokens = read_codex_tokens(path / ".codex" / "auth.json")
        return {"windows": [{"label": "primary", "used_percent": 20.0, "window_minutes": 300,
                             "resets_at": NOW + 3600.0}],
                "windows_observed_at": observed, "account_id": tokens.account_id}

    return collect_codex(settings.preference("codex"), home=home, observed_at=NOW,
                         local_scanner=scanner, read_auth=False)


def test_codex_records_a_private_account_name(tmp_path) -> None:
    first = _collect_codex(tmp_path, "synthetic-account-id-1")
    again = _collect_codex(tmp_path, "synthetic-account-id-1")
    other = _collect_codex(tmp_path, "synthetic-account-id-2")
    assert first.account_discriminator is not None
    assert "synthetic-account-id-1" not in first.account_discriminator
    assert first.account_discriminator == again.account_discriminator
    assert other.account_discriminator not in {None, first.account_discriminator}


def test_a_saved_codex_reading_comes_back_only_for_its_account(tmp_path) -> None:
    reading = replace(_collect_codex(tmp_path, "synthetic-account-id-1"), observed_at=NOW - 600.0)
    restored = ProviderUsageState((reading,), NOW - 600.0, NOW, False)
    settings = _settings("codex").with_usage_consent("codex", True, source="settings")

    def launch():
        return ProviderUsageService(
            settings_loader=lambda: settings, collectors={}, credentials=object(), home=tmp_path,
            clock=lambda: NOW, state_loader=lambda: restored, incident_lookup=lambda *_args: None,
        )

    service = launch()
    assert _shown(service.snapshot(), "codex") is not None
    service.close()
    _codex_auth(tmp_path, "synthetic-account-id-2")
    service = launch()
    assert _shown(service.snapshot(), "codex") is None
    service.close()
