from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from jrbar import daemon_controller
from jrbar.activity_ledger import ActivityKind
from jrbar.collector import LiveAgentMonitor
from jrbar.operator_state import TransitionKind
from tests.hook_sequence import HookSequence
from tests.test_daemon_completion_edges import _controller, _status, controller_clock  # noqa: F401


@pytest.mark.parametrize("restart", [False, True, "prior_state"])
@pytest.mark.parametrize("delay", [30.0, 180.0, 301.0])
def test_collected_completion_survives_restart_and_releases_once(tmp_path, controller_clock, restart, delay):  # noqa: F811
    run = HookSequence(tmp_path)
    latest = tmp_path / "latest.json"
    pending = tmp_path / "completion-holds.json"

    def controller_for():
        controller = _controller()
        controller.completion_hold_path = pending
        controller.settings.ntfy_enabled = True
        controller.webhook_event_enabled.return_value = True
        controller.interrupt_grant.return_value = SimpleNamespace(allowed=True, banner_allowed=True)
        controller.post_completion_notification.side_effect = lambda status: (
            daemon_controller.StatusBarController.post_completion_notification(controller, status)
        )
        controller.activity_entries_for_statuses.side_effect = lambda statuses, kind: (
            daemon_controller.StatusBarController.activity_entries_for_statuses(controller, statuses, kind)
        )
        return controller

    def step(controller):
        snapshot = run.monitor.snapshot()
        controller.last_snapshot = snapshot
        controller_clock[0] = run.now
        released = daemon_controller.StatusBarController.track_completions(
            controller, (*snapshot.statuses, *snapshot.stale_statuses),
            operator_events=snapshot.operator_events,
        )
        return snapshot.operator_events, released

    controller = controller_for()
    run.event("claude", "SessionStart")
    step(controller)
    run.event("claude", "UserPromptSubmit")
    began = run.wall
    step(controller)
    run.event("claude", "SubagentStart", agent_id="child")
    if restart == "prior_state":
        run.monitor.latest_state_path = latest
        run.monitor.write_latest_state()
        run.monitor.latest_state_path = None
    run.event("claude", "Stop")
    stopped = run.wall
    events, released = step(controller)
    (event,) = [event for event in events if event.kind is TransitionKind.COMPLETED]
    assert released == ()
    controller.post_completion_notification.assert_not_called()
    if restart:
        if restart != "prior_state":
            run.monitor.latest_state_path = latest
            run.monitor.write_latest_state()
        run.monitor = LiveAgentMonitor(latest_state_path=latest, clock_sampler=run.clock)
        run.monitor.latest_state_path = None
        controller = controller_for()
        step(controller)
        controller.post_completion_notification.assert_not_called()

    if delay == 301:
        # The worker last spoke five seconds before the Stop.
        run.tick(294.5)
        step(controller)
        controller.post_completion_notification.assert_not_called()
        run.tick(1.5)
    else:
        run.tick(delay - 5)
        run.event("claude", "SubagentStop", agent_id="child")
    _, released = step(controller)
    assert [edge.key for edge in released] == [event.key]
    assert step(controller)[1] == ()

    controller.post_completion_notification.assert_called_once()
    controller.post_phone_alert.assert_called_once()
    controller.post_webhook.assert_called_once()
    controller._deliver_semantic_notification.assert_called_once_with(
        event.key, event.interruption_class, prefix="completion", banner_allowed=True,
    )
    entries = [
        entry for call in controller.record_activity_entries.call_args_list
        for entry in call.args[0] if entry.kind is ActivityKind.COMPLETED
    ]
    assert [(entry.occurred_at_epoch, entry.duration_seconds) for entry in entries] == [(stopped, stopped - began)]
    after_delivery = controller_for()
    step(after_delivery)
    after_delivery.post_completion_notification.assert_not_called()


def test_worker_silence_is_held_for_the_full_300_seconds():
    from jrbar.completions import detect_completion_batch
    from jrbar.models import AgentMode

    now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
    done = _status("claude", AgentMode.COMPLETED, "Stop", now)
    worker = _status("claude", AgentMode.WORKING, "PreToolUse", now, worker=True)
    held = set()
    assert not detect_completion_batch({done.agent_id: AgentMode.WORKING}, (done, worker), now, held=held)
    previous = {done.agent_id: AgentMode.COMPLETED}
    assert not detect_completion_batch(previous, (done, worker), now + timedelta(seconds=299.5), held=held)
    assert detect_completion_batch(previous, (done, worker), now + timedelta(seconds=301), held=held).statuses == (done,)
    assert not detect_completion_batch(previous, (done, worker), now + timedelta(seconds=302), held=held)


def test_coalesced_prompt_and_stop_still_hold_the_canonical_completion(tmp_path):
    run = HookSequence(tmp_path)
    controller = _controller()

    def step():
        snapshot = run.monitor.snapshot()
        daemon_controller.StatusBarController.track_completions(
            controller, (*snapshot.statuses, *snapshot.stale_statuses),
            operator_events=snapshot.operator_events, now=run.now,
        )

    run.event("claude", "SessionStart")
    step()
    run.event("claude", "UserPromptSubmit")
    run.event("claude", "SubagentStart", agent_id="child")
    run.event("claude", "Stop")
    step()
    controller.post_completion_notification.assert_not_called()
    assert controller._held_completions == {"claude:session:s1"}
    run.tick(180)
    run.event("claude", "SubagentStop", agent_id="child")
    step()
    step()
    controller.post_completion_notification.assert_called_once()


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("removed", [False, True])
def test_overnight_hold_records_the_stop_without_alerting(tmp_path, restart, removed):
    run = HookSequence(tmp_path)
    latest = tmp_path / "latest.json"
    pending = tmp_path / "completion-holds.json"

    def controller_for():
        controller = _controller()
        controller.completion_hold_path = pending
        controller.settings.ntfy_enabled = True
        controller.webhook_event_enabled.return_value = True
        controller.activity_entries_for_statuses.side_effect = lambda statuses, kind: (
            daemon_controller.StatusBarController.activity_entries_for_statuses(controller, statuses, kind)
        )
        return controller

    def step(controller):
        snapshot = run.monitor.snapshot()
        controller.current_operator_state = snapshot.operator_state
        daemon_controller.StatusBarController.track_completions(
            controller, (*snapshot.statuses, *snapshot.stale_statuses),
            operator_events=snapshot.operator_events, now=run.now,
        )

    controller = controller_for()
    run.event("claude", "UserPromptSubmit")
    step(controller)
    run.event("claude", "SubagentStart", agent_id="child")
    run.event("claude", "Stop")
    stopped = run.wall
    step(controller)
    if not removed:
        run.monitor.latest_state_path = latest
        run.monitor.write_latest_state()
    run.tick(10 * 3600)
    if restart or removed:
        run.monitor = LiveAgentMonitor(latest_state_path=latest, clock_sampler=run.clock)
        run.monitor.latest_state_path = None
    if restart:
        controller = controller_for()
    step(controller)
    step(controller)
    controller.post_completion_notification.assert_not_called()
    controller.post_phone_alert.assert_not_called()
    controller.post_webhook.assert_not_called()
    assert controller.completion_sweep_until is None
    entries = [
        entry for call in controller.record_activity_entries.call_args_list
        for entry in call.args[0] if entry.kind is ActivityKind.COMPLETED
    ]
    assert [entry.occurred_at_epoch for entry in entries] == ([] if removed else [stopped])
    assert controller._completion_holds == {}


@pytest.mark.parametrize("provider", ["claude", "hermes"])
@pytest.mark.parametrize("restart", [False, True])
def test_a_queued_prompt_does_not_release_a_stop_thats_still_waiting(tmp_path, provider, restart):
    run = HookSequence(tmp_path)
    latest = tmp_path / "latest.json"

    class NoTimer:
        def cancel(self):
            pass

    def monitor():
        return LiveAgentMonitor(
            latest_state_path=latest, clock_sampler=run.clock,
            schedule_latest_state_flush=lambda *_: NoTimer(),
        )

    def controller():
        item = _controller()
        item.completion_hold_path = tmp_path / "completion-holds.json"
        return item

    def step(item):
        snapshot = run.monitor.snapshot()
        item.last_snapshot = snapshot
        item.current_operator_state = snapshot.operator_state
        daemon_controller.StatusBarController.track_completions(
            item, (*snapshot.statuses, *snapshot.stale_statuses),
            operator_events=snapshot.operator_events, now=run.now,
        )
        return snapshot

    run.monitor = monitor()
    item = controller()
    run.event(provider, "UserPromptSubmit")
    step(item)
    if provider == "hermes":
        run.event(provider, "subagent_start", child_subagent_id="child", parent_session_id="s1")
        run.event(provider, "on_session_end", completed=True, failed=False, interrupted=False)
    else:
        run.event(provider, "SubagentStart", agent_id="child")
        run.event(provider, "Stop")
    if restart:
        run.monitor.write_latest_state()
        run.monitor = monitor()
        item = controller()
        restored = step(item)
        item.post_completion_notification.assert_not_called()
        if provider == "hermes":
            worker, = (
                row for row in (*restored.statuses, *restored.stale_statuses)
                if row.is_subagent
            )
            assert worker.agent_id == "hermes:session:child"
            assert worker.parent_agent_id == "hermes:session:s1"
    run.event(provider, "UserPromptSubmit")
    step(item)
    item.post_completion_notification.assert_not_called()


def test_a_failed_worker_releases_a_completed_parent_immediately():
    from jrbar.completions import detect_completion_batch
    from jrbar.models import AgentMode
    from tests.test_daemon_completion_edges import NOW, _status

    done = _status("claude", AgentMode.COMPLETED, "Stop")
    failed = _status("claude", AgentMode.BLOCKED_ERROR, "StopFailure", worker=True)
    batch = detect_completion_batch({done.agent_id: AgentMode.WORKING}, (done, failed), NOW)
    assert batch.statuses == (done,)
