"""Quiet with the lights off leaves nothing lit: every device, every Dot
role, whatever was playing, judged by the bytes on a scratch volume."""

from __future__ import annotations

import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from jrbar import core_power, daemon_controller
from jrbar.dnd_policy import DisplayAdmission, DndMode, DndOverride, DndSchedule
from jrbar.led_status import emitted_peak_drive
from jrbar.models import AgentMode
from tests.test_core_runtime import headless  # noqa: F401

ROLES = ("extend", "asks", "status", "call")
#: What the devices were showing when quiet began.
PLAYING = ("asking", "call", "lid_shut", "working", "celebration")
DESKS = ("dot", "strip", "strip+dot")
RUNNING = "#00E5FF 500ms cosine\n#000000 500ms cosine\nrepeat"


def _no_timer(_delay, _callback):
    return SimpleNamespace(start=lambda: None, cancel=lambda: None)


class _Desk:
    """The real daemon, its real writers and deduper, scratch volumes."""

    def __init__(self, controller, tmp_path, monkeypatch, desk: str, role: str, playing: str) -> None:
        self.controller = controller
        self.devices = []
        for name, volume in (("strip", "SidePulsePro"), ("dot", "PulseDot")):
            if name in desk.split("+"):
                root = tmp_path / volume
                root.mkdir(exist_ok=True)
                (root / "LEDS.LED").write_text("off\n", encoding="utf-8")
                self.devices.append(
                    daemon_controller.StatusBarDevice(
                        f"sidepulse:{name}:1", name, root, root / "LEDS.LED", True, "agent",
                        resting_glow=0.3,
                    )
                )
        self.submitted: list = []
        controller.status_bar_devices = lambda *, remember=True: list(self.devices)
        controller.settings = replace(controller.settings, dot_role=role, devices_linked=True, call_quiet_mode="off")
        controller._hardware_write_generation = 1
        controller._hardware_write_active = True
        controller._hardware_write_worker = SimpleNamespace(
            submit=self.submitted.append, discard_pending_prefix=lambda _prefix: None, cancel_generation=lambda _g: None
        )
        controller.sync_virtual_status_device = lambda *_args, **_kwargs: None
        monkeypatch.setattr(core_power, "on_call", lambda _c, **_k: playing == "call")
        monkeypatch.setattr(core_power, "in_meeting", lambda _c, **_k: False)
        monkeypatch.setattr(core_power, "lid_closed", lambda _c: playing == "lid_shut")
        asking = playing in ("asking", "lid_shut")
        controller._core_documents["state"] = {
            "aggregate": {"needs_you": 2 if asking else 0, "mode": "needs_you" if asking else "working"}
        }
        self.mode = AgentMode.WAITING_FOR_INPUT if asking else AgentMode.WORKING
        if playing == "celebration":
            controller.completion_sweep_until = time.monotonic() + 600.0
        controller.dnd_controller._timer_factory = _no_timer
        controller.dnd_controller.start()

    def refresh(self) -> list:
        """One refresh: build and queue the writes, as ``refresh_`` does."""
        self.submitted.clear()
        self.controller.sync_leds(self.mode, None, "agent", ())
        return list(self.submitted)

    def write(self, commands) -> None:
        for command in commands:
            result = self.controller._execute_hardware_write_command(command)
            self.controller._apply_hardware_write_result(command, result)

    def quiet(self, mode: DndMode | None, seconds: float = 3600.0) -> None:
        now = time.time()
        override = None if mode is None else DndOverride.for_mode(mode, created_epoch=now - 1, until_epoch=now + seconds)
        assert self.controller.dnd_controller.set_override(override).applied

    def lit(self) -> dict[str, bool]:
        return {
            device.name: emitted_peak_drive(device.target.read_text(encoding="utf-8")) > 0 for device in self.devices
        }


@pytest.fixture
def desk(headless, tmp_path, monkeypatch):  # noqa: F811
    def make(devices="dot", role="asks", playing="asking") -> _Desk:
        return _Desk(headless, tmp_path, monkeypatch, devices, role, playing)

    return make


@pytest.mark.parametrize("playing", PLAYING)
@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("devices", DESKS)
def test_quiet_leaves_every_device_dark(desk, devices, role, playing) -> None:
    scene = desk(devices, role, playing)
    queued = scene.refresh()
    scene.write(queued)
    # Something was lit (a resting beacon keeps its ember), or the row
    # would prove nothing.
    assert all(scene.lit().values())

    scene.quiet(DndMode.DARK)
    # A write queued a moment before quiet began lands after it.
    scene.write(queued)
    assert not any(scene.lit().values())
    scene.write(scene.refresh())
    assert not any(scene.lit().values())
    # The closed loop's own Dot write, if it was queued, is dark too.
    scene.submitted.clear()
    scene.controller._core_linked_request_dot_write("reanchor")
    scene.write(list(scene.submitted))
    assert not any(scene.lit().values())

    # Everything comes back by itself when quiet ends.
    scene.quiet(None)
    scene.write(scene.refresh())
    assert all(scene.lit().values())


@pytest.mark.parametrize("mode", list(DndMode))
def test_only_dark_silences_an_asks_dot(desk, mode) -> None:
    """The other modes keep what they always meant: an ask still lights."""
    scene = desk("dot", "asks", "asking")
    scene.quiet(mode)
    scene.write(scene.refresh())
    assert scene.lit() == {"dot": mode is not DndMode.DARK}


def test_quiet_hours_darken_an_asks_dot(desk) -> None:
    scene = desk("dot", "asks", "asking")
    scene.write(scene.refresh())
    local = time.localtime()
    minute = local.tm_hour * 60 + local.tm_min
    schedule = DndSchedule(True, (minute - 60) % 1440, (minute + 60) % 1440, DndMode.DARK)
    assert scene.controller.dnd_controller.set_schedule(schedule).applied
    scene.write(scene.refresh())
    assert scene.lit() == {"dot": False}


def test_a_device_plugged_in_during_quiet_starts_dark(desk, monkeypatch) -> None:
    """No first-light, charging or lid flourish: they write past the policy."""
    scene = desk("strip+dot", "asks", "asking")
    scene.quiet(DndMode.DARK)
    flourishes: list = []
    monkeypatch.setattr(daemon_controller, "write_led_program", lambda program, **_k: flourishes.append(program))
    monkeypatch.setattr(
        daemon_controller.threading, "Thread", lambda target, args, **_k: SimpleNamespace(start=lambda: target(*args))
    )
    monkeypatch.setattr(daemon_controller.time, "sleep", lambda _seconds: None)
    animation = daemon_controller.LedAnimationSetting("#FFFFFF 500ms cosine", 0.5)
    scene.controller.play_transition_flourish("First light", animation)
    assert flourishes == []
    # The replugged volume comes back with whatever it last stored.
    for device in scene.devices:
        device.target.write_text(RUNNING, encoding="utf-8")
        scene.controller.reset_led_controllers_for_device(device.device_id)
    scene.write(scene.refresh())
    assert scene.lit() == {"strip": False, "dot": False}


def test_a_flourish_already_playing_does_not_hold_off_the_dark(desk) -> None:
    scene = desk("dot", "asks", "asking")
    scene.controller.led_animation_until_monotonic = time.monotonic() + 600.0
    assert scene.refresh() == []
    scene.quiet(DndMode.DARK)
    scene.write(scene.refresh())
    assert scene.lit() == {"dot": False}


def test_a_restart_during_quiet_paints_dark_first(desk) -> None:
    """A new daemon reads the saved quiet, and its writers remember nothing:
    the device may still be looping the old daemon's program."""
    scene = desk("strip+dot", "asks", "asking")
    scene.quiet(DndMode.DARK)
    saved = scene.controller.settings
    for device in scene.devices:
        device.target.write_text(RUNNING, encoding="utf-8")
    scene.controller.agent_led_controllers_by_device = {}
    scene.controller.last_led_display_kind_by_device = {}
    restarted = daemon_controller.DndController(
        settings_getter=lambda: saved, settings_setter=lambda _s: None, settings_saver=lambda _s: None,
        on_projection=lambda _p: None, observes_focus=lambda: False, timer_factory=_no_timer,
    )
    scene.controller.dnd_controller = restarted
    restarted.start()
    assert restarted.projection.display_admission is DisplayAdmission.NONE
    scene.write(scene.refresh())
    assert scene.lit() == {"strip": False, "dot": False}


def test_the_lights_document_says_quiet_for_every_surface(desk) -> None:
    scene = desk("strip+dot", "asks", "asking")
    scene.controller.virtual_status_device = SimpleNamespace(
        _live_program_call=("off", {"motion": None, "started_at": None}), headless=True
    )
    bar = replace(scene.devices[0], device_id=daemon_controller.VIRTUAL_DEVICE_ID, name="Screen Bar")
    scene.controller.status_bar_devices = lambda *, remember=True: [*scene.devices, bar]
    scene.quiet(DndMode.DARK)
    scene.write(scene.refresh())
    surfaces = scene.controller._core_build_lights()["surfaces"]
    assert {name: surface["why"] for name, surface in surfaces.items()} == {
        "hardware": "quiet", "dot": "quiet", "screen_bar": "quiet",
    }
    assert {name: emitted_peak_drive(surface["program"]) for name, surface in surfaces.items()} == {
        "hardware": 0, "dot": 0, "screen_bar": 0,
    }, surfaces
    assert surfaces["dot"]["role"] == "asks"


@pytest.mark.parametrize("mode", list(DndMode))
def test_quiet_with_the_lights_off_holds_the_same_alerts_as_mute(desk, mode) -> None:
    scene = desk("dot", "asks", "asking")
    scene.quiet(mode)
    assert scene.controller.quiet_active() is (mode in (DndMode.MUTE, DndMode.DARK))
