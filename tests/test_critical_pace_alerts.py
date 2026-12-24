"""When a quota that is running out raises an alert, and when it stays quiet."""

from __future__ import annotations

from dataclasses import replace

from jrbar.provider_usage_feedback import critical_pace_transitions
from jrbar.provider_usage_platform import ProviderSourceState, ProviderUsageSnapshot, UsageLane
from tests.usage_burn import burned


def test_a_lane_alerts_once_per_reset_window_when_it_turns_critical() -> None:
    hour = 3600.0
    base = 1_000_000.0

    def snap(remaining, observed_at=base):
        # Halfway through a 5-hour window; heavy use turns it critical.
        return snapshot_with_lane("codex", "5-hour", "five-hour", remaining,
                                  reset_at=base + 2.5 * hour, observed_at=observed_at)

    def snapshot_with_lane(provider, label, lane_id, remaining, *, reset_at, observed_at):
        return ProviderUsageSnapshot(
            provider_id=provider,
            account_label=None,
            observed_at=observed_at,
            state=ProviderSourceState.READY,
            reason_code=None,
            action_label=None,
            lanes=(
                UsageLane(
                    provider_id=provider,
                    lane_id=lane_id,
                    label=label,
                    remaining_percent=remaining,
                    reset_at=reset_at,
                    scope="all",
                    model=None,
                    feature=None,
                    bindable=True,
                    source_id="fixture",
                ),
            ),
            input_tokens=0, cached_input_tokens=0, output_tokens=0,
            model_count=0, estimated_cost_usd=None, cache_savings_usd=None,
            credits_remaining=None, incident=None,
        )

    healthy = (snap(70.0, base - hour),)
    critical = (snap(30.0),)  # 40% an hour: dry in 45 minutes
    samples = burned(*critical, at=base)

    alerts = critical_pace_transitions(
        healthy, critical, now=base, seen_keys=frozenset(), samples=samples
    )
    assert len(alerts) == 1
    key, provider_id, label = alerts[0]
    assert provider_id == "codex" and label == "5-hour"

    # Same critical state again: not news.
    assert critical_pace_transitions(
        critical, critical, now=base, seen_keys=frozenset(), samples=samples
    ) == ()
    # And the seen-set silences even a fresh transition for that window.
    assert critical_pace_transitions(
        healthy, critical, now=base, seen_keys=frozenset({key}), samples=samples
    ) == ()


def test_a_stale_reading_never_raises_a_new_pace_alert():
    hour = 3600.0
    base = 1_000_000.0

    def snap(remaining, state, observed_at=base):
        return ProviderUsageSnapshot(
            provider_id="codex",
            account_label=None,
            observed_at=observed_at,
            state=state,
            reason_code=None,
            action_label=None,
            lanes=(
                UsageLane(
                    provider_id="codex",
                    lane_id="five-hour",
                    label="5-hour",
                    remaining_percent=remaining,
                    reset_at=base + 2.5 * hour,
                    scope="all",
                    model=None,
                    feature=None,
                    bindable=True,
                    source_id="fixture",
                ),
            ),
            input_tokens=0, cached_input_tokens=0, output_tokens=0,
            model_count=0, estimated_cost_usd=None, cache_savings_usd=None,
            credits_remaining=None, incident=None,
        )

    healthy = (snap(70.0, ProviderSourceState.READY, base - hour),)
    stale_critical = (snap(30.0, ProviderSourceState.STALE),)
    live_critical = (replace(stale_critical[0], state=ProviderSourceState.READY),)
    samples = burned(*live_critical, at=base)
    # The numbers on a stale snapshot were read earlier, so projecting them
    # to now is not news about this moment.
    assert critical_pace_transitions(healthy, stale_critical, now=base, seen_keys=frozenset(), samples=samples) == ()
    assert len(critical_pace_transitions(healthy, live_critical, now=base, seen_keys=frozenset(), samples=samples)) == 1
