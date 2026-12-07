from __future__ import annotations

import json
from dataclasses import replace

import pytest

from jrbar.attention import project_attention
from jrbar.collector import LiveAgentMonitor
from jrbar.hook import hook_logged_at, process_hook_payload
from jrbar.models import AgentMode
from jrbar.operator_state import BootIdentifier, ClockSample
from jrbar.settings import AgentMonitorSettings

NOW = 1_800_000_000.0
SESSION = "11111111-1111-4111-8111-111111111111"
ASK = {"tool_name": "Bash", "tool_input": {"command": "echo fixture"}}


@pytest.fixture
def hook_session(tmp_path):
    def new(provider="claude"):
        monitor = LiveAgentMonitor(
            clock_sampler=lambda: ClockSample(NOW, 100.0, BootIdentifier("fixture")),
        )
        log = tmp_path / f"{provider}.jsonl"
        at = NOW - 20

        def send(event, session=SESSION, **fields):
            nonlocal at
            at += 1
            process_hook_payload(
                provider, log, json.dumps({
                    "hook_event_name": event, "session_id": session, "cwd": "/tmp/fixture", **fields,
                }),
                logged_at=hook_logged_at(at),
                refresh_hint_handler=lambda hint: monitor.reconcile_refresh_hint(hint, log_path=log),
            )

        send("SessionStart")
        send("UserPromptSubmit")
        return send, monitor

    return new


def _live_requests(monitor):
    return tuple(request for request in monitor.operator_state.requests if request.phase.value.startswith("live"))


@pytest.mark.parametrize("resolution", ["next_turn", "denied"])
def test_same_command_can_open_a_new_ask_after_resolution(hook_session, resolution):
    send, monitor = hook_session()
    first_call = {**ASK, "tool_use_id": "fixture-first-call"}
    send("PermissionRequest", **first_call)
    assert len(_live_requests(monitor)) == 1
    if resolution == "next_turn":
        send("PostToolUse", **first_call)
        send("Stop")
        send("UserPromptSubmit")
    else:
        send("PostToolUseFailure", **first_call, error="denied")
    assert not _live_requests(monitor)
    send("PermissionRequest", **ASK, tool_use_id="fixture-next-call")
    assert len(_live_requests(monitor)) == 1
    assert project_attention(monitor.snapshot(), AgentMonitorSettings()).actionable_attention


def test_late_idle_notification_cannot_revive_a_finished_session(hook_session):
    send, monitor = hook_session()
    send("Stop")
    send("SessionEnd")
    before = monitor.snapshot().statuses
    send("Notification", notification_type="idle_prompt", message="Synthetic notification")
    assert monitor.snapshot().statuses == before
    assert not _live_requests(monitor)


@pytest.mark.parametrize("event", ["Stop", "SessionEnd"])
def test_terminal_hook_closes_open_permission(hook_session, event):
    send, monitor = hook_session()
    send("PermissionRequest", **ASK)
    assert len(_live_requests(monitor)) == 1
    send(event)
    assert not _live_requests(monitor)
    assert not project_attention(monitor.snapshot(), AgentMonitorSettings()).actionable_attention


def test_codex_tool_result_closes_a_local_permission(hook_session):
    send, monitor = hook_session("codex")
    send("UserPromptSubmit", turn_id="turn-fixture")
    send("PermissionRequest", turn_id="turn-fixture", tool_use_id="fixture-call", **ASK)
    assert len(_live_requests(monitor)) == 1
    send("PostToolUse", turn_id="turn-fixture", tool_use_id="fixture-call", **ASK)
    assert not _live_requests(monitor)


def test_two_working_sessions_in_same_folder_keep_separate_rows(hook_session):
    send, monitor = hook_session()
    other = "22222222-2222-4222-8222-222222222222"
    send("SessionStart", session=other)
    send("UserPromptSubmit", session=other)
    assert {row.session_id: row.mode for row in monitor.snapshot().statuses} == {
        SESSION: AgentMode.WORKING, other: AgentMode.WORKING,
    }


def test_worker_permission_stays_quiet_and_its_tool_result_resolves_it(hook_session):
    send, monitor = hook_session()
    send("PermissionRequest", agent_id="worker-fixture", tool_use_id="fixture-worker-call", **ASK)
    assert len(_live_requests(monitor)) == 1
    settings = replace(AgentMonitorSettings(), subagent_asks_alert=False)
    assert not project_attention(monitor.snapshot(), settings).actionable_attention
    send("PostToolUse", agent_id="worker-fixture", tool_use_id="fixture-worker-call", **ASK)
    assert not _live_requests(monitor)
