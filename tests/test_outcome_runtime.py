"""Outcome capture and its four socket commands, on synthetic hook events.

The monitor, the store, the report and the socket server are the real ones. The
home, the state directory and the socket are temporary.
"""

import builtins
import dataclasses
import io
import json
import os
import sqlite3
import subprocess
import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest

from jrbar import core_runtime
from jrbar.cloud_ingest import CloudAgentEvent, hook_event_from_cloud_event
from jrbar.collector import LiveAgentMonitor
from jrbar.core_auth import CoreAuthority
from jrbar.core_server import CommandError, CommandRouter, CoreServer
from jrbar.models import AgentMode
from jrbar.outcome_git import commit_evidence
from jrbar.outcome_runtime import EVIDENCE_WORKERS, MAX_PENDING, OutcomeRuntime, finished_work
from jrbar.outcome_sessions import SessionLookup
from tests.hook_sequence import HookSequence
from tests.test_core_auth import SECRET, _Peer
from tests.test_core_runtime import headless  # noqa: F401  (the headless daemon fixture)

COMMANDS = ("outcomes_report", "outcomes_review", "outcomes_configure", "outcomes_decide")
NO_COMMITS = {"status": "ready", "commits": 0, "on_main": None, "main": None}


class Bench:
    """A monitor and an outcome record that share one hand-turned clock."""

    def __init__(self, root):
        self.root = root
        (root / "hooks").mkdir()
        self.hooks = HookSequence(root / "hooks")
        self.latest = root / "latest.json"
        self.hooks.monitor = self.monitor()
        self.logs = []
        self.submitted = []
        self.evidence = lambda *_asked: NO_COMMITS
        self.runtime = self.open()

    def monitor(self):
        # The test flushes at restart. A real timer could recreate the state
        # directory while pytest is removing this temporary home.
        return LiveAgentMonitor(
            clock_sampler=self.hooks.clock,
            latest_state_path=self.latest,
            schedule_latest_state_flush=lambda *_: SimpleNamespace(cancel=lambda: None),
        )

    def open(self):
        return OutcomeRuntime(
            self.root / "state" / "outcomes.sqlite3", clock=lambda: self.hooks.wall, log=self.logs.append,
            sessions=SessionLookup(self.root / "state", home=self.root), evidence=lambda *asked: self.evidence(*asked),
        )

    def restart(self):
        """A new daemon on the same files."""
        self.hooks.monitor.write_latest_state()
        self.hooks.monitor.latest_state_path = None
        self.hooks.monitor = self.monitor()
        self.hooks.monitor.load_latest_state()
        self.runtime = self.open()
        self.refresh()  # The first write opens the store.

    def enable(self):
        self.runtime.configure({"enabled": True})

    def refresh(self, snapshot=None):
        """What one daemon refresh does, with the write run right after it."""
        self.runtime.capture(snapshot or self.hooks.monitor.snapshot(), self.submitted.append)
        while self.submitted:
            self.submitted.pop(0)()

    def event(self, name, provider="claude", **fields):
        self.hooks.event(provider, name, **fields)

    def turn(self, provider="claude", session="s1"):
        self.event("UserPromptSubmit", provider, session=session, prompt="synthetic")
        self.event("Stop", provider, session=session)

    def rows(self, **sources):
        return self.runtime.review({"all": True}, **sources)["rows"]

    def finished(self):
        """When each recorded turn finished, oldest first."""
        return sorted(turn["at"] for row in self.rows() for turn in row["turn_list"])

    def counts(self):
        return [(row["provider"], row["turns"]) for row in self.rows()]


@pytest.fixture
def bench(tmp_path):
    (tmp_path / "state").mkdir(mode=0o700)
    made = Bench(tmp_path)
    with made.hooks:
        yield made


# Capture.


def test_tracking_off_records_nothing_and_creates_no_file(bench, monkeypatch):
    bench.turn()
    bench.refresh()
    with monkeypatch.context() as patch:
        patch.setattr("jrbar.outcome_runtime.finished_work", lambda _snapshot: pytest.fail("read while off"))
        bench.runtime.capture(bench.hooks.monitor.snapshot(), bench.submitted.append)
    assert bench.submitted == [], "nothing to write until the hourly cleanup is due"
    report = bench.runtime.report({})
    assert report["enabled"] is False and report["sessions"] == 0 and bench.rows() == []
    assert list((bench.root / "state").iterdir()) == []


def test_only_work_finished_after_tracking_went_on_is_recorded(bench):
    bench.turn(session="before")
    bench.refresh()
    bench.enable()
    bench.refresh()
    assert bench.rows() == []
    bench.turn(session="after")
    bench.refresh()
    assert bench.counts() == [("claude", 1)]
    bench.hooks.tick(1)
    bench.runtime.configure({"delete": True})
    bench.refresh()
    assert bench.rows() == [], "deleting the records must not bring the same completion back"


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_one_completion_is_one_turn_through_refreshes_notes_teardown_and_restart(bench, provider):
    bench.enable()
    bench.turn(provider)
    bench.refresh()
    bench.refresh()
    bench.event("Notification", provider, notification_type="idle_prompt", message="synthetic")
    bench.refresh()
    bench.restart()
    bench.refresh()
    bench.event("SessionEnd", provider)
    bench.refresh()
    bench.restart()
    bench.refresh()
    assert bench.counts() == [(provider, 1)]
    bench.turn(provider)
    bench.refresh()
    assert bench.counts() == [(provider, 2)], "the next turn belongs to the same session"


def test_a_session_that_ends_without_a_stop_gets_no_line(bench):
    bench.enable()
    bench.event("UserPromptSubmit", prompt="synthetic")
    bench.refresh()
    bench.event("SessionEnd")
    bench.refresh()
    assert bench.rows() == []


def test_a_stop_and_a_session_end_in_one_batch_keep_the_stop(bench):
    bench.enable()
    bench.event("UserPromptSubmit", prompt="synthetic")
    bench.refresh()
    bench.event("Stop")
    stopped_at = bench.hooks.wall
    bench.event("SessionEnd")
    bench.refresh()
    assert bench.finished() == [stopped_at]


def test_a_worker_never_gets_a_line_or_a_turn_of_its_own(bench):
    bench.enable()
    bench.event("UserPromptSubmit", prompt="synthetic")
    bench.event("SubagentStart", agent_id="kid1", agent_type="synthetic")
    bench.event("SubagentStop", agent_id="kid1")
    bench.refresh()
    assert bench.rows() == []
    bench.event("Stop")
    bench.refresh()
    bench.restart()
    bench.refresh()
    assert bench.counts() == [("claude", 1)]


def finished(bench, change=lambda row: row, *, keep=lambda row: True):
    """``finished_work`` after the roster rows are changed."""
    snapshot = bench.hooks.monitor.snapshot()
    rows = tuple(change(row) for row in snapshot.statuses if keep(row))
    return finished_work(SimpleNamespace(
        statuses=rows, stale_statuses=(), collected_at=snapshot.collected_at,
        operator_state=snapshot.operator_state, operator_events=snapshot.operator_events,
    ))


def test_an_unlinked_worker_is_left_out(bench):
    bench.event("UserPromptSubmit", prompt="synthetic")
    bench.event("SubagentStart", agent_id="kid1", agent_type="synthetic")
    bench.event("SubagentStop", agent_id="kid1")
    bench.event("Stop")
    assert [work.parent is None for work in finished(bench)] == [True, False]
    assert finished(bench, keep=lambda row: row.is_subagent) == ()


def test_remote_cloud_failed_and_limited_rows_are_left_out(bench):
    bench.turn()
    assert len(finished(bench)) == 1
    for change in (
        {"agent_id": "remote:mini:claude:session:s1"},
        {"origin": "Claude Cloud"},
        {"mode": AgentMode.BLOCKED_ERROR},
        {"mode": AgentMode.WORKING},
        {"work_key": None},
    ):
        assert finished(bench, lambda row, change=change: dataclasses.replace(row, **change)) == (), change


def test_work_a_cloud_sender_reported_is_left_out_after_a_restart_too(bench):
    bench.enable()
    event = CloudAgentEvent(
        provider="claude", session_id="cloud1", agent_id=None, event_name="UserPromptSubmit", status=None,
        display_name="synthetic", origin="Claude Cloud", occurred_at=bench.hooks.now,
    )
    bench.hooks.monitor.ingest_record(hook_event_from_cloud_event(event))
    bench.hooks.tick(5)
    bench.hooks.monitor.ingest_record(hook_event_from_cloud_event(
        dataclasses.replace(event, event_name="Stop", occurred_at=bench.hooks.now)))
    [row] = bench.hooks.monitor.snapshot().statuses
    assert row.mode is AgentMode.COMPLETED
    bench.refresh()
    bench.restart()
    bench.refresh()
    assert bench.rows() == []


def test_a_t3_row_uses_the_hook_stop_whatever_its_thread_date_says(bench):
    bench.turn("codex")
    [direct] = finished(bench)

    def as_t3(row, seconds):
        source = dataclasses.replace(row.work_key.source_key, adapter_id="t3code")
        return dataclasses.replace(
            row, work_key=dataclasses.replace(row.work_key, source_key=source),
            updated_at=row.updated_at + timedelta(seconds=seconds),
        )

    bench.hooks.tick(60)
    for seconds in (0, 45):  # A renamed thread moves its own date.
        assert finished(bench, lambda row, seconds=seconds: as_t3(row, seconds)) == (direct,)


def test_a_stamp_ahead_of_the_clock_waits_for_it(bench):
    bench.enable()
    bench.turn()
    snapshot = bench.hooks.monitor.snapshot()
    bench.hooks.wall -= 3
    bench.refresh(snapshot)
    assert bench.rows() == []
    bench.hooks.wall += 3
    bench.refresh(snapshot)
    assert len(bench.rows()) == 1


def test_a_refused_write_is_kept_logged_once_and_tried_again(bench, monkeypatch):
    bench.enable()
    store = bench.runtime._store
    real = store.observe

    def full(**_fields):
        raise sqlite3.OperationalError("disk full at /synthetic/private/path")

    monkeypatch.setattr(store, "observe", full)
    bench.turn()
    for _ in range(3):
        bench.refresh()
    assert bench.logs == ["core: outcomes write failed: OperationalError"]
    with pytest.raises(CommandError) as refused:
        bench.runtime.report({})
    assert refused.value.code == "unavailable" and "/synthetic" not in refused.value.message
    monkeypatch.setattr(store, "observe", real)
    bench.refresh()
    assert len(bench.rows()) == 1


def test_a_refresh_survives_a_snapshot_it_cannot_read_and_never_opens_the_disk(bench, monkeypatch):
    bench.enable()
    bench.turn()
    snapshot = bench.hooks.monitor.snapshot()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("a refresh opened the store")

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", forbidden)
        bench.runtime.capture(snapshot, bench.submitted.append)
        bench.open().capture(snapshot, bench.submitted.append)
    assert len(bench.submitted) == 2
    bench.runtime.capture(SimpleNamespace(statuses=(object(),)), bench.submitted.append)
    assert bench.logs == ["core: outcomes capture failed: AttributeError"]


def test_the_queue_for_a_stuck_disk_is_bounded(bench, monkeypatch):
    bench.enable()
    bench.turn()
    [work] = finished(bench)
    many = tuple(
        dataclasses.replace(work, key=dataclasses.replace(work.key, agent_id=f"claude:session:{number}"))
        for number in range(MAX_PENDING + 5)
    )
    monkeypatch.setattr("jrbar.outcome_runtime.finished_work", lambda _snapshot: many)
    bench.runtime.capture(object(), bench.submitted.append)
    assert len(bench.runtime._pending) == MAX_PENDING


def test_no_session_name_path_or_prompt_reaches_the_file(bench):
    bench.enable()
    bench.turn(session="recognizable-session")
    bench.refresh()
    stored = b"".join(path.read_bytes() for path in (bench.root / "state").iterdir())
    assert len(bench.rows()) == 1
    for word in (b"recognizable", b"/work/demo", b"synthetic"):
        assert word not in stored


# The review and the report.


def listed(bench, session="s1", **changes):
    """The ``state.sessions`` row the daemon publishes for one session."""
    return {
        "id": f"claude:session:{session}", "provider": "claude", "kind": "main", "label": "Fix the parser",
        "project": "demo", "cwd": "/work/demo", "started_at": None, "remote": False, "origin": None, **changes,
    }


def test_a_row_shows_the_live_title_project_and_evidence_and_stores_none_of_it(bench):
    asked = []
    bench.evidence = lambda *key: asked.append(key) or {"status": "ready", "commits": 3, "on_main": 3, "main": "main"}
    bench.enable()
    bench.turn()
    began, finished_at = bench.hooks.wall - 5, bench.hooks.wall
    bench.refresh()
    [row] = bench.rows(roster=[listed(bench)])
    assert (row["title"], row["project"], row["live_session"]) == ("Fix the parser", "demo", "claude:session:s1")
    assert row["evidence"]["commits"] == 3 and asked == [("/work/demo", began, finished_at)]
    assert row["turn_list"] == [{"at": finished_at, "began": began}]
    assert "session" not in row, "the digest stays in the daemon"
    stored = b"".join(path.read_bytes() for path in (bench.root / "state").iterdir())
    for word in (b"parser", b"demo", b"claude:session"):
        assert word not in stored
    [row] = bench.rows()
    assert (row["title"], row["project"], row["live_session"]) == (None, None, None)


def test_an_answer_from_git_is_used_again_for_a_minute(bench):
    asked = []
    bench.evidence = lambda *key: asked.append(key) or NO_COMMITS
    bench.enable()
    bench.turn()
    bench.refresh()
    bench.rows()
    bench.rows()
    assert len(asked) == 1
    bench.hooks.tick(61)
    bench.rows()
    assert len(asked) == 2


def test_folders_waiting_for_the_person_hold_up_nothing(bench, monkeypatch):
    """A macOS access dialog holds the first read of a folder until it is answered."""
    answered, asked = threading.Event(), []

    def held(*key):
        asked.append(key)
        assert threading.current_thread().daemon, "a held check would keep JR-Bar from quitting"
        with bench.runtime._checked:
            bench.runtime._checked.notify_all()
        assert answered.wait(30)
        return NO_COMMITS

    bench.evidence = held
    bench.enable()
    for index in range(EVIDENCE_WORKERS + 2):
        bench.turn(session=f"s{index}")
    bench.refresh()
    try:
        with monkeypatch.context() as patch:
            # The time runs out once every checker is held.
            wait_for, checking = bench.runtime._checked.wait_for, bench.runtime._checking
            patch.setattr(bench.runtime._checked, "wait_for", lambda _done, *, timeout: wait_for(
                lambda: len(checking) == EVIDENCE_WORKERS, timeout=30))
            assert {row["evidence"]["status"] for row in bench.rows()} == {"unknown"}
        with monkeypatch.context() as patch:
            # So a later review does not wait at all.
            patch.setattr(bench.runtime._checked, "wait_for", lambda *_args, **_more: pytest.fail("waited again"))
            [first, *_rest] = bench.rows()
            bench.runtime.decide({"id": first["id"], "state": "kept"})
            bench.turn(session="later")
            bench.refresh()
            report = bench.runtime.report({})
            assert (report["kept"], report["sessions"]) == (1, EVIDENCE_WORKERS + 3)
        assert len(asked) == EVIDENCE_WORKERS, "a held folder keeps one thread, and there are only so many"
    finally:
        answered.set()
    with bench.runtime._checked:
        assert bench.runtime._checked.wait_for(lambda: bench.runtime._checkers == 0, timeout=30)
    monkeypatch.setattr("jrbar.outcome_runtime.EVIDENCE_BUDGET_SECONDS", 30.0)
    assert {row["evidence"]["status"] for row in bench.rows()} == {"ready"}


def test_only_the_review_looks_inside_a_folder(bench, monkeypatch):
    folder = bench.root / "Documents" / "project"
    (folder / ".git").mkdir(parents=True)
    (folder / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    touched = []

    def watched(module, name):
        real = getattr(module, name)

        def call(path, *args, **kwargs):
            if str(folder) in str(path):
                touched.append(name)
            return real(path, *args, **kwargs)
        monkeypatch.setattr(module, name, call)

    for name in ("stat", "lstat", "scandir", "listdir", "open"):
        watched(os, name)
    watched(io, "open")
    watched(builtins, "open")
    watched(subprocess, "Popen")

    bench.evidence = commit_evidence
    bench.enable()
    bench.turn()
    snapshot, roster = bench.hooks.monitor.snapshot(), [listed(bench, cwd=str(folder), project=None)]
    touched.clear()
    bench.runtime = bench.open()
    bench.refresh(snapshot)  # The first write after a start opens the store.
    bench.refresh(snapshot)
    report = bench.runtime.report({"rows": True}, roster=roster)
    assert [row["project"] for row in report["projects"]] == ["project"]
    bench.runtime.decide({"id": report["rows"][0]["id"], "state": "unreviewed"})
    bench.runtime.configure({"retention_days": 90})
    assert touched == []
    bench.rows(roster=roster)
    assert "scandir" in touched


def test_an_unanswered_session_leaves_the_review_after_seven_days_and_is_still_counted(bench):
    bench.enable()
    bench.turn(session="old")
    bench.refresh()
    bench.hooks.tick(7 * 86_400 - 1)
    assert len(bench.runtime.review({})["rows"]) == 1
    bench.hooks.tick(1)
    assert bench.runtime.review({})["rows"] == []
    [row] = bench.rows()
    assert (row["state"], row["waiting"]) == ("unreviewed", False)
    report = bench.runtime.report({"days": 30})
    assert (report["sessions"], report["unreviewed"]) == (1, 1)
    bench.runtime.decide({"id": row["id"], "state": "kept"})
    assert bench.runtime.report({"days": 30})["kept"] == 1, "a late answer still counts"


def test_the_report_names_projects_and_never_a_title_or_a_session(bench):
    bench.enable()
    bench.turn()
    bench.refresh()
    report = bench.runtime.report({"rows": True}, roster=[listed(bench)])
    assert [row["project"] for row in report["projects"]] == ["demo"]
    assert "parser" not in json.dumps(report) and "claude:session" not in json.dumps(report)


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


# The commands, through a real server on a temporary socket.


@pytest.fixture
def daemon(bench, short_tmp_path, monkeypatch):
    monkeypatch.setattr(core_runtime, "default_state_dir", lambda *_: bench.root / "state")
    controller = SimpleNamespace(
        _core_log=bench.logs.append, _core_lock=threading.Lock(), last_snapshot=None,
        _core_documents={"state": {"sessions": [listed(bench)]}},
        ensure_activity_ledger=lambda: SimpleNamespace(entries=(), last_seen_epoch=0.0),
    )
    bench.runtime = core_runtime._outcomes(controller)
    bench.runtime._clock = lambda: bench.hooks.wall
    router = CommandRouter()
    for name in COMMANDS:
        spec = core_runtime._MAIN_THREAD_COMMANDS[name]
        assert spec.main_thread is False
        router.register(name, lambda args, spec=spec: spec.handler(controller, args))
    server = CoreServer(
        dispatch=router, initial_documents=lambda: [], socket_path=short_tmp_path / "core.sock",
        core_version="0.0.0-test", log=bench.logs.append,
        authority=CoreAuthority(SECRET, wait=lambda _seconds: None),
    )
    server.start()
    peers = []

    def connect(*, trusted):
        peer = _Peer(server.socket_path)
        peers.append(peer)
        if trusted:
            assert peer.authenticate(SECRET)["ok"]
        return peer

    try:
        yield SimpleNamespace(connect=connect)
    finally:
        for peer in peers:
            peer.close()
        server.stop()


def ok(reply):
    assert reply["ok"], reply
    return reply["result"]


def test_a_stranger_reads_totals_and_nothing_else(bench, daemon):
    stranger = daemon.connect(trusted=False)
    assert "outcomes" in stranger.until("hello")["capabilities"]
    assert ok(stranger.call("outcomes_report"))["sessions"] == 0
    for name in COMMANDS[1:]:
        assert stranger.call(name, {"enabled": True})["error"]["code"] == "unauthenticated"
    assert list((bench.root / "state").iterdir()) == []


def test_a_person_turns_it_on_answers_and_undoes_over_the_socket(bench, daemon):
    app, stranger = daemon.connect(trusted=True), daemon.connect(trusted=False)
    assert ok(app.call("outcomes_configure", {"enabled": True})) == {"enabled": True, "retention_days": 30}
    bench.turn()
    bench.refresh()
    [row] = ok(app.call("outcomes_review"))["rows"]
    assert (row["state"], row["waiting"], row["title"]) == ("unreviewed", True, "Fix the parser")
    assert ok(app.call("outcomes_decide", {"id": row["id"], "state": "kept"})) == {"ok": True}
    assert ok(app.call("outcomes_review"))["rows"] == []
    shared = ok(stranger.call("outcomes_report", {"rows": True}))
    assert (shared["kept"], shared["unreviewed"], shared["rows"][0]["state"]) == (1, 0, "kept")
    assert "Fix the parser" not in json.dumps(shared)
    ok(app.call("outcomes_decide", {"id": row["id"], "state": "unreviewed"}))
    [back] = ok(app.call("outcomes_review"))["rows"]
    assert back == row


def test_refusals_carry_the_protocol_codes_and_change_nothing(bench, daemon):
    app = daemon.connect(trusted=True)
    decision = {"id": "missing", "state": "kept"}
    assert app.call("outcomes_decide", decision)["error"]["code"] == "disabled"
    before = ok(app.call("outcomes_configure", {"enabled": True}))
    for name, args, code in (
        ("outcomes_decide", decision, "not_found"),
        ("outcomes_decide", {**decision, "state": "accepted"}, "invalid_value"),
        ("outcomes_decide", {"id": "missing"}, "invalid_args"),
        ("outcomes_configure", {"retention_days": 8}, "invalid_value"),
        ("outcomes_configure", {"enabled": 1}, "invalid_args"),
        ("outcomes_report", {"days": 0}, "invalid_args"),
        ("outcomes_report", {"rows": 1}, "invalid_args"),
        ("outcomes_review", {"all": 1}, "invalid_args"),
    ):
        assert app.call(name, args)["error"]["code"] == code, (name, args)
    assert ok(app.call("outcomes_configure")) == before
