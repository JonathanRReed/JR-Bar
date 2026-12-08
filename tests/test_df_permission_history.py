import pytest

from jrbar.operator_state import TransitionKind
from tests.hook_sequence import HookSequence


@pytest.mark.parametrize(
    ("provider", "ask", "fields"),
    [
        ("claude", "Notification", {"notification_type": "permission_prompt"}),
        ("grok", "Notification", {"notification_type": "permission_prompt"}),
        ("opencode", "Notification", {"notification_type": "permission_prompt"}),
        ("pi", "PermissionRequest", {}),
    ],
)
def test_an_idless_prompt_does_not_log_a_source_outage(tmp_path, provider, ask, fields):
    run = HookSequence(tmp_path)
    kinds = set()
    for event, payload in (("UserPromptSubmit", {}), (ask, fields), ("PostToolUse", {})):
        run.event(provider, event, **payload)
        kinds.update(event.kind for event in run.monitor.snapshot().operator_events)
    assert TransitionKind.SOURCE_DEGRADED not in kinds
    assert TransitionKind.SOURCE_RECOVERED not in kinds
