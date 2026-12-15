"""Whether other work was seen running during a task's first attempt.

Most of these replay synthetic hook events through the real monitor, store,
report, socket server and ``jrbar outcomes``.
"""

# The fixtures are imported, and a test names the one it wants as an argument.
# ruff: noqa: F811

from __future__ import annotations

import csv
import dataclasses
import io
import json
import math
import random
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from jrbar import outcome_cli
from jrbar.operator_state import TransitionKind
from jrbar.outcome_overlap import Run, overlap_labels
from jrbar.outcome_report import GROUP_FIELDS, OutcomeReportError, build_report
from jrbar.outcome_runtime import finished_work
from jrbar.outcome_store import OutcomeError, OutcomeStore
from tests.test_outcome_runtime import bench, daemon  # noqa: F401

DAY = 86_400.0
START = 1_800_000_000.0


def prompt(bench, session, provider="claude"):
    bench.event("UserPromptSubmit", provider, session=session, prompt="synthetic")


def stop(bench, session, provider="claude"):
    bench.event("Stop", provider, session=session)


def overlap(document):
    """The overlap groups as {label: (eligible, reviewed, accepted, first_pass, reworked)}."""
    return {
        group["label"]: tuple(group[name] for name in GROUP_FIELDS)
        for group in document["groups"] if group["dimension"] == "overlap"
    }


def eligible(document):
    return {label: counts[0] for label, counts in overlap(document).items()}


# The calculation.


def run(task, start, end, *, session=None, first=True):
    return Run(task, session or f"session-{task}", start, end, first)


def test_two_runs_overlap_only_while_both_are_running():
    runs = [run("a", 0, 10), run("b", 9, 20), run("c", 20, 30), run("inside", 22, 23)]
    assert overlap_labels(runs, {"a", "b", "c", "inside"}) == {
        "a": "observed", "b": "observed", "c": "observed", "inside": "observed"}
    # One that starts as another ends was not running with it.
    assert overlap_labels(runs[1:3], {"b", "c"}) == {"b": "none_observed", "c": "none_observed"}


def test_the_same_task_and_the_same_session_never_count():
    alone = [
        run("a", 0, 10, session="s1"), run("a", 2, 8, session="s2", first=False),
        run("a", 3, 9, session="s1", first=False), run("b", 4, 6, session="s1"),
    ]
    assert overlap_labels(alone, {"a"}) == {"a": "none_observed"}
    later_attempt = run("b", 5, 7, session="s3", first=False)
    assert overlap_labels([*alone, later_attempt], {"a"}) == {"a": "observed"}


def test_there_is_no_label_until_a_first_attempt_in_the_group_has_a_start():
    retry_only = [run("a", 0, 10, first=False), run("elsewhere", 0, 10)]
    assert overlap_labels(retry_only, {"a", "b"}) == {}
    assert overlap_labels([*retry_only, run("b", 5, 6)], {"a", "b"}) == {"a": "unknown", "b": "observed"}
    assert overlap_labels([], set()) == {}


def test_the_count_agrees_with_comparing_every_pair():
    rng = random.Random(7)
    for _ in range(300):
        runs, seen = [], set()
        for _ in range(rng.randrange(1, 14)):
            task, start = f"t{rng.randrange(6)}", rng.randrange(20)
            runs.append(run(task, start, start + rng.randrange(1, 6), session=f"s{rng.randrange(5)}",
                            first=task not in seen))
            seen.add(task)
        expected = {
            one.task: "observed" if any(
                one.task != other.task and one.session != other.session
                and one.start < other.end and other.start < one.end for other in runs
            ) else "none_observed"
            for one in runs if one.first
        }
        assert overlap_labels(runs, seen) == expected, runs


# The start, from canonical events.


def began(bench):
    """Seconds each finished main session ran for, from one monitor snapshot."""
    return [
        None if work.began is None else work.key.completed_at_epoch - work.began
        for work in finished_work(bench.hooks.monitor.snapshot())
    ]


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_start_is_the_turns_prompt_and_never_the_session_start(bench, provider):
    bench.event("SessionStart", provider, source="startup")
    stop(bench, "s1", provider)
    assert began(bench) == [None]
    bench.event("SessionStart", provider, session="s2", source="startup")
    prompt(bench, "s2", provider)
    bench.event("PreToolUse", provider, session="s2", tool_name="Read", tool_input={})
    stop(bench, "s2", provider)
    assert sorted(began(bench), key=str) == [10.0, None]


def test_the_latest_prompt_of_a_turn_is_its_start(bench):
    prompt(bench, "s1")
    bench.hooks.tick(600)
    prompt(bench, "s1")
    stop(bench, "s1")
    assert began(bench) == [5.0]


def test_a_stop_and_a_session_end_in_one_batch_keep_the_start(bench):
    prompt(bench, "s1")
    stop(bench, "s1")
    bench.event("SessionEnd")
    assert began(bench) == [5.0]


def test_a_second_stop_without_a_new_turn_has_no_start(bench):
    """The reducer repeats the finished turn's start when a session resumes."""
    bench.enable()
    prompt(bench, "apart")
    stop(bench, "apart")
    first = bench.hooks.monitor.snapshot()
    bench.refresh(first)
    first.consume_activity_events()  # The daemon does this once a refresh has delivered them.
    bench.event("SessionStart", session="apart", source="resume")
    stop(bench, "apart")
    snapshot = bench.hooks.monitor.snapshot()
    [again] = finished_work(snapshot)
    assert again.began is not None, "only the store still knows the earlier completion"
    bench.refresh(snapshot)
    tasks = bench.runtime._store.snapshot(now=bench.hooks.wall)["tasks"]
    assert ["runs" in task for task in tasks] == [True, False]

    prompt(bench, "together")
    stop(bench, "together")
    bench.event("SessionStart", session="together", source="resume")
    stop(bench, "together")
    [both] = [work for work in finished_work(bench.hooks.monitor.snapshot()) if "together" in work.key.agent_id]
    assert both.began is None


def test_only_the_event_for_the_same_work_and_time_gives_a_start(bench):
    prompt(bench, "s1")
    stop(bench, "s1")
    prompt(bench, "s2")
    stop(bench, "s2")
    snapshot = bench.hooks.monitor.snapshot()
    ends = [event for event in snapshot.operator_events if event.kind is TransitionKind.COMPLETED]
    mine = next(event for event in ends if event.subject_key.work_id.value.endswith("s1"))
    other = next(event for event in ends if event is not mine)

    def start(*events):
        works = finished_work(SimpleNamespace(
            statuses=snapshot.statuses, stale_statuses=snapshot.stale_statuses, collected_at=snapshot.collected_at,
            operator_state=snapshot.operator_state, operator_events=events,
        ))
        assert len(works) == 2, "a start never decides whether the completion counts"
        return next(work.began for work in works if work.key.agent_id.endswith("s1"))

    change = dataclasses.replace
    assert start(other, mine) == mine.began_at_epoch
    assert start(mine, mine) == mine.began_at_epoch
    assert start() is None and start(other) is None
    assert start(change(mine, occurred_at_epoch=mine.occurred_at_epoch + 1)) is None
    assert start(mine, change(mine, began_at_epoch=mine.began_at_epoch - 1)) is None, "two events disagree"
    for bad in (None, mine.occurred_at_epoch, mine.occurred_at_epoch + 1, -1.0, math.nan, math.inf, "0", True):
        assert start(change(mine, began_at_epoch=bad)) is None, bad


def test_a_worker_has_no_start(bench):
    bench.enable()
    prompt(bench, "s1")
    bench.event("SubagentStart", agent_id="kid1", agent_type="synthetic")
    bench.event("SubagentStop", agent_id="kid1")
    stop(bench, "s1")
    snapshot = bench.hooks.monitor.snapshot()
    assert [(work.parent is None, work.began is None) for work in finished_work(snapshot)] == [
        (True, False), (False, True)]
    bench.refresh(snapshot)
    report = bench.runtime.report({}, private=False)
    assert bench.counts() == [("claude", 1, 1)] and eligible(report) == {"none_observed": 1}


# The store.


@pytest.fixture
def store(tmp_path):
    opened = OutcomeStore(tmp_path / "state" / "outcomes.sqlite3")
    opened.configure({"enabled": True, "timezone": "UTC"}, now=START)
    return opened


def finish(store, name, start, end, *, session=None, parent=None):
    """Record one attempt. The times are seconds after START."""
    store.observe(
        key=f"key:{name}", session=f"session:{session or name}", provider="codex", at=START + end, now=START + end,
        parent=parent and f"session:{parent}", began=None if start is None else START + start,
    )


def kept(store):
    """The starts on disk as {name: seconds after START}."""
    with closing(sqlite3.connect(store._path)) as db:
        return {key.removeprefix("key:"): at - START for key, at in db.execute("SELECT key, began FROM starts")}


def decide(store, name_at, action, now, **details):
    """Decide the task whose first completion is ``name_at`` seconds after START."""
    row = next(row for row in store.snapshot(now=START + now)["tasks"] if row["completed_at"] == START + name_at)
    if action != "link":
        store.decide({"id": row["id"], "revision": row["revision"], "action": action, **details}, now=START + now)
        return
    into = next(r for r in store.snapshot(now=START + now)["tasks"] if r["completed_at"] == START + details["into"])
    store.decide({"id": row["id"], "revision": row["revision"], "action": "link", "target_id": into["id"],
                  "target_revision": into["revision"]}, now=START + now)


def report(store, now, **args):
    return build_report(store.snapshot(now=START + now), {"days": 7, **args}, now=START + now)


def test_a_start_outside_consent_or_without_a_duration_is_left_out(store):
    finish(store, "before", -10, 20)
    finish(store, "as-it-went-on", 0, 30)
    finish(store, "backwards", 50, 40)
    finish(store, "no-time", 60, 60)
    finish(store, "good", 1, 70)
    store.configure({"enabled": False}, now=START + 80)
    store.configure({"enabled": True}, now=START + 90)
    finish(store, "through-the-gap", 75, 100)
    assert kept(store) == {"good": 1}
    assert len(store.snapshot(now=START + 100)["tasks"]) == 6, "each completion is still a task"
    with pytest.raises(OutcomeError):
        finish(store, "wrong-type", math.nan, 110)


def test_an_earlier_completion_that_arrives_late_takes_back_a_repeated_start(store):
    finish(store, "second", 10, 40, session="s1")
    finish(store, "other-session", 10, 40)
    assert kept(store) == {"second": 10, "other-session": 10}
    store.observe(key="key:first", session="session:s1", provider="codex", at=START + 20, now=START + 41,
                  began=START + 10)
    assert kept(store) == {"first": 10, "other-session": 10}


def test_a_start_goes_with_its_attempt(store):
    finish(store, "turns-out-a-worker", 10, 20)
    finish(store, "turns-out-a-worker", None, 20, parent="main")
    assert kept(store) == {}
    finish(store, "a", 30, 40)
    store.configure({"delete": True}, now=START + 50)
    assert kept(store) == {}
    finish(store, "b", 60, 70)
    finish(store, "c", 20 * DAY, 20 * DAY + 10)
    store.prune(now=START + 31 * DAY)
    assert kept(store) == {"c": 20 * DAY}


def test_a_store_made_before_starts_existed_still_opens(store):
    finish(store, "old", 10, 20)
    with closing(sqlite3.connect(store._path)) as db:
        db.executescript("DROP TRIGGER starts_go_with_attempts; DROP TABLE starts;")
    again = OutcomeStore(store._path)
    assert overlap(report(again, 30)) == {}
    finish(again, "new", 40, 50)
    assert eligible(report(again, 60)) == {"none_observed": 1, "unknown": 1}


# The report.


def test_without_a_timed_first_attempt_the_report_is_what_it_was(store):
    finish(store, "a", None, 20)
    finish(store, "b", None, 30)
    decide(store, 20, "needs_work", 40)
    untimed = report(store, 100)
    finish(store, "a-again", 50, 60, session="a")
    timed_retry = report(store, 100)
    assert {group["dimension"] for group in untimed["groups"]} == {"provider", "category", "workflow"}
    assert timed_retry["groups"] == untimed["groups"], "a timed retry is not a first attempt"


def test_ignored_tasks_never_count_and_an_undo_brings_them_back(store):
    finish(store, "a", 10, 30)
    finish(store, "b", 20, 40)
    assert eligible(report(store, 50)) == {"observed": 2}
    decide(store, 40, "ignore", 50)
    assert eligible(report(store, 60)) == {"none_observed": 1}
    decide(store, 40, "undo", 60)
    assert eligible(report(store, 70)) == {"observed": 2}


def test_linked_tasks_are_one_task(store):
    finish(store, "a", 10, 30)
    finish(store, "b", 20, 40)
    decide(store, 40, "link", 50, into=30)
    assert eligible(report(store, 60)) == {"none_observed": 1}
    decide(store, 30, "undo", 60)
    assert eligible(report(store, 70)) == {"observed": 2}


def test_a_later_attempt_of_another_task_counts(store):
    finish(store, "a", 10, 20)
    decide(store, 20, "needs_work", 30)
    finish(store, "b", 40, 60)
    assert eligible(report(store, 70)) == {"none_observed": 2}
    store.observe(key="key:a2", session="session:a", provider="codex", at=START + 65, now=START + 70, began=START + 50)
    assert eligible(report(store, 70)) == {"none_observed": 1, "observed": 1}


def test_a_label_does_not_depend_on_the_dates_asked_for(store):
    """2027-01-15 08:00 UTC is START, so midnight is 16 hours later."""
    midnight = 16 * 3600
    finish(store, "evening", midnight - 60, midnight - 10)
    finish(store, "night", midnight - 30, midnight + 60)
    one_day = {"days": None, "start": "2027-01-16", "end": "2027-01-16"}
    document = report(store, midnight + 100, **one_day)
    assert document["summary"]["eligible"] == 1 and eligible(document) == {"observed": 1}


def test_the_groups_carry_the_same_tasks_and_counts_as_the_others(store):
    finish(store, "a", 10, 30)
    finish(store, "b", 20, 40)
    finish(store, "c", 50, 60)
    finish(store, "d", None, 70)
    decide(store, 30, "accept", 100)
    decide(store, 40, "needs_work", 100)
    decide(store, 40, "accept", 110)
    decide(store, 60, "discard", 100)
    document = report(store, 200, rows=True)
    assert overlap(document) == {
        "none_observed": (1, 1, 0, 0, 0), "observed": (2, 2, 2, 1, 1), "unknown": (1, 0, 0, 0, 0)}
    totals = [
        {name: sum(group[name] for group in document["groups"] if group["dimension"] == dimension)
         for name in GROUP_FIELDS}
        for dimension in ("provider", "category", "workflow", "overlap")
    ]
    assert totals == [{name: document["summary"][name] for name in GROUP_FIELDS}] * 4
    assert list(dict.fromkeys(group["dimension"] for group in document["groups"])) == [
        "provider", "category", "workflow", "overlap"]
    assert "runs" not in json.dumps(document) and "session:" not in json.dumps(document)


def test_a_damaged_run_is_refused_not_guessed(store):
    finish(store, "a", 10, 30)
    snapshot = store.snapshot(now=START + 40)
    for bad in ([("s", 5.0, 5.0, True)], [("s", None, 5.0, True)], [("s", 1.0)], 4):
        snapshot["tasks"][0]["runs"] = bad
        with pytest.raises(OutcomeReportError) as refused:
            build_report(snapshot, {}, now=START + 40)
        assert refused.value.code == "unavailable"


# From hook events to the command line.


def test_real_events_reach_the_words_the_json_and_the_csv(bench, daemon, short_tmp_path):
    app = daemon.connect(trusted=True)
    assert app.call("outcomes_configure", {"enabled": True, "timezone": "UTC"})["ok"]

    def ask(*args):
        out, err = io.StringIO(), io.StringIO()
        days = ("--days", "7", "--socket", str(short_tmp_path / "core.sock"))
        status = outcome_cli.main([*args, *days], stdout=out, stderr=err)
        assert (status, err.getvalue()) == (0, "")
        return out.getvalue()

    stop(bench, "no-prompt-seen")
    bench.refresh()
    assert "By overlap" not in ask() and overlap(json.loads(ask("--json"))) == {}

    # Two sessions at once, then one alone.
    prompt(bench, "left")
    prompt(bench, "right", "codex")
    stop(bench, "left")
    bench.refresh()
    stop(bench, "right", "codex")
    bench.refresh()
    prompt(bench, "alone")
    stop(bench, "alone")
    bench.refresh()
    bench.restart()
    bench.refresh()
    newest = app.call("outcomes_review", {})["result"]["rows"][0]
    assert app.call("outcomes_decide", {"id": newest["id"], "revision": newest["revision"], "action": "accept"})["ok"]

    expected = {"none_observed": (1, 1, 1, 1, 0), "observed": (2, 0, 0, 0, 0), "unknown": (1, 0, 0, 0, 0)}
    words = ask()
    table = words[words.index("By overlap"):].splitlines()
    assert [" ".join(line.split()) for line in table[:4]] == [
        "By overlap eligible reviewed accepted first pass reworked",
        "none observed 1 1 1 1 0", "observed 2 0 0 0 0", "unknown 1 0 0 0 0"]
    assert overlap(json.loads(ask("--json", "--rows"))) == expected

    ask("export", "--format", "csv", "--output", str(bench.root / "totals.csv"))
    with (bench.root / "totals.csv").open(newline="") as file:
        lines = [line for line in csv.reader(file) if line[:2] == ["group", "overlap"]]
    assert [tuple(int(line[4]) for line in lines if line[2] == label) for label in expected] == [*expected.values()]
    assert [line[3] for line in lines[:5]] == list(GROUP_FIELDS)
    assert not [line for line in bench.logs if "outcomes" in line and "failed" in line]
