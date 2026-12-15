"""Outcome records after a crash, a restart and a sleep.

The crash is a real one. A child process opens a temporary store and kills
itself inside the decision's SQLite transaction. That child is the only
process a test here kills. No daemon, socket or device is involved, every
clock is passed in and every wait has a timeout.
"""

from __future__ import annotations

import hashlib
import os
import signal
import socket
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from jrbar import outcome_store
from jrbar.outcome_store import OutcomeError, OutcomeStore
from tests.test_outcome_runtime import Bench

START = 1_800_000_000.0
HOUR = 3600.0
DAY = 24 * HOUR
FINISHED = ("first", "second", "third")

# The child makes the decision the test retries afterwards, and kills itself
# at the point named in its last argument. ``rows_written`` is after the
# decision's rows are written and before the commit. ``pages_in_the_file`` is
# the same moment, after SQLite has also written the changed pages into the
# database file. ``after_commit`` is after the commit and before any reply.
CRASHING_DECISION = """
import os, signal, sys
from jrbar.outcome_store import OutcomeStore

path, task, revision, now, point = sys.argv[1:]
write_rows = OutcomeStore._apply

def crash():
    os.kill(os.getpid(), signal.SIGKILL)

def write_rows_then_crash(store, db, *args):
    write_rows(store, db, *args)
    if point == "pages_in_the_file":
        # With one page of cache, SQLite writes the changed pages out to read others.
        db.execute("PRAGMA cache_size = 1")
        db.execute("SELECT COUNT(*) FROM attempts NOT INDEXED").fetchone()
        db.execute("SELECT COUNT(*) FROM events").fetchone()
    if point != "after_commit":
        crash()

OutcomeStore._apply = write_rows_then_crash
OutcomeStore(path).decide(
    {"id": task, "revision": int(revision), "action": "accept", "minutes": 7}, now=float(now))
crash()
"""


def digest(name):
    return hashlib.sha256(name.encode()).hexdigest()


def offer_all(store):
    """What a daemon does after a restart: it offers every completion again."""
    for index, name in enumerate(FINISHED):
        at = START + 1 + index
        store.observe(key=digest(f"key:{name}"), session=digest(f"session:{name}"), provider="claude", at=at, now=at)


def stored(path, table):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


# A crash.


@pytest.mark.parametrize(
    ("point", "journal_left", "file_changed", "applied"),
    [
        ("rows_written", True, False, False),
        ("pages_in_the_file", True, True, False),
        ("after_commit", False, True, True),
    ],
)
def test_a_process_killed_inside_a_decision_leaves_all_of_it_or_none(
    tmp_path, point, journal_left, file_changed, applied,
):
    path = tmp_path / "state" / "outcomes.sqlite3"
    store = OutcomeStore(path)
    store.configure({"enabled": True}, now=START)
    offer_all(store)
    before = store.snapshot(now=START + 9)["tasks"]
    task = before[0]
    decision = {"id": task["id"], "revision": task["revision"], "action": "accept", "minutes": 7}
    saved = path.read_bytes()

    child = subprocess.run(
        [sys.executable, "-c", CRASHING_DECISION, str(path), task["id"], str(task["revision"]), str(START + 10), point],
        env={**os.environ, "PYTHONPATH": str(Path(outcome_store.__file__).parents[1])},
        capture_output=True,
        timeout=60,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr.decode()
    journal = path.with_name(path.name + "-journal")
    assert (journal.exists(), path.read_bytes() != saved) == (journal_left, file_changed)

    restarted = OutcomeStore(path)
    assert restarted.enabled
    if not applied:
        assert path.read_bytes() == saved, "the half-written decision is still in the file"
    offer_all(restarted)
    after = restarted.snapshot(now=START + 11)["tasks"]
    assert after[1:] == before[1:]
    assert after[0]["revision"] == task["revision"] + applied
    if not applied:
        assert after == before

    # The person's answer never arrived, so the app sends the decision again.
    try:
        restarted.decide(decision, now=START + 12)
        retried = "ok"
    except OutcomeError as error:
        retried = error.code
    assert retried == ("conflict" if applied else "ok")
    kept = restarted.snapshot(now=START + 13)["tasks"][0]
    assert kept["state"] == "accepted"
    assert [(entry["action"], entry["minutes"], entry["undone"]) for entry in kept["history"]] == [("accept", 7, False)]
    assert [entry.name for entry in path.parent.iterdir()] == [path.name], "a journal or a damaged copy is left"
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


# A restart.


@pytest.fixture
def offline(monkeypatch):
    """Opening any socket fails. ``capture`` logs a failure, so ``bench`` also reads the log."""

    def refuse(*_args, **_kwargs):
        raise AssertionError("outcome collection opened a socket")

    for name in ("socket", "create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, refuse)


@pytest.fixture
def bench(tmp_path, offline):
    (tmp_path / "state").mkdir(mode=0o700)
    made = Bench(tmp_path)
    with made.hooks:
        yield made
    assert made.logs == []


def queue_without_writing(bench):
    """A refresh whose write never runs, as when the daemon dies or the lid closes."""
    bench.runtime.capture(bench.hooks.monitor.snapshot(), bench.submitted.append)
    assert len(bench.submitted) == 1


def test_a_restart_records_what_the_dead_daemon_had_only_queued_and_changes_no_reviewed_task(bench):
    bench.enable()
    bench.turn(session="reviewed")
    bench.refresh()
    [row] = bench.rows()
    bench.runtime.decide({"id": row["id"], "revision": row["revision"], "action": "accept", "minutes": 3})
    [reviewed] = bench.rows()
    bench.turn(session="queued")
    queue_without_writing(bench)
    assert stored(bench.runtime.path, "attempts") == 1
    bench.submitted.clear()  # The queue was in the dead daemon's memory.

    for _ in range(2):
        bench.restart()  # Its refresh opens the store. The next one compares.
        bench.refresh()
        newest, oldest = bench.rows()
        assert oldest == reviewed, "a replay must not raise the revision the app holds"
        assert (newest["state"], newest["attempts"]) == ("unreviewed", 1)
    assert stored(bench.runtime.path, "attempts") == 2


# A sleep. The wall clock jumps, and the monotonic clock may or may not.


def sleep(bench, seconds, *, monotonic_ran=False):
    bench.hooks.wall += seconds
    if monotonic_ran:
        bench.hooks.monotonic += seconds


@pytest.mark.parametrize("monotonic_ran", [False, True])
def test_a_sleep_moves_no_completion_time_and_collection_opens_no_socket(bench, monotonic_ran):
    bench.enable()
    bench.turn(session="written")
    finished = [bench.hooks.wall]
    bench.refresh()
    bench.turn(session="queued")
    finished.append(bench.hooks.wall)
    queue_without_writing(bench)
    bench.event("UserPromptSubmit", session="running", prompt="synthetic")

    sleep(bench, 9 * HOUR, monotonic_ran=monotonic_ran)
    bench.event("Stop", session="running")
    finished.append(bench.hooks.wall)
    bench.refresh()

    assert sorted(row["completed_at"] for row in bench.rows()) == finished
    eligible = [
        bench.runtime.report({"start": day, "end": day}, private=False)["summary"]["eligible"]
        for day in ("2026-12-06", "2026-12-07")
    ]
    assert eligible == [2, 1], "the night's sleep moved a task to another date"


def deliver_late(bench, gap):
    """A turn the hook shim queued while no daemon listened, read ``gap`` seconds later."""
    bench.hooks.tick(5)
    stamped = bench.hooks.now
    sleep(bench, gap)
    for name in ("UserPromptSubmit", "Stop"):
        payload = {"hook_event_name": name, "session_id": "queued", "cwd": "/work/demo"}
        bench.hooks.send("claude", payload, stamp=stamped.isoformat())
    bench.refresh()
    return stamped.timestamp()


def test_a_stop_delivered_after_the_gap_is_recorded_at_the_time_on_its_stamp(bench):
    bench.enable()
    stamped = deliver_late(bench, HOUR / 2)
    assert [row["completed_at"] for row in bench.rows()] == [stamped]


def test_a_stop_delivered_two_hours_late_is_still_a_task(bench):
    bench.enable()
    stamped = deliver_late(bench, 2 * HOUR)
    assert [row["completed_at"] for row in bench.rows()] == [stamped]


def cleanups_owed(bench):
    """How many writes one idle refresh asks for. They run before this returns."""
    bench.runtime.capture(bench.hooks.monitor.snapshot(), bench.submitted.append)
    owed = len(bench.submitted)
    while bench.submitted:
        bench.submitted.pop(0)()
    return owed


def test_the_hourly_cleanup_runs_once_after_a_wake_and_once_after_the_clock_is_set_back(bench):
    bench.enable()
    assert [cleanups_owed(bench), cleanups_owed(bench)] == [1, 0]
    sleep(bench, 2 * HOUR)
    assert [cleanups_owed(bench), cleanups_owed(bench)] == [1, 0]
    sleep(bench, -5 * HOUR)
    assert [cleanups_owed(bench), cleanups_owed(bench)] == [1, 0]


def test_a_sleep_longer_than_retention_deletes_the_old_task_and_drops_the_queued_one_on_the_first_write(bench):
    bench.enable()
    bench.runtime.configure({"retention_days": 7})
    bench.turn(session="written")
    bench.refresh()
    bench.turn(session="queued")
    queue_without_writing(bench)

    sleep(bench, 8 * DAY)
    bench.turn(session="after")
    bench.refresh()

    assert (stored(bench.runtime.path, "tasks"), stored(bench.runtime.path, "attempts")) == (1, 1)
    assert [row["completed_at"] for row in bench.rows()] == [bench.hooks.wall]
