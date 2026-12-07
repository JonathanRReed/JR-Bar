"""A failed live write keeps its place in provider event order."""

import json
import os
import threading

import pytest

from jrbar import hook, hook_ingress
from jrbar.collector import LiveAgentMonitor
from jrbar.hook_dedupe import ResidentDeduplicators
from jrbar.hook_ingress import AppOwnedHookIngressProcessor, HookIngressRequest, HookIngressService
from jrbar.hook_pending import orphaned_drain_files, request_from_pending_line
from jrbar.operator_state import BootIdentifier, ClockSample, RequestPhase, TransitionKind, WorkLifecycle


@pytest.mark.parametrize("routed", [False, True])
def test_a_live_ask_keeps_its_receive_time_alone_or_in_a_batch(tmp_path, monkeypatch, routed):
    now = 1796572800.0
    monkeypatch.setattr(hook_ingress, "_shim_hook_owner", lambda _request: "claude")
    monkeypatch.setattr(hook_ingress, "_native_hook_covers", lambda *_: False)
    seen = []
    for batched in (False, True):
        root = tmp_path / str(batched)
        root.mkdir(mode=0o700)
        log = root / "claude.jsonl"
        monitor = LiveAgentMonitor(clock_sampler=lambda: ClockSample(now, 100, BootIdentifier("fixture")))
        resident = ResidentDeduplicators()
        processor = AppOwnedHookIngressProcessor(
            lambda hint: monitor.reconcile_refresh_hint(hint, log_path=log),
            lambda hint, line: monitor.reconcile_appended_line(hint, line, log_path=log),
            resident, root,
        )

        def request(event, session, received, **fields):
            provider = "codex" if routed else "claude"
            return HookIngressRequest(provider, str(root / f"{provider}.jsonl"), json.dumps(dict(
                hook_event_name=event, session_id=session, **fields,
            )), received_at_epoch=received)

        try:
            processor(request("UserPromptSubmit", "s1", now - 2, prompt="Example"))
            ask = request("PermissionRequest", "s1", now - 1, tool_name="Read",
                          tool_use_id="fixture-call", logged_at=hook.hook_logged_at(now - 60))
            if batched:
                processor.process_batch(
                    (ask, request("UserPromptSubmit", "s2", now, prompt="Example")),
                    admitted_times=(now, now),
                )
            else:
                processor(ask, admitted_at=now)
            opened, = monitor.operator_state.requests
            assert opened.phase is RequestPhase.LIVE_UNACKNOWLEDGED
            assert opened.opened_at_epoch == now - 1
            seen.append(opened.key)
        finally:
            resident.close()
    assert seen[0] == seen[1]


@pytest.mark.parametrize(("provider", "event", "extra"), [
    ("claude", "PermissionRequest", {"tool_name": "Read", "tool_use_id": "request"}),
    ("claude", "PermissionRequest", {"tool_name": "Read", "tool_use_id": "request", "_fixture_new_turn": True}),
    ("claude", "Notification", {"notification_type": "permission_prompt"}),
    ("claude", "PreToolUse", {"tool_name": "Read", "tool_use_id": "tool"}),
    ("claude", "PostToolUse", {"tool_name": "Read", "tool_use_id": "tool"}),
    ("claude", "UserPromptSubmit", {}),
    ("claude", "SessionStart", {}),
    ("claude", "SessionEnd", {}),
    ("claude", "Stop", {}),
    ("claude", "Notification", {"notification_type": "fixture_unknown"}),
    ("codex", "PreToolUse", {"tool_name": "Read", "tool_use_id": "tool"}),
    ("codex", "UserPromptSubmit", {}),
    ("codex", "SessionEnd", {}),
])
def test_failed_live_hook_retries_with_its_admission_timestamp(tmp_path, monkeypatch, provider, event, extra):
    extra = dict(extra)
    new_turn = extra.pop("_fixture_new_turn", False)
    path = tmp_path / f"{provider}.jsonl"
    clock = [1796572800.123456]
    original = clock[0]
    logged_at = hook.hook_logged_at
    monkeypatch.setattr(hook, "hook_logged_at", lambda epoch=None: logged_at(clock[0] if epoch is None else epoch))
    monkeypatch.setattr("time.time", lambda: clock[0])
    hold = threading.Event()
    resident = ResidentDeduplicators()
    receipts = []
    monitor = LiveAgentMonitor(clock_sampler=lambda: ClockSample(clock[0], 100, BootIdentifier("fixture-boot")))
    write = os.write
    failing = [True]

    def refuse_retry_record(fd, data):
        if failing[0] and path.exists() and os.fstat(fd).st_ino == path.stat().st_ino:
            if b"retry-token" in bytes(data) or bytes(data).count(b"\n") > 1:
                raise OSError("fixture append failed")
            row = json.loads(bytes(data))
            if row.get("event_token") != "stop-token":
                raise OSError("fixture append failed")
        return write(fd, data)

    processor = AppOwnedHookIngressProcessor(
        lambda hint: monitor.reconcile_refresh_hint(hint, log_path=path),
        lambda hint, appended: monitor.reconcile_appended_line(hint, appended, log_path=path),
        resident, tmp_path,
    )
    monkeypatch.setattr(os, "write", refuse_retry_record)
    service = HookIngressService(
        process=processor, receipt_handler=receipts.append, hold_until=hold, epoch=lambda: clock[0],
    )
    try:
        def submit(name, token, data):
            request = HookIngressRequest(provider, str(path), json.dumps({
                "hook_event_name": name, "session_id": "fixture-session", "event_id": token, **data,
            }))
            assert service.submit(request).value == "accepted"

        submit(event, "retry-token", extra)
        clock[0] += 1
        stopped = clock[0]
        submit("Stop", "stop-token", {})
        clock[0] += 1
        hold.set()
        assert service.close(timeout_seconds=5)
        retry, = orphaned_drain_files(tmp_path)
        record = request_from_pending_line(retry.read_text(), log_path_for=lambda _: str(path))
        assert record is not None
        assert record.queued_at_epoch == original
        assert json.loads(path.read_text())["occurred_at_epoch"] == stopped
        failing[0] = False
        clock[0] += 10
        if new_turn:
            processor(HookIngressRequest(provider, str(path), json.dumps({
                "hook_event_name": "UserPromptSubmit", "session_id": "fixture-session", "event_id": "new-turn",
            })), admitted_at=clock[0])
        processor(record)
        rows = list(map(json.loads, path.read_text().splitlines()))
        assert rows[0]["occurred_at_epoch"] == stopped
        assert rows[-1]["occurred_at_epoch"] == original
        lifecycle = WorkLifecycle.ACTIVE if new_turn else WorkLifecycle.COMPLETED
        assert monitor.operator_state.works[0].lifecycle is lifecycle
        assert all(request.phase is RequestPhase.RESOLVED for request in monitor.operator_state.requests)
        assert all(event.kind is not TransitionKind.REQUEST_OPENED for event in monitor._pending_operator_events)
    finally:
        hold.set()
        service.close(timeout_seconds=5)
        resident.close()


def _open_asks_after(tmp_path, monkeypatch, follow, extra, *, fail):
    """Open request ids after prompt, ask, one later event, and the ask's retry if its write failed."""
    tmp_path.mkdir()
    path = tmp_path / "claude.jsonl"
    clock = [1796572800.123456]
    logged_at = hook.hook_logged_at
    monkeypatch.setattr(hook, "hook_logged_at", lambda epoch=None: logged_at(clock[0] if epoch is None else epoch))
    monkeypatch.setattr("time.time", lambda: clock[0])
    hold = threading.Event()
    resident = ResidentDeduplicators()
    monitor = LiveAgentMonitor(clock_sampler=lambda: ClockSample(clock[0], 100, BootIdentifier("fixture-boot")))
    write = os.write
    failing = [fail]

    def refuse_the_ask(fd, data):
        if failing[0] and path.exists() and os.fstat(fd).st_ino == path.stat().st_ino:
            if b"ask-token" in bytes(data) or bytes(data).count(b"\n") > 1:
                raise OSError("fixture append failed")
        return write(fd, data)

    processor = AppOwnedHookIngressProcessor(
        lambda hint: monitor.reconcile_refresh_hint(hint, log_path=path),
        lambda hint, appended: monitor.reconcile_appended_line(hint, appended, log_path=path),
        resident, tmp_path,
    )
    monkeypatch.setattr(os, "write", refuse_the_ask)
    service = HookIngressService(
        process=processor, receipt_handler=lambda receipt: None, hold_until=hold, epoch=lambda: clock[0],
    )
    path.touch(mode=0o600)
    try:
        def submit(name, token, data):
            request = HookIngressRequest("claude", str(path), json.dumps({
                "hook_event_name": name, "session_id": "fixture-session", "event_id": token,
                "cwd": "/tmp/fixture", "transcript_path": "/tmp/fixture.jsonl", **data,
            }))
            assert service.submit(request).value == "accepted"

        submit("UserPromptSubmit", "prompt-token", {"prompt": "fixture"})
        clock[0] += 1
        submit("PermissionRequest", "ask-token", {
            "tool_name": "Bash", "tool_use_id": "ask-tool", "tool_input": {"command": "ls"},
        })
        clock[0] += 1
        submit(follow, "follow-token", extra)
        clock[0] += 1
        hold.set()
        assert service.close(timeout_seconds=5)
        if fail:
            retry, = orphaned_drain_files(tmp_path)
            record = request_from_pending_line(retry.read_text(), log_path_for=lambda _: str(path))
            assert record is not None
            failing[0] = False
            clock[0] += 10
            processor(record)
        return sorted(
            str(request.key.request_id.value)
            for request in monitor.operator_state.requests
            if request.phase is not RequestPhase.RESOLVED
        )
    finally:
        hold.set()
        service.close(timeout_seconds=5)
        resident.close()


@pytest.mark.parametrize(("follow", "extra"), [
    ("PreToolUse", {"tool_name": "Read", "tool_use_id": "other-tool"}),
    ("PostToolUse", {"tool_name": "Read", "tool_use_id": "other-tool"}),
    ("Notification", {"notification_type": "permission_prompt", "message": "fixture needs permission"}),
    ("Notification", {"notification_type": "idle_prompt"}),
    ("SubagentStop", {"agent_id": "sub-1"}),
    ("PreToolUse", {
        "tool_name": "Read", "tool_use_id": "sub-tool", "agent_id": "sub-1", "agent_type": "general-purpose",
    }),
])
def test_a_retried_ask_stays_open_while_its_turn_is_still_running(tmp_path, monkeypatch, follow, extra):
    """A later event that does not end the turn must not hide an ask whose write was retried."""
    written = _open_asks_after(tmp_path / "written", monkeypatch, follow, extra, fail=False)
    retried = _open_asks_after(tmp_path / "retried", monkeypatch, follow, extra, fail=True)
    assert written, "the fixture ask should be open when its write succeeds"
    assert retried == written
