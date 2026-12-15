"""Outcome capture and its four socket commands, on synthetic hook events.

The monitor, the store, the report and the socket server are the real ones. The
home, the state directory and the socket are temporary.
"""

import dataclasses
import json
import sqlite3
from datetime import timedelta
from types import SimpleNamespace

import pytest

from jrbar import core_runtime
from jrbar.cloud_ingest import CloudAgentEvent, hook_event_from_cloud_event
from jrbar.collector import LiveAgentMonitor
from jrbar.core_auth import CoreAuthority
from jrbar.core_server import CommandError, CommandRouter, CoreServer
from jrbar.models import AgentMode
from jrbar.outcome_runtime import MAX_PENDING, OutcomeRuntime, finished_work
from tests.hook_sequence import HookSequence
from tests.test_core_auth import SECRET, _Peer

COMMANDS = ("outcomes_report", "outcomes_review", "outcomes_configure", "outcomes_decide")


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
        self.tokens = None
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
            tokens=lambda *bounds: self.tokens(*bounds) if self.tokens else (None, "disabled"),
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
        self.runtime.configure({"enabled": True, "timezone": "UTC"})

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

    def rows(self):
        return self.runtime.report({"rows": True, "days": 7}, private=True)["rows"]

    def counts(self):
        return [(row["provider"], row["attempts"], row["children"]) for row in self.rows()]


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
    report = bench.runtime.report({}, private=False)
    assert report["enabled"] is False and report["summary"]["eligible"] == 0
    assert list((bench.root / "state").iterdir()) == []


def test_only_work_finished_after_tracking_went_on_is_recorded(bench):
    bench.turn(session="before")
    bench.refresh()
    bench.enable()
    bench.refresh()
    assert bench.rows() == []
    bench.turn(session="after")
    bench.refresh()
    assert bench.counts() == [("claude", 1, 0)]
    bench.hooks.tick(1)
    bench.runtime.configure({"delete": True})
    bench.refresh()
    assert bench.rows() == [], "deleting the records must not bring the same completion back"


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_one_completion_is_one_task_through_refreshes_notes_teardown_and_restart(bench, provider):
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
    assert bench.counts() == [(provider, 1, 0)]
    bench.turn(provider)
    bench.refresh()
    assert len(bench.rows()) == 2, "the next turn is its own task"


def test_a_session_that_ends_without_a_stop_is_not_a_task(bench):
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
    assert [row["completed_at"] for row in bench.rows()] == [stopped_at]


def test_workers_count_with_their_main_session_and_never_alone(bench):
    bench.enable()
    bench.event("UserPromptSubmit", prompt="synthetic")
    bench.event("SubagentStart", agent_id="kid1", agent_type="synthetic")
    bench.event("SubagentStart", agent_id="kid2", agent_type="synthetic")
    bench.event("SubagentStop", agent_id="kid1")
    bench.refresh()
    assert bench.rows() == []
    bench.event("SubagentStop", agent_id="kid2")
    bench.event("Stop")
    bench.refresh()
    bench.refresh()
    assert bench.counts() == [("claude", 1, 2)]
    bench.restart()
    bench.refresh()
    assert bench.counts() == [("claude", 1, 2)]


def test_a_worker_that_leaves_the_roster_before_its_main_session_stops_still_counts(bench):
    bench.enable()
    bench.event("UserPromptSubmit", prompt="synthetic")
    bench.event("SubagentStart", agent_id="kid1", agent_type="synthetic")
    bench.event("SubagentStop", agent_id="kid1")
    bench.refresh()
    for _ in range(5):
        bench.hooks.tick(900)
        bench.event("PreToolUse", tool_name="Read", tool_input={})
        bench.refresh()
    assert all("kid1" not in row.agent_id for row in bench.hooks.monitor.snapshot().statuses)
    bench.event("Stop")
    bench.refresh()
    assert bench.counts() == [("claude", 1, 1)]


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
        bench.runtime.report({}, private=False)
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


# The token total.


def test_the_token_total_covers_the_report_dates_and_is_null_unless_ready(bench):
    asked = []

    def tokens(start, end, now):
        asked.append((start, end, now))
        return 1234, "ready"

    bench.tokens = tokens
    bench.runtime.configure({"timezone": "America/Chicago"})
    report = bench.runtime.report({"start": "2026-11-01", "end": "2026-11-01"}, private=False)
    assert report["resources"] == {"processed_tokens": 1234, "status": "ready"}
    [(start, end, _now)] = asked
    assert end - start == 25 * 3600, "the day the clocks go back has 25 hours"

    bench.tokens = lambda *_bounds: (1234, "stale")
    assert bench.runtime.report({}, private=False)["resources"] == {"processed_tokens": None, "status": "stale"}

    def broken(*_bounds):
        raise RuntimeError("synthetic")

    bench.tokens = broken
    assert bench.runtime.report({}, private=False)["resources"] == {"processed_tokens": None, "status": "unavailable"}


# The commands, through a real server on a temporary socket.


@pytest.fixture
def daemon(bench, short_tmp_path, monkeypatch):
    monkeypatch.setattr(core_runtime, "default_state_dir", lambda *_: bench.root / "state")
    controller = SimpleNamespace(
        settings=SimpleNamespace(token_history_enabled=False), _core_log=bench.logs.append,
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
    report = ok(stranger.call("outcomes_report"))
    assert report["resources"] == {"processed_tokens": None, "status": "disabled"}
    for name in COMMANDS[1:]:
        assert stranger.call(name, {"enabled": True})["error"]["code"] == "unauthenticated"
    assert stranger.call("outcomes_report", {"queue": True})["error"]["code"] == "invalid_args"
    assert list((bench.root / "state").iterdir()) == []


def test_a_person_turns_it_on_reviews_and_undoes_over_the_socket(bench, daemon):
    app, stranger = daemon.connect(trusted=True), daemon.connect(trusted=False)
    assert ok(app.call("outcomes_configure", {"enabled": True, "timezone": "UTC"})) == {
        "enabled": True, "retention_days": 30, "timezone": "UTC"}
    bench.turn()
    bench.refresh()

    [row] = ok(app.call("outcomes_review", {"queue": True}))["rows"]
    assert row["state"] == "unreviewed" and row["alias"] is None and row["history"] == []
    decision = {
        "id": row["id"], "revision": row["revision"], "action": "accept", "minutes": 12, "alias": "synthetic name"}
    assert ok(app.call("outcomes_decide", decision)) == {"ok": True}
    assert app.call("outcomes_decide", decision)["error"]["code"] == "conflict"

    [kept] = ok(app.call("outcomes_review", {"rows": True}))["rows"]
    assert (kept["state"], kept["alias"], kept["minutes"]) == ("accepted", "synthetic name", 12)
    shared = ok(stranger.call("outcomes_report", {"rows": True}))
    assert shared["summary"]["accepted"] == 1 and shared["total"] == 1
    assert not {"alias", "history"} & set(shared["rows"][0])
    assert "synthetic name" not in json.dumps(shared)

    undo = {"id": kept["id"], "revision": kept["revision"], "action": "undo"}
    assert ok(app.call("outcomes_decide", undo)) == {"ok": True}
    assert ok(stranger.call("outcomes_report"))["summary"]["unreviewed"] == 1


def test_refusals_carry_the_protocol_codes_and_change_nothing(bench, daemon):
    app = daemon.connect(trusted=True)
    decision = {"id": "missing", "revision": 1, "action": "accept"}
    assert app.call("outcomes_decide", decision)["error"]["code"] == "disabled"
    before = ok(app.call("outcomes_configure", {"enabled": True, "timezone": "UTC"}))
    for name, args, code in (
        ("outcomes_decide", decision, "not_found"),
        ("outcomes_decide", {**decision, "action": "approve"}, "invalid_args"),
        ("outcomes_decide", {**decision, "minutes": 1441}, "invalid_value"),
        ("outcomes_configure", {"retention_days": 8}, "invalid_value"),
        ("outcomes_configure", {"enabled": 1}, "invalid_args"),
        ("outcomes_report", {"days": 0}, "invalid_args"),
        ("outcomes_report", {"start": "2026-12-01"}, "invalid_args"),
        ("outcomes_review", {"limit": 101}, "invalid_args"),
    ):
        assert app.call(name, args)["error"]["code"] == code, (name, args)
    assert ok(app.call("outcomes_configure")) == before
