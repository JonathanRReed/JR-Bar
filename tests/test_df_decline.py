from jrbar.attention import LifecycleMode, project_attention
from jrbar.completions import canonical_current_statuses, detect_attention_transitions
from jrbar.models import AgentMode
from jrbar.operator_state import RequestPhase, TransitionKind
from jrbar.settings import AgentMonitorSettings
from tests.hook_sequence import HookSequence


def test_grok_decline_resolves_the_prompt_without_reporting_failure(tmp_path):
    run = HookSequence(tmp_path)
    previous = {}
    for name, fields in (
        ("UserPromptSubmit", {}),
        ("Notification", {"notification_type": "permission_prompt", "requestId": "r1"}),
        ("PermissionDenied", {"requestId": "r1"}),
        ("StopCancelled", {}),
    ):
        run.event("grok", name, **fields)
        snapshot = run.monitor.snapshot()
        current = canonical_current_statuses(snapshot.statuses)
        assert all(
            status.mode is not AgentMode.BLOCKED_ERROR
            for status in detect_attention_transitions(previous, tuple(current.values()), run.now)
        ), name
        assert all(event.kind is not TransitionKind.FAILED for event in snapshot.operator_events), name
        rows = project_attention(snapshot, AgentMonitorSettings()).visible_rows
        assert all(row.lifecycle_mode is not LifecycleMode.FAILED_VISIBLE for row in rows), name
        previous = {key: status.mode for key, status in current.items()}
        if name == "Notification":
            (request,) = snapshot.operator_state.requests
            assert request.phase is RequestPhase.LIVE_UNACKNOWLEDGED
        if name == "PermissionDenied":
            (request,) = snapshot.operator_state.requests
            assert request.phase is RequestPhase.RESOLVED

    (row,) = snapshot.statuses
    assert row.mode is AgentMode.ENDED_UNCONFIRMED
