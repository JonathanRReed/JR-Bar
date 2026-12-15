"""The private record of which finished work the person kept."""

from __future__ import annotations

import hashlib
import sqlite3
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from jrbar import outcome_store
from jrbar.outcome_store import OutcomeError, OutcomeStore, OutcomeUnavailable

DAY = 86_400.0
START = 1_800_000_000.0


def digest(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


@pytest.fixture
def path(tmp_path):
    return tmp_path / "state" / "outcomes.sqlite3"


@pytest.fixture
def store(path):
    opened = OutcomeStore(path)
    opened.configure({"enabled": True}, now=START)
    return opened


def finish(store, name, at, *, session=None, parent=None, now=None):
    store.observe(
        key=digest(f"key:{name}"),
        session=digest(f"session:{session or name}"),
        provider="claude",
        at=at,
        now=at if now is None else now,
        parent=None if parent is None else digest(f"session:{parent}"),
    )


def tasks(store, now):
    return store.snapshot(now=now)["tasks"]


def decide(store, task, action, now, **extra):
    live = next(row for row in tasks(store, now) if row["id"] == task)
    return store.decide({"id": task, "revision": live["revision"], "action": action, **extra}, now=now)


def newest(store, now):
    return max(tasks(store, now), key=lambda row: row["completed_at"])["id"]


def verdicts(row):
    """The decisions that still stand, oldest first."""
    return [entry["action"] for entry in row["history"]
            if not entry["undone"] and entry["action"] in {"accept", "needs_work", "discard", "reopen"}]


def test_acceptance_fixture_totals(store):
    ids = []
    for index in range(10):
        at = START + 60 * (index + 1)
        finish(store, f"work-{index}", at)
        ids.append(newest(store, at))
    first_pass, reworked, discarded, unreviewed = ids[:4], ids[4:6], ids[6], ids[7:]
    for task in first_pass:
        decide(store, task, "accept", START + DAY)
    decide(store, first_pass[0], "reopen", START + 2 * DAY)
    for task in reworked:
        decide(store, task, "needs_work", START + DAY)
    for index in (4, 5):
        finish(store, f"work-{index}-again", START + 2 * DAY, session=f"work-{index}")
        decide(store, ids[index], "accept", START + 3 * DAY)
    decide(store, discarded, "discard", START + DAY)

    for _ in range(2):
        finish(store, "work-0", START + 60)
    finish(store, "child-0", START + 50, parent="work-0")
    finish(store, "child-1", START + 55, parent="work-0")
    finish(store, "child-2", START + 110, parent="work-1")
    finish(store, "child-3", START + 2 * DAY - 5, parent="work-4")

    rows = tasks(store, START + 12 * DAY)
    assert sorted(row["id"] for row in rows) == sorted(ids)
    by_id = {row["id"]: row for row in rows}
    states = [row["state"] for row in rows]
    assert {state: states.count(state) for state in states} == {
        "accepted": 5, "needs_work": 1, "discarded": 1, "unreviewed": 3,
    }
    assert {row["id"] for row in rows if row["state"] == "unreviewed"} == set(unreviewed)
    reviewed = [row for row in rows if verdicts(row)]
    assert len(reviewed) == 7
    assert sum(verdicts(row)[0] == "accept" for row in reviewed) == 4
    accepted_once = [row for row in reviewed if "accept" in verdicts(row)]
    assert len(accepted_once) == 6
    assert [row["id"] for row in accepted_once if "reopen" in verdicts(row)] == [first_pass[0]]
    assert [by_id[task]["children"] for task in ids[:6]] == [2, 1, 0, 0, 1, 0]
    assert [by_id[task]["attempts"] for task in ids[:6]] == [1, 1, 1, 1, 2, 2]


def only(store, now):
    [row] = tasks(store, now)
    return row


def refused(code, call, *args, **kwargs):
    with pytest.raises(OutcomeError) as caught:
        call(*args, **kwargs)
    assert caught.value.code == code


def link(store, source, target, now):
    live = {row["id"]: row["revision"] for row in tasks(store, now)}
    return store.decide({
        "action": "link", "id": source, "revision": live[source],
        "target_id": target, "target_revision": live[target],
    }, now=now)


# Off, and turning on.

def test_nothing_is_written_until_tracking_is_on(path):
    store = OutcomeStore(path)
    defaults = {"enabled": False, "retention_days": 30, "timezone": "local"}
    assert store.enabled is False
    assert store.configure({}, now=START) == defaults
    assert store.configure({"delete": True, "enabled": False}, now=START) == defaults
    finish(store, "early", START + 1)
    store.prune(now=START + 2)
    assert store.snapshot(now=START + 2) == {**defaults, "since": None, "tasks": []}
    refused("disabled", store.decide, {"id": "a", "revision": 1, "action": "accept"}, now=START)
    assert not path.parent.exists()


def test_preferences_picked_before_tracking_is_on_are_used_by_it(path):
    store = OutcomeStore(path)
    picked = store.configure({"retention_days": 90, "timezone": "America/Chicago"}, now=START)
    assert picked == {"enabled": False, "retention_days": 90, "timezone": "America/Chicago"}
    assert not path.parent.exists()
    assert store.configure({"enabled": True}, now=START) == {**picked, "enabled": True}
    assert OutcomeStore(path).configure({}, now=START) == {**picked, "enabled": True}


def test_the_file_is_private(store, path):
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_the_switch_is_read_without_the_disk(store, path, monkeypatch):
    def no_disk(*_args, **_kwargs):
        raise AssertionError("the disk was read")

    monkeypatch.setattr(outcome_store.sqlite3, "connect", no_disk)
    assert store.enabled is True


def test_reading_preferences_writes_nothing(store, path):
    before = path.stat().st_mtime_ns, path.read_bytes()
    store.configure({}, now=START + 5)
    assert (path.stat().st_mtime_ns, path.read_bytes()) == before


@pytest.mark.parametrize(("args", "code"), [
    ({"enabled": 1}, "invalid_args"),
    ({"enabled": None}, "invalid_args"),
    ({"delete": "yes"}, "invalid_args"),
    ({"retention_days": "30"}, "invalid_args"),
    ({"retention_days": True}, "invalid_args"),
    ({"retention_days": 31}, "invalid_value"),
    ({"timezone": 5}, "invalid_args"),
    ({"timezone": ""}, "invalid_value"),
    ({"timezone": "America"}, "invalid_value"),
    ({"timezone": "Mars/Olympus"}, "invalid_value"),
    ({"timezone": "../../etc/passwd"}, "invalid_value"),
])
def test_a_bad_preference_changes_nothing(store, args, code):
    before = store.configure({}, now=START)
    refused(code, store.configure, {"retention_days": 7, **args}, now=START)
    assert store.configure({}, now=START) == before


def test_turning_off_keeps_records_and_stops_captures_and_decisions(store):
    finish(store, "kept", START + 1)
    row = only(store, START + 1)
    store.configure({"enabled": False}, now=START + 2)
    finish(store, "missed", START + 3)
    refused("disabled", store.decide, {"id": row["id"], "revision": 1, "action": "accept"}, now=START + 3)
    assert only(store, START + 3) == row
    store.configure({"enabled": True}, now=START + 10)
    finish(store, "missed", START + 3, now=START + 11)
    assert only(store, START + 11) == row
    assert store.snapshot(now=START + 11)["since"] == START + 10


# Completions.

@pytest.mark.parametrize("at", [START - 60, START])
def test_work_finished_before_tracking_is_never_imported(store, at):
    finish(store, "past", at, now=START + 60)
    assert tasks(store, START + 60) == []


def test_a_completion_ahead_of_the_clock_waits_for_it(store):
    finish(store, "ahead", START + 100, now=START + 50)
    assert tasks(store, START + 50) == []
    finish(store, "ahead", START + 100, now=START + 100)
    assert only(store, START + 100)["completed_at"] == START + 100


def test_a_clock_set_back_loses_nothing_and_imports_nothing(store):
    finish(store, "work", START + 100)
    decide(store, only(store, START + 100)["id"], "accept", START + 200)
    finish(store, "before", START - 500, now=START - 400)
    store.prune(now=START - 400)
    decide(store, only(store, START - 400)["id"], "reopen", START - 300)
    row = only(store, START - 300)
    assert [entry["action"] for entry in row["history"]] == ["accept", "reopen"]


def test_repeats_and_restarts_change_nothing(store, path):
    finish(store, "work", START + 1)
    before = store.snapshot(now=START + 2)
    finish(store, "work", START + 1, now=START + 2)
    again = OutcomeStore(path)
    assert again.enabled is True
    finish(again, "work", START + 1, now=START + 2)
    assert again.snapshot(now=START + 2) == before


@pytest.mark.parametrize("bad", [
    {"key": "/Users/someone/project"}, {"session": "fix the login bug"}, {"provider": ""},
    {"parent": "x" * 129}, {"key": None}, {"at": float("nan")}, {"at": -1}, {"now": True},
    {"parent": digest("session")},
])
def test_only_opaque_identifiers_and_real_times_are_stored(store, bad):
    good = {"key": digest("key"), "session": digest("session"), "provider": "claude", "at": START + 1,
            "now": START + 1}
    refused("invalid_args", store.observe, **{**good, **bad})
    assert tasks(store, START + 1) == []


def test_each_finished_turn_is_its_own_task_until_one_needs_work(store):
    finish(store, "turn-1", START + 1, session="chat")
    finish(store, "turn-2", START + 2, session="chat")
    first, second = (row["id"] for row in tasks(store, START + 2))
    decide(store, first, "accept", START + 3)
    finish(store, "turn-3", START + 4, session="chat")
    assert [row["attempts"] for row in tasks(store, START + 4)] == [1, 1, 1]
    decide(store, second, "needs_work", START + 5)
    finish(store, "turn-4", START + 6, session="chat")
    finish(store, "elsewhere", START + 7)
    assert [row["attempts"] for row in tasks(store, START + 7)] == [1, 2, 1, 1]


def test_two_tasks_waiting_in_one_session_are_not_guessed_between(store):
    finish(store, "turn-1", START + 1, session="chat")
    finish(store, "turn-2", START + 2, session="chat")
    for row in tasks(store, START + 2):
        decide(store, row["id"], "needs_work", START + 3)
    finish(store, "turn-3", START + 4, session="chat")
    assert [(row["state"], row["attempts"]) for row in tasks(store, START + 4)] == [
        ("needs_work", 1), ("needs_work", 1), ("unreviewed", 1)]


def test_a_completion_from_before_the_request_does_not_answer_it(store):
    finish(store, "turn-1", START + 1, session="chat")
    decide(store, only(store, START + 1)["id"], "needs_work", START + 10)
    finish(store, "turn-2", START + 9, session="chat", now=START + 11)
    assert [row["attempts"] for row in tasks(store, START + 11)] == [1, 1]
    # A second request does not turn the answer to the first one away.
    decide(store, tasks(store, START + 11)[0]["id"], "needs_work", START + 30)
    finish(store, "turn-3", START + 20, session="chat", now=START + 31)
    assert [row["attempts"] for row in tasks(store, START + 31)] == [2, 1]


# Workers.

@pytest.mark.parametrize("parent_first", [True, False])
def test_workers_count_with_the_nearest_parent_completion(store, parent_first):
    parents = [("turn-1", START + 100), ("turn-2", START + 200)]
    workers = [("w1", START + 90), ("w2", START + 110), ("w3", START + 150), ("w4", START + 900)]

    def record_parents():
        for name, at in parents:
            finish(store, name, at, session="chat", now=START + 1000)

    if parent_first:
        record_parents()
    for name, at in workers:
        finish(store, name, at, parent="chat", now=START + 1000)
    if not parent_first:
        assert tasks(store, START + 1000) == []
        record_parents()
    assert [(row["attempts"], row["children"]) for row in tasks(store, START + 1000)] == [(1, 2), (1, 2)]


def test_children_counts_worker_sessions_and_reaches_through_a_worker(store):
    finish(store, "main", START + 100)
    finish(store, "worker-a", START + 80, session="worker", parent="main", now=START + 100)
    finish(store, "worker-b", START + 90, session="worker", parent="main", now=START + 100)
    finish(store, "helper", START + 70, parent="worker", now=START + 100)
    finish(store, "lost", START + 70, parent="nobody", now=START + 100)
    row = only(store, START + 100)
    assert (row["attempts"], row["children"], row["sessions"]) == (1, 2, 1)
    assert row["revision"] == 1


def test_workers_that_name_each_other_end_the_lookup(store):
    finish(store, "a", START + 1, parent="b")
    finish(store, "b", START + 2, parent="a")
    assert tasks(store, START + 2) == []


def test_a_task_that_turns_out_to_be_a_worker_is_dropped_unless_reviewed(store):
    finish(store, "main", START + 5)
    finish(store, "late-link", START + 3, now=START + 5)
    assert len(tasks(store, START + 5)) == 2
    finish(store, "late-link", START + 3, parent="main", now=START + 6)
    assert only(store, START + 6)["children"] == 1

    finish(store, "reviewed", START + 7)
    decide(store, newest(store, START + 7), "accept", START + 8)
    finish(store, "reviewed", START + 7, parent="main", now=START + 9)
    assert len(tasks(store, START + 9)) == 2


# Decisions.

def test_the_whole_review_flow(store, path):
    finish(store, "draft", START + 1, session="chat")
    task = only(store, START + 1)["id"]
    reply = decide(store, task, "accept", START + 10, minutes=12, category="code", alias=" Login page ")
    assert reply == {"ok": True}
    decide(store, task, "reopen", START + 20)
    finish(store, "redo", START + 30, session="chat")
    decide(store, task, "accept", START + 40, minutes=0)
    expected = {
        "id": task, "revision": 5, "state": "accepted", "provider": "claude", "category": "code",
        "alias": "Login page", "completed_at": START + 1, "latest_at": START + 30,
        "attempts": 2, "children": 0, "sessions": 1,
        "history": [
            {"action": "accept", "at": START + 10, "minutes": 12, "undone": False},
            {"action": "reopen", "at": START + 20, "minutes": None, "undone": False},
            {"action": "accept", "at": START + 40, "minutes": 0, "undone": False},
        ],
    }
    assert only(OutcomeStore(path), START + 41) == expected

    decide(store, task, "undo", START + 50)
    row = only(store, START + 50)
    assert (row["state"], row["attempts"], row["history"][-1]["undone"]) == ("needs_work", 2, True)


def test_undoing_a_reopen_gives_the_new_attempt_back_its_own_task(store):
    finish(store, "draft", START + 1, session="chat")
    task = only(store, START + 1)["id"]
    decide(store, task, "accept", START + 10)
    decide(store, task, "reopen", START + 20)
    finish(store, "next", START + 30, session="chat")
    decide(store, task, "undo", START + 40)
    first, second = tasks(store, START + 40)
    assert (first["id"], first["state"], first["attempts"]) == (task, "accepted", 1)
    assert (second["state"], second["attempts"], second["completed_at"]) == ("unreviewed", 1, START + 30)
    decide(store, task, "undo", START + 50)
    assert tasks(store, START + 50)[0]["state"] == "unreviewed"
    refused("refused", decide, store, task, "undo", START + 60)


def test_undoing_a_second_request_keeps_the_answer_to_the_first(store):
    finish(store, "draft", START + 1, session="chat")
    task = only(store, START + 1)["id"]
    decide(store, task, "needs_work", START + 10)
    finish(store, "answer", START + 20, session="chat")
    decide(store, task, "needs_work", START + 30)
    decide(store, task, "undo", START + 40)
    row = only(store, START + 40)
    assert (row["state"], row["attempts"]) == ("needs_work", 2)


def test_each_action_applies_only_where_the_protocol_allows(store):
    reach = {
        "unreviewed": (), "needs_work": ("needs_work",), "accepted": ("accept",),
        "discarded": ("discard",), "ignored": ("ignore",),
    }
    open_actions = {"accept": "accepted", "needs_work": "needs_work", "discard": "discarded", "ignore": "ignored"}
    for index, (state, steps) in enumerate(reach.items()):
        allowed = open_actions if state in {"unreviewed", "needs_work"} else {}
        if state == "accepted":
            allowed = {"reopen": "needs_work"}
        for offset, action in enumerate((*open_actions, "reopen")):
            at = START + 100 * index + 10 * offset + 1
            finish(store, f"{state}-{action}", at)
            task = newest(store, at)
            for step in steps:
                decide(store, task, step, at)
            if action not in allowed:
                refused("refused", decide, store, task, action, at)
            else:
                decide(store, task, action, at)
            live = next(row for row in tasks(store, at) if row["id"] == task)
            assert live["state"] == allowed.get(action, state), (state, action)


def test_a_stale_revision_is_refused(store):
    finish(store, "draft", START + 1, session="chat")
    row = only(store, START + 1)
    decide(store, row["id"], "needs_work", START + 2)
    seen = only(store, START + 2)["revision"]
    stale = {"id": row["id"], "action": "accept"}
    refused("conflict", store.decide, {**stale, "revision": row["revision"]}, now=START + 3)
    finish(store, "again", START + 4, session="chat")
    refused("conflict", store.decide, {**stale, "revision": seen}, now=START + 5)
    assert only(store, START + 5)["state"] == "needs_work"


@pytest.mark.parametrize(("args", "code"), [
    ({"action": "approve"}, "invalid_args"),
    ({"action": None}, "invalid_args"),
    ({"id": 4}, "invalid_args"),
    ({"id": "\ud800"}, "invalid_args"),
    ({"id": "0000000000000000"}, "not_found"),
    ({"revision": True}, "invalid_args"),
    ({"minutes": 1.5}, "invalid_args"),
    ({"minutes": False}, "invalid_args"),
    ({"minutes": -1}, "invalid_value"),
    ({"minutes": 1441}, "invalid_value"),
    ({"category": 3}, "invalid_args"),
    ({"category": "billing"}, "invalid_value"),
    ({"alias": ["x"]}, "invalid_args"),
    ({"alias": "x" * 81}, "invalid_value"),
    ({"alias": "two\nlines"}, "invalid_value"),
    ({"alias": "\ud800"}, "invalid_value"),
    ({"target_id": "x"}, "invalid_args"),
    ({"action": "ignore", "minutes": 4}, "invalid_args"),
    ({"action": "edit"}, "invalid_args"),
    ({"action": "link"}, "invalid_args"),
    ({"action": "link", "target_id": "0000000000000000", "target_revision": 1}, "not_found"),
])
def test_a_bad_decision_changes_nothing(store, args, code):
    finish(store, "work", START + 1)
    row = only(store, START + 1)
    good = {"id": row["id"], "revision": row["revision"], "action": "accept"}
    refused(code, store.decide, {**good, **args}, now=START + 2)
    assert only(store, START + 2) == row


def test_edit_corrects_the_latest_review_once(store):
    finish(store, "work", START + 1)
    task = only(store, START + 1)["id"]
    refused("refused", decide, store, task, "edit", START + 2, minutes=5)
    decide(store, task, "edit", START + 2, alias="First name")
    decide(store, task, "accept", START + 3, minutes=5)
    decide(store, task, "edit", START + 4, minutes=20, category="writing")
    row = only(store, START + 4)
    assert (row["state"], row["category"], row["alias"]) == ("accepted", "writing", "First name")
    assert [(entry["action"], entry["minutes"]) for entry in row["history"]] == [
        ("edit", None), ("accept", 20), ("edit", 20)]
    decide(store, task, "edit", START + 5, minutes=None, alias=None)
    row = only(store, START + 5)
    assert (row["history"][1]["minutes"], row["alias"]) == (None, None)
    decide(store, task, "undo", START + 6)
    decide(store, task, "undo", START + 7)
    row = only(store, START + 7)
    assert (row["history"][1]["minutes"], row["category"], row["alias"]) == (5, None, "First name")


def test_linking_folds_one_task_into_another_and_undo_restores_both(store):
    finish(store, "plan", START + 10)
    finish(store, "code", START + 20)
    finish(store, "helper", START + 19, parent="code", now=START + 20)
    target, source = (row["id"] for row in tasks(store, START + 20))
    decide(store, source, "edit", START + 21, alias="Source name")
    decide(store, target, "needs_work", START + 22, alias="Target name")
    before = tasks(store, START + 22)
    link(store, source, target, START + 30)
    row = only(store, START + 30)
    assert (row["id"], row["state"], row["alias"]) == (target, "needs_work", "Target name")
    assert (row["attempts"], row["children"], row["sessions"]) == (2, 1, 2)
    assert [entry["action"] for entry in row["history"]] == ["needs_work", "link"]
    refused("not_found", store.decide, {"id": source, "revision": 3, "action": "accept"}, now=START + 31)

    decide(store, target, "undo", START + 40)
    after = tasks(store, START + 40)
    assert after[0]["history"][-1] == {"action": "link", "at": START + 30, "minutes": None, "undone": True}
    for old, new in zip(before, after, strict=True):
        assert new["revision"] > old["revision"]
        changed = {"revision", "history"}
        assert {k: v for k, v in new.items() if k not in changed} == {
            k: v for k, v in old.items() if k not in changed}


def test_link_checks_both_tasks(store):
    for index in range(3):
        finish(store, f"work-{index}", START + index + 1)
    a, b, c = (row["id"] for row in tasks(store, START + 3))
    decide(store, c, "accept", START + 4)
    refused("refused", link, store, a, a, START + 5)
    refused("refused", link, store, a, c, START + 5)
    refused("refused", link, store, c, a, START + 5)
    refused("conflict", store.decide, {
        "action": "link", "id": a, "revision": 1, "target_id": b, "target_revision": 9}, now=START + 5)
    assert len(tasks(store, START + 5)) == 3


def test_links_can_be_stacked_and_undone_in_order(store):
    for index in range(3):
        finish(store, f"work-{index}", START + index + 1)
    a, b, c = (row["id"] for row in tasks(store, START + 3))
    link(store, c, b, START + 4)
    link(store, b, a, START + 5)
    assert only(store, START + 5)["attempts"] == 3
    decide(store, a, "undo", START + 6)
    assert [(row["id"], row["attempts"]) for row in tasks(store, START + 6)] == [(a, 1), (b, 2)]
    decide(store, b, "undo", START + 7)
    assert [row["attempts"] for row in tasks(store, START + 7)] == [1, 1, 1]


def test_an_attempt_that_joined_through_a_link_leaves_with_it(store):
    finish(store, "plan", START + 1)
    finish(store, "code", START + 2)
    target, source = (row["id"] for row in tasks(store, START + 2))
    decide(store, target, "needs_work", START + 3)
    link(store, source, target, START + 4)
    finish(store, "code-again", START + 5, session="code")
    finish(store, "plan-again", START + 6, session="plan")
    assert only(store, START + 6)["attempts"] == 4
    decide(store, target, "undo", START + 7)
    rows = tasks(store, START + 7)
    assert [(row["id"], row["attempts"]) for row in rows[:2]] == [(target, 2), (source, 1)]
    assert (rows[2]["state"], rows[2]["completed_at"]) == ("unreviewed", START + 5)


# Retention and deletion.

@pytest.mark.parametrize("enabled", [True, False])
def test_a_task_expires_whole_after_its_latest_activity(store, path, enabled):
    finish(store, "old", START + DAY)
    finish(store, "helper", START + DAY - 5, parent="old", now=START + DAY)
    finish(store, "kept", START + DAY + 5)
    kept = newest(store, START + DAY + 5)
    decide(store, kept, "accept", START + 20 * DAY)
    store.configure({"enabled": enabled}, now=START + 20 * DAY)
    assert len(tasks(store, START + 31 * DAY - 1)) == 2
    store.prune(now=START + 31 * DAY)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM attempts").fetchone() == (1,)
    assert only(store, START + 31 * DAY)["id"] == kept
    assert store.snapshot(now=START + 31 * DAY)["since"] == START + DAY
    assert tasks(store, START + 50 * DAY) == []


def test_expired_work_stays_gone_when_retention_grows_or_the_clock_returns(store):
    finish(store, "old", START + DAY)
    store.configure({"retention_days": 7}, now=START + 9 * DAY)
    assert tasks(store, START + 9 * DAY) == []
    store.configure({"retention_days": 365}, now=START + 9 * DAY)
    finish(store, "old", START + DAY, now=START + 9 * DAY)
    finish(store, "old", START + DAY, now=START + 2 * DAY)
    assert tasks(store, START + 9 * DAY) == []
    finish(store, "new", START + 9 * DAY)
    assert len(tasks(store, START + 9 * DAY)) == 1


def test_a_shorter_retention_applies_at_once(store, path):
    finish(store, "work", START + 1)
    store.configure({"retention_days": 7}, now=START + 8 * DAY)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM tasks").fetchone() == (0,)


def test_a_completion_older_than_retention_is_not_recorded(store):
    finish(store, "late", START + 1, now=START + 31 * DAY)
    assert tasks(store, START + 31 * DAY) == []


def test_a_linked_task_expires_with_its_target(store, path):
    finish(store, "plan", START + 1)
    finish(store, "code", START + 2)
    target, source = (row["id"] for row in tasks(store, START + 2))
    link(store, source, target, START + DAY)
    assert len(tasks(store, START + 30 * DAY + 10)) == 1
    store.prune(now=START + 31 * DAY)
    with closing(sqlite3.connect(path)) as db:
        counts = [db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in (
            "tasks", "attempts", "events")]
    assert counts == [0, 0, 0]


def test_an_old_worker_without_a_parent_is_pruned(store, path):
    finish(store, "orphan", START + 1, parent="never-seen")
    store.prune(now=START + 31 * DAY)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM attempts").fetchone() == (0,)


@pytest.mark.parametrize("enabled", [True, False])
def test_delete_removes_every_record_and_keeps_the_preferences(store, path, enabled):
    store.configure({"retention_days": 90, "timezone": "Europe/Paris"}, now=START)
    finish(store, "work", START + 1)
    decide(store, only(store, START + 1)["id"], "accept", START + 2, alias="Private client name")
    decide(store, only(store, START + 2)["id"], "edit", START + 3, alias=None)
    assert b"Private client name" in path.read_bytes()
    store.configure({"enabled": enabled}, now=START + 4)
    kept = {"enabled": enabled, "retention_days": 90, "timezone": "Europe/Paris"}
    assert store.configure({"delete": True}, now=START + 5) == kept
    assert store.snapshot(now=START + 5) == {**kept, "since": START + 5, "tasks": []}
    assert b"Private client name" not in path.read_bytes()
    assert digest("key:work").encode() not in path.read_bytes()
    assert list(path.parent.iterdir()) == [path]

    store.configure({"enabled": True}, now=START + 6)
    finish(store, "work", START + 1, now=START + 7)
    finish(store, "unseen", START + 5, now=START + 7)
    assert tasks(store, START + 7) == []
    finish(store, "new", START + 8)
    assert len(tasks(store, START + 8)) == 1


# Limits, failures and concurrency.

def test_growth_is_bounded_and_the_oldest_goes_first(store, path, monkeypatch):
    monkeypatch.setattr(outcome_store, "MAX_COMPLETIONS", 20)
    for index in range(60):
        finish(store, f"work-{index}", START + index + 1)
        finish(store, f"orphan-{index}", START + index + 1, parent="nobody")
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] <= 21
    snapshot = store.snapshot(now=START + 60)
    assert snapshot["tasks"][-1]["completed_at"] == START + 60
    assert START < snapshot["since"] < snapshot["tasks"][0]["completed_at"]


def test_one_task_has_a_bounded_history_and_can_still_undo(store, monkeypatch):
    monkeypatch.setattr(outcome_store, "MAX_HISTORY", 3)
    finish(store, "work", START + 1)
    task = only(store, START + 1)["id"]
    for index in range(3):
        decide(store, task, "needs_work", START + 2 + index)
    refused("refused", decide, store, task, "accept", START + 9)
    decide(store, task, "undo", START + 9)
    assert len(only(store, START + 9)["history"]) == 3


def test_concurrent_decisions_on_one_revision_have_one_winner(store, path):
    finish(store, "work", START + 1)
    row = only(store, START + 1)
    stores = [store, OutcomeStore(path)] * 4
    ready = threading.Barrier(len(stores), timeout=10)

    def accept(opened):
        ready.wait()
        finish(opened, "other", START + 2)
        try:
            opened.decide({"id": row["id"], "revision": row["revision"], "action": "accept"}, now=START + 3)
        except OutcomeError as error:
            return error.code
        return "ok"

    with ThreadPoolExecutor(len(stores)) as pool:
        results = list(pool.map(accept, stores, timeout=30))
    assert sorted(results) == ["conflict"] * 7 + ["ok"]
    first, second = tasks(store, START + 4)
    assert (len(first["history"]), second["attempts"]) == (1, 1)


def test_another_store_turning_tracking_off_is_noticed(store, path):
    OutcomeStore(path).configure({"enabled": False}, now=START + 1)
    finish(store, "work", START + 2)
    assert store.enabled is False
    assert tasks(store, START + 2) == []


def test_a_locked_store_is_unavailable_and_kept(store, path, monkeypatch):
    finish(store, "work", START + 1)
    before = only(store, START + 1)
    connect = sqlite3.connect
    monkeypatch.setattr(outcome_store.sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0}))
    with closing(connect(path, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(OutcomeUnavailable) as caught:
            finish(store, "next", START + 2)
        assert caught.value.code == "unavailable"
        assert str(path) not in str(caught.value)
    assert store.enabled is True
    assert only(store, START + 2) == before


def test_a_failure_part_way_through_changes_nothing(store, monkeypatch):
    finish(store, "draft", START + 1, session="chat")
    task = only(store, START + 1)["id"]
    decide(store, task, "needs_work", START + 2)
    finish(store, "again", START + 3, session="chat")
    before = tasks(store, START + 3)

    def full(*_args, **_kwargs):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_release", full)
        with pytest.raises(OutcomeUnavailable):
            decide(store, task, "undo", START + 4)
    assert tasks(store, START + 4) == before


def damage_whole_file(path):
    path.write_bytes(b"not a database" * 100)


def damage_schema(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("DELETE FROM preferences")
        db.commit()


@pytest.mark.parametrize("damage", [damage_whole_file, damage_schema])
def test_a_damaged_file_is_set_aside_and_tracking_is_off(store, path, damage):
    finish(store, "work", START + 1)
    damage(path)
    opened = OutcomeStore(path)
    assert opened.enabled is False
    [copy] = path.parent.iterdir()
    assert copy.name.startswith("outcomes.sqlite3.corrupt-")
    assert opened.configure({}, now=START + 2)["enabled"] is False
    assert opened.configure({"enabled": True}, now=START + 2)["enabled"] is True
    assert tasks(opened, START + 2) == []
    opened.configure({"delete": True}, now=START + 3)
    assert list(path.parent.iterdir()) == [path]


def test_a_damaged_copy_expires(store, path):
    damage_whole_file(path)
    opened = OutcomeStore(path)
    [copy] = path.parent.iterdir()
    written = copy.stat().st_mtime
    opened.prune(now=written + 30 * DAY - 10)
    assert copy.exists()
    opened.prune(now=written + 30 * DAY + 10)
    assert not copy.exists()


def test_a_newer_store_is_left_alone(store, path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 2")
    before = path.read_bytes()
    opened = OutcomeStore(path)
    assert opened.enabled is False
    with pytest.raises(OutcomeUnavailable):
        opened.configure({"enabled": True}, now=START)
    assert path.read_bytes() == before


def test_a_link_in_place_of_the_file_is_refused(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_bytes(b"keep me")
    path = tmp_path / "outcomes.sqlite3"
    path.symlink_to(elsewhere)
    with pytest.raises(OutcomeUnavailable):
        OutcomeStore(path).configure({"enabled": True}, now=START)
    assert elsewhere.read_bytes() == b"keep me"
