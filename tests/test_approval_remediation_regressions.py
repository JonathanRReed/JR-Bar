"""Defensive regression tests for approval identity, delivery, replay, backlog, and HTTP revocation."""

from __future__ import annotations

import json
import socket
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from jrbar import answer_local, core_runtime
from jrbar.answer_decisions import (
    DecisionBroker,
    DecisionVerb,
    answer_through_decision_lane,
    decision_document,
    permission_facts,
)
from jrbar.answer_local import AnswerHostFacts, AnswerRefusal, LocalAnswerDelivery, plan_local_reply
from jrbar.answer_surfaces import SurfaceRecorder
from jrbar.collector import LiveAgentMonitor
from jrbar.core_projection import ask_document
from jrbar.core_server import CommandError
from jrbar.daemon_controller import StatusBarController
from jrbar.hook import process_hook_payload
from jrbar.hook_ingress import AppOwnedHookIngressProcessor
from jrbar.hook_ingress_protocol import HookIngressRequest
from jrbar.hook_pending import PendingHookDrainer
from jrbar.operator_state import BootIdentifier, ClockSample, RequestPhase
from jrbar.providers import negotiated_provider_sources
from jrbar.serve import create_serve_server
from jrbar.serve_answers import ControllerAnswers, CoreSocketAnswers, ServeAnswerRefused
from tests.test_answer_decisions import _broker, _Journal, _park_and_serve
from tests.test_answer_surfaces import GHOSTTY_CODEX, FakeRunner
from tests.test_serve_answers import _Connection, _Controller


def _claude_source_and_contract():
    source = next(item for item in negotiated_provider_sources() if item.source_key.provider_id == "claude")
    return source.source_key, source.contract


def _run_hook(monitor: LiveAgentMonitor, log: Path, payload: dict[str, object], at: float) -> None:
    from jrbar.hook import hook_logged_at

    process_hook_payload(
        "claude",
        log,
        json.dumps(payload),
        logged_at=hook_logged_at(at),
        refresh_hint_handler=lambda hint: monitor.reconcile_refresh_hint(hint, log_path=log),
    )


# --- Row 2: Reused permission IDs let stale approvals authorize new calls ---


def test_row2_unkeyed_repeated_calls_distinct_by_cwd_and_episode(tmp_path: Path) -> None:
    now = [1_796_572_800.0]
    boot = BootIdentifier("boot:row2")
    log = tmp_path / "claude.jsonl"
    monitor = LiveAgentMonitor(clock_sampler=lambda: ClockSample(now[0], now[0] - 1_796_572_000.0, boot))
    source_key, contract = _claude_source_and_contract()

    def ask_card(broker: DecisionBroker):
        snap = monitor.snapshot()
        (status,) = snap.statuses
        doc = ask_document(
            status,
            snap.operator_state,
            with_session=True,
            answer_contracts={source_key: contract},
            has_answer_handler=lambda _: True,
            host_bundle_ids=frozenset({"com.apple.Terminal"}),
            decision_lane=broker,
            now=now[0],
        )
        ctrl = SimpleNamespace(
            last_snapshot=snap,
            current_operator_state=snap.operator_state,
            refresh_=lambda _sender: None,
        )
        return ctrl, status, doc

    # Part A: Same command in two different working directories gets distinct derived request IDs.
    ask_a_payload = {
        "hook_event_name": "PermissionRequest",
        "session_id": "sess-row2",
        "tool_name": "Bash",
        "tool_input": {"command": "npm test"},
        "cwd": "/synthetic/workspace-a",
    }
    ask_b_diff_cwd_payload = {
        "hook_event_name": "PermissionRequest",
        "session_id": "sess-row2",
        "tool_name": "Bash",
        "tool_input": {"command": "npm test"},
        "cwd": "/synthetic/workspace-b",
    }
    facts_a = permission_facts("claude", json.dumps(ask_a_payload))
    facts_b_cwd = permission_facts("claude", json.dumps(ask_b_diff_cwd_payload))
    assert facts_a is not None and facts_b_cwd is not None
    assert facts_a.request_id != facts_b_cwd.request_id

    # Part B: Same command in the SAME working directory across two invocations gets distinct episode pins.
    now[0] += 1.0
    _run_hook(
        monitor,
        log,
        {"hook_event_name": "PreToolUse", "session_id": "sess-row2", "tool_name": "Bash", "tool_use_id": "call-a"},
        now[0],
    )
    now[0] += 1.0
    _run_hook(monitor, log, ask_a_payload, now[0])
    broker = _broker()
    _ctrl_a, _status_a, card_a = ask_card(broker)
    request_a = monitor.operator_state.requests[0]
    assert card_a["request"] is not None

    # Invocation A finishes.
    now[0] += 1.0
    _run_hook(monitor, log, {"hook_event_name": "Stop", "session_id": "sess-row2"}, now[0])

    # Invocation B repeats the identical command in the same cwd.
    now[0] += 1.0
    _run_hook(
        monitor,
        log,
        {"hook_event_name": "PreToolUse", "session_id": "sess-row2", "tool_name": "Bash", "tool_use_id": "call-b"},
        now[0],
    )
    now[0] += 1.0
    _run_hook(monitor, log, ask_a_payload, now[0])

    ctrl_b, status_b, card_b = ask_card(broker)
    assert card_b["request"] is not None
    assert card_b["request"] != card_a["request"]

    # Park invocation B on the decision broker; answering with A's stale pin must refuse stale_request.
    journal = _Journal()
    _slot, received, thread = _park_and_serve(broker, facts_a)
    try:
        with pytest.raises(CommandError) as refused:
            answer_through_decision_lane(
                ctrl_b,
                status_b,
                {"session": status_b.agent_id, "decision": "approve", "request": card_a["request"]},
                journal_for=lambda _c: journal,
                on_main=lambda fn: fn(),
                broker=broker,
            )
        assert refused.value.code == "stale_request"
        assert received == []

        # Final liveness predicate also rejects request A against state holding B.
        fake_daemon = SimpleNamespace(current_operator_state=ctrl_b.current_operator_state)
        assert StatusBarController._request_still_live(fake_daemon, request_a, 0) is False

        # Valid control: answering with B's current pin delivers cleanly.
        reply = answer_through_decision_lane(
            ctrl_b,
            status_b,
            {"session": status_b.agent_id, "decision": "approve", "request": card_b["request"]},
            journal_for=lambda _c: journal,
            on_main=lambda fn: fn(),
            broker=broker,
        )
        assert reply is not None and reply["answered"] is True
    finally:
        broker.release_all()
        thread.join(2.0)
    assert received == [decision_document("claude", DecisionVerb.ALLOW)]


# --- Row 23: Unproven Ghostty recordings now authorize terminal input ---


def test_row23_ghostty_recording_enforces_unique_directory_and_preserves_proven_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(answer_local, "process_cwd", lambda _pid: "/Users/me/repo")
    host_facts = AnswerHostFacts(
        session_pid=500,
        session_alive=True,
        session_tty="/dev/ttys004",
        expected_bundle_ids=frozenset({"com.mitchellh.ghostty"}),
        frontmost_bundle_id="com.mitchellh.ghostty",
        frontmost_pid=200,
        frontmost_ancestor_of_session=True,
        focused_tab_tty=None,
        accessibility_trusted=True,
    )
    payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "s-1", "cwd": "/Users/me/repo"})

    # Case 1: Ambiguous directory at SessionStart (agent in T1, unrelated shell T2 focused in same cwd)
    # must NOT record T2, and delivery stays refused even if only T2 remains later.
    ambiguous_recorder = SurfaceRecorder(
        path=tmp_path / "surfaces-ambiguous.json",
        runner=FakeRunner(
            focused="T2\t/Users/me/repo",
            ghostty_terminals="T1\t/Users/me/repo\tcodex\nT2\t/Users/me/repo\tzsh\n",
        ),
        process_table=lambda: GHOSTTY_CODEX,
        synchronous=True,
    )
    assert ambiguous_recorder.note_session_start("codex", payload, 500)
    assert ambiguous_recorder.recorded("codex", "s-1") is None
    assert ambiguous_recorder.recorded_proven("codex", "s-1") is None
    assert ambiguous_recorder.recorded_host("codex", "s-1") == "com.mitchellh.ghostty"

    sole_t2 = FakeRunner(focused="T2\t/Users/me/repo", ghostty_terminals="T2\t/Users/me/repo\tzsh\n")
    verdict = answer_local.ghostty_focused_surface_proven(
        500, sole_t2, provider="codex", agent_id="codex:session:s-1", recorder=ambiguous_recorder
    )
    assert verdict is None
    with pytest.raises(AnswerRefusal) as refused:
        plan_local_reply(
            provider="codex",
            reply_text="synthetic reply",
            ask_live=True,
            facts=replace(host_facts, focused_surface_proven=verdict),
        )
    assert refused.value.code == "not_frontmost"

    # Sibling with unknown working directory at recording time is also ambiguous.
    unknown_sibling_recorder = SurfaceRecorder(
        path=tmp_path / "surfaces-unknown-sibling.json",
        runner=FakeRunner(
            focused="T2\t/Users/me/repo",
            ghostty_terminals="T1\t\tcodex\nT2\t/Users/me/repo\tzsh\n",
        ),
        process_table=lambda: GHOSTTY_CODEX,
        synchronous=True,
    )
    assert unknown_sibling_recorder.note_session_start("codex", payload, 500)
    assert unknown_sibling_recorder.recorded("codex", "s-1") is None

    # Case 2: A legacy previously-unproven record on disk (no ghostty_surface_proven marker)
    # is never accepted for terminal delivery, even if only one terminal is currently in cwd.
    legacy_path = tmp_path / "surfaces-legacy.json"
    legacy_path.write_text(
        json.dumps(
            {
                "version": 1,
                "surfaces": {
                    "codex\x1fs-1": {
                        "host_bundle": "com.mitchellh.ghostty",
                        "ghostty_terminal": "T2",
                        "cwd": "/Users/me/repo",
                        "recorded_at": time.time(),
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    legacy_path.chmod(0o600)
    legacy_recorder = SurfaceRecorder(path=legacy_path, runner=FakeRunner(), synchronous=True)
    assert legacy_recorder.recorded_host("codex", "s-1") == "com.mitchellh.ghostty"
    assert legacy_recorder.recorded("codex", "s-1") is None
    assert legacy_recorder.recorded_proven("codex", "s-1") is None
    assert (
        answer_local.ghostty_focused_surface_proven(
            500, sole_t2, provider="codex", agent_id="codex:session:s-1", recorder=legacy_recorder
        )
        is None
    )

    # Case 3: Target proven unique at recording time (T1 alone in /Users/me/repo) preserves
    # delivery when T1 is focused even after a sibling shell T2 later opens in /Users/me/repo,
    # while focusing the sibling shell T2 is refused as other_surface.
    proven_path = tmp_path / "surfaces-proven.json"
    proven_recorder = SurfaceRecorder(
        path=proven_path,
        runner=FakeRunner(
            focused="T1\t/Users/me/repo",
            ghostty_terminals="T1\t/Users/me/repo\tcodex\nT9\t/tmp\tzsh\n",
        ),
        process_table=lambda: GHOSTTY_CODEX,
        synchronous=True,
    )
    assert proven_recorder.note_session_start("codex", payload, 500)
    reloaded_proven = SurfaceRecorder(path=proven_path, runner=FakeRunner(), synchronous=True)
    assert reloaded_proven.recorded_proven("codex", "s-1") == "T1"

    both_open_t1_focused = FakeRunner(
        focused="T1\t/Users/me/repo",
        ghostty_terminals="T1\t/Users/me/repo\tcodex\nT2\t/Users/me/repo\tzsh\n",
    )
    proven = answer_local.ghostty_focused_surface_proven(
        500, both_open_t1_focused, provider="codex", agent_id="codex:session:s-1", recorder=reloaded_proven
    )
    assert proven is True
    plan = plan_local_reply(
        provider="codex",
        reply_text="synthetic reply",
        ask_live=True,
        facts=replace(host_facts, focused_surface_proven=proven),
    )
    assert plan.text == "synthetic reply"

    both_open_t2_focused = FakeRunner(
        focused="T2\t/Users/me/repo",
        ghostty_terminals="T1\t/Users/me/repo\tcodex\nT2\t/Users/me/repo\tzsh\n",
    )
    other = answer_local.ghostty_focused_surface_proven(
        500, both_open_t2_focused, provider="codex", agent_id="codex:session:s-1", recorder=reloaded_proven
    )
    assert other is False
    with pytest.raises(AnswerRefusal) as sibling_refused:
        plan_local_reply(
            provider="codex",
            reply_text="synthetic reply",
            ask_live=True,
            facts=replace(host_facts, focused_surface_proven=other),
        )
    assert sibling_refused.value.code == "not_frontmost"


# --- Row 59: Fresh hook replays can revive resolved approval requests ---


def test_row59_recent_spooled_replay_cannot_revive_resolved_or_stopped_ask(tmp_path: Path) -> None:
    now = time.time()
    log = tmp_path / "claude.jsonl"
    monitor = LiveAgentMonitor()
    processor = AppOwnedHookIngressProcessor(
        lambda hint: monitor.reconcile_refresh_hint(hint, log_path=log),
        confine_to=tmp_path,
    )

    def submit(payload: dict[str, object], *, queued_at: float | None = None) -> None:
        processor(
            HookIngressRequest("claude", str(log), json.dumps(payload), queued_at_epoch=queued_at),
            admitted_at=now if queued_at is None else None,
        )

    # Regression 1: keyed PostToolUse resolved at now, followed by older spooled PermissionRequest.
    submit(
        {
            "hook_event_name": "PostToolUse",
            "session_id": "s-keyed",
            "tool_name": "Bash",
            "tool_use_id": "call-59",
            "tool_input": {"command": "echo ok"},
        }
    )
    submit(
        {
            "hook_event_name": "PermissionRequest",
            "session_id": "s-keyed",
            "tool_name": "Bash",
            "tool_use_id": "call-59",
            "tool_input": {"command": "echo ok"},
        },
        queued_at=now - 30.0,
    )
    assert not any(
        req.key.work_key.work_id.value == "s-keyed" and req.phase.value.startswith("live")
        for req in monitor.operator_state.requests
    )

    # Regression 2: live Stop at now, followed by older recent spooled unkeyed PermissionRequest (not failed_live_write).
    submit({"hook_event_name": "UserPromptSubmit", "session_id": "s-stopped", "prompt": "go"}, queued_at=now - 40.0)
    submit({"hook_event_name": "Stop", "session_id": "s-stopped"})
    submit(
        {
            "hook_event_name": "PermissionRequest",
            "session_id": "s-stopped",
            "tool_name": "Bash",
            "tool_input": {"command": "echo done"},
        },
        queued_at=now - 20.0,
    )
    assert not any(
        req.key.work_key.work_id.value == "s-stopped" and req.phase.value.startswith("live")
        for req in monitor.operator_state.requests
    )

    # Valid control: recent spooled PermissionRequest for a session whose turn has not ended opens live.
    submit({"hook_event_name": "UserPromptSubmit", "session_id": "s-live", "prompt": "go"}, queued_at=now - 15.0)
    submit(
        {
            "hook_event_name": "PermissionRequest",
            "session_id": "s-live",
            "tool_name": "Bash",
            "tool_input": {"command": "echo live"},
        },
        queued_at=now - 10.0,
    )
    assert any(
        req.key.work_key.work_id.value == "s-live" and req.phase is RequestPhase.LIVE_UNACKNOWLEDGED
        for req in monitor.operator_state.requests
    )


# --- Row 71: Deferred HTTP answers bypass revocation of approval access ---


def test_row71_deferred_http_answer_refused_after_revocation_and_valid_control_succeeds() -> None:
    token = "synthetic-bearer-token-row71"
    controller = _Controller(enabled=True)
    answers = ControllerAnswers(controller)
    server = create_serve_server(port=0, status_access_token=token.encode("ascii"), answers=answers)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]

    body_read_armed = threading.Event()
    arm_count = [0]
    real_arm = server.deadlines.arm

    def tracking_arm(sock):
        result = real_arm(sock)
        arm_count[0] += 1
        if arm_count[0] >= 2:
            body_read_armed.set()
        return result

    server.deadlines.arm = tracking_arm  # type: ignore[method-assign]

    def raw_post(body_bytes: bytes, *, revoke_midflight: bool) -> tuple[int, dict]:
        body_read_armed.clear()
        arm_count[0] = 0
        with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
            headers = (
                f"POST /answer HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"Authorization: Bearer {token}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(body_bytes)}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii")
            sock.sendall(headers)
            if revoke_midflight:
                # Wait for the handler to pass _answer_source() and arm the body-read deadline.
                assert body_read_armed.wait(2.0)
                controller.settings.serve_answer_enabled = False
            sock.sendall(body_bytes)
            chunks = []
            while True:
                part = sock.recv(4096)
                if not part:
                    break
                chunks.append(part)
        raw = b"".join(chunks).decode("utf-8")
        head, _, payload = raw.partition("\r\n\r\n")
        status_code = int(head.splitlines()[0].split()[1])
        return status_code, json.loads(payload)

    try:
        body = json.dumps({"session": "claude:session:a", "decision": "approve"}).encode("utf-8")

        # Valid control: while enabled, answer succeeds.
        status, doc = raw_post(body, revoke_midflight=False)
        assert status == 200 and doc["ok"] is True
        assert len(controller.sent) == 1

        # Regression: headers accepted while enabled, then revoked before body finishes.
        status, doc = raw_post(body, revoke_midflight=True)
        assert status == 403 and doc["error"]["code"] == "answering_off"
        assert len(controller.sent) == 1  # nothing dispatched after revocation
    finally:
        server.shutdown()
        server.server_close()

    # Direct revocation checks on ControllerAnswers and CoreSocketAnswers.
    with pytest.raises(ServeAnswerRefused) as ctrl_refused:
        answers.answer({"session": "claude:session:a", "decision": "approve"})
    assert ctrl_refused.value.code == "answering_off" and ctrl_refused.value.http_status == 403

    socket_conn = _Connection(settings={"document": {"serve_answer_enabled": True}})
    sock_answers = CoreSocketAnswers(Path("/tmp/synthetic-core.sock"), connect=lambda _p, **_kw: socket_conn)
    sock_server = create_serve_server(port=0, status_access_token=token.encode("ascii"), answers=sock_answers)
    sock_thread = threading.Thread(target=sock_server.serve_forever, daemon=True)
    sock_thread.start()
    sock_port = sock_server.server_address[1]
    sock_armed = threading.Event()
    sock_arms = [0]
    real_sock_arm = sock_server.deadlines.arm

    def tracking_sock_arm(sock):
        result = real_sock_arm(sock)
        sock_arms[0] += 1
        if sock_arms[0] >= 2:
            sock_armed.set()
        return result

    sock_server.deadlines.arm = tracking_sock_arm  # type: ignore[method-assign]
    try:
        # HTTP deferred revocation through CoreSocketAnswers even while the 1s read cache holds True.
        body = json.dumps({"session": "claude:session:a", "decision": "approve"}).encode("utf-8")
        with socket.create_connection(("127.0.0.1", sock_port), timeout=5.0) as sock:
            headers = (
                f"POST /answer HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{sock_port}\r\n"
                f"Authorization: Bearer {token}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii")
            sock.sendall(headers)
            assert sock_armed.wait(2.0)
            socket_conn.settings = {"document": {"serve_answer_enabled": False}}
            sock.sendall(body)
            chunks = []
            while True:
                part = sock.recv(4096)
                if not part:
                    break
                chunks.append(part)
        raw = b"".join(chunks).decode("utf-8")
        head, _, payload = raw.partition("\r\n\r\n")
        assert int(head.splitlines()[0].split()[1]) == 403
        assert json.loads(payload)["error"]["code"] == "answering_off"
        assert socket_conn.commands == []
    finally:
        sock_server.shutdown()
        sock_server.server_close()


# --- Row 81: Startup backlog exposes stale asks to terminal approval ---


def test_row81_startup_backlog_blocks_terminal_approval_until_drained(tmp_path: Path) -> None:
    now = 1_796_572_800.0
    log = tmp_path / "claude.jsonl"
    monitor = LiveAgentMonitor(clock_sampler=lambda: ClockSample(now, 100.0, BootIdentifier("boot:row81")))
    _run_hook(
        monitor,
        log,
        {
            "hook_event_name": "PermissionRequest",
            "session_id": "sess-81",
            "tool_name": "Bash",
            "tool_use_id": "call-81",
            "tool_input": {"command": "echo hi"},
        },
        now,
    )
    snap = monitor.snapshot()
    (status,) = snap.statuses
    (request,) = snap.operator_state.requests

    # Simulate startup drain hitting its budget and clearing the backlog gate.
    from jrbar.hook_pending import spool_pending_hook

    backlog_gate = threading.Event()
    backlog_gate.set()
    for i in range(4):
        assert spool_pending_hook(
            "claude",
            json.dumps({"hook_event_name": "Stop", "session_id": f"s-{i}"}),
            state_dir=tmp_path,
            now=lambda: now,
        )
    clock = [0.0]

    def slow_submit(_req: HookIngressRequest) -> None:
        clock[0] += 1.0

    drainer = PendingHookDrainer(
        slow_submit,
        state_dir=tmp_path,
        clock=lambda: clock[0],
        first_pass_budget_seconds=1.5,
        hold_live=backlog_gate.clear,
        release_live=backlog_gate.set,
    )
    assert drainer.drain_now() == 2
    assert not backlog_gate.is_set()

    controller = SimpleNamespace(
        last_snapshot=snap,
        current_operator_state=snap.operator_state,
        _core_backlog_gate=backlog_gate,
    )
    # Regression 1: _cmd_answer_ask refuses while startup backlog is catching up.
    with pytest.raises(CommandError) as refused:
        core_runtime._cmd_answer_ask(controller, {"session": status.agent_id, "decision": "approve"})
    assert refused.value.code == "stale_ask"

    # Regression 2: production freshness predicate refuses LocalAnswerDelivery while backlog is held.
    sent: list[tuple[int, int]] = []
    facts = AnswerHostFacts(
        session_pid=500,
        session_alive=True,
        session_tty="/dev/ttys004",
        expected_bundle_ids=frozenset({"com.apple.Terminal"}),
        frontmost_bundle_id="com.apple.Terminal",
        frontmost_pid=200,
        frontmost_ancestor_of_session=True,
        focused_tab_tty="/dev/ttys004",
        accessibility_trusted=True,
    )
    delivery = LocalAnswerDelivery(
        sender=lambda pid, key: sent.append((pid, key)),
        observer=lambda **_kw: facts,
    )
    outcome = delivery.deliver(
        provider="claude",
        decision="approve",
        session_pid=500,
        session_tty="/dev/ttys004",
        expected_bundle_ids=frozenset({"com.apple.Terminal"}),
        is_live=lambda: StatusBarController._request_still_live(controller, request, 0),
    )
    assert outcome.delivered is False and outcome.code == "stale_ask"
    assert sent == []

    # Valid control: once the backlog finishes draining and releases the gate, freshness passes.
    drainer._finish_first_pass()
    assert backlog_gate.is_set()
    assert StatusBarController._request_still_live(controller, request, 0) is True
    ok_outcome = delivery.deliver(
        provider="claude",
        decision="approve",
        session_pid=500,
        session_tty="/dev/ttys004",
        expected_bundle_ids=frozenset({"com.apple.Terminal"}),
        is_live=lambda: StatusBarController._request_still_live(controller, request, 0),
    )
    assert ok_outcome.delivered is True and len(sent) == 1


# --- Row 82: Truncated tool calls collide and defeat stale-approval checks ---


def test_row82_unfingerprinted_truncated_ask_is_visible_but_non_answerable(tmp_path: Path) -> None:
    now = 1_796_572_800.0
    log = tmp_path / "claude.jsonl"
    monitor = LiveAgentMonitor(clock_sampler=lambda: ClockSample(now, 100.0, BootIdentifier("boot:row82")))
    source_key, contract = _claude_source_and_contract()

    # Regression: oversized PermissionRequest with omitted tool_input and NO payload_fingerprint.
    _run_hook(
        monitor,
        log,
        {
            "hook_event_name": "PermissionRequest",
            "session_id": "sess-82",
            "tool_name": "Write",
            "payload_truncated": True,
        },
        now,
    )
    snap = monitor.snapshot()
    (status,) = snap.statuses
    (request,) = snap.operator_state.requests
    assert request.phase is RequestPhase.LIVE_UNACKNOWLEDGED
    assert request.key.request_id.value.startswith("derived:truncated:")

    doc = ask_document(
        status,
        snap.operator_state,
        with_session=True,
        answer_contracts={source_key: contract},
        has_answer_handler=lambda _: True,
        host_bundle_ids=frozenset({"com.apple.Terminal"}),
        now=now,
    )
    assert doc["answerable"] is False and doc["replyable"] is False

    controller = SimpleNamespace(last_snapshot=snap, current_operator_state=snap.operator_state)
    with pytest.raises(CommandError) as refused:
        core_runtime._cmd_answer_ask(controller, {"session": status.agent_id, "decision": "approve"})
    assert refused.value.code == "unsupported"
    assert StatusBarController._request_still_live(controller, request, 0) is False

    # Valid control: truncated PermissionRequests WITH distinct valid 16-hex fingerprints get distinct IDs.
    log2 = tmp_path / "claude-fp.jsonl"
    monitor2 = LiveAgentMonitor(clock_sampler=lambda: ClockSample(now, 100.0, BootIdentifier("boot:row82-fp")))
    _run_hook(
        monitor2,
        log2,
        {
            "hook_event_name": "PermissionRequest",
            "session_id": "sess-82-fp",
            "tool_name": "Write",
            "payload_truncated": True,
            "payload_fingerprint": "0123456789abcdef",
        },
        now,
    )
    _run_hook(
        monitor2,
        log2,
        {
            "hook_event_name": "PermissionRequest",
            "session_id": "sess-82-fp",
            "tool_name": "Write",
            "payload_truncated": True,
            "payload_fingerprint": "fedcba9876543210",
        },
        now + 1.0,
    )
    keys = {req.key.request_id.value for req in monitor2.operator_state.requests}
    assert len(keys) == 2
    assert all(not key.startswith("derived:truncated:") for key in keys)
