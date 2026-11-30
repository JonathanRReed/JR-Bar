from dataclasses import replace
from types import SimpleNamespace

import pytest

from jrbar import daemon_controller
from jrbar.settings import CLOSED_LID_AWAKE_AGENTS, CLOSED_LID_AWAKE_NEVER, AgentMonitorSettings


@pytest.mark.parametrize(
    "ordinary,requested,manual,closed_lid,expected",
    [
        (False, True, False, CLOSED_LID_AWAKE_NEVER, 4.0),
        (True, True, False, CLOSED_LID_AWAKE_NEVER, 1.0),
        (False, True, True, CLOSED_LID_AWAKE_NEVER, 1.0),
        (False, False, False, CLOSED_LID_AWAKE_AGENTS, 1.0),
        (True, False, False, CLOSED_LID_AWAKE_NEVER, 4.0),
    ],
)
def test_lid_poll_cadence_follows_effective_hold_demand(ordinary, requested, manual, closed_lid, expected):
    controller = daemon_controller._DaemonController()
    controller.settings = replace(AgentMonitorSettings(), agent_keep_awake_enabled=ordinary, closed_lid_awake_policy=closed_lid)
    controller.keep_awake = SimpleNamespace(holding_requested=requested, lease=object() if manual else None)
    assert controller._lid_observation_interval() == expected
