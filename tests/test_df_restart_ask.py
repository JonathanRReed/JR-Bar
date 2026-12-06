from types import SimpleNamespace

import pytest

from jrbar.attention import project_attention, regate_actionable_attention
from jrbar.collector import LiveAgentMonitor
from jrbar.core_projection import ask_document
from jrbar.core_runtime import _cmd_answer_ask
from jrbar.core_server import CommandError
from jrbar.operator_state import BootIdentifier, RequestPhase
from jrbar.settings import AgentMonitorSettings
from tests.hook_sequence import HookSequence


@pytest.mark.parametrize("provider", ["claude", "codex", "opencode"])
@pytest.mark.parametrize("continuous_clock", [True, False], ids=["daemon-restart", "reboot"])
def test_an_open_ask_survives_a_daemon_restart_on_the_same_boot(tmp_path, provider, continuous_clock):
    run = HookSequence(tmp_path)
    run.event(provider, "UserPromptSubmit")
    run.event(provider, "PermissionRequest", request_id="request:open")
    before = run.monitor.snapshot()
    (old_request,) = before.operator_state.requests
    assert old_request.phase is RequestPhase.LIVE_UNACKNOWLEDGED

    path = tmp_path / "latest.json"
    run.monitor.latest_state_path = path
    run.monitor.write_latest_state()
    run.tick(20)
    if not continuous_clock:
        run.boot = BootIdentifier("boot:after")
    restarted = LiveAgentMonitor(latest_state_path=path, clock_sampler=run.clock)
    after = restarted.snapshot()
    assert not after.operator_events
    (request,) = after.operator_state.requests
    assert request.key == old_request.key
    assert request.opened_at_epoch == old_request.opened_at_epoch
    live = frozenset({request.key}) if request.phase is RequestPhase.LIVE_UNACKNOWLEDGED else frozenset()
    projection = regate_actionable_attention(project_attention(after, AgentMonitorSettings()), live)

    if continuous_clock:
        (row,) = projection.actionable_attention
        (status,) = after.statuses
        assert row.agent_id == status.agent_id
        assert row.request_key == request.key
        assert ask_document(status, after.operator_state, with_session=True)["opened_at"] == old_request.opened_at_epoch
    else:
        assert request.phase is RequestPhase.STALE_HOLD
        assert not projection.actionable_attention



def test_restored_ask_needs_provider_confirmation_before_a_terminal_answer(tmp_path, monkeypatch):
    run = HookSequence(tmp_path)
    run.event("claude", "PermissionRequest", request_id="request:open")
    path = tmp_path / "latest.json"
    run.monitor.latest_state_path = path
    run.monitor.write_latest_state()
    run.tick(10)
    run.monitor = LiveAgentMonitor(latest_state_path=path, clock_sampler=run.clock)
    run.monitor.latest_state_path = None
    # Another session's hook refreshes source health without confirming this request.
    run.event("claude", "UserPromptSubmit", session="other")
    snapshot = run.monitor.snapshot()
    controller = SimpleNamespace(last_snapshot=snapshot, current_operator_state=snapshot.operator_state)
    monkeypatch.setattr("jrbar.answer_decisions.answer_through_decision_lane", lambda *_, **kw: None)
    with pytest.raises(CommandError, match="waiting for the provider to confirm this ask") as refused:
        _cmd_answer_ask(controller, {"session": "claude:session:s1", "decision": "approve"})
    assert refused.value.code == "stale_request"


def test_notification_only_ask_keeps_its_opening_time_across_restart(tmp_path):
    run = HookSequence(tmp_path)
    run.event("claude", "Notification", notification_type="agent_needs_input")
    opened_at = run.wall
    path = tmp_path / "latest.json"
    run.monitor.latest_state_path = path
    run.monitor.write_latest_state()
    run.tick(20)
    restarted = LiveAgentMonitor(latest_state_path=path, clock_sampler=run.clock)
    snapshot = restarted.snapshot()
    (row,) = project_attention(snapshot, AgentMonitorSettings()).actionable_attention
    assert row.request_key is None
    assert row.updated_at.timestamp() == opened_at
