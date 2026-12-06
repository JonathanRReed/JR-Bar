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
    controller._held_completions = {}
    controller._notification_events_by_work_key = {}
    controller._attended_prompt_monotonic = {}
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


@pytest.mark.parametrize("provider", ["claude", "codex", "devin", "grok", "opencode"])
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
