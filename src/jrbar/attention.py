from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum

from .ask_lifetime import ASK_MAY_BE_STALE_SECONDS, AskStanding, ask_standing
from .collector import MonitorSnapshot
from .failure_policy import ended_without_failure, failure_signal_until, signals_failure
from .freshness import bounded_age_seconds
from .models import AgentMode, AgentStatus
from .operator_state import (
    COMPLETED_GLOW_SECONDS,
    COMPLETED_RECENT_SECONDS,
    CanonicalOperatorState,
    SemanticEventKey,
)
from .provider_facts import RequestKey, WorkKey
from .settings import AgentMonitorSettings


class LifecycleMode(str, Enum):
    IDLE = "idle"
    ACTIVE = "active"
    WAITING = "waiting"
    COMPLETED_RECENTLY = "completed_recently"
    FAILED_VISIBLE = "failed_visible"
    UNKNOWN = "unknown"


class SignalKind(str, Enum):
    FAILURE = "failure"


@dataclass(frozen=True)
class ProjectedAgentRow:
    agent_id: str
    provider: str
    display_name: str
    lifecycle_mode: LifecycleMode
    actionable: bool
    is_subagent: bool
    updated_at: datetime
    # Retained for later color/detail adapters. Semantic consumers use the
    # projected fields above, rather than reclassifying raw status values.
    source_status: AgentStatus
    work_key: WorkKey | None = None
    request_key: RequestKey | None = None
    # An unanswered ask is never hidden for its age. When it is old and its
    # session silent (``ask_lifetime``) it stays an ask on every surface and
    # this flag marks it "may be stale": the strip keeps the Ask colour and
    # pulses more calmly, and the panel says so and offers Dismiss.
    ask_may_be_stale: bool = False
    unlinked_worker: bool = False
    failure_signal_until: float | None = None


@dataclass(frozen=True)
class TransientSignal:
    event_key: str | SemanticEventKey
    kind: SignalKind
    repetitions: int
    source_agent_id: str | None
    duration_seconds: float | None = None


_LIFECYCLE_PRIORITY = {
    LifecycleMode.WAITING: 0,
    LifecycleMode.ACTIVE: 1,
    LifecycleMode.FAILED_VISIBLE: 2,
    LifecycleMode.COMPLETED_RECENTLY: 3,
    LifecycleMode.IDLE: 4,
    LifecycleMode.UNKNOWN: 5,
}


@dataclass(frozen=True)
class AttentionProjection:
    """Current rows and individual asks for all presentation consumers.

    visible_rows holds main sessions; worker_rows holds delegated sessions.
    light_rows resolves explicit lineage and gives each root one share in
    its provider colour. Unlinked workers stay available in all_rows for
    the panel and have no light share unless their ask is actionable.
    """

    lifecycle_mode: LifecycleMode
    actionable_attention: tuple[ProjectedAgentRow, ...]
    visible_rows: tuple[ProjectedAgentRow, ...]
    transient_signals: tuple[TransientSignal, ...]
    dominant_provider: str | None
    click_target_agent_id: str | None
    worker_rows: tuple[ProjectedAgentRow, ...] = ()
    agent_group_resolution: object = None

    def __post_init__(self) -> None:
        if not any(row.is_subagent for row in self.visible_rows):
            return
        primary = tuple(row for row in self.visible_rows if not row.is_subagent)
        demoted = tuple(row for row in self.visible_rows if row.is_subagent)
        object.__setattr__(self, "visible_rows", primary)
        object.__setattr__(self, "worker_rows", (*self.worker_rows, *demoted))

    @property
    def light_rows(self) -> tuple[ProjectedAgentRow, ...]:
        """One row per proven group, or individual actionable asks."""
        from .agent_groups import resolve_agent_groups

        rows = {row.agent_id: row for row in self.all_rows}
        resolution = self.agent_group_resolution or resolve_agent_groups(
            ((getattr(row, "source_status", None) or row) for row in rows.values()),
            now=max((row.updated_at.timestamp() for row in rows.values()), default=0),
        )
        # Asks keep their own identities, including unlinked workers. The
        # projection already applied subagent_asks_alert to actionable.
        asking = tuple(row for row in self.all_rows if row.actionable)
        asking_ids = {row.agent_id for row in asking}
        grouped = list(asking)
        for group in resolution.groups:
            root = rows.get(group.root_work_key)
            members = [light_signal_row(rows[key]) for key in group.members if key in rows]
            if root is None or not members or asking_ids.intersection(group.members):
                continue
            driver = min(members, key=lambda row: (_LIFECYCLE_PRIORITY[row.lifecycle_mode], row.agent_id))
            grouped.append(replace(root, lifecycle_mode=driver.lifecycle_mode, is_subagent=False))
        return tuple(grouped)

    @property
    def all_rows(self) -> tuple[ProjectedAgentRow, ...]:
        """Every row at every depth, for the few callers entitled to one.

        The mailbox and the dropdown's per-family worker rollup, and
        nothing else. Asking for this is deliberately conspicuous: the
        default field is the safe one, and a consumer has to say out loud
        that it wants sub-agents.
        """
        return (*self.visible_rows, *self.worker_rows)


# Terminal, operator-facing failures only. A PostToolUseFailure is a tool
# the agent continues past (a failed grep, a nonzero exit) -- routine
# agentic work that must not fire the red failure blink; the same rule
# already governs mode mapping in the collector.
_FAILURE_EVENTS = {
    "StopFailure",
}


def stable_event_key(status: AgentStatus) -> str:
    """Identifies one provider event without depending on object identity."""
    return "\0".join(
        (
            status.provider,
            status.agent_id,
            _semantic_event_name(status),
            status.updated_at.isoformat(),
        )
    )


def actionable_request(status: AgentStatus, settings: AgentMonitorSettings) -> bool:
    if status.ask_quieted:
        return False
    if status.is_subagent and not settings.subagent_asks_alert:
        return False
    return status.is_hard_ask


def quiet_worker_request_keys(
    state: CanonicalOperatorState,
    *,
    subagent_asks_alert: bool,
    statuses: Iterable[AgentStatus] = (),
    resolution=None,
    collected_at: datetime | None = None,
) -> frozenset[RequestKey]:
    """The requests that belong to a sub-agent while sub-agent asks are off.

    ``actionable_request`` already keeps such an ask off the panel, the
    banner and the sound. This is the same rule for the readers of canonical
    state, which see a worker's request as a live one because the reducer
    keeps it honest: the ambient light cues and the history tally ask this
    before they treat a request as something to interrupt for.

    A request stays quiet only when its parent can be resolved. Unlinked
    workers always reach the person. Turning the setting on empties the set.
    The requests stay in canonical state either way.

    A request already marked ``quieted`` is included whatever the setting.
    """
    quieted = frozenset(request.key for request in state.requests if request.quieted)
    if subagent_asks_alert:
        return quieted
    from .agent_groups import resolve_agent_groups

    statuses = tuple(statuses)
    if resolution is None:
        resolution = resolve_agent_groups(statuses, now=(collected_at or datetime.now(timezone.utc)).timestamp())
    grouped_ids = set()
    observed_ids = set()
    for status in statuses:
        observed_ids.add((status.provider, status.agent_id.split(":", 2)[-1]))
        if status.is_subagent and status.agent_id not in resolution.unlinked_workers:
            parts = status.agent_id.split(":", 2)
            if len(parts) == 3 and parts[0] == status.provider:
                grouped_ids.add((status.provider, parts[2]))
    known_works = {work.key for work in state.works}
    worker_works = frozenset(
        work.key for work in state.works
        if (work.key.source_key.provider_id, work.key.work_id.value) in grouped_ids
        or (work.parent_key in known_works
            and (work.key.source_key.provider_id, work.key.work_id.value) not in observed_ids)
    )
    if not worker_works:
        return quieted
    return quieted | frozenset(
        request.key
        for request in state.requests
        if request.key.work_key in worker_works
    )


def quiet_waiting_worker_ids(
    statuses: Iterable[AgentStatus],
    settings: AgentMonitorSettings,
    *,
    live_request_keys: frozenset | None = None,
    resolution=None,
    collected_at: datetime | None = None,
) -> frozenset[str]:
    """The sub-agents that are blocked on a request which stays quiet.

    A worker with a hard ask whose request ``actionable_request`` keeps off
    the panel, banner and sound because worker asks are off. The parent row
    counts them (``sessions[].workers_waiting``) so the panel can say a
    worker is waiting; nothing else reads this, and nothing may light, sound
    or answer because of it.

    A stale status is not waiting on anyone. ``live_request_keys`` is the
    same set ``regate_actionable_attention`` takes: when the canonical state
    has moved a keyed request on (resolved, stale hold) the worker is no
    longer waiting either, and ``None`` (no state yet) leaves the status's
    own word standing.
    """
    from .agent_groups import resolve_agent_groups

    statuses = tuple(statuses)
    if resolution is None:
        resolution = resolve_agent_groups(statuses, now=(collected_at or datetime.now(timezone.utc)).timestamp())
    quiet: set[str] = set()
    for status in statuses:
        if status.agent_id in resolution.unlinked_workers:
            continue
        if status.stale or not status.is_hard_ask or actionable_request(status, settings):
            continue
        key = status.request_key
        if live_request_keys is not None and key is not None and key not in live_request_keys:
            continue
        quiet.add(status.agent_id)
    return frozenset(quiet)


def project_attention(
    snapshot: MonitorSnapshot,
    settings: AgentMonitorSettings,
    consumed_event_keys: tuple[str, ...] = (),
) -> AttentionProjection:
    """Purely project a fresh monitor snapshot into shared UI semantics."""
    consumed = frozenset(consumed_event_keys)
    collected_at = getattr(snapshot, "collected_at", datetime.now(timezone.utc))
    plausible_statuses = tuple(
        status
        for status in snapshot.statuses
        if bounded_age_seconds(collected_at, status.updated_at) != float("inf")
    )
    from .agent_groups import resolve_agent_groups

    all_statuses = (*plausible_statuses, *getattr(snapshot, "stale_statuses", ()))
    resolution = getattr(snapshot, "agent_group_resolution", None)
    if resolution is None:
        resolution = resolve_agent_groups(all_statuses, now=collected_at.timestamp())
    live_ids = {status.agent_id for status in plausible_statuses}
    needed_roots = {group.root_work_key for group in resolution.groups
                    if live_ids.intersection(group.members)}
    plausible_statuses = (*plausible_statuses, *(status for status in all_statuses
                          if status.agent_id in needed_roots - live_ids))
    rows = tuple(
        _project_row(status, settings, now=collected_at)
        for status in plausible_statuses
    )
    rows = _promote_delegating_parents(rows, resolution)
    rows = tuple(replace(
        row, unlinked_worker=row.agent_id in resolution.unlinked_workers,
        actionable=row.actionable or (row.agent_id in resolution.unlinked_workers and row.source_status.is_hard_ask
                                      and not row.source_status.ask_quieted),
        lifecycle_mode=LifecycleMode.WAITING if (row.agent_id in resolution.unlinked_workers
            and row.source_status.is_hard_ask and not row.source_status.ask_quieted) else row.lifecycle_mode,
    ) for row in rows)
    actionable = tuple(
        sorted(
            (row for row in rows if row.actionable),
            key=lambda row: (row.updated_at, row.agent_id),
        )
    )
    signals: list[TransientSignal] = []
    emitted = set(consumed)
    for status in plausible_statuses:
        event_key = stable_event_key(status)
        if not _is_failure_event(status) or not signals_failure(status, now=collected_at) or event_key in emitted:
            continue
        signals.append(
            TransientSignal(
                event_key=event_key,
                kind=SignalKind.FAILURE,
                repetitions=2,
                source_agent_id=status.agent_id,
                duration_seconds=(failure_signal_until(status) or collected_at.timestamp()) - collected_at.timestamp(),
            )
        )
        emitted.add(event_key)
    primary_rows = tuple(row for row in rows if not row.is_subagent)
    worker_rows = tuple(row for row in rows if row.is_subagent)
    representative = _representative_row(primary_rows, worker_rows)
    return AttentionProjection(
        lifecycle_mode=(
            representative.lifecycle_mode if representative is not None else LifecycleMode.IDLE
        ),
        actionable_attention=actionable,
        visible_rows=primary_rows,
        worker_rows=worker_rows,
        agent_group_resolution=resolution,
        transient_signals=tuple(signals),
        dominant_provider=(
            actionable[0].provider
            if actionable
            else representative.provider if representative is not None else None
        ),
        click_target_agent_id=actionable[0].agent_id if actionable else None,
    )


def _representative_row(
    primary_rows: tuple[ProjectedAgentRow, ...],
    worker_rows: tuple[ProjectedAgentRow, ...],
) -> ProjectedAgentRow | None:
    return min(
        _light_driver_candidates(primary_rows, worker_rows),
        key=lambda row: (
            _LIFECYCLE_PRIORITY[row.lifecycle_mode],
            -row.updated_at.timestamp(),
            row.agent_id,
        ),
        default=None,
    )


def settle_completed_for_lights(
    projection: AttentionProjection,
    *,
    now: datetime,
    glow_seconds: float = COMPLETED_GLOW_SECONDS,
) -> AttentionProjection:
    """The projection the LIGHTS paint: a completion glows briefly, then rests.

    Rows, the menu bar and the unseen-done badge keep the longer
    ``COMPLETED_RECENT_SECONDS`` memory; the strip does not. Every interactive
    turn ends in a Stop, and a two-minute whole-strip done green after each
    one read as "the strip is just green all the time" (2026-08-20, the owner's
    words). The settle lived on the aggregate mode alone, and the strip stopped
    reading the aggregate when it moved to this projection, so the bound was
    silently two minutes again. A completed row older than ``glow_seconds`` is
    Idle for the lights; anything still working, waiting or failed is
    untouched, so a live session always outranks a finished one.
    """

    if not isinstance(projection, AttentionProjection):
        return projection

    def settled(row: ProjectedAgentRow) -> ProjectedAgentRow:
        if row.lifecycle_mode is LifecycleMode.FAILED_VISIBLE:
            if row.is_subagent or row.failure_signal_until is None or now.timestamp() >= row.failure_signal_until:
                return replace(row, lifecycle_mode=LifecycleMode.IDLE, failure_signal_until=None)
            return row
        if row.lifecycle_mode is not LifecycleMode.COMPLETED_RECENTLY:
            return row
        if (now - row.updated_at).total_seconds() <= glow_seconds:
            return row
        return replace(row, lifecycle_mode=LifecycleMode.IDLE)

    visible = tuple(settled(row) for row in projection.visible_rows)
    workers = tuple(settled(row) for row in projection.worker_rows)
    if visible == projection.visible_rows and workers == projection.worker_rows:
        return projection
    representative = _representative_row(visible, workers)
    return replace(
        projection,
        lifecycle_mode=(
            representative.lifecycle_mode
            if representative is not None
            else LifecycleMode.IDLE
        ),
        visible_rows=visible,
        worker_rows=workers,
    )


def regate_actionable_attention(
    projection: AttentionProjection,
    live_request_keys: frozenset,
) -> AttentionProjection:
    """Demote asks the canonical state no longer holds live.

    The live projector's ``actionable`` flag is a status-level heuristic
    (mode + event); it cannot see that the reducer moved a request to
    STALE_HOLD or resolved it -- so a held ask kept pulsing "needs you"
    and restarting the escalation ramp while the canonical surfaces said
    otherwise. ``live_request_keys`` is the set of request keys the same
    snapshot's operator state still holds as live and user-actionable; a
    keyed row whose request is absent from it (stale-hold, resolved,
    expired, or evicted with its work) drops its actionable claim and its
    WAITING lifecycle. Keyless rows are left alone -- canonical cannot
    disprove an ask it never modelled.
    """
    if type(live_request_keys) is not frozenset:
        raise ValueError("invalid live request keys")

    def gated(row: ProjectedAgentRow) -> ProjectedAgentRow:
        if (
            not row.actionable
            or row.request_key is None
            or row.request_key in live_request_keys
        ):
            return row
        return replace(
            row,
            actionable=False,
            lifecycle_mode=_lifecycle_mode(row.source_status, False),
        )

    visible = tuple(gated(row) for row in projection.visible_rows)
    workers = tuple(gated(row) for row in projection.worker_rows)
    if visible == projection.visible_rows and workers == projection.worker_rows:
        return projection
    actionable = tuple(
        sorted(
            (row for row in (*visible, *workers) if row.actionable),
            key=lambda row: (row.updated_at, row.agent_id),
        )
    )
    representative = min(
        _light_driver_candidates(visible, workers),
        key=lambda row: (
            _LIFECYCLE_PRIORITY[row.lifecycle_mode],
            -row.updated_at.timestamp(),
            row.agent_id,
        ),
        default=None,
    )
    return AttentionProjection(
        lifecycle_mode=(
            representative.lifecycle_mode
            if representative is not None
            else LifecycleMode.IDLE
        ),
        actionable_attention=actionable,
        visible_rows=visible,
        worker_rows=workers,
        agent_group_resolution=projection.agent_group_resolution,
        transient_signals=projection.transient_signals,
        dominant_provider=(
            actionable[0].provider
            if actionable
            else representative.provider if representative is not None else None
        ),
        click_target_agent_id=actionable[0].agent_id if actionable else None,
    )


def mark_stale_asks(
    projection: AttentionProjection,
    *,
    now_epoch: float,
    stale_after_seconds: float = ASK_MAY_BE_STALE_SECONDS,
) -> AttentionProjection:
    """Flag the asks that have waited past the "may be stale" mark.

    Only the flag changes: the row stays WAITING and actionable, so every
    surface still shows an ask. Pure -- ``now_epoch`` is passed in.
    """
    if type(projection) is not AttentionProjection:
        return projection

    def marked(row: ProjectedAgentRow) -> ProjectedAgentRow:
        if not row.actionable or row.lifecycle_mode is not LifecycleMode.WAITING:
            return row
        standing = ask_standing(
            opened_at_epoch=row.updated_at.timestamp(),
            last_activity_epoch=row.updated_at.timestamp(),
            now_epoch=now_epoch,
            process_alive=True,
            stale_after_seconds=stale_after_seconds,
        )
        stale = row.source_status.restored_ask or standing is not AskStanding.CURRENT
        return row if stale == row.ask_may_be_stale else replace(row, ask_may_be_stale=stale)

    visible = tuple(marked(row) for row in projection.visible_rows)
    workers = tuple(marked(row) for row in projection.worker_rows)
    if visible == projection.visible_rows and workers == projection.worker_rows:
        return projection
    by_id = {row.agent_id: row for row in (*visible, *workers)}
    actionable = tuple(
        by_id.get(row.agent_id, row) for row in projection.actionable_attention
    )
    return replace(
        projection,
        visible_rows=visible,
        worker_rows=workers,
        actionable_attention=actionable,
    )


_PROMOTABLE_PARENT_LIFECYCLES = frozenset(
    {
        LifecycleMode.IDLE,
        LifecycleMode.COMPLETED_RECENTLY,
        LifecycleMode.UNKNOWN,
    }
)


def _promote_delegating_parents(
    rows: tuple[ProjectedAgentRow, ...],
    resolution,
) -> tuple[ProjectedAgentRow, ...]:
    """A main whose sub-agents are still working IS still working.

    Claude fires Stop the moment the main turn ends, even mid-delegation:
    a live ledger showed a session "completed" for 30+ minutes while its
    workers streamed tool events under it (2026-08-27, owner report --
    three mains running, the count said one). Only quiet lifecycles are
    promoted: an ask keeps asking, a failure stays named. The promotion
    ends by itself when the children finish or go stale, the same
    self-healing shape as the silence clock. The row's status mode is
    relabeled Working so the dropdown tells the same story as the light.
    """
    active_ids = {row.agent_id for row in rows if row.lifecycle_mode is LifecycleMode.ACTIVE}
    delegating_parent_ids = {group.root_work_key for group in resolution.groups
                             if active_ids.intersection(set(group.members) - {group.root_work_key})}
    if not delegating_parent_ids:
        return rows
    return tuple(
        replace(
            row,
            lifecycle_mode=LifecycleMode.ACTIVE,
            source_status=replace(
                row.source_status,
                mode=AgentMode.WORKING,
            ),
        )
        if (
            not row.is_subagent
            and row.agent_id in delegating_parent_ids
            and row.lifecycle_mode in _PROMOTABLE_PARENT_LIFECYCLES
        )
        else row
        for row in rows
    )


def light_signal_row(row: ProjectedAgentRow) -> ProjectedAgentRow:
    if row.lifecycle_mode is LifecycleMode.FAILED_VISIBLE and (
        row.is_subagent or row.unlinked_worker or row.failure_signal_until is None
    ):
        return replace(row, lifecycle_mode=LifecycleMode.IDLE)
    return row


def _light_driver_candidates(
    primary_rows: tuple[ProjectedAgentRow, ...],
    worker_rows: tuple[ProjectedAgentRow, ...],
) -> tuple[ProjectedAgentRow, ...]:
    """Which rows may decide what the light says.

    Main agents, and a main agent always outranks a worker however urgent
    the worker is. Choosing the most urgent row over EVERY depth is what
    handed the entire light language to a Task worker -- a live snapshot's
    representative was ``claude:agent:a70f42924b7bb211d``, so 35 busy
    workers under an idle main made the strip announce "working" about
    something the user cannot see, click, or answer.

    Workers are considered only when there is no main agent at all. That
    is the orphaned-worker case the mailbox already surfaces as one
    "Background agents" row: a worker blocked with nobody above it is
    still the only thing happening, and going dark would be a worse lie
    than naming it.
    """
    return tuple(light_signal_row(row) for row in (primary_rows or worker_rows))


def _project_row(
    status: AgentStatus,
    settings: AgentMonitorSettings,
    *,
    now: datetime | None = None,
) -> ProjectedAgentRow:
    actionable = actionable_request(status, settings)
    return ProjectedAgentRow(
        agent_id=status.agent_id,
        provider=status.provider,
        display_name=status.display_name,
        lifecycle_mode=_lifecycle_mode(status, actionable, now=now),
        actionable=actionable,
        is_subagent=status.is_subagent,
        updated_at=status.updated_at,
        source_status=status,
        failure_signal_until=failure_signal_until(status) if now is not None and signals_failure(status, now=now) else None,
        work_key=status.work_key,
        request_key=status.request_key,
    )


def _lifecycle_mode(
    status: AgentStatus,
    actionable: bool,
    *,
    now: datetime | None = None,
) -> LifecycleMode:
    if actionable:
        return LifecycleMode.WAITING
    if ended_without_failure(status):
        return LifecycleMode.IDLE
    if status.mode in {
        AgentMode.WORKING,
        AgentMode.TOOL_RUNNING,
        AgentMode.LONG_TASK_PROGRESS,
    }:
        return LifecycleMode.ACTIVE
    if status.mode == AgentMode.BLOCKED_ERROR:
        return LifecycleMode.FAILED_VISIBLE
    if status.mode == AgentMode.COMPLETED:
        # Done is a MOMENT: past the recent window the row settles to
        # the idle whisper instead of holding the done green until
        # collector staleness or the presence horizon.
        if (
            now is not None
            and (now - status.updated_at).total_seconds()
            > COMPLETED_RECENT_SECONDS
        ):
            return LifecycleMode.IDLE
        return LifecycleMode.COMPLETED_RECENTLY
    if status.mode in {AgentMode.IDLE_READY, AgentMode.ENDED_UNCONFIRMED}:
        # Ended-unconfirmed is a whisper, never a signal: the session is
        # probably over and nobody said so -- no light language for that
        # beyond the idle floor.
        return LifecycleMode.IDLE
    return LifecycleMode.UNKNOWN


def _is_failure_event(status: AgentStatus) -> bool:
    return (
        not status.stale
        and not status.is_capacity_limited
        and status.event_name in _FAILURE_EVENTS
    )


def _semantic_event_name(status: AgentStatus) -> str:
    if status.event_name == "PostToolUseFailure" or (
        status.event_name == "PostToolUse" and status.mode == AgentMode.BLOCKED_ERROR
    ):
        return "PostToolUseFailure"
    return status.event_name
