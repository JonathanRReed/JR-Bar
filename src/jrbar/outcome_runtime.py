"""Where finished work enters the outcome record, and who may read it back.

The daemon hands every refreshed snapshot to ``capture``. It picks the local
completions nobody has recorded yet, replaces their identities with digests and
leaves the write to the daemon's persistence thread, so a slow disk never holds
a refresh. With tracking off it reads one attribute and returns.

The four ``outcomes_*`` commands (docs/CORE-PROTOCOL.md, "Outcomes") run on the
socket's read lane. ``OutcomeStore`` keeps the record and ``build_report`` does
the arithmetic. This module adds the local token total and the refusal codes.
"""

from __future__ import annotations

import hashlib
import json
import math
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
from .operator_state import TransitionKind
from .outcome_report import build_report
from .outcome_store import OutcomeStore, OutcomeUnavailable
from .provider_adapters import hook_watermark_ends_session

OUTCOMES_FILE_NAME: Final = "outcomes.sqlite3"
#: Completions waiting for a disk that refuses writes. The oldest go first.
MAX_PENDING: Final = 512
PRUNE_SECONDS: Final = 3600.0
#: The refusals the store and the report may name (CORE-PROTOCOL.md, "Errors").
ERROR_CODES: Final = frozenset(
    {"invalid_args", "invalid_value", "not_found", "conflict", "refused", "disabled", "unavailable"}
)
UNAVAILABLE_MESSAGE: Final = "the outcome store could not be read or written"
_STOP_EVENTS: Final = frozenset({"Stop", "SubagentStop"})


@dataclass(frozen=True, slots=True)
class FinishedWork:
    """One exact local completion. ``parent`` is a worker's main session.

    ``began`` is when a main session's turn began, or None when its own
    completion event gives no reliable start. Only the refresh that receives
    the event knows it, so it does not tell two completions apart.
    """

    key: CompletionPresentationKey
    provider: str
    parent: str | None = None
    began: float | None = field(default=None, compare=False)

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
            if event.kind is TransitionKind.COMPLETED and event.subject_key == work.key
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


def finished_work(snapshot: object) -> tuple[FinishedWork, ...]:
    """The exact local completions in one snapshot, main sessions first.

    A worker is listed only when the roster proves which local main session it
    ran for. An unlinked worker is left out.
    """
    rows = (*getattr(snapshot, "statuses", ()), *getattr(snapshot, "stale_statuses", ()))
    local = {row.agent_id: row for row in rows if not _ran_elsewhere(row)}
    done = [row for row in local.values() if row.mode is AgentMode.COMPLETED and not row.is_capacity_limited]
    if not done:
        return ()
    resolution = getattr(snapshot, "agent_group_resolution", None)
    if resolution is None:
        resolution = resolve_agent_groups(rows, now=snapshot.collected_at.timestamp())
    root_of = {member: group.root_work_key for group in resolution.groups for member in group.members}
    mains: list[FinishedWork] = []
    workers: list[FinishedWork] = []
    for row in done:
        root = root_of.get(row.agent_id)
        if root not in local:
            continue
        stopped = _stopped_row(row, snapshot)
        # A T3 Code row does not say that the cloud door sent its Stop.
        key = None if stopped is None or _ran_elsewhere(stopped) else completion_presentation_key(stopped)
        if key is None:
            continue
        if root == row.agent_id:
            began = _turn_start(stopped, key.completed_at_epoch, snapshot)
            mains.append(FinishedWork(key, row.provider, began=began))
        else:
            workers.append(FinishedWork(key, row.provider, root))
    return (*mains, *workers)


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
        if prune_due or self._pending:
            submit(self.write_pending)

    def write_pending(self) -> None:
        """Record what is queued, then drop what retention no longer keeps."""
        with self._store_lock:
            try:
                store = self._record_pending()
                now = self._clock()
                store.prune(now=now)
                self._prune_at = now + PRUNE_SECONDS
                self._last_failure = None
            except (OSError, ValueError, sqlite3.Error) as error:
                # Still queued: the next refresh offers it again.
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
                return work(store, self._clock())
            except ValueError as error:
                raise _refusal(error) from error
            except (OSError, sqlite3.Error) as error:
                self._note_failure("command", error)
                # The store's own words name no path. SQLite's might.
                said = str(error) if isinstance(error, OutcomeUnavailable) else UNAVAILABLE_MESSAGE
                raise CommandError("unavailable", said) from None

    def configure(self, args: Mapping[str, Any]) -> dict[str, Any]:
        return self._run(lambda store, now: store.configure(dict(args), now=now))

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

        def build(store: OutcomeStore, now: float) -> dict[str, Any]:
            document = build_report(store.snapshot(now=now), dict(args), now=now, private=private)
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
        return {**document, "resources": self._resources(document)}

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
