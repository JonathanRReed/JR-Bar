"""Every hardware option in Devices and Studio does something, or says why not.

"Make sure all of our hardware options are working" needs a test, not a
review. This drives the headless daemon with a scratch SidePulse Pro and a
scratch Dot (real controllers, real write boundary, scratch volumes, no
device I/O) and, for every setting the Devices page writes -- enumerated
from the Swift sources, so a new control cannot skip the matrix -- asserts
that changing it changes the device output, or names the Swift proof for
an app-drawn control.

It also carries the page's other hardware receipts: the eject guard's real
state, the foreign-write watch, and the Creator Micro 2 and Stream Deck
receipts that nobody can check live without Jonathan at the desk.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

# The headless daemon fixture, shared with test_core_runtime; pytest
# injects it by this name, which ruff reads as a redefinition (F811).
from test_core_runtime import REAL_THREAD
from test_core_runtime import headless as headless_daemon  # noqa: F401
from test_settings_duplicates import form_row_constants

from jrbar import status_bar
from jrbar.core_runtime import get_path, set_path, settings_from_document

APP = Path(__file__).resolve().parents[1] / "app" / "Sources" / "JRBarApp"

def _comet() -> str:
    """The Comet effect as the strip plays it: one head travelling the
    eight LEDs, so the Dot's two looks, and the two sides of Continue,
    differ."""
    import sys

    scripts = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from review_effects import effect_programs

    return next(program for name, program, leds in effect_programs() if name == "effect_comet_8led")


_PATH = re.compile(
    r'(?:path: |Provided\((?:store|settings), |(?:store|settings)\.(?:string|bool|double|optionalString|set)\()"([^"]+)"'
)


def studio_device_controls() -> str:
    source = (APP / "StudioLightPages.swift").read_text(encoding="utf-8")
    return source[source.index("private struct StudioDeviceRows:") : source.index("enum StudioPalette")]


def devices_page_paths() -> set[str]:
    """Every settings path the Devices page can write, from the Swift source:
    Devices, Studio's device overrides, and their Pro and Dot controls."""
    pages_a = (APP / "SettingsLightsPage.swift").read_text(encoding="utf-8")
    region = pages_a.split("struct AutoDimSection", 1)[0]
    sources = [region, studio_device_controls()]
    for name in ("DotRoleControls.swift", "LinkedSyncControls.swift"):
        path = APP / name
        if path.exists():
            sources.append(path.read_text(encoding="utf-8"))
    paths = set()
    shared = form_row_constants()
    for source in sources:
        for reference in re.findall(r'path: (SettingsFormRows\.\w+\.path)', source):
            paths.add(shared[reference])
        for match in _PATH.finditer(source):
            paths.add(match.group(1).replace("\\(device.prefix)", "devices.N"))
    return paths


@dataclass
class Rig:
    controller: Any
    tmp: Path
    pro: Any
    dot: Any
    statuses: tuple
    battery: Any

    @property
    def pro_controller(self):
        return self.controller.agent_led_controllers_by_device[self.pro.device_id]

    @property
    def dot_controller(self):
        return self.controller.agent_led_controllers_by_device[self.dot.device_id]

    def set(self, path: str, value: object) -> None:
        """Write a setting the way ``set_setting`` does: through the real
        loader (tolerant decode, clamps), ``devices.N`` resolved to the
        Pro (0) or the Dot (1)."""
        document = self.controller.settings.to_dict()
        assert set_path(document, path, value), path
        self.controller.settings = settings_from_document(document, scratch_dir=self.tmp)
        assert get_path(self.controller.settings.to_dict(), path)[1], path

    def plan(self) -> dict[str, Any]:
        """One refresh's hardware writes, run to completion, plus the lights
        frame: what each device now holds and what the Screen Bar is sent."""
        from jrbar.daemon_controller import HardwareWriteRequest
        from jrbar.models import AgentMode

        controller = self.controller
        devices = [
            device
            for device in controller.status_bar_devices(remember=False)
            if device.connected and device.device_id != status_bar.VIRTUAL_DEVICE_ID
        ]
        requests = [
            HardwareWriteRequest(
                device=device,
                mode=AgentMode.WORKING,
                battery_snapshot=self.battery,
                statuses=self.statuses,
                projection=None,
                relay_elapsed_seconds=0.5,
                display_kind=controller.active_led_display_kind_for_device(device, self.battery),
            )
            for device in sorted(devices, key=lambda device: device.device_id)
        ]
        controller._submit_hardware_write_requests(requests, time.monotonic())
        lights = controller._core_build_lights()
        bar = lights.get("surfaces", {}).get("screen_bar") or {}
        return {
            "pro": self.pro_controller.last_nominal_program,
            "pro_bytes": self.pro_controller.last_device_bytes,
            "dot": self.dot_controller.last_nominal_program,
            "dot_bytes": self.dot_controller.last_device_bytes,
            "bar": (bar.get("program"), bar.get("anchor"), bar.get("brightness")),
        }


def _status(provider: str, mode, index: int):
    from jrbar.models import AgentStatus

    return AgentStatus(
        provider=provider,
        agent_id=f"{provider}:session:{index}",
        display_name=f"{provider} {index}",
        mode=mode,
        updated_at=datetime.now(timezone.utc),
        event_name="PreToolUse",
        session_id=f"s{index}",
    )


@pytest.fixture
def rig(headless_daemon, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:  # noqa: F811
    from jrbar import daemon_controller
    from jrbar.battery import BatterySnapshot
    from jrbar.device_writer import DeviceCandidate
    from jrbar.models import AgentMode

    controller = headless_daemon
    candidates = []
    for volume in ("SidePulsePro", "PulseDot"):
        root = tmp_path / volume
        root.mkdir()
        (root / "LEDS.LED").write_text("off\n", encoding="utf-8")
        candidates.append(DeviceCandidate(root=root, target=root / "LEDS.LED", reason="scratch"))
    controller.discover_device_candidates = lambda: list(candidates)
    devices = {
        device.root.name: device
        for device in controller.status_bar_devices(remember=False)
        if device.connected
    }
    pro, dot = devices["SidePulsePro"], devices["PulseDot"]
    settings = controller.settings
    for device in (pro, dot):
        settings = settings.with_device_display(device.device_id, "agent", name=device.name, path=str(device.root))
    controller.settings = settings.with_devices_linked(True).with_dot_role("extend")
    controller._hardware_write_generation = 1
    controller._hardware_write_active = True

    def run_now(command):
        result = controller._execute_hardware_write_command(command)
        controller._apply_hardware_write_result(command, result)

    controller._hardware_write_worker = SimpleNamespace(submit=run_now, discard_pending_prefix=lambda prefix: None)
    # The display backlight, for auto-brightness: a dim room.
    monkeypatch.setattr(daemon_controller.display_brightness, "auto_led_brightness", lambda: 40)
    statuses = (_status("claude", AgentMode.WORKING, 1), _status("codex", AgentMode.WAITING_FOR_INPUT, 2))
    battery = BatterySnapshot(percent=64)
    return Rig(controller, tmp_path, pro, dot, statuses, battery)


PRO, DOT = "devices.0", "devices.1"


def _changes(rig: Rig, path: str, value: object, *, field: str, before: object = None) -> None:
    """``path`` set to ``value`` changes ``field`` of the next plan."""
    if before is not None:
        rig.set(path, before)
    rig.plan()
    baseline = rig.plan()[field]
    rig.set(path, value)
    after = rig.plan()[field]
    assert after != baseline, f"{path}={value!r} left {field} unchanged: {baseline!r}"


def _inert_on_a_linked_dot(rig: Rig, leaf: str, value: object) -> None:
    """The Dot's own display control does nothing while its role drives it
    -- which is why the card switches it off and says so -- and does work
    once the Dot is on its own."""
    rig.plan()
    baseline = rig.plan()["dot"]
    rig.set(f"{DOT}.{leaf}", value)
    assert rig.plan()["dot"] == baseline, f"{leaf} reached a role-driven Dot"
    assert ".disabled(linked" in studio_device_controls()


def check_led_display(rig: Rig) -> None:
    rig.controller.quota_runway_state = lambda: (0.35, "#FFB000")
    for display in ("battery", "studio", "quota_runway"):
        rig.set("studio_program", _comet())
        _changes(rig, f"{PRO}.led_display", display, field="pro", before="agent")
    rig.set(f"{PRO}.led_display", "agent")
    _inert_on_a_linked_dot(rig, "led_display", "studio")
    rig.set("dot_role", "status")
    _changes(rig, f"{DOT}.led_display", "battery", field="dot", before="agent")


def check_enabled(rig: Rig) -> None:
    rig.plan()
    before = rig.pro.target.read_bytes()
    rig.set(f"{PRO}.enabled", False)
    assert not any(device.connected and device.device_id == rig.pro.device_id
                   for device in rig.controller.status_bar_devices(remember=False))
    rig.plan()
    assert rig.pro.target.read_bytes() == before
    rig.set(f"{PRO}.enabled", True)
    assert any(device.connected and device.device_id == rig.pro.device_id
               for device in rig.controller.status_bar_devices(remember=False))


def check_brightness(rig: Rig) -> None:
    _changes(rig, f"{PRO}.brightness", 90, field="pro")
    # The Dot's own brightness caps it even while it follows the strip.
    _changes(rig, f"{DOT}.brightness", 90, field="dot")


def check_global_brightness(rig: Rig) -> None:
    _changes(rig, "global_brightness_scale", 0.35, field="pro_bytes", before=1.0)
    _changes(rig, "global_brightness_scale", 0.7, field="dot")


def check_auto_brightness(rig: Rig) -> None:
    _changes(rig, f"{PRO}.auto_brightness_enabled", True, field="pro")
    # Following the strip, the Dot ignores its own auto-brightness (the
    # card switches it off); not following, it is the Dot's cap again.
    rig.plan()
    baseline = rig.plan()["dot"]
    rig.set(f"{DOT}.auto_brightness_enabled", True)
    assert rig.plan()["dot"] == baseline
    rig.set(f"{DOT}.auto_brightness_enabled", False)
    rig.set("linked_follow_brightness", False)
    _changes(rig, f"{DOT}.auto_brightness_enabled", True, field="dot")


def check_provider_pin(rig: Rig) -> None:
    _changes(rig, f"{PRO}.provider_pin", "codex", field="pro")
    rig.set(f"{PRO}.provider_pin", None)
    _inert_on_a_linked_dot(rig, "provider_pin", "codex")


def check_signal_policy(rig: Rig) -> None:
    rig.set("calendar_alerts_enabled", True)
    rig.controller.calendar_glow_until = time.monotonic() + 600
    _changes(rig, f"{PRO}.signal_policy", "asks_only", field="pro")
    rig.set(f"{PRO}.signal_policy", None)
    _inert_on_a_linked_dot(rig, "signal_policy", "asks_only")


def check_blend_mode(rig: Rig) -> None:
    from jrbar.models import AgentMode

    # Two agents at work: an open ask outranks every blend, so none of them
    # would show.
    rig.statuses = (_status("claude", AgentMode.WORKING, 1), _status("codex", AgentMode.WORKING, 2))
    _changes(rig, f"{PRO}.blend_mode", "spatial_split", field="pro")
    rig.set(f"{PRO}.blend_mode", None)
    _inert_on_a_linked_dot(rig, "blend_mode", "spatial_split")


def check_calibration(rig: Rig) -> None:
    """The calibration profile (Calibrate…, and the profiles that apply it)
    reaches each device's own bytes."""
    for device in (PRO, DOT):
        field = "pro_bytes" if device == PRO else "dot"
        if device == DOT:
            rig.plan()
            baseline = rig.dot_controller.last_program
            rig.set(f"{device}.red_gain", 0.6)
            rig.plan()
            assert rig.dot_controller.last_program != baseline
            continue
        _changes(rig, f"{device}.red_gain", 0.6, field=field)
        _changes(rig, f"{device}.blue_gain", 1.4, field=field)


def check_devices_linked(rig: Rig) -> None:
    _changes(rig, "devices_linked", False, field="dot")


def check_linked_dot_scale(rig: Rig) -> None:
    _changes(rig, "linked_dot_scale", 0.8, field="dot")


def check_dot_role(rig: Rig) -> None:
    from jrbar import core_power

    rig.controller._core_documents["state"] = {"aggregate": {"needs_you": 1, "mode": "needs_you"}}
    _changes(rig, "dot_role", "asks", field="dot", before="extend")
    original = core_power.on_call
    core_power.on_call = lambda controller: True
    try:
        _changes(rig, "dot_role", "call", field="dot")
    finally:
        core_power.on_call = original
    _changes(rig, "dot_role", "status", field="dot")


def check_include_completions(rig: Rig) -> None:
    rig.set("dot_role", "asks")
    rig.controller._core_documents["state"] = {"aggregate": {"needs_you": 0, "ready": 1, "mode": "idle"}}
    _changes(rig, "dot_role_include_completions", True, field="dot")


def check_follow_brightness(rig: Rig) -> None:
    rig.set(f"{DOT}.auto_brightness_enabled", True)
    _changes(rig, "linked_follow_brightness", False, field="dot")


def check_extend_style(rig: Rig) -> None:
    rig.set("studio_program", _comet())
    rig.set(f"{PRO}.led_display", "studio")
    _changes(rig, "dot_extend_style", "mirror", field="dot", before="continue")


def check_extend_side(rig: Rig) -> None:
    rig.set("studio_program", _comet())
    rig.set(f"{PRO}.led_display", "studio")
    rig.set("dot_extend_style", "continue")
    _changes(rig, "dot_extend_side", "before_first", field="dot")


def check_phase_trim(rig: Rig) -> None:
    """The trim moves the Dot against the strip: a rewrite, rotated by it."""
    rig.plan()
    rig.plan()
    before = rig.controller._core_linked.dot_write
    rig.set("linked_dot_phase_trim_ms", 120)
    rig.plan()
    after = rig.controller._core_linked.dot_write
    assert after is not None and after is not before
    assert rig.dot_controller.last_program_identity[1][5] == 120.0


def check_clock_correction(rig: Rig) -> None:
    rig.plan()
    rig.plan()
    assert rig.controller._core_linked.dot_write.rate != 1.0
    rig.set("linked_dot_clock_correction", False)
    rig.plan()
    assert rig.controller._core_linked.dot_write.rate == 1.0


def check_sync_tolerance(rig: Rig) -> None:
    """The tolerance is the closed loop's threshold: the same predicted
    error re-anchors the Dot at 40 ms and leaves it alone at 150."""
    link = rig.controller._core_linked
    rig.plan()
    record = link.dot_write
    assert record is not None
    link.phase_error_ms = 60.0
    link.error_at = link.now()
    link.drift_ms_per_s = 0.0
    link.last_sync_write_at = None
    link.read_failures = 0
    assert link.due(tolerance_ms=40, now=link.now(), dot_id=rig.dot.device_id) == "reanchor"
    assert link.due(tolerance_ms=150, now=link.now(), dot_id=rig.dot.device_id) is None


def check_link_screen_bar(rig: Rig) -> None:
    _changes(rig, "link_screen_bar_to_hardware", False, field="bar")


def check_screen_bar_offset(rig: Rig) -> None:
    _changes(rig, "screen_bar_phase_offset_ms", 250, field="bar")


def check_screen_bar_min_glow(rig: Rig) -> None:
    from jrbar import daemon_controller

    settings = rig.controller.settings.with_device_display(
        daemon_controller.VIRTUAL_DEVICE_ID, "agent", name="Screen Bar", path=daemon_controller.VIRTUAL_DEVICE_ID
    ).with_device_brightness(daemon_controller.VIRTUAL_DEVICE_ID, 10)
    rig.controller.settings = settings
    rig.set("virtual_status_device_enabled", True)
    # ScreenBarHousingRenderProofTests.minimumGlowChangesTheRenderedFloor
    # measures this setting on the pixels. Here the device bytes and
    # linked program are the invariant.
    rig.set("screen_bar_min_glow", 0.25)
    rig.plan()
    before = rig.plan()
    rig.set("screen_bar_min_glow", 0.8)
    after = rig.plan()
    assert before["pro_bytes"] and before["dot_bytes"]
    for field in ("pro_bytes", "dot_bytes", "bar"):
        assert after[field] == before[field], field


#: Screen Bar geometry the app draws itself (``ScreenBarController``): none
#: of it is a device write or part of the lights frame, so the matrix names
#: where each one lives instead of pretending to measure it here.
APP_DRAWN = {
    "virtual_status_device_enabled": "the app shows or hides its Screen Bar window",
    "screen_bar_follow_alcove": "the app sizes the band to Alcove's capsule",
    "screen_bar_show_in_full_screen": "the app's window level over full-screen spaces",
    "screen_bar_gap_width": "the app's notch geometry",
    "screen_bar_wing_length": "the app's notch geometry",
    "screen_bar_notch_wings": "the app's wing slots beside the notch",
    "screen_bar_notch_profile": "the app's notch outline",
    "screen_bar_notch_corner": "the app's notch corner radius",
}

MATRIX = {
    "global_brightness_scale": check_global_brightness,
    "devices.N.enabled": check_enabled,
    "devices.N.led_display": check_led_display,
    "devices.N.brightness": check_brightness,
    "devices.N.auto_brightness_enabled": check_auto_brightness,
    "devices.N.provider_pin": check_provider_pin,
    "devices.N.signal_policy": check_signal_policy,
    "devices.N.blend_mode": check_blend_mode,
    "devices_linked": check_devices_linked,
    "linked_dot_scale": check_linked_dot_scale,
    "dot_role": check_dot_role,
    "dot_role_include_completions": check_include_completions,
    "linked_follow_brightness": check_follow_brightness,
    "dot_extend_style": check_extend_style,
    "dot_extend_side": check_extend_side,
    "linked_dot_phase_trim_ms": check_phase_trim,
    "linked_dot_clock_correction": check_clock_correction,
    "linked_sync_tolerance_ms": check_sync_tolerance,
    "link_screen_bar_to_hardware": check_link_screen_bar,
    "screen_bar_phase_offset_ms": check_screen_bar_offset,
    "screen_bar_min_glow": check_screen_bar_min_glow,
    # Not a path on the page (the Calibrate… sheet writes it), but an option
    # the page offers all the same.
    "calibration": check_calibration,
}


def test_every_devices_page_setting_is_in_the_matrix() -> None:
    """A control added to the Devices page without a row here fails: either
    it changes what a device is written, or it says why not."""
    paths = devices_page_paths()
    assert {"devices.N.led_display", "dot_role", "linked_dot_phase_trim_ms"} <= paths
    # Idle dimming applies to all lights and has its own scenarios in test_jrbar.
    global_dimming = {"idle_dim_enabled"}
    missing = sorted(paths - set(MATRIX) - set(APP_DRAWN) - global_dimming)
    assert missing == []


@pytest.mark.parametrize("path", sorted(MATRIX))
def test_the_option_does_something(rig: Rig, path: str) -> None:
    MATRIX[path](rig)


def test_the_linked_settings_decode_tolerantly_and_round_trip__and_1_more(tmp_path: Path) -> None:
    # --- scenario: missing_keys_take_the_defaults_continue_first
    """A file from before these keys existed gets the defaults: the Dot
    continues the strip (Jonathan's answer, "light flows Pro -> Dot"),
    past LED 7, clock-corrected, 40 ms, no trim, following the strip's
    brightness."""
    settings = settings_from_document({}, scratch_dir=tmp_path)
    assert settings.dot_extend_style == "continue"
    assert settings.dot_extend_side == "after_last"
    assert settings.linked_dot_clock_correction is True
    assert settings.linked_sync_tolerance_ms == 40.0
    assert settings.linked_dot_phase_trim_ms == 0.0
    assert settings.linked_follow_brightness is True

    # --- scenario: nonsense_decodes_to_defaults_and_numbers_clamp
    wrong = {
        "dot_extend_style": "sideways",
        "dot_extend_side": 7,
        "linked_dot_clock_correction": "maybe",
        "linked_sync_tolerance_ms": 5000,
        "linked_dot_phase_trim_ms": -900,
        "linked_follow_brightness": None,
    }
    settings = settings_from_document(wrong, scratch_dir=tmp_path)
    assert settings.dot_extend_style == "continue" and settings.dot_extend_side == "after_last"
    assert settings.linked_dot_clock_correction is True and settings.linked_follow_brightness is True
    assert settings.linked_sync_tolerance_ms == 200.0 and settings.linked_dot_phase_trim_ms == -250.0
    chosen = {
        "dot_extend_style": "mirror",
        "dot_extend_side": "before_first",
        "linked_dot_clock_correction": False,
        "linked_sync_tolerance_ms": 65,
        "linked_dot_phase_trim_ms": 35,
        "linked_follow_brightness": False,
    }
    written = settings_from_document(chosen, scratch_dir=tmp_path).to_dict()
    assert {key: written[key] for key in chosen} == {**chosen, "linked_sync_tolerance_ms": 65.0, "linked_dot_phase_trim_ms": 35.0}
    again = settings_from_document(written, scratch_dir=tmp_path).to_dict()
    assert {key: again[key] for key in chosen} == {key: written[key] for key in chosen}


def test_the_eject_guard_reports_what_launchd_really_has__and_2_more(tmp_path: Path) -> None:
    # --- scenario: installed_without_a_volume_protects_nothing
    """The shipped install: a plist with no volume UUID, RunAtLoad and
    KeepAlive false, launchd has never run it. Installed, protecting
    nothing -- and the reading says exactly that."""
    import plistlib

    from jrbar import sd_eject_guard_launch as guard

    paths = guard.SdEjectGuardPaths(
        scope="user",
        plist_path=tmp_path / "guard.plist",
        binary_path=tmp_path / "bin" / "guard",
        stdout_path=tmp_path / "out.log",
        stderr_path=tmp_path / "err.log",
    )
    paths.plist_path.write_bytes(plistlib.dumps(guard.build_sd_eject_guard_plist(paths)))
    printed = "state = not running\nruns = 0\nlast exit code = (never exited)\n"
    status = guard.sd_eject_guard_status(
        user_paths=paths, system_paths=paths, launchctl_print=lambda domain: (0, printed)
    )
    assert status.installed and status.loaded and not status.running
    assert status.runs == 0 and status.volume_uuid is None
    assert not status.run_at_load and not status.keep_alive
    assert status.protects is False
    assert status.to_dict()["protects"] is False

    # --- scenario: protect_installs_for_the_mounted_volume_only_on_request
    calls: list[dict] = []

    def installer(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(started=True)

    guard.protect_mounted_sidepulse(
        tmp_path / "SidePulse", installer=installer, uuid_reader=lambda volume: "5E1F0C2A-7B3D-4C8E-9A61-0D2F4B6C8E10"
    )
    assert calls == [{"scope": "user", "volume_uuid": "5E1F0C2A-7B3D-4C8E-9A61-0D2F4B6C8E10", "start": True}]
    with pytest.raises(guard.SdEjectGuardInstallError):
        guard.protect_mounted_sidepulse(tmp_path, installer=installer, uuid_reader=lambda volume: None)
    calls.clear()
    guard.release_sidepulse(installer=installer)
    assert calls == [{"scope": "user", "volume_uuid": None, "start": True}]

    # --- scenario: a_plist_with_the_uuid_protects
    paths.plist_path.write_bytes(
        plistlib.dumps(guard.build_sd_eject_guard_plist(paths, volume_uuid="5e1f0c2a-7b3d-4c8e-9a61-0d2f4b6c8e10"))
    )
    status = guard.sd_eject_guard_status(
        user_paths=paths, system_paths=paths, launchctl_print=lambda domain: (0, "state = running\nruns = 3\npid = 4242\n")
    )
    assert status.protects and status.running and status.runs == 3 and status.pid == 4242
    assert status.volume_uuid == "5E1F0C2A-7B3D-4C8E-9A61-0D2F4B6C8E10"


def test_check_sync_holds_both_devices_before_it_writes__and_3_more(rig: Rig) -> None:
    # --- scenario: refused_when_the_pair_is_not_ready
    """Check sync needs a linked Pro and Dot with the Dot extending the
    strip; anything else is refused with the reason, and nothing is held."""
    from jrbar.core_server import CommandError
    from jrbar.linked_check import start_check

    controller = rig.controller
    rig.plan()
    for path, value in (("devices_linked", False), ("dot_role", "asks")):
        before = controller.settings
        rig.set(path, value)
        with pytest.raises(CommandError) as refused:
            start_check(controller, {})
        assert refused.value.code == "not_ready"
        assert controller._core_held_preview_devices() == frozenset()
        controller.settings = before

    # --- scenario: both_holds_exist_before_either_device_is_written
    """A live command queued on the write worker used to land between the
    writes and the holds, paint over the flash and move the strip's
    recorded start. The holds come first now."""
    held_at_write: list[frozenset] = []
    for device_controller in (rig.pro_controller, rig.dot_controller):
        original = device_controller.sync_program

        def watching(program, state, *, _original=original, **kwargs):
            held_at_write.append(controller._core_held_preview_devices())
            return _original(program, state, **kwargs)

        device_controller.sync_program = watching
    reply = start_check(controller, {"seconds": 30})
    both = frozenset({rig.pro.device_id, rig.dot.device_id})
    assert held_at_write and all(held == both for held in held_at_write)
    assert controller._core_held_preview_devices() == both
    assert set(reply["devices"]) == set(both)
    assert controller._core_linked.check_until is not None
    assert controller._core_linked.dot_write.reason == "check"
    assert "FFFFFF" in rig.pro_controller.last_program.upper()

    # --- scenario: a_second_press_says_a_check_is_running
    with pytest.raises(CommandError) as busy:
        start_check(controller, {})
    assert busy.value.code == "busy" and "already running" in busy.value.message

    # --- scenario: a_reanchor_during_the_check_writes_the_held_dot_on_the_write_worker
    """The Dot is held by the check, so the ordinary write path would
    refuse the closed loop's re-anchor; the check writes it itself -- on
    the write worker, never inside the main thread's once-a-second tick,
    where a Dot's USB stall of two seconds would freeze the app."""
    link = controller._core_linked
    inside_worker = [False]
    run = controller._hardware_write_worker.submit

    def submit(command):
        inside_worker[0] = True
        try:
            run(command)
        finally:
            inside_worker[0] = False

    controller._hardware_write_worker = SimpleNamespace(submit=submit, discard_pending_prefix=lambda prefix: None)
    dot_writes_in_worker: list[bool] = []
    held_write = rig.dot_controller.sync_program

    def dot_write(program, state, **kwargs):
        dot_writes_in_worker.append(inside_worker[0])
        return held_write(program, state, **kwargs)

    rig.dot_controller.sync_program = dot_write
    before = link.dot_write
    link.read_due = lambda now: False
    link.due = lambda **_kwargs: "reanchor"
    controller._core_linked_sync_tick(time.monotonic())
    after = link.dot_write
    assert dot_writes_in_worker == [True]
    assert after is not before and after.reason == "check"
    assert controller._core_held_preview_devices() == both


def test_a_check_sync_the_strip_refuses_holds_nothing(rig: Rig) -> None:
    """A strip write that fails takes back both holds it registered, so the
    live program returns at the next refresh instead of in a minute."""
    from jrbar.core_server import CommandError
    from jrbar.linked_check import start_check

    controller = rig.controller
    rig.plan()

    def refuse(*_args, **_kwargs):
        raise OSError("card pulled")

    rig.pro_controller.sync_program = refuse
    with pytest.raises(CommandError) as refused:
        start_check(controller, {})
    assert refused.value.code == "refused"
    assert controller._core_held_preview_devices() == frozenset()
    assert controller._core_linked.check_until is None


def test_the_eject_guard_commands_answer_for_the_mounted_sidepulse__and_3_more(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # --- scenario: status_names_the_sidepulse_plugged_in_now
    from jrbar import eject_guard_commands, sd_eject_guard_launch
    from jrbar.core_server import CommandError

    monkeypatch.setattr(
        sd_eject_guard_launch,
        "sd_eject_guard_status",
        lambda: sd_eject_guard_launch.SdEjectGuardStatus(installed=True, runs=0),
    )
    monkeypatch.setattr(sd_eject_guard_launch, "mounted_volume_uuid", lambda root: "5E1F0C2A-7B3D-4C8E-9A61-0D2F4B6C8E10")
    document = eject_guard_commands.status(rig.controller, {})
    assert document["installed"] is True and document["protects"] is False
    assert document["mounted_volume_uuid"] == "5E1F0C2A-7B3D-4C8E-9A61-0D2F4B6C8E10"
    assert document["mounted_name"] == rig.pro.name
    assert document["protects_mounted"] is False

    # --- scenario: protect_with_no_sidepulse_mounted_is_refused
    """Only a mounted SidePulse can be protected; with none the command
    says so and installs nothing."""
    installs: list[object] = []
    monkeypatch.setattr(sd_eject_guard_launch, "protect_mounted_sidepulse", lambda root: installs.append(root))
    rig.controller.discover_device_candidates = lambda: []
    with pytest.raises(CommandError) as missing:
        eject_guard_commands.protect(rig.controller, {})
    assert missing.value.code == "not_found"
    assert installs == []
    assert eject_guard_commands.status(rig.controller, {})["mounted_volume_uuid"] is None

    # --- scenario: stop_protecting_puts_the_guard_back_to_nothing
    """Protected, the card refuses Finder's Eject; "Stop protecting"
    reinstalls the guard with no volume, reloaded so the running guard
    stops. With nothing protected there is nothing to stop."""
    releases: list[bool] = []
    monkeypatch.setattr(sd_eject_guard_launch, "release_sidepulse", lambda: releases.append(True))
    with pytest.raises(CommandError) as idle:
        eject_guard_commands.release(rig.controller, {})
    assert idle.value.code == "not_ready" and releases == []
    monkeypatch.setattr(
        sd_eject_guard_launch,
        "sd_eject_guard_status",
        lambda: sd_eject_guard_launch.SdEjectGuardStatus(
            installed=True, volume_uuid="5E1F0C2A-7B3D-4C8E-9A61-0D2F4B6C8E10", keep_alive=True, loaded=True
        ),
    )
    eject_guard_commands.release(rig.controller, {})
    assert releases == [True]

    # --- scenario: the_device_list_is_read_on_the_main_thread
    """The commands run off the main thread (launchctl can take seconds),
    and the device inventory is main-thread state: it is read through
    ``_core_on_main``, as the INIT.LED commands read it."""
    hops: list[str] = []

    def on_main(work):
        hops.append("main")
        return work()

    rig.controller._core_on_main = on_main
    eject_guard_commands.status(rig.controller, {})
    assert hops == ["main"]


def test_the_timing_readout_follows_the_measured_error__and_1_more(rig: Rig) -> None:
    # --- scenario: a_new_read_republishes_only_when_the_readout_moves
    """The sync tick used to update the phase error without sending a
    lights frame, so "Within N ms" showed whatever it was at the last
    write. It sends one now when the error reaches another 5 ms step or
    crosses the tolerance -- and not for a tenth of a millisecond."""
    from jrbar.core_runtime import doc_significant_equal

    controller = rig.controller
    rig.plan()
    rig.plan()
    sent: list[dict] = []
    controller._core = SimpleNamespace(publish_lights=sent.append)
    link = controller._core_linked
    now = link.now()
    link.last_read_at = now  # no fresh read due in this test
    link.phase_error_ms, link.error_at, link.drift_ms_per_s = 3.0, now, 0.0
    controller._core_publish_lights(force=True)
    count = len(sent)
    link.phase_error_ms = 3.4
    controller._core_linked_sync_tick(now)
    assert len(sent) == count
    link.phase_error_ms = 12.0
    controller._core_linked_sync_tick(now)
    assert len(sent) == count + 1 and sent[-1]["dot_link"]["phase_error_ms"] == 12.0
    # Past the tolerance, with the last re-anchor too recent for another:
    # the readout says "Re-syncing" at once rather than at the next write.
    link.last_sync_write_at = now
    link.phase_error_ms = 45.0
    controller._core_linked_sync_tick(now)
    assert len(sent) == count + 2 and sent[-1]["dot_link"]["phase_error_ms"] == 45.0
    # A drift of a tenth of a millisecond alone is not a new frame.
    first = controller._core_build_lights()
    link.phase_error_ms = 45.1
    assert doc_significant_equal("lights", first, controller._core_build_lights())

    # --- scenario: a_running_check_names_one_end_on_every_build
    """``check_until`` was recomputed from the clock on every build, so
    each one looked like a new frame for the whole minute."""
    from jrbar.linked_check import start_check

    start_check(controller, {"seconds": 30})
    first = controller._core_build_lights()
    second = controller._core_build_lights()
    assert first["dot_link"]["check_until"] == second["dot_link"]["check_until"] is not None
    assert doc_significant_equal("lights", first, second)


def test_a_refused_reanchor_is_not_carried_to_the_next_dot_write(rig: Rig) -> None:
    """The closed loop asks for a Dot-only re-anchor while a calibration
    preview holds the Dot, so the write path refuses it. That request used
    to stay pending: the next ordinary Dot write took it, bypassed the
    deduper and was logged and counted as a re-sync."""
    from jrbar.core_runtime import _Preview

    controller = rig.controller
    rig.plan()
    rig.plan()
    link = controller._core_linked
    controller._core_previews["dot"] = _Preview(
        "#FFFFFF", time.monotonic() + 60, time.time(), (rig.dot.device_id,), held=True
    )
    assert controller._core_linked_request_dot_write("reanchor")
    controller._core_previews.pop("dot")
    # The Dot's role taken away by the time the queued write runs: refused
    # the same way.
    rig.set("dot_role", "status")
    assert controller._core_linked_request_dot_write("reanchor")
    rig.set("dot_role", "extend")
    rig.set("linked_dot_scale", 0.6)
    rig.plan()
    assert link.dot_write is not None and link.dot_write.reason != "reanchor"
    assert link.document(dot_id=rig.dot.device_id, tolerance_ms=40, correction=True)["sync_writes_hour"] == 0


def test_a_dot_write_does_not_read_the_dot_on_the_write_worker(rig: Rig) -> None:
    """Every changed Dot write used to read STATUS.TXT right after, on the
    worker that carries the strip too: a stalled Dot held the strip's next
    command for half a second, and the Dot was read far more often than
    once in 20 s. The loop's own reads are the only ones now."""
    controller = rig.controller
    link = controller._core_linked
    reads: list[object] = []
    link.reader = lambda root: reads.append(root)
    link.last_read_at = link.now()
    rig.plan()
    rig.set("linked_dot_scale", 0.7)
    rig.plan()
    assert link.dot_write is not None
    assert reads == []


def test_a_foreign_write_is_answered_once_then_left_alone(tmp_path: Path, monkeypatch) -> None:
    """At the reassert cadence (never faster) a fresh read compares the
    device with what JR-Bar last wrote. The first foreign write is written
    over once and noted; a second inside ten minutes stops the rewrites so
    the two apps never fight over the flash. JR-Bar's own next change still
    goes out."""
    from jrbar.led_status import AgentLedController, LedDisplayState

    clock = [time.monotonic()]
    monkeypatch.setattr("jrbar.led_status.time.monotonic", lambda: clock[0])
    volume = tmp_path / "SidePulsePro"
    volume.mkdir()
    target = volume / "LEDS.LED"
    target.write_text("off\n", encoding="utf-8")
    controller = AgentLedController(device_path=target)
    reads: list[Path] = []

    def reader(path: Path) -> str:
        reads.append(path)
        return path.read_text(encoding="utf-8")

    controller.foreign_status_reader = reader
    program = "#00E5FF 1s cosine\n#000000 1s cosine\nrepeat"
    assert controller.sync_program(program, LedDisplayState.WORKING).changed
    # Inside the reassert window nothing is read at all.
    assert not controller.sync_program(program, LedDisplayState.WORKING).changed
    assert reads == []

    def reassert():
        clock[0] += controller.reassert_after_seconds + 1
        return controller.sync_program(program, LedDisplayState.WORKING)

    # Nobody else wrote: our program is still there, so nothing is written
    # and its loop is not restarted.
    assert not reassert().changed and len(reads) == 1 and controller.foreign_writes == []
    target.write_text("#FF00FF\n", encoding="utf-8")
    first = reassert()
    assert first.changed and len(controller.foreign_writes) == 1
    assert not controller.foreign_write_paused
    assert "#FF00FF" not in target.read_text(encoding="utf-8")
    target.write_text("#FF00FF\n", encoding="utf-8")
    second = reassert()
    assert not second.changed and controller.foreign_write_paused
    assert target.read_text(encoding="utf-8") == "#FF00FF\n"
    # A third reassert still leaves the other writer alone.
    assert not reassert().changed
    # JR-Bar's own new program goes out regardless.
    assert controller.sync_program("#FFB000 1s cosine\n#000000 1s cosine\nrepeat", LedDisplayState.WORKING).changed
    assert not controller.foreign_write_paused


def test_the_lights_frame_carries_the_foreign_write_receipt(rig: Rig) -> None:
    rig.plan()
    controller = rig.pro_controller
    controller.foreign_writes = [time.monotonic()]
    controller.foreign_write_paused = False
    receipts = rig.controller._core_build_lights()["device_receipts"]
    assert receipts[rig.pro.device_id]["foreign_writes"] == 1
    assert receipts[rig.pro.device_id]["paused"] is False
    assert rig.dot.device_id not in receipts


def _wait_for_the_linked_look(controller) -> None:
    for thread in threading.enumerate():
        if thread.name == "jrbar-linked-look":
            thread.join(10)
    assert controller._linked_read


def test_a_linked_dot_is_looked_at_off_the_shared_write_worker(rig: Rig, monkeypatch) -> None:
    """A linked pair showing one unchanged program is left alone, both of it:
    a strip rewrite would restart the Dot too. The Dot's own file is looked at
    on another thread, because a stalled Dot read on the write worker the two
    share once held the strip's next command for half a second. A program
    somebody else put on the Dot is still written over."""
    clock = [time.monotonic()]
    monkeypatch.setattr("jrbar.led_status.time.monotonic", lambda: clock[0])
    first = rig.plan()
    assert first["dot"], "the linked Dot was never written"
    # The daemon fixture's threads never run; this look has to.
    monkeypatch.setattr(threading, "Thread", REAL_THREAD)
    worker = threading.current_thread()
    readers: list[threading.Thread] = []

    def look(path: Path) -> str:
        readers.append(threading.current_thread())
        return path.read_text()

    rig.dot_controller.foreign_status_reader = look
    rig.pro_controller.foreign_status_reader = lambda path: path.read_text()

    def next_look() -> dict[str, Any]:
        clock[0] += rig.pro_controller.reassert_after_seconds + 1
        rig.plan()
        _wait_for_the_linked_look(rig.dot_controller)
        return rig.plan()

    quiet = next_look()
    assert (quiet["pro_bytes"], quiet["dot_bytes"]) == (first["pro_bytes"], first["dot_bytes"])
    assert len(readers) == 1 and worker not in readers

    rig.dot.target.write_text("#FF00FF\n", encoding="utf-8")
    next_look()
    assert "#FF00FF" not in rig.dot.target.read_text(encoding="utf-8")
    receipts = rig.controller._core_build_lights()["device_receipts"]
    assert receipts[rig.dot.device_id]["foreign_writes"] == 1


def test_a_battery_display_that_does_not_change_is_written_once(rig: Rig, monkeypatch) -> None:
    """The charging program loops on the device by itself. It used to be
    written again on every refresh, which restarted its pulse each time."""
    from jrbar.battery import BatterySnapshot

    clock = [time.monotonic()]
    monkeypatch.setattr("jrbar.led_status.time.monotonic", lambda: clock[0])
    rig.battery = BatterySnapshot(percent=40, is_plugged=True, is_charging=True, adapter_watts=70)
    rig.controller.active_led_display_kind_for_device = lambda *_args: "battery"
    writes: list[str] = []
    from jrbar import led_status

    real = led_status.write_led_program

    def counted(program, **kwargs):
        if Path(kwargs["device_path"]) == rig.pro.target:
            writes.append(program)
        return real(program, **kwargs)

    monkeypatch.setattr(led_status, "write_led_program", counted)
    for _ in range(4):
        rig.plan()
        clock[0] += 15.0
    assert len(writes) == 1 and "repeat" in writes[0]
    rig.pro_controller.foreign_status_reader = lambda path: path.read_text()
    rig.pro.target.write_text("#FF00FF\n", encoding="utf-8")
    clock[0] += rig.pro_controller.reassert_after_seconds
    rig.plan()
    assert len(writes) == 2, "a program somebody else wrote was not put back"


def test_the_creator_micro_receipts_stay_truthful__and_2_more(headless_daemon) -> None:  # noqa: F811
    # --- scenario: a_pad_that_is_paired_but_not_found_says_reconnecting_not_found
    """The pad is paired but Bluetooth says Not Connected: the receipt says
    "reconnecting" with the device's own "not found", and the card never
    claims a connection."""
    from jrbar.optional_integration_runtime import CreatorMicroOutputReceipt

    controller = headless_daemon
    controller._core_deck_probe_rows = lambda: []
    controller._core_deck_integration = lambda: (True, "A1B2C3D4E5F6")
    controller.applyCreatorMicroOutputReceipt_(
        CreatorMicroOutputReceipt(False, "reconnecting", "Creator Micro 2 not found")
    )
    receipt = controller._core_deck_receipt
    assert receipt["code"] == "reconnecting"
    assert receipt["detail"] == "Creator Micro 2 not found"
    assert receipt["message"] == "Creator Micro 2: reconnecting."
    device = controller._core_deck_document([])["device"]
    assert device["connected"] is False
    assert device["receipt"]["code"] == "reconnecting"

    # --- scenario: no_device_is_worded_as_nothing_connected
    controller.applyCreatorMicroOutputReceipt_(CreatorMicroOutputReceipt(False, "no_device"))
    assert controller._core_deck_receipt["message"] == "No Creator Micro 2 is connected."
    assert controller._core_deck_document([])["device"]["connected"] is False

    # --- scenario: the_same_receipt_twice_is_one_receipt
    stamp = controller._core_deck_receipt["at"]
    controller.applyCreatorMicroOutputReceipt_(CreatorMicroOutputReceipt(False, "no_device"))
    assert controller._core_deck_receipt["at"] == stamp


@pytest.mark.parametrize("index", [0, 1], ids=["sidepulse", "pulsedot"])
def test_disabled_device_receives_zero_commands(rig: Rig, index: int) -> None:
    rig.plan()
    device = (rig.pro, rig.dot)[index]
    rig.set(f"devices.{index}.enabled", False)
    submitted = []
    rig.controller._hardware_write_worker = SimpleNamespace(
        submit=submitted.append, discard_pending_prefix=lambda _prefix: None,
    )
    before = device.target.read_bytes()
    rig.plan()
    assert submitted  # The enabled sibling still receives commands.
    for command in submitted:
        payload = command.payload
        requests = getattr(payload, "requests", (payload,))
        assert all(request.device.device_id != device.device_id for request in requests)
    assert device.target.read_bytes() == before
