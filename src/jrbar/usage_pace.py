"""Burn-rate pace for rate-limit lanes: the CodexBar at-a-glance answer.

A percentage alone answers "how much is left"; the question that
actually matters mid-session is "am I going to MAKE it to the reset."
Pace compares what you've used against how far into the window you are,
and projects when the lane runs dry if the current rate holds.

Each lane states its own window length (``UsageLane.window_minutes``); a
lane read before lanes carried one falls back to its canonical id. A lane
whose length is still unknown gets no pace reading rather than a guessed
one, but a lane with nothing left says "out" whatever it is called.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Final

from .duration_words import duration
from .provider_usage_platform import LEGACY_WINDOW_MINUTES_BY_LANE_ID, lane_window_minutes
from .provider_usage_qol import quota_alert_baselines, quota_alert_window_matches

#: The window lengths older readings imply by their lane id. Kept for
#: callers that still import it; a lane's own ``window_minutes`` wins.
WINDOW_MINUTES_BY_LANE_ID: Final = LEGACY_WINDOW_MINUTES_BY_LANE_ID

#: Below this much of the window elapsed, usage says nothing about pace.
MIN_ELAPSED_FRACTION: Final = 0.04
#: A CRITICAL verdict needs a baseline: one heavy evening extrapolated
#: across a seven-day window projected "runs dry before reset" at 93%
#: left and painted the menu-bar percent red ("why is it red for
#: codex", 2026-08-21). Before this much of the window has elapsed, the
#: worst pace may say is "spending fast".
CRITICAL_MIN_ELAPSED_FRACTION: Final = 0.15
#: Ratio bounds for the verdicts. Between them is "on pace".
SURPLUS_RATIO: Final = 0.6
FAST_RATIO: Final = 1.25

PACE_OUT: Final = "out"
PACE_CRITICAL: Final = "critical"  # runs dry BEFORE the reset at this rate
PACE_FAST: Final = "fast"  # spending fast, but the reset arrives first
PACE_ON_PACE: Final = "on_pace"
PACE_SURPLUS: Final = "surplus"


@dataclass(frozen=True, slots=True)
class PaceReading:
    verdict: str
    #: used-so-far divided by uniform-spend-so-far; 1.0 is exactly on pace.
    ratio: float
    #: Epoch when the lane runs dry at the current rate; None when the
    #: rate is zero or the lane already ran out.
    exhaustion_epoch: float | None


def lane_pace(
    *,
    remaining_percent: float | None,
    reset_at: float | None,
    lane_id: str,
    now: float,
    window_minutes: float | None = None,
) -> PaceReading | None:
    """Pace for one lane, or None when there isn't enough to judge.

    ``window_minutes`` is the lane's own window length; without it the
    lane id's legacy length is used. An empty lane is "out" whether or not
    its window is known, unless its reset has already passed (the window it
    describes is over).
    """
    if remaining_percent is None or (reset_at is not None and reset_at <= now):
        return None
    used = max(0.0, min(100.0, 100.0 - remaining_percent))
    if used >= 99.5:
        return PaceReading(PACE_OUT, float("inf"), None)
    if window_minutes is None:
        window_minutes = LEGACY_WINDOW_MINUTES_BY_LANE_ID.get(lane_id)
    if reset_at is None or window_minutes is None:
        return None
    window_seconds = float(window_minutes) * 60.0
    elapsed = window_seconds - (reset_at - now)
    if elapsed <= 0.0:
        return None
    elapsed_fraction = min(1.0, elapsed / window_seconds)
    if elapsed_fraction < MIN_ELAPSED_FRACTION:
        return None
    expected_used = elapsed_fraction * 100.0
    ratio = used / expected_used if expected_used > 0.0 else 0.0
    rate = used / elapsed  # percent per second
    exhaustion = now + (100.0 - used) / rate if rate > 0.0 else None
    if exhaustion is not None and exhaustion < reset_at:
        if elapsed_fraction < CRITICAL_MIN_ELAPSED_FRACTION:
            return PaceReading(PACE_FAST, ratio, exhaustion)
        return PaceReading(PACE_CRITICAL, ratio, exhaustion)
    if ratio >= FAST_RATIO:
        return PaceReading(PACE_FAST, ratio, exhaustion)
    if ratio <= SURPLUS_RATIO:
        return PaceReading(PACE_SURPLUS, ratio, exhaustion)
    return PaceReading(PACE_ON_PACE, ratio, exhaustion)


def pace_for_lane(lane, *, now: float) -> PaceReading | None:
    """``lane_pace`` for a ``UsageLane``, reading the lane's own window."""
    return lane_pace(
        remaining_percent=lane.remaining_percent,
        reset_at=lane.reset_at,
        lane_id=lane.lane_id,
        now=now,
        window_minutes=lane_window_minutes(lane),
    )


def pace_phrase(reading: PaceReading | None, *, now: float) -> str | None:
    """The at-a-glance words for a lane line, or None for no tag."""
    if reading is None:
        return None
    if reading.verdict == PACE_OUT:
        return "out"
    if reading.verdict == PACE_CRITICAL and reading.exhaustion_epoch is not None:
        minutes = max(1, int((reading.exhaustion_epoch - now) // 60))
        return f"runs out in ~{duration(minutes * 60)} at this rate"
    return {
        PACE_FAST: "spending fast",
        PACE_ON_PACE: "on pace",
        PACE_SURPLUS: "surplus",
    }.get(reading.verdict)


__all__ = [
    "CRITICAL_MIN_ELAPSED_FRACTION",
    "FAST_RATIO",
    "MIN_ELAPSED_FRACTION",
    "PACE_CRITICAL",
    "PACE_FAST",
    "PACE_ON_PACE",
    "PACE_OUT",
    "PACE_SURPLUS",
    "SURPLUS_RATIO",
    "WINDOW_MINUTES_BY_LANE_ID",
    "PaceReading",
    "critical_pace_transitions",
    "lane_pace",
    "pace_for_lane",
    "pace_phrase",
    "pace_window_key",
]


def pace_window_key(snapshot, lane) -> str:
    """Scope one alert window without publishing a private account identity."""
    instance = getattr(snapshot, "source_instance_id", "default") or "default"
    account = getattr(snapshot, "account_discriminator", None)
    scope = snapshot.provider_id
    if instance != "default" or account is not None:
        digest = hashlib.sha256(f"{instance}\0{account or ''}".encode()).hexdigest()
        scope += f":v2-{digest}"
    return f"{scope}:{lane.lane_id}:{int(lane.reset_at or 0)}"


def critical_pace_transitions(
    previous_snapshots,
    current_snapshots,
    *,
    now: float,
    seen_keys: frozenset[str],
) -> tuple[tuple[str, str, str], ...]:
    """Lanes that JUST became critical: (key, provider_id, label).

    A lane is critical when its pace projects it dry before its reset
    (or already out). The key binds provider, lane, and reset window,
    so one window alerts at most once -- a re-render of the same
    critical state is not news, and neither is the same window after a
    restart when the caller persists ``seen_keys``.
    """

    def verdicts(snapshots) -> dict[str, str]:
        found: dict[str, str] = {}
        for snapshot in snapshots:
            for lane in getattr(snapshot, "lanes", ()):
                if getattr(lane, "bindable", True) is False:
                    continue
                pace = pace_for_lane(lane, now=now)
                if pace is None:
                    continue
                key = pace_window_key(snapshot, lane)
                found[key] = pace.verdict
        return found

    current = tuple(current_snapshots)
    previous = tuple(previous_snapshots)
    baselines = quota_alert_baselines(previous, current)
    before = verdicts(previous)
    alerts: list[tuple[str, str, str]] = []
    for snapshot in current:
        # A stale snapshot's numbers were read earlier; projected to now they
        # would announce a window running dry that nobody has just observed.
        if getattr(getattr(snapshot, "state", None), "value", "ready") != "ready":
            continue
        # These sources need a reading under the current credential or
        # profile before a pace alert can describe a change.
        baseline = baselines.get(snapshot.identity)
        if snapshot.provider_id in {"codex", "kimi", "kilo", "kiro", "opencode"} and baseline is None:
            continue
        for lane in getattr(snapshot, "lanes", ()):
            if getattr(lane, "bindable", True) is False:
                continue
            pace = pace_for_lane(lane, now=now)
            if pace is None or pace.verdict not in {PACE_CRITICAL, PACE_OUT}:
                continue
            key = pace_window_key(snapshot, lane)
            if snapshot.provider_id == "codex":
                old_lane = next((old for old in baseline.lanes if old.lane_id == lane.lane_id), None)
                if key not in before or old_lane is None or not quota_alert_window_matches(snapshot, old_lane, lane):
                    continue
            if key in seen_keys:
                continue
            if before.get(key) in {PACE_CRITICAL, PACE_OUT}:
                continue
            alerts.append((key, snapshot.provider_id, lane.label))
    return tuple(alerts)
