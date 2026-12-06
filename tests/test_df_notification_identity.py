import pytest

from jrbar.models import AgentMode
from jrbar.operator_state import RequestPhase
from tests.hook_sequence import HookSequence


@pytest.mark.parametrize(
    ("provider", "ask", "fields"),
    [
        ("claude", "PermissionRequest", {}),
        ("grok", "Notification", {"notification_type": "permission_prompt"}),
        ("opencode", "PermissionRequest", {}),
    ],
)
def test_a_new_notification_does_not_reuse_a_resolved_request(tmp_path, provider, ask, fields):
    run = HookSequence(tmp_path)
    run.event(provider, ask, request_id="old", **fields)
    old = run.monitor.snapshot().statuses[0]
    assert old.request_key is not None
    run.event(provider, "UserPromptSubmit")
    run.event(provider, "Notification", notification_type="input_required")
    snapshot = run.monitor.snapshot()
    (row,) = snapshot.statuses
    (request,) = snapshot.operator_state.requests
    assert request.key == old.request_key
    assert request.phase is RequestPhase.RESOLVED
    assert row.mode is AgentMode.WAITING_FOR_INPUT
    assert row.request_key is None
    assert row.event_name != old.event_name
    assert row.updated_at == run.now
