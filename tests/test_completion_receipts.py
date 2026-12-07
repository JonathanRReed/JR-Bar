from unittest.mock import Mock

import pytest

from jrbar import daemon_controller
from jrbar.activity_ledger import ActivityKind
from jrbar.activity_ledger_store import load_activity_ledger
from jrbar.collector import LiveAgentMonitor
from jrbar.operator_state import TransitionKind
from tests.hook_sequence import HookSequence
from tests.test_daemon_completion_edges import _controller

Controller = daemon_controller.StatusBarController


class NoFlushTimer:
    def cancel(self):
        pass


@pytest.fixture
def run(tmp_path):
    sequence = HookSequence(tmp_path)
    sequence.monitor = restart_monitor(sequence)
    return sequence


def restart_monitor(run):
    return LiveAgentMonitor(
        latest_state_path=run.root / "latest.json", clock_sampler=run.clock,
        schedule_latest_state_flush=lambda *_: NoFlushTimer(),
    )


def controller_for(run):
    controller = _controller()
    controller.completion_hold_path = run.root / "completion-holds.json"
    controller.activity_ledger_path = run.root / "activity-ledger.json"
    controller.activity_ledger = load_activity_ledger(controller.activity_ledger_path).ledger
    controller._activity_ledger_loaded = True
    controller._activity_ledger_revision = 0
    controller.settings.ntfy_enabled = True
    controller.webhook_event_enabled.return_value = True
    controller._core_extras_for = None
    for name in ("ensure_activity_ledger", "_store_activity_ledger", "record_activity_entries",
                 "activity_entries_for_statuses"):
        setattr(controller, name, getattr(Controller, name).__get__(controller))
    return controller


def refresh(run, controller):
    snapshot = run.monitor.snapshot()
    controller.last_snapshot = snapshot
    controller.current_operator_state = snapshot.operator_state
    Controller.track_completions(
        controller, (*snapshot.statuses, *snapshot.stale_statuses),
        operator_events=snapshot.operator_events, now=run.now,
    )
    return snapshot


def history(controller):
    ledger = load_activity_ledger(controller.activity_ledger_path).ledger
    return [(row.kind, row.occurred_at_epoch) for row in ledger.entries]


def restart_after_backlog(run, monkeypatch, payload, *, delay):
    from jrbar.hook_ingress import AppOwnedHookIngressProcessor
    from jrbar.hook_pending import drain_pending_hooks, spool_pending_hook

    assert spool_pending_hook("claude", payload, state_dir=run.root, now=lambda: run.wall)
    run.tick(delay)
    run.monitor = restart_monitor(run)
    log = run.root / "claude.jsonl"
    submit = AppOwnedHookIngressProcessor(
        lambda _hint: None,
        appended_handler=lambda hint, line: run.monitor.reconcile_appended_line(hint, line, log_path=log),
        confine_to=run.root,
    )
    with monkeypatch.context() as patch:
        patch.setattr("time.time", lambda: run.wall)
        assert drain_pending_hooks(submit, state_dir=run.root, log_path_for=lambda _: str(log)) == 1


@pytest.mark.parametrize("worker", [False, True])
@pytest.mark.parametrize("interrupted_at", ["history", "receipt", "notification"])
def test_done_survives_a_crash_at_the_history_write(run, monkeypatch, worker, interrupted_at):
    before = controller_for(run)
    run.event("claude", "UserPromptSubmit")
    refresh(run, before)
    if worker:
        run.event("claude", "SubagentStart", agent_id="child")
    run.event("claude", "Stop")
    stopped_at = run.wall
    if worker:
        refresh(run, before)
        run.event("claude", "SubagentStop", agent_id="child")
    run.monitor.write_latest_state()
    interrupt = Mock(side_effect=KeyboardInterrupt)
    with monkeypatch.context() as patch:
        if interrupted_at == "history":
            patch.setattr(daemon_controller, "save_activity_ledger", interrupt)
        elif interrupted_at == "receipt":
            if worker:
                patch.setattr(daemon_controller, "save_completion_holds", interrupt)
            else:
                patch.setattr("jrbar.completion_inbox.CompletionInbox._save", interrupt)
        else:
            before.post_completion_notification.side_effect = interrupt
        with pytest.raises(KeyboardInterrupt):
            refresh(run, before)
    expected = [(ActivityKind.COMPLETED, stopped_at)]
    assert history(before) == ([] if interrupted_at == "history" else expected)
    run.monitor = restart_monitor(run)
    after = controller_for(run)
    refresh(run, after)
    refresh(run, after)
    expected_alerts = int(interrupted_at != "notification")
    assert after.post_completion_notification.call_count == expected_alerts
    assert after.post_phone_alert.call_count == expected_alerts
    assert after.post_webhook.call_count == expected_alerts
    assert history(after) == expected


def test_hold_save_failure_keeps_history_and_retries_the_alert_once(run, monkeypatch):
    controller = controller_for(run)
    run.event("claude", "UserPromptSubmit")
    refresh(run, controller)
    run.event("claude", "SubagentStart", agent_id="child")
    run.event("claude", "Stop")
    stopped_at = run.wall
    refresh(run, controller)
    run.event("claude", "SubagentStop", agent_id="child")
    with monkeypatch.context() as patch:
        patch.setattr(daemon_controller, "save_completion_holds", Mock(side_effect=OSError("unwritable")))
        refresh(run, controller)
        assert history(controller) == [(ActivityKind.COMPLETED, stopped_at)]
        controller.post_completion_notification.assert_not_called()
        controller.post_phone_alert.assert_not_called()
        controller.post_webhook.assert_not_called()
    refresh(run, controller)
    refresh(run, controller)
    controller.post_completion_notification.assert_called_once()
    controller.post_phone_alert.assert_called_once()
    controller.post_webhook.assert_called_once()
    assert history(controller) == [(ActivityKind.COMPLETED, stopped_at)]


def test_rolled_back_clock_does_not_consume_a_future_stop_on_restart(run):
    run.event("claude", "UserPromptSubmit")
    run.event("claude", "Stop")
    stopped_at = run.wall
    run.monitor.write_latest_state()
    run.wall -= 30
    run.monitor = restart_monitor(run)
    controller = controller_for(run)
    early = refresh(run, controller)
    assert not any(event.kind is TransitionKind.COMPLETED for event in early.operator_events)
    assert history(controller) == []
    controller.post_completion_notification.assert_not_called()
    run.tick(31)
    refresh(run, controller)
    refresh(run, controller)
    controller.post_completion_notification.assert_called_once()
    assert history(controller) == [(ActivityKind.COMPLETED, stopped_at)]


def test_first_refresh_after_both_stops_uses_the_worker_end_for_freshness(run):
    controller = controller_for(run)
    run.event("claude", "UserPromptSubmit")
    run.event("claude", "SubagentStart", agent_id="child")
    run.event("claude", "Stop")
    stopped_at = run.wall
    run.tick(180)
    run.event("claude", "SubagentStop", agent_id="child")
    refresh(run, controller)
    refresh(run, controller)
    controller.post_completion_notification.assert_called_once()
    assert history(controller) == [(ActivityKind.COMPLETED, stopped_at)]


def test_worker_in_the_second_turn_does_not_hold_the_first_done(run):
    controller = controller_for(run)
    run.event("claude", "UserPromptSubmit")
    run.event("claude", "Stop")
    first_stop = run.wall
    run.event("claude", "UserPromptSubmit")
    run.event("claude", "SubagentStart", agent_id="child")
    run.event("claude", "Stop")
    second_stop = run.wall
    refresh(run, controller)
    controller.post_completion_notification.assert_called_once()
    assert history(controller) == [(ActivityKind.COMPLETED, first_stop)]
    run.event("claude", "SubagentStop", agent_id="child")
    refresh(run, controller)
    refresh(run, controller)
    assert controller.post_completion_notification.call_count == 2
    assert history(controller) == [
        (ActivityKind.COMPLETED, second_stop), (ActivityKind.COMPLETED, first_stop),
    ]


@pytest.mark.parametrize("delay", [119, 121])
def test_replayed_worker_end_uses_the_time_the_worker_finished(run, monkeypatch, delay):
    before = controller_for(run)
    run.event("claude", "UserPromptSubmit")
    refresh(run, before)
    run.event("claude", "SubagentStart", agent_id="child")
    run.event("claude", "Stop")
    stopped_at = run.wall
    refresh(run, before)
    run.monitor.write_latest_state()
    run.tick(180)
    restart_after_backlog(
        run, monkeypatch,
        '{"hook_event_name":"SubagentStop","session_id":"s1","agent_id":"child"}',
        delay=delay,
    )
    after = controller_for(run)
    refresh(run, after)
    refresh(run, after)
    assert history(after) == [(ActivityKind.COMPLETED, stopped_at)]
    assert after.post_completion_notification.call_count == int(delay < 120)


@pytest.mark.parametrize("provider", ["claude", "codex", "grok"])
def test_coalesced_failure_records_and_alerts_without_a_prior_working_row(run, provider):
    controller = controller_for(run)
    run.event(provider, "UserPromptSubmit")
    run.event(provider, "StopFailure", error="authentication_error")
    failed_at = run.wall
    refresh(run, controller)
    refresh(run, controller)
    assert history(controller) == [(ActivityKind.BLOCKED, failed_at)]
    controller.post_webhook.assert_called_once()
    controller.post_completion_notification.assert_not_called()


@pytest.mark.parametrize("event", ["PermissionRequest", "StopFailure"])
def test_ask_or_failure_from_the_outage_backlog_is_announced_once(run, monkeypatch, event):
    before = controller_for(run)
    run.event("claude", "UserPromptSubmit")
    refresh(run, before)
    run.monitor.write_latest_state()
    run.tick(5)
    payload = {
        "PermissionRequest": '{"hook_event_name":"PermissionRequest","session_id":"s1","request_id":"ask:1"}',
        "StopFailure": '{"hook_event_name":"StopFailure","session_id":"s1","error":"authentication_error"}',
    }[event]
    occurred_at = run.wall
    restart_after_backlog(run, monkeypatch, payload, delay=5)
    after = controller_for(run)
    refresh(run, after)
    refresh(run, after)
    kind = ActivityKind.ASKED if event == "PermissionRequest" else ActivityKind.BLOCKED
    assert history(after) == [(kind, occurred_at)]
    assert after.post_phone_alert.call_count == int(kind is ActivityKind.ASKED)
    after.post_webhook.assert_called_once()
    after.post_completion_notification.assert_not_called()
