from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from jrbar import daemon_controller
from jrbar.models import AgentMode, AgentStatus

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


@pytest.fixture
def controller_clock(monkeypatch):
    now = [NOW]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now[0].astimezone(tz)

    monkeypatch.setattr(daemon_controller, "datetime", Clock)
    return now


def _controller():
    controller = MagicMock()
    controller.last_agent_modes = {}
    controller._held_completions = set()
    controller._notification_events_by_work_key = {}
    controller._attended_prompt_epoch = {}
    controller._session_active_since = {}
    controller.interrupt_hold_seconds.return_value = 1.0
    controller.settings.colors.session_color.return_value = "#00ff00"
    controller.completion_sweep_until = None
    controller.current_attention_projection = None
    return controller


def _status(provider, mode, event, at=NOW, *, worker=False):
    identity = "agent:child" if worker else "session:main"
    return AgentStatus(
        provider=provider, agent_id=f"{provider}:{identity}", display_name=identity,
        mode=mode, updated_at=at, event_name=event, session_id="main",
    )


@pytest.mark.parametrize("provider", ["claude", "codex", "cursor", "devin", "grok", "hermes", "opencode"])
@pytest.mark.parametrize("release", ["finish", "silence", "next_turn"])
def test_parent_completion_waits_for_workers_and_alerts_once(controller_clock, provider, release):
    controller = _controller()
    tick = daemon_controller.StatusBarController.track_completions
    working = _status(provider, AgentMode.WORKING, "UserPromptSubmit")
    finished = _status(provider, AgentMode.COMPLETED, "Stop")
    worker = _status(provider, AgentMode.WORKING, "PreToolUse", worker=True)
    tick(controller, [working, worker])
    tick(controller, [finished, worker])
    assert controller.post_completion_notification.call_count == 0

    if release == "silence":
        controller_clock[0] += timedelta(seconds=301)
    elif release == "finish":
        worker = _status(provider, AgentMode.COMPLETED, "Stop", worker=True)
    else:
        controller_clock[0] += timedelta(seconds=30)
        working = _status(provider, AgentMode.WORKING, "UserPromptSubmit", controller_clock[0])
        tick(controller, [working, worker])
        tick(controller, [working, _status(provider, AgentMode.COMPLETED, "Stop", worker=True)])
        assert controller.post_completion_notification.call_count == 0
        finished = _status(provider, AgentMode.COMPLETED, "Stop", controller_clock[0])
        worker = _status(provider, AgentMode.COMPLETED, "Stop", controller_clock[0], worker=True)

    tick(controller, [finished, worker])
    tick(controller, [finished, worker])
    controller.post_completion_notification.assert_called_once_with(finished)


@pytest.mark.parametrize("provider", ["claude", "codex", "opencode"])
@pytest.mark.parametrize("prompt_age", [30, 600])
def test_completion_uses_prompt_time_for_sweep_and_unseen_marker(controller_clock, provider, prompt_age):
    from types import SimpleNamespace

    controller = _controller()
    tick = daemon_controller.StatusBarController.track_completions
    prompt = _status(provider, AgentMode.WORKING, "UserPromptSubmit", NOW - timedelta(seconds=prompt_age))
    finished = _status(provider, AgentMode.COMPLETED, "Stop")
    tick(controller, [prompt])
    tick(controller, [prompt])
    tick(controller, [finished])
    controller.post_completion_notification.assert_called_once_with(finished)
    assert (controller.completion_sweep_until is not None) == (prompt_age > 120)

    snapshot = SimpleNamespace(statuses=(finished,), stale_statuses=(), collected_at=NOW)
    assert bool(daemon_controller.unseen_completions(snapshot, controller)) == (prompt_age > 120)


def test_long_turn_with_tool_activity_still_sweeps(controller_clock):
    controller = _controller()
    tick = daemon_controller.StatusBarController.track_completions
    tick(controller, [_status("claude", AgentMode.TOOL_RUNNING, "PreToolUse", NOW - timedelta(minutes=9))])
    finished = _status("claude", AgentMode.COMPLETED, "Stop")
    tick(controller, [finished])
    assert controller.completion_sweep_until is not None


def test_repeated_stop_does_not_discard_a_completion_held_for_a_worker(controller_clock):
    controller = _controller()
    tick = daemon_controller.StatusBarController.track_completions
    working = _status("claude", AgentMode.WORKING, "UserPromptSubmit")
    worker = _status("claude", AgentMode.TOOL_RUNNING, "PreToolUse", worker=True)
    tick(controller, [working, worker])
    original_stop = _status("claude", AgentMode.COMPLETED, "Stop")
    tick(controller, [original_stop, worker])
    controller_clock[0] += timedelta(seconds=1)
    finished = _status("claude", AgentMode.COMPLETED, "Stop", controller_clock[0])
    tick(controller, [finished, worker])
    controller.post_completion_notification.assert_not_called()
    tick(controller, [finished, _status("claude", AgentMode.COMPLETED, "Stop", worker=True)])
    tick(controller, [finished])
    controller.post_completion_notification.assert_called_once_with(original_stop)


def test_completion_batch_log_uses_agent_id_not_prompt_display_name(controller_clock, monkeypatch):
    logged: list[str] = []
    monkeypatch.setattr(daemon_controller, "log_status_bar", logged.append)
    controller = _controller()
    controller.settings.completion_notification_enabled = False
    controller.webhook_event_enabled.return_value = False
    tick = daemon_controller.StatusBarController.track_completions

    secret_title = "Use the deployment passphrase SyntheticMango47"
    working = AgentStatus(
        provider="claude",
        agent_id="claude:session:abc",
        display_name=secret_title,
        mode=AgentMode.WORKING,
        updated_at=NOW - timedelta(seconds=10),
        event_name="UserPromptSubmit",
        session_id="abc",
    )
    finished = AgentStatus(
        provider="claude",
        agent_id="claude:session:abc",
        display_name=secret_title,
        mode=AgentMode.COMPLETED,
        updated_at=NOW,
        event_name="Stop",
        session_id="abc",
    )
    tick(controller, [working])
    tick(controller, [finished])

    assert any("completion batch: claude:session:abc" in line for line in logged)
    assert all("SyntheticMango47" not in line for line in logged)
