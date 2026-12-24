from __future__ import annotations

from types import SimpleNamespace

import pytest

from jrbar import core_runtime
from jrbar.core_environment import EnvironmentFallback


def rig(monkeypatch):
    clock = [100.0]
    timers = []

    def schedule(delay, _owner, selector, repeat):
        timer = SimpleNamespace(delay=delay, selector=selector, repeat=repeat, cancelled=False)
        timer.invalidate = lambda: setattr(timer, "cancelled", True)
        timers.append(timer)
        return timer

    controller = core_runtime.build_headless_controller_class()()
    monkeypatch.setattr(core_runtime, "_schedule_timer", schedule)
    monkeypatch.setattr(core_runtime, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    return controller, clock, timers


def test_idle_visual_state_arms_no_timer_and_expiry_tracks_the_earliest_change(monkeypatch):
    controller, clock, timers = rig(monkeypatch)
    controller._core_previews = {}
    controller._core_finite_cue_end = {}
    controller._core_visual_expiry_at = None
    controller._core_visual_expiry_timer = None
    device = SimpleNamespace(last_program_identity="old program", last_attempt_monotonic=90)
    controller.agent_led_controllers_by_device = {"strip": device}
    calls = []
    controller.refresh_ = lambda _: calls.append("refresh")
    controller._core_publish_lights = lambda: calls.append("publish")
    controller._core_arm_visual_expiry()
    assert timers == []

    controller._core_previews["screen"] = core_runtime._Preview("off", 103.0, 0, ())
    controller._core_arm_visual_expiry()
    assert [(row.selector, row.delay, row.repeat) for row in timers] == [("coreVisualExpiry:", 3.0, False)]
    controller._core_finite_cue_end["strip"] = 102.0
    controller._core_arm_visual_expiry()
    assert timers[0].cancelled and timers[-1].delay == 2.0
    clock[0] = 102.0
    controller.coreVisualExpiry_(timers[-1])
    assert device.last_program_identity is None
    assert timers[-1].delay == 1.0
    clock[0] = 103.0
    controller.coreVisualExpiry_(timers[-1])
    assert not controller._core_previews and controller._core_visual_expiry_timer is None
    assert calls == ["refresh", "publish", "refresh", "publish"]


def test_workspace_deadline_is_cancelled_for_an_app_reporter(monkeypatch):
    controller, clock, timers = rig(monkeypatch)
    controller._core_workspace_retry_timer = None
    controller._core = SimpleNamespace(environment_reporter_connected=False)
    fallback = EnvironmentFallback(controller, clock=lambda: clock[0], grace=2.0)
    controller._core_environment_fallback = fallback
    controller.coreWorkspaceFallback_(None)
    assert timers[0].delay == 2.0 and not timers[0].repeat
    fallback.app_reported()
    controller._core.environment_reporter_connected = True
    controller.coreWorkspaceFallback_(None)
    assert timers[0].cancelled and len(timers) == 1


def test_linked_timer_runs_only_while_a_pair_needs_correction(monkeypatch):
    controller, _, timers = rig(monkeypatch)
    controller._core_linked = SimpleNamespace(epoch=object(), phase_error_ms=None)
    controller._core_linked_sync_timer = None
    controller._core_settings_value = SimpleNamespace(linked_dot_clock_correction=True)
    controller._core_arm_linked_sync({"state": "no_dot", "role": None})
    assert timers == []
    controller._core_arm_linked_sync({"state": "linked", "role": "extend"})
    assert [(row.selector, row.delay, row.repeat) for row in timers] == [("coreLinkedSyncTick:", 1.0, True)]
    controller._core_arm_linked_sync({"state": "off", "role": None})
    assert timers[0].cancelled


@pytest.mark.parametrize("urgent", [False, True])
def test_tool_hint_burst_refreshes_once_and_an_ask_can_bring_it_forward(monkeypatch, urgent):
    controller, clock, timers = rig(monkeypatch)
    controller._core_event_refresh_timer = None
    controller.event_refresh_pending = False
    controller._event_refresh_urgent = False
    posted = []
    refreshes = []
    controller.performSelectorOnMainThread_withObject_waitUntilDone_ = lambda *args: posted.append(args)
    controller.refreshFromEvent_ = lambda _: refreshes.append(clock[0])

    controller.schedule_event_refresh()
    controller.coreArmEventRefresh_(None)
    assert len(posted) == 1 and timers[0].delay == 0.12
    clock[0] += 0.050 if urgent else 0.080
    controller.schedule_event_refresh(urgent=urgent)
    if urgent:
        assert len(posted) == 2
        controller.coreArmEventRefresh_(None)
        assert timers[0].cancelled and timers[1].delay == 0.04
        controller.coreFlushEventRefresh_(timers[0])
        assert refreshes == []
    else:
        assert len(posted) == 1 and len(timers) == 1
    clock[0] = 100.09 if urgent else 100.12
    controller.coreFlushEventRefresh_(timers[-1])
    assert refreshes == [clock[0]]


def test_hook_batch_keeps_coalescing_after_the_main_loop_was_busy(monkeypatch):
    controller, clock, timers = rig(monkeypatch)
    controller._core_event_refresh_timer = None
    controller.event_refresh_pending = False
    controller._event_refresh_urgent = False
    posted = []
    controller.performSelectorOnMainThread_withObject_waitUntilDone_ = lambda *args: posted.append(args)
    refreshes = []

    def refresh(_):
        controller.event_refresh_pending = False
        controller._event_refresh_urgent = False
        refreshes.append(clock[0])

    controller.refreshFromEvent_ = refresh

    controller.schedule_event_refresh(urgent=True)
    clock[0] += 0.25
    controller.coreArmEventRefresh_(posted[0][1])
    deadline = clock[0] + timers[0].delay
    clock[0] += 0.02
    if deadline <= clock[0]:
        controller.coreFlushEventRefresh_(timers[0])
    controller.schedule_event_refresh(urgent=True)
    if len(posted) == 2:
        controller.coreArmEventRefresh_(posted[1][1])
    clock[0] += timers[-1].delay
    controller.coreFlushEventRefresh_(timers[-1])
    assert len(refreshes) == 1
    assert timers[0].delay == pytest.approx(0.04)


def test_a_stale_hook_arm_cannot_spend_the_new_batches_window(monkeypatch):
    controller, clock, timers = rig(monkeypatch)
    controller._core_event_refresh_timer = None
    controller.event_refresh_pending = False
    controller._event_refresh_urgent = False
    posted = []
    controller.performSelectorOnMainThread_withObject_waitUntilDone_ = lambda *args: posted.append(args)
    controller.schedule_event_refresh()
    controller.event_refresh_pending = False  # A refresh already covered this request.
    clock[0] += 0.25
    controller.schedule_event_refresh(urgent=True)
    for _, payload, _ in posted:
        controller.coreArmEventRefresh_(payload)
    assert len(timers) == 1
    assert timers[0].delay == pytest.approx(0.04)


def test_a_failed_pad_probe_leaves_the_next_probe_armed(monkeypatch):
    controller, clock, timers = rig(monkeypatch)
    controller._core_deck_integration = lambda: (True, "synthetic")
    controller._core_deck_probe_at = -1.0

    def failed_probe():
        raise RuntimeError("synthetic probe refusal")

    controller._core_deck_probe_now = failed_probe
    with pytest.raises(RuntimeError, match="synthetic probe refusal"):
        controller.coreDeckProbeTick_(None)
    assert [(row.selector, row.delay) for row in timers] == [("coreDeckProbeTick:", 10.0)]
    probes = []
    controller._core_deck_probe_now = lambda: probes.append(clock[0])
    clock[0] += 10
    controller.coreDeckProbeTick_(timers[-1])
    assert probes == [110.0]


def test_quiet_recovery_reads_inputs_without_stepping_live_clocks(monkeypatch):
    controller, _, _ = rig(monkeypatch)
    calls = []
    controller.last_snapshot = SimpleNamespace(statuses=(), stale_statuses=())
    controller._lid_observation_has_power_demand = lambda: False
    controller.closed_lid_awake = SimpleNamespace(active=lambda: False)
    controller._core_time_driven_state_live = lambda: False
    controller._core_settings_value = SimpleNamespace(
        remote_peers=SimpleNamespace(publish_enabled=False),
        rainstick_idle_enabled=False,
        milestone_odometer_enabled=False,
    )
    controller.current_intake_report = None
    controller.current_dnd_projection = lambda: None
    controller.refresh_intake_report = lambda: None
    controller.ingest_transcript_fallback = lambda: calls.append("transcripts")
    controller._request_t3_snapshot = lambda: calls.append("t3")
    controller.read_battery_snapshot = lambda: calls.append("battery")
    controller._refresh_dnd_environment = lambda _: calls.append("focus")
    assert controller._core_recover_quiet_inputs()
    assert calls == ["transcripts", "t3", "battery", "focus"]
    # An empty roster nobody compared with a full rebuild is not proof of quiet.
    controller.monitor = SimpleNamespace(roster_unchecked=True)
    assert not controller._core_recover_quiet_inputs()
    controller.monitor.roster_unchecked = False
    controller.last_snapshot.statuses = ("fixture session",)
    assert not controller._core_recover_quiet_inputs()
    assert len(calls) == 4


def test_provider_health_changes_on_its_deadline_with_no_sessions(monkeypatch):
    from jrbar import claude_statusline_source
    from jrbar.claude_activity import ClaudeObservations

    controller, clock, timers = rig(monkeypatch)
    monkeypatch.setattr(core_runtime, "time", SimpleNamespace(
        time=lambda: clock[0], monotonic=lambda: clock[0],
    ))
    controller.init()
    monkeypatch.setattr(claude_statusline_source, "publish_statusline_text", lambda *_: None)
    controller.last_snapshot = SimpleNamespace(statuses=(), stale_statuses=())
    controller._core_prev_asks = {}
    frames = []
    controller._core = SimpleNamespace(publish_state=frames.append)
    observations = ClaudeObservations(server_errors=tuple(
        (str(index), 95.0 + index) for index in range(4)
    ))
    controller.current_operator_state = SimpleNamespace(claude_observations=observations)

    def state_document():
        return {"t": "state", "now": clock[0], "health": observations.health_document(clock[0])}

    controller._core_build_state = state_document
    controller._core_publish_state()
    controller._core_publish_state()
    assert len(timers) == 1 and len(frames) == 1
    assert frames[0]["health"]["claude"]["sessions"] == 4

    clock[0] += timers[-1].delay
    assert controller._core_time_driven_state_live()
    controller.coreProviderHealthTick_(timers[-1])
    assert frames[-1]["health"]["claude"]["sessions"] == 3

    clock[0] += timers[-1].delay
    controller.coreProviderHealthTick_(timers[-1])
    assert len(timers) == 2 and frames[-1]["health"] == {}
    assert controller._core_provider_health_timer is None
    assert not controller._core_time_driven_state_live()


def test_quiet_recovery_owes_one_state_frame_when_a_quota_window_elapses(monkeypatch):
    controller, clock, _ = rig(monkeypatch)
    monkeypatch.setattr(core_runtime.time, "time", lambda: clock[0], raising=False)
    controller._core_prev_asks = {}
    controller.current_escalation_stage = lambda: 0
    assert not controller._core_time_driven_state_live()
    window = {"resets_at": 101.0, "elapsed": False}
    controller._core_documents = {"state": {"usage": {"providers": [{"windows": [window]}]}}}
    assert not controller._core_time_driven_state_live()
    clock[0] = 101.0
    assert controller._core_time_driven_state_live()
    window["elapsed"] = True
    assert not controller._core_time_driven_state_live()
