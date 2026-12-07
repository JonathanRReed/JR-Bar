from datetime import datetime, timezone

import pytest

from jrbar import daemon_controller
from jrbar.activity_ledger import ActivityKind
from jrbar.operator_state import TransitionKind
from tests.hook_sequence import HookSequence
from tests.test_daemon_completion_edges import _controller

PROVIDERS = (
    "antigravity", "claude", "codex", "cursor", "devin", "gemini",
    "grok", "hermes", "kiro", "openclaw", "opencode", "pi",
)


def send(run, provider, event, *, epoch=None, sequence=None):
    if provider == "hermes":
        event, fields = {
            "Stop": ("on_session_end", {"completed": True, "failed": False, "interrupted": False}),
            "SessionEnd": ("SessionFinalize", {}),
        }.get(event, (event, {}))
    elif provider == "antigravity":
        fields = {"antigravity": {"conversationId": "s1", "workspaceRoot": "/work/demo"}}
        if event == "Stop":
            fields["antigravity"].update(terminationReason="model_stop", fullyIdle=True)
    else:
        fields = {}
    if sequence is not None:
        fields["sequence"] = sequence
    if provider == "cursor":
        fields["conversation_id"] = "s1"
    if provider == "grok":
        payload = {"hookEventName": event, "sessionId": "s1", "workspaceRoot": "/work/demo", **fields}
    else:
        payload = {"hook_event_name": event, "session_id": "s1", **fields}
    return run.send(provider, payload, stamp=None if epoch is None else datetime.fromtimestamp(epoch, timezone.utc).isoformat())


@pytest.mark.parametrize("provider", PROVIDERS)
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
        controller.last_snapshot = snapshot
        events.extend(snapshot.operator_events)
        daemon_controller.StatusBarController.track_completions(
            controller, (*snapshot.statuses, *snapshot.stale_statuses),
            operator_events=snapshot.operator_events, now=run.now,
        )

    run.tick(5)
    send(run, provider, "UserPromptSubmit")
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
        send(run, provider, event, epoch=epoch)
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
        assert not any(event.kind is TransitionKind.COMPLETED for event in events)


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("turns", [2, 3])
@pytest.mark.parametrize("restart", [False, True])
def test_each_turn_in_one_refresh_has_its_own_done_and_duration(tmp_path, provider, turns, restart):
    from jrbar.collector import LiveAgentMonitor

    class NoTimer:
        def cancel(self):
            pass

    run = HookSequence(tmp_path)
    latest = tmp_path / "latest.json"

    def new_monitor():
        return LiveAgentMonitor(
            latest_state_path=latest, clock_sampler=run.clock,
            schedule_latest_state_flush=lambda *_: NoTimer(),
        )

    run.monitor = new_monitor()
    expected = []
    for index in range(turns):
        run.tick(5)
        send(run, provider, "UserPromptSubmit")
        run.tick(5 + index * 3)
        send(run, provider, "Stop")
        expected.append((run.wall, 5 + index * 3))
        if index == 0 and restart:
            run.monitor.write_latest_state()
            run.monitor = new_monitor()

    controller = _controller()
    controller.settings.ntfy_enabled = True
    controller.webhook_event_enabled.return_value = True
    controller.activity_entries_for_statuses.side_effect = lambda statuses, kind: (
        daemon_controller.StatusBarController.activity_entries_for_statuses(controller, statuses, kind)
    )
    delivered = []

    def notification(row):
        delivered.append(controller._notification_events_by_work_key[row.work_key].key)

    controller.post_completion_notification.side_effect = notification

    def refresh(controller):
        snapshot = run.monitor.snapshot()
        controller.last_snapshot = snapshot
        controller.current_operator_state = snapshot.operator_state
        daemon_controller.StatusBarController.track_completions(
            controller, (*snapshot.statuses, *snapshot.stale_statuses),
            operator_events=snapshot.operator_events, now=run.now,
        )

    refresh(controller)
    refresh(controller)
    assert controller.post_completion_notification.call_count == turns
    assert controller.post_phone_alert.call_count == turns
    assert controller.post_webhook.call_count == turns
    assert len(set(delivered)) == turns
    assert [key.provider_watermark.occurred_at_epoch for key in delivered] == [at for at, _ in expected]
    entries = [
        entry for call in controller.record_activity_entries.call_args_list
        for entry in call.args[0] if entry.kind is ActivityKind.COMPLETED
    ]
    assert [(entry.occurred_at_epoch, entry.duration_seconds) for entry in entries] == expected
    run.monitor.write_latest_state()
    run.monitor = new_monitor()
    after = _controller()
    refresh(after)
    after.post_completion_notification.assert_not_called()


@pytest.mark.parametrize("provider", ["claude", "codex", "grok", "opencode"])
@pytest.mark.parametrize("capacity", [False, True])
def test_teardown_keeps_the_failure_outcome_and_its_timestamp(tmp_path, provider, capacity):
    from datetime import timedelta

    from jrbar.failure_policy import signals_failure
    from jrbar.models import AgentMode

    run = HookSequence(tmp_path)
    run.event(provider, "UserPromptSubmit")
    run.event(provider, "StopFailure", error="rate_limit" if capacity else "AuthenticationError")
    failed_at = run.now
    run.tick(1)
    send(run, provider, "SessionEnd")
    (row,) = run.monitor.snapshot().statuses
    assert row.mode is AgentMode.BLOCKED_ERROR
    assert row.updated_at == failed_at
    assert row.is_capacity_limited is capacity
    assert signals_failure(row, now=run.now) is not capacity
    assert not signals_failure(row, now=failed_at + timedelta(seconds=5))



def test_sequenced_stops_at_the_same_time_are_distinct_history_entries(tmp_path):
    from jrbar.activity_ledger import ActivityLedger, record_activity

    run = HookSequence(tmp_path)
    controller = _controller()
    controller.activity_entries_for_statuses.side_effect = lambda rows, kind: (
        daemon_controller.StatusBarController.activity_entries_for_statuses(controller, rows, kind)
    )
    for sequence, event in enumerate(("UserPromptSubmit", "Stop", "UserPromptSubmit", "Stop"), 1):
        run.send("claude", {"session_id": "s1", "hook_event_name": event, "sequence": sequence})
    snapshot = run.monitor.snapshot()
    daemon_controller.StatusBarController.track_completions(
        controller, snapshot.statuses, operator_events=snapshot.operator_events, now=run.now,
    )
    assert controller.post_completion_notification.call_count == 2
    ledger = ActivityLedger()
    for call in controller.record_activity_entries.call_args_list:
        for entry in call.args[0]:
            ledger = record_activity(ledger, entry)
    assert len(ledger.entries) == 2
    assert {entry.duration_seconds for entry in ledger.entries} == {0}
