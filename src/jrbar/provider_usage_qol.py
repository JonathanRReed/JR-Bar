"""Reset celebrations, threshold notices, countdowns, and usage totals."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

from .duration_words import duration
from .provider_usage_platform import (
    ProviderSourceState,
    ProviderUsageSnapshot,
    UsageLane,
    accounts_match,
    is_weekly_window,
    names_an_account,
    same_account,
)

#: A TIMING reset: the old window's boundary passed between two reads and
#: remaining rose. The clock proves it, so it is announced at once.
RESET_TRIGGER_TIMING = "timing"
#: A JUMP: remaining leapt by at least ``RESET_JUMP_POINTS`` without the
#: boundary passing on our clock. One odd read can look like that, so a
#: jump is only a candidate until a later read confirms it.
RESET_TRIGGER_JUMP = "jump"
RESET_TRIGGER_EARLY_WEEKLY = "early_weekly"
#: A LAPSED reset: the window's boundary had already passed on our clock
#: when the previous read was taken, so that read was the ended window
#: still being quoted (Claude's weekly lane keeps answering with the old
#: window, boundary in the past, until the next message opens a new one --
#: the 2026-10-06 reset was seen 6.8 hours after its boundary). The
#: window has since advanced and remaining rose, but the timing rule
#: cannot see it (the boundary is not BETWEEN the two reads) and a refill
#: under 50 points is no jump. Needs a confirming read like a jump.
RESET_TRIGGER_LAPSED = "lapsed"
#: A window opened after a lapse starts essentially full, so a LAPSED
#: reset needs the new reading this high: a smaller rise on a window that
#: advanced is drift, not a refill.
RESET_LAPSED_REFILL_REMAINING = 90.0
RESET_TIMING_POINTS = 5.0
#: A provider can still quote its ended window at the boundary read.
#: An advanced, replenished window within this short update lag remains
#: clock-backed evidence, without waiting for jump confirmation.
RESET_PROVIDER_UPDATE_GRACE_S = 30.0
RESET_JUMP_POINTS = 50.0
#: A confirming read must come at least a minute after the jump (a
#: second look, not the same answer twice) and at most half an hour
#: after it (older evidence says nothing about this read).
RESET_CONFIRM_MIN_S = 60.0
RESET_CONFIRM_MAX_S = 1800.0
#: How long a waiting candidate stays alive. The confirming read is
#: ASKED for inside ``RESET_CONFIRM_MAX_S`` (``reset_confirm_deadline``
#: schedules it), but a laptop that slept through that half hour must not
#: lose the reset: a later read that still shows the same replenishment
#: and the same boundary is better evidence, not worse. A confirmed
#: event is stamped with the confirming read, so it is fresh news.
RESET_CANDIDATE_LIFETIME_S = 24 * 60 * 60.0
#: The confirming read's reset time must match the jump's within two
#: minutes: a real new window keeps its boundary.
RESET_BOUNDARY_TOLERANCE_S = 120.0
#: At or above this remaining percent a lane counts as unused.
RESET_UNUSED_REMAINING = 99.5


@dataclass(frozen=True, slots=True)
class ResetEvent:
    event_id: str
    provider_id: str
    lane_id: str
    label: str
    occurred_at: float
    source_instance_id: str = "default"
    reset_boundary: float | None = None
    #: ``timing`` or ``jump`` (see ``RESET_TRIGGER_*``).
    trigger: str = RESET_TRIGGER_TIMING
    #: The lane's reset time and remaining percent on the read that fired,
    #: and the remaining percent before it: what a confirmation compares.
    after_reset_at: float | None = None
    after_remaining: float | None = None
    before_remaining: float | None = None
    account_discriminator: str | None = None


@dataclass(frozen=True, slots=True)
class ResetCandidate:
    """A jump waiting for a confirming read. Saved with the reset delivery
    state, so a restart in the middle neither loses it nor fires it twice."""

    event_id: str
    provider_id: str
    source_instance_id: str
    lane_id: str
    label: str
    reset_boundary: float
    after_reset_at: float
    after_remaining: float
    before_remaining: float
    observed_at: float
    trigger: str = RESET_TRIGGER_JUMP
    account_discriminator: str | None = None
    source_id: str | None = None
    account_label: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "event_id": self.event_id,
            "provider_id": self.provider_id,
            "source_instance_id": self.source_instance_id,
            "lane_id": self.lane_id,
            "label": self.label,
            "reset_boundary": self.reset_boundary,
            "after_reset_at": self.after_reset_at,
            "after_remaining": self.after_remaining,
            "before_remaining": self.before_remaining,
            "observed_at": self.observed_at,
            "trigger": self.trigger,
            "account_discriminator": self.account_discriminator,
            "source_id": self.source_id,
            "account_label": self.account_label,
        }

    @classmethod
    def from_dict(cls, raw: object) -> ResetCandidate | None:
        if not isinstance(raw, dict):
            return None
        try:
            numbers = {
                key: float(raw[key])
                for key in (
                    "reset_boundary",
                    "after_reset_at",
                    "after_remaining",
                    "before_remaining",
                    "observed_at",
                )
            }
            words = {
                key: raw[key]
                for key in ("event_id", "provider_id", "source_instance_id", "lane_id", "label")
            }
        except (KeyError, TypeError, ValueError):
            return None
        if not all(math.isfinite(value) for value in numbers.values()):
            return None
        if not all(isinstance(value, str) and value for value in words.values()):
            return None
        trigger = raw.get("trigger", RESET_TRIGGER_JUMP)
        if trigger not in {
            RESET_TRIGGER_JUMP,
            RESET_TRIGGER_EARLY_WEEKLY,
            RESET_TRIGGER_LAPSED,
        }:
            return None
        account = raw.get("account_discriminator")
        if account is not None and (not isinstance(account, str) or not account):
            return None
        source_id = raw.get("source_id")
        account_label = raw.get("account_label")
        if not isinstance(source_id, str) or not source_id:
            return None
        if account_label is not None and not isinstance(account_label, str):
            return None
        return cls(**words, **numbers, trigger=trigger, account_discriminator=account,
                   source_id=source_id, account_label=account_label)


@dataclass(frozen=True, slots=True)
class ResetConfirmation:
    """The resets to announce now, and the jumps still waiting."""

    events: tuple[ResetEvent, ...]
    candidates: tuple[ResetCandidate, ...]


@dataclass(frozen=True, slots=True)
class ThresholdCrossing:
    provider_id: str
    lane_id: str
    label: str
    remaining_percent: float
    threshold_percent: float
    source_instance_id: str = "default"


@dataclass(frozen=True, slots=True)
class UsageTotals:
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    providers_with_usage: int
    model_observations: int
    estimated_cost_usd: float | None
    cache_savings_usd: float | None


def _snapshot_map(
    snapshots: tuple[ProviderUsageSnapshot, ...],
) -> dict[tuple[str, str], ProviderUsageSnapshot]:
    return {snapshot.identity: snapshot for snapshot in snapshots}


def _lane_map(snapshot: ProviderUsageSnapshot) -> dict[str, UsageLane]:
    return {lane.lane_id: lane for lane in snapshot.lanes}


_COMPARABLE_STATES = {ProviderSourceState.READY, ProviderSourceState.STALE}
_USAGE_OFF_STATES = {ProviderSourceState.DISABLED, ProviderSourceState.NEEDS_CONSENT}


def _quota_account_scope(snapshot: ProviderUsageSnapshot) -> tuple:
    return snapshot.identity, snapshot.account_discriminator, snapshot.account_label


def _quota_account_readings(snapshots) -> dict[tuple, ProviderUsageSnapshot]:
    return {
        _quota_account_scope(snapshot): snapshot
        for snapshot in snapshots
        if snapshot.state in _COMPARABLE_STATES and snapshot.lanes
    }


def quota_alert_baselines(previous, current) -> dict[tuple[str, str], ProviderUsageSnapshot]:
    """Find each current reading's latest comparable reading of the same account."""
    before = _quota_account_readings(previous)
    matched = {}
    for snapshot in current:
        held = before.get(_quota_account_scope(snapshot))
        if held is not None and same_account(held, snapshot) and held.effective_read_at <= snapshot.effective_read_at:
            matched[snapshot.identity] = held
    return matched


def quota_alert_window_matches(snapshot: ProviderUsageSnapshot, before: UsageLane, after: UsageLane) -> bool:
    """A Codex comparison must refer to the same active window."""
    return snapshot.provider_id != "codex" or (
        snapshot.state is ProviderSourceState.READY
        and before.reset_at == after.reset_at
        and (after.reset_at is None or after.reset_at > snapshot.observed_at)
    )


def _is_weekly_reset_lane(lane: UsageLane) -> bool:
    """A lane whose own window is a week long (``is_weekly_window``)."""
    return is_weekly_window(lane)


def _event_id(
    provider_id: str,
    source_instance_id: str,
    lane_id: str,
    old_reset_at: float,
    account_discriminator: str | None,
) -> str:
    identity = f"{provider_id}\0{source_instance_id}"
    if account_discriminator is not None:
        identity += f"\0{account_discriminator}"
    material = f"{identity}\0{lane_id}\0{old_reset_at:.6f}".encode()
    digest = hashlib.sha256(material).hexdigest()[:24]
    prefix = (
        f"{provider_id}:{lane_id}"
        if source_instance_id == "default"
        else f"{provider_id}:{source_instance_id}:{lane_id}"
    )
    return f"{prefix}:{digest}"


def merged_edge_baseline(previous, current):
    """Keep the last comparable reading and hold active Codex windows across switches.

    Edge detectors skip a before-snapshot that is not READY/STALE -- so
    a vendor incident's degraded snapshot, published between two good
    readings, used to WIPE the pre-reset baseline and swallow the
    crossing (2026-08-27: the owner's Codex refill went uncelebrated
    behind exactly that interlude). A degraded or missing current
    snapshot keeps the provider's previous baseline instead.
    """
    from dataclasses import replace as dataclass_replace

    before = _snapshot_map(previous.snapshots)
    account_readings = _quota_account_readings(previous.snapshots)
    kept = []
    for snapshot in current.snapshots:
        held = before.get(snapshot.identity)
        account_reading = account_readings.get(_quota_account_scope(snapshot))
        if (
            snapshot.provider_id == "codex"
            and snapshot.lanes
            and account_reading is not None
            and snapshot.effective_read_at < account_reading.effective_read_at
        ):
            kept.append(account_reading)
            continue
        # A degraded reading for another account replaces the active
        # row. A degraded reading with no account leaves that row alone.
        account_changed = (
            held is not None
            and names_an_account(snapshot)
            and not same_account(held, snapshot)
        )
        if snapshot.state in _COMPARABLE_STATES | _USAGE_OFF_STATES or held is None or account_changed:
            kept.append(snapshot)
        else:
            kept.append(held)
    current_ids = {snapshot.identity for snapshot in current.snapshots}
    kept.extend(
        snapshot
        for identity, snapshot in before.items()
        if identity not in current_ids
    )
    current_by_id = _snapshot_map(current.snapshots)
    active_scopes = {_quota_account_scope(snapshot) for snapshot in kept if snapshot.lanes}
    archived = {}
    for snapshot in previous.snapshots:
        scope = _quota_account_scope(snapshot)
        active = current_by_id.get(snapshot.identity)
        if (
            snapshot.provider_id != "codex"
            or snapshot.account_discriminator is None
            or snapshot.state not in _COMPARABLE_STATES
            or scope in active_scopes
            or active is None
            or active.state in _USAGE_OFF_STATES
        ):
            continue
        lanes = tuple(lane for lane in snapshot.lanes if lane.reset_at is not None and lane.reset_at > active.observed_at)
        if lanes:
            archived[scope] = dataclass_replace(snapshot, lanes=lanes)
    # The latest instance reading stays last for reset and availability comparisons.
    return dataclass_replace(current, snapshots=(*archived.values(), *kept))


def detect_reset_events(
    previous: tuple[ProviderUsageSnapshot, ...],
    current: tuple[ProviderUsageSnapshot, ...],
    *,
    seen_event_ids: frozenset[str],
) -> tuple[ResetEvent, ...]:
    before_by_provider = _snapshot_map(previous)
    events: list[ResetEvent] = []
    for after in current:
        if after.state is not ProviderSourceState.READY:
            continue
        before = before_by_provider.get(after.identity)
        if before is None or before.state not in {
            ProviderSourceState.READY,
            ProviderSourceState.STALE,
        } or not same_account(before, after):
            continue
        before_lanes = _lane_map(before)
        for lane_after in after.lanes:
            lane_before = before_lanes.get(lane_after.lane_id)
            if (
                lane_before is None
                or lane_before.source_id != lane_after.source_id
                or lane_before.reset_at is None
                or lane_after.reset_at is None
                or lane_before.remaining_percent is None
                or lane_after.remaining_percent is None
                or lane_after.reset_at <= lane_before.reset_at
            ):
                continue
            gain = lane_after.remaining_percent - lane_before.remaining_percent
            full_refill = (
                lane_after.remaining_percent >= RESET_UNUSED_REMAINING
                and gain > 0.0
            )
            crossed = (
                (before.observed_at < lane_before.reset_at <= after.observed_at
                 or (lane_before.reset_at <= before.observed_at <= after.observed_at
                     <= lane_before.reset_at + RESET_PROVIDER_UPDATE_GRACE_S
                     and lane_after.reset_at > after.observed_at))
                and (gain >= RESET_TIMING_POINTS or (
                    full_refill and lane_before.remaining_percent < RESET_UNUSED_REMAINING
                ))
            )
            jumped = gain >= RESET_JUMP_POINTS
            early_weekly = (
                before.state is ProviderSourceState.READY
                and _is_weekly_reset_lane(lane_after)
                and after.observed_at < lane_before.reset_at
                and (gain >= RESET_TIMING_POINTS or full_refill)
            )
            lapsed = (
                lane_before.reset_at <= before.observed_at
                and lane_before.reset_at <= after.observed_at
                and gain >= RESET_TIMING_POINTS
                and lane_after.remaining_percent >= RESET_LAPSED_REFILL_REMAINING
            )
            if not crossed and not jumped and not early_weekly and not lapsed:
                continue
            if crossed:
                trigger = RESET_TRIGGER_TIMING
            elif jumped:
                trigger = RESET_TRIGGER_JUMP
            elif early_weekly:
                trigger = RESET_TRIGGER_EARLY_WEEKLY
            else:
                trigger = RESET_TRIGGER_LAPSED
            event_id = _event_id(
                after.provider_id,
                after.source_instance_id,
                lane_after.lane_id,
                lane_before.reset_at,
                after.account_discriminator,
            )
            if event_id in seen_event_ids:
                continue
            events.append(
                ResetEvent(
                    event_id,
                    after.provider_id,
                    lane_after.lane_id,
                    f"{lane_after.label} reset",
                    after.observed_at,
                    after.source_instance_id,
                    lane_before.reset_at,
                    trigger,
                    lane_after.reset_at,
                    lane_after.remaining_percent,
                    lane_before.remaining_percent,
                    after.account_discriminator,
                )
            )
    return tuple(events)


def _candidate_from(event: ResetEvent, snapshot: ProviderUsageSnapshot | None) -> ResetCandidate | None:
    if (
        event.reset_boundary is None
        or event.after_reset_at is None
        or event.after_remaining is None
        or event.before_remaining is None
        or snapshot is None
    ):
        return None
    lane = _lane_map(snapshot).get(event.lane_id)
    if lane is None:
        return None
    return ResetCandidate(
        event.event_id,
        event.provider_id,
        event.source_instance_id,
        event.lane_id,
        event.label,
        float(event.reset_boundary),
        float(event.after_reset_at),
        float(event.after_remaining),
        float(event.before_remaining),
        float(event.occurred_at),
        event.trigger,
        event.account_discriminator,
        lane.source_id,
        snapshot.account_label,
    )


def _confirmed(candidate: ResetCandidate, observed_at: float) -> ResetEvent:
    return ResetEvent(
        candidate.event_id,
        candidate.provider_id,
        candidate.lane_id,
        candidate.label,
        observed_at,
        candidate.source_instance_id,
        candidate.reset_boundary,
        candidate.trigger,
        candidate.after_reset_at,
        candidate.after_remaining,
        candidate.before_remaining,
        candidate.account_discriminator,
    )


def _judge_candidate(
    candidate: ResetCandidate,
    snapshot: ProviderUsageSnapshot | None,
) -> str:
    """``keep``, ``confirm`` or ``discard`` for one waiting jump."""
    if snapshot is None:
        return "keep"
    if not accounts_match(
        snapshot.provider_id,
        candidate.account_discriminator,
        candidate.account_label,
        snapshot.account_discriminator,
        snapshot.account_label,
    ):
        return "discard"
    if snapshot.state is not ProviderSourceState.READY:
        return "keep"
    lane = _lane_map(snapshot).get(candidate.lane_id)
    if (lane is None or lane.source_id != candidate.source_id
            or lane.remaining_percent is None or lane.reset_at is None):
        return "discard"
    age = snapshot.observed_at - candidate.observed_at
    if age <= 0.0:
        return "keep"
    if age > RESET_CANDIDATE_LIFETIME_S:
        return "discard"
    moved = lane.reset_at - candidate.after_reset_at
    # A rolling unused window: nobody has started it, so the provider
    # quotes "now + one window" as its reset on every read, and the reset
    # time moves with the clock. That is a window waiting to start, not
    # one that just reset (CodexBar #3851).
    if (
        lane.remaining_percent >= RESET_UNUSED_REMAINING
        and candidate.after_remaining >= RESET_UNUSED_REMAINING
        and age >= RESET_CONFIRM_MIN_S
        and moved >= age / 2.0
    ):
        return "discard"
    full_refill = (
        candidate.after_remaining >= RESET_UNUSED_REMAINING
        and candidate.after_remaining > candidate.before_remaining
    )
    if full_refill:
        # A full new window can be used before the confirming poll. Keep
        # the existing near-full floor used for lapsed refills, and require
        # a net gain over the old window. Identity and boundary checks still
        # reject rolling windows, switched accounts and reverted readings.
        replenishment_holds = (
            lane.remaining_percent >= RESET_LAPSED_REFILL_REMAINING
            and lane.remaining_percent > candidate.before_remaining
        )
    else:
        required_gain = (
            RESET_TIMING_POINTS
            if candidate.trigger in {RESET_TRIGGER_EARLY_WEEKLY, RESET_TRIGGER_LAPSED}
            else RESET_JUMP_POINTS
        )
        replenishment_holds = (
            lane.remaining_percent >= candidate.before_remaining + required_gain
        )
    holds = replenishment_holds and abs(moved) <= RESET_BOUNDARY_TOLERANCE_S
    if not holds:
        return "discard"
    if age < RESET_CONFIRM_MIN_S:
        return "keep"
    return "confirm"


def confirm_reset_events(
    detected: tuple[ResetEvent, ...],
    current: tuple[ProviderUsageSnapshot, ...],
    *,
    candidates: tuple[ResetCandidate, ...] = (),
    seen_event_ids: frozenset[str] = frozenset(),
) -> ResetConfirmation:
    """The one reset rule every consumer shares.

    ``detected`` is ``detect_reset_events`` over the same reads. A TIMING
    reset is announced at once. A JUMP or early weekly reset becomes a
    candidate. A later READY read confirms it when it comes at least 60 s
    after the jump (within a day: a laptop that slept through the
    half-hour the read is asked for still counts), keeps the replenishment,
    and names a reset time within two minutes of the jump's. Anything else
    discards it, as does a rolling unused window. The celebrations, the ``quota_reset`` wire
    event and the usage hooks all take the events from here, so they agree,
    and they share one ``event_id``.
    """
    by_identity = _snapshot_map(current)
    events: list[ResetEvent] = []
    kept: list[ResetCandidate] = []
    announced: set[str] = set()
    for candidate in candidates:
        verdict = _judge_candidate(
            candidate,
            by_identity.get((candidate.provider_id, candidate.source_instance_id)),
        )
        if verdict == "keep":
            kept.append(candidate)
        elif verdict == "confirm" and candidate.event_id not in seen_event_ids:
            snapshot = by_identity[(candidate.provider_id, candidate.source_instance_id)]
            events.append(_confirmed(candidate, snapshot.observed_at))
            announced.add(candidate.event_id)
    waiting = {candidate.event_id for candidate in kept}
    for event in detected:
        if event.event_id in seen_event_ids or event.event_id in announced:
            continue
        if event.trigger == RESET_TRIGGER_TIMING:
            events.append(event)
            announced.add(event.event_id)
            waiting.discard(event.event_id)
            kept = [candidate for candidate in kept if candidate.event_id != event.event_id]
            continue
        if event.event_id in waiting:
            continue
        candidate = _candidate_from(event, by_identity.get((event.provider_id, event.source_instance_id)))
        if candidate is not None:
            kept.append(candidate)
            waiting.add(candidate.event_id)
    return ResetConfirmation(tuple(events), tuple(kept))


def reset_confirm_deadline(candidates: tuple[ResetCandidate, ...]) -> float | None:
    """The last moment any waiting jump can still be confirmed, so the
    refresh cadence can take its confirming read in time; None when
    nothing is waiting."""
    if not candidates:
        return None
    return max(candidate.observed_at for candidate in candidates) + RESET_CONFIRM_MAX_S


def threshold_crossings(
    previous: tuple[ProviderUsageSnapshot, ...],
    current: tuple[ProviderUsageSnapshot, ...],
    thresholds: dict[object, float],
) -> tuple[ThresholdCrossing, ...]:
    before_by_provider = quota_alert_baselines(previous, current)
    crossings: list[ThresholdCrossing] = []
    for after in current:
        if after.state is not ProviderSourceState.READY:
            continue
        threshold = thresholds.get(
            after.identity,
            thresholds.get(after.provider_id),
        )
        if (
            isinstance(threshold, bool)
            or not isinstance(threshold, (int, float))
            or not math.isfinite(float(threshold))
            or not 0.0 <= float(threshold) <= 100.0
        ):
            continue
        before = before_by_provider.get(after.identity)
        if before is None:
            continue
        before_lanes = _lane_map(before)
        for lane_after in after.lanes:
            lane_before = before_lanes.get(lane_after.lane_id)
            if (
                lane_before is None
                or lane_before.remaining_percent is None
                or lane_after.remaining_percent is None
                or not quota_alert_window_matches(after, lane_before, lane_after)
                or not (
                    lane_before.remaining_percent > float(threshold)
                    >= lane_after.remaining_percent
                )
            ):
                continue
            crossings.append(
                ThresholdCrossing(
                    after.provider_id,
                    lane_after.lane_id,
                    lane_after.label,
                    lane_after.remaining_percent,
                    float(threshold),
                    after.source_instance_id,
                )
            )
    return tuple(crossings)


def format_reset_countdown(reset_at: float | None, *, now: float) -> str:
    if (
        reset_at is None
        or isinstance(reset_at, bool)
        or not isinstance(reset_at, (int, float))
        or not math.isfinite(float(reset_at))
    ):
        return "reset unknown"
    seconds = max(0, int(math.ceil(float(reset_at) - float(now))))
    if seconds <= 0:
        # A reset moment more than a couple of minutes in the past is
        # not "resetting now" -- it means the READING predates the
        # reset. Three stale lanes all chanting "resetting now" forever
        # (live, 2026-08-26) told the user the provider was stuck when
        # it was the number that was old.
        if float(now) - float(reset_at) > 120.0:
            return "reset passed — reading is older"
        return "resetting now"
    minutes = max(1, seconds // 60)
    return f"resets in {duration(minutes * 60)}"


def usage_totals(
    snapshots: tuple[ProviderUsageSnapshot, ...],
) -> UsageTotals:
    input_tokens = sum(snapshot.input_tokens for snapshot in snapshots)
    cached_input_tokens = sum(snapshot.cached_input_tokens for snapshot in snapshots)
    output_tokens = sum(snapshot.output_tokens for snapshot in snapshots)
    providers_with_usage = sum(
        1
        for snapshot in snapshots
        if snapshot.input_tokens
        or snapshot.cached_input_tokens
        or snapshot.output_tokens
        or snapshot.estimated_cost_usd is not None
    )
    model_observations = sum(snapshot.model_count for snapshot in snapshots)
    cost_values = tuple(
        snapshot.estimated_cost_usd
        for snapshot in snapshots
        if snapshot.estimated_cost_usd is not None
    )
    saving_values = tuple(
        snapshot.cache_savings_usd
        for snapshot in snapshots
        if snapshot.cache_savings_usd is not None
    )
    return UsageTotals(
        input_tokens,
        cached_input_tokens,
        output_tokens,
        providers_with_usage,
        model_observations,
        sum(cost_values) if cost_values else None,
        sum(saving_values) if saving_values else None,
    )


__all__ = [
    "RESET_CANDIDATE_LIFETIME_S",
    "RESET_CONFIRM_MAX_S",
    "RESET_CONFIRM_MIN_S",
    "RESET_TRIGGER_EARLY_WEEKLY",
    "RESET_TRIGGER_JUMP",
    "RESET_TRIGGER_LAPSED",
    "RESET_TRIGGER_TIMING",
    "ResetCandidate",
    "ResetConfirmation",
    "ResetEvent",
    "ThresholdCrossing",
    "UsageTotals",
    "confirm_reset_events",
    "detect_reset_events",
    "format_reset_countdown",
    "reset_confirm_deadline",
    "threshold_crossings",
    "usage_totals",
]
