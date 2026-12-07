"""A lane's period comes from its own window, never from its name.

Pace, "out" and the early weekly reset used to key off a table of lane ids
(``five-hour``, ``weekly``, ...) and a ``-weekly`` suffix. Every other
provider's lanes (Factory's ``standard-7d``, Cursor's billing cycle,
Antigravity's ``gemini-five-hour``, Codex's Spark sub-caps, OpenCode Go's
rolling window, credits) could never say "out" or show a pace. Lanes now
carry ``window_minutes``; these tests hold every provider to it.

Lane ids here are the ones the parsers really emit. Factory, Kimi and Kiro
have no recorded fixture, so their lanes are shaped from the parsers' own
expectations (field names the parsers read), with synthetic numbers.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from jrbar.provider_usage_factory import parse_factory_usage
from jrbar.provider_usage_kimi import parse_kimi_usage
from jrbar.provider_usage_kiro import parse_kiro_usage
from jrbar.provider_usage_platform import (
    ProviderSourceState,
    ProviderUsageSnapshot,
    UsageLane,
    is_weekly_window,
    provider_descriptors,
)
from jrbar.provider_usage_qol import RESET_TRIGGER_EARLY_WEEKLY, detect_reset_events
from jrbar.provider_usage_store import _lane as stored_lane
from jrbar.provider_usage_store import _lane_document
from jrbar.usage_pace import PACE_OUT, pace_for_lane
from tests.test_provider_usage_fixture_contract import CLOCK, PARSERS

NOW = 1_780_000_000.0
DAY = 86_400.0


def _lane(provider_id: str, lane_id: str, remaining: float | None, reset_at: float | None,
          window_minutes: float | None = None, bindable: bool = True) -> UsageLane:
    return UsageLane(provider_id, lane_id, lane_id, remaining, reset_at, "all", None, None,
                     bindable, "synthetic-source", window_minutes)


def _snapshot(provider_id: str, lanes: tuple[UsageLane, ...], observed_at: float) -> ProviderUsageSnapshot:
    return ProviderUsageSnapshot(
        provider_id=provider_id, account_label=None, observed_at=observed_at,
        account_discriminator="synthetic-account-a",
        state=ProviderSourceState.READY, reason_code=None, action_label=None, lanes=lanes,
        input_tokens=0, cached_input_tokens=0, output_tokens=0, model_count=0,
        estimated_cost_usd=None, cache_savings_usd=None, credits_remaining=None, incident=None,
    )


def _shaped_lanes() -> list[UsageLane]:
    """Factory, Kimi and Kiro have no recorded usage fixture; these payloads
    are shaped from the fields their parsers read."""
    factory = parse_factory_usage({
        "usesTokenRateLimitsBilling": True,
        "limits": {"standard": {
            "fiveHour": {"usedPercent": 10, "secondsRemaining": 3600},
            "weekly": {"usedPercent": 20, "secondsRemaining": 3 * DAY},
            "monthly": {"usedPercent": 30, "secondsRemaining": 20 * DAY},
        }},
    }, observed_at=NOW)
    kimi = parse_kimi_usage({"usages": {
        "limit_5h": {"used_ratio": 0.1, "reset_time": NOW + 3600},
        "limit_7d": {"used_ratio": 0.2, "reset_time": NOW + 3 * DAY},
    }}, observed_at=NOW)
    kiro = parse_kiro_usage({"usageBreakdownList": [{
        "resourceType": "CREDIT", "usageLimitWithPrecision": 100, "currentUsageWithPrecision": 40,
        "nextDateReset": NOW + 10 * DAY,
    }]}, observed_at=NOW)
    return [*factory.lanes, *kimi.lanes, *kiro.lanes]


def _every_parsed_lane() -> list[tuple[str, UsageLane]]:
    lanes = [(name, lane) for name, parse in sorted(PARSERS.items()) for lane in parse().lanes]
    lanes += [("shaped", lane) for lane in _shaped_lanes()]
    return lanes


def test_every_provider_with_quota_has_lanes_in_this_matrix() -> None:
    covered = {lane.provider_id for _name, lane in _every_parsed_lane()}
    with_quota = {d.provider_id for d in provider_descriptors() if d.supports_quota}
    # Kilo's lanes (credits, a pass) have no stated period, so they prove
    # only the "out" rule, which test_an_empty_lane_is_out_whatever_its_id
    # holds for every id.
    assert with_quota - covered <= {"kilo"}


@pytest.mark.parametrize("name,lane", _every_parsed_lane(), ids=lambda v: getattr(v, "lane_id", v))
def test_an_empty_lane_is_out_whatever_its_id(name: str, lane: UsageLane) -> None:
    now = CLOCK if name != "shaped" else NOW
    empty = replace(lane, remaining_percent=0.0)
    reading = pace_for_lane(empty, now=now)
    assert reading is not None and reading.verdict == PACE_OUT, f"{name}: {lane.lane_id} at 0% left"


@pytest.mark.parametrize("lane_id", [
    "gemini-five-hour", "claude-gpt-five-hour", "standard-7d", "monthly-allowance",
    "included-plan", "auto-composer", "api-models", "credits", "spark-five-hour",
    "spark-weekly", "go-rolling", "a-lane-added-next-year",
])
def test_an_empty_lane_with_no_stated_window_is_still_out(lane_id: str) -> None:
    for reset_at in (NOW + 3600.0, None):
        reading = pace_for_lane(_lane("factory", lane_id, 0.0, reset_at), now=NOW)
        assert reading is not None and reading.verdict == PACE_OUT, lane_id


def test_a_lane_whose_reset_passed_is_not_out() -> None:
    assert pace_for_lane(_lane("factory", "standard-7d", 0.0, NOW - 1.0, 7 * 24 * 60), now=NOW) is None


def test_pace_reads_the_lanes_own_window() -> None:
    # Factory's 7-day lane, half way through its week with 10% left.
    lane = _lane("factory", "standard-7d", 10.0, NOW + 3.5 * DAY, 7 * 24 * 60)
    reading = pace_for_lane(lane, now=NOW)
    assert reading is not None and reading.exhaustion_epoch is not None
    assert reading.exhaustion_epoch < lane.reset_at
    # Without a window nothing is guessed.
    assert pace_for_lane(replace(lane, window_minutes=None), now=NOW) is None


@pytest.mark.parametrize("name,lane", _every_parsed_lane(), ids=lambda v: getattr(v, "lane_id", v))
def test_a_parsed_lane_with_a_known_period_paces(name: str, lane: UsageLane) -> None:
    if lane.window_minutes is None or lane.reset_at is None:
        pytest.skip("the payload states no period for this lane")
    now = CLOCK if name != "shaped" else NOW
    # Two thirds of the window gone, a third left: on pace or better.
    halfway = replace(lane, remaining_percent=40.0,
                      reset_at=now + lane.window_minutes * 60.0 / 3.0)
    assert pace_for_lane(halfway, now=now) is not None, f"{name}: {lane.lane_id}"


def test_the_window_survives_a_save_and_an_old_file_still_loads() -> None:
    lane = _lane("factory", "standard-7d", 50.0, NOW + DAY, 7 * 24 * 60)
    assert stored_lane(_lane_document(lane)) == lane
    old = {key: value for key, value in _lane_document(lane).items() if key != "window_minutes"}
    assert stored_lane(old).window_minutes is None


@pytest.mark.parametrize("lane_id,minutes,weekly", [
    ("standard-7d", 7 * 24 * 60, True),
    ("gemini-weekly", 7 * 24 * 60, True),
    ("go-weekly", 7 * 24 * 60, True),
    ("a-lane-added-next-year", 7 * 24 * 60, True),
    ("weekly-sounding-name", 5 * 60, False),
    ("standard-30d", 30 * 24 * 60, False),
])
def test_a_weekly_window_is_known_by_its_length(lane_id: str, minutes: float, weekly: bool) -> None:
    assert is_weekly_window(_lane("factory", lane_id, 50.0, NOW, minutes)) is weekly


def test_an_old_reading_without_a_window_keeps_its_canonical_period() -> None:
    assert is_weekly_window(_lane("claude", "weekly", 50.0, NOW)) is True
    assert is_weekly_window(_lane("claude", "five-hour", 50.0, NOW)) is False


def test_factory_weekly_lane_gets_the_early_weekly_reset() -> None:
    week = 7 * 24 * 60
    before = _snapshot("factory", (_lane("factory", "standard-7d", 40.0, NOW + 2 * DAY, week),), NOW)
    after = _snapshot("factory", (_lane("factory", "standard-7d", 70.0, NOW + 7 * DAY, week),), NOW + 600.0)
    events = detect_reset_events((before,), (after,), seen_event_ids=frozenset())
    assert [event.trigger for event in events] == [RESET_TRIGGER_EARLY_WEEKLY]

