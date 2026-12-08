import pytest

from jrbar.completions import canonical_current_statuses, detect_completion_batch
from jrbar.models import AgentMode
from tests.hook_sequence import HookSequence


@pytest.mark.parametrize(
    ("provider", "compact"),
    [
        ("claude", "PreCompact"),
        ("claude", "PostCompact"),
        ("codex", "PreCompact"),
        ("codex", "PostCompact"),
        ("grok", "PreCompact"),
        ("grok", "PostCompact"),
        ("opencode", "PreCompact"),
        ("opencode", "PostCompact"),
        ("cursor", "preCompact"),
        ("devin", "PostCompaction"),
    ],
)
def test_compaction_preserves_the_turn_and_never_announces_done_twice(tmp_path, provider, compact):
    run = HookSequence(tmp_path)
    prompt = "beforeSubmitPrompt" if provider == "cursor" else "UserPromptSubmit"
    stop = "stop" if provider == "cursor" else "Stop"

    previous = {}
    completions = []
    for event, expected in (
        (prompt, AgentMode.WORKING),
        (compact, AgentMode.WORKING),
        (stop, AgentMode.COMPLETED),
        (compact, AgentMode.COMPLETED),
        (stop, AgentMode.COMPLETED),
    ):
        run.event(provider, event)
        (row,) = run.monitor.snapshot().statuses
        assert row.mode is expected, event
        current = canonical_current_statuses((row,))
        completions.extend(detect_completion_batch(previous, tuple(current.values()), run.now).statuses)
        previous = {key: status.mode for key, status in current.items()}

    assert len(completions) == 1
