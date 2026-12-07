from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, replace
from datetime import datetime

from .freshness import is_recent
from .models import AgentMode, AgentStatus
from .operator_state import CanonicalOperatorEvent, CanonicalWorkTruth, TransitionKind
from .provider_facts import WorkKey

COMPLETION_NOTIFY_FRESHNESS_SECONDS = 120.0

# How long a silent sub-agent keeps holding its parent's completion open.
# Generous enough to cover a genuinely long-running worker between events,
# short enough that one reaped worker cannot mute a parent for the rest of
# the session. The staleness flag alone is not enough here: it defaults to
# an hour, and an hour of suppressed completions reads as "it's broken".
SUBAGENT_HOLD_SECONDS = 300.0

_ACTIVE_MODES = frozenset(
    {
        AgentMode.WORKING,
        AgentMode.TOOL_RUNNING,
        AgentMode.LONG_TASK_PROGRESS,
        AgentMode.WAITING_FOR_INPUT,
        AgentMode.BLOCKED_ERROR,
    }
)

# The two modes that are news in their own right rather than progress: the
# agent stopped and wants the owner, or it stopped and cannot continue.
ATTENTION_TRANSITION_MODES = (
    AgentMode.WAITING_FOR_INPUT,
    AgentMode.BLOCKED_ERROR,
)


@dataclass(frozen=True)
class CompletionBatch:
    statuses: tuple[AgentStatus, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.statuses)


def completion_events(
    events: tuple[CanonicalOperatorEvent, ...],
) -> tuple[CanonicalOperatorEvent, ...]:
    """Return unique canonical completion edges in semantic-key order."""
    if type(events) is not tuple or not all(
        type(event) is CanonicalOperatorEvent for event in events
    ):
        raise ValueError("invalid canonical operator events")
    selected = {
        event.key: event
        for event in events
        if event.kind is TransitionKind.COMPLETED
    }
    return tuple(event for _key, event in sorted(selected.items()))


def canonical_current_statuses(
    statuses: Sequence[AgentStatus],
) -> dict[str, AgentStatus]:
    """Return one main-session row per agent for transition detection.

    A worker can keep its completed parent visible as working. The parent
    still has the same stop, even after the worker finishes.
    """
    current_by_agent: dict[str, AgentStatus] = {}
    for status in statuses:
        if not status.agent_id or status.is_subagent:
            continue
        existing = current_by_agent.get(status.agent_id)
        status_key = (
            status.updated_at,
            status.mode != AgentMode.COMPLETED,
            status.event_name == "SessionEnd",
            status.event_name,
        )
        if existing is None or status_key > (
            existing.updated_at,
            existing.mode != AgentMode.COMPLETED,
            existing.event_name == "SessionEnd",
            existing.event_name,
        ):
            current_by_agent[status.agent_id] = status
    current = {}
    for agent_id, status in sorted(current_by_agent.items()):
        completed_at = status.delegated_completion_at
        current[agent_id] = (
            replace(status, mode=AgentMode.COMPLETED, updated_at=completed_at, delegated_completion_at=None)
            if completed_at is not None
            else status
        )
    return current


_RUNNING_WORKER_MODES = frozenset({
    AgentMode.WORKING, AgentMode.TOOL_RUNNING,
    AgentMode.WAITING_FOR_INPUT, AgentMode.LONG_TASK_PROGRESS,
})


def worker_completion_times(
    statuses: Sequence[AgentStatus],
    *,
    allow_stale_for: Set[str] = frozenset(),
    works: Mapping[WorkKey, CanonicalWorkTruth] | None = None,
) -> dict[str, list[tuple[float, float]]]:
    """Start and end (or silence deadline) of each parent's workers."""
    times: dict[str, list[tuple[float, float]]] = {}
    for status in statuses:
        parent = status.parent_agent_id
        if not status.is_subagent or not parent:
            continue
        running = status.mode in _RUNNING_WORKER_MODES
        if running and status.stale and parent not in allow_stale_for:
            continue
        # An inferred end retains the worker's last activity stamp. The
        # five-minute worker lease still sets when its parent became ready.
        inferred_end = status.mode is AgentMode.ENDED_UNCONFIRMED and status.event_name not in {
            "Interrupt", "StopUnconfirmed", "SessionEnd",
        }
        work = works.get(status.work_key) if works is not None and status.work_key is not None else None
        last_activity = status.updated_at.timestamp() if work is None else work.watermark.occurred_at_epoch
        began = work.turn_started_at_epoch if work is not None else None
        # Old snapshots may have saved the replay time as the worker's start.
        began = began if began is not None and began <= last_activity else 0.0
        deadline = last_activity + (SUBAGENT_HOLD_SECONDS if running or inferred_end else 0)
        times.setdefault(parent, []).append((began, deadline))
    return times


def worker_ready_at(
    workers: Mapping[str, Sequence[tuple[float, float]]], agent_id: str, stopped_at: float,
) -> float:
    """Only workers that started by this Stop can keep it waiting."""
    return max((end for began, end in workers.get(agent_id, ()) if began <= stopped_at), default=0.0)


def detect_attention_transitions(
    previous_modes: Mapping[str, AgentMode],
    statuses: Sequence[AgentStatus],
    now: datetime,
) -> tuple[AgentStatus, ...]:
    """Main sessions that JUST entered an attention mode, in agent order.

    The same edge discipline the rest of this file uses, for the same
    reasons. A session whose previous mode is unknown never fires: on launch
    every live session would otherwise arrive as fresh news, so a restart
    would manufacture a "while you were away" list out of state that was
    simply already true. And a mode that has not changed never re-fires, so
    a session sitting on an unanswered question is recorded once, not on
    every poll for as long as it waits.

    Two consecutive questions from one session therefore record once. That
    is deliberate: the first is still unanswered, it is still on the mailbox
    rung showing its current text, and a ledger that re-listed it every time
    the agent re-prompted would bury everything else.

    Sub-agents cannot appear here -- ``canonical_current_statuses`` drops
    them before this ever sees a row.
    """
    current_by_agent = canonical_current_statuses(statuses)
    selected: dict[str, AgentStatus] = {}
    for agent_id, status in current_by_agent.items():
        if status.mode not in ATTENTION_TRANSITION_MODES:
            continue
        previous = previous_modes.get(agent_id)
        if previous is None or previous == status.mode:
            continue
        if not is_recent(
            now,
            status.updated_at,
            COMPLETION_NOTIFY_FRESHNESS_SECONDS,
        ):
            continue
        selected[agent_id] = status
    return tuple(selected[agent_id] for agent_id in sorted(selected))


def detect_completion_batch(
    previous_modes: Mapping[str, AgentMode],
    statuses: Sequence[AgentStatus],
    now: datetime,
    *,
    held: set[str] | None = None,
    still_waiting: Set[str] = frozenset(),
    confirmed: Set[str] = frozenset(),
    ready_times: Mapping[str, float] | None = None,
) -> CompletionBatch:
    """Return fresh main-session active-to-completed transitions.

    "Done" means the MAIN agent is finished and nothing it spawned is
    still working -- the owner's definition, and the one that keeps a
    celebration meaningful instead of firing on every turn boundary
    while a hundred workers keep running.
    """
    current_by_agent = canonical_current_statuses(statuses)
    if ready_times is None:
        workers = worker_completion_times(statuses, allow_stale_for=(held or frozenset()) | confirmed)
        ready_times = {
            agent_id: worker_ready_at(workers, agent_id, status.updated_at.timestamp())
            for agent_id, status in current_by_agent.items() if status.mode is AgentMode.COMPLETED
        }
    busy_parents = {parent for parent, at in ready_times.items() if at > now.timestamp()} | still_waiting
    next_held: set[str] = set()

    eligible_by_agent: dict[str, AgentStatus] = {}
    for status in current_by_agent.values():
        if (
            status.mode != AgentMode.COMPLETED
            or status.event_name == "SessionEnd"
        ):
            continue
        was_held = held is not None and status.agent_id in held
        if not was_held and status.agent_id not in confirmed and (
            status.session_ended
            or previous_modes.get(status.agent_id) not in _ACTIVE_MODES
            or not is_recent(now, status.updated_at, COMPLETION_NOTIFY_FRESHNESS_SECONDS)
        ):
            continue
        if status.agent_id in busy_parents:
            next_held.add(status.agent_id)
            continue
        eligible_by_agent[status.agent_id] = status
    if held is not None:
        held.clear()
        held.update(next_held)
    return CompletionBatch(
        statuses=tuple(
            eligible_by_agent[agent_id] for agent_id in sorted(eligible_by_agent)
        )
    )
