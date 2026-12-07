import pytest

from jrbar.attention import project_attention, regate_actionable_attention
from jrbar.operator_state import RequestPhase
from jrbar.settings import AgentMonitorSettings
from tests.hook_sequence import HookSequence


@pytest.mark.parametrize(
    ("provider", "ask", "fields", "unmapped"),
    [
        ("claude", "PermissionRequest", {}, "PermissionDenied"),
        ("codex", "PermissionRequest", {}, "PostToolUseFailure"),
        ("devin", "PermissionRequest", {}, "PostToolUseFailure"),
        ("grok", "Notification", {"notification_type": "permission_prompt"}, "Elicitation"),
        ("opencode", "PermissionRequest", {}, "SubagentStop"),
        ("gemini", "Notification", {"notification_type": "ToolPermission"}, "Interrupt"),
    ],
)
@pytest.mark.parametrize("bad_record", ["missing session", "unknown event"])
def test_an_inert_hook_leaves_other_sessions_asks_live(tmp_path, provider, ask, fields, unmapped, bad_record):
    run = HookSequence(tmp_path)
    for session in ("s1", "s2"):
        run.event(provider, ask, session=session, request_id=f"request:{session}", **fields)
    before = run.monitor.snapshot()
    live = frozenset(
        request.key for request in before.operator_state.requests if request.phase is RequestPhase.LIVE_UNACKNOWLEDGED
    )
    assert len(live) == 2

    if bad_record == "missing session":
        run.event(provider, "PostToolUse", session=None)
    else:
        run.event(provider, unmapped, session="other")
    run.tick(600)

    after = run.monitor.snapshot()
    assert {
        request.key for request in after.operator_state.requests if request.phase is RequestPhase.LIVE_UNACKNOWLEDGED
    } == live
    assert after.operator_state.source_watermarks == before.operator_state.source_watermarks
    assert dict(after.unusable_hooks) == {provider: 1}
    projection = regate_actionable_attention(project_attention(after, AgentMonitorSettings()), live)
    assert {row.request_key for row in projection.actionable_attention} == live
