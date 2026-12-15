"""Where finished work enters the outcome record, and who may read it back.

The daemon hands every refreshed snapshot to ``capture``. It picks the local
completions nobody has recorded yet, replaces their identities with digests and
leaves the write to the daemon's persistence thread, so a slow disk never holds
a refresh. With tracking off it reads one attribute and returns.

The four ``outcomes_*`` commands (docs/CORE-PROTOCOL.md, "Outcomes") run on the
socket's read lane. ``OutcomeStore`` keeps the record and ``build_report`` does
the arithmetic. This module adds the local token total and the refusal codes.
It also keeps one reading of the open report, so a client that pages through
the rows makes the store read its records once.
"""

from __future__ import annotations

import hashlib
import json
import math
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

from .agent_groups import resolve_agent_groups
from .clear_agents import CompletionPresentationKey, completion_presentation_key
from .collector import agent_status_from_canonical_work
from .core_server import CommandError
from .models import AgentMode, AgentStatus
from .operator_state import PRESENCE_HORIZON_SECONDS, CanonicalOperatorEvent, CanonicalWorkTruth, TransitionKind
from .outcome_report import build_report, page_of
from .outcome_store import MAX_COMPLETIONS, OutcomeStore, OutcomeUnavailable
from .provider_adapters import hook_watermark_ends_session
from .provider_facts import SourceFreshness, WorkKey

OUTCOMES_FILE_NAME: Final = "outcomes.sqlite3"
#: Completions waiting for a disk that refuses writes. The oldest go first.
MAX_PENDING: Final = 512
PRUNE_SECONDS: Final = 3600.0
#: The refusals the store and the report may name (CORE-PROTOCOL.md, "Errors").
ERROR_CODES: Final = frozenset(
    {"invalid_args", "invalid_value", "not_found", "conflict", "refused", "disabled", "unavailable"}
)
UNAVAILABLE_MESSAGE: Final = "the outcome store could not be read or written"
#: A kept reading is never served once it is this old.
READING_SECONDS: Final = 60.0
#: The most rows a kept reading holds. The store keeps no more completions.
MAX_READING_ROWS: Final = MAX_COMPLETIONS
READING_GONE: Final = "that reading is gone. Read again from the first row."
_STOP_EVENTS: Final = frozenset({"Stop", "SubagentStop"})


@dataclass(frozen=True, slots=True)
class FinishedWork:
    """One exact local completion. ``parent`` is a worker's main session.

    ``began`` is when a main session's turn began, or None when its own
    completion event gives no reliable start. ``turn`` is when the turn began
    if nothing here shows that this Stop is the first one for it. Neither
    timestamp contributes to the identity of the completion.
    """

    key: CompletionPresentationKey
    provider: str
    parent: str | None = None
    began: float | None = field(default=None, compare=False)
    turn: float | None = field(default=None, compare=False)

    def digests(self) -> tuple[str, str, str | None]:
        """The completion, its session and its parent's session, as digests."""
        source = self.key.source_key
        return (
            _digest(
                "completion", source.provider_id, source.adapter_id, source.source_instance_id,
                source.capability_id, self.key.agent_id, self.key.event_name, self.key.completed_at_epoch,
            ),
            _digest("session", self.key.agent_id),
            None if self.parent is None else _digest("session", self.parent),
        )


@dataclass(frozen=True, slots=True)
class _Reading:
    """One open report with every row, kept for the pages after the first.

    It holds only what ``outcomes_report`` sends, so no alias, history or
    session digest stays in memory with it.
    """

    token: str
    made: float
    document: dict[str, Any]  # every field but the rows
    rows: list[dict[str, Any]]


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def _ran_elsewhere(status: AgentStatus) -> bool:
    """A peer's row, or one the cloud door admitted, whatever its sender calls itself."""
    return (
        status.cloud_ingested or status.agent_id.startswith("remote:")
        or (status.origin or "").casefold().endswith(" cloud")
    )


def _stopped_row(status: AgentStatus, snapshot: object) -> AgentStatus | None:
    """``status`` carrying the stamp of its own Stop, or None without one.

    Two rows read as completed with another stamp. Teardown re-dates the row to
    ``SessionEnd``, also for a session that never stopped. A T3 Code row is
    dated by its thread, which a rename moves. The hook's own truth has the
    Stop in both cases, so one completion keeps one key.
    """
    work_key = status.work_key
    if work_key is None:
        return None
    from_hooks = work_key.source_key.adapter_id == "hooks"
    if from_hooks and not status.session_ended and status.event_name in _STOP_EVENTS:
        return status
    for work in getattr(getattr(snapshot, "operator_state", None), "works", ()):
        if from_hooks:
            if work.key == work_key:
                break
        elif (
            work.key.source_key.adapter_id == "hooks"
            and status.agent_id.endswith(f":{work.key.work_id.value}")
            and agent_status_from_canonical_work(work).agent_id == status.agent_id
        ):
            break
    else:
        return None
    row = replace(agent_status_from_canonical_work(work), agent_id=status.agent_id)
    if not row.session_ended:
        return row if row.mode is AgentMode.COMPLETED else None
    stopped_at = max(
        (
            event.occurred_at_epoch for event in getattr(snapshot, "operator_events", ())
            if event.kind is TransitionKind.COMPLETED and not event.cloud_ingested and event.subject_key == work.key
            and not hook_watermark_ends_session(event.key.provider_watermark)
        ),
        default=None,
    )
    if stopped_at is None:
        return None
    return replace(
        row, mode=AgentMode.COMPLETED, event_name="Stop", session_ended=False,
        updated_at=datetime.fromtimestamp(stopped_at, timezone.utc),
    )


def _turn_start(stopped: AgentStatus, completed_at: float, snapshot: object) -> float | None:
    """When the turn behind this exact completion began, or None.

    Only the canonical event for the same work and the same time can say so.
    """
    began: set[object] = set()
    others: list[float] = []
    for event in getattr(snapshot, "operator_events", ()):
        if (
            event.kind is not TransitionKind.COMPLETED or event.subject_key != stopped.work_key
            or hook_watermark_ends_session(event.key.provider_watermark)
        ):
            continue
        # A row's time went through a datetime, which keeps microseconds.
        at = datetime.fromtimestamp(event.occurred_at_epoch, timezone.utc).timestamp()
        if at == completed_at:
            began.add(event.began_at_epoch)
        else:
            others.append(at)
    if len(began) != 1:
        return None
    [start] = began
    if type(start) not in (int, float) or not math.isfinite(start) or not 0 <= start < completed_at:
        return None
    # A resumed session can stop again without a new turn. Its event then
    # repeats the start of the turn that had already finished.
    return None if any(start < at < completed_at for at in others) else float(start)


def _stops(snapshot: object) -> dict[WorkKey, list[CanonicalOperatorEvent]]:
    """Each work's Stops in this snapshot, oldest first. A teardown is not one."""
    found: dict[WorkKey, list[CanonicalOperatorEvent]] = {}
    for event in getattr(snapshot, "operator_events", ()):
        if (
            event.kind is TransitionKind.COMPLETED and type(event.subject_key) is WorkKey
            and not hook_watermark_ends_session(event.key.provider_watermark)
        ):
            found.setdefault(event.subject_key, []).append(event)
    for events in found.values():
        events.sort(key=lambda event: event.occurred_at_epoch)
    return found


def _first_stop(
    stopped: AgentStatus, work: CanonicalWorkTruth | None, events: Iterable[CanonicalOperatorEvent],
) -> tuple[AgentStatus, float | None]:
    """The row dated by the Stop that finished its turn, and its unproven turn.

    A Stop that arrives twice moves the row's date and emits no second event.
    When this snapshot has the turn's event, its time is the completion. When
    it does not, the turn's start goes with the row and the store looks for a
    completion it already has.
    """
    turn = None if work is None else work.turn_started_at_epoch
    at = {datetime.fromtimestamp(event.occurred_at_epoch, timezone.utc): event for event in events}
    if turn is None or stopped.updated_at in at:
        return stopped, None
    same = [when for when, event in at.items() if event.began_at_epoch == turn and when < stopped.updated_at]
    return (replace(stopped, updated_at=max(same)), None) if same else (stopped, turn)


def _earlier_turns(
    work: CanonicalWorkTruth, agent_id: str, events: Iterable[CanonicalOperatorEvent], snapshot: object,
) -> list[FinishedWork]:
    """Turns of one main session that finished before its current turn began.

    The row shows only the latest turn. An event counts here when it is fresh,
    names its own start and is no later than the current turn's start. Stops
    that repeat one start are one turn, and the last of them finished it.
    """
    current = work.turn_started_at_epoch
    if current is None:
        return []
    turns: dict[float, CanonicalOperatorEvent] = {}
    for event in events:
        start, at = event.began_at_epoch, event.occurred_at_epoch
        if (
            event.source_freshness is SourceFreshness.FRESH and not event.history_only and not event.cloud_ingested
            and type(start) in (int, float) and 0 <= start < at <= current
        ):
            turns[start] = event
    found = []
    for start, event in turns.items():
        row = replace(
            agent_status_from_canonical_work(work), agent_id=agent_id, mode=AgentMode.COMPLETED,
            event_name="Stop", session_ended=False,
            updated_at=datetime.fromtimestamp(event.occurred_at_epoch, timezone.utc),
        )
        key = completion_presentation_key(row)
        if key is not None:
            began = _turn_start(row, key.completed_at_epoch, snapshot)
            found.append(FinishedWork(key, row.provider, began=began, turn=start))
    return found


def finished_work(snapshot: object) -> tuple[FinishedWork, ...]:
    """The exact local completions in one snapshot, main sessions first.

    A main session's earlier turns come from the snapshot's own events, before
    the turn its row shows. A worker is listed only when the roster proves
    which local main session it ran for. An unlinked worker is left out.
    """
    rows = (*getattr(snapshot, "statuses", ()), *getattr(snapshot, "stale_statuses", ()))
    roster = {row.agent_id for row in rows}
    local = {row.agent_id: row for row in rows if not _ran_elsewhere(row)}
    done = [row for row in local.values() if row.mode is AgentMode.COMPLETED and not row.is_capacity_limited]
    stops = _stops(snapshot)
    if not done and not stops:
        return ()
    works = {work.key: work for work in getattr(getattr(snapshot, "operator_state", None), "works", ())}
    resolution = getattr(snapshot, "agent_group_resolution", None)
    if resolution is None:
        resolution = resolve_agent_groups(rows, now=snapshot.collected_at.timestamp())
    root_of = {member: group.root_work_key for group in resolution.groups for member in group.members}
    mains: list[FinishedWork] = []
    workers: list[FinishedWork] = []
    for work_key, events in stops.items():
        work = works.get(work_key)
        if (
            work is None or work_key.source_key.adapter_id != "hooks" or work.cloud_ingested
            or work.parent_key is not None or work.cursor_worker
        ):
            continue
        canonical = agent_status_from_canonical_work(work)
        agent_id = canonical.agent_id
        if agent_id in local and root_of.get(agent_id) == agent_id:
            mains.extend(_earlier_turns(work, agent_id, events, snapshot))
        elif (
            agent_id not in roster and not canonical.is_subagent and not _ran_elsewhere(canonical)
            and not canonical.is_capacity_limited and canonical.event_name == "Stop"
            and not canonical.session_ended
            and (snapshot.collected_at - canonical.updated_at).total_seconds() > PRESENCE_HORIZON_SECONDS
        ):
            # The collector omits hour-old sessions from presence. A newly
            # delivered Stop still proves the turn at its original stamp.
            key = completion_presentation_key(canonical)
            if key is not None and any(
                event.source_freshness is SourceFreshness.FRESH and not event.history_only
                and not event.cloud_ingested
                and datetime.fromtimestamp(event.occurred_at_epoch, timezone.utc) == canonical.updated_at
                for event in events
            ):
                began = _turn_start(canonical, key.completed_at_epoch, snapshot)
                mains.append(FinishedWork(key, canonical.provider, began=began))
    for row in done:
        root = root_of.get(row.agent_id)
        if root not in local:
            continue
        stopped = _stopped_row(row, snapshot)
        # A T3 Code row does not say that the cloud door sent its Stop.
        if stopped is None or _ran_elsewhere(stopped):
            continue
        stopped, turn = _first_stop(stopped, works.get(stopped.work_key), stops.get(stopped.work_key, ()))
        key = completion_presentation_key(stopped)
        if key is None:
            continue
        if root == row.agent_id:
            began = _turn_start(stopped, key.completed_at_epoch, snapshot)
            mains.append(FinishedWork(key, row.provider, began=began, turn=turn))
        else:
            workers.append(FinishedWork(key, row.provider, root, turn=turn))
    # A session closed during a later turn is dated by the same Stop twice.
    return tuple(dict.fromkeys((*mains, *workers)))


class OutcomeRuntime:
    """One daemon's outcome record: queued captures and the four commands."""

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], float] = time.time,
        log: Callable[[str], None] = lambda _line: None,
        tokens: Callable[[float, float, float], tuple[int | None, str]] | None = None,
    ) -> None:
        self.path = Path(path)
        self._clock = clock
        self._log = log
        self._tokens = tokens
        # Store calls come from the persistence thread and the read lane.
        self._store_lock = threading.RLock()
        self._pending_lock = threading.Lock()
        self._pending: dict[FinishedWork, None] = {}
        self._seen: frozenset[FinishedWork] = frozenset()
        self._snapshot: object = None
        self._prune_at = 0.0
        self._last_failure: str | None = None
        # At most one, and only under the store's lock.
        self._reading: _Reading | None = None
        # Opened by the first write or command, so a refresh never waits for it.
        self._store: OutcomeStore | None = None

    # -- capture: the refresh path ----------------------------------------------

    def capture(self, snapshot: object, submit: Callable[[Callable[[], None]], object]) -> None:
        """Queue what newly finished. Never raises and never touches the disk."""
        try:
            self._capture(snapshot, submit)
        except Exception as error:
            self._note_failure("capture", error)

    def _capture(self, snapshot: object, submit: Callable[[Callable[[], None]], object]) -> None:
        store = self._store
        now = self._clock()
        prune_due = not 0.0 < self._prune_at - now <= PRUNE_SECONDS
        if store is None or not store.enabled:
            # Nothing is compared while tracking is off, so no snapshot is kept.
            self._snapshot, self._seen = None, frozenset()
        elif snapshot is not None and snapshot is not self._snapshot:
            finished = finished_work(snapshot)
            # A stamp ahead of the clock waits until the clock reaches it.
            current = [work for work in finished if work.key.completed_at_epoch <= now]
            with self._pending_lock:
                for work in current:
                    if work not in self._seen:
                        self._pending[work] = None
                while len(self._pending) > MAX_PENDING:
                    del self._pending[next(iter(self._pending))]
            self._seen = frozenset(current)
            self._snapshot = snapshot if len(current) == len(finished) else None
        if prune_due or self._pending or self._expired_reading(now):
            submit(self.write_pending)

    def _expired_reading(self, now: float) -> bool:
        # The refresh only schedules cleanup. The writer checks again under
        # the lock before releasing a potentially large list of task rows.
        reading = self._reading
        return reading is not None and not 0 <= now - reading.made < READING_SECONDS

    def write_pending(self) -> None:
        """Record what is queued, then drop what retention no longer keeps."""
        with self._store_lock:
            try:
                store = self._record_pending()
                now = self._clock()
                if self._expired_reading(now):
                    self._reading = None
                if not 0.0 < self._prune_at - now <= PRUNE_SECONDS:
                    store.prune(now=now)
                    self._prune_at = now + PRUNE_SECONDS
                self._last_failure = None
            except (OSError, ValueError, sqlite3.Error) as error:
                # Still queued: the next refresh offers it again.
                self._reading = None
                self._note_failure("write", error)

    def _record_pending(self) -> OutcomeStore:
        store = self._opened()
        with self._pending_lock:
            queued = tuple(self._pending)
        for work in queued:
            key, session, parent = work.digests()
            try:
                store.observe(
                    key=key, session=session, provider=work.provider,
                    at=work.key.completed_at_epoch, now=self._clock(), parent=parent, began=work.began,
                    turn=work.turn,
                )
            except ValueError as error:
                self._note_failure("capture", error)
            with self._pending_lock:
                self._pending.pop(work, None)
        return store

    def _opened(self) -> OutcomeStore:
        if self._store is None:
            self._store = OutcomeStore(self.path)
        return self._store

    def _note_failure(self, what: str, error: Exception) -> None:
        """One line per kind of failure. An error's text can name a path."""
        failure = f"core: outcomes {what} failed: {error.__class__.__name__}"
        if failure != self._last_failure:
            self._last_failure = failure
            self._log(failure)

    # -- commands: the read lane ------------------------------------------------

    def _run(self, work: Callable[[OutcomeStore, float], dict[str, Any]]) -> dict[str, Any]:
        with self._store_lock:
            try:
                # What finished before this command is part of its answer.
                store = self._record_pending()
                now = self._clock()
                if self._expired_reading(now):
                    self._reading = None
                return work(store, now)
            except ValueError as error:
                raise _refusal(error) from error
            except (OSError, sqlite3.Error) as error:
                self._reading = None
                self._note_failure("command", error)
                # The store's own words name no path. SQLite's might.
                said = str(error) if isinstance(error, OutcomeUnavailable) else UNAVAILABLE_MESSAGE
                raise CommandError("unavailable", said) from None

    def configure(self, args: Mapping[str, Any]) -> dict[str, Any]:
        def change(store: OutcomeStore, now: float) -> dict[str, Any]:
            try:
                return store.configure(dict(args), now=now)
            finally:
                if args:
                    # Rows the person deleted, or stopped tracking, are not paged out of memory afterwards.
                    self._reading = None

        return self._run(change)

    def decide(self, args: Mapping[str, Any]) -> dict[str, Any]:
        return self._run(lambda store, now: store.decide(dict(args), now=now))

    def report(self, args: Mapping[str, Any], *, private: bool, roster: Iterable[object] = ()) -> dict[str, Any]:
        """The report, or the review when ``private``.

        ``roster`` is the session rows of the last published ``state``. A
        review names the one that produced a task's latest attempt as the
        row's ``live_session``. The ids are compared and then dropped.
        """
        if not private and "queue" in args:
            raise CommandError("invalid_args", "queue belongs to outcomes_review")
        token = args.get("reading")
        if token is not None:
            if private or type(token) is not str:
                raise CommandError("invalid_args", "reading is a token from outcomes_report")
            return self._run(lambda _store, _now: self._kept_page(token, dict(args)))
        # Only a first page of rows starts a reading.
        first = not private and args.get("rows") is True and not args.get("offset")

        def build(store: OutcomeStore, now: float) -> dict[str, Any]:
            document = build_report(store.snapshot(now=now), dict(args), now=now, private=private, every_row=first)
            if first:
                return self._first_page(document, dict(args), now)
            if private and store.enabled:
                listed = _local_mains(roster)
                latest = store.latest_sessions(listed.keys())
                for row in document["rows"]:
                    session = listed.get(latest.get(row["id"], ""))
                    if session is not None:
                        row["live_session"] = session
            return document

        document = self._run(build)
        if private and (args.get("queue") is True or args.get("scope") is not None):
            return document  # The Review list shows no token total.
        # Outside the store's lock: the index may make a reader wait.
        resources = self._resources(document)
        reading = self._reading
        if reading is not None and reading.token == document.get("reading"):
            reading.document["resources"] = resources
        return {**document, "resources": resources}

    def _first_page(self, document: dict[str, Any], args: dict[str, Any], now: float) -> dict[str, Any]:
        """The first page of ``document``, which holds every row.

        The rest is kept as the one reading when rows remain after the page.
        """
        rows = document.pop("rows")
        _, limit = page_of(args)
        if limit < len(rows) <= MAX_READING_ROWS:
            document["reading"] = secrets.token_hex(16)
            self._reading = _Reading(document["reading"], now, document, rows)
        return {**document, "rows": rows[:limit]}

    def _kept_page(self, token: str, args: dict[str, Any]) -> dict[str, Any]:
        """One page of the kept reading. The store is not read."""
        reading = self._reading
        if reading is None or token != reading.token:
            raise CommandError("not_found", READING_GONE)
        offset, limit = page_of(args)
        rows = reading.rows[offset : offset + limit]
        if offset + len(rows) >= len(reading.rows):
            self._reading = None  # Every row has been sent.
        return {**reading.document, "rows": rows, "offset": offset}

    def _resources(self, document: Mapping[str, Any]) -> dict[str, Any]:
        """The Mac's token total for the report's dates. Never a task's share."""
        tokens: int | None = None
        status = "unavailable"
        if self._tokens is not None:
            try:
                zone = ZoneInfo(document["timezone"])
                start = datetime.combine(date.fromisoformat(document["start"]), datetime.min.time(), zone)
                after = date.fromisoformat(document["end"]) + timedelta(days=1)
                end = datetime.combine(after, datetime.min.time(), zone)
                tokens, status = self._tokens(start.timestamp(), end.timestamp(), document["as_of"])
            except Exception as error:
                self._note_failure("token total", error)
                tokens, status = None, "unavailable"
        return {"processed_tokens": tokens if status == "ready" else None, "status": status}


def without_cloud_rows(roster: Iterable[object], snapshot: object) -> list[object]:
    """``roster`` without the sessions ``snapshot`` knows the cloud door reported.

    A ``state.sessions`` row carries only the label its sender chose.
    """
    rows = (*getattr(snapshot, "statuses", ()), *getattr(snapshot, "stale_statuses", ()))
    cloud = {row.agent_id for row in rows if row.cloud_ingested}
    return [row for row in roster if not (isinstance(row, Mapping) and row.get("id") in cloud)]


def _local_mains(roster: Iterable[object]) -> dict[str, str]:
    """The id of each main session on this Mac in ``roster``, by its digest.

    ``roster`` is ``state.sessions``. A worker, a peer's row and a cloud row
    are left out, and so is a digest that two rows share.
    """
    found: dict[str, str | None] = {}
    for row in roster:
        if not isinstance(row, Mapping):
            continue
        session, origin = row.get("id"), row.get("origin")
        label = origin.get("label") if isinstance(origin, Mapping) else origin
        if (
            type(session) is not str or not session or session.startswith("remote:")
            or row.get("kind") != "main" or row.get("remote") is not False
            or (isinstance(label, str) and label.casefold().endswith(" cloud"))
        ):
            continue
        digest = _digest("session", session)
        found[digest] = None if digest in found else session
    return {digest: session for digest, session in found.items() if session is not None}


def _refusal(error: ValueError) -> CommandError:
    code = getattr(error, "code", None)
    return CommandError(code if code in ERROR_CODES else "invalid_args", str(error))


__all__ = [
    "ERROR_CODES",
    "OUTCOMES_FILE_NAME",
    "FinishedWork",
    "OutcomeRuntime",
    "finished_work",
    "without_cloud_rows",
]
