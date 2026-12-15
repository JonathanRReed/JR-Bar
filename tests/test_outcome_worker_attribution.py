"""Which task a finished worker counts with, and what it leaves alone."""

from __future__ import annotations

from itertools import permutations

import pytest

from jrbar import core_runtime
from jrbar.outcome_store import OutcomeError, OutcomeStore
from tests.test_core_runtime import headless  # noqa: F401  (the headless daemon fixture)
from tests.test_outcome_runtime import bench  # noqa: F401  (real hook events on a hand-turned clock)

START = 1_800_000_000.0
#: When the test reads the store back. Every completion is in the past by then.
NOW = START + 5000


@pytest.fixture
def path(tmp_path):
    return tmp_path / "state" / "outcomes.sqlite3"


@pytest.fixture
def store(path):
    opened = OutcomeStore(path)
    opened.configure({"enabled": True, "timezone": "UTC"}, now=START)
    return opened


def finish(store, name, at, *, began=None, session="chat", parent=None):
    """Record one completion. The times are seconds after START."""
    store.observe(
        key=f"key:{name}", session=f"session:{session}", provider="codex", at=START + at, now=NOW,
        parent=parent and f"session:{parent}", began=None if began is None else START + began,
    )


def worker(store, at, *, name="worker", parent="chat"):
    finish(store, name, at, session=name, parent=parent)


def rows(store):
    """Each task by the second its first attempt completed."""
    return {row["completed_at"] - START: row for row in store.snapshot(now=NOW)["tasks"]}


def children(store):
    return {at: row["children"] for at, row in rows(store).items()}


def decide(store, row, action, **extra):
    store.decide({"id": row["id"], "revision": row["revision"], "action": action, **extra}, now=NOW)


# The turn that was running.

@pytest.mark.parametrize("order", list(permutations(("earlier", "turn", "worker"))))
def test_a_worker_counts_with_the_turn_that_was_running_in_any_order(store, path, order):
    """The worker completed 60 s after one stop and 840 s before the next."""
    arrive = {
        "earlier": lambda: finish(store, "earlier", 100, began=50),
        "turn": lambda: finish(store, "turn", 1000, began=130),
        "worker": lambda: worker(store, 160),
    }
    for name in order:
        arrive[name]()
    assert children(store) == {100: 0, 1000: 1}
    assert children(OutcomeStore(path)) == {100: 0, 1000: 1}, "a restart keeps the starts"


def test_a_worker_moves_to_the_running_turn_when_that_turn_completes(store):
    finish(store, "earlier", 100, began=50)
    worker(store, 160)
    assert children(store) == {100: 1}, "the estimate until the turn in progress completes"
    finish(store, "turn", 1000, began=130)
    assert children(store) == {100: 0, 1000: 1}


@pytest.mark.parametrize(("at", "expected"), [
    (100, {100: 1, 1000: 0}),  # exactly the earlier stop
    (130, {100: 1, 1000: 0}),  # exactly the start, so it did not run for this turn
    (131, {100: 0, 1000: 1}),
    (1000, {100: 0, 1000: 1}),
])
def test_a_turn_runs_from_after_its_start_through_its_completion(store, at, expected):
    finish(store, "earlier", 100)
    finish(store, "turn", 1000, began=130)
    worker(store, at)
    assert children(store) == expected


def test_a_running_turn_of_another_session_does_not_count(store):
    finish(store, "mine", 100, began=50)
    finish(store, "theirs", 1000, began=130, session="other")
    worker(store, 160)
    assert children(store) == {100: 1, 1000: 0}


def test_a_workers_own_worker_reaches_the_running_turn(store):
    finish(store, "earlier", 100, began=50)
    finish(store, "turn", 1000, began=130)
    worker(store, 170)
    worker(store, 160, name="helper", parent="worker")
    assert children(store) == {100: 0, 1000: 2}


def test_a_linked_turn_counts_its_worker_with_the_task_it_was_linked_into(store):
    finish(store, "earlier", 100, began=50)
    finish(store, "turn", 1000, began=130)
    worker(store, 160)
    seen = rows(store)
    decide(store, seen[1000], "link", target_id=seen[100]["id"], target_revision=seen[100]["revision"])
    assert children(store) == {100: 1}
    decide(store, rows(store)[100], "undo")
    assert children(store) == {100: 0, 1000: 1}


# The nearest completion, when no start shows the turn.

@pytest.mark.parametrize(("at", "expected"), [
    (160, {100: 1, 1000: 0}), (550, {100: 0, 1000: 1}), (900, {100: 0, 1000: 1}), (1500, {100: 0, 1000: 1}),
])
def test_without_starts_a_worker_counts_with_the_nearest_completion(store, at, expected):
    finish(store, "earlier", 100)
    finish(store, "turn", 1000)
    worker(store, at)
    assert children(store) == expected


def test_a_start_after_the_worker_does_not_rule_the_turn_out(store):
    """A second prompt moves the start, so the turn may have been running already."""
    finish(store, "earlier", 100, began=50)
    finish(store, "turn", 600, began=500)
    worker(store, 490)
    worker(store, 160, name="early-worker")
    assert children(store) == {100: 1, 600: 1}


def test_a_start_that_another_completion_contradicts_is_not_used(store):
    finish(store, "turn", 1000, began=130)
    worker(store, 160)
    assert children(store) == {1000: 1}
    finish(store, "between", 200)
    assert children(store) == {200: 1, 1000: 0}


# The person's decision.

def test_a_worker_that_reports_during_a_review_does_not_refuse_the_decision(store):
    finish(store, "turn", 1000, began=130)
    seen = rows(store)[1000]
    worker(store, 160)
    worker(store, 170, name="second")
    now = rows(store)[1000]
    assert (now["children"], now["revision"]) == (2, seen["revision"])
    decide(store, seen, "accept", minutes=4)
    assert rows(store)[1000]["state"] == "accepted"


def test_a_worker_that_moves_to_another_turn_changes_no_revision(store):
    finish(store, "earlier", 100, began=50)
    worker(store, 160)
    seen = rows(store)[100]
    finish(store, "turn", 1000, began=130)
    assert rows(store)[100] == {**seen, "children": 0}
    decide(store, seen, "discard")


def test_a_new_attempt_still_refuses_a_decision_made_without_it(store):
    finish(store, "turn", 1000, began=130)
    decide(store, rows(store)[1000], "needs_work")
    seen = rows(store)[1000]
    store.observe(key="key:redo", session="session:chat", provider="codex", at=NOW + 10, now=NOW + 10)
    with pytest.raises(OutcomeError) as refused:
        store.decide({"id": seen["id"], "revision": seen["revision"], "action": "accept"}, now=NOW + 11)
    assert refused.value.code == "conflict"


# The daemon.

def test_hook_events_count_a_worker_with_the_turn_that_started_it(bench):  # noqa: F811
    bench.enable()
    bench.turn()
    first = bench.hooks.wall
    bench.refresh()
    bench.hooks.tick(30)
    bench.event("UserPromptSubmit", prompt="synthetic")
    bench.event("SubagentStart", agent_id="kid1", agent_type="synthetic")
    bench.event("SubagentStop", agent_id="kid1")
    bench.refresh()
    bench.hooks.tick(900)
    bench.event("Stop")
    bench.refresh()
    assert {row["completed_at"] == first: row["children"] for row in bench.rows()} == {True: 0, False: 1}


def test_the_outcome_record_exists_before_the_socket_takes_commands(headless, monkeypatch):  # noqa: F811
    at_start = []

    class Server(core_runtime.CoreServer):
        def start(self):
            at_start.append(headless._core_outcomes)
            return super().start()

    monkeypatch.setattr(core_runtime, "CoreServer", Server)
    assert headless._core_outcomes is None
    headless.applicationDidFinishLaunching_(None)
    [made] = at_start
    assert made is not None and core_runtime._outcomes(headless) is made
    assert not made.path.exists(), "launch creates no file"
