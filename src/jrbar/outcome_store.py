"""The person's own record of which agent sessions they kept.

A session on this Mac that finishes a turn gets one line, and only the person
changes what it says. Nothing here reads a transcript, a path or a title:
callers pass identifiers they have already hashed. Nothing is written until
the person turns tracking on. ``docs/CORE-PROTOCOL.md`` ("Outcomes") has the
rules.
"""

from __future__ import annotations

import math
import os
import re
import secrets
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .private_io import (
    _private_parent,
    _require_leaf_identity,
    _require_private_leaf,
    ensure_private_file,
    quarantine_private_file,
)

RETENTION_DAYS = (7, 30, 90, 365)
DEFAULT_RETENTION_DAYS = 30
UNREVIEWED = "unreviewed"
STATES = ("kept", "not_kept", "skipped", UNREVIEWED)
#: Turns kept at once. The write that passes this also deletes the oldest
#: tenth, and ``since`` moves past them so a report knows its coverage shrank.
MAX_TURNS = 50_000

_DAY = 86_400.0
_MAX_BYTES = 64 * 1024 * 1024
_SCHEMA_VERSION = 2
_SIDECARS = ("-journal", "-wal", "-shm")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")

# ``changed`` is when the person last set the state. ``session`` and ``key``
# are digests, and ``id`` is random.
_SCHEMA = (
    "CREATE TABLE preferences (one INTEGER PRIMARY KEY CHECK (one = 1), enabled INTEGER NOT NULL, "
    "retention_days INTEGER NOT NULL, since REAL NOT NULL)",
    "CREATE TABLE sessions (session TEXT PRIMARY KEY, id TEXT NOT NULL UNIQUE, provider TEXT NOT NULL, "
    "state TEXT NOT NULL, changed REAL) WITHOUT ROWID",
    "CREATE TABLE turns (key TEXT PRIMARY KEY, session TEXT NOT NULL, at REAL NOT NULL, began REAL) WITHOUT ROWID",
    "CREATE INDEX turns_session ON turns (session, at)",
    "CREATE INDEX turns_at ON turns (at)",
)
# Version 1 kept a task for every turn, and a decision for each. A session
# takes the decision on its latest turn, so one with newer work the person
# never judged is asked about again. ``needs_work`` was not an answer.
_V1_STATES = {"accepted": "kept", "discarded": "not_kept", "ignored": "skipped"}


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


class OutcomeStore:
    """One private SQLite file. Any thread may call any method."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path).expanduser()
        self._lock = threading.RLock()
        self._enabled = False
        # A retention picked before tracking is on lives here, because
        # nothing is written to disk until then.
        self._unsaved_days = DEFAULT_RETENTION_DAYS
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
        enabled = _typed(args, "enabled", bool) if "enabled" in args else None
        days = _typed(args, "retention_days", int) if "retention_days" in args else None
        delete = _typed(args, "delete", bool) if "delete" in args else False
        if days is not None and days not in RETENTION_DAYS:
            raise OutcomeError("invalid_value", "retention_days must be 7, 30, 90 or 365")
        with self._lock:
            with self._transaction(create=enabled is True) as db:
                if delete:
                    self._remove_copies()
                if db is None:
                    self._unsaved_days = days or self._unsaved_days
                    return {"enabled": False, "retention_days": self._unsaved_days}
                was_on, kept_days, since = self._preferences(db)
                enabled = was_on if enabled is None else enabled
                days = days or kept_days
                if delete:
                    db.execute("DELETE FROM turns")
                    db.execute("DELETE FROM sessions")
                if delete or (enabled and not was_on):
                    since = now
                elif days > kept_days:
                    # What the old limit deleted is gone. A longer one must
                    # not call that time complete.
                    since = max(since, now - kept_days * _DAY)
                db.execute("UPDATE preferences SET enabled = ?, retention_days = ?, since = ?", (enabled, days, since))
                self._expire(db, now)
            return {"enabled": enabled, "retention_days": days}

    def observe(
        self, *, key: str, session: str, provider: str, at: float, now: float, worker: bool = False,
        began: float | None = None, turn: float | None = None,
    ) -> None:
        """Record one finished turn, once.

        A ``worker`` never gets a line of its own. When its completion was
        first seen without its parent, the turn recorded then is taken back.
        ``began`` is when the turn began. ``turn`` is the turn's start when
        the caller cannot show that this Stop is the turn's first. It is then
        a repeat if the session already has a completion from that turn, and
        nothing is recorded.
        """
        if not self._enabled:
            return
        _identifier(key, "key")
        _identifier(session, "session")
        _identifier(provider, "provider")
        at, now = _epoch(at, "at"), _epoch(now, "now")
        began = None if began is None else _epoch(began, "began")
        turn = None if turn is None else _epoch(turn, "turn")
        if at > now:
            return  # The clock is behind this completion. It is offered again later.
        with self._transaction() as db:
            if db is None or not self._enabled:
                return
            if worker:
                db.execute(
                    "DELETE FROM turns WHERE key = ? AND (SELECT state FROM sessions WHERE session = turns.session) = ?",
                    (key, UNREVIEWED))
                self._drop_empty(db)
                return
            self._expire(db, now)
            _, days, since = self._preferences(db)
            if at <= max(since, now - days * _DAY) or db.execute(
                "SELECT 1 FROM turns WHERE key = ? OR (session = ? AND at > ? AND at < ?)",
                (key, session, at if turn is None else turn, at),
            ).fetchone() is not None:
                return
            db.execute("INSERT OR IGNORE INTO sessions VALUES (?, ?, ?, ?, NULL)",
                       (session, secrets.token_hex(8), provider, UNREVIEWED))
            db.execute("INSERT INTO turns VALUES (?, ?, ?, ?)",
                       (key, session, at, began if began is not None and since < began < at else None))
            self._expire(db, now)  # This turn may be the one past the limit.

    def decide(self, args: dict, *, now: float) -> dict:
        """Set one session's state to what the person said, or change nothing."""
        now = _epoch(now, "now")
        row_id, state = _identifier(args.get("id"), "id"), _typed(args, "state", str)
        if state not in STATES:
            raise OutcomeError("invalid_value", f"state must be one of {', '.join(STATES)}")
        with self._transaction() as db:
            if db is None or not self._enabled:
                raise OutcomeError("disabled", "outcome tracking is off")
            self._expire(db, now)
            if not db.execute("UPDATE sessions SET state = ?, changed = ? WHERE id = ?", (state, now, row_id)).rowcount:
                raise OutcomeError("not_found", "no such session")
        return {"ok": True}

    def snapshot(self, *, now: float) -> dict:
        """The preferences and every retained session, latest turn first."""
        now = _epoch(now, "now")
        with self._transaction() as db:
            if db is None:
                return {"enabled": False, "retention_days": self._unsaved_days, "since": None, "sessions": []}
            self._expire(db, now)
            enabled, days, since = self._preferences(db)
            rows = db.execute(
                "SELECT id, session, provider, state, COUNT(*) AS turns, MIN(at) AS first_at, MAX(at) AS latest_at, "
                "MIN(began) AS began FROM sessions JOIN turns USING (session) GROUP BY session "
                "ORDER BY latest_at DESC, id")
            return {"enabled": enabled, "retention_days": days, "since": since, "sessions": [dict(row) for row in rows]}

    def turns(self, session: str, *, limit: int) -> list[dict]:
        """One session's turns, latest first."""
        with self._transaction() as db:
            if db is None:
                return []
            return [dict(row) for row in db.execute(
                "SELECT at, began FROM turns WHERE session = ? ORDER BY at DESC, key LIMIT ?", (session, limit))]

    def prune(self, *, now: float) -> None:
        """Delete what the retention period no longer covers, also while off.

        The copy made before a conversion holds records that are nowhere else,
        so it goes only when tracking is on and says how long to keep them.
        """
        now = _epoch(now, "now")
        backup_days = math.inf
        with self._transaction() as db:
            if db is not None:
                self._expire(db, now)
                enabled, days, _ = self._preferences(db)
                backup_days = days if enabled else math.inf
        self._remove_copies(now=now, backup_days=backup_days)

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
                    self._enabled = self._preferences(db)[0]
                yield db if ready else None
                enabled = ready and self._preferences(db)[0]
                db.execute("COMMIT")
                self._enabled = enabled

    def _prepare(self, db: sqlite3.Connection, create: bool) -> bool:
        """Open a transaction and say whether the file holds a store."""
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA secure_delete = ON")
        converting = self._version(db) == 1
        if converting:
            self._back_up(db)
        page_bytes = db.execute("PRAGMA page_size").fetchone()[0]
        # Both layouts are in the file until the conversion commits.
        db.execute(f"PRAGMA max_page_count = {_MAX_BYTES * (2 if converting else 1) // page_bytes}")
        if db.execute("PRAGMA page_count").fetchone()[0] == 0:
            db.execute("PRAGMA auto_vacuum = FULL")
        db.execute("BEGIN IMMEDIATE")
        version = self._version(db)
        if version > _SCHEMA_VERSION:
            raise OutcomeUnavailable("a newer JR-Bar wrote the outcome store")
        if version == _SCHEMA_VERSION:
            return True
        if version == 1:
            self._convert(db)
        elif db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
            raise _Damaged
        elif create:
            for statement in _SCHEMA:
                db.execute(statement)
            db.execute("INSERT INTO preferences VALUES (1, 0, ?, 0)", (self._unsaved_days,))
        else:
            return False
        db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        return True

    @staticmethod
    def _version(db: sqlite3.Connection) -> int:
        return db.execute("PRAGMA user_version").fetchone()[0]

    @property
    def _backup_path(self) -> Path:
        return self._path.with_name(self._path.name + ".before-sessions")

    def _back_up(self, db: sqlite3.Connection) -> None:
        """Put a whole copy of a version 1 store beside it, then let it be converted.

        The copy gets its final name only when it is complete. One from an
        attempt that did not finish is replaced.
        """
        part = self._path.with_name(self._backup_path.name + ".part")
        for leftover in (part, part.with_name(part.name + "-journal")):
            leftover.unlink(missing_ok=True)
        ensure_private_file(part)
        with closing(sqlite3.connect(part)) as copy:
            db.backup(copy)
        os.replace(part, self._backup_path)

    @staticmethod
    def _convert(db: sqlite3.Connection) -> None:
        """Group a version 1 store's turns by session, in the open transaction.

        Every top-level turn is kept. Worker runs, minutes, categories and
        aliases have no place in this version and stay in the backup.
        """
        # The first version 1 stores were made before turns had starts.
        db.execute("CREATE TABLE IF NOT EXISTS starts (key TEXT PRIMARY KEY, began REAL NOT NULL) WITHOUT ROWID")
        for name in ("preferences", "attempts"):
            db.execute(f"ALTER TABLE {name} RENAME TO old_{name}")
        for statement in _SCHEMA:
            db.execute(statement)
        db.execute("INSERT INTO preferences SELECT one, enabled, retention_days, since FROM old_preferences")
        db.execute("INSERT INTO turns SELECT key, session, at, began FROM old_attempts LEFT JOIN starts USING (key) "
                   "WHERE parent IS NULL")
        tasks = {row["id"]: row for row in db.execute("SELECT id, state, merged_into, touched FROM tasks")}
        latest = {row["session"]: row for row in db.execute(
            "SELECT session, provider, task FROM old_attempts WHERE parent IS NULL ORDER BY at, key")}
        for session, row in latest.items():
            task = tasks[row["task"]]
            while task["merged_into"] is not None:
                task = tasks[task["merged_into"]]
            state = _V1_STATES.get(task["state"], UNREVIEWED)
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?)", (
                session, secrets.token_hex(8), row["provider"], state, None if state == UNREVIEWED else task["touched"]))
        for name in ("old_preferences", "old_attempts", "tasks", "events", "starts", "tracked"):
            db.execute(f"DROP TABLE IF EXISTS {name}")

    def _remove_copies(self, *, now: float = math.inf, backup_days: float = 0) -> None:
        """Copies set aside still hold outcome records, so they expire too."""
        try:
            for pattern, days in ((f"{self._path.name}*.corrupt-*", DEFAULT_RETENTION_DAYS),
                                  (f"{self._backup_path.name}*", backup_days)):
                for copy in self._path.parent.glob(pattern):
                    if copy.lstat().st_mtime <= now - days * _DAY:
                        os.unlink(copy)
        except FileNotFoundError:
            pass
        except OSError as error:
            raise OutcomeUnavailable("a copy of the outcome store could not be deleted") from error

    @staticmethod
    def _preferences(db: sqlite3.Connection) -> tuple[bool, int, float]:
        row = db.execute("SELECT enabled, retention_days, since FROM preferences").fetchone()
        if row is None:
            raise _Damaged
        return bool(row["enabled"]), row["retention_days"], row["since"]

    def _expire(self, db: sqlite3.Connection, now: float) -> None:
        """Delete what is past the retention period or the size limit.

        A session goes once its latest turn and the person's last word on it
        are both that old. Until then it keeps its latest turn.
        """
        _, days, since = self._preferences(db)
        cutoff = now - days * _DAY
        old = db.execute("SELECT 1 FROM turns WHERE at <= ? LIMIT 1", (cutoff,)).fetchone()
        if old is not None:
            db.execute(
                "DELETE FROM turns WHERE at <= :cutoff AND (EXISTS "
                "(SELECT 1 FROM turns AS later WHERE later.session = turns.session AND later.at > turns.at) "
                "OR (SELECT COALESCE(changed, 0) FROM sessions WHERE session = turns.session) <= :cutoff)",
                {"cutoff": cutoff})
        held = db.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
        if held > MAX_TURNS:
            last = db.execute("SELECT at FROM turns ORDER BY at LIMIT 1 OFFSET ?", (held // 10,)).fetchone()
            if last is not None:
                db.execute("DELETE FROM turns WHERE at <= ?", (last["at"],))
                # They must not come back as new work.
                db.execute("UPDATE preferences SET since = ?", (max(since, last["at"]),))
        if old is not None or held > MAX_TURNS:
            self._drop_empty(db)

    @staticmethod
    def _drop_empty(db: sqlite3.Connection) -> None:
        db.execute("DELETE FROM sessions WHERE NOT EXISTS (SELECT 1 FROM turns WHERE turns.session = sessions.session)")
