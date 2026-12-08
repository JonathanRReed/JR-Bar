import pytest

from jrbar.completions import canonical_current_statuses, detect_completion_batch
from tests.hook_sequence import HookSequence


@pytest.mark.parametrize("provider", ["claude", "codex", "cursor", "grok"])
@pytest.mark.parametrize("starts_before_stop", [False, True])
def test_one_completion_for_a_turn_with_a_worker(tmp_path, provider, starts_before_stop):
    run = HookSequence(tmp_path)
    previous = {}
    held = set()
    worker = {"agent_id": "worker-1", "agent_type": "general-purpose"}

    def completion_at(event, **payload):
        nonlocal previous
        run.event(provider, event, **payload)
        snapshot = run.monitor.snapshot()
        statuses = (*snapshot.statuses, *snapshot.stale_statuses)
        batch = detect_completion_batch(previous, statuses, run.now, held=held)
        previous = {key: status.mode for key, status in canonical_current_statuses(statuses).items()}
        assert all(not status.is_subagent for status in batch.statuses)
        return len(batch.statuses)

    assert completion_at("UserPromptSubmit") == 0
    if starts_before_stop:
        assert completion_at("SubagentStart", **worker) == 0
        assert completion_at("Stop") == 0
    else:
        assert completion_at("Stop") == 1
        assert completion_at("SubagentStart", **worker) == 0
    assert completion_at("SubagentStop", **worker) == int(starts_before_stop)
    assert completion_at("Stop") == 0
    assert completion_at("UserPromptSubmit") == 0
    assert completion_at("Stop") == 1
