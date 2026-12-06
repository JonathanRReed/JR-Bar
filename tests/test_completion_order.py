from datetime import datetime, timezone

import pytest

from jrbar import daemon_controller
from jrbar.activity_ledger import ActivityKind
from jrbar.operator_state import TransitionKind
from tests.hook_sequence import HookSequence
from tests.test_daemon_completion_edges import _controller


@pytest.mark.parametrize("provider", ["claude", "codex", "pi"])
@pytest.mark.parametrize(
    "arrival",
    ["together", "separate", "reverse_together", "reverse_separate", "reverse_stamped_on_arrival", "teardown_only"],
)
def test_one_shot_done_uses_the_stop_edge(tmp_path, provider, arrival):
    run = HookSequence(tmp_path)
    controller = _controller()
    controller.settings.ntfy_enabled = True
    controller.webhook_event_enabled.return_value = True
    controller.activity_entries_for_statuses.side_effect = lambda rows, kind: (
        daemon_controller.StatusBarController.activity_entries_for_statuses(controller, rows, kind)
    )
    events = []

    def refresh():
        snapshot = run.monitor.snapshot()
        events.extend(snapshot.operator_events)
        daemon_controller.StatusBarController.track_completions(
            controller, (*snapshot.statuses, *snapshot.stale_statuses),
            operator_events=snapshot.operator_events, now=run.now,
        )

    run.event(provider, "UserPromptSubmit")
    refresh()
    run.tick(5)
    stopped_at = run.wall
    finished = [("Stop", stopped_at), ("SessionEnd", stopped_at + 0.02)]
    if arrival.startswith("reverse"):
        finished.reverse()
    if arrival == "reverse_stamped_on_arrival":
        finished = [("SessionEnd", stopped_at), ("Stop", stopped_at + 0.02)]
        stopped_at += 0.02
    if arrival == "teardown_only":
        finished = finished[1:]

    for event, epoch in finished:
        run.tick(0.1)
        run.send(
            provider, {"session_id": "s1", "hook_event_name": event},
            stamp=datetime.fromtimestamp(epoch, timezone.utc).isoformat(),
        )
        if arrival.endswith("separate"):
            refresh()
    refresh()
    refresh()

    expected = int(arrival != "teardown_only")
    assert controller.post_completion_notification.call_count == expected
    assert controller.post_phone_alert.call_count == expected
    assert controller.post_webhook.call_count == expected
    entries = [
        entry for call in controller.record_activity_entries.call_args_list
        for entry in call.args[0] if entry.kind is ActivityKind.COMPLETED
    ]
    if expected:
        (entry,) = entries
        assert entry.occurred_at_epoch == pytest.approx(stopped_at, rel=0, abs=1e-6)
        (event,) = [
            event for event in events
            if event.kind is TransitionKind.COMPLETED
            and event.occurred_at_epoch == pytest.approx(stopped_at, rel=0, abs=1e-6)
        ]
        assert event.subject_key == controller.post_completion_notification.call_args.args[0].work_key
    else:
        assert not entries
