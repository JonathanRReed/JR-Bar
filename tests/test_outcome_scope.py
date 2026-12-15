"""Review lists that reach past the range: every retained task, or every one that needs work."""

from __future__ import annotations

import hashlib
import json

import pytest

from jrbar.outcome_report import OutcomeReportError, build_report
from jrbar.outcome_store import OutcomeStore

HOUR = 3600.0
DAY = 24 * HOUR
START = 1_800_000_000.0
NOW = START + 20 * DAY
RANGE = {"start": "2027-01-20", "end": "2027-01-21"}  # in UTC, START + 5 days and the day after
IN_RANGE = START + 5 * DAY + HOUR
OPEN_ROW = [
    "id", "revision", "state", "provider", "category", "completed_at", "attempts",
    "children", "sessions", "minutes", "first_pass", "reworked", "reopened",
]  # fmt: skip


def entry(action, at):
    return {"action": action, "at": at, "minutes": None, "undone": False}


ACTION_FOR = {"accepted": "accept", "needs_work": "needs_work", "discarded": "discard", "ignored": "ignore"}


def task(task_id, completed_at, state="unreviewed", **fields):
    history = [entry(ACTION_FOR[state], completed_at + 60)] if state in ACTION_FOR else []
    return {
        "id": task_id, "revision": 1, "state": state, "provider": "codex", "category": None, "alias": None,
        "completed_at": completed_at, "attempts": 1, "children": 0, "sessions": 1, "history": history, **fields,
    }  # fmt: skip


def snapshot(*tasks):
    return {"enabled": True, "retention_days": 30, "timezone": "UTC", "since": START, "tasks": list(tasks)}


def records():
    """Six tasks. Only ``inside`` and ``ignored`` first finished in RANGE."""
    return snapshot(
        task("inside", IN_RANGE, "accepted", latest_at=IN_RANGE),
        task("ignored", IN_RANGE + HOUR, "ignored", latest_at=IN_RANGE + HOUR),
        task("early", START + DAY, "needs_work", latest_at=START + 12 * DAY, attempts=2),
        task("waiting", START + 2 * DAY, "needs_work", latest_at=START + 2 * DAY),
        task("late", START + 10 * DAY, latest_at=START + 10 * DAY),
        task("discarded", START + 9 * DAY, "discarded", latest_at=START + 9 * DAY),
    )


def review(args, source=None, *, private=True):
    return build_report(records() if source is None else source, {**RANGE, **args}, now=NOW, private=private)


def ids(report):
    return [row["id"] for row in report["rows"]]


# --- The report


def test_all_lists_every_retained_task_by_its_latest_attempt():
    report = review({"scope": "all"})

    # ``early`` first finished before every other task and has the newest attempt.
    assert ids(report) == ["early", "late", "discarded", "ignored", "inside", "waiting"]
    assert report["total"] == 6
    assert [row["latest_at"] for row in report["rows"]] == sorted(
        (row["latest_at"] for row in report["rows"]), reverse=True
    )


def test_needs_work_lists_every_retained_task_that_needs_work():
    report = review({"scope": "needs_work"})

    assert ids(report) == ["early", "waiting"]
    assert report["total"] == 2
    assert {row["state"] for row in report["rows"]} == {"needs_work"}


def test_tasks_with_the_same_latest_attempt_are_listed_by_id():
    same = [task(name, START + DAY, latest_at=START + 3 * DAY) for name in ("c", "a", "b")]

    assert ids(review({"scope": "all"}, snapshot(*same))) == ["a", "b", "c"]


@pytest.mark.parametrize("scope", ["all", "needs_work"])
def test_a_scope_changes_the_rows_and_not_the_totals(scope):
    plain, scoped = review({}), review({"scope": scope})

    assert scoped["summary"] == plain["summary"]
    assert scoped["groups"] == plain["groups"]
    assert (scoped["start"], scoped["end"], scoped["partial"]) == (plain["start"], plain["end"], plain["partial"])
    assert (plain["summary"]["eligible"], plain["summary"]["ignored"]) == (1, 1)


def test_a_scope_is_paged_like_any_other_rows():
    paged = review({"scope": "all", "offset": 4, "limit": 1})

    assert (ids(paged), paged["total"], paged["offset"]) == (["inside"], 6, 4)


def test_the_default_and_the_queue_keep_their_rows_and_order():
    # A newer attempt on ``early`` moves it in neither list.
    assert ids(review({})) == ["ignored", "inside"]
    assert ids(review({"queue": False})) == ["ignored", "inside"]
    queue = review({"queue": True}, snapshot(*records()["tasks"], task("old", START + HOUR, latest_at=NOW - HOUR)))
    assert (ids(queue), queue["total"]) == (["late", "old"], 2)


def test_every_review_row_carries_its_latest_attempt_before_the_alias():
    for args in ({}, {"queue": True}, {"scope": "all"}, {"scope": "needs_work"}):
        for row in review(args)["rows"]:
            assert list(row) == [*OPEN_ROW, "latest_at", "alias", "history"]
            assert row["latest_at"] >= row["completed_at"]
    early = next(row for row in review({"scope": "all"})["rows"] if row["id"] == "early")
    assert (early["completed_at"], early["latest_at"]) == (START + DAY, START + 12 * DAY)


def test_a_snapshot_without_latest_attempts_is_listed_by_first_completion():
    bare = snapshot(task("b", START + DAY), task("a", START + 2 * DAY), task("c", START + DAY, latest_at=None))

    report = review({"scope": "all"}, bare)

    assert ids(report) == ["a", "b", "c"]
    assert all("latest_at" not in row for row in report["rows"])


def test_an_open_report_ignores_scope_and_never_carries_a_latest_attempt():
    for args in ({}, {"rows": True}, {"rows": True, "scope": "all"}, {"rows": True, "scope": "sideways"}):
        report = review(args, private=False)
        assert report["total"] == 2
        assert "latest_at" not in json.dumps(report)
        assert all(list(row) == OPEN_ROW for row in report["rows"])
    assert ids(review({"rows": True, "scope": "all"}, private=False)) == ["ignored", "inside"]
    assert review({"scope": "all"}, private=False)["rows"] == []


@pytest.mark.parametrize("scope", ["", "ALL", "unreviewed", "pending", True, 1, ["all"], {"all": True}])
def test_review_refuses_an_unknown_scope(scope):
    with pytest.raises(OutcomeReportError) as refused:
        review({"scope": scope})

    assert refused.value.code == "invalid_args"


def test_review_refuses_a_scope_with_the_queue():
    with pytest.raises(OutcomeReportError) as refused:
        review({"scope": "all", "queue": True})

    assert refused.value.code == "invalid_args"
    assert ids(review({"scope": "all", "queue": False})) == ids(review({"scope": "all"}))
    assert ids(review({"scope": None})) == ids(review({}))


@pytest.mark.parametrize("latest", ["soon", float("nan"), float("inf"), True])
def test_a_latest_attempt_that_is_not_a_time_is_unreadable(latest):
    for private in (True, False):
        with pytest.raises(OutcomeReportError) as refused:
            review({}, snapshot(task("a", IN_RANGE, latest_at=latest)), private=private)

        assert refused.value.code == "unavailable"


# --- The store's own latest attempt


def digest(name):
    return hashlib.sha256(name.encode()).hexdigest()


@pytest.fixture
def store(tmp_path):
    opened = OutcomeStore(tmp_path / "state" / "outcomes.sqlite3")
    opened.configure({"enabled": True, "timezone": "UTC"}, now=START)
    return opened


def finish(store, name, at, *, session=None, parent=None):
    store.observe(
        key=digest(f"key:{name}"),
        session=digest(f"session:{session or name}"),
        provider="codex",
        at=at,
        now=at,
        parent=None if parent is None else digest(f"session:{parent}"),
    )


def tasks(store, now):
    return {row["completed_at"]: row for row in store.snapshot(now=now)["tasks"]}


def decide(store, row, action, now, **extra):
    store.decide({"id": row["id"], "revision": row["revision"], "action": action, **extra}, now=now)


def test_the_latest_attempt_is_the_newest_top_level_completion(store):
    first, second = START + HOUR, START + 3 * HOUR
    finish(store, "one", first, session="main")
    assert tasks(store, first)[first]["latest_at"] == first

    decide(store, tasks(store, first)[first], "needs_work", first + 60)
    finish(store, "two", second, session="main")
    # A worker that ends later counts as a child and is not an attempt.
    finish(store, "helper", second + HOUR, parent="main")

    [row] = tasks(store, second + HOUR).values()
    assert (row["completed_at"], row["latest_at"], row["attempts"], row["children"]) == (first, second, 2, 1)


def test_a_linked_attempt_moves_the_latest_attempt_and_undo_moves_it_back(store):
    first, second = START + HOUR, START + 2 * DAY
    finish(store, "one", first)
    finish(store, "two", second)
    listed = tasks(store, second)
    target, source = listed[first], listed[second]

    store.decide(
        {"id": source["id"], "revision": source["revision"], "action": "link",
         "target_id": target["id"], "target_revision": target["revision"]},
        now=second + 60,
    )  # fmt: skip
    [linked] = tasks(store, second + 60).values()
    assert (linked["id"], linked["completed_at"], linked["latest_at"]) == (target["id"], first, second)

    decide(store, linked, "undo", second + 120)
    restored = tasks(store, second + 120)
    assert [(row["completed_at"], row["latest_at"]) for row in restored.values()] == [(first, first), (second, second)]


def test_a_reopened_task_with_a_new_attempt_is_found_outside_the_range(store):
    old, recent, retry = START + HOUR, START + 5 * DAY + HOUR, START + 6 * DAY
    finish(store, "old", old, session="main")
    finish(store, "recent", recent)
    decide(store, tasks(store, recent)[old], "accept", recent + 60)
    decide(store, tasks(store, recent)[old], "reopen", recent + 120)
    finish(store, "retry", retry, session="main")
    decide(store, tasks(store, retry)[recent], "ignore", retry + 60)

    def report(**args):
        return build_report(store.snapshot(now=NOW), {**RANGE, **args}, now=NOW, private=True)

    reopened = next(row for row in report(scope="all")["rows"] if row["completed_at"] == old)
    # The range holds only the ignored task, so the reopened one is hidden by its dates.
    assert [row["state"] for row in report()["rows"]] == ["ignored"]
    assert [row["state"] for row in report(scope="all")["rows"]] == ["needs_work", "ignored"]
    assert report(scope="needs_work")["rows"] == [reopened]
    assert (reopened["latest_at"], reopened["attempts"], reopened["reopened"]) == (retry, 2, True)
    open_rows = build_report(store.snapshot(now=NOW), {"days": 366, "rows": True}, now=NOW)["rows"]
    assert len(open_rows) == 2 and all("latest_at" not in row for row in open_rows)
