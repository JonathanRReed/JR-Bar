"""The outcome store never ends a write, a read or a pass above its size limit."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from jrbar import outcome_store
from jrbar.outcome_store import OutcomeStore

START = 1_800_000_000.0
CAP = 20


@pytest.fixture
def path(tmp_path):
    return tmp_path / "state" / "outcomes.sqlite3"


@pytest.fixture
def store(path):
    opened = OutcomeStore(path)
    opened.configure({"enabled": True}, now=START)
    return opened


@pytest.fixture
def small(monkeypatch):
    """Lower the limit, after a test has put more than that in the store."""
    def apply(limit=CAP):
        monkeypatch.setattr(outcome_store, "MAX_COMPLETIONS", limit)
    return apply


def finish(store, name, at, *, session=None, parent=None, now=None):
    store.observe(key=name, session=session or name, provider="claude", at=START + at,
                  now=START + (at if now is None else now), parent=parent)


def decide(store, task, action, at, **details):
    [row] = [row for row in tasks(store, at) if row["id"] == task]
    store.decide({"id": task, "revision": row["revision"], "action": action, **details}, now=START + at)


def tasks(store, at):
    return store.snapshot(now=START + at)["tasks"]


def keys(path):
    with closing(sqlite3.connect(path)) as db:
        return {row[0] for row in db.execute("SELECT key FROM attempts")}


def loose_rows(path):
    """Rows that name a task or an attempt the store no longer has."""
    with closing(sqlite3.connect(path)) as db:
        return [db.execute(query).fetchone()[0] for query in (
            "SELECT COUNT(*) FROM attempts WHERE task NOT IN (SELECT id FROM tasks)",
            "SELECT COUNT(*) FROM events WHERE task NOT IN (SELECT id FROM tasks)",
            "SELECT COUNT(*) FROM starts WHERE key NOT IN (SELECT key FROM attempts)",
            "SELECT COUNT(*) FROM tasks WHERE id NOT IN (SELECT task FROM attempts WHERE task IS NOT NULL)",
            "SELECT COUNT(*) FROM tasks WHERE merged_into NOT IN (SELECT id FROM tasks)",
        )]


@pytest.mark.parametrize("parent", [None, "nobody"])
def test_the_write_that_passes_the_limit_also_makes_room(store, path, small, parent):
    small()
    for index in range(CAP):
        finish(store, f"work-{index}", index + 1, parent=parent)
    assert len(keys(path)) == CAP
    finish(store, "last", CAP + 1, parent=parent)
    assert keys(path) == {f"work-{index}" for index in range(3, CAP)} | {"last"}


def test_a_repeat_or_a_refused_completion_at_the_limit_deletes_nothing(store, path, small):
    small()
    for index in range(CAP):
        finish(store, f"work-{index}", index + 1)
    before = keys(path)
    finish(store, "work-0", 1, now=CAP + 1)
    finish(store, "too-early", -5, now=CAP + 1)
    assert keys(path) == before


@pytest.mark.parametrize("first", ["prune", "snapshot", "observe", "configure"])
def test_one_call_brings_an_oversized_store_under_the_limit(store, path, small, first):
    for index in range(5 * CAP):
        finish(store, f"work-{index}", index + 1)
    small()
    opened, now = OutcomeStore(path), START + 5 * CAP + 1
    {
        "prune": lambda: opened.prune(now=now),
        "snapshot": lambda: opened.snapshot(now=now),
        "observe": lambda: finish(opened, "work-0", 1, now=5 * CAP + 1),
        "configure": lambda: opened.configure({"timezone": "UTC"}, now=now),
    }[first]()
    assert keys(path) == {f"work-{index}" for index in range(4 * CAP, 5 * CAP)}
    assert store.snapshot(now=now)["since"] == START + 4 * CAP
    assert loose_rows(path) == [0] * 5


def test_old_workers_of_a_kept_task_do_not_hide_what_can_go(store, path, small):
    """Most of the oldest rows are workers whose task is still in use."""
    for index in range(15):
        finish(store, f"helper-{index}", index + 1, parent="busy")
    finish(store, "busy", 16)
    for index in range(10):
        finish(store, f"work-{index}", 20 + index)
    [busy] = [row["id"] for row in tasks(store, 30) if row["children"]]
    decide(store, busy, "needs_work", 40)
    small()
    store.prune(now=START + 41)
    assert keys(path) == {f"helper-{index}" for index in range(15)} | {"busy"} | {
        f"work-{index}" for index in range(6, 10)}
    assert [row["children"] for row in tasks(store, 41) if row["id"] == busy] == [15]


def test_a_task_with_more_workers_than_the_limit_goes_whole(store, path, small):
    """Keeping it with fewer workers would report a count that is not true."""
    for index in range(CAP + 5):
        finish(store, f"helper-{index}", index + 1, parent="busy")
    finish(store, "busy", 50)
    finish(store, "later", 60)
    small()
    store.prune(now=START + 61)
    assert keys(path) == {"later"}
    assert store.snapshot(now=START + 61)["since"] == START + 50


def test_a_worker_that_outlived_its_deleted_task_still_counts_to_the_limit(store, path, small):
    finish(store, "parent", 1)
    for index in range(CAP + 5):
        finish(store, f"helper-{index}", 10 + index, parent="parent")
    small()
    store.prune(now=START + 100)
    assert keys(path) == {f"helper-{index}" for index in range(5, CAP + 5)}
    assert tasks(store, 100) == []


def test_linked_tasks_go_or_stay_together(store, path, small):
    for name, at in (("old-source", 1), ("old-target", 2), ("kept-source", 3), ("kept-target", 4)):
        finish(store, name, at)
    finish(store, "kept-helper", 2.5, parent="kept-source", now=5)
    ids = [row["id"] for row in tasks(store, 5)]
    for (source, target), at in ((ids[:2], 6), (ids[2:], 90)):
        [row] = [row for row in tasks(store, at) if row["id"] == target]
        decide(store, source, "link", at, target_id=target, target_revision=row["revision"])
    for index in range(CAP):
        finish(store, f"work-{index}", 10 + index, now=91)
    small()
    store.prune(now=START + 92)
    assert keys(path) == {"kept-source", "kept-target", "kept-helper"} | {
        f"work-{index}" for index in range(3, CAP)}
    [kept] = [row for row in tasks(store, 92) if row["id"] == ids[3]]
    assert (kept["attempts"], kept["children"]) == (2, 1)
    assert loose_rows(path) == [0] * 5


def test_completions_at_one_instant_still_end_under_the_limit(store, path, small):
    for index in range(2 * CAP):
        finish(store, f"work-{index}", 1)
    small()
    store.prune(now=START + 2)
    assert keys(path) == set()


def test_a_write_below_the_limit_counts_once_and_ranks_nothing(store, small, monkeypatch):
    small()
    statements, connect = [], sqlite3.connect

    def traced(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_trace_callback(statements.append)
        return db

    monkeypatch.setattr(outcome_store.sqlite3, "connect", traced)
    monkeypatch.setattr(OutcomeStore, "_ages", lambda *_: pytest.fail("ranked every attempt"))
    for index in range(CAP):
        statements.clear()
        finish(store, f"work-{index}", index + 1)
        assert statements.count("SELECT COUNT(*) FROM attempts") == 1
