"""The person's own record of which finished agent work they kept.

A finished top-level run becomes one unreviewed task, and only the person
changes what it says. Nothing here reads a transcript, a path or a message:
callers pass identifiers they have already hashed. Nothing is written until
the person turns tracking on. ``docs/CORE-PROTOCOL.md`` ("Outcomes") has the
rules for each action.
"""

from __future__ import annotations

import math
import os
import re
import secrets
import sqlite3
import threading
import unicodedata
from bisect import bisect_left
from collections.abc import Callable, Collection, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

from .private_io import (
    _private_parent,
    _require_leaf_identity,
    _require_private_leaf,
    ensure_private_file,
    quarantine_private_file,
)

RETENTION_DAYS = (7, 30, 90, 365)
DEFAULT_RETENTION_DAYS = 30
CATEGORIES = ("code", "writing", "research", "other")
MAX_ALIAS_LENGTH = 80
MAX_MINUTES = 1440
#: Completions and worker runs kept at once. The write that passes this also
#: deletes the oldest tenth, or more if that is still too many. ``since``
#: moves past each deleted task, so a report knows its coverage got shorter.
MAX_COMPLETIONS = 50_000
#: History entries one task may hold.
MAX_HISTORY = 500

_DAY = 86_400.0
_MAX_BYTES = 64 * 1024 * 1024
_SCHEMA_VERSION = 1
_SIDECARS = ("-journal", "-wal", "-shm")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")

_REVIEWS = {"accept": "accepted", "needs_work": "needs_work", "discard": "discarded"}
_OPEN = ("unreviewed", "needs_work")
#: The states each action is allowed from. ``edit`` and ``undo`` take any.
_ALLOWED_FROM = {
    "accept": _OPEN,
    "needs_work": _OPEN,
    "discard": _OPEN,
    "ignore": _OPEN,
    "reopen": ("accepted",),
    "link": ("unreviewed",),
}
_ACTIONS = (*_ALLOWED_FROM, "edit", "undo")
_DETAILS = ("minutes", "category", "alias")
_TARGET = ("target_id", "target_revision")

# ``attempts.parent`` is null for top-level work and the parent's session for
# a worker, whose task is worked out when it is needed because a worker can
# report before its parent does. ``attempts.joined`` is the newest history
# entry at the time an attempt joined a task by itself, so an undo can tell
# which attempts came after the entry it takes back. AUTOINCREMENT keeps a
# deleted entry's number from being used again, which would break that.
_SCHEMA = """
CREATE TABLE preferences (
    one INTEGER PRIMARY KEY CHECK (one = 1), enabled INTEGER NOT NULL,
    retention_days INTEGER NOT NULL, timezone TEXT NOT NULL, since REAL NOT NULL);
CREATE TABLE tasks (
    id TEXT PRIMARY KEY, revision INTEGER NOT NULL, state TEXT NOT NULL,
    alias TEXT, category TEXT, merged_into TEXT, touched REAL NOT NULL) WITHOUT ROWID;
CREATE INDEX tasks_touched ON tasks (touched);
CREATE INDEX tasks_merged ON tasks (merged_into) WHERE merged_into IS NOT NULL;
CREATE TABLE attempts (
    key TEXT PRIMARY KEY, task TEXT, session TEXT NOT NULL, parent TEXT,
    provider TEXT NOT NULL, at REAL NOT NULL, joined INTEGER,
    CHECK ((task IS NULL) <> (parent IS NULL))) WITHOUT ROWID;
CREATE INDEX attempts_session ON attempts (session);
CREATE INDEX attempts_task ON attempts (task);
CREATE INDEX attempts_parent ON attempts (parent);
CREATE TABLE events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT NOT NULL, action TEXT NOT NULL,
    at REAL NOT NULL, minutes INTEGER, undone INTEGER NOT NULL DEFAULT 0,
    prior_state TEXT NOT NULL, prior_alias TEXT, prior_category TEXT,
    source TEXT, corrects INTEGER, prior_minutes INTEGER);
CREATE INDEX events_task ON events (task);
"""
# Each stretch of time tracking ran and was then turned off. The one still
# running starts at ``preferences.since``. The first stores did not have this
# table, and it is added to them in place. Their version stays 1 because
# nothing they already held changes.
_TRACKED = "CREATE TABLE IF NOT EXISTS tracked (started REAL NOT NULL, ended REAL NOT NULL)"
# When a top-level attempt began, for those whose start is known. Stores made
# before this table get it on opening. The trigger deletes a start with its
# attempt, whichever way the attempt goes.
_STARTS = (
    "CREATE TABLE IF NOT EXISTS starts (key TEXT PRIMARY KEY, began REAL NOT NULL) WITHOUT ROWID",
    "CREATE TRIGGER IF NOT EXISTS starts_go_with_attempts AFTER DELETE ON attempts "
    "BEGIN DELETE FROM starts WHERE key = OLD.key; END",
)


class OutcomeError(ValueError):
    """A refused request. ``code`` is the protocol's error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class OutcomeUnavailable(OSError):
    """The store could not be read or written, so nothing changed."""

    code = "unavailable"


class _Damaged(Exception):
    """The file is not a database this module could have written."""


def _epoch(value: object, name: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise OutcomeError("invalid_args", f"{name} must be a nonnegative epoch")
    return float(value)


def _identifier(value: object, name: str) -> str:
    # A path, a title or a message cannot pass, so a caller that forgets to
    # hash one fails here instead of writing it to disk.
    if type(value) is not str or _IDENTIFIER.match(value) is None:
        raise OutcomeError("invalid_args", f"{name} must be an opaque identifier")
    return value


def _typed(args: dict, name: str, kind: type):
    value = args.get(name)
    if type(value) is not kind:
        raise OutcomeError("invalid_args", f"{name} must be {kind.__name__}")
    return value


def _checked_details(args: dict) -> dict:
    details = {name: args[name] for name in _DETAILS if name in args}
    minutes, category, alias = (details.get(name) for name in _DETAILS)
    if minutes is not None:
        if type(minutes) is not int:
            raise OutcomeError("invalid_args", "minutes must be an integer or null")
        if not 0 <= minutes <= MAX_MINUTES:
            raise OutcomeError("invalid_value", f"minutes must be from 0 to {MAX_MINUTES}")
    for name, value in (("category", category), ("alias", alias)):
        if value is not None and type(value) is not str:
            raise OutcomeError("invalid_args", f"{name} must be a string or null")
    if category is not None and category not in CATEGORIES:
        raise OutcomeError("invalid_value", f"category must be one of {', '.join(CATEGORIES)}")
    if alias is not None:
        if len(alias) > MAX_ALIAS_LENGTH or any(
            unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in alias
        ):
            raise OutcomeError("invalid_value", f"alias must be at most {MAX_ALIAS_LENGTH} printable characters")
        details["alias"] = alias.strip() or None
    return details


def _checked_preferences(args: dict) -> dict:
    changes = {name: args[name] for name in ("enabled", "retention_days", "timezone") if name in args}
    for name, kind in (("enabled", bool), ("retention_days", int), ("timezone", str)):
        if name in changes:
            _typed(changes, name, kind)
    if changes.get("retention_days", DEFAULT_RETENTION_DAYS) not in RETENTION_DAYS:
        raise OutcomeError("invalid_value", "retention_days must be 7, 30, 90 or 365")
    zone = changes.get("timezone", "local")
    if zone != "local":
        try:
            ZoneInfo(zone)
        except (KeyError, ValueError, OSError):
            raise OutcomeError("invalid_value", "timezone must be local or an IANA name") from None
    return changes


class OutcomeStore:
    """One private SQLite file. Any thread may call any method."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path).expanduser()
        self._lock = threading.RLock()
        self._enabled = False
        # Preferences picked before tracking is on live here, because nothing
        # is written to disk until then.
        self._unsaved = {"retention_days": DEFAULT_RETENTION_DAYS, "timezone": "local"}
        try:
            with self._transaction():
                pass
        except OutcomeUnavailable:
            pass  # The next call that reaches the file reads the switch again.

    @property
    def enabled(self) -> bool:
        """Whether completions are recorded, without touching the disk."""
        return self._enabled

    def configure(self, args: dict, *, now: float) -> dict:
        """Change the named preferences and return all of them."""
        now = _epoch(now, "now")
        changes = _checked_preferences(args)
        delete = _typed(args, "delete", bool) if "delete" in args else False
        with self._lock:
            with self._transaction(create=changes.get("enabled") is True) as db:
                if delete:
                    self._remove_damaged_copies()
                if db is None:
                    self._unsaved.update({name: value for name, value in changes.items() if name != "enabled"})
                    return {"enabled": False, **self._unsaved}
                preferences = self._preferences(db)
                was_on, kept_days = preferences["enabled"], preferences["retention_days"]
                preferences.update(changes)
                turning_on = preferences["enabled"] and not was_on
                if was_on and not preferences["enabled"] and preferences["since"] < now:
                    db.execute("INSERT INTO tracked VALUES (?, ?)", (preferences["since"], now))
                if delete:
                    for table in ("events", "attempts", "tasks", "tracked"):
                        db.execute(f"DELETE FROM {table}")
                if delete or turning_on:
                    preferences["since"] = now
                if changes or delete:
                    db.execute(
                        "UPDATE preferences SET enabled = :enabled, retention_days = :retention_days, "
                        "timezone = :timezone, since = :since", preferences,
                    )
                    if preferences["retention_days"] > kept_days:
                        # Tasks past the old limit may be gone, all but the
                        # ones touched since. A longer limit must not call
                        # that time complete.
                        self._forget(db, math.nextafter(now - kept_days * _DAY, math.inf))
                    self._expire(db, now, workers=True)
            return {name: preferences[name] for name in ("enabled", "retention_days", "timezone")}

    def observe(
        self, *, key: str, session: str, provider: str, at: float, now: float, parent: str | None = None,
        began: float | None = None, turn: float | None = None,
    ) -> None:
        """Record one completion, once.

        ``parent`` names the session a known worker ran for. A worker never
        starts a task and never changes a revision. ``_worker_tasks`` picks
        the parent's attempt it counts with, in whichever order the two
        arrive. ``began`` is when the attempt's turn began. A start that cannot
        be right is left out and the completion is still recorded. ``turn`` is
        the turn's start when the caller cannot show that this Stop is the
        turn's first. It is then a repeat if the session already has a
        completion from that turn, and nothing is recorded.
        """
        if not self._enabled:
            return
        _identifier(key, "key")
        _identifier(session, "session")
        _identifier(provider, "provider")
        at, now = _epoch(at, "at"), _epoch(now, "now")
        began = None if began is None else _epoch(began, "began")
        turn = None if turn is None else _epoch(turn, "turn")
        if parent is not None and _identifier(parent, "parent") == session:
            raise OutcomeError("invalid_args", "a session cannot be its own parent")
        if at > now:
            return  # The clock is behind this completion. It is offered again later.
        with self._transaction() as db:
            if db is None or not self._enabled:
                return
            held = self._expire(db, now)
            known = db.execute("SELECT task FROM attempts WHERE key = ?", (key,)).fetchone()
            if known is not None:
                if parent is None or known["task"] is None or not self._drop_unreviewed(db, known["task"]):
                    return
            else:
                preferences = self._preferences(db)
                if at <= max(preferences["since"], now - preferences["retention_days"] * _DAY):
                    return
                if turn is not None and db.execute(
                    "SELECT 1 FROM attempts WHERE session = ? AND at > ? AND at < ?", (session, turn, at)
                ).fetchone() is not None:
                    return
            task = joined = None
            if parent is None:
                task, joined = self._task_to_join(db, session, at)
                if task is None:
                    task = self._new_task(db, now=at)
                else:
                    self._touch(db, self._root(db, task), at)
            db.execute(
                "INSERT INTO attempts (key, task, session, parent, provider, at, joined) VALUES (?,?,?,?,?,?,?)",
                (key, task, session, parent, provider, at, joined),
            )
            self._time(db, key, session, at, began if parent is None else None)
            if held >= MAX_COMPLETIONS:
                self._expire(db, now)  # This row may be the one past the limit.

    def decide(self, args: dict, *, now: float) -> dict:
        """Apply one decision by the person, or change nothing."""
        now = _epoch(now, "now")
        action = _typed(args, "action", str)
        if action not in _ACTIONS:
            raise OutcomeError("invalid_args", "unknown action")
        task_id, revision = _identifier(args.get("id"), "id"), _typed(args, "revision", int)
        details = _checked_details(args)
        if details and action not in (*_REVIEWS, "edit"):
            raise OutcomeError("invalid_args", f"{action} takes no minutes, category or alias")
        if action == "edit" and not details:
            raise OutcomeError("invalid_args", "edit needs minutes, category or alias")
        if action == "link":
            target_id = _identifier(args.get("target_id"), "target_id")
            target_revision = _typed(args, "target_revision", int)
        elif any(name in args for name in _TARGET):
            raise OutcomeError("invalid_args", f"{action} takes no target")
        with self._transaction() as db:
            if db is None or not self._enabled:
                raise OutcomeError("disabled", "outcome tracking is off")
            self._expire(db, now)
            task = self._current(db, task_id, revision)
            if task["state"] not in _ALLOWED_FROM.get(action, (task["state"],)):
                raise OutcomeError("refused", f"{action} does not apply to a task that is {task['state']}")
            if action == "undo":
                self._undo(db, task, now)
            elif action == "link":
                target = self._current(db, target_id, target_revision)
                if target["id"] == task["id"] or target["state"] not in _OPEN:
                    raise OutcomeError("refused", "link needs another task that is unreviewed or needs work")
                self._record(db, target, action, now, source=task["id"])
                db.execute("UPDATE tasks SET merged_into = ? WHERE id = ?", (target["id"], task["id"]))
            else:
                self._apply(db, task, action, details, now)
        return {"ok": True}

    def snapshot(self, *, now: float) -> dict:
        """Every retained task, with linked tasks folded into their target.

        ``tracked`` lists the ``(started, ended)`` times of each earlier
        stretch of tracking, and is left out when there is none.
        """
        now = _epoch(now, "now")
        with self._transaction() as db:
            if db is None:
                return {"enabled": False, **self._unsaved, "since": None, "tasks": []}
            self._expire(db, now)
            tracked = [tuple(row) for row in db.execute("SELECT started, ended FROM tracked ORDER BY started, ended")]
            return {
                **self._preferences(db), **({"tracked": tracked} if tracked else {}), "tasks": self._tasks(db),
            }

    def latest_sessions(self, among: Collection[str]) -> dict[str, str]:
        """The tasks whose latest top-level attempt ran in one of ``among``.

        ``among`` holds session digests. Each such task's id is returned with
        its session's digest. Nothing is read for a task's earlier attempts.
        """
        with self._transaction() as db:
            if db is None or not among:
                return {}
            into = {row["id"]: row["merged_into"] for row in db.execute("SELECT id, merged_into FROM tasks")}
            latest: dict[str, str] = {}
            # Oldest first, as in ``_tasks``, so the last one is ``latest_at``.
            for row in db.execute("SELECT task, session FROM attempts WHERE parent IS NULL ORDER BY at, key"):
                root = row["task"]
                while into[root] is not None:
                    root = into[root]
                latest[root] = row["session"]
            return {task: session for task, session in latest.items() if session in among}

    def prune(self, *, now: float) -> None:
        """Delete what the retention period no longer covers, also while off."""
        now = _epoch(now, "now")
        with self._transaction() as db:
            if db is not None:
                self._expire(db, now, workers=True)
        self._remove_damaged_copies(before=now - DEFAULT_RETENTION_DAYS * _DAY)

    # The file.

    @contextmanager
    def _transaction(self, *, create: bool = False) -> Iterator[sqlite3.Connection | None]:
        """One all-or-nothing change, or None while there is no file."""
        with self._lock:
            if not create and not os.path.lexists(self._path):
                self._enabled = False
                yield None
                return
            try:
                if create:
                    ensure_private_file(self._path)
                with self._connected(create) as db:
                    yield db
            except (sqlite3.Error, _Damaged, OSError) as error:
                if isinstance(error, OutcomeUnavailable):
                    raise
                code = getattr(error, "sqlite_errorcode", 0) & 0xFF
                if not isinstance(error, _Damaged) and code not in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}:
                    raise OutcomeUnavailable("the outcome store could not be read or written") from error
                # The journal moves too, or it would be replayed into the
                # next store made at this path.
                self._enabled = False
                for suffix in ("", *_SIDECARS):
                    quarantine_private_file(self._path.with_name(self._path.name + suffix))
                raise OutcomeUnavailable("the outcome store was damaged and tracking is off") from error

    @contextmanager
    def _connected(self, create: bool) -> Iterator[sqlite3.Connection | None]:
        with _private_parent(self._path, tighten=False) as (target, descriptor, name):
            owned = _require_private_leaf(target, descriptor, name)
            if owned is None:
                raise FileNotFoundError(target)
            for suffix in _SIDECARS:
                _require_private_leaf(target.with_name(name + suffix), descriptor, name + suffix)
            uri = target.as_uri() + "?mode=rw"
            with closing(sqlite3.connect(uri, uri=True, timeout=1.0, isolation_level=None)) as db:
                _require_leaf_identity(target, descriptor, name, owned)
                db.row_factory = sqlite3.Row
                ready = self._prepare(db, create)
                if ready:
                    self._enabled = self._preferences(db)["enabled"]
                yield db if ready else None
                enabled = ready and self._preferences(db)["enabled"]
                db.execute("COMMIT")
                self._enabled = enabled

    def _prepare(self, db: sqlite3.Connection, create: bool) -> bool:
        """Open a transaction and say whether the file holds a store."""
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA secure_delete = ON")
        page_bytes = db.execute("PRAGMA page_size").fetchone()[0]
        db.execute(f"PRAGMA max_page_count = {_MAX_BYTES // page_bytes}")
        if db.execute("PRAGMA page_count").fetchone()[0] == 0:
            db.execute("PRAGMA auto_vacuum = FULL")
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > _SCHEMA_VERSION:
            raise OutcomeUnavailable("a newer JR-Bar wrote the outcome store")
        if version == _SCHEMA_VERSION:
            for statement in (_TRACKED, *_STARTS):
                db.execute(statement)
            return True
        if db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
            raise _Damaged
        if create:
            for statement in (*filter(str.strip, _SCHEMA.split(";")), _TRACKED, *_STARTS):
                db.execute(statement)
            db.execute("INSERT INTO preferences VALUES (1, 0, :retention_days, :timezone, 0)", self._unsaved)
            db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        return create

    def _remove_damaged_copies(self, *, before: float = math.inf) -> None:
        """A copy set aside still holds outcome records, so it expires too."""
        try:
            for copy in self._path.parent.glob(f"{self._path.name}*.corrupt-*"):
                if copy.lstat().st_mtime <= before:
                    os.unlink(copy)
        except FileNotFoundError:
            pass
        except OSError as error:
            raise OutcomeUnavailable("a damaged copy could not be deleted") from error

    # Reading.

    @staticmethod
    def _preferences(db: sqlite3.Connection) -> dict:
        row = db.execute("SELECT enabled, retention_days, timezone, since FROM preferences").fetchone()
        if row is None:
            raise _Damaged
        return {**dict(row), "enabled": bool(row["enabled"])}

    @staticmethod
    def _root(db: sqlite3.Connection, task: str) -> str:
        """The task that ``task`` was linked into, or ``task`` itself."""
        while (into := db.execute("SELECT merged_into FROM tasks WHERE id = ?", (task,)).fetchone()[0]) is not None:
            task = into
        return task

    @staticmethod
    def _family(db: sqlite3.Connection, task: str) -> list[str]:
        """``task`` and every task linked into it."""
        return [row[0] for row in db.execute(
            "WITH RECURSIVE family(id) AS (VALUES (?) UNION "
            "SELECT tasks.id FROM tasks JOIN family ON tasks.merged_into = family.id) SELECT id FROM family",
            (task,),
        )]

    def _current(self, db: sqlite3.Connection, task: str, revision: int) -> sqlite3.Row:
        row = db.execute("SELECT * FROM tasks WHERE id = ? AND merged_into IS NULL", (task,)).fetchone()
        if row is None:
            raise OutcomeError("not_found", "no such task")
        if row["revision"] != revision:
            raise OutcomeError("conflict", "the task changed since it was read")
        return row

    def _worker_tasks(self, db: sqlite3.Connection) -> Callable[[str, float], str | None]:
        """A lookup from (parent session, time) to the task the worker served.

        The parent's attempt that was running at that time is the answer.
        When no known start shows one, the nearest completion is the estimate.
        A start is the turn's latest prompt, so one after the worker's
        completion does not prove that the worker ran for another turn.
        """
        sessions: dict[str, tuple[list, list]] = {}

        def lookup(session: str, at: float) -> str | None:
            seen: set[str] = set()
            while session not in seen:
                seen.add(session)
                if session not in sessions:
                    rows = db.execute(
                        "SELECT at, task, parent, began FROM attempts LEFT JOIN starts USING (key) "
                        "WHERE session = ? ORDER BY at, key", (session,)
                    ).fetchall()
                    sessions[session] = (
                        [(row["at"], self._root(db, row["task"]), row["began"])
                         for row in rows if row["task"] is not None],
                        [(row["at"], row["parent"], None) for row in rows if row["task"] is None],
                    )
                own, as_worker = sessions[session]
                runs = own or as_worker
                if not runs:
                    return None
                index = bisect_left(runs, at, key=lambda run: run[0])
                # ``_time`` keeps no start from before an earlier completion, so
                # only the next attempt to complete can have been running.
                running = [run for run in runs[index:index + 1] if run[2] is not None and run[2] < at]
                # A worker normally ends before its parent, so a tie goes forward.
                _, owner, _ = min(
                    running or runs[max(0, index - 1):index + 1][::-1], key=lambda run: abs(run[0] - at))
                if own:
                    return owner
                session = owner  # A worker's worker: ask on behalf of its parent.
            return None

        return lookup

    def _tasks(self, db: sqlite3.Connection) -> list[dict]:
        rows = db.execute("SELECT id, revision, state, alias, category, merged_into FROM tasks").fetchall()
        into = {row["id"]: row["merged_into"] for row in rows}
        tasks = {
            row["id"]: {
                "id": row["id"], "revision": row["revision"], "state": row["state"], "provider": None,
                "category": row["category"], "alias": row["alias"], "completed_at": None,
                "latest_at": None, "attempts": 0, "children": set(), "sessions": set(), "history": [],
            }
            for row in rows if row["merged_into"] is None
        }
        # Oldest first, so the first attempt names the provider and the time,
        # and the last one is the latest.
        for row in db.execute(
            "SELECT task, session, provider, at, began FROM attempts LEFT JOIN starts USING (key) "
            "WHERE parent IS NULL ORDER BY at, key"
        ):
            root = row["task"]
            while into[root] is not None:
                root = into[root]
            task = tasks[root]
            if not task["attempts"]:
                task["provider"], task["completed_at"] = row["provider"], row["at"]
            task["latest_at"] = row["at"]
            if row["began"] is not None:
                task.setdefault("runs", []).append((row["session"], row["began"], row["at"], not task["attempts"]))
            task["attempts"] += 1
            task["sessions"].add(row["session"])
        owner = self._worker_tasks(db)
        for session, parent, at in db.execute("SELECT session, parent, at FROM attempts WHERE parent IS NOT NULL"):
            if (root := owner(parent, at)) is not None:
                tasks[root]["children"].add(session)
        for row in db.execute("SELECT task, action, at, minutes, undone FROM events ORDER BY seq"):
            if row["task"] in tasks:
                tasks[row["task"]]["history"].append({
                    "action": row["action"], "at": row["at"],
                    "minutes": row["minutes"], "undone": bool(row["undone"]),
                })
        for task in tasks.values():
            task["children"], task["sessions"] = len(task["children"]), len(task["sessions"])
        return sorted(tasks.values(), key=lambda task: (task["completed_at"], task["id"]))

    # Writing.

    def _time(self, db: sqlite3.Connection, key: str, session: str, at: float, began: float | None) -> None:
        """Keep an attempt's start when no other completion contradicts it.

        A session runs one turn at a time, so a start from before an earlier
        completion of the same session belongs to that earlier turn. The
        earlier completion can also be the one that arrives second.
        """
        db.execute(
            "DELETE FROM starts WHERE began < :at AND key IN "
            "(SELECT key FROM attempts WHERE session = :session AND at > :at)", {"session": session, "at": at},
        )
        if began is None or not self._preferences(db)["since"] < began < at:
            return
        if db.execute(
            "SELECT 1 FROM attempts WHERE session = ? AND at > ? AND at < ?", (session, began, at)
        ).fetchone() is None:
            db.execute("INSERT INTO starts VALUES (?, ?)", (key, began))

    @staticmethod
    def _new_task(db: sqlite3.Connection, *, now: float) -> str:
        task = secrets.token_hex(8)
        db.execute("INSERT INTO tasks (id, revision, state, touched) VALUES (?, 1, 'unreviewed', ?)", (task, now))
        return task

    @staticmethod
    def _touch(db: sqlite3.Connection, task: str, at: float) -> None:
        db.execute("UPDATE tasks SET revision = revision + 1, touched = MAX(touched, ?) WHERE id = ?", (at, task))

    def _task_to_join(self, db: sqlite3.Connection, session: str, at: float) -> tuple[str | None, int | None]:
        """The one task from this session that waits for another attempt."""
        waiting: dict[str, list[str]] = {}
        for (task,) in db.execute(
            "SELECT DISTINCT task FROM attempts WHERE session = ? AND parent IS NULL", (session,)
        ).fetchall():
            root = self._root(db, task)
            if db.execute("SELECT state FROM tasks WHERE id = ?", (root,)).fetchone()[0] == "needs_work":
                waiting.setdefault(root, []).append(task)
        if len(waiting) != 1:
            return None, None
        [(root, members)] = waiting.items()
        asked, newest = db.execute(
            "SELECT (SELECT at FROM events WHERE task = :task AND NOT undone AND action IN ('needs_work', 'reopen') "
            "AND prior_state <> 'needs_work' ORDER BY seq DESC LIMIT 1), "
            "(SELECT MAX(seq) FROM events WHERE task = :task)", {"task": root},
        ).fetchone()
        if at < asked:
            return None, None  # It finished before the person asked, so it is not the answer.
        return root if root in members else members[0], newest

    def _drop_unreviewed(self, db: sqlite3.Connection, task: str) -> bool:
        """Forget a task whose only completion turns out to be a worker's."""
        if db.execute(
            "SELECT merged_into IS NOT NULL OR EXISTS (SELECT 1 FROM events WHERE task = :task OR source = :task) "
            "OR (SELECT COUNT(*) FROM attempts WHERE task = :task) <> 1 FROM tasks WHERE id = :task", {"task": task},
        ).fetchone()[0]:
            return False
        db.execute("DELETE FROM attempts WHERE task = ?", (task,))
        db.execute("DELETE FROM tasks WHERE id = ?", (task,))
        return True

    def _record(
        self, db: sqlite3.Connection, task: sqlite3.Row, action: str, now: float, *, minutes: int | None = None,
        source: str | None = None, corrects: int | None = None, prior_minutes: int | None = None,
    ) -> None:
        if db.execute("SELECT COUNT(*) FROM events WHERE task = ?", (task["id"],)).fetchone()[0] >= MAX_HISTORY:
            raise OutcomeError("refused", "this task's history is full")
        db.execute(
            "INSERT INTO events (task, action, at, minutes, prior_state, prior_alias, prior_category, "
            "source, corrects, prior_minutes) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (task["id"], action, now, minutes, task["state"], task["alias"], task["category"],
             source, corrects, prior_minutes),
        )
        self._touch(db, task["id"], now)

    def _apply(self, db: sqlite3.Connection, task: sqlite3.Row, action: str, details: dict, now: float) -> None:
        corrects = prior_minutes = None
        if action == "edit" and "minutes" in details:
            review = db.execute(
                "SELECT seq, minutes FROM events WHERE task = ? AND NOT undone "
                "AND action IN ('accept', 'needs_work', 'discard') ORDER BY seq DESC LIMIT 1", (task["id"],),
            ).fetchone()
            if review is None:
                raise OutcomeError("refused", "there is no review to correct")
            corrects, prior_minutes = review
            # The review keeps the corrected time, so a sum over the reviews
            # counts it once. The old value stays on the edit for undo.
            db.execute("UPDATE events SET minutes = ? WHERE seq = ?", (details["minutes"], corrects))
        self._record(db, task, action, now, minutes=details.get("minutes"),
                     corrects=corrects, prior_minutes=prior_minutes)
        state = {**_REVIEWS, "ignore": "ignored", "reopen": "needs_work"}.get(action, task["state"])
        db.execute(
            "UPDATE tasks SET state = ?, alias = ?, category = ? WHERE id = ?",
            (state, details.get("alias", task["alias"]), details.get("category", task["category"]), task["id"]),
        )

    def _undo(self, db: sqlite3.Connection, task: sqlite3.Row, now: float) -> None:
        event = db.execute(
            "SELECT * FROM events WHERE task = ? AND NOT undone ORDER BY seq DESC LIMIT 1", (task["id"],)
        ).fetchone()
        if event is None:
            raise OutcomeError("refused", "there is nothing to undo")
        db.execute("UPDATE events SET undone = 1 WHERE seq = ?", (event["seq"],))
        db.execute(
            "UPDATE tasks SET state = ?, alias = ?, category = ? WHERE id = ?",
            (event["prior_state"], event["prior_alias"], event["prior_category"], task["id"]),
        )
        self._touch(db, task["id"], now)
        if event["corrects"] is not None:
            db.execute("UPDATE events SET minutes = ? WHERE seq = ?", (event["prior_minutes"], event["corrects"]))
        if event["action"] == "link":
            db.execute("UPDATE tasks SET merged_into = NULL WHERE id = ?", (event["source"],))
            self._touch(db, event["source"], now)
            self._release(db, event["source"], event["seq"], now)
        elif event["action"] in {"needs_work", "reopen"}:
            self._release(db, task["id"], event["seq"], now)

    def _release(self, db: sqlite3.Connection, task: str, seq: int, now: float) -> None:
        """Give each attempt that joined because of entry ``seq`` its own task."""
        for member in self._family(db, task):
            for (key,) in db.execute(
                "SELECT key FROM attempts WHERE task = ? AND joined >= ?", (member, seq)
            ).fetchall():
                db.execute("UPDATE attempts SET task = ?, joined = NULL WHERE key = ?",
                           (self._new_task(db, now=now), key))

    def _expire(self, db: sqlite3.Connection, now: float, *, workers: bool = False) -> int:
        """Delete whole tasks past the retention period or the size limit.

        An earlier stretch of tracking goes once all of it is that old.
        ``workers`` also looks for old workers whose parent never finished.
        That reads every old worker, so only the scheduled pass asks for it.
        Returns how many attempts there were before anything was deleted.
        """
        cutoff = now - self._preferences(db)["retention_days"] * _DAY
        owner = self._worker_tasks(db)
        held = db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
        if held > MAX_COMPLETIONS:
            workers = True
            ages = self._ages(db, owner)
            # Everything up to the cutoff goes, so what is left always fits.
            cutoff = max(cutoff, ages[max(held // 10, held - MAX_COMPLETIONS - 1)])
        db.execute("DELETE FROM tracked WHERE ended <= ?", (cutoff,))
        expired = [row[0] for row in db.execute(
            "SELECT id FROM tasks WHERE touched <= ? AND merged_into IS NULL", (cutoff,))]
        if not expired and not workers:
            return held
        gone = {None, *expired}
        doomed = [
            (key,) for key, parent, at in db.execute(
                "SELECT key, parent, at FROM attempts WHERE parent IS NOT NULL AND at <= ?", (cutoff,))
            if owner(parent, at) in gone
        ]
        db.executemany("DELETE FROM attempts WHERE key = ?", doomed)
        forgotten = 0.0
        for task in expired:
            for member in self._family(db, task):
                # A member can be newer than its root when the clock was set back.
                touched, latest = db.execute(
                    "SELECT touched, (SELECT MAX(at) FROM attempts WHERE task = tasks.id) FROM tasks WHERE id = ?",
                    (member,),
                ).fetchone()
                last = max(cutoff, touched, latest or 0.0)
                if db.execute("DELETE FROM events WHERE task = ?", (member,)).rowcount:
                    # A kept task can have been accepted at the same instant
                    # as this one, and an interval includes its start.
                    last = math.nextafter(last, math.inf)
                forgotten = max(forgotten, last)
                db.execute("DELETE FROM attempts WHERE task = ?", (member,))
                db.execute("DELETE FROM tasks WHERE id = ?", (member,))
        self._forget(db, forgotten)
        return held

    @staticmethod
    def _ages(db: sqlite3.Connection, owner: Callable[[str, float], str | None]) -> list[float]:
        """The earliest cutoff that deletes each attempt, in order.

        A task goes whole, so its attempts and workers are as old as its
        latest activity. A worker that outlived its task, or has none, is as
        old as its own completion.
        """
        into, touched = {}, {}
        for row in db.execute("SELECT id, merged_into, touched FROM tasks"):
            into[row["id"]], touched[row["id"]] = row["merged_into"], row["touched"]
        ages = []
        for task, parent, at in db.execute("SELECT task, parent, at FROM attempts"):
            if parent is not None:
                ages.append(max(at, touched.get(owner(parent, at), at)))
                continue
            while into[task] is not None:
                task = into[task]
            ages.append(touched[task])
        return sorted(ages)

    @staticmethod
    def _forget(db: sqlite3.Connection, until: float) -> None:
        """Start every stretch of tracking at ``until`` or later.

        Some work from before then is deleted. Its completions must not come
        back as new work, and no report may call that time complete or count
        the acceptances left in it.
        """
        db.execute("UPDATE preferences SET since = MAX(since, ?)", (until,))
        db.execute("UPDATE tracked SET started = MAX(started, ?)", (until,))
        db.execute("DELETE FROM tracked WHERE started >= ended")
