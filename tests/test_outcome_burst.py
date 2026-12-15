"""Every turn that finishes between two refreshes is recorded, and each one once.

The hook events, the monitor, its saved state and the store are the real ones,
on a hand-turned clock and a temporary directory.
"""

from __future__ import annotations

import dataclasses

import pytest

from jrbar.models import AgentMode
from jrbar.outcome_runtime import finished_work
from jrbar.provider_facts import SourceFreshness
from tests.test_outcome_cloud_origin import cloud
from tests.test_outcome_runtime import bench  # noqa: F401  (real hook events on a hand-turned clock)

HOUR = 3600


@pytest.fixture
def burst(bench):  # noqa: F811
    bench.enable()
    return bench


def deliver(bench):  # noqa: F811
    """One daemon refresh, which also consumes the activity it delivered."""
    snapshot = bench.hooks.monitor.snapshot()
    bench.refresh(snapshot)
    if snapshot.consume_activity_events is not None:
        assert snapshot.consume_activity_events()


def prompt(bench, provider="claude", session="s1"):  # noqa: F811
    bench.event("UserPromptSubmit", provider, session=session, prompt="synthetic")


def stop(bench, provider="claude", session="s1"):  # noqa: F811
    """Finish the turn and return when it finished."""
    bench.event("Stop", provider, session=session)
    return bench.hooks.wall


def turn(bench, provider="claude", session="s1"):  # noqa: F811
    prompt(bench, provider, session)
    return stop(bench, provider, session)


def worker(bench, agent_id="kid1"):  # noqa: F811
    bench.event("SubagentStart", agent_id=agent_id, agent_type="synthetic")
    bench.event("SubagentStop", agent_id=agent_id)


def completed(bench):  # noqa: F811
    return sorted(row["completed_at"] for row in bench.rows())


def children(bench):  # noqa: F811
    return {row["completed_at"]: row["children"] for row in bench.rows()}


# Turns the session moved on from before the refresh.

@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_every_turn_between_two_refreshes_is_its_own_task(burst, provider):
    stops = [turn(burst, provider) for _ in range(3)]
    deliver(burst)
    assert completed(burst) == stops
    runs = [run for task in burst.runtime._store.snapshot(now=burst.hooks.wall)["tasks"] for run in task["runs"]]
    assert [(began, at) for _session, began, at, _first in runs] == [(at - 5, at) for at in stops]
    deliver(burst)
    burst.restart()
    deliver(burst)
    assert completed(burst) == stops


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_turn_followed_by_a_prompt_before_the_refresh_is_recorded(burst, provider):
    first = turn(burst, provider)
    prompt(burst, provider)
    deliver(burst)
    assert completed(burst) == [first]
    second = stop(burst, provider)
    deliver(burst)
    assert completed(burst) == [first, second]


def test_undelivered_events_are_offered_again_without_a_second_task(burst):
    stops = [turn(burst), turn(burst)]
    prompt(burst)
    for _ in range(3):
        burst.refresh()  # The daemon could not save that it consumed them.
    assert completed(burst) == stops


def test_a_burst_keeps_sessions_apart(burst):
    stops = [turn(burst, session=name) for name in ("a", "b", "a", "b")]
    prompt(burst, session="a")
    deliver(burst)
    assert completed(burst) == stops
    sessions = [work.key.agent_id for work in finished_work(burst.hooks.monitor.snapshot())]
    assert sessions == ["claude:session:b"], "the delivered events are gone"


def test_a_turn_from_before_tracking_is_not_recorded(bench):  # noqa: F811
    turn(bench)
    bench.enable()
    after = turn(bench)
    prompt(bench)
    deliver(bench)
    assert completed(bench) == [after]


def test_the_answer_to_needs_work_joins_even_when_the_session_moved_on(burst):
    turn(burst)
    deliver(burst)
    [row] = burst.rows()
    burst.runtime.decide({"id": row["id"], "revision": row["revision"], "action": "needs_work"})
    turn(burst)
    prompt(burst)
    deliver(burst)
    assert burst.counts() == [("claude", 2, 0)]


# A session that closes, fails or resumes.

def test_a_session_end_after_a_burst_adds_nothing(burst):
    stops = [turn(burst), turn(burst)]
    burst.event("SessionEnd")
    deliver(burst)
    burst.restart()
    deliver(burst)
    assert completed(burst) == stops


def test_a_session_closed_or_failed_during_its_next_turn_keeps_only_the_finished_one(burst):
    stops = []
    for session, ending in (("closed", "SessionEnd"), ("failed", "StopFailure")):
        stops.append(turn(burst, session=session))
        prompt(burst, session=session)
        burst.event(ending, session=session)
    deliver(burst)
    assert completed(burst) == stops


def test_stops_that_repeat_one_start_are_one_turn(burst):
    prompt(burst)
    stop(burst)
    burst.event("SessionStart", source="resume")
    last = stop(burst)
    prompt(burst)
    deliver(burst)
    assert completed(burst) == [last]


# What an event cannot prove.

def test_only_a_fresh_event_with_its_own_start_proves_an_earlier_turn(burst):
    first = turn(burst)
    prompt(burst)
    snapshot = burst.hooks.monitor.snapshot()
    [event] = [event for event in snapshot.operator_events if event.kind.value == "completed"]
    change = dataclasses.replace

    def listed(**fields):
        return finished_work(change(snapshot, operator_events=(change(event, **fields),)))

    [work] = listed()
    assert (work.key.completed_at_epoch, work.began) == (first, event.began_at_epoch)
    for fields in (
        {"source_freshness": SourceFreshness.RESTORED}, {"source_freshness": SourceFreshness.STALE},
        {"history_only": True}, {"began_at_epoch": None}, {"began_at_epoch": first}, {"began_at_epoch": float("nan")},
        {"occurred_at_epoch": burst.hooks.wall + 1},
    ):
        assert listed(**fields) == (), fields


def test_an_earlier_turn_needs_this_macs_own_row(burst):
    turn(burst)
    prompt(burst)
    snapshot = burst.hooks.monitor.snapshot()
    [row] = snapshot.statuses
    assert row.mode is AgentMode.WORKING and len(finished_work(snapshot)) == 1
    change = dataclasses.replace
    for fields in ({"agent_id": "remote:mini:claude:session:s1"}, {"cloud_ingested": True}, {"origin": "Claude Cloud"}):
        assert finished_work(change(snapshot, statuses=(change(row, **fields),))) == (), fields
    assert finished_work(change(snapshot, statuses=())) == ()


def test_a_worker_burst_never_becomes_a_task(burst):
    prompt(burst)
    worker(burst)
    worker(burst)
    burst.event("SubagentStart", agent_id="kid1", agent_type="synthetic")
    deliver(burst)
    assert completed(burst) == []


def test_a_session_the_cloud_reported_keeps_only_the_turn_its_row_shows(burst):
    cloud(burst, "UserPromptSubmit", session="s1", display_name="synthetic")
    deliver(burst)
    cloud(burst, "Stop", session="s1")
    prompt(burst)
    burst.refresh()
    burst.refresh()
    assert completed(burst) == []
    here = stop(burst)
    deliver(burst)
    assert completed(burst) == [here]


# One Stop that arrives again.

@pytest.mark.parametrize("restart", [False, True])
def test_a_stop_repeated_after_a_sleep_or_a_restart_is_the_same_completion(burst, restart):
    first = turn(burst)
    deliver(burst)
    burst.hooks.tick(8 * HOUR)
    if restart:
        burst.restart()
    stop(burst)
    deliver(burst)
    burst.restart()
    deliver(burst)
    assert completed(burst) == [first]
    second = turn(burst)
    deliver(burst)
    assert completed(burst) == [first, second], "the next prompt starts a turn of its own"


def test_a_stop_repeated_before_the_refresh_keeps_the_first_time_and_its_start(burst):
    first = turn(burst)
    stop(burst)
    [work] = finished_work(burst.hooks.monitor.snapshot())
    assert (work.key.completed_at_epoch, work.began) == (first, first - 5)
    deliver(burst)
    stop(burst)
    deliver(burst)
    assert completed(burst) == [first]


def test_a_row_without_its_event_is_still_recorded_when_the_turn_is_new(burst):
    """A refresh that failed can lose the event. The row still shows the turn."""
    turn(burst)
    deliver(burst)
    second = turn(burst)
    snapshot = dataclasses.replace(burst.hooks.monitor.snapshot(), operator_events=())
    burst.refresh(snapshot)
    assert second in completed(burst) and len(completed(burst)) == 2


def test_stops_from_hooks_that_report_no_prompt_each_count(burst):
    """Without a start, nothing shows that the second Stop repeats the first."""
    stops = []
    for _ in range(2):
        stops.append(stop(burst))
        deliver(burst)
    assert completed(burst) == stops


# Which turn a worker counts with.

def test_a_worker_counts_with_the_turn_of_the_burst_that_ran_it(burst):
    prompt(burst)
    worker(burst)
    first = stop(burst)
    burst.hooks.tick(1)
    second = turn(burst)
    deliver(burst)
    assert children(burst) == {first: 1, second: 0}


@pytest.mark.parametrize("restart", [False, True])
def test_a_repeated_worker_stop_does_not_count_with_a_later_turn(burst, restart):
    prompt(burst)
    worker(burst)
    first = stop(burst)
    deliver(burst)
    prompt(burst)
    burst.hooks.tick(HOUR)
    if restart:
        burst.restart()
    burst.event("SubagentStop", agent_id="kid1")
    second = stop(burst)
    deliver(burst)
    assert children(burst) == {first: 1, second: 0}


def test_a_worker_that_starts_again_counts_with_both_turns(burst):
    stops = []
    for _ in range(2):
        prompt(burst)
        worker(burst)
        stops.append(stop(burst))
        deliver(burst)
    assert children(burst) == dict.fromkeys(stops, 1)


def test_cloud_turn_and_next_local_prompt_in_one_refresh(burst):
    cloud(burst, "UserPromptSubmit", session="s1", display_name="synthetic")
    cloud(burst, "Stop", session="s1")
    prompt(burst)
    deliver(burst)
    assert completed(burst) == []
    local = stop(burst)
    deliver(burst)
    assert completed(burst) == [local]


def test_old_stop_needs_fresh_local_evidence_even_outside_the_roster(burst):
    first = turn(burst)
    burst.hooks.wall += 2 * HOUR
    snapshot = burst.hooks.monitor.snapshot()
    assert not snapshot.statuses and not snapshot.stale_statuses
    [event] = [item for item in snapshot.operator_events if item.kind.value == "completed"]
    assert [work.key.completed_at_epoch for work in finished_work(snapshot)] == [first]
    change = dataclasses.replace
    for fields in (
        {"source_freshness": SourceFreshness.RESTORED}, {"source_freshness": SourceFreshness.STALE},
        {"history_only": True}, {"cloud_ingested": True}, {"occurred_at_epoch": first + 1},
    ):
        assert finished_work(change(snapshot, operator_events=(change(event, **fields),))) == ()
    assert finished_work(change(snapshot, operator_events=())) == ()
