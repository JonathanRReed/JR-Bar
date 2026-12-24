"""One agent waiting on the person does not end the hold for the others.

The hold followed the one mode that leads the display, where an ask or a
failure outranks work. So a single question stopped the hold after its grace
and the Mac could sleep in the middle of another agent's run (upstream
SidePulse #110). Synthetic data only.
"""

from types import SimpleNamespace

import pytest

from jrbar.models import AgentMode
from tests.test_core_power import _status, powered  # noqa: F401
from tests.test_core_runtime import headless  # noqa: F401


@pytest.fixture
def controller(powered, monkeypatch):  # noqa: F811
    from jrbar import keep_awake

    monkeypatch.setattr(keep_awake, "read_low_power_mode", lambda: False)
    powered.settings = powered.settings.with_closed_lid_grace_minutes(0)
    return powered


@pytest.mark.parametrize("leading", [AgentMode.WAITING_FOR_INPUT, AgentMode.BLOCKED_ERROR])
@pytest.mark.parametrize("working", [AgentMode.WORKING, AgentMode.TOOL_RUNNING, AgentMode.LONG_TASK_PROGRESS])
def test_the_mac_stays_awake_while_another_agent_works(controller, leading, working) -> None:
    controller.last_snapshot = SimpleNamespace(
        statuses=(_status("claude:session:a", leading), _status("codex:session:b", working)), stale_statuses=())
    controller.sync_keep_awake(leading)
    assert controller.keep_awake.agent_demand and controller.keep_awake.process_running()


def test_the_hold_ends_when_only_the_ask_is_left(controller) -> None:
    ask = _status("claude:session:a", AgentMode.WAITING_FOR_INPUT)
    controller.last_snapshot = SimpleNamespace(
        statuses=(ask, _status("codex:session:b", AgentMode.WORKING)), stale_statuses=())
    controller.sync_keep_awake(AgentMode.WAITING_FOR_INPUT)
    controller.last_snapshot = SimpleNamespace(
        statuses=(ask,), stale_statuses=(_status("codex:session:b", AgentMode.WORKING, stale=True),))
    controller.sync_keep_awake(AgentMode.WAITING_FOR_INPUT)
    assert not controller.keep_awake.agent_demand and not controller.keep_awake.process_running()
