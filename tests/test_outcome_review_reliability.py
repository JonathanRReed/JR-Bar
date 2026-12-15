"""Three things a review must get right once real work piles up.

The reopen rate must not count only the tasks retention left behind. A review
row may name the session behind its latest attempt, and only to the app. A
Review list read must not ask the token index for a total it never shows.
The store, the monitor and the command handlers are the real ones. The
sessions, the home and the state directory are synthetic.
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from jrbar import core_runtime
from jrbar.outcome_report import build_report
from jrbar.outcome_store import OutcomeStore
from tests.test_outcome_runtime import Bench

DAY = 86_400.0
HOUR = 3600.0
START = datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()
SKIPPED = {"processed_tokens": None, "status": "unavailable"}


# The reopen rate under each retention period.


def digest(name):
    return hashlib.sha256(name.encode()).hexdigest()


def decide(store, task, action, at):
    [row] = [row for row in store.snapshot(now=at)["tasks"] if row["id"] == task]
    store.decide({"id": task, "revision": row["revision"], "action": action}, now=at)


def ten_accepted(path, retention_days):
    """Ten tasks finished and accepted on the first day. Returns the store and their ids."""
    store = OutcomeStore(path)
    store.configure({"enabled": True, "timezone": "UTC", "retention_days": retention_days}, now=START)
    for index in range(10):
        store.observe(
            key=digest(f"key:{index}"), session=digest(f"session:{index}"), provider="claude",
            at=START + HOUR + index, now=START + HOUR + index,
        )
    tasks = [task["id"] for task in store.snapshot(now=START + 2 * HOUR)["tasks"]]
    for task in tasks:
        decide(store, task, "accept", START + 12 * HOUR)
    return store, tasks


def summary(store, *, day):
    """The totals for every date from the first day to ``day``, read at noon of ``day``."""
    first = datetime.fromtimestamp(START, timezone.utc).date()
    clock = START + (day + 0.5) * DAY
    dates = {"start": str(first), "end": str(first + timedelta(days=day))}
    return build_report(store.snapshot(now=clock), dates, now=clock)["summary"]


def test_one_reopen_in_ten_accepts_is_a_tenth_under_30_days_and_unknown_under_7(tmp_path):
    kept, tasks = ten_accepted(tmp_path / "kept" / "outcomes.sqlite3", 30)
    decide(kept, tasks[0], "reopen", START + 2 * DAY)
    month = summary(kept, day=8)
    assert (month["eligible"], month["mature"], month["reopened_7d"]) == (10, 10, 1)
    assert month["reopen_rate"] == 0.1

    short, tasks = ten_accepted(tmp_path / "short" / "outcomes.sqlite3", 7)
    decide(short, tasks[0], "reopen", START + 2 * DAY)
    week = summary(short, day=8)
    assert week["eligible"] == 1, "retention kept only the task the reopen touched"
    assert (week["mature"], week["reopened_7d"], week["reopen_rate"]) == (0, 0, None), (
        "the one survivor must not turn one reopen in ten into a reopen rate of 100%"
    )


def test_an_acceptance_older_than_retention_is_not_mature_however_recently_it_was_touched(tmp_path):
    store, tasks = ten_accepted(tmp_path / "state" / "outcomes.sqlite3", 30)
    decide(store, tasks[0], "reopen", START + 20 * DAY)
    before = summary(store, day=29)
    assert (before["mature"], before["reopened_7d"]) == (10, 0), "day 29 is still inside the 30 days"
    after = summary(store, day=31)
    assert after["eligible"] == 1, "the late reopen kept this one task"
    assert (after["mature"], after["reopened_7d"], after["reopen_rate"]) == (0, 0, None)


# The session behind a task's latest attempt.


@pytest.fixture
def bench(tmp_path):
    (tmp_path / "state").mkdir(mode=0o700)
    made = Bench(tmp_path)
    with made.hooks:
        yield made


def listed(bench, session="s1", **changes):
    """The ``state.sessions`` row the daemon publishes for one session."""
    [status] = [
        status for status in bench.hooks.monitor.snapshot().statuses if status.agent_id.endswith(f":{session}")
    ]
    row = {
        "id": status.agent_id, "provider": status.provider, "kind": "main", "parent": None,
        "label": "Synthetic title", "cwd": "/work/demo", "origin": None, "remote": False,
    }
    return {**row, **changes}


def review(bench, *roster, **args):
    return bench.runtime.report({"queue": True, **args}, private=True, roster=roster)


def test_a_review_row_names_the_one_listed_session_behind_it_and_nothing_else_about_it(bench):
    bench.enable()
    bench.turn()
    bench.refresh()
    session = listed(bench)
    [row] = review(bench, session)["rows"]
    assert row["live_session"] == session["id"]
    assert list(row)[-1] == "live_session"
    sent = json.dumps(review(bench, session))
    assert "Synthetic title" not in sent and "/work/demo" not in sent
    for args in ({}, {"scope": "all"}):
        [other] = bench.runtime.report(args, private=True, roster=[session])["rows"]
        assert other["live_session"] == session["id"]

    stored = b"".join(path.read_bytes() for path in (bench.root / "state").iterdir())
    assert session["id"].encode() not in stored
    assert session["id"] not in "\n".join(bench.logs)


def test_the_open_report_never_names_a_session(bench):
    bench.enable()
    bench.turn()
    bench.refresh()
    session = listed(bench)
    report = bench.runtime.report({"rows": True}, private=False, roster=[session])
    assert len(report["rows"]) == 1
    assert "live_session" not in json.dumps(report) and session["id"] not in json.dumps(report)


@pytest.mark.parametrize("change", [
    {"kind": "worker", "parent": "claude:session:other"},
    {"remote": True},
    {"remote": None},
    {"id": "remote:studio:claude:session:s1"},
    {"id": "claude:session:another"},
    {"id": ""},
    {"id": 7},
    {"origin": {"kind": "claude_cloud", "label": "Claude Cloud", "bundle_id": None}},
])
def test_a_session_that_is_not_this_local_main_session_is_never_named(bench, change):
    bench.enable()
    bench.turn()
    bench.refresh()
    [row] = review(bench, listed(bench, **change))["rows"]
    assert "live_session" not in row


def test_no_session_is_named_without_exactly_one_match(bench):
    bench.enable()
    bench.turn()
    bench.refresh()
    session = listed(bench)
    for roster in ((), (session, dict(session)), ("claude:session:s1", None, 7)):
        [row] = review(bench, *roster)["rows"]
        assert "live_session" not in row
    [row] = review(bench, session, None, listed(bench, kind="worker"))["rows"]
    assert row["live_session"] == session["id"], "rows that cannot match do not make the match ambiguous"


def test_only_the_latest_top_level_attempt_decides_which_session_is_named(bench):
    bench.enable()
    bench.turn(session="first")
    bench.refresh()
    bench.turn(session="second")
    bench.refresh()
    target, source = sorted(bench.rows(), key=lambda row: row["completed_at"])
    bench.runtime.decide({
        "id": source["id"], "revision": source["revision"], "action": "link",
        "target_id": target["id"], "target_revision": target["revision"],
    })
    first, second = listed(bench, "first"), listed(bench, "second")
    [only_first] = review(bench, first)["rows"]
    assert only_first["attempts"] == 2 and "live_session" not in only_first
    for roster in ((second,), (first, second)):
        [row] = review(bench, *roster)["rows"]
        assert row["live_session"] == second["id"]


def test_tracking_off_names_no_session_and_keeps_no_snapshot(bench):
    bench.enable()
    bench.turn()
    bench.refresh()
    session = listed(bench)
    assert bench.runtime._snapshot is not None and bench.runtime._seen
    bench.runtime.configure({"enabled": False})
    bench.refresh()
    assert bench.runtime._snapshot is None and bench.runtime._seen == frozenset()
    [row] = review(bench, session)["rows"]
    assert row["state"] == "unreviewed" and "live_session" not in row

    bench.runtime.configure({"enabled": True})
    bench.refresh()
    assert len(bench.rows()) == 1, "turning tracking back on must not record the same completion again"
    [row] = review(bench, session)["rows"]
    assert row["live_session"] == session["id"]


def test_the_review_command_reads_the_published_sessions_and_the_report_command_does_not(bench, monkeypatch):
    monkeypatch.setattr(core_runtime, "default_state_dir", lambda *_: bench.root / "state")
    controller = SimpleNamespace(
        settings=SimpleNamespace(token_history_enabled=False), _core_log=bench.logs.append,
        _core_lock=threading.Lock(), _core_documents={},
    )
    bench.runtime = core_runtime._outcomes(controller)
    bench.runtime._clock = lambda: bench.hooks.wall
    commands = {name: core_runtime._MAIN_THREAD_COMMANDS[name].handler for name in ("outcomes_review", "outcomes_report")}
    bench.enable()
    bench.turn()
    bench.refresh()

    [row] = commands["outcomes_review"](controller, {"queue": True})["rows"]
    assert "live_session" not in row, "no state document has been published yet"
    session = listed(bench)
    controller._core_documents["state"] = {"sessions": [session]}
    [row] = commands["outcomes_review"](controller, {"queue": True})["rows"]
    assert row["live_session"] == session["id"]
    shared = commands["outcomes_report"](controller, {"rows": True})
    assert len(shared["rows"]) == 1 and "live_session" not in json.dumps(shared)


# The token total.


def test_a_review_list_read_never_asks_the_token_index(bench):
    asked = []

    def tokens(*bounds):
        asked.append(bounds)
        return 1234, "ready"

    bench.tokens = tokens
    bench.enable()
    bench.turn()
    bench.refresh()
    for args in ({"queue": True}, {"scope": "all"}, {"scope": "needs_work"}, {"scope": "all", "queue": False}):
        document = bench.runtime.report(args, private=True)
        assert document["resources"] == SKIPPED
        assert document["summary"]["eligible"] == 1, "the totals for the range are still there"
    assert asked == []

    ranged = ({}, {"queue": False}, {"queue": None, "scope": None}, {"days": 30})
    for args in ranged:
        assert bench.runtime.report(args, private=True)["resources"] == {"processed_tokens": 1234, "status": "ready"}
    assert len(asked) == len(ranged)
    report = bench.runtime.report({"scope": "all"}, private=False)
    assert report["resources"]["processed_tokens"] == 1234, "outcomes_report ignores scope and keeps its total"
