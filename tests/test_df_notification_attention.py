import pytest

from jrbar.announcer_stack import legacy_announcer_status_is_answerable
from jrbar.attention import LifecycleMode, project_attention, regate_actionable_attention
from jrbar.core_projection import ask_document
from jrbar.settings import AgentMonitorSettings
from tests.hook_sequence import HookSequence


@pytest.mark.parametrize(
    ("provider", "notification_type"),
    [
        ("claude", "permission_prompt"),
        ("claude", "agent_needs_input"),
        ("claude", "elicitation_dialog"),
        ("claude", "elicitation_url_dialog"),
        ("grok", "input_required"),
        ("opencode", "input_required"),
    ],
)
def test_a_notification_only_ask_needs_you_until_the_session_moves_on(tmp_path, provider, notification_type):
    run = HookSequence(tmp_path)
    run.event(provider, "Notification", notification_type=notification_type)
    snapshot = run.monitor.snapshot()
    (status,) = snapshot.statuses
    attention = regate_actionable_attention(project_attention(snapshot, AgentMonitorSettings()), frozenset())
    (row,) = attention.actionable_attention
    assert row.agent_id == status.agent_id
    assert row.lifecycle_mode is LifecycleMode.WAITING
    assert not legacy_announcer_status_is_answerable(status)
    ask = ask_document(status, snapshot.operator_state, with_session=True, now=run.wall)
    assert ask["opened_at"] == run.wall
    assert ask["request"] is None
    assert not ask["answerable"] and not ask["replyable"]

    run.event(provider, "UserPromptSubmit")
    assert not project_attention(run.monitor.snapshot(), AgentMonitorSettings()).actionable_attention


def test_a_worker_notification_does_not_alert_for_its_parent(tmp_path):
    run = HookSequence(tmp_path)
    run.event("claude", "UserPromptSubmit")
    run.event("claude", "Notification", notification_type="agent_needs_input", agent_id="worker")
    assert not project_attention(run.monitor.snapshot(), AgentMonitorSettings()).actionable_attention
