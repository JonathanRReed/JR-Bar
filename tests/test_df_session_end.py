from jrbar.completions import canonical_current_statuses, detect_completion_batch
from tests.hook_sequence import HookSequence


def test_session_teardown_cannot_announce_done_after_an_error(tmp_path):
    run = HookSequence(tmp_path)
    previous = {}
    counts = []
    for name, fields in (
        ("UserPromptSubmit", {}),
        ("Stop", {}),
        ("StopFailure", {"error": "rate_limit"}),
        ("SessionEnd", {}),
    ):
        run.event("claude", name, **fields)
        rows = run.monitor.snapshot().statuses
        counts.append(len(detect_completion_batch(previous, rows, run.now).statuses))
        previous = {key: status.mode for key, status in canonical_current_statuses(rows).items()}
    assert counts == [0, 1, 0, 0]
    (status,) = rows
    assert status.session_ended
