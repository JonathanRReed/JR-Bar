"""A store with one task per turn becomes one line per session, in place.

The old store is made with the old version's own schema and synthetic rows.
The interrupted run is a real one: a child process kills itself inside the
conversion's transaction.
"""

from __future__ import annotations

import os
import signal
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from jrbar import outcome_store
from jrbar.outcome_store import OutcomeStore, OutcomeUnavailable

DAY = 86_400.0
START = 1_800_000_000.0
NOW = START + 2 * DAY

# Version 1, as it shipped in the unreleased builds.
OLD_SCHEMA = """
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
PRAGMA user_version = 1;
"""
LATER_TABLES = """
CREATE TABLE tracked (started REAL NOT NULL, ended REAL NOT NULL);
CREATE TABLE starts (key TEXT PRIMARY KEY, began REAL NOT NULL) WITHOUT ROWID;
CREATE TRIGGER starts_go_with_attempts AFTER DELETE ON attempts BEGIN DELETE FROM starts WHERE key = OLD.key; END;
"""
#: Each session's turns, as the state of each turn's task.
OLD_SESSIONS = {
    "never": ["unreviewed"] * 48,
    "kept": ["unreviewed", "discarded", "accepted"],
    "dropped": ["discarded"],
    "ignored": ["ignored"],
    "again": ["accepted", "unreviewed"],
    "asked": ["needs_work"],
}


def old_store(path, *, first_builds=False):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path.touch(mode=0o600)
    with closing(sqlite3.connect(path)) as db:
        db.executescript(OLD_SCHEMA + ("" if first_builds else LATER_TABLES))
        db.execute("INSERT INTO preferences VALUES (1, 1, 90, 'UTC', ?)", (START,))
        at = START
        for session, states in OLD_SESSIONS.items():
            for index, state in enumerate(states):
                at += 60
                name = f"{session}-{index}"
                db.execute("INSERT INTO tasks VALUES (?, 1, ?, 'Synthetic alias', 'code', NULL, ?)",
                           (name, state, at + DAY))
                db.execute("INSERT INTO attempts VALUES (?, ?, ?, NULL, 'codex', ?, NULL)", (name, name, session, at))
                if not first_builds:
                    db.execute("INSERT INTO starts VALUES (?, ?)", (name, at - 30))
        # This one was linked into work the person accepted.
        db.execute("INSERT INTO tasks VALUES ('linked-0', 1, 'unreviewed', NULL, NULL, 'kept-2', ?)", (at,))
        db.execute("INSERT INTO attempts VALUES ('linked-0', 'linked-0', 'linked', NULL, 'claude', ?, NULL)", (at + 60,))
        for index in range(30):
            db.execute("INSERT INTO attempts VALUES (?, NULL, ?, 'never', 'codex', ?, NULL)",
                       (f"worker-{index}", f"worker-{index}", START + index))
        db.commit()
    return path


def rows(path, query):
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        return db.execute(query).fetchall()


@pytest.fixture
def path(tmp_path):
    return old_store(tmp_path / "state" / "outcomes.sqlite3")


TURNS = "SELECT key, session, at FROM {} WHERE {} ORDER BY key"


def test_every_turn_is_kept_under_one_line_per_session(path):
    before = rows(path, TURNS.format("attempts", "parent IS NULL"))
    saved = path.read_bytes()
    store = OutcomeStore(path)
    assert store.enabled is True
    assert rows(path, TURNS.format("turns", "1")) == before and len(before) == 57
    record = store.snapshot(now=NOW)
    assert (record["retention_days"], record["since"]) == (90, START)
    assert {row["session"]: (row["state"], row["turns"]) for row in record["sessions"]} == {
        "never": ("unreviewed", 48), "kept": ("kept", 3), "dropped": ("not_kept", 1), "ignored": ("skipped", 1),
        "again": ("unreviewed", 2), "asked": ("unreviewed", 1), "linked": ("kept", 1)}
    assert all(row["began"] == row["first_at"] - 30 for row in record["sessions"] if row["session"] != "linked")
    assert b"Synthetic alias" not in path.read_bytes()

    copy = path.with_name(path.name + ".before-sessions")
    assert sorted(path.parent.iterdir()) == [path, copy]
    assert stat.S_IMODE(copy.stat().st_mode) == 0o600
    assert copy.stat().st_size == len(saved)
    for table in ("tasks", "attempts", "starts"):
        assert len(rows(copy, f"SELECT * FROM {table}")) == {"tasks": 57, "attempts": 87, "starts": 56}[table]


def test_a_store_from_before_starts_were_kept_converts_too(tmp_path):
    path = old_store(tmp_path / "state" / "outcomes.sqlite3", first_builds=True)
    record = OutcomeStore(path).snapshot(now=NOW)
    assert sum(row["turns"] for row in record["sessions"]) == 57
    assert {row["began"] for row in record["sessions"]} == {None}


def test_it_converts_once_and_then_records_as_usual(path):
    store = OutcomeStore(path)
    copy = path.with_name(path.name + ".before-sessions")
    made = copy.stat()
    first = store.snapshot(now=NOW)
    assert OutcomeStore(path).snapshot(now=NOW) == first
    assert copy.stat().st_mtime_ns == made.st_mtime_ns and copy.stat().st_ino == made.st_ino
    store.observe(key="dropped-0", session="dropped", provider="codex", at=START + 52 * 60, now=NOW)
    store.observe(key="next", session="dropped", provider="codex", at=NOW, now=NOW)
    assert next(row for row in store.snapshot(now=NOW)["sessions"] if row["session"] == "dropped")["turns"] == 2


@pytest.fixture
def converted(path):
    """A converted store, its copy and when the copy was made. It keeps records for 90 days."""
    store = OutcomeStore(path)
    copy = path.with_name(path.name + ".before-sessions")
    return store, copy, copy.stat().st_mtime


def test_the_copy_is_kept_as_long_as_the_person_keeps_outcomes(converted):
    store, copy, made = converted
    store.prune(now=made + 8 * DAY)
    assert copy.exists()
    store.configure({"retention_days": 365}, now=made + 80 * DAY)
    store.prune(now=made + 91 * DAY)
    assert copy.exists(), "a longer setting keeps the copy longer too"
    store.prune(now=made + 365 * DAY - 10)
    assert copy.exists()
    store.prune(now=made + 365 * DAY + 10)
    assert not copy.exists()


def test_the_copy_is_kept_while_tracking_is_off_or_the_store_cannot_be_read(converted, path):
    store, copy, made = converted
    store.configure({"enabled": False}, now=made)
    store.prune(now=made + 1000 * DAY)
    assert copy.exists()
    store.configure({"enabled": True}, now=made + 1000 * DAY)
    path.write_bytes(b"not a database" * 100)
    for _ in range(2):  # Damaged, and then set aside with nothing in its place.
        try:
            store.prune(now=made + 1000 * DAY)
        except OutcomeUnavailable:
            pass
        assert copy.exists()


def test_delete_all_removes_the_copy_at_once(converted, path):
    store, _copy, made = converted
    store.configure({"enabled": False}, now=made)
    store.configure({"delete": True}, now=made)
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("fails", ["_back_up", "_convert"])
def test_a_conversion_that_fails_changes_nothing_and_is_tried_again(path, monkeypatch, fails):
    saved = path.read_bytes()

    def full(*_args):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(OutcomeStore, fails, full)
        store = OutcomeStore(path)
        assert store.enabled is False
        with pytest.raises(OutcomeUnavailable):
            store.snapshot(now=NOW)
    assert path.read_bytes() == saved
    assert len(store.snapshot(now=NOW)["sessions"]) == 7


# The child stops itself with the old tables dropped, the new ones written into
# the file itself and nothing committed.
KILLED = """
import os, signal, sys
from jrbar.outcome_store import OutcomeStore

convert = OutcomeStore._convert

def convert_then_die(db):
    db.execute("PRAGMA cache_size = 1")
    convert(db)
    os.kill(os.getpid(), signal.SIGKILL)

OutcomeStore._convert = staticmethod(convert_then_die)
OutcomeStore(sys.argv[1])
"""


def test_a_process_killed_inside_the_conversion_leaves_the_old_store(path):
    saved = path.read_bytes()
    child = subprocess.run(
        [sys.executable, "-c", KILLED, str(path)], capture_output=True, timeout=60,
        env={**os.environ, "PYTHONPATH": str(Path(outcome_store.__file__).parents[1])},
    )
    assert child.returncode == -signal.SIGKILL, child.stderr.decode()
    assert path.read_bytes() != saved, "the child died before it had written anything"
    # What the previous version does when it opens the file: SQLite puts it back.
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute("SELECT COUNT(*) FROM tasks").fetchone() == (57,)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert path.read_bytes() == saved
    assert sum(row["turns"] for row in OutcomeStore(path).snapshot(now=NOW)["sessions"]) == 57
