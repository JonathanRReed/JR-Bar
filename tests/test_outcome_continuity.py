"""What a report still knows after tracking was turned off, on again or deleted."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from jrbar import outcome_store
from jrbar.outcome_report import OutcomeReportError, build_report
from jrbar.outcome_store import OutcomeStore

DAY = 86_400.0
WEEK = 7 * DAY
START = datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def path(tmp_path):
    return tmp_path / "state" / "outcomes.sqlite3"


@pytest.fixture
def store(path):
    opened = OutcomeStore(path)
    opened.configure({"enabled": True, "timezone": "UTC"}, now=START)
    return opened


def switch(store, enabled, day):
    store.configure({"enabled": enabled}, now=START + day * DAY)


def finish(store, name, at):
    """Record one completion and return the task it started."""
    before = {task["id"] for task in store.snapshot(now=at)["tasks"]}
    key, session = (hashlib.sha256(f"{part}:{name}".encode()).hexdigest() for part in ("key", "session"))
    store.observe(key=key, session=session, provider="claude", at=at, now=at)
    [task] = {task["id"] for task in store.snapshot(now=at)["tasks"]} - before
    return task


def decide(store, task, action, at, **details):
    [row] = [row for row in store.snapshot(now=at)["tasks"] if row["id"] == task]
    store.decide({"id": task, "revision": row["revision"], "action": action, **details}, now=at)


def accept(store, name, day):
    """Finish and accept one task at noon of the given day."""
    at = START + (day + 0.5) * DAY
    task = finish(store, name, at)
    decide(store, task, "accept", at)
    return task


def report(store, first, last, *, now, **args):
    """The report from one day to another, both included, where 0 is the first."""
    epoch = datetime.fromtimestamp(START, timezone.utc).date()
    dates = {"start": str(epoch + timedelta(days=first)), "end": str(epoch + timedelta(days=last))}
    clock = START + now * DAY
    return build_report(store.snapshot(now=clock), {**dates, **args}, now=clock)


def cohort(store, *, now, first=0, last=20):
    summary = report(store, first, last, now=now)["summary"]
    return summary["mature"], summary["reopened_7d"], summary["reopen_rate"]


def spans(path):
    with closing(sqlite3.connect(path)) as db:
        return [((start - START) / DAY, (end - START) / DAY)
                for start, end in db.execute("SELECT started, ended FROM tracked ORDER BY started")]


# The 168 hours after a first acceptance.

def test_a_finished_week_survives_turning_tracking_off_and_on(store, path):
    accept(store, "kept", 0)
    returned = accept(store, "returned", 0)
    decide(store, returned, "reopen", START + 3 * DAY)
    assert cohort(store, now=9) == (2, 1, 0.5)

    switch(store, False, 10)
    assert cohort(store, now=11) == (2, 1, 0.5)
    switch(store, True, 12)
    assert cohort(store, now=13) == (2, 1, 0.5)
    assert cohort(OutcomeStore(path), now=13) == (2, 1, 0.5)


def test_a_week_with_a_break_in_it_is_never_mature(store):
    accept(store, "broken", 0)
    switch(store, False, 4)
    switch(store, True, 5)
    assert cohort(store, now=20) == (0, 0, None)
    accept(store, "whole", 6)
    assert cohort(store, now=20) == (1, 0, 0.0)


def test_the_week_must_fit_before_tracking_stopped_to_the_second(store):
    accept(store, "work", 0)
    store.configure({"enabled": False}, now=START + 0.5 * DAY + WEEK - 1)
    assert cohort(store, now=20) == (0, 0, None)
    switch(store, True, 20)
    accept(store, "later", 20)
    store.configure({"enabled": False}, now=START + 20.5 * DAY + WEEK)
    assert cohort(store, now=28, last=27) == (1, 0, 0.0)


def test_each_past_interval_counts_by_itself(store, path):
    for start in (0, 10, 20):
        accept(store, f"work-{start}", start)
        switch(store, False, start + 8)
        switch(store, True, start + 10)
    assert spans(path) == [(0, 8), (10, 18), (20, 28)]
    assert cohort(store, now=30, last=29) == (3, 0, 0.0)


def test_a_clock_set_back_does_not_join_two_intervals(store):
    accept(store, "work", 5)
    switch(store, False, 10)
    switch(store, True, 9)
    assert cohort(store, now=20) == (0, 0, None)
    assert report(store, 6, 15, now=20)["partial"] is True


def test_a_clock_set_back_is_not_a_week_that_has_passed(store):
    accept(store, "work", 0)
    switch(store, False, 10)
    assert cohort(store, now=3) == (0, 0, None)


# Whether a range is partial.

def test_a_range_inside_a_past_interval_is_complete(store):
    switch(store, False, 10)
    assert report(store, 0, 9, now=12)["partial"] is False
    assert report(store, 0, 10, now=12)["partial"] is True
    switch(store, True, 12)
    assert report(store, 0, 9, now=15)["partial"] is False
    assert report(store, 12, 15, now=15)["partial"] is False
    assert report(store, 9, 12, now=15)["partial"] is True
    assert report(store, 10, 11, now=15)["partial"] is True


def test_a_past_interval_never_reaches_behind_the_retention_limit(store):
    store.configure({"retention_days": 7}, now=START)
    switch(store, False, 10)
    assert report(store, 4, 9, now=11)["partial"] is False
    assert report(store, 3, 9, now=11)["partial"] is True


# What the store keeps.

def test_only_turning_tracking_off_closes_an_interval(store, path):
    switch(store, True, 1)
    store.configure({"timezone": "Europe/Paris"}, now=START + 2 * DAY)
    assert spans(path) == []
    switch(store, False, 3)
    switch(store, False, 4)
    assert spans(path) == [(0, 3)]
    assert "tracked" in store.snapshot(now=START + 5 * DAY)


def test_an_interval_the_clock_ran_backwards_over_is_not_kept(store, path):
    switch(store, False, -1)
    switch(store, True, 2)
    switch(store, False, 2)
    assert spans(path) == []


@pytest.mark.parametrize("change", [{}, {"enabled": True}, {"enabled": False}])
@pytest.mark.parametrize("on", [True, False])
def test_delete_clears_every_interval(store, path, change, on):
    accept(store, "work", 0)
    switch(store, False, 9)
    switch(store, True, 10)
    switch(store, on, 11)
    store.configure({"delete": True, **change}, now=START + 12 * DAY)
    assert spans(path) == []
    assert "tracked" not in store.snapshot(now=START + 12 * DAY)
    assert report(store, 0, 8, now=13)["partial"] is True


@pytest.mark.parametrize("on", [True, False])
def test_an_interval_expires_with_the_retention_period(store, path, on):
    switch(store, False, 5)
    switch(store, True, 6)
    switch(store, on, 7)
    store.prune(now=START + 35 * DAY - 1)
    assert spans(path)[0] == (0, 5)
    store.prune(now=START + 35 * DAY)
    assert (0, 5) not in spans(path)


def test_a_shorter_retention_drops_old_intervals_for_good(store, path):
    switch(store, False, 5)
    switch(store, True, 6)
    store.configure({"retention_days": 7}, now=START + 12 * DAY)
    store.configure({"retention_days": 365}, now=START + 12 * DAY)
    assert spans(path) == []
    assert report(store, 0, 4, now=13)["partial"] is True


def test_the_size_limit_shortens_past_intervals_too(store, path, monkeypatch):
    for index in range(10):
        finish(store, f"work-{index}", START + (index + 1) * DAY)
    switch(store, False, 12)
    assert report(store, 0, 11, now=13)["partial"] is False
    monkeypatch.setattr(outcome_store, "MAX_COMPLETIONS", 9)
    store.prune(now=START + 13 * DAY)
    oldest = min(task["completed_at"] for task in store.snapshot(now=START + 13 * DAY)["tasks"])
    [(started, ended)] = spans(path)
    assert (0 < started < (oldest - START) / DAY, ended) == (True, 12)
    assert report(store, 0, 11, now=13)["partial"] is True


# What retention deleted cannot leave the reopened tasks behind as a whole week.

def accept_five(store, *, spread=0.0, reopened=4):
    """Finish five tasks on day 0, accept them on day 1 and reopen one on day 4."""
    tasks = [finish(store, f"work-{index}", START + (0.5 + index / 100) * DAY) for index in range(5)]
    for index, task in enumerate(tasks):
        decide(store, task, "accept", START + DAY + index * spread)
    decide(store, tasks[reopened], "reopen", START + 4 * DAY)
    return tasks


def left(store, day):
    return [task["id"] for task in store.snapshot(now=START + day * DAY)["tasks"]]


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("spread", [0.0, 1.0])
def test_a_longer_retention_does_not_count_only_the_reopened_task(store, path, on, spread):
    tasks = accept_five(store, spread=spread)
    assert cohort(store, now=9) == (5, 1, 0.2)
    switch(store, on, 9)
    store.configure({"retention_days": 7}, now=START + 9 * DAY)
    assert left(store, 9) == [tasks[4]]

    store.configure({"retention_days": 30}, now=START + 9 * DAY)

    for opened in (store, OutcomeStore(path)):
        assert cohort(opened, now=9) == (0, 0, None)
        assert report(opened, 1, 1, now=9)["partial"] is True
        # Day 2 starts exactly at the old limit, and what finished then is gone too.
        assert report(opened, 2, 8, now=9)["partial"] is True
        assert report(opened, 3, 8, now=9)["partial"] is False


def test_regular_pruning_before_a_longer_retention_changes_nothing(store):
    """Each pass deletes one task, so the last deletion is older than the limit."""
    tasks = accept_five(store, spread=60.0)
    store.configure({"retention_days": 7}, now=START + 5 * DAY)
    for index in range(4):
        store.prune(now=START + 8 * DAY + index * 60.0)
    assert left(store, 8.5) == [tasks[4]]
    store.configure({"retention_days": 30}, now=START + 9 * DAY)
    assert cohort(store, now=9) == (0, 0, None)
    assert report(store, 1, 1, now=9)["partial"] is True


def test_a_longer_retention_still_counts_what_is_accepted_afterwards(store):
    accept_five(store)
    store.configure({"retention_days": 7}, now=START + 9 * DAY)
    store.configure({"retention_days": 30}, now=START + 9 * DAY)
    accept(store, "kept", 9)
    decide(store, accept(store, "returned", 9), "reopen", START + 11 * DAY)
    assert cohort(store, now=17) == (2, 1, 0.5)


@pytest.mark.parametrize("on", [True, False])
def test_a_deletion_shortens_the_interval_it_fell_in_and_keeps_later_ones(store, path, on):
    accept_five(store)
    switch(store, False, 8.5)
    switch(store, True, 9)
    accept(store, "later", 9)
    switch(store, on, 17)
    store.prune(now=START + 31 * DAY)
    [(started, ended), *rest] = spans(path)
    assert (1 < started < 1 + 1e-6, ended) == (True, 8.5)
    assert rest == ([] if on else [(9, 17)])
    store.configure({"retention_days": 365}, now=START + 31 * DAY)
    assert cohort(store, now=31) == (1, 0, 0.0)


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("spread", [0.0, 15.0])
def test_the_size_limit_does_not_count_only_the_reopened_task(store, monkeypatch, on, spread):
    tasks = accept_five(store, spread=spread)
    # The oldest tenth ends at this worker, a minute after the last acceptance.
    at = START + DAY + 120
    store.observe(key="worker", session="worker", parent="unseen", provider="claude", at=at, now=START + 4 * DAY)
    for index in range(35):
        finish(store, f"later-{index}", START + (5 + index / 100) * DAY)
    switch(store, on, 9)
    assert cohort(store, now=9) == (5, 1, 0.2)
    monkeypatch.setattr(outcome_store, "MAX_COMPLETIONS", 40)
    store.prune(now=START + 9 * DAY)
    assert left(store, 9)[0] == tasks[4] and len(left(store, 9)) == 36
    assert cohort(store, now=9) == (0, 0, None)
    assert report(store, 1, 1, now=9)["partial"] is True
    assert report(store, 2, 8, now=9)["partial"] is False


def test_a_linked_task_is_forgotten_up_to_its_own_last_decision(store, path):
    """The clock was set back before the link, so the target looks older than its source."""
    source, target = finish(store, "source", START + 0.5 * DAY), finish(store, "target", START + 0.6 * DAY)
    decide(store, source, "edit", START + 3 * DAY, alias="Synthetic name")
    [row] = [row for row in store.snapshot(now=START + DAY)["tasks"] if row["id"] == target]
    decide(store, source, "link", START + DAY, target_id=target, target_revision=row["revision"])
    switch(store, False, 20)
    store.prune(now=START + 31 * DAY)
    assert left(store, 31) == []
    [(started, ended)] = spans(path)
    assert (3 < started < 3 + 1e-6, ended) == (True, 20)


def test_an_acceptance_at_the_instant_tracking_began_still_counts(store):
    task = finish(store, "work", START + 0.5 * DAY)
    switch(store, False, 1)
    switch(store, True, 2)
    decide(store, task, "accept", START + 2 * DAY)
    store.prune(now=START + 9 * DAY)
    assert cohort(store, now=9) == (1, 0, 0.0)
    assert report(store, 2, 8, now=9)["partial"] is False


# Stores made before intervals were kept.

@pytest.mark.parametrize("on", [True, False])
def test_a_store_without_intervals_gains_them_and_keeps_its_records(store, path, on):
    task = accept(store, "work", 0)
    switch(store, on, 9)
    with closing(sqlite3.connect(path)) as db:
        db.execute("DROP TABLE tracked")
        db.commit()

    opened = OutcomeStore(path)

    assert opened.enabled is on
    assert [row["id"] for row in opened.snapshot(now=START + 9 * DAY)["tasks"]] == [task]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
    # Nobody wrote down when an old store was turned off, so that stays unknown.
    switch(opened, False, 10)
    assert spans(path) == ([(0, 10)] if on else [])
    assert cohort(opened, now=11) == ((1, 0, 0.0) if on else (0, 0, None))


@pytest.mark.parametrize("tracked", ["always", [[START]], [[START, None]], [[START, float("nan")]], [START]])
def test_intervals_that_cannot_be_read_are_unavailable(store, tracked):
    snapshot = {**store.snapshot(now=START + DAY), "tracked": tracked}
    with pytest.raises(OutcomeReportError) as refused:
        build_report(snapshot, {}, now=START + DAY)
    assert refused.value.code == "unavailable"


# A reopen stamped before its acceptance, and corrected minutes.

def test_a_reopen_stamped_before_the_acceptance_is_not_within_the_week(store):
    task = accept(store, "work", 2)
    decide(store, task, "reopen", START + 1 * DAY)
    result = report(store, 0, 9, now=12)["summary"]
    assert (result["mature"], result["reopened"], result["reopened_7d"]) == (1, 1, 0)

    decide(store, task, "accept", START + 3 * DAY)
    decide(store, task, "reopen", START + 4 * DAY)
    assert cohort(store, now=12) == (1, 1, 1.0)


def test_a_reopen_in_the_same_second_still_counts(store):
    task = accept(store, "work", 0)
    decide(store, task, "reopen", START + 0.5 * DAY)
    assert cohort(store, now=9) == (1, 1, 1.0)


def test_minutes_the_person_cleared_stay_cleared(store):
    at = START + DAY
    task = finish(store, "work", at)
    decide(store, task, "accept", at, minutes=12)

    def minutes():
        result = report(store, 0, 2, now=2, rows=True)
        assert result["rows"][0]["minutes"] == result["summary"]["minutes"]
        return result["summary"]["minutes"], result["summary"]["timed_entries"]

    decide(store, task, "edit", at + 1, minutes=20)
    assert minutes() == (20, 1)
    decide(store, task, "edit", at + 2, minutes=None)
    assert minutes() == (None, 0)
    decide(store, task, "edit", at + 3, alias="Synthetic name")
    assert minutes() == (None, 0)
    decide(store, task, "edit", at + 4, minutes=0)
    assert minutes() == (0, 1)
    for expected in ((None, 0), (None, 0), (20, 1), (12, 1)):
        decide(store, task, "undo", at + 5)
        assert minutes() == expected


def test_a_cleared_review_leaves_the_next_one_alone(store):
    at = START + DAY
    task = finish(store, "work", at)
    decide(store, task, "needs_work", at, minutes=7)
    decide(store, task, "edit", at + 1, minutes=30)
    decide(store, task, "edit", at + 2, minutes=None)
    decide(store, task, "accept", at + 3)
    decide(store, task, "edit", at + 4, minutes=5)
    result = report(store, 0, 2, now=2)["summary"]
    assert (result["entries"], result["timed_entries"], result["minutes"]) == (2, 1, 5)
