from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jrbar.attention import mark_stale_asks, project_attention
from jrbar.collector import LiveAgentMonitor, _status_request_key
from jrbar.core_projection import ask_document
from jrbar.core_runtime import _cmd_answer_ask
from jrbar.core_server import CommandError
from jrbar.daemon_controller import StatusBarController
from jrbar.operator_state import BootIdentifier, RequestPhase, _new_request_truth
from jrbar.provider_facts import ObservationAuthority, ProviderRequestFact, ProviderRequestState, SourceFreshness
from jrbar.settings import AgentMonitorSettings
from jrbar.signals import ESCALATION_TIER_CHIME
from tests.hook_sequence import HookSequence
from tests.test_daemon_completion_edges import _controller


def restart_after_ask(tmp_path, provider, *, keyed=True, reboot=False):
    run = HookSequence(tmp_path)
    if keyed:
        run.event(provider, "PermissionRequest", request_id="request:1")
    else:
        run.event(provider, "Notification", notification_type="input_required")
    path = tmp_path / "latest.json"
    run.monitor.latest_state_path = path
    run.monitor.write_latest_state()
    run.tick(5)
    if reboot:
        run.boot = BootIdentifier("boot:after")
    run.monitor = LiveAgentMonitor(latest_state_path=path, clock_sampler=run.clock)
    run.monitor.latest_state_path = None
    return run


@pytest.mark.parametrize(("provider", "keyed"), [("claude", True), ("codex", True), ("claude", False)])
def test_restored_ask_uses_stale_presentation_and_has_no_escalation_clock(tmp_path, provider, keyed):
    run = restart_after_ask(tmp_path, provider, keyed=keyed)
    snapshot = run.monitor.snapshot()
    (status,) = snapshot.statuses
    ask = ask_document(status, snapshot.operator_state, with_session=True, now=run.wall)
    assert ask["stale"] and ask["dismissible"]
    assert not ask["answerable"] and not ask["replyable"]
    settings = AgentMonitorSettings()
    projection = mark_stale_asks(project_attention(snapshot, settings), now_epoch=run.wall)
    (row,) = projection.actionable_attention
    assert row.ask_may_be_stale
    controller = _controller()
    controller.settings = settings
    controller._acknowledged_request_keys.return_value = frozenset()
    controller.ask_blocked_by_agent = {}
    controller.current_operator_state = snapshot.operator_state
    StatusBarController.track_ask_blocked(controller, projection)
    assert controller.ask_blocked_by_agent == {}
    assert controller.ask_blocked_since is None


@pytest.mark.parametrize(
    ("provider", "next_event"),
    [(provider, event) for provider in ("claude", "codex", "opencode")
     for event in ("new_request", "PreToolUse", "SessionEnd")]
    + [("claude", "keyless_wait"), ("opencode", "keyless_wait")],
)
def test_newer_activity_retires_an_unconfirmed_ask(tmp_path, provider, next_event):
    run = restart_after_ask(tmp_path, provider)
    if next_event == "new_request":
        run.event(provider, "PermissionRequest", request_id="request:2")
    elif next_event == "keyless_wait":
        run.event(provider, "Notification", notification_type="input_required", sidepulse_status="waiting")
    else:
        run.event(provider, next_event)
    snapshot = run.monitor.snapshot()
    state = snapshot.operator_state
    row = next(status for status in (*snapshot.statuses, *snapshot.stale_statuses) if status.session_id == "s1")
    old = next(request for request in state.requests if request.key.request_id.value == "request:1")
    assert old.phase is RequestPhase.RESOLVED
    if next_event == "new_request":
        assert row.request_key.request_id.value == "request:2"
        ask = ask_document(row, state, with_session=True, now=run.wall)
        assert not ask["stale"]
    elif next_event == "keyless_wait" and provider != "codex":
        assert row.is_hard_ask
        assert row.request_key is None
    elif next_event != "keyless_wait":
        assert not row.is_hard_ask


@pytest.mark.parametrize("keyed", [True, False])
def test_unconfirmed_ask_ages_out_even_without_new_provider_events(tmp_path, keyed):
    from jrbar.ask_lifetime import ASK_EXPIRES_UNANSWERED_SECONDS

    run = restart_after_ask(tmp_path, "claude", keyed=keyed)
    run.tick(ASK_EXPIRES_UNANSWERED_SECONDS)
    snapshot = run.monitor.snapshot()
    assert not project_attention(snapshot, AgentMonitorSettings()).actionable_attention
    assert not any(
        request.phase in {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED}
        for request in snapshot.operator_state.requests
    )


def test_confirming_the_same_restored_ask_does_not_start_a_second_escalation(tmp_path):
    run = restart_after_ask(tmp_path, "claude")
    run.event("claude", "PermissionRequest", request_id="request:1")
    snapshot = run.monitor.snapshot()
    controller = _controller()
    controller.settings = AgentMonitorSettings()
    controller._acknowledged_request_keys.return_value = frozenset()
    controller.ask_blocked_by_agent = {}
    controller.last_snapshot = SimpleNamespace(statuses=snapshot.statuses, stale_statuses=())
    controller.current_operator_state = snapshot.operator_state
    projection = mark_stale_asks(project_attention(snapshot, controller.settings), now_epoch=run.wall)
    assert not projection.actionable_attention[0].ask_may_be_stale
    StatusBarController.track_ask_blocked(controller, projection)
    assert controller.ask_blocked_since is None


def test_row_prefers_the_confirmed_ask_when_both_keys_are_open(tmp_path):
    run = restart_after_ask(tmp_path, "claude")
    old, = run.monitor.snapshot().operator_state.requests
    run.event("claude", "PermissionRequest", request_id="request:2")
    state = run.monitor.snapshot().operator_state
    new = next(request for request in state.requests if request.key != old.key)
    work = replace(state.works_by_key[new.key.work_key], request_keys=(old.key, new.key))
    assert _status_request_key(work, {old.key: old, new.key: new}) == new.key


def test_restored_notification_ask_is_refused_before_any_answer_lane(tmp_path, monkeypatch):
    run = restart_after_ask(tmp_path, "claude", keyed=False)
    snapshot = run.monitor.snapshot()
    status, = snapshot.statuses
    assert status.restored_ask and status.request_key is None
    controller = SimpleNamespace(last_snapshot=snapshot, current_operator_state=snapshot.operator_state)
    decide = Mock()
    monkeypatch.setattr("jrbar.answer_decisions.answer_through_decision_lane", decide)
    with pytest.raises(CommandError, match="Answer it in the agent") as refused:
        _cmd_answer_ask(controller, {"session": status.agent_id, "decision": "approve"})
    assert refused.value.code == "stale_request"
    decide.assert_not_called()


def test_confirming_a_held_ask_keeps_its_original_episode(tmp_path):
    run = restart_after_ask(tmp_path, "claude", reboot=True)
    before, = run.monitor.snapshot().operator_state.requests
    assert before.phase is RequestPhase.STALE_HOLD and before.restored_episode
    fact = ProviderRequestFact(
        key=before.key, state=ProviderRequestState.LIVE, request_kind=before.request_kind,
        next_actor=before.next_actor, watermark=replace(before.watermark, occurred_at_epoch=run.wall),
    )
    after, transition = _new_request_truth(
        fact, previous=before, source_freshness=SourceFreshness.FRESH,
        restored=False, acknowledged=False, clock=run.clock(),
        observation_authority=ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
    )
    assert after.phase is RequestPhase.LIVE_UNACKNOWLEDGED and after.restored_episode
    assert after.semantic_event_key == before.semantic_event_key
    assert after.opened_at_epoch == before.opened_at_epoch
    assert transition is None


def test_escalation_banner_targets_the_new_ask_instead_of_a_confirmed_restored_ask(tmp_path):
    run = restart_after_ask(tmp_path, "claude")
    run.event("claude", "PermissionRequest", request_id="request:1")
    run.event("claude", "PermissionRequest", session="s2", request_id="request:2")
    snapshot = run.monitor.snapshot()
    restored, new = snapshot.operator_state.requests
    assert restored.restored_episode and not new.restored_episode
    assert restored.phase is new.phase is RequestPhase.LIVE_UNACKNOWLEDGED
    controller = _controller()
    controller.settings = AgentMonitorSettings(escalation_tier=ESCALATION_TIER_CHIME)
    controller.last_snapshot = snapshot
    controller.current_operator_state = snapshot.operator_state
    controller.current_escalation_stage.return_value = 3
    controller.escalation_last_stage = 2
    controller.escalation_chimed = False
    controller.ask_blocked_since = None
    StatusBarController.apply_escalation(controller)
    assert controller._deliver_semantic_notification.call_args.kwargs["request_key"] == new.key
