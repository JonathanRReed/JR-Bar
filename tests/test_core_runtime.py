"""The headless controller: launches without any AppKit surface, publishes
through the core server, and answers commands on the main thread."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import MagicMock

import pytest

from jrbar import core_runtime, status_bar
from jrbar.core_runtime import (
    command_names,
    device_transitions,
    get_path,
    mono_to_epoch,
    screen_bar_anchor,
    set_path,
    settings_from_document,
)
from jrbar.core_server import CommandError
from jrbar.notification_arbitration import HeadlessNotificationClient

REQUIRED_COMMANDS = {
    "open_session", "answer_ask", "snooze", "clear_completed", "undo_clear", "set_setting",
    "reset_settings", "set_brightness", "set_device_display", "apply_calibration", "preview_program",
    "preview_calibration", "end_calibration_preview",
    "apply_effect", "refresh_usage", "install_hooks", "uninstall_hooks", "set_closed_lid_policy",
    "quiet", "list_history", "doctor", "quit",
    # app-proposed extensions (app/README.md): Effect Studio and Usage Center
    "list_effects", "render_effect", "list_assignments", "set_assignment", "clear_assignment",
    "import_effect_pack", "export_effect_pack", "remove_effect_pack", "usage_history",
    "usage_graph", "usage_report",
    # History/remote/Scene-pack extensions the app's stores already call.
    "mark_history_seen", "dismiss_session", "serve_token",
    "list_scene_packs", "import_scene_pack", "preview_scene_pack",
}


def test_every_protocol_command_is_registered__and_2_more() -> None:
    # --- scenario: every_protocol_command_is_registered
    assert REQUIRED_COMMANDS <= set(command_names())
    # The Python windows are retired; nothing on the socket opens one.
    assert "open_legacy_window" not in set(command_names())

    # --- scenario: path_helpers
    document = {"colors": {"agent_colors": {"claude": "#D97757"}}, "devices": [{"brightness": 255}]}
    assert get_path(document, "colors.agent_colors.claude") == ("#D97757", True)
    assert get_path(document, "devices.0.brightness") == (255, True)
    assert get_path(document, "devices.3.brightness") == (None, False)
    assert set_path(document, "devices.0.brightness", 128) is True
    assert document["devices"][0]["brightness"] == 128
    assert set_path(document, "devices.9.brightness", 1) is False
    assert set_path(document, "new.nested.key", True) is True
    assert document["new"] == {"nested": {"key": True}}
    assert set_path(document, "", 1) is False

    # --- scenario: screen_bar_follows_the_strip_anchor_when_linked
    assert screen_bar_anchor(200.0, 100.0, linked=True) == 100.0
    assert screen_bar_anchor(50.0, 100.0, linked=True) == 100.0
    assert screen_bar_anchor(200.0, 100.0, linked=False) == 200.0
    assert screen_bar_anchor(200.0, None, linked=True) == 200.0
    assert screen_bar_anchor(None, None, linked=True) is None


def test_the_headless_controller_has_no_way_to_open_a_window() -> None:
    """The daemon composes the controller in a fresh interpreter: the class it
    serves with must not carry the retired Settings window's entry points, and
    composing it must not import the window's modules."""
    script = """
RETIRED_WINDOW_MODULES = {
    "jrbar.settings_window",
    "jrbar.native_ui",
    "jrbar.settings_window_controls",
    "jrbar.settings_category_runtime",
    "jrbar.onboarding_runtime",
    "jrbar.global_action_settings_pane",
    "jrbar.dnd_settings_pane",
    "jrbar.deck_settings_pane",
}
import json
import sys

from jrbar import core_runtime
from jrbar.application_composition import compose_status_bar_application

compose_status_bar_application()
controller_class = core_runtime.build_headless_controller_class()
assert not [name for name in sys.modules if name in RETIRED_WINDOW_MODULES], sorted(
    name for name in sys.modules if name in RETIRED_WINDOW_MODULES
)
retired = [
    name
    for name in (
        "show_settings_window",
        "ensure_settings_pane",
        "ensure_all_settings_panes",
        "select_settings_pane",
        "show_colors_window",
        "openColorsWindow_",
    )
    if hasattr(controller_class, name)
]
assert retired == [], retired
print(json.dumps({"ok": True}))
"""
    with tempfile.TemporaryDirectory() as tempdir:
        env = os.environ.copy()
        env["SIDEPULSE_TESTING"] = "1"
        env["HOME"] = tempdir
        env["PYTHONPATH"] = str(Path(core_runtime.__file__).resolve().parents[1])
        # A `python -c` child under PYTEST_CURRENT_TEST is the provider
        # module's import probe, which swaps the real controller for
        # stand-ins; this child needs the real composition.
        env.pop("PYTEST_CURRENT_TEST", None)
        completed = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    assert completed.returncode == 0, completed.stderr
    assert '"ok": true' in completed.stdout



def test_device_transitions_use_the_mount_and_identity__and_1_more(tmp_path) -> None:
    pro_root = tmp_path / "SidePulse"
    pro_root.mkdir()
    dot_root = tmp_path / "PulseDot"
    dot_root.mkdir()

    def device(device_id, name, root, connected=True):
        return SimpleNamespace(
            device_id=device_id, name=name, connected=connected, root=root, target=root / "LEDS.LED",
        )

    path_row = device(str(pro_root), "SidePulse", pro_root)
    serial_row = device("sidepulse:pro:serial:67", "SidePulse", pro_root)
    before, events = device_transitions(None, [path_row])
    assert events == []
    after, events = device_transitions(before, [serial_row])
    assert events == []
    dot = device(str(dot_root), "PulseDot", dot_root)
    serial_row.connected = False
    _, events = device_transitions(after, [serial_row, dot])
    assert events == [
        ("device_connected", "PulseDot", str(dot_root)),
        ("device_disconnected", "SidePulse", "sidepulse:pro:serial:67"),
    ]
    path_row.connected = False
    serial_row.connected = True
    assert device_transitions(before, [path_row, serial_row])[1] == []

    # --- scenario: mono_to_epoch_is_wall_clock_aligned
    import time

    now_mono = time.monotonic()
    assert abs(mono_to_epoch(now_mono) - time.time()) < 0.05
    assert mono_to_epoch(None) is None
    assert mono_to_epoch(True) is None



def test_escalation_since_is_fixed_for_the_episode_and_does_not_move_across_sleep__and_3_more(headless) -> None:
    # --- scenario: a_stopped_monotonic_clock_does_not_move_since
    """The monotonic clock stops while the Mac sleeps and the wall clock
    does not, so re-converting the stamp on every build slid ``since``
    forward by the length of the nap. The epoch is fixed once."""
    controller = headless
    controller.ask_blocked_since = 100.0
    first = controller._core_escalation_since(wall=lambda: 1_000_000.0, mono=lambda: 160.0)
    assert first == 1_000_000.0 - 60.0
    eight_hours = 8 * 3600.0
    later = controller._core_escalation_since(wall=lambda: 1_000_000.0 + eight_hours, mono=lambda: 160.0)
    assert later == first
    # Awake time passing moves nothing either: the stamp is the episode's.
    assert controller._core_escalation_since(wall=lambda: 1_000_000.0 + eight_hours + 5.0, mono=lambda: 165.0) == first

    # --- scenario: a_new_monotonic_stamp_is_a_new_episode
    controller.ask_blocked_since = 150.0  # Resume Escalation, or a new oldest ask
    restarted = controller._core_escalation_since(wall=lambda: 2_000_000.0, mono=lambda: 170.0)
    assert restarted == 2_000_000.0 - 20.0
    assert controller._core_escalation_since(wall=lambda: 2_000_500.0, mono=lambda: 170.0) == restarted

    # --- scenario: assigning_the_same_stamp_again_does_not_re_anchor
    controller.ask_blocked_since = 150.0
    assert controller._core_escalation_since(wall=lambda: 9_000_000.0, mono=lambda: 999.0) == restarted

    # --- scenario: no_ask_blocking_clears_the_anchor
    controller.ask_blocked_since = None
    assert controller._core_escalation_since(wall=lambda: 1.0, mono=lambda: 1.0) is None
    assert controller._core_escalation_anchor is None
    controller.ask_blocked_since = 150.0
    assert controller._core_escalation_since(wall=lambda: 3_000_000.0, mono=lambda: 160.0) == 3_000_000.0 - 10.0


def test_a_blocking_ask_does_not_churn_the_state_document(headless) -> None:
    """``since`` used to jitter by microseconds on every build, so the
    significance check never saw two equal state documents while an ask
    blocked, and every build broadcast."""
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    controller.refresh_intake_report = lambda: None
    controller.last_snapshot = _visibility_snapshot(time.time())
    controller.ask_blocked_since = time.monotonic() - 30.0
    server = controller._core
    server.published.clear()

    first = controller._core_build_state()
    second = controller._core_build_state()
    assert first["escalation"]["since"] is not None
    assert first["escalation"]["since"] == second["escalation"]["since"]

    controller._core_publish_state()
    controller._core_publish_state()
    controller._core_publish_state()
    assert [kind for kind, _ in server.published] == ["state"]


def test_since_holds_across_builds_while_an_ask_blocks(headless) -> None:
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    controller.refresh_intake_report = lambda: None
    controller.last_snapshot = _visibility_snapshot(time.time())
    controller.ask_blocked_since = time.monotonic() - 400.0
    assert controller.current_escalation_stage() > 0

    one = controller._core_build_state()
    two = controller._core_build_state()

    assert one["escalation"]["stage"] == two["escalation"]["stage"] != "none"
    assert one["escalation"]["since"] is not None
    assert one["escalation"]["since"] == two["escalation"]["since"]
    assert two["now"] >= one["now"]
    # The episode began about 400 s before the build, on the wall clock.
    assert one["now"] - one["escalation"]["since"] == pytest.approx(400.0, abs=5.0)


def test_settings_round_trip_validates_through_the_real_loader(tmp_path: Path) -> None:
    from jrbar.settings import AgentMonitorSettings

    document = AgentMonitorSettings().to_dict()
    document["alert_burst"] = 5
    document["idle_dim_fraction"] = 0.42
    document["closed_lid_awake_policy"] = "not-a-policy"
    settings = settings_from_document(document, scratch_dir=tmp_path)
    assert settings.alert_burst == 5
    assert settings.idle_dim_fraction == 0.42
    # An invalid enum value falls back to the default instead of raising.
    assert settings.closed_lid_awake_policy == AgentMonitorSettings().closed_lid_awake_policy
    # Validated in memory: no scratch file to open, chmod and scan.
    assert not (tmp_path / "core-tmp").exists()


def test_settings_from_document_matches_loading_the_same_file(tmp_path: Path) -> None:
    """The in-memory check takes exactly what loading a file holding the
    same document takes, schema gates included."""
    import json as _json

    from jrbar.settings import AgentMonitorSettings, load_settings

    base = AgentMonitorSettings().to_dict()
    base["alert_burst"] = 6
    base["idle_dim_fraction"] = 2.5
    base["devices"] = [{"id": "sidepulse:pro:serial:1", "name": "Strip", "path": "/Volumes/X", "brightness": 900}]
    variants = {
        "plain": dict(base),
        "newer schema": {**base, "settings_schema_version": 99},
        "bad schema": {**base, "settings_schema_version": "two"},
        "ancient schema": {**base, "settings_schema_version": 0},
        "current schema": {**base, "settings_schema_version": 2},
    }
    for label, document in variants.items():
        target = tmp_path / f"{label}.json"
        target.write_text(_json.dumps(document), encoding="utf-8")
        target.chmod(0o600)
        from_file = load_settings(target)
        assert settings_from_document(document) == from_file, label
    assert settings_from_document(variants["bad schema"]) == AgentMonitorSettings()


def test_headless_notification_client_never_delivers() -> None:
    client = HeadlessNotificationClient()
    assert client.deliver("id", "title", "body", {}) is False
    assert client.set_delegate(object()) is False


class _TimerAPI:
    calls: ClassVar[list[tuple[float, str, bool]]] = []

    @classmethod
    def scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(cls, interval, _target, selector, _info, repeats):
        cls.calls.append((interval, selector, repeats))
        return SimpleNamespace(invalidate=lambda: None)


REAL_THREAD = threading.Thread
_FROZEN: list[bool] = []


class _Thread:
    def __init__(self, *, target, daemon, name=None, args=()):
        self.target = target
        self.daemon = daemon
        self.name = name

    ident = None

    def start(self) -> None:
        return None

    def is_alive(self) -> bool:
        return False

    def join(self, timeout=None) -> None:
        return None


class _FakeServer:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.socket_path = kwargs.get("socket_path") or Path("/tmp/core.sock")
        self.published: list[tuple[str, dict]] = []
        self.client_count = 0
        self.stopped = False

    def start(self):
        return self.socket_path

    def stop(self, *, timeout_seconds: float = 2.0) -> None:
        self.stopped = True

    def publish_state(self, document):
        self.published.append(("state", document))

    def publish_lights(self, document):
        self.published.append(("lights", document))

    def publish_settings(self, document):
        self.published.append(("settings", document))

    def publish_event(self, document):
        self.published.append(("event", document))
        return document

    def publish_log(self, line, *, level="info"):
        self.published.append(("log", {"message": line}))


class _FakeDrainer:
    instances: ClassVar[list] = []
    # Launch steps in the order they ran: "drain" for the synchronous pass,
    # "start" for the interval thread; a test adds its own marks.
    order: ClassVar[list[str]] = []

    def __init__(self, submit, **kwargs) -> None:
        self.submit = submit
        self.started = False
        _FakeDrainer.instances.append(self)

    def drain_now(self) -> int:
        _FakeDrainer.order.append("drain")
        return 0

    def start(self) -> None:
        self.started = True
        _FakeDrainer.order.append("start")

    def stop(self, timeout_seconds: float = 1.0) -> None:
        self.started = False


@pytest.fixture
def headless(request: pytest.FixtureRequest, tmp_path: Path):
    # Scenario resets must not remove the fixture's inert workers and timers.
    monkeypatch = pytest.MonkeyPatch()
    request.addfinalizer(monkeypatch.undo)
    monkeypatch.setattr(status_bar, "default_settings_path", lambda: tmp_path / "settings.json")
    monkeypatch.setattr(status_bar, "default_latest_state_path", lambda: tmp_path / "latest.json")
    monkeypatch.setattr(status_bar, "default_activity_ledger_path", lambda: tmp_path / "activity-ledger.json")
    monkeypatch.setattr(status_bar, "discover_devices", lambda: [])
    monkeypatch.setattr(status_bar.focus_sync, "active_focus_mode_identifiers", lambda: [])

    def forbidden_status_bar():
        raise AssertionError("headless mode created a status item")

    monkeypatch.setattr(status_bar, "NSStatusBar", SimpleNamespace(systemStatusBar=forbidden_status_bar))
    monkeypatch.setattr(core_runtime, "NSTimer", _TimerAPI)
    monkeypatch.setattr(core_runtime, "NSApp", SimpleNamespace(setActivationPolicy_=MagicMock(), terminate_=MagicMock()))
    monkeypatch.setattr(core_runtime, "CoreServer", _FakeServer)
    monkeypatch.setattr(core_runtime, "PendingHookDrainer", _FakeDrainer)
    monkeypatch.setattr(core_runtime.threading, "Thread", _Thread)
    monkeypatch.setattr(core_runtime, "default_state_dir", lambda *_: tmp_path / "state")
    # The deferred launch freezes the heap; in the test process that would
    # freeze every test's objects.
    monkeypatch.setattr(core_runtime, "_freeze_launch_heap", lambda: _FROZEN.append(True))
    _TimerAPI.calls.clear()
    _FakeDrainer.instances.clear()
    _FakeDrainer.order.clear()

    controller_class = core_runtime.build_headless_controller_class()
    assert controller_class.headless is True
    controller = controller_class.alloc().init()
    # These fixtures supply their inventory directly instead of running the worker.
    # Tests for the first scan clear this flag before applying a result.
    controller._core_device_inventory_known = True
    # What the daemon really builds, kept for the test that pins its type.
    controller.screen_bar_as_built = controller.virtual_status_device
    controller.virtual_status_device = SimpleNamespace(
        show=MagicMock(name="show"),
        hide=MagicMock(name="hide"),
        terminate=MagicMock(name="terminate"),
        headless=True,
        _enabled=False,
        _live_program_call=None,
    )
    for name in (
        "load_operator_local_state", "trim_oversized_state_logs", "start_event_server",
        "start_cloud_ingest_server", "replay_debug_logs", "_install_dnd_environment_observers",
        "_refresh_dnd_environment", "refresh_installed_agent_inventory",
        "_install_accessibility_display_observer", "reconcile_lid_observation",
        "start_remote_peer_timer", "start_remote_peer_refresh", "refresh_intake_report",
    ):
        setattr(controller, name, MagicMock(name=name))
    controller.refresh_ = MagicMock(name="refresh_")
    # No real threads exist in this harness — deliver deck input inline.
    controller._deck_deliver_inline = True
    return controller


def test_headless_fixture_keeps_workers_inert_after_scenario_reset(headless, monkeypatch) -> None:
    monkeypatch.undo()
    ran = threading.Event()
    worker = threading.Thread(target=ran.set, daemon=True)
    worker.start()
    worker.join(timeout=5.0)
    assert not ran.is_set(), "a scenario reset must not start real daemon workers"


def test_parallel_hook_hints_share_one_bounded_refresh_and_keep_urgency(headless, monkeypatch):
    controller = headless
    arms = []
    observed = []
    monkeypatch.setattr(controller, "performSelectorOnMainThread_withObject_waitUntilDone_",
        lambda selector, payload, wait: getattr(controller, selector.replace(":", "_"))(payload))
    def arm(delay, target, selector, repeats):
        timer = SimpleNamespace(cancelled=False)
        timer.invalidate = lambda: setattr(timer, "cancelled", True)
        arms.append((delay, target, selector, repeats, timer))
        return timer

    monkeypatch.setattr(core_runtime, "_schedule_timer", arm)
    controller.event_refresh_pending = False
    controller._core_event_refresh_timer = None
    controller.refreshFromEvent_ = lambda _: observed.append(controller._event_refresh_urgent)
    controller.schedule_event_refresh()
    controller.schedule_event_refresh(urgent=True)
    controller.schedule_event_refresh()
    assert len(arms) == 2 and arms[0][4].cancelled
    assert arms[1][0] <= 0.05 and arms[1][3] is False
    assert observed == []
    controller.coreFlushEventRefresh_(arms[0][4])
    assert observed == []
    controller.coreFlushEventRefresh_(arms[1][4])
    assert observed == [True]
    assert controller._core_event_refresh_timer is None
    controller.event_refresh_pending = False
    controller.coreFlushEventRefresh_(None)
    assert observed == [True], "a refresh that already covered the hints owes no second pass"


def test_the_daemons_screen_bar_is_the_headless_one_that_draws_nothing(headless) -> None:
    from jrbar.headless_screen_bar import HeadlessScreenBar

    built = headless.screen_bar_as_built

    assert type(built) is HeadlessScreenBar
    assert built.window is None
    assert built.presentation_scheduler_inputs().screen_bar_enabled is False
    assert built._live_program_call is None


def test_headless_launch_skips_every_appkit_surface_and_serves__and_2_more(headless) -> None:
    # --- scenario: headless_launch_skips_every_appkit_surface_and_serves
    controller = headless
    controller.start_event_server.side_effect = lambda: _FakeDrainer.order.append("ingress")
    controller.applicationDidFinishLaunching_(None)
    # The spooled backlog drains before the ingress socket opens, so no
    # live hook can overtake it; the interval thread starts after.
    assert _FakeDrainer.order == ["drain", "ingress", "start"]
    assert len(_FakeDrainer.instances) == 1
    controller.virtual_status_device.show.assert_not_called()
    controller.virtual_status_device.hide.assert_called()
    selectors = [selector for _interval, selector, _repeats in _TimerAPI.calls]
    assert "refresh:" in selectors and "pollLiveness:" in selectors and "coreSettingsRecovery:" in selectors
    assert "coreHousekeepingTick:" not in selectors
    assert "coreSupervisionTick:" not in selectors
    assert isinstance(controller.notification_client, HeadlessNotificationClient)
    server = controller._core
    assert isinstance(server, _FakeServer)
    assert _FakeDrainer.instances and _FakeDrainer.instances[0].started
    # The settings document went out as soon as the server was up.
    assert any(kind == "settings" for kind, _ in server.published)
    controller.refresh_.assert_called()

    # --- scenario: volatile_only_rebuilds_are_not_republished
    """The wire dedupe can never see two identical state/lights frames --
    `now`, `generation` and the ages tick every build -- so the publish
    layer compares significance with the volatile paths stripped. A quiet
    rebuild must not broadcast; a real change still must."""
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    controller.refresh_intake_report = lambda: None
    controller.last_snapshot = _visibility_snapshot(time.time())
    server = controller._core
    server.published.clear()

    controller._core_publish_state()
    controller._core_publish_lights()
    assert [kind for kind, _ in server.published] == ["state", "lights"]

    controller._core_publish_state()
    controller._core_publish_lights()
    controller._core_publish_state()
    controller._core_publish_lights()
    assert [kind for kind, _ in server.published] == ["state", "lights"]

    # A real change still publishes.
    controller.last_snapshot = SimpleNamespace(statuses=[], stale_statuses=())
    controller._core_publish_state()
    assert [kind for kind, _ in server.published][-1] == "state"
    assert len(server.published) == 3

    # --- scenario: settings_property_bumps_the_generation_and_republishes
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    server = controller._core
    before = controller._core_settings_generation
    server.published.clear()
    controller.settings = controller.settings.with_alert_burst(4)
    assert controller._core_settings_generation == before + 1
    kinds = [kind for kind, _ in server.published]
    assert kinds == ["settings"]
    assert server.published[0][1]["document"]["alert_burst"] == 4
    assert server.published[0][1]["generation"] == before + 1



def test_ready_comes_before_the_pad_the_agents_and_the_peers(headless, monkeypatch) -> None:
    """'core: ready' means the socket answers; what the first client does
    not need starts one run-loop pass later, each step on its own, and the
    pass logs one launch timing line."""
    from jrbar import daemon_controller as legacy
    from jrbar import optional_integration_runtime

    lines: list[str] = []
    monkeypatch.setattr(legacy, "log_status_bar", lines.append)
    started: list[object] = []
    monkeypatch.setattr(
        optional_integration_runtime,
        "start_optional_integration_runtime",
        lambda target: started.append(target) or "runtime",
    )
    controller = headless
    controller._core_deck_probe_now = MagicMock(name="_core_deck_probe_now")
    controller._core_deck_integration = lambda: (True, "synthetic-pad")
    controller.applicationDidFinishLaunching_(None)
    assert any(line.startswith("core: ready") for line in lines)
    assert (0.0, "coreLaunchDeferred:", False) in _TimerAPI.calls
    assert started == []
    controller._core_deck_probe_now.assert_not_called()
    controller.refresh_installed_agent_inventory.assert_not_called()

    # One step failing never keeps the next from starting.
    controller.refresh_installed_agent_inventory.side_effect = RuntimeError("roots gone")
    _FROZEN.clear()
    controller.coreLaunchDeferred_(None)
    # The launch heap is frozen out of every later full collection.
    assert _FROZEN == [True]
    assert started == [controller]
    assert controller._jrbar_optional_integration_runtime == "runtime"
    controller._core_deck_probe_now.assert_called_once_with()
    controller.refresh_installed_agent_inventory.assert_called_once_with()
    assert any("deferred launch step installed agents failed: roots gone" in line for line in lines)
    timing = [line for line in lines if line.startswith("core: launch timing ")]
    assert len(timing) == 1
    assert "launch_to_ready=" in timing[0] and "deferred=" in timing[0]

    # A runtime a deck_set_settings restart already started is kept, not
    # orphaned behind a second one.
    started.clear()
    controller._jrbar_optional_integration_runtime = "restarted"
    controller.coreLaunchDeferred_(None)
    assert started == []
    assert controller._jrbar_optional_integration_runtime == "restarted"

    # A daemon already shutting down starts none of it.
    controller._jrbar_optional_integration_runtime = None
    controller._runtime_termination_started = True
    controller.coreLaunchDeferred_(None)
    assert started == []


def test_device_commands_report_pending_inventory(headless, monkeypatch):
    from jrbar import claude_statusline_source
    from jrbar.daemon_controller import DeviceInventoryResult

    monkeypatch.setattr(claude_statusline_source, "publish_statusline_text", lambda *args: None)
    headless._core = _FakeServer()
    headless._runtime_started = True
    headless._core_device_inventory_known = False
    headless._core_publish_state()
    args = {"device": "fixture-strip", "value": 0.5}
    with pytest.raises(CommandError) as pending:
        headless._core_dispatch("set_brightness", args)
    assert pending.value.code == "checking_devices"
    assert headless._core.published[-1][1]["devices_loading"] is True
    assert headless._core_dispatch("ping", {})["pong"] is True
    preview = {"surface": "screen_bar", "program": "#000000"}
    assert headless._core_dispatch("preview_program", preview)["surface"] == "screen_bar"

    assert headless._core_dispatch("what_plays", {})["mixes"]
    with pytest.raises(CommandError) as physical_plan:
        headless._core_dispatch("what_plays", {"device": "fixture-strip"})
    assert physical_plan.value.code == "checking_devices"

    headless._apply_device_inventory_result(DeviceInventoryResult(()))
    assert "devices_loading" not in headless._core.published[-1][1]
    headless._device_discovery_cache = None
    with pytest.raises(CommandError) as missing:
        headless._core_dispatch("set_brightness", args)
    assert missing.value.code == "not_found"


def test_first_inventory_failure_publishes_unavailable_and_recovers(headless, monkeypatch):
    from jrbar.daemon_controller import DeviceInventoryResult

    monkeypatch.setattr("jrbar.claude_statusline_source.publish_statusline_text", lambda *args: None)
    headless._core = _FakeServer()
    headless._runtime_started = True
    headless._core_device_inventory_known = False
    headless._apply_device_inventory_result(DeviceInventoryResult((), "Unreadable mount directory."))
    state = headless._core_documents["state"]
    assert "devices_loading" not in state
    assert state["devices_error"] == "Unreadable mount directory."
    with pytest.raises(CommandError) as unavailable:
        headless._core_dispatch("what_plays", {"device": "fixture-strip"})
    assert unavailable.value.code == "devices_unavailable"
    assert headless._core_dispatch("what_plays", {})["mixes"]

    headless._apply_device_inventory_result(DeviceInventoryResult(()))
    state = headless._core_documents["state"]
    assert "devices_loading" not in state and "devices_error" not in state


def test_late_first_inventory_keeps_checking_and_accepts_worker_success(headless, monkeypatch):
    from jrbar import daemon_controller
    from jrbar.runtime_scheduler import LatestWinsWorker, RuntimeWorkerDomain

    monkeypatch.setattr("jrbar.claude_statusline_source.publish_statusline_text", lambda *args: None)
    monkeypatch.setattr(headless, "_core_start_kernel_watch", lambda: None)
    headless._core_inventory_watch = SimpleNamespace(close=lambda: None)
    headless._core = _FakeServer()
    headless._runtime_started = True
    headless._core_device_inventory_known = False
    clock = [20.0]
    headless._presentation_monotonic = lambda: clock[0]
    headless._runtime_worker_monotonic = lambda: clock[0]
    timers = []

    def schedule(delay, _target, selector, _repeats):
        timer = SimpleNamespace(invalidate=lambda: None)
        if selector == "coreInventoryDeadline:":
            timers.append((clock[0] + delay, timer))
        return timer

    monkeypatch.setattr(core_runtime, "_schedule_timer", schedule)
    monkeypatch.setattr(threading, "Thread", REAL_THREAD)
    started, release = threading.Event(), threading.Event()
    drains = []
    dispatched = threading.Event()

    def dispatch(drain):
        drains.append(drain)
        dispatched.set()

    def scan(_command):
        started.set()
        assert release.wait(3)
        return daemon_controller.DeviceInventoryResult(())

    worker = LatestWinsWorker(RuntimeWorkerDomain.OS_POLL, executor=scan,
                               result_handler=headless._apply_os_poll_result,
                               dispatch_main=dispatch, monotonic=lambda: clock[0])
    headless._os_poll_worker = worker
    try:
        headless._set_device_inventory_active(True)
        headless._core_publish_state()
        assert headless._core_documents["state"]["devices_loading"] is True
        clock[0] = 22.0
        headless._device_inventory_timer_fired()
        assert started.wait(3)
        at, timer = timers[0]
        assert at == 28.0
        clock[0] = at
        headless.coreInventoryDeadline_(timer)
        state = headless._core_documents["state"]
        assert state.get("devices_loading") is True
        assert state.get("devices_loading_slow") is True
        assert "devices_error" not in state
        with pytest.raises(CommandError) as pending:
            headless._core_dispatch("what_plays", {"device": "fixture-strip"})
        assert pending.value.code == "checking_devices"
        clock[0] = 31.0
        release.set()
        assert dispatched.wait(3), "the running scan finished successfully after its display deadline"
        drains.pop()()
        state = headless._core_documents["state"]
        assert not {"devices_loading", "devices_loading_slow", "devices_error"} & state.keys()
    finally:
        release.set()
        worker.close(timeout_seconds=3)


def test_inventory_preserves_mount_listing_error(headless, monkeypatch, tmp_path):
    from jrbar import daemon_controller
    from jrbar.device_writer import discover_devices

    def unreadable(_path):
        raise PermissionError("fixture mount listing denied")

    monkeypatch.setattr(type(tmp_path), "iterdir", unreadable)
    monkeypatch.setattr(daemon_controller, "MOUNT_ROOT", tmp_path)
    monkeypatch.setattr(daemon_controller, "discover_devices", lambda **kwargs: discover_devices(mount_root=tmp_path, **kwargs))
    command = daemon_controller.RuntimeWorkCommand(
        domain=daemon_controller.RuntimeWorkerDomain.OS_POLL,
        key="device-inventory", generation=1, deadline=30,
        payload=daemon_controller.DeviceInventoryRequest(),
    )
    result = headless._execute_os_poll_command(command)
    assert result.error and "fixture mount listing denied" in result.error


@pytest.mark.parametrize("arrival", ["first_scan", "next_scan", "same_key_replug"])
def test_first_device_inventory_seeds_arrival_notices(headless, monkeypatch, tmp_path, arrival):
    from jrbar import claude_statusline_source, daemon_controller, file_tree_watch
    from jrbar.device_writer import DeviceCandidate, discover_devices

    monkeypatch.setattr(daemon_controller.StatusBarController, "refresh_", lambda self, sender: None)
    monkeypatch.setattr(claude_statusline_source, "publish_statusline_text", lambda *args: None)
    monkeypatch.setattr(daemon_controller, "MOUNT_ROOT", tmp_path)
    attached = tmp_path / "SidePulsePro"
    attached.mkdir()
    dot = tmp_path / "PulseDot"
    initial_key = daemon_controller.device_mount_key(attached)
    pending_unmounts = []

    def watch(_roots, _changed, *, on_unmount):
        return SimpleNamespace(flush=lambda: on_unmount(tuple(pending_unmounts)), close=lambda: None)

    monkeypatch.setattr(file_tree_watch, "FileTreeWatch", watch)

    def discover(**kwargs):
        rows = discover_devices(mount_root=tmp_path, **kwargs)
        if not dot.exists() and arrival == "first_scan":
            dot.mkdir()
            rows.append(DeviceCandidate(dot, dot / "LEDS.LED", "synthetic arrival"))
        if arrival == "same_key_replug" and not pending_unmounts:
            detached = tmp_path / "detached"
            attached.rename(detached)
            detached.rename(attached)
            assert daemon_controller.device_mount_key(attached) == initial_key
            pending_unmounts.append(attached)
        return rows

    monkeypatch.setattr(daemon_controller, "discover_devices", discover)
    headless._core = _FakeServer()
    headless._runtime_started = True
    headless._core_device_inventory_known = False
    headless._device_inventory_active = True
    headless._os_poll_worker = MagicMock()
    headless._hardware_write_worker = MagicMock()
    headless.play_transition_flourish = MagicMock()
    headless.refresh_ = lambda sender: type(headless).refresh_(headless, sender)
    headless.refresh_(None)

    def scan_and_refresh():
        headless._device_inventory_timer_fired()
        command = headless._os_poll_worker.submit.call_args.args[0]
        headless._apply_os_poll_result(command, headless._execute_os_poll_command(command))
        headless.refresh_(None)
        return [doc["label"] for frame, doc in headless._core.published
                if frame == "event" and doc["kind"] == "device_connected"]

    expected = {"first_scan": ["SidePulse Dot"], "next_scan": [], "same_key_replug": ["SidePulse Pro"]}
    assert scan_and_refresh() == expected[arrival]
    assert any(row["connected"] for row in headless._core_documents["state"]["devices"])
    if arrival == "next_scan":
        dot.mkdir()
    assert scan_and_refresh() == (["SidePulse Pro"] if arrival == "same_key_replug" else ["SidePulse Dot"])


def test_commands_run_on_the_main_thread_and_unknown_ones_are_refused__and_2_more(headless) -> None:
    # --- scenario: commands_run_on_the_main_thread_and_unknown_ones_are_refused
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    assert controller._core_dispatch("ping", {})["pong"] is True
    with pytest.raises(CommandError) as refused:
        controller._core_dispatch("nope", {})
    assert refused.value.code == "unknown_command"
    with pytest.raises(CommandError) as missing:
        controller._core_dispatch("open_session", {"session": "claude:session:none"})
    assert missing.value.code == "not_found"
    with pytest.raises(CommandError) as invalid:
        controller._core_dispatch("quiet", {"mode": "loud", "seconds": 60})
    assert invalid.value.code == "invalid_args"
    with pytest.raises(CommandError) as bad_path:
        controller._core_dispatch("set_setting", {"path": "devices.7.brightness", "value": 1})
    assert bad_path.value.code == "invalid_path"

    # --- scenario: unsnooze_all_lifts_quiet_snoozes_not_just_asks
    """``snooze {session: "all", seconds: 0}`` is the menu's Unsnooze-All:
    it must reach every family actually snoozed. The old target list —
    the ask statuses — silently missed a snoozed session that was
    quietly working, leaving it dark forever."""
    from jrbar.agent_browser_payloads import AgentBrowserActionPayload
    from jrbar.capacity_types import SourceKey
    from jrbar.mailbox_preferences import MailboxPreference
    from jrbar.navigation_policy import OperatorActionKind
    from jrbar.provider_facts import WorkIdentifier, WorkKey

    controller = headless
    key = WorkKey(SourceKey("codex", "hooks", "global", "live_agent_events"), WorkIdentifier("quiet"))
    controller.current_operator_state = SimpleNamespace(
        generation=0, works=(SimpleNamespace(key=key, parent_key=None),)
    )
    status = SimpleNamespace(agent_id="codex:session:quiet", work_key=key)
    controller.last_snapshot = SimpleNamespace(statuses=(status,), stale_statuses=())
    now = time.time()
    controller.mailbox_preferences = (
        MailboxPreference(key, snoozed_at=now - 60.0, snoozed_until=now + 3_600.0),
    )
    # No session is asking: the old ask-statuses target list was empty here.
    controller._core_ask_statuses = lambda: []
    applied = []
    controller._apply_preference_action = lambda payload: applied.append(payload) or True

    reply = core_runtime._cmd_snooze(controller, {"session": "all", "seconds": 0})

    assert reply["sessions"] == ["codex:session:quiet"]
    (payload,) = applied
    assert isinstance(payload, AgentBrowserActionPayload)
    assert payload.kind == OperatorActionKind.UNSNOOZE
    assert payload.work_key == key

    # --- scenario: snooze_all_still_targets_the_ask_statuses
    """The positive path is unchanged: ``seconds > 0`` mutes what is
    actually asking, not every session on the board."""
    from jrbar.capacity_types import SourceKey
    from jrbar.provider_facts import WorkIdentifier, WorkKey

    controller = headless
    controller.current_operator_state = SimpleNamespace(generation=0, works=())
    key = WorkKey(SourceKey("codex", "hooks", "global", "live_agent_events"), WorkIdentifier("asking"))
    ask = SimpleNamespace(agent_id="codex:session:asking", work_key=key)
    controller._core_ask_statuses = lambda: [ask]
    applied = []
    controller._apply_preference_action = lambda payload: applied.append(payload) or True

    reply = core_runtime._cmd_snooze(controller, {"session": "all", "seconds": 900})

    assert reply["sessions"] == ["codex:session:asking"]
    (payload,) = applied
    assert payload.snooze_preset == "15-minutes"


class _DndOverrideSink:
    """A DND controller that records each override and answers with a fixed
    result, so the daemon's ``quiet`` command runs against the real legacy
    handlers (``_set_dnd_for_duration``, ``_end_dnd_override`` and
    ``_finish_dnd_change``) without touching the system's Focus state."""

    def __init__(self, *, applied: bool) -> None:
        self.applied = applied
        self.overrides: list = []

    def set_override(self, override):
        self.overrides.append(override)
        failure = None if self.applied else SimpleNamespace(value="unavailable")
        return SimpleNamespace(applied=self.applied, projection=None, failure=failure)


def test_quiet_starts_and_ends_an_override_through_the_real_handlers__and_1_more(headless) -> None:
    # --- scenario: quiet_starts_and_ends_an_override_through_the_real_handlers
    """``quiet`` sets the override through the legacy handlers, and their
    shared tail (``_finish_dnd_change``) must run whole: the override is
    applied and the command answers."""
    from jrbar.dnd_policy import DndMode

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    sink = _DndOverrideSink(applied=True)
    controller.dnd_controller = sink

    started = core_runtime._cmd_quiet(controller, {"mode": "pause", "seconds": 600})

    (override,) = sink.overrides
    assert override.mode is DndMode.PAUSE
    assert started["mode"] == DndMode.PAUSE.value
    assert started["until"] == pytest.approx(override.until_epoch)

    ended = core_runtime._cmd_quiet(controller, {"mode": "pause", "seconds": 0})

    assert ended == {"until": None}
    assert sink.overrides[-1] is None

    # --- scenario: quiet_names_a_refused_override_instead_of_crashing
    """A DND controller that refuses the override answers ``refused`` to the
    app; the shared tail records why, and nothing else goes wrong."""
    sink.applied = False
    with pytest.raises(CommandError) as refused:
        core_runtime._cmd_quiet(controller, {"mode": "dim", "seconds": 600})
    assert refused.value.code == "refused"


def test_quiet_cancel_reports_a_refused_save(headless) -> None:
    headless.applicationDidFinishLaunching_(None)
    sink = _DndOverrideSink(applied=False)
    headless.dnd_controller = sink
    with pytest.raises(CommandError) as refused:
        core_runtime._cmd_quiet(headless, {"mode": "pause", "seconds": 0})
    assert refused.value.code == "refused"
    assert sink.overrides == [None]


@pytest.mark.parametrize("seconds", [float("nan"), float("inf"), -float("inf"), "NaN", "inf", True, False, 10 ** 1000],
                         ids=["nan", "infinity", "negative-infinity", "nan-text", "infinity-text", "true", "false", "overflow"])
def test_quiet_rejects_nonfinite_boolean_and_overflowing_durations(headless, seconds) -> None:
    headless.applicationDidFinishLaunching_(None)
    sink = _DndOverrideSink(applied=True)
    headless.dnd_controller = sink
    with pytest.raises(CommandError) as invalid:
        core_runtime._cmd_quiet(headless, {"mode": "pause", "seconds": seconds})
    assert invalid.value.code == "invalid_args"
    assert sink.overrides == []


@pytest.mark.parametrize(("seconds", "duration"), [(1, 60), ("120", 120), (1e100, 7 * 86400)])
def test_quiet_reply_uses_the_applied_duration(headless, monkeypatch, seconds, duration) -> None:
    now = time.time()
    monkeypatch.setattr(core_runtime.time, "time", lambda: now)
    headless.applicationDidFinishLaunching_(None)
    sink = _DndOverrideSink(applied=True)
    headless.dnd_controller = sink
    headless.settings = headless.settings.with_dnd_override(None)
    result = core_runtime._cmd_quiet(headless, {"mode": "dim", "seconds": seconds})
    (override,) = sink.overrides
    assert override.until_epoch - override.created_epoch == duration
    assert result == {"mode": "dim", "until": now + duration}


@pytest.mark.parametrize("scheduled", [False, True])
def test_quiet_cancel_save_failure_preserves_durable_settings_and_retries(headless, tmp_path, monkeypatch, scheduled) -> None:
    from datetime import datetime, timezone

    from jrbar.dnd_controller import DndController
    from jrbar.dnd_policy import DndMode, DndOverride
    from jrbar.focus_status import FocusActivity, FocusAuthorization, FocusStatusObservation
    from jrbar.settings import SettingsWriteRefusedError, load_settings, save_settings

    now = datetime(2026, 10, 15, 22, 30, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(core_runtime.time, "time", lambda: now)
    headless.applicationDidFinishLaunching_(None)
    settings = headless.settings.with_dnd_schedule(enabled=scheduled, start_minutes=22 * 60, end_minutes=23 * 60, mode=DndMode.DARK)
    override = DndOverride.for_mode(DndMode.DIM, created_epoch=now, until_epoch=now + 600)
    headless.settings = settings.with_dnd_override(override)
    path = tmp_path / "quiet-settings.json"
    save_settings(headless.settings, path)
    before = path.read_bytes()
    refuse = True

    def save(candidate):
        if refuse:
            raise SettingsWriteRefusedError("synthetic save refusal")
        save_settings(candidate, path)

    focus = SimpleNamespace(
        observe=lambda: FocusStatusObservation(FocusAuthorization.UNAVAILABLE, FocusActivity.UNAVAILABLE),
        request_authorization=lambda _completion: False,
    )
    dnd = DndController(
        settings_getter=lambda: headless.settings,
        settings_setter=lambda candidate: setattr(headless, "settings", candidate),
        settings_saver=save,
        on_projection=lambda _projection: None,
        focus_client=focus,
        wall_clock=lambda: now,
        timezone_getter=lambda _now: timezone.utc,
        timer_factory=lambda _delay, _callback: SimpleNamespace(start=lambda: None, cancel=lambda: None),
    )
    headless.dnd_controller = dnd
    try:
        assert dnd.start().applied
        retained_settings, retained_projection = headless.settings, dnd.projection
        with pytest.raises(CommandError) as failure:
            core_runtime._cmd_quiet(headless, {"seconds": 0})
        assert failure.value.code == "refused"
        assert headless.settings is retained_settings
        assert dnd.projection is retained_projection
        assert path.read_bytes() == before
        refuse = False
        assert core_runtime._cmd_quiet(headless, {"seconds": 0}) == {"until": None}
        assert headless.settings.dnd_settings().override is None
        assert load_settings(path, track=False).dnd_settings().override is None
        assert dnd.projection.mode is (DndMode.DARK if scheduled else None)
    finally:
        dnd.close()


def test_quiet_reply_names_the_committed_deadline_after_delayed_save(headless) -> None:
    from unittest.mock import patch

    clock = [time.time()]
    headless.applicationDidFinishLaunching_(None)
    captured = []

    def apply(override):
        captured.append(override)
        headless.settings = headless.settings.with_dnd_override(override)
        clock[0] += 5
        return SimpleNamespace(applied=True, projection=None, failure=None)

    headless.dnd_controller = SimpleNamespace(set_override=apply)
    with patch.object(core_runtime.time, "time", lambda: clock[0]):
        result = core_runtime._cmd_quiet(headless, {"mode": "dim", "seconds": 600})
    assert result["until"] == captured[0].until_epoch
    assert result["until"] == headless.settings.dnd_settings().override.until_epoch


def test_peer_arrive_depart_events_fire_on_reachability_edges(headless) -> None:
    """``peer_arrived``/``peer_departed`` are emitted on the reachable-set
    diff — and NOT on the first refresh, which is a baseline, not a fleet
    of simultaneous arrivals."""
    from dataclasses import replace

    from jrbar.remote_peers import PeerHealth, PeerRefreshResult

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    controller.settings = controller.settings.with_remote_peers(
        replace(controller.settings.remote_peers, enabled=True)
    )

    def refresh(*machines: str) -> PeerRefreshResult:
        return PeerRefreshResult(
            health=tuple(
                PeerHealth(machine=machine, host=f"{machine}.ts", reachable=True)
                for machine in machines
            )
        )

    def published_kinds() -> list[str]:
        return [doc["kind"] for kind, doc in controller._core.published if kind == "event"]

    # First application: baseline — no arrival toasts for peers that were
    # already there when the daemon started.
    controller.applyRemotePeerRefresh_(refresh("workstation"))
    assert "peer_arrived" not in published_kinds()

    # Second application: the fleet changed — one left, one joined.
    controller.applyRemotePeerRefresh_(refresh("laptop"))
    assert "peer_arrived" in published_kinds()
    assert "peer_departed" in published_kinds()
    labels = {
        doc["kind"]: doc.get("label")
        for kind, doc in controller._core.published
        if kind == "event" and doc.get("kind", "").startswith("peer_")
    }
    assert labels == {"peer_arrived": "laptop", "peer_departed": "workstation"}

    # A same-set refresh is quiet.
    controller.applyRemotePeerRefresh_(refresh("laptop"))
    assert published_kinds().count("peer_arrived") == 1


def test_set_setting_writes_validates_and_reports_the_generation(headless, tmp_path: Path) -> None:
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    reply = controller._core_dispatch("set_setting", {"path": "alert_burst", "value": 2})
    assert reply["path"] == "alert_burst" and reply["value"] == 2
    assert reply["generation"] == controller._core_settings_generation
    assert controller.settings.alert_burst == 2
    # The write is the persistence writer's (no thread runs in this
    # harness); flushing it is what the writer does.
    assert controller._core_flush_settings() is True
    # conftest pins every settings facade to one per-test file.
    assert (tmp_path / "pytest-sidepulse-settings.json").exists()
    reset = controller._core_dispatch("reset_settings", {"paths": ["alert_burst", "no.such.path"]})
    assert reset["reset"] == ["alert_burst"]
    assert controller.settings.alert_burst == status_bar.AgentMonitorSettings().alert_burst


def test_the_closed_lid_policy_command_saves_the_policy_and_refreshes(headless, monkeypatch) -> None:
    """The command runs the real controller method end to end: it names
    only methods the daemon's class has, so nothing is stubbed but the
    machine-wide power holder."""
    controller = headless
    monkeypatch.setattr(status_bar, "sleep_helper_installed", lambda: False)
    holder = MagicMock(name="closed_lid_awake")
    holder.active.return_value = False
    holder.last_error = None
    controller.closed_lid_awake = holder
    controller.applicationDidFinishLaunching_(None)
    controller.refresh_.reset_mock()

    reply = controller._core_dispatch("set_closed_lid_policy", {"policy": "agents"})

    assert reply == {"policy": "agents"}
    assert controller.settings.closed_lid_awake_policy == "agents"
    holder.update.assert_called_once()
    assert holder.update.call_args.args == ("agents",)
    controller.refresh_.assert_called_once_with(None)
    with pytest.raises(CommandError):
        controller._core_dispatch("set_closed_lid_policy", {"policy": "sometimes"})
    assert controller.settings.closed_lid_awake_policy == "agents"


def test_an_accessibility_change_from_the_os_poll_applies_and_refreshes(headless) -> None:
    """The display-environment result a worker lands on the main thread
    reaches the daemon's controller without a window to repaint."""
    from jrbar.accessibility_display import AccessibilityDisplayPreferences

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    controller.refresh_.reset_mock()
    preferences = AccessibilityDisplayPreferences(reduce_motion=True)

    controller._apply_display_environment_result(
        status_bar.DisplayEnvironmentResult(
            brightness=None,
            active_focus_ids=None,
            accessibility_preferences=preferences,
        )
    )

    assert controller._accessibility_display_preferences == preferences
    controller.refresh_.assert_called_once_with(None)


def test_set_setting_serves_and_validates_screen_bar_notch_shape(headless) -> None:
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    published = [
        payload
        for kind, payload in controller._core.published
        if kind == "settings"
    ][-1]["document"]

    assert published["screen_bar_notch_profile"] == "auto"
    assert published["screen_bar_notch_corner"] == 8.0

    profile = controller._core_dispatch(
        "set_setting",
        {"path": "screen_bar_notch_profile", "value": "macbook_air_15"},
    )
    corner = controller._core_dispatch(
        "set_setting",
        {"path": "screen_bar_notch_corner", "value": 12.5},
    )

    assert profile["value"] == "macbook_air_15"
    assert corner["value"] == 12.5
    assert controller.settings.screen_bar_notch_profile == "macbook_air_15"
    assert controller.settings.screen_bar_notch_corner == 12.5
    assert controller._core_dispatch(
        "set_setting",
        {"path": "screen_bar_notch_profile", "value": "not-a-profile"},
    )["value"] == "auto"
    assert controller._core_dispatch(
        "set_setting",
        {"path": "screen_bar_notch_corner", "value": 99},
    )["value"] == 16.0


def test_reset_settings_reaches_per_device_leaves__and_1_more(headless) -> None:
    # --- scenario: reset_settings_reaches_per_device_leaves
    """The defaults document has no device rows, so a devices.N.<field>
    reset reads the leaf default off a stock DeviceDisplaySetting --
    identity fields (id, name, path) are not preferences and refuse."""
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    controller.settings = controller.settings.with_device_resting_glow("strip-a", 0.3)
    assert controller.settings.resting_glow_for_device("strip-a") == 0.3

    reply = controller._core_dispatch("reset_settings", {"paths": ["devices.0.resting_glow"]})
    assert reply["reset"] == ["devices.0.resting_glow"]
    assert controller.settings.resting_glow_for_device("strip-a") == 0.0

    reply = controller._core_dispatch("reset_settings", {"paths": ["devices.0.name", "devices.9.resting_glow"]})
    assert reply["reset"] == []

    # --- scenario: app_introduced_settings_are_served_and_the_token_path_is_read_only
    """The three keys the app catalogued as "Not provided by core":
    ``menu_bar_icon_style`` and ``quota_alert_thresholds`` are real,
    persisted preferences; ``cloud_ingest_token_path`` is the daemon's own
    fact, in the document but never writable."""
    from jrbar.cloud_ingest import default_token_path

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    server = controller._core
    document = next(payload for kind, payload in server.published if kind == "settings")["document"]
    assert document["menu_bar_icon_style"] == "mark"
    assert document["quota_alert_thresholds"] == [90.0, 95.0]
    assert document["cloud_ingest_token_path"] == str(default_token_path())

    reply = controller._core_dispatch("set_setting", {"path": "menu_bar_icon_style", "value": "glyph_ring"})
    assert reply["value"] == "mark" and controller.settings.menu_bar_icon_style == "mark"
    # Older percentages decode to Mark and numbers.
    reply = controller._core_dispatch("set_setting", {"path": "menu_bar_icon_style", "value": "compact_percent"})
    assert reply["value"] == "mark_numbers" and controller.settings.menu_bar_icon_style == "mark_numbers"
    # No icon now decodes to the Mark.
    reply = controller._core_dispatch("set_setting", {"path": "menu_bar_icon_style", "value": "hidden"})
    assert reply["value"] == "mark" and controller.settings.menu_bar_icon_style == "mark"
    # An unknown style decodes to the default.
    assert controller._core_dispatch("set_setting", {"path": "menu_bar_icon_style", "value": "neon"})["value"] == "mark"
    assert controller._core_dispatch("set_setting", {"path": "menu_bar_icon_style", "value": "meters"})["value"] == "meters"
    reply = controller._core_dispatch("set_setting", {"path": "quota_alert_thresholds", "value": [95, 80.5, 95]})
    assert reply["value"] == [80.5, 95.0] and controller.settings.quota_alert_thresholds == (80.5, 95.0)
    assert controller._core_dispatch("set_setting", {"path": "quota_alert_thresholds", "value": []})["value"] == [90.0, 95.0]
    with pytest.raises(CommandError) as refused:
        controller._core_dispatch("set_setting", {"path": "cloud_ingest_token_path", "value": "/tmp/x"})
    assert refused.value.code == "read_only"
    # The path is not a preference, so a reset leaves it alone and the
    # settings file never carries it.
    assert controller._core_dispatch("reset_settings", {"paths": ["cloud_ingest_token_path"]})["reset"] == []
    assert "cloud_ingest_token_path" not in controller.settings.to_dict()
    published = [payload for kind, payload in server.published if kind == "settings"][-1]["document"]
    assert published["cloud_ingest_token_path"] == str(default_token_path())
    assert published["quota_alert_thresholds"] == [90.0, 95.0]



def test_state_builds_feed_the_usage_sample_buffer(headless, tmp_path: Path) -> None:
    """Every state build records the provider lanes into the daemon's
    sample buffer (under the state dir), and the projection reads the
    forecast back from it once there is history."""
    from jrbar.core_usage_samples import SAMPLE_LIMIT, UsageSample

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    buffer = controller._core_usage_samples
    assert buffer.path == tmp_path / "state" / "usage-samples.json" and buffer.is_empty
    controller.provider_usage_state = SimpleNamespace(
        refreshed_at=1.0, next_refresh_at=2.0, refreshing=False,
        snapshots=(
            SimpleNamespace(
                provider_id="claude", source_instance_id="default", account_label="Max",
                state=SimpleNamespace(value="ready"), reason_code=None, action_label=None, observed_at=1.0,
                input_tokens=0, cached_input_tokens=0, output_tokens=0, estimated_cost_usd=None, credits_remaining=None,
                lanes=(SimpleNamespace(lane_id="five-hour", label="5h", remaining_percent=58.0, reset_at=None, scope="account", model=None),),
            ),
        ),
    )
    document = controller._core_build_state()
    assert buffer.samples("claude", "five-hour") == [UsageSample(document["now"], 42.0)]
    claude = document["usage"]["providers"][0]
    # One sample is not a pace: the forecast is guarded, not a guess (T28).
    assert claude["forecast"]["pace"] == "guarded"
    assert claude["forecast"]["reason"] == "insufficient_samples"
    assert buffer.path.exists()  # the first change is saved at once
    # Backfill an hour of history: the next build carries a forecast.
    now = document["now"]
    buffer._table["claude|five-hour"] = [UsageSample(now - offset * 60.0, 42.0 - offset * 0.2) for offset in range(60, 0, -5)]
    document = controller._core_build_state()
    forecast = document["usage"]["providers"][0]["forecast"]
    # No agent is working here, so the climb is held rather than dated.
    assert forecast["window_id"] == "five-hour" and forecast["pace"] == "holding"
    assert forecast["rate_pct_per_hour"] == pytest.approx(12.0, abs=0.1)
    assert len(buffer.samples("claude", "five-hour")) <= SAMPLE_LIMIT
    # Quitting writes the buffer out, whatever the save throttle says.
    buffer.path.unlink()
    controller.applicationWillTerminate_(None)
    assert buffer.path.exists()


def test_the_pending_lines_check_counts_records_not_line_separators(headless, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from jrbar import hook_pending

    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    monkeypatch.setattr(hook_pending, "default_state_dir", lambda *_: spool_dir)
    rows = [
        {"provider": "claude", "payload": '{"prompt":"a\u2028b"}'},
        {"provider": "claude", "payload": '{"hook_event_name":"Stop"}'},
    ]
    (spool_dir / "claude.pending.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )
    headless.applicationDidFinishLaunching_(None)

    doctor = headless._core_dispatch("doctor", {})

    check = next(check for check in doctor["checks"] if check["name"] == "pending hook lines")
    assert check["detail"] == "1 files, 2 lines"


class _PendingLoginProbe:
    """A login-shell probe the test resolves by hand: it has no runner, no
    thread and no shell, so nothing here can spawn one."""

    def __init__(self) -> None:
        self.is_resolved = False
        self.directories: tuple[Path, ...] = ()
        self.started: list = []

    def resolved(self) -> bool:
        return self.is_resolved

    def snapshot(self) -> tuple[Path, ...]:
        return self.directories

    def ensure_started(self, on_done=None) -> bool:
        self.started.append(on_done)
        return True


def _detection_sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, probe: _PendingLoginProbe) -> Path:
    """Inventory roots under a temporary home, an empty process PATH, and
    the given probe as the daemon's shared one. Returns a directory holding
    a ``codex`` executable, which only the login shell's PATH would name."""
    from jrbar import installed_agent_inventory, login_shell_path

    home = tmp_path / "detect-home"
    home.mkdir(mode=0o700)
    roots = (installed_agent_inventory.InventoryRoot("home", home, frozenset({os.getuid()})),)
    monkeypatch.setattr(installed_agent_inventory, "default_inventory_roots", lambda: roots)
    empty = tmp_path / "empty-bin"
    empty.mkdir(mode=0o700)
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setattr(login_shell_path, "_default_probe", probe)
    shell_bin = tmp_path / "shell-bin"
    shell_bin.mkdir(mode=0o700)
    codex = shell_bin / "codex"
    codex.touch()
    codex.chmod(0o700)
    return shell_bin


def test_detection_never_waits_on_the_login_shell_and_never_says_not_installed__and_2_more(
    headless, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # --- scenario: a_pending_probe_leaves_path_only_providers_unknown
    probe = _PendingLoginProbe()
    shell_bin = _detection_sandbox(monkeypatch, tmp_path, probe)
    controller = headless

    detected = controller._core_detected_agents()

    # The scan came back with the probe still out. A CLI only a login-shell
    # directory could name is missing from the answer, not False; a provider
    # whose detectors are not a PATH lookup has an honest answer already.
    assert "codex" not in detected and "claude" not in detected and "kiro" not in detected
    assert detected["cursor"] is False and detected["openclaw"] is False
    assert len(probe.started) == 1
    assert controller._core_detected_agents_cache[2] == core_runtime.DETECTED_AGENTS_PENDING_TTL_SECONDS
    # Asking again while it is pending asks the probe again (it applies its
    # own backoff) and still says nothing false.
    controller._core_detected_agents_cache = None
    assert "codex" not in controller._core_detected_agents()
    assert len(probe.started) == 2
    # The state document leaves the key out too: the app reads that as unknown.
    published_detected = controller._core_build_state()["health"]["detected"]
    assert "codex" not in published_detected and published_detected["cursor"] is False

    # --- scenario: the_answer_clears_the_cache_and_republishes
    probe.is_resolved = True
    probe.directories = (shell_bin,)
    published: list[str] = []
    controller._core_publish_state_soon = lambda: published.append("state")
    assert controller._core_detected_agents_cache is not None
    probe.started[0]()
    assert controller._core_detected_agents_cache is None
    assert published == ["state"]

    # --- scenario: once_resolved_an_absent_cli_is_honestly_not_installed
    detected = controller._core_detected_agents()
    assert detected["codex"] is True
    assert detected["claude"] is False and detected["kiro"] is False
    assert controller._core_detected_agents_cache[2] == core_runtime.DETECTED_AGENTS_TTL_SECONDS
    assert len(probe.started) == 2


def test_launch_starts_the_login_shell_probe_before_the_first_state_build(
    headless, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    order: list[str] = []
    probe = _PendingLoginProbe()
    _detection_sandbox(monkeypatch, tmp_path, probe)
    real_start = probe.ensure_started
    probe.ensure_started = lambda on_done=None: (order.append("probe"), real_start(on_done))[1]
    headless.refresh_.side_effect = lambda *_args: order.append("refresh")

    headless.applicationDidFinishLaunching_(None)

    assert order[:2] == ["probe", "refresh"]
    assert probe.started and callable(probe.started[0])


def test_an_answer_that_lands_during_a_scan_does_not_leave_a_partial_cache(
    headless, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from jrbar import installed_agent_inventory

    probe = _PendingLoginProbe()
    _detection_sandbox(monkeypatch, tmp_path, probe)
    real_collect = installed_agent_inventory.collect_installed_agent_inventory

    def collect_then_answer(roots, path_dirs=None):
        result = real_collect(roots, path_dirs)
        # The probe's thread finishes, and runs its callback, mid-scan.
        probe.is_resolved = True
        headless._core_login_path_ready()
        return result

    monkeypatch.setattr(installed_agent_inventory, "collect_installed_agent_inventory", collect_then_answer)
    headless._core_publish_state_soon = lambda: None

    headless._core_detected_agents()

    assert headless._core_detected_agents_cache is None


def test_install_hooks_refuses_only_a_cli_known_to_be_missing(
    headless, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jrbar import install

    installed: list[str] = []

    def install_provider_hooks(provider, *, state_dir):
        installed.append(provider)
        return SimpleNamespace(changed=True, to_dict=lambda: {"provider": provider})

    monkeypatch.setattr(install, "install_provider_hooks", install_provider_hooks)
    controller = headless
    controller.performSelectorOnMainThread_withObject_waitUntilDone_ = lambda *_args: None

    # The probe has not answered: the CLI is unknown, so the install goes ahead.
    controller._core_detected_agents = lambda: {"cursor": False}
    reply = controller._core_dispatch("install_hooks", {"providers": ["codex"]})
    assert installed == ["codex"]
    assert reply["results"]["codex"]["ok"] is True
    assert reply["results"]["codex"]["detected"] is None

    # An explicit False (looked everywhere, found nothing) still refuses.
    controller._core_detected_agents = lambda: {"codex": False}
    reply = controller._core_dispatch("install_hooks", {"providers": ["codex"]})
    assert installed == ["codex"]
    assert reply["results"]["codex"] == {"ok": False, "detected": False, "error": "no CLI found on PATH"}


def test_doctor_and_history_answer_without_a_snapshot__and_1_more(headless) -> None:
    # --- scenario: doctor_and_history_answer_without_a_snapshot
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    history = controller._core_dispatch("list_history", {"limit": 10})
    assert history["rows"] == [] and history["total"] == 0
    doctor = controller._core_dispatch("doctor", {})
    assert doctor["core_version"] == core_runtime.CORE_VERSION
    assert doctor["pid"] == os.getpid()
    assert doctor["python"] == sys.executable and "commit" in doctor
    assert {check["name"] for check in doctor["checks"]} >= {"hook shim", "pending hook lines"}
    assert "open_session" in doctor["commands"]

    # --- scenario: terminate_stops_the_server_and_drainer
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    server = controller._core
    controller._core_stop_server()
    assert server.stopped is True
    assert controller._core is None
    assert not _FakeDrainer.instances[0].started



def _effect_pack_payload(pack_id: str = "calm-pack", name: str = "Calm Pack", effects: int = 1) -> dict:
    return {
        "id": pack_id,
        "name": name,
        "version": 2,
        "effects": [
            {
                "id": f"soft-pulse-{number}",
                "label": f"Soft Pulse {number}",
                "description": "A quiet work pulse.",
                "meaning": "quiet working",
                "surfaces": ["screen_bar", "settings_preview"],
            }
            for number in range(effects)
        ],
        "safety": {"data_only": True, "network": False},
        "accessibility": {"reduced_motion": True, "high_contrast": True},
    }


class _PackReads:
    """Counts how often the daemon really reads the pack store."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from jrbar import effect_pack_store

        self.count = 0
        real_list = effect_pack_store.EffectPackStore.list
        reads = self

        def counting_list(store):
            reads.count += 1
            return real_list(store)

        monkeypatch.setattr(effect_pack_store.EffectPackStore, "list", counting_list)


def _effects_daemon(headless, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """The headless daemon over a temporary pack store and assignment file.
    Returns the controller and the store's root."""
    from jrbar import core_effects, effect_assignment_store
    from jrbar.effect_assignment_store import EffectAssignmentCache
    from jrbar.effect_registry import EFFECT_REGISTRY

    root = tmp_path / "packs"
    monkeypatch.setattr(effect_assignment_store, "default_effect_assignment_path", lambda home=None: tmp_path / "assignments.json")
    monkeypatch.setattr("jrbar.state_paths.default_effect_pack_store_path", lambda home=None: root)
    monkeypatch.setattr(core_effects, "default_state_dir", lambda *_: tmp_path)
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    monkeypatch.setattr(type(controller), "_effect_assignment_cache", EffectAssignmentCache(registry=EFFECT_REGISTRY), raising=False)
    return controller, root


def test_the_state_build_reads_an_unchanged_pack_store_once__and_5_more(
    headless, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # --- scenario: an_unchanged_store_is_read_once
    """``list()`` decodes, validates and re-exports every pack; the state
    build asked for it on every refresh. The list is kept on a fingerprint
    of the store, so an unchanged store costs a stat pass."""
    from jrbar.effect_pack_store import EffectPackStore

    controller, root = _effects_daemon(headless, monkeypatch, tmp_path)
    store = EffectPackStore(root)
    assert store.install(_effect_pack_payload("calm-pack")).accepted
    reads = _PackReads(monkeypatch)

    first = controller._core_build_state()
    second = controller._core_build_state()
    assert reads.count == 1
    assert first["catalog_generation"] == second["catalog_generation"]
    # Studio's own requests between the builds add no read either.
    controller._core_dispatch("list_effects", {})
    controller._core_dispatch("render_effect", {"effect_id": "blink", "parameters": {"cadence": "double"}, "led_count": 2})
    controller._core_build_state()
    assert reads.count == 1

    # --- scenario: a_pack_installed_out_of_process_is_seen
    # The ``jrbar effects`` CLI installs while the daemon runs.
    before = controller._core_build_state()["catalog_generation"]
    assert store.install(_effect_pack_payload("second-pack", "Second Pack")).accepted
    after_install = controller._core_build_state()["catalog_generation"]
    assert after_install != before
    assert reads.count == 2
    assert controller._core_build_state()["catalog_generation"] == after_install
    assert reads.count == 2

    # A new modification time alone is a change.
    leaf = root / "second-pack.json"
    info = leaf.stat()
    os.utime(leaf, ns=(info.st_atime_ns, info.st_mtime_ns + 7_000_000_000))
    controller._core_build_state()
    assert reads.count == 3
    controller._core_build_state()
    assert reads.count == 3

    # A replace with the very same bytes (a new file) is a change too.
    payload = leaf.read_bytes()
    replacement = root / "second-pack.json.new"
    replacement.write_bytes(payload)
    replacement.chmod(0o600)
    os.replace(replacement, leaf)
    controller._core_build_state()
    assert reads.count == 4
    controller._core_build_state()
    assert reads.count == 4

    assert store.update(_effect_pack_payload("second-pack", "Second Pack", effects=2)).accepted
    assert controller._core_build_state()["catalog_generation"] not in (after_install, before)
    assert reads.count == 5

    # --- scenario: a_loosened_pack_is_read_again_and_tightened
    leaf.chmod(0o666)
    controller._core_build_state()
    assert reads.count == 6
    assert stat.S_IMODE(leaf.stat().st_mode) == 0o600
    # The read tightened the mode back to what the kept entry was stamped
    # with, so that entry serves again and nothing is read a third time.
    controller._core_build_state()
    controller._core_build_state()
    assert reads.count == 6

    # --- scenario: the_cache_is_keyed_on_the_store_root
    from jrbar import effect_pack_store

    other = tmp_path / "other-packs"
    assert EffectPackStore(other).install(_effect_pack_payload("elsewhere-pack", "Elsewhere")).accepted
    monkeypatch.setattr("jrbar.state_paths.default_effect_pack_store_path", lambda home=None: other)
    listed = {pack["id"] for pack in controller._core_dispatch("list_effects", {})["packs"]}
    assert listed == {"elsewhere-pack"}

    # --- scenario: a_change_between_the_stamp_and_the_read_is_not_kept
    monkeypatch.setattr("jrbar.state_paths.default_effect_pack_store_path", lambda home=None: root)
    controller._core_effect_packs_cache = None
    real_list = effect_pack_store.EffectPackStore.list
    raced = {"done": False}

    def racing_list(store):
        if not raced["done"]:
            raced["done"] = True
            assert EffectPackStore(root).install(_effect_pack_payload("raced-pack", "Raced")).accepted
        return real_list(store)

    monkeypatch.setattr(effect_pack_store.EffectPackStore, "list", racing_list)
    reads.count = 0
    core_runtime._effect_packs(controller)
    assert reads.count == 1
    # The store moved under that read, so nothing was kept under the old
    # stamp: the next ask reads again, and sees the pack that arrived.
    packs = core_runtime._effect_packs(controller)
    assert reads.count == 2
    assert "raced-pack" in {pack.pack_id for pack in packs}
    core_runtime._effect_packs(controller)
    assert reads.count == 2


def test_the_daemons_own_import_and_remove_show_on_the_next_reply_without_a_stamp_change(
    headless, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The daemon drops its kept list itself when it changes the store, so
    its replies never depend on timestamp granularity."""
    from jrbar import effect_pack_store

    controller, root = _effects_daemon(headless, monkeypatch, tmp_path)
    source = tmp_path / "incoming" / "calm-pack.json"
    source.parent.mkdir()
    from jrbar.effect_packs import export_pack, validate_pack

    source.write_bytes(export_pack(validate_pack(_effect_pack_payload("calm-pack"))))
    assert controller._core_dispatch("list_effects", {})["packs"] == []
    # From here the store's stamp can no longer tell anything changed.
    frozen = effect_pack_store.EffectPackStore.fingerprint
    stamp = frozen(effect_pack_store.EffectPackStore(root))
    monkeypatch.setattr(effect_pack_store.EffectPackStore, "fingerprint", lambda store: stamp)

    imported = controller._core_dispatch("import_effect_pack", {"path": str(source)})
    assert [pack["id"] for pack in imported["packs"]] == ["calm-pack"]
    assert [pack["id"] for pack in controller._core_dispatch("list_effects", {})["packs"]] == ["calm-pack"]

    removed = controller._core_dispatch("remove_effect_pack", {"pack_id": "calm-pack"})
    assert removed["packs"] == []
    assert controller._core_dispatch("list_effects", {})["packs"] == []


def test_a_store_that_fails_closed_hides_every_pack_and_says_so_once_per_change(
    headless, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A pack that is not canonical makes the whole store unavailable, as it
    always has (a partial catalog would disagree with the assignment
    cache's registry). What changes is the noise: one log line for the
    state of the files, not one per build."""
    from jrbar import core_effects
    from jrbar.effect_pack_store import EffectPackStore
    from jrbar.effect_registry import EFFECT_REGISTRY

    controller, root = _effects_daemon(headless, monkeypatch, tmp_path)
    store = EffectPackStore(root)
    assert store.install(_effect_pack_payload("calm-pack")).accepted
    assert store.install(_effect_pack_payload("second-pack", "Second Pack")).accepted
    bad = root / "second-pack.json"
    bad.write_bytes(bad.read_bytes() + b"\n")
    lines: list[str] = []
    controller._core_log = lines.append
    reads = _PackReads(monkeypatch)

    first = controller._core_build_state()
    second = controller._core_build_state()

    assert core_runtime._effect_packs(controller) == ()
    empty_generation = core_effects.catalog_generation(EFFECT_REGISTRY, (), revision=0)
    assert first["catalog_generation"] == second["catalog_generation"]
    assert first["catalog_generation"] == controller._core_catalog_generation()
    assert controller._core_dispatch("list_effects", {})["packs"] == []
    assert [line for line in lines if "effect packs unavailable" in line] == ["core: effect packs unavailable: EffectPackStoreError"]
    assert reads.count == 1
    assert empty_generation > 0

    # The file changes, so the verdict is reached again, and logged again.
    info = bad.stat()
    os.utime(bad, ns=(info.st_atime_ns, info.st_mtime_ns + 9_000_000_000))
    controller._core_build_state()
    controller._core_build_state()
    assert len([line for line in lines if "effect packs unavailable" in line]) == 2
    assert reads.count == 2

    # Repaired, the packs are back.
    bad.unlink()
    assert store.install(_effect_pack_payload("second-pack", "Second Pack")).accepted
    assert {pack.pack_id for pack in core_runtime._effect_packs(controller)} == {"calm-pack", "second-pack"}


def test_an_unsafe_store_is_never_kept_and_transient_errors_are_not_cached(
    headless, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from jrbar import effect_pack_store

    controller, root = _effects_daemon(headless, monkeypatch, tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("outside", encoding="utf-8")
    root.mkdir()
    (root / "calm-pack.json").symlink_to(outside)
    lines: list[str] = []
    controller._core_log = lines.append

    assert core_runtime._effect_packs(controller) == ()
    assert core_runtime._effect_packs(controller) == ()
    assert controller._core_effect_packs_cache is None
    assert len([line for line in lines if "effect packs unavailable" in line]) == 2

    (root / "calm-pack.json").unlink()
    assert effect_pack_store.EffectPackStore(root).install(_effect_pack_payload("calm-pack")).accepted

    # An error that is not the store failing closed (a transient OSError)
    # is not remembered.
    attempts = {"count": 0}
    real_list = effect_pack_store.EffectPackStore.list

    def flaky_list(store):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise OSError("temporarily unavailable")
        return real_list(store)

    monkeypatch.setattr(effect_pack_store.EffectPackStore, "list", flaky_list)
    assert core_runtime._effect_packs(controller) == ()
    assert [pack.pack_id for pack in core_runtime._effect_packs(controller)] == ["calm-pack"]
    assert attempts["count"] == 2

    # A transient OSError inside _read_leaf (wrapped as EffectPackStoreError)
    # must also skip caching and recover on the next call.
    controller._core_effect_packs_cache = None
    monkeypatch.setattr(effect_pack_store.EffectPackStore, "list", real_list)
    read_attempts = {"count": 0}
    real_read = effect_pack_store.read_private_bytes_with_identity

    def flaky_read(path, *args, **kwargs):
        read_attempts["count"] += 1
        if read_attempts["count"] == 1:
            raise OSError("transient read error")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(effect_pack_store, "read_private_bytes_with_identity", flaky_read)
    assert core_runtime._effect_packs(controller) == ()
    assert controller._core_effect_packs_cache is None
    assert [pack.pack_id for pack in core_runtime._effect_packs(controller)] == ["calm-pack"]
    assert read_attempts["count"] == 2


def test_effect_commands_read_and_write_the_real_stores__and_2_more(headless, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # --- scenario: effect_commands_read_and_write_the_real_stores
    import json

    from jrbar import core_effects, effect_assignment_store
    from jrbar.effect_assignment_store import EffectAssignmentCache
    from jrbar.effect_registry import EFFECT_REGISTRY

    monkeypatch.setattr(effect_assignment_store, "default_effect_assignment_path", lambda home=None: tmp_path / "assignments.json")
    monkeypatch.setattr("jrbar.state_paths.default_effect_pack_store_path", lambda home=None: tmp_path / "packs")
    monkeypatch.setattr(core_effects, "default_state_dir", lambda *_: tmp_path)
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    monkeypatch.setattr(type(controller), "_effect_assignment_cache", EffectAssignmentCache(registry=EFFECT_REGISTRY), raising=False)

    catalog = controller._core_dispatch("list_effects", {})
    assert {"none", "pulse", "alert", "aurora"} <= {effect["id"] for effect in catalog["effects"]}
    # The generation describes the catalog, not how often something saved:
    # a daemon that has never written an assignment used to publish 0 here
    # and the Studio badge read "gen 0".
    assert catalog["packs"] == []
    assert catalog["generation"] == core_effects.catalog_generation(EFFECT_REGISTRY, ())
    assert catalog["generation"] > 0
    # state carries the same number, so the app sees catalog changes on
    # the state channel without a second request.
    assert controller._core_build_state()["catalog_generation"] == catalog["generation"]
    # ``health.detected`` is the Settings > Agents & Usage install gate.
    detected = controller._core_build_state()["health"]["detected"]
    assert isinstance(detected, dict) and all(
        type(value) is bool for value in detected.values()
    )
    render = controller._core_dispatch("render_effect", {"effect_id": "blink", "parameters": {"cadence": "double"}, "led_count": 2})
    assert render["led_count"] == 2 and render["cadence"]["id"] == "double" and "300ms" in render["program"]
    with pytest.raises(CommandError) as unknown:
        controller._core_dispatch("render_effect", {"effect_id": "nope"})
    assert unknown.value.code == "unknown_effect"

    empty_assignments = controller._core_dispatch("list_assignments", {})
    assert empty_assignments["assignments"] == []
    reply = controller._core_dispatch(
        "set_assignment", {"effect_id": "aurora", "scope": "provider", "target_id": "codex", "parameters": {"wave_count": 3}}
    )
    assert reply["assignment"] == {"effect_id": "aurora", "scope": "provider", "target_id": "codex", "parameters": reply["assignment"]["parameters"]}
    assert reply["assignment"]["parameters"]["wave_count"] == 3
    assert reply["assignments"][0]["parameters"]["wave_count"] == 3
    # Saving an assignment moves both generations off what they were.
    assert reply["generation"] != empty_assignments["generation"]
    assert controller._core_dispatch("list_effects", {})["generation"] != catalog["generation"]
    saved = json.loads((tmp_path / "assignments.json").read_text())
    assert saved["assignments"][0]["effect_id"] == "aurora"
    for scope, target, code in (("semantic", "asking", "reserved_semantic"), ("global", "x", "invalid_target"), ("bogus", None, "invalid_scope")):
        with pytest.raises(CommandError) as refused:
            controller._core_dispatch("set_assignment", {"effect_id": "pulse", "scope": scope, "target_id": target})
        assert refused.value.code == code
    cleared = controller._core_dispatch("clear_assignment", {"scope": "provider", "target_id": "codex"})
    assert cleared["removed"] is True and cleared["assignments"] == []
    assert controller._core_dispatch("clear_assignment", {"scope": "provider", "target_id": "codex"})["removed"] is False

    exported = controller._core_dispatch(
        "export_effect_pack", {"ids": ["pulse", "aurora"], "path": str(tmp_path / "out" / "my pack.json"), "name": "Night Lab"}
    )
    assert exported["effects"] == 2 and exported["id"] == "night-lab"
    imported = controller._core_dispatch("import_effect_pack", {"path": exported["path"]})
    assert imported["imported"] == {"id": "night-lab", "name": "Night Lab", "effects": 2}
    assert "pack:night-lab:aurora" in {effect["id"] for effect in imported["effects"]}
    assert imported["packs"][0]["path"] == exported["path"]
    with pytest.raises(CommandError) as again:
        controller._core_dispatch("import_effect_pack", {"path": exported["path"]})
    assert again.value.code == "conflict"
    with pytest.raises(CommandError) as bad:
        controller._core_dispatch("import_effect_pack", {"path": str(tmp_path / "missing.json")})
    assert bad.value.code == "invalid_pack"
    packed = controller._core_dispatch("render_effect", {"effect_id": "pack:night-lab:aurora", "parameters": {"duration_seconds": 1.0}})
    assert packed["parameters"]["motion"] == "aurora" and packed["program"]

    # --- scenario: set_assignment_rejects_states_that_cannot_fire
    monkeypatch.undo()
    """State-scope assigns the router can never deliver are refused.

    ``_semantic_kind`` only ever produces asking/failure/completion/
    notification; a "working" or "idle" row in the assignment document
    would be a write-only promise. The Studio picker stopped offering
    them; the socket refuses them too.
    """
    from jrbar import core_effects, effect_assignment_store
    from jrbar.effect_assignment_store import EffectAssignmentCache
    from jrbar.effect_registry import EFFECT_REGISTRY

    monkeypatch.setattr(effect_assignment_store, "default_effect_assignment_path", lambda home=None: tmp_path / "assignments.json")
    monkeypatch.setattr("jrbar.state_paths.default_effect_pack_store_path", lambda home=None: tmp_path / "packs")
    monkeypatch.setattr(core_effects, "default_state_dir", lambda *_: tmp_path)
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    monkeypatch.setattr(type(controller), "_effect_assignment_cache", EffectAssignmentCache(registry=EFFECT_REGISTRY), raising=False)

    for target in ("working", "idle", "recovery", "environment", "transition", "quota"):
        with pytest.raises(CommandError) as refused:
            controller._core_dispatch("set_assignment", {"effect_id": "pulse", "scope": "semantic", "target_id": target})
        assert refused.value.code == "unroutable_semantic", target

    routed = controller._core_dispatch("set_assignment", {"effect_id": "comet", "scope": "semantic", "target_id": "completion"})
    assert routed["assignment"]["target_id"] == "completion"

    # --- scenario: provider_motion_assignment_writes_the_color_policy
    monkeypatch.undo()
    """"Assign → Provider → <agent>" for a motion must reach the strip.

    ``provider_animation`` is the persistent per-provider motion the solo
    renderers read; recording the row alone was the dead write the
    assignment picker implied but never delivered.
    """
    from jrbar import core_effects, effect_assignment_store
    from jrbar.effect_assignment_store import EffectAssignmentCache
    from jrbar.effect_registry import EFFECT_REGISTRY

    monkeypatch.setattr(effect_assignment_store, "default_effect_assignment_path", lambda home=None: tmp_path / "assignments.json")
    monkeypatch.setattr("jrbar.state_paths.default_effect_pack_store_path", lambda home=None: tmp_path / "packs")
    monkeypatch.setattr(core_effects, "default_state_dir", lambda *_: tmp_path)
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    monkeypatch.setattr(type(controller), "_effect_assignment_cache", EffectAssignmentCache(registry=EFFECT_REGISTRY), raising=False)

    controller._core_dispatch("set_assignment", {"effect_id": "kitt", "scope": "provider", "target_id": "devin"})
    assert controller.settings.colors.provider_animation == {"devin": "kitt"}

    # A non-motion effect assigned to a provider still records (it reshapes
    # that provider's flashes) but must not touch the motion policy.
    controller._core_dispatch("set_assignment", {"effect_id": "rainbow", "scope": "provider", "target_id": "codex"})
    assert controller.settings.colors.provider_animation == {"devin": "kitt"}

    controller._core_dispatch("clear_assignment", {"scope": "provider", "target_id": "devin"})
    assert "devin" not in controller.settings.colors.provider_animation
    # The flash-path assignment for codex survives the devin motion clear.
    assert controller._core_dispatch("list_assignments", {})["assignments"] != []



@pytest.fixture
def provider_motion_assignment(headless, monkeypatch, tmp_path):
    from jrbar import core_effects, effect_assignment_store
    from jrbar import daemon_controller as legacy
    from jrbar.effect_assignment_store import EffectAssignmentCache
    from jrbar.effect_registry import EFFECT_REGISTRY
    from jrbar.settings import save_settings

    target = tmp_path / "motion-settings.json"
    monkeypatch.setattr(effect_assignment_store, "default_effect_assignment_path", lambda home=None: tmp_path / "assignments.json")
    monkeypatch.setattr("jrbar.state_paths.default_effect_pack_store_path", lambda home=None: tmp_path / "packs")
    monkeypatch.setattr(core_effects, "default_state_dir", lambda *_: tmp_path)
    monkeypatch.setattr(legacy, "save_settings", lambda settings: save_settings(settings, target))
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    monkeypatch.setattr(type(controller), "_effect_assignment_cache", EffectAssignmentCache(registry=EFFECT_REGISTRY), raising=False)
    controller._core_dispatch("set_assignment", {"effect_id": "pendulum", "scope": "provider", "target_id": "devin"})
    return controller, target


def test_failed_provider_motion_save_keeps_the_warning_truthful(provider_motion_assignment, monkeypatch):
    from jrbar import daemon_controller as legacy
    from jrbar.settings import load_settings, save_settings

    controller, target = provider_motion_assignment
    previous = controller.settings
    before = target.read_bytes()

    def refuse(_settings):
        raise OSError("synthetic motion settings refusal")

    monkeypatch.setattr(legacy, "save_settings", refuse)
    args = {"effect_id": "kitt", "scope": "provider", "target_id": "devin"}
    reply = controller._core_dispatch("set_assignment", args)
    assert reply["assignment"]["effect_id"] == "kitt"
    assert reply["motion_warning"]
    assert controller.settings == previous
    assert target.read_bytes() == before

    monkeypatch.setattr(legacy, "save_settings", lambda settings: save_settings(settings, target))
    retry = controller._core_dispatch("set_assignment", args)
    assert "motion_warning" not in retry
    assert load_settings(target).colors.provider_animation["devin"] == "kitt"
    assert controller.settings.colors.provider_animation["devin"] == "kitt"


def test_failed_motion_reset_keeps_its_assignment_for_retry(provider_motion_assignment, monkeypatch):
    from jrbar import daemon_controller as legacy
    from jrbar.settings import load_settings, save_settings

    controller, target = provider_motion_assignment
    previous = controller.settings
    assignments = controller._core_dispatch("list_assignments", {})["assignments"]

    def refuse(_settings):
        raise OSError("synthetic motion reset refusal")

    monkeypatch.setattr(legacy, "save_settings", refuse)
    args = {"scope": "provider", "target_id": "devin"}
    with pytest.raises(CommandError) as refused:
        controller._core_dispatch("clear_assignment", args)
    assert refused.value.code == "refused"
    assert controller.settings == previous
    assert load_settings(target) == previous
    assert controller._core_dispatch("list_assignments", {})["assignments"] == assignments

    monkeypatch.setattr(legacy, "save_settings", lambda settings: save_settings(settings, target))
    retry = controller._core_dispatch("clear_assignment", args)
    assert retry["removed"] is True
    assert retry["assignments"] == []
    assert "devin" not in controller.settings.colors.provider_animation
    assert "devin" not in load_settings(target).colors.provider_animation


def test_motion_removal_retries_after_assignment_file_failure(provider_motion_assignment, monkeypatch):
    from jrbar import effect_assignment_store
    from jrbar.settings import load_settings

    controller, target = provider_motion_assignment
    assignments = controller._core_dispatch("list_assignments", {})["assignments"]
    save = effect_assignment_store.save_effect_assignments

    def refuse(*_args):
        raise OSError("synthetic assignment file refusal")

    monkeypatch.setattr(effect_assignment_store, "save_effect_assignments", refuse)
    args = {"scope": "provider", "target_id": "devin"}
    with pytest.raises(CommandError) as refused:
        controller._core_dispatch("clear_assignment", args)
    assert refused.value.code == "refused"
    assert controller._core_dispatch("list_assignments", {})["assignments"] == assignments

    monkeypatch.setattr(effect_assignment_store, "save_effect_assignments", save)
    retry = controller._core_dispatch("clear_assignment", args)
    assert retry["removed"] is True
    assert retry["assignments"] == []
    assert "devin" not in controller.settings.colors.provider_animation
    assert "devin" not in load_settings(target).colors.provider_animation


def test_missing_assignment_removal_preserves_a_manual_motion(provider_motion_assignment):
    from jrbar.settings import load_settings

    controller, target = provider_motion_assignment
    args = {"scope": "provider", "target_id": "devin"}
    controller._core_dispatch("clear_assignment", args)
    colors = controller.settings.colors.with_agent_animation("devin", "kitt")
    controller.settings = controller.settings.with_colors(colors)
    controller._core_legacy().save_settings(controller.settings)
    reply = controller._core_dispatch("clear_assignment", args)
    assert reply["removed"] is False
    assert controller.settings.colors.provider_animation["devin"] == "kitt"
    assert load_settings(target).colors.provider_animation["devin"] == "kitt"


def test_remove_effect_pack_uninstalls__and_1_more(headless, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # --- scenario: remove_effect_pack_uninstalls
    """The Studio calls ``remove_effect_pack``; a missing handler used to
    answer unknown_command forever."""
    from jrbar import core_effects, effect_assignment_store
    from jrbar.effect_assignment_store import EffectAssignmentCache
    from jrbar.effect_registry import EFFECT_REGISTRY

    monkeypatch.setattr(effect_assignment_store, "default_effect_assignment_path", lambda home=None: tmp_path / "assignments.json")
    monkeypatch.setattr("jrbar.state_paths.default_effect_pack_store_path", lambda home=None: tmp_path / "packs")
    monkeypatch.setattr(core_effects, "default_state_dir", lambda *_: tmp_path)
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    monkeypatch.setattr(type(controller), "_effect_assignment_cache", EffectAssignmentCache(registry=EFFECT_REGISTRY), raising=False)

    exported = controller._core_dispatch(
        "export_effect_pack", {"ids": ["pulse"], "path": str(tmp_path / "pack.json"), "name": "Temp"}
    )
    controller._core_dispatch("import_effect_pack", {"path": exported["path"]})
    assert "pack:temp:pulse" in {e["id"] for e in controller._core_dispatch("list_effects", {})["effects"]}

    removed = controller._core_dispatch("remove_effect_pack", {"pack_id": "temp"})
    assert removed["removed"] == {"id": "temp"}
    assert "pack:temp:pulse" not in {e["id"] for e in removed["effects"]}

    with pytest.raises(CommandError) as gone:
        controller._core_dispatch("remove_effect_pack", {"pack_id": "temp"})
    assert gone.value.code == "not_installed"

    # --- scenario: project_assignment_accepts_origin_labels
    monkeypatch.undo()
    """A project target is the session's origin label ("Claude in VS
    Code"); rejecting spaces made every real target unwritable."""
    from jrbar import core_effects, effect_assignment_store
    from jrbar.effect_assignment_store import EffectAssignmentCache
    from jrbar.effect_registry import EFFECT_REGISTRY

    monkeypatch.setattr(effect_assignment_store, "default_effect_assignment_path", lambda home=None: tmp_path / "assignments.json")
    monkeypatch.setattr("jrbar.state_paths.default_effect_pack_store_path", lambda home=None: tmp_path / "packs")
    monkeypatch.setattr(core_effects, "default_state_dir", lambda *_: tmp_path)
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    monkeypatch.setattr(type(controller), "_effect_assignment_cache", EffectAssignmentCache(registry=EFFECT_REGISTRY), raising=False)

    reply = controller._core_dispatch(
        "set_assignment", {"effect_id": "pulse", "scope": "project", "target_id": "Claude in VS Code"}
    )
    assert reply["assignment"]["target_id"] == "Claude in VS Code"



def test_daemon_removes_serve_token_before_startup_can_spawn_children(monkeypatch: pytest.MonkeyPatch) -> None:
    from jrbar import core_runtime

    class StopStartup(Exception):
        pass

    monkeypatch.setenv("JRBAR_SERVE_ACCESS_TOKEN", "fixture-token-" + "t" * 32)

    def read_startup_pipe(**_kwargs):
        assert "JRBAR_SERVE_ACCESS_TOKEN" not in os.environ
        raise StopStartup

    monkeypatch.setattr(core_runtime, "authority_from_process", read_startup_pipe)
    with pytest.raises(StopStartup):
        core_runtime.run_core([])


def test_core_reports_an_occupied_socket_before_starting_services(short_tmp_path, monkeypatch, capsys) -> None:
    import socket

    from jrbar import core_runtime

    path = short_tmp_path / "core.sock"
    monkeypatch.setattr(core_runtime, "authority_from_process", lambda **_kwargs: pytest.fail("daemon started"))
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as existing:
        existing.bind(str(path))
        existing.listen()
        inode = path.stat().st_ino
        assert core_runtime.run_core(["--socket", str(path)]) == 75
        assert path.stat().st_ino == inode
    assert "already owns" in capsys.readouterr().err


def test_core_reports_a_failed_socket_probe_as_its_own_error(short_tmp_path, monkeypatch, capsys) -> None:
    import socket

    from jrbar import core_runtime

    path = short_tmp_path / "core.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as existing:
        existing.bind(str(path))
    inode = path.stat().st_ino
    monkeypatch.setattr(core_runtime, "authority_from_process", lambda **_kwargs: pytest.fail("daemon started"))

    def refuse(*_args):
        raise PermissionError("fixture socket access denied")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    assert core_runtime.run_core(["--socket", str(path)]) != 75
    assert "fixture socket access denied" in capsys.readouterr().err
    assert path.stat().st_ino == inode


def test_serve_server_tracks_serve_enabled_and_the_token__and_2_more(headless, monkeypatch: pytest.MonkeyPatch) -> None:
    # --- scenario: serve_server_tracks_serve_enabled_and_the_token
    """Settings > Remote's switch runs the loopback endpoint it describes."""
    monkeypatch.setenv("JRBAR_SERVE_PORT", "0")
    controller = headless
    controller._core_serve_access_token = "t" * 32
    controller.applicationDidFinishLaunching_(None)

    reply = controller._core_dispatch("serve_token", {})
    assert reply["enabled"] is False and reply["running"] is False
    assert reply["token"] == "t" * 32

    controller._core_dispatch("set_setting", {"path": "serve_enabled", "value": True})
    server = getattr(controller, "_core_serve_server", None)
    assert server is not None
    assert controller._core_dispatch("serve_token", {})["running"] is True
    assert server.server_address[1] != 0

    controller._core_dispatch("set_setting", {"path": "serve_enabled", "value": False})
    assert getattr(controller, "_core_serve_server", None) is None
    assert controller._core_dispatch("serve_token", {})["running"] is False

    # --- scenario: serve_server_needs_a_startup_token
    monkeypatch.undo()
    """No token at daemon startup means no endpoint -- the
    anonymous variant is a CLI flag, never a default."""
    monkeypatch.delenv("JRBAR_SERVE_PORT", raising=False)
    controller = headless
    controller._core_serve_access_token = None
    controller.applicationDidFinishLaunching_(None)

    controller._core_dispatch("set_setting", {"path": "serve_enabled", "value": True})
    assert getattr(controller, "_core_serve_server", None) is None
    reply = controller._core_dispatch("serve_token", {})
    assert reply["enabled"] is True and reply["running"] is False and reply["token"] is None

    # --- scenario: usage_history_scans_the_provider_and_refuses_bad_ranges
    monkeypatch.undo()
    from jrbar import core_usage_history

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    calls: list[tuple[str, int]] = []

    def fake_scan(provider, *, days, home=None):
        calls.append((provider, days))
        return [("claude", "s", "fable", time.time(), 10, 0, 0, 5, "d")]

    monkeypatch.setattr(core_usage_history, "scan_provider_records", fake_scan)
    # The scan runs off the socket thread, so this command needs a real one.
    # Only this one: the fixture's inert Thread stands in for every other
    # daemon thread, and turning them all on would start the HID probe and
    # the start-up warm-up as a side effect of a usage test.
    history_scan_threads = []

    def history_scan_thread(**kwargs):
        thread = REAL_THREAD(**kwargs)
        history_scan_threads.append(thread)
        return thread

    controller._core_usage_history_service = core_usage_history.UsageHistoryService(
        lambda provider, days: core_usage_history.scan_provider_records(provider, days=days),
        controller._core_publish_event,
        log=controller._core_log,
        thread_factory=history_scan_thread,
    )
    controller._core_dispatch("usage_history", {"provider": "claude", "range": "7d"})
    for thread in history_scan_threads:
        thread.join(5.0)
        assert not thread.is_alive()
    document = controller._core_dispatch("usage_history", {"provider": "claude", "range": "7d", "observe": True})
    assert calls == [("claude", 7)]
    assert document["days"][-1]["tokens_in"] == 10 and len(document["days"]) == 7
    with pytest.raises(CommandError) as bad_range:
        controller._core_dispatch("usage_history", {"provider": "claude", "range": "2d"})
    assert bad_range.value.code == "invalid_range"
    # Grok has its own session files now: it is scanned like Claude.
    controller._core_dispatch("usage_history", {"provider": "grok", "range": "7d"})
    for thread in history_scan_threads:
        thread.join(5.0)
        assert not thread.is_alive()
    assert calls[-1] == ("grok", 7)
    with pytest.raises(CommandError) as unknown:
        controller._core_dispatch("usage_history", {"provider": "cursor", "range": "7d"})
    assert unknown.value.code == "not_found"




def test_linked_pro_and_dot_are_written_in_one_worker_command(headless) -> None:
    """With ``devices_linked`` and both mounted, the Dot's request rides on
    the Pro's command: one submission, the Dot written right after the Pro
    from the same presentation, both results applied on the main thread,
    the skew measured, and the lights document saying so."""
    from jrbar.daemon_controller import HardwareWriteRequest, HardwareWriteResult, StatusBarDevice
    from jrbar.led_status import LedDisplayState, LedStatusWrite
    from jrbar.models import AgentMode

    controller = headless
    pro_device = StatusBarDevice("sidepulse:pro:1", "SidePulse", Path("/Volumes/SidePulse"), Path("/Volumes/SidePulse/LEDS.LED"), True, "agent")
    dot_device = StatusBarDevice("sidepulse:dot:1", "SidePulse Dot", Path("/Volumes/PulseDot"), Path("/Volumes/PulseDot/LEDS.LED"), True, "agent")
    pro = HardwareWriteRequest(pro_device, AgentMode.WORKING, None, (), None, 0.5)
    dot = HardwareWriteRequest(dot_device, AgentMode.WORKING, None, (), None, 0.5)
    submitted: list = []
    discarded: list = []
    controller._hardware_write_worker = SimpleNamespace(
        submit=lambda command: submitted.append(command),
        discard_pending_prefix=lambda prefix: discarded.append(prefix),
    )
    controller._hardware_write_generation = 1
    controller._hardware_write_active = True
    controller.settings = controller.settings.with_devices_linked(True)

    controller._submit_hardware_write_requests([pro, dot], 100.0)
    assert [command.payload for command in submitted] == [pro]
    assert controller._core_linked_companion[2] is dot
    assert discarded == [controller._hardware_worker_key(dot_device)]

    completed = {"pro": 100.0, "dot": 100.011}

    def fake_sync(request):
        which = "dot" if request is dot else "pro"
        return HardwareWriteResult(
            request=request,
            write=LedStatusWrite(LedDisplayState.WORKING, request.device.target, "0:#000000", True),
            label=f"{request.device.name} Working",
            agent_display_rendered=True,
            completed_at=completed[which],
        )

    controller._sync_hardware_device = fake_sync
    # The linked Dot write hands the Dot the Pro's program bytes through the
    # Dot's own controller; stub that path so the timing fixture holds.
    handed = []
    options = []

    class FakeDotController:
        def sync_program(self, program, state, **kwargs):
            handed.append((program, state))
            options.append(kwargs)
            return LedStatusWrite(state, dot.device.target, program, True)

    controller.agent_controller_for_device = lambda device: FakeDotController()
    controller._runtime_worker_monotonic = lambda: completed["dot"]
    result = controller._execute_hardware_write_command(submitted[0])
    assert result.request is pro
    dot_command, dot_result = controller._core_linked_results[submitted[0].key]
    assert dot_command.payload is dot and dot_result.request is dot
    # 30% of the strip's LIGHT (nominal 149), and every LED addressed on the
    # narrowed line -- a band painted once and never again is a band that
    # holds a colour from a finished program forever.
    assert handed == [("brightness 149\n0:#000000; 1:#000000", result.write.state)]
    # The strip restarted, so the Dot restarts with it past its deduper,
    # timed from the strip's recorded start (here the worker's stamp: the
    # fake write carries no fsync time) for the Dot's own clock.
    assert options[0]["force"] is True and options[0]["trim_on_reassert"] is False
    assert options[0]["timing"].anchor == completed["pro"]
    assert options[0]["timing"].rate == pytest.approx(0.9734)
    # The Dot plays the strip's program NARROWED, not the strip's bytes: the
    # Pro's `0:#000000` says nothing about the Dot's second LED, and a line
    # that says nothing about an LED is how one gets stranded.
    assert dot_result.write.program == "brightness 149\n0:#000000; 1:#000000"
    assert dot_result.label.endswith(f"extend with {pro.device.name}")

    controller._apply_hardware_write_result(submitted[0], result)
    assert controller._core_linked_results == {}
    assert controller._core_linked_skew_ms == 11.0
    assert set(controller._core_hardware_anchor) == {"sidepulse:pro:1", "sidepulse:dot:1"}

    # Unlinked: every device gets its own command, nothing rides along.
    submitted.clear()
    controller.settings = controller.settings.with_devices_linked(False)
    controller._submit_hardware_write_requests([pro, dot], 100.0)
    assert [command.payload for command in submitted] == [pro, dot]
    assert controller._core_linked_companion is None


def test_the_skew_is_a_diagnostic_and_never_rotates_the_dot(headless) -> None:
    """The write gap between Pro and Dot used to be medianed and baked into
    the Dot's next program as a rotation; each new sample changed the text,
    and the changed text rewrote the Dot within a second of every coupled
    write (79 times in one day's log). The gap is still measured and
    published for old apps, from the writes' own I/O stamps -- and nothing
    reads it to plan anything."""
    from jrbar.daemon_controller import HardwareWriteRequest, HardwareWriteResult
    from jrbar.led_status import LedDisplayState, LedStatusWrite
    from jrbar.models import AgentMode

    controller = headless
    pro, dot = _pro_and_dot(controller)
    controller.settings = controller.settings.with_devices_linked(True)
    controller._hardware_write_generation = 1
    controller._hardware_write_active = True
    submitted: list = []
    controller._hardware_write_worker = SimpleNamespace(
        submit=lambda command: submitted.append(command),
        discard_pending_prefix=lambda prefix: None,
    )
    nominal = "#FF0000 500ms\noff 500ms\nrepeat"
    handed: list[tuple[str, dict]] = []

    class FakeDotController:
        brightness = 255

        def sync_program(self, program, state, **kwargs):
            handed.append((program, kwargs))
            return LedStatusWrite(state, dot.target, program, True, applied_at=100.030)

    controller.agent_controller_for_device = lambda device: FakeDotController()
    pro_request = HardwareWriteRequest(pro, AgentMode.WORKING, None, (), None, 0.5)
    dot_request = HardwareWriteRequest(dot, AgentMode.WORKING, None, (), None, 0.5)
    controller._runtime_worker_monotonic = lambda: 100.5

    def fake_sync(request):
        return HardwareWriteResult(
            request=request,
            write=LedStatusWrite(
                LedDisplayState.WORKING, request.device.target, "0:#000000", True,
                nominal_program=nominal, applied_at=100.010,
            ),
            label=f"{request.device.name} Working",
            agent_display_rendered=True,
            completed_at=100.4,
        )

    controller._sync_hardware_device = fake_sync

    def coupled_write() -> None:
        submitted.clear()
        controller._submit_hardware_write_requests([pro_request, dot_request], 100.0)
        result = controller._execute_hardware_write_command(submitted[0])
        controller._apply_hardware_write_result(submitted[0], result)

    coupled_write()
    coupled_write()
    # The same plan both times: no rotation is baked into the text.
    assert [program for program, _options in handed] == [
        "brightness 149\n#FF0000 500ms\noff 500ms\nrepeat",
        "brightness 149\n#FF0000 500ms\noff 500ms\nrepeat",
    ]
    # The skew is the I/O gap (fsync to fsync), not the worker's stamps.
    assert controller._core_linked_skew_ms == 20.0
    lights = controller._core_build_lights()
    assert lights["linked_skew_ms"] == 20.0
    assert "linked_skew_corrected_ms" not in lights


def test_quitting_turns_every_mounted_strip_off_pro_and_dot(headless, monkeypatch: pytest.MonkeyPatch) -> None:
    """Terminating writes ``off`` to each connected strip's own file: the
    Pro and the Dot both, past the controllers' dedupe (a linked Dot's
    last identity is the Pro's program) and the resting glow; an
    unmounted device and the Screen Bar are skipped, and one failing
    volume does not stop the other."""
    from jrbar import device_writer
    from jrbar.daemon_controller import StatusBarDevice

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro = StatusBarDevice("sidepulse:pro:1", "SidePulse", Path("/Volumes/SidePulse"), Path("/Volumes/SidePulse/LEDS.LED"), True, "agent")
    dot = StatusBarDevice("sidepulse:dot:1", "PulseDot", Path("/Volumes/PulseDot"), Path("/Volumes/PulseDot/LEDS.LED"), True, "agent")
    gone = StatusBarDevice("sidepulse:pro:2", "Spare", Path("/Volumes/Spare"), Path("/Volumes/Spare/LEDS.LED"), False, "agent")
    screen = StatusBarDevice(status_bar.VIRTUAL_DEVICE_ID, "Screen Bar", Path("/virtual"), Path("/virtual/LEDS.LED"), True, "agent")
    controller.status_bar_devices = lambda *, remember=True: [pro, dot, gone, screen]
    writes: list[tuple[str, Path, bool]] = []

    def fake_write(text, *, device_path=None, file_name="LEDS.LED", dry_run=False, preserve_existing_inode=False):
        writes.append((text, device_path, preserve_existing_inode))
        if device_path == pro.target:
            raise OSError("volume busy")
        return device_path

    monkeypatch.setattr(device_writer, "write_led_program", fake_write)
    assert controller._core_lights_off() == ["sidepulse:dot:1"]
    assert writes == [("off", pro.target, True), ("off", dot.target, True)]

    # The real terminate path reaches it, once, after the legacy teardown.
    writes.clear()
    controller.applicationWillTerminate_(None)
    assert [path for _text, path, _keep in writes] == [pro.target, dot.target]
    controller.applicationWillTerminate_(None)
    assert len(writes) == 2


def test_extra_lookups_serve_new_sessions_before_refreshing_expired_ones() -> None:
    from jrbar.core_runtime import plan_extra_lookups

    cached = {"a": (0.0, None), "b": (1.0, None), "c": (50.0, None)}
    ids = ["a", "b", "c", "d", "e"]
    # d and e were never looked up: they win, then the stalest expired (a, b); c is fresh.
    assert plan_extra_lookups(ids, cached, now=60.0, ttl=30.0, budget=3) == ["d", "e", "a"]
    assert plan_extra_lookups(ids, cached, now=60.0, ttl=30.0, budget=10) == ["d", "e", "a", "b"]
    assert plan_extra_lookups(ids, cached, now=60.0, ttl=30.0, budget=0) == []
    assert plan_extra_lookups([], cached, now=60.0, ttl=30.0, budget=3) == []


def test_linked_dot_stops_extrapolating_phase_when_the_lid_closes(headless, monkeypatch) -> None:
    from jrbar import core_power

    controller = headless
    controller._core = _FakeServer()
    lid = [False]
    link = controller._core_linked
    link.epoch = object()
    link.phase_error_ms = 12.0
    monkeypatch.setattr(core_power, "lid_closed", lambda _: lid[0])
    monkeypatch.setattr(controller, "_core_build_lights", lambda: {
        "t": "lights", "dot_link": {"role": "extend", "state": "linked", "tolerance_ms": 40,
                                   "phase_error_ms": link.phase_error_ms},
    })

    controller._core_publish_lights()
    assert controller._core_linked_sync_timer is not None
    assert controller._core.published[-1][1]["dot_link"]["phase_error_ms"] == 12.0
    lid[0] = True
    controller._core_publish_lights()
    assert controller._core_linked_sync_timer is None
    assert link.current_error(1000) is None
    assert controller._core.published[-1][1]["dot_link"]["phase_error_ms"] is None
    controller._core_publish_lights()
    assert len(controller._core.published) == 2


def test_linked_dot_replays_the_strip_for_ambient_and_plain_writes(headless) -> None:
    """Once the strip has written, every ordinary or ambient request for
    the Dot replays the strip's program through the Dot's controller. The
    live bug: an ambient "binary heartbeat" write landed on the Dot right
    after the linked write and left it on a solid colour at full brightness.
    Operator previews still reach the Dot."""
    from jrbar.daemon_controller import HardwareWriteRequest, HardwareWriteResult, StatusBarDevice
    from jrbar.led_status import LedDisplayState, LedStatusWrite
    from jrbar.models import AgentMode

    controller = headless
    pro_device = StatusBarDevice("sidepulse:pro:1", "SidePulse", Path("/Volumes/SidePulse"), Path("/Volumes/SidePulse/LEDS.LED"), True, "agent")
    dot_device = StatusBarDevice("sidepulse:dot:1", "SidePulse Dot", Path("/Volumes/PulseDot"), Path("/Volumes/PulseDot/LEDS.LED"), True, "agent")
    controller.settings = controller.settings.with_devices_linked(True)
    controller._runtime_worker_monotonic = lambda: 5.0

    pro = HardwareWriteRequest(pro_device, AgentMode.WORKING, None, (), None, 0.5)
    pro_write = LedStatusWrite(LedDisplayState.WORKING, pro_device.target, "#112233 500ms pulse\nrepeat", True)
    controller._hardware_write_generation = 1
    controller._hardware_write_active = True
    command = controller._hardware_write_command(pro, 100.0)
    controller._core_note_hardware_write(
        command,
        HardwareWriteResult(request=pro, write=pro_write, label="SidePulse Working", agent_display_rendered=True, completed_at=4.0),
    )
    assert controller._core_linked_pro_program == (pro_write.program, pro_write.state)

    handed = []

    class FakeDotController:
        def sync_program(self, program, state, **kwargs):
            handed.append((program, state))
            return LedStatusWrite(state, dot_device.target, program, True)

    controller.agent_controller_for_device = lambda device: FakeDotController()
    ambient = HardwareWriteRequest(
        dot_device, AgentMode.WORKING, None, (), None, 0.5,
        coalesce_identity="ambient-dot-heartbeat",
    )
    result = controller._sync_hardware_device(ambient)
    # Default linked scale 0.3 of the Dot's full brightness -- 30% of the
    # LIGHT, so the nominal code is linear_to_srgb(0.3) * 255 = 149. Scaling
    # the CODE (255 * 0.3 = 76) reads like the same thing and is not: the
    # write boundary decodes it, and 76 arrived as 6.7% of the strip's light.
    assert handed == [(f"brightness 149\n{pro_write.program}", pro_write.state)]
    assert result.write.program.endswith(pro_write.program) and result.label == "SidePulse Dot extend"

    plain = HardwareWriteRequest(dot_device, AgentMode.WORKING, None, (), None, 0.5)
    controller._sync_hardware_device(plain)
    assert len(handed) == 2

    preview = HardwareWriteRequest(
        dot_device, AgentMode.WORKING, None, (), None, 0.5,
        coalesce_identity="preview-effect-studio", preview_session_id="s",
    )
    assert controller._core_linked_dot_follows(preview) is False

    controller.settings = controller.settings.with_devices_linked(False)
    assert controller._core_linked_dot_follows(plain) is False


def test_linked_dot_program_folds_brightness_lines(headless) -> None:
    """Following the strip (the default), the Dot takes the strip's own
    brightness line scaled by ``linked_dot_scale`` in LIGHT (100 -> 71 at
    half), capped by the Dot's manual brightness by the shared rule
    (71 * 200 / 255 = 56) -- and its auto-brightness is ignored. The strip's
    line is folded in, so the Dot never carries two."""
    controller = headless
    pro, dot = _pro_and_dot(controller)
    controller.settings = controller.settings.with_linked_dot_scale(0.5).with_device_brightness(
        dot.device_id, 200, name=dot.name, path=str(dot.root)
    )
    auto_dimmed = SimpleNamespace(brightness=40)
    out = controller._core_dot_plan(auto_dimmed, "brightness 100\n#112233 500ms\nrepeat", device=dot)
    assert out.program == "brightness 56\n#112233 500ms\nrepeat"
    assert out.program.count("brightness") == 1
    assert (
        controller._core_dot_plan(SimpleNamespace(brightness=255), "#FFFFFF").program
        == "brightness 188\n#FFFFFF"
    )

    # --- not following: the Dot's own policy (auto included) is the cap
    controller.settings = replace(controller.settings, linked_follow_brightness=False)
    out = controller._core_dot_plan(auto_dimmed, "brightness 100\n#112233 500ms\nrepeat", device=dot)
    assert out.program == "brightness 11\n#112233 500ms\nrepeat"


def test_a_finished_finite_cue_re_arms_the_live_program_on_either_device(headless) -> None:
    """The Pro was found dark, and the Dot holding one lit LED, because the
    completion cue ended in ``repeat 8`` and nothing wrote again for four
    minutes (the reassert backstop). A cue that ends is a cue that has to
    hand the surface back."""
    import time as _time
    from pathlib import Path as _Path

    from jrbar.daemon_controller import HardwareWriteRequest, HardwareWriteResult, StatusBarDevice
    from jrbar.led_status import LedDisplayState, LedStatusWrite
    from jrbar.models import AgentMode

    controller = headless
    for device_id, name, volume, cue in (
        ("sidepulse:pro:1", "SidePulse", "SidePulse",
         "#791BFF 180ms none\noff 120ms none\n#791BFF 180ms none\noff 520ms none\nrepeat 8"),
        ("sidepulse:dot:1", "SidePulse Dot", "PulseDot",
         "0:#722CA1 1:#14732D 250ms none\n0:#000000 1:#14732D 250ms none\nrepeat 8"),
    ):
        device = StatusBarDevice(
            device_id, name, _Path(f"/Volumes/{volume}"),
            _Path(f"/Volumes/{volume}/LEDS.LED"), True, "agent",
        )
        request = HardwareWriteRequest(device, AgentMode.WORKING, None, (), None, 0.5)
        command = controller._hardware_write_command(request, 100.0)
        write = LedStatusWrite(LedDisplayState.DONE, device.target, cue, True)
        controller._core_note_hardware_write(
            command,
            HardwareWriteResult(
                request=request, write=write, label=f"{name} Done",
                agent_display_rendered=True, completed_at=1.0,
            ),
        )
        assert device_id in controller._core_finite_cue_end

        stub = SimpleNamespace(last_program_identity=("program", cue), last_attempt_monotonic=1.0)
        controller.agent_led_controllers_by_device[device_id] = stub
        # Mid-cue: nothing to do, and nothing may disturb the running cue.
        assert controller._core_repaint_finished_cues(_time.monotonic()) is False
        assert stub.last_program_identity is not None
        # The instant it ends: the deduper is cleared so the next refresh
        # genuinely rewrites, instead of deciding the device is up to date.
        assert controller._core_repaint_finished_cues(
            controller._core_finite_cue_end[device_id]
        ) is True
        assert stub.last_program_identity is None
        assert stub.last_attempt_monotonic == 0.0
        assert device_id not in controller._core_finite_cue_end
        # And it fires exactly once.
        assert controller._core_repaint_finished_cues(_time.monotonic() + 1000) is False

    # A program that loops forever is not a cue and arms nothing.
    device = StatusBarDevice(
        "sidepulse:pro:1", "SidePulse", _Path("/Volumes/SidePulse"),
        _Path("/Volumes/SidePulse/LEDS.LED"), True, "agent",
    )
    request = HardwareWriteRequest(device, AgentMode.WORKING, None, (), None, 0.5)
    controller._core_note_hardware_write(
        controller._hardware_write_command(request, 100.0),
        HardwareWriteResult(
            request=request,
            write=LedStatusWrite(
                LedDisplayState.WORKING, device.target,
                "#00E5FF 600ms pulse\noff 600ms cosine\nrepeat", True,
            ),
            label="SidePulse Working", agent_display_rendered=True, completed_at=1.0,
        ),
    )
    assert controller._core_finite_cue_end == {}



def test_the_dots_role_decides_what_it_plays(headless) -> None:
    """``dot_role`` is the authority over the Dot, not the strip and not a
    per-device display kind. The live 0.8 bug: an eight-LED chase written to
    a two-LED Dot (LEDs 0 and 1 black in most frames, so the Dot looked
    dead), while the Dot's ``why`` stayed frozen on a long-gone quota alert
    because linked mode had taken its render path away."""
    from pathlib import Path as _Path

    from jrbar.daemon_controller import HardwareWriteRequest, StatusBarDevice
    from jrbar.device_writer import leds_addressed_beyond
    from jrbar.models import AgentMode

    controller = headless
    controller.settings = controller.settings.with_devices_linked(True)
    dot_device = StatusBarDevice(
        "sidepulse:dot:1", "SidePulse Dot", _Path("/Volumes/PulseDot"),
        _Path("/Volumes/PulseDot/LEDS.LED"), True, "quota_runway",
    )
    request = HardwareWriteRequest(dot_device, AgentMode.WORKING, None, (), None, 0.5)
    chase = (
        "#000000 #000000 #000000 #000000 #02111E #000000 #000000 #000000 250ms none\n"
        "off 250ms none\nrepeat"
    )
    controller._core_linked_pro_program = (chase, None)
    controller._core_linked_pro_leds = 8

    # extend: the strip's colours, rendered for two LEDs, never wider.
    controller.settings = controller.settings.with_dot_role("extend")
    assert controller._core_linked_dot_follows(request) is True
    plan = controller._core_dot_plan(SimpleNamespace(brightness=255))
    assert leds_addressed_beyond(plan.program, 2) == ()
    assert "#02111E" in plan.program
    assert plan.role == "extend"

    # asks: dark while nobody is needed, amber the moment someone is.
    controller.settings = controller.settings.with_dot_role("asks")
    with controller._core_lock:
        controller._core_documents["state"] = {"aggregate": {"needs_you": 0}}
    # The brightness line still applies: it scales the device's resting glow.
    # ``asks`` is a beacon, not a continuation: linked_dot_scale does not
    # apply to it, so a full-brightness Dot carries no brightness line at all.
    assert controller._core_dot_plan(SimpleNamespace(brightness=255)).program == "off"
    # A session merely waiting on input carries no answerable ask row, but
    # the fleet headline still says needs_you -- and a person is still needed.
    with controller._core_lock:
        controller._core_documents["state"] = {
            "aggregate": {"needs_you": 0, "mode": "needs_you"}
        }
    assert controller._core_dot_beacon_facts().ask_count == 1
    with controller._core_lock:
        controller._core_documents["state"] = {"aggregate": {"needs_you": 1}}
    asking = controller._core_dot_plan(SimpleNamespace(brightness=255))
    assert asking.program.splitlines()[0].startswith("#FF9F0A") and asking.why == "waiting"
    # No strip needed: a beacon is not a continuation of anything.
    controller._core_linked_pro_program = None
    assert controller._core_linked_dot_follows(request) is True

    # status: the Dot renders its own two-LED display, as it always has.
    controller.settings = controller.settings.with_dot_role("status")
    assert controller._core_linked_dot_follows(request) is False
    assert controller._core_dot_plan(SimpleNamespace(brightness=255)) is None


def _pro_and_dot(controller, *, second_strip: bool = False):
    """A connected SidePulse + PulseDot (+ a second strip on demand) and the
    plumbing ``_core_build_lights`` needs to describe them."""
    from jrbar.daemon_controller import StatusBarDevice

    pro = StatusBarDevice("sidepulse:pro:1", "SidePulse", Path("/Volumes/SidePulse"), Path("/Volumes/SidePulse/LEDS.LED"), True, "agent")
    dot = StatusBarDevice("sidepulse:dot:1", "SidePulse Dot", Path("/Volumes/PulseDot"), Path("/Volumes/PulseDot/LEDS.LED"), True, "agent")
    devices = [pro, dot]
    if second_strip:
        strip2 = StatusBarDevice("sidepulse:pro:2", "SidePulse Two", Path("/Volumes/SidePulse2"), Path("/Volumes/SidePulse2/LEDS.LED"), True, "agent")
        devices = [pro, strip2, dot]
    controller.status_bar_devices = lambda *, remember=True: list(devices)
    controllers = {
        device.device_id: SimpleNamespace(
            last_program="#112233 500ms pulse\nrepeat", brightness=255
        )
        for device in devices
    }
    controller.agent_led_controllers_by_device = controllers
    return devices


def test_strip_unmount_forgets_the_program_the_dot_was_replaying(headless) -> None:
    """``_core_linked_pro_program`` was written on every strip write and
    never cleared: unplug the strip and the linked Dot kept looping its
    last program forever. The inventory seam in ``refresh_`` now forgets
    it, drops the departed device's anchor, and clears the Dot's dedupe
    identity so its next request falls through to its own display."""
    from jrbar.daemon_controller import HardwareWriteRequest, HardwareWriteResult
    from jrbar.led_status import LedDisplayState, LedStatusWrite
    from jrbar.models import AgentMode

    controller = headless
    pro, dot = _pro_and_dot(controller)
    controller.settings = controller.settings.with_devices_linked(True).with_dot_role("extend")

    pro_request = HardwareWriteRequest(pro, AgentMode.WORKING, None, (), None, 0.5)
    write = LedStatusWrite(LedDisplayState.WORKING, pro.target, "#112233 500ms pulse\nrepeat", True)
    controller._core_note_hardware_write(
        controller._hardware_write_command(pro_request, 100.0),
        HardwareWriteResult(request=pro_request, write=write, label="SidePulse Working", agent_display_rendered=True, completed_at=4.0),
    )
    assert controller._core_linked_pro_program == (write.program, write.state)
    assert controller._core_hardware_anchor.get(pro.device_id) is not None
    dot_controller = controller.agent_led_controllers_by_device[dot.device_id]
    dot_controller.last_program_identity = ("program", write.program)
    dot_controller.last_attempt_monotonic = 9.0

    # The strip leaves: the inventory seam runs on the refresh that saw it.
    controller.status_bar_devices = lambda *, remember=True: [dot]
    controller._core_note_device_inventory([dot], [("device_disconnected", "SidePulse", pro.device_id)])
    assert controller._core_linked_pro_program is None
    assert controller._core_linked_skew_ms is None and controller._core_linked_skew_at is None
    assert pro.device_id not in controller._core_hardware_anchor
    assert dot_controller.last_program_identity is None
    assert dot_controller.last_attempt_monotonic == 0.0

    # The next Dot request falls through to its own display, and the
    # lights document stops calling anything linked.
    dot_request = HardwareWriteRequest(dot, AgentMode.WORKING, None, (), None, 0.5)
    assert controller._core_linked_dot_follows(dot_request) is False
    lights = controller._core_build_lights()
    assert "hardware" not in lights["surfaces"]
    assert lights["surfaces"]["dot"].get("role") is None
    assert lights["dot_link"] == {"state": "no_strip", "role": "extend", "error": None}

    # Idle refreshes while the strip stays gone do not keep punching the
    # deduper: the clear runs once, on the transition.
    dot_controller.last_program_identity = ("program", "own")
    controller._core_note_device_inventory([dot], [])
    assert dot_controller.last_program_identity == ("program", "own")


def test_disconnect_forgets_the_devices_cached_led_count(headless, tmp_path) -> None:
    """The STATUS.TXT LED count is memoized per volume root; the root a
    departed device leaves behind must be re-read, or a Dot swapped in for
    a Pro at the same mount is trusted on the Pro's serial."""
    from jrbar import led_status
    from jrbar.daemon_controller import StatusBarDevice

    root = tmp_path / "SidePulse"
    root.mkdir()
    (root / "STATUS.TXT").write_text("serial SPP-000067\n")

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro = StatusBarDevice(
        "sidepulse:pro:1", "SidePulse", root, root / "LEDS.LED", True, "agent"
    )
    controller.status_bar_devices = lambda *, remember=True: [pro]

    # The inventory learns the volume while the device is connected.
    controller._core_note_device_inventory([pro], [])
    led_status._LED_COUNT_CACHE.clear()
    assert led_status.led_count_for_target(pro.target) == 8
    assert root in led_status._LED_COUNT_CACHE

    controller._core_note_device_inventory(
        [], [("device_disconnected", "SidePulse", pro.device_id)]
    )
    assert root not in led_status._LED_COUNT_CACHE


def test_the_dot_rides_only_the_followed_strip__and_2_more(headless) -> None:
    # --- scenario: the_dot_rides_only_the_followed_strip
    """Two strips mounted: the Dot couples with the FIRST strip in
    inventory order -- the one the lights document calls ``hardware`` --
    and the second strip's writes neither carry the Dot nor overwrite the
    program it replays."""
    from jrbar.daemon_controller import HardwareWriteRequest, HardwareWriteResult
    from jrbar.led_status import LedDisplayState, LedStatusWrite
    from jrbar.models import AgentMode

    controller = headless
    pro, strip2, dot = _pro_and_dot(controller, second_strip=True)
    controller.settings = controller.settings.with_devices_linked(True)
    submitted: list = []
    controller._hardware_write_worker = SimpleNamespace(
        submit=lambda command: submitted.append(command),
        discard_pending_prefix=lambda prefix: None,
    )
    controller._hardware_write_generation = 1
    controller._hardware_write_active = True

    first = HardwareWriteRequest(pro, AgentMode.WORKING, None, (), None, 0.5)
    second = HardwareWriteRequest(strip2, AgentMode.WORKING, None, (), None, 0.5)
    dot_request = HardwareWriteRequest(dot, AgentMode.WORKING, None, (), None, 0.5)
    # The batch order is not the inventory order: the second strip first.
    controller._submit_hardware_write_requests([second, dot_request, first], 100.0)
    assert [command.payload for command in submitted] == [first, second]
    assert controller._core_linked_companion[2] is dot_request

    # The second strip's write is real but is not the followed strip's:
    # it must not replace the program the Dot replays.
    followed_write = LedStatusWrite(LedDisplayState.WORKING, pro.target, "#111111 500ms pulse\nrepeat", True)
    other_write = LedStatusWrite(LedDisplayState.WORKING, strip2.target, "#222222 500ms pulse\nrepeat", True)
    controller._core_note_hardware_write(
        controller._hardware_write_command(first, 100.0),
        HardwareWriteResult(request=first, write=followed_write, label="SidePulse Working", agent_display_rendered=True, completed_at=4.0),
    )
    assert controller._core_linked_pro_program == (followed_write.program, followed_write.state)
    controller._core_note_hardware_write(
        controller._hardware_write_command(second, 100.0),
        HardwareWriteResult(request=second, write=other_write, label="Two Working", agent_display_rendered=True, completed_at=4.0),
    )
    assert controller._core_linked_pro_program == (followed_write.program, followed_write.state)

    # --- scenario: an_uncoupled_batch_leaves_the_dot_its_own_anchor
    """The lights document stamped the Dot with the strip's anchor on
    ``devices_linked`` alone -- even for a batch that never coupled the
    pair, where the two are provably not running from one clock. Only a
    clean coupled write earns the shared anchor."""
    from jrbar.daemon_controller import HardwareWriteRequest
    from jrbar.models import AgentMode

    controller = headless
    pro, dot = _pro_and_dot(controller)
    controller.settings = controller.settings.with_devices_linked(True)
    controller._core_hardware_anchor[pro.device_id] = 1000.0
    controller._core_hardware_anchor[dot.device_id] = 999.0
    controller._core_linked_pair_ok = True
    controller._core_linked_skew_ms = 11.0
    controller._core_linked_skew_at = 1700.0

    # A batch with only the strip in it cannot couple the pair.
    controller._hardware_write_worker = SimpleNamespace(
        submit=lambda command: None,
        discard_pending_prefix=lambda prefix: None,
    )
    controller._hardware_write_generation = 1
    controller._hardware_write_active = True
    controller._submit_hardware_write_requests(
        [HardwareWriteRequest(pro, AgentMode.WORKING, None, (), None, 0.5)], 100.0
    )
    assert controller._core_linked_pair_ok is False
    lights = controller._core_build_lights()
    assert lights["surfaces"]["dot"]["anchor"] == 999.0
    # The skew travels with its measurement instant or not at all.
    assert lights["linked_skew_ms"] == 11.0
    assert lights["linked_skew_at"] == 1700.0

    controller._core_linked_pair_ok = True
    lights = controller._core_build_lights()
    assert lights["surfaces"]["dot"]["anchor"] == 1000.0

    # --- scenario: dot_link_reports_every_state
    """``lights.dot_link`` is always present and says which of the seven
    words applies -- the states a settings toggle alone cannot express
    (``no_strip``, ``failed``) are the point of publishing it."""
    controller = headless
    pro, dot = _pro_and_dot(controller)
    controller.settings = controller.settings.with_devices_linked(True).with_dot_role("extend")

    def link_state() -> dict:
        link = controller._core_build_lights()["dot_link"]
        return {key: link[key] for key in ("state", "role", "error")}

    assert link_state() == {"state": "linked", "role": "extend", "error": None}

    controller._core_linked_dot_error = "OSError"
    assert link_state() == {"state": "failed", "role": "extend", "error": "OSError"}
    controller._core_linked_dot_error = None

    # Roles that need no strip answer before the strip check ever runs.
    controller.settings = controller.settings.with_dot_role("asks")
    assert link_state()["state"] == "beacon"
    controller.settings = controller.settings.with_dot_role("status")
    assert link_state()["state"] == "solo"
    controller.settings = controller.settings.with_dot_role("extend")

    # Dot only, strip gone: extend has nothing to extend.
    controller.status_bar_devices = lambda *, remember=True: [dot]
    controller.agent_led_controllers_by_device.pop(pro.device_id)
    assert link_state() == {"state": "no_strip", "role": "extend", "error": None}

    # No Dot at all, and the link switched off: the two states that carry
    # no role.
    controller.status_bar_devices = lambda *, remember=True: []
    controller.agent_led_controllers_by_device.clear()
    assert link_state() == {"state": "no_dot", "role": None, "error": None}
    controller.settings = controller.settings.with_devices_linked(False)
    assert link_state() == {"state": "off", "role": None, "error": None}



def test_state_devices_linked_names_the_right_mechanism__and_2_more(headless) -> None:
    # --- scenario: state_devices_linked_names_the_right_mechanism
    """``devices[].linked`` used to be the Screen Bar's setting on every
    row, so a Dot reporting ``linked: true`` was claiming the Screen Bar
    follows the strip. Now the field follows the row's ``kind``: the bar
    reports its own setting; Pro and Dot report whether the
    ``devices_linked`` pair is actually in effect."""
    controller = headless
    pro, dot = _pro_and_dot(controller)
    bar = SimpleNamespace(
        device_id=status_bar.VIRTUAL_DEVICE_ID, connected=True,
        brightness=255, name="Screen Bar", target=Path("/virtual"),
        root=Path("/virtual"),
    )
    controller.status_bar_devices = lambda *, remember=True: [pro, dot, bar]
    controller.settings = controller.settings.with_devices_linked(True)

    by_kind = {facts.kind: facts for facts in controller._core_device_facts()}
    assert by_kind["screen_bar"].linked is True  # link_screen_bar_to_hardware's default
    assert by_kind["pro"].linked is True and by_kind["dot"].linked is True

    controller.settings = controller.settings.with_link_screen_bar_to_hardware(False)
    by_kind = {facts.kind: facts for facts in controller._core_device_facts()}
    assert by_kind["screen_bar"].linked is False
    assert by_kind["pro"].linked is True

    # The pair link needs one of each actually connected.
    controller.status_bar_devices = lambda *, remember=True: [dot, bar]
    by_kind = {facts.kind: facts for facts in controller._core_device_facts()}
    assert by_kind["dot"].linked is False

    # --- scenario: the_screen_bar_mirrors_the_strip_only_while_linked
    """With no live Screen Bar call, an UNLINKED bar has no business
    replaying the strip's program -- the mirror surface appeared anyway,
    because nothing checked the link."""
    controller = headless
    pro, dot = _pro_and_dot(controller)
    controller._core_hardware_anchor[pro.device_id] = 1000.0

    controller.settings = controller.settings.with_link_screen_bar_to_hardware(False)
    lights = controller._core_build_lights()
    assert lights["linked"] is False
    assert "screen_bar" not in lights["surfaces"]

    controller.settings = controller.settings.with_link_screen_bar_to_hardware(True)
    lights = controller._core_build_lights()
    assert "screen_bar" in lights["surfaces"]
    assert lights["surfaces"]["screen_bar"]["anchor"] == 1000.0

    # --- scenario: screen_bar_phase_offset_shifts_the_linked_anchor
    """``screen_bar_phase_offset_ms`` nudges the bar's clock against the
    strip's: 250 ms holds the bar's t=0 a quarter second later than the
    strip's write, both on a live call and on the mirror surface."""
    import time as _time

    controller = headless
    pro, dot = _pro_and_dot(controller)
    controller._core_hardware_anchor[pro.device_id] = 1000.0
    controller.settings = controller.settings.with_screen_bar_phase_offset_ms(250)

    # The mirror surface (no live call): hardware anchor plus the offset.
    lights = controller._core_build_lights()
    assert lights["surfaces"]["screen_bar"]["anchor"] == pytest.approx(1000.25)

    # A live program call: the presentation's own anchor loses to the
    # strip's, and the offset lands on top.
    controller.virtual_status_device._live_program_call = (
        "#FF3A00 1.6s pulse\nrepeat",
        {"started_at": _time.monotonic(), "motion": None},
    )
    lights = controller._core_build_lights()
    assert lights["surfaces"]["screen_bar"]["anchor"] == pytest.approx(1000.25)
    controller.virtual_status_device._live_program_call = None

    # The setting clamps to +/-1 s and round-trips through the document.
    assert controller.settings.with_screen_bar_phase_offset_ms(5000).screen_bar_phase_offset_ms == 1000.0
    assert controller.settings.with_screen_bar_phase_offset_ms(-5000).screen_bar_phase_offset_ms == -1000.0
    assert controller.settings.to_dict()["screen_bar_phase_offset_ms"] == 250.0
    reply = controller._core_dispatch("set_setting", {"path": "screen_bar_phase_offset_ms", "value": 120.0})
    assert reply["value"] == 120.0 and controller.settings.screen_bar_phase_offset_ms == 120.0



def test_linked_screen_bar_presents_the_strips_program(headless) -> None:
    """One anchor used to carry TWO programs: the strip's
    ``program_for_snapshot`` render on the hardware and the bar's own
    ``program_for_display_state`` render from the virtual device -- same
    shape, different palette, and the pair read as "blink different".

    Linked, the bar samples the delivered drive program with transfer
    metadata. Its own brightness line may differ; timing stays shared.
    """
    import re
    import time as _time

    from jrbar.daemon_controller import StatusBarDevice
    from jrbar.dot_role import replace_brightness_line as apply_brightness_line
    from jrbar.led_status import (
        apply_strip_transform_to_program,
        delivered_brightness,
    )

    controller = headless
    pro, _dot = _pro_and_dot(controller)
    controller._core_hardware_anchor[pro.device_id] = 1000.0
    controller.settings = controller.settings.with_link_screen_bar_to_hardware(True)

    # The bar uses its own ambient brightness plan, including the shared
    # visibility floor. Minimum glow is applied to pixels by the app.
    virtual_entry = StatusBarDevice(
        status_bar.VIRTUAL_DEVICE_ID, "Screen Bar", Path("/virtual"),
        Path("/virtual/LEDS.LED"), True, "agent", brightness=30,
    )
    devices = controller.status_bar_devices()
    controller.status_bar_devices = lambda *, remember=True: [*devices, virtual_entry]
    controller.settings = controller.settings.with_screen_bar_min_glow(0.25)
    bar_plan = controller._core_brightness_percent(virtual_entry) / 100.0
    bar_code = controller._core_brightness_code(virtual_entry)
    assert 0.0 < bar_plan < delivered_brightness("brightness 200")
    from jrbar.brightness_policy import MIN_AMBIENT_VISIBLE_BRIGHTNESS

    assert bar_code == MIN_AMBIENT_VISIBLE_BRIGHTNESS

    nominal = (
        "brightness 200\n"
        "#8899AA #22456C #122438 #08111A #000000 #000510 #08111A #122438 250ms cosine\n"
        "roll right 2s\n"
        "off 100ms\n"
        "repeat"
    )
    pro_controller = controller.agent_led_controllers_by_device[pro.device_id]
    # Sample delivered drive colors, then remove source calibration in the display.
    pro_controller.last_program = apply_strip_transform_to_program(
        nominal, resting_glow=0.0, gains=(1.0, 0.38, 1.0)
    )
    pro_controller.last_nominal_program = nominal
    pro_controller.channel_gains = (1.0, 0.38, 1.0)
    assert pro_controller.last_program != nominal  # the drive bytes really differ

    virtual_program = "#FF3A00 1.6s pulse\nrepeat"
    controller.virtual_status_device._live_program_call = (
        virtual_program,
        {"started_at": _time.monotonic(), "motion": None},
    )

    lights = controller._core_build_lights()
    strip = lights["surfaces"]["hardware"]
    bar = lights["surfaces"]["screen_bar"]
    assert strip["program"] == pro_controller.last_program

    # Only the global brightness changes. The dark cells, low-level colors,
    # animation timing and directives remain exactly as on the strip.
    assert bar["program"] == apply_brightness_line(pro_controller.last_program, bar_code)
    assert bar["program"] != virtual_program
    assert bar["program"].splitlines()[0] == f"brightness {bar_code}"
    hex_re = r"#[0-9A-Fa-f]{6}"
    outputs = re.findall(hex_re, bar["program"])
    assert outputs == re.findall(hex_re, pro_controller.last_program)
    assert "#000000" in outputs
    assert bar["strip_transfer"]["channel_gains"] == [1.0, 0.38, 1.0]
    assert bar["strip_transfer"]["display_channel_gains"] == [1.0, 1.0, 1.0]

    # Brightness is what the mirrored program drives the bar at -- the
    # bar's ambient plan, and it agrees with the policy it reports.
    assert bar["brightness"] == pytest.approx(delivered_brightness(bar["program"]))
    assert bar["brightness"] == pytest.approx(bar_code / 255.0)
    assert bar["brightness"] == pytest.approx(bar_plan, abs=0.005)
    assert bar["brightness_policy"] == pytest.approx(bar_plan)

    # The strip's clock and the strip's explanation, not the bar's own.
    assert bar["anchor"] == 1000.0
    assert bar["why"] == strip["why"]
    assert bar.get("why_detail") == strip.get("why_detail")
    assert bar["led_count"] == strip["led_count"]

    # Unlinked, the bar's own render is the program again.
    controller.settings = controller.settings.with_link_screen_bar_to_hardware(False)
    lights = controller._core_build_lights()
    assert lights["surfaces"]["screen_bar"]["program"] == virtual_program
    assert "strip_transfer" not in lights["surfaces"]["screen_bar"]
    controller.settings = controller.settings.with_link_screen_bar_to_hardware(True)

    # With no live call the mirror surface tells the same story.
    controller.virtual_status_device._live_program_call = None
    lights = controller._core_build_lights()
    fallback_bar = lights["surfaces"]["screen_bar"]
    assert fallback_bar["program"] == apply_brightness_line(pro_controller.last_program, bar_code)
    assert fallback_bar["brightness"] == pytest.approx(bar_code / 255.0)
    assert fallback_bar["brightness_policy"] == pytest.approx(bar_plan)
    assert fallback_bar["anchor"] == 1000.0

    # A display floor change leaves both linked surfaces on the same program
    # and clock. The native render test measures the pixel change.
    controller.settings = controller.settings.with_screen_bar_min_glow(0.6)
    raised = controller._core_build_lights()["surfaces"]
    for surface in ("screen_bar", "hardware"):
        for field in ("program", "anchor", "brightness"):
            assert raised[surface][field] == lights["surfaces"][surface][field]

    # A screen_bar preview still outranks everything.
    preview_program = "#00FF00 1s\nrepeat"
    controller._core_previews["screen_bar"] = core_runtime._Preview(
        preview_program, _time.monotonic() + 30, _time.time(), (status_bar.VIRTUAL_DEVICE_ID,)
    )
    lights = controller._core_build_lights()
    assert lights["surfaces"]["screen_bar"]["program"] == preview_program
    assert lights["surfaces"]["screen_bar"]["why"] == "preview"
    assert "strip_transfer" not in lights["surfaces"]["screen_bar"]
    controller._core_previews.pop("screen_bar", None)


def test_linked_screen_bar_keeps_a_signals_cut_through(headless) -> None:
    """A strip's ``brightness N`` is only the ambient scalar on the ambient
    kinds. A signal (completion, failure, calendar...) renders at the SIGNAL
    plan, which cuts through idle, sleep and night dims, times the style's
    own intensity. Forcing the bar's idle-dimmed ambient code onto every
    mirrored program played a completion at ~25% on the bar beside a
    full-bright strip: linked, a signal plays at the bar's own signal plan
    at the program's intensity, and only the ambient kinds take the bar's
    ambient code."""
    import time as _time

    from jrbar.daemon_controller import (
        LED_DISPLAY_AGENT,
        LED_DISPLAY_COMPLETION,
        StatusBarDevice,
    )
    from jrbar.dot_role import replace_brightness_line as apply_brightness_line
    from jrbar.led_status import style_to_program
    from jrbar.signals import PATTERN_BREATHE, SignalStyle

    controller = headless
    pro, _dot = _pro_and_dot(controller)
    controller._core_hardware_anchor[pro.device_id] = 1000.0
    controller.settings = controller.settings.with_link_screen_bar_to_hardware(True)
    # The bar is set dimmer than the strip, so the bar's own signal plan and
    # the strip's N are different numbers.
    virtual_entry = StatusBarDevice(
        status_bar.VIRTUAL_DEVICE_ID, "Screen Bar", Path("/virtual"),
        Path("/virtual/LEDS.LED"), True, "agent", brightness=200,
    )
    devices = controller.status_bar_devices()
    controller.status_bar_devices = lambda *, remember=True: [*devices, virtual_entry]
    # Idle: the ambient plan drops to 0.3; the signal plan does not.
    controller.idle_dim_scale_factor = lambda: 0.3
    ambient_code = controller._core_brightness_code(virtual_entry)
    strip_signal = controller.effective_signal_brightness_for_device(pro)
    bar_signal = controller.effective_signal_brightness_for_device(virtual_entry)
    assert (strip_signal, bar_signal) == (255, 200)
    assert ambient_code < 100

    # A half-intensity completion, rendered the way the strip renders one.
    nominal = style_to_program(SignalStyle("#00C853", PATTERN_BREATHE, 1.2, 0.5), strip_signal)
    assert nominal.splitlines()[0] == "brightness 128"
    pro_controller = controller.agent_led_controllers_by_device[pro.device_id]
    pro_controller.last_program = pro_controller.last_nominal_program = nominal
    controller.last_led_display_kind_by_device = {pro.device_id: LED_DISPLAY_COMPLETION}
    controller.completion_sweep_until = _time.monotonic() + 30.0

    # The bar's signal plan at the program's intensity: 200 * 128/255.
    signal_code = 100
    for call in (
        ("#FF3A00 1.6s pulse\nrepeat", {"started_at": _time.monotonic(), "motion": None}),
        None,
    ):
        controller.virtual_status_device._live_program_call = call
        bar = controller._core_build_lights()["surfaces"]["screen_bar"]
        assert bar["program"] == apply_brightness_line(nominal, signal_code)
        assert bar["brightness"] == pytest.approx(signal_code / 255.0)

    # The same program under an ambient kind takes the bar's idle-dimmed code.
    controller.last_led_display_kind_by_device = {pro.device_id: LED_DISPLAY_AGENT}
    bar = controller._core_build_lights()["surfaces"]["screen_bar"]
    assert bar["program"] == apply_brightness_line(nominal, ambient_code)

    # A strip preview plays at the strip's ambient brightness, whatever kind
    # was recorded under it, so the bar takes its ambient code.
    controller.last_led_display_kind_by_device = {pro.device_id: LED_DISPLAY_COMPLETION}
    controller._core_previews["hardware"] = core_runtime._Preview(
        "#00FF00 1s\nrepeat", _time.monotonic() + 30, _time.time(), (pro.device_id,)
    )
    bar = controller._core_build_lights()["surfaces"]["screen_bar"]
    assert bar["brightness"] == pytest.approx(ambient_code / 255.0)
    controller._core_previews.pop("hardware", None)

    # A signal window that has passed is no longer a signal.
    controller.last_led_display_kind_by_device = {pro.device_id: LED_DISPLAY_COMPLETION}
    controller.completion_sweep_until = _time.monotonic() - 1.0
    bar = controller._core_build_lights()["surfaces"]["screen_bar"]
    assert bar["brightness"] == pytest.approx(ambient_code / 255.0)


def test_linked_screen_bar_mirrors_a_lone_dot(headless) -> None:
    """``link_screen_bar_to_hardware`` with only a Dot mounted: the bar
    mirrors the Dot's program, widened 2 -> 8. The mirror used to key on
    ``surfaces["hardware"]`` alone, so a lone Dot left the bar on its own
    render -- the Screen Bar "in sync" did nothing without a strip."""
    import time as _time


    controller = headless
    pro, dot = _pro_and_dot(controller)
    controller.status_bar_devices = lambda *, remember=True: [dot]
    controller.agent_led_controllers_by_device.pop(pro.device_id)
    nominal = "#FF0000 #00FF00 500ms pulse\nrepeat"
    dot_controller = controller.agent_led_controllers_by_device[dot.device_id]
    # The mirror widens the delivered program without changing its colors.
    dot_controller.last_nominal_program = nominal
    dot_controller.last_program = "0:#FF0000 1:#00FF00 500ms pulse\nrepeat"
    controller._core_hardware_anchor[dot.device_id] = 1000.0
    controller.settings = controller.settings.with_link_screen_bar_to_hardware(True)
    controller.settings = controller.settings.with_dot_role("status")

    source_program = dot_controller.last_program

    # a. The bar mirrors the Dot: widened program, the Dot's anchor, the
    #    Dot's why -- and always at the bar's own LED count.
    lights = controller._core_build_lights()
    bar = lights["surfaces"]["screen_bar"]
    assert bar["program"] == source_program
    assert bar["source_led_count"] == 2
    assert bar["led_count"] == 8
    assert bar["anchor"] == 1000.0
    assert bar["why"] == lights["surfaces"]["dot"]["why"]

    # b. The phase offset lands on the Dot's anchor exactly as on a strip's.
    controller.settings = controller.settings.with_screen_bar_phase_offset_ms(250)
    lights = controller._core_build_lights()
    assert lights["surfaces"]["screen_bar"]["anchor"] == pytest.approx(1000.25)

    # c. A live Screen Bar call does not displace the mirror.
    controller.virtual_status_device._live_program_call = (
        "#FF3A00 1.6s pulse\nrepeat",
        {"started_at": _time.monotonic(), "motion": None},
    )
    lights = controller._core_build_lights()
    bar = lights["surfaces"]["screen_bar"]
    assert bar["program"] == source_program
    assert bar["source_led_count"] == 2
    assert bar["anchor"] == pytest.approx(1000.25)

    # d. ``asks`` is a beacon: deliberately dark until needed, and the bar
    #    must not mirror that darkness -- its own render stands.
    controller.settings = controller.settings.with_dot_role("asks")
    lights = controller._core_build_lights()
    assert lights["surfaces"]["screen_bar"]["program"] == "#FF3A00 1.6s pulse\nrepeat"
    controller.virtual_status_device._live_program_call = None
    controller.settings = controller.settings.with_dot_role("status")
    controller.settings = controller.settings.with_screen_bar_phase_offset_ms(0)

    # e. A mounted strip still wins: the Dot is only the fallback.
    controller.status_bar_devices = lambda *, remember=True: [pro, dot]
    controller.agent_led_controllers_by_device[pro.device_id] = SimpleNamespace(
        last_program="#112233 500ms pulse\nrepeat", brightness=255,
    )
    controller._core_hardware_anchor[pro.device_id] = 2000.0
    lights = controller._core_build_lights()
    bar = lights["surfaces"]["screen_bar"]
    assert bar["anchor"] == 2000.0
    assert bar["program"] == "#112233 500ms pulse\nrepeat"

    # f. Unlinked, the bar has no program of its own to claim.
    controller.status_bar_devices = lambda *, remember=True: [dot]
    controller.agent_led_controllers_by_device.pop(pro.device_id, None)
    controller.settings = controller.settings.with_link_screen_bar_to_hardware(False)
    lights = controller._core_build_lights()
    assert "screen_bar" not in lights["surfaces"]


def _calibration_devices(controller, *, stored_gains=(1.0, 0.38, 1.0), with_dot=True):
    """A strip (and Dot) with real dry-run controllers, so the preview's
    write path runs end to end and the exact bytes stay inspectable."""
    from jrbar.daemon_controller import StatusBarDevice
    from jrbar.led_status import AgentLedController

    pro = StatusBarDevice(
        "sidepulse:pro:1", "SidePulse", Path("/Volumes/SidePulse"),
        Path("/Volumes/SidePulse/LEDS.LED"), True, "agent",
        channel_gains=stored_gains, resting_glow=0.1, brightness=200,
    )
    dot = StatusBarDevice(
        "sidepulse:dot:1", "PulseDot", Path("/Volumes/PulseDot"),
        Path("/Volumes/PulseDot/LEDS.LED"), True, "agent",
        channel_gains=stored_gains, brightness=255,
    )
    devices = [pro, dot] if with_dot else [pro]
    controller.status_bar_devices = lambda *, remember=True: list(devices)
    controllers = {
        device.device_id: AgentLedController(device_path=device.target, dry_run=True)
        for device in devices
    }

    def make(device):
        entry = controllers[device.device_id]
        entry.brightness = device.brightness
        entry.channel_gains = device.channel_gains
        entry.resting_glow = device.resting_glow
        return entry

    controller.agent_controller_for_device = make
    controller.agent_led_controllers_by_device = controllers
    return devices


def test_a_new_strip_program_never_goes_out_with_the_last_ones_start(headless, monkeypatch) -> None:
    """The writer's thread holds the new program before the main thread hears
    of the write. A lights frame built in between plays from the new start."""
    import time as _time

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, _dot = _calibration_devices(controller)
    controller._core_hardware_anchor[pro.device_id] = _time.time() - 60.0
    strip = controller.agent_led_controllers_by_device[pro.device_id]
    strip.last_program = strip.last_nominal_program = "#804020 1s pulse\nrepeat"
    for ago, expected in ((60.0, 60.0), (2.0, 2.0)):
        strip.last_applied_monotonic = _time.monotonic() - ago
        anchor = controller._core_build_lights()["surfaces"]["hardware"]["anchor"]
        assert _time.time() - anchor == pytest.approx(expected, abs=0.5)
    # The Mac naps: wall time moves on, the clock the write was stamped with does not.
    wall = _time.time
    monkeypatch.setattr(_time, "time", lambda: wall() + 1234.0)
    assert controller._core_build_lights()["surfaces"]["hardware"]["anchor"] == anchor


@pytest.mark.parametrize("failure", ["io", "refused"])
def test_failed_calibration_apply_keeps_the_previous_profile_and_preview(headless, monkeypatch, tmp_path, failure):
    from jrbar import daemon_controller as legacy
    from jrbar.settings import SettingsWriteRefusedError, load_settings, save_settings

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, _dot = _calibration_devices(controller)
    previous = controller.settings
    target = tmp_path / "calibration-settings.json"
    save_settings(previous, target)
    before = target.read_bytes()
    controller._core_dispatch("preview_calibration", {
        "device": pro.device_id, "gains": {"red": 0.8, "green": 0.7, "blue": 0.9},
    })
    held = controller._core_previews["hardware"]

    def refuse(_settings):
        if failure == "io":
            raise OSError("synthetic unwritable settings")
        raise SettingsWriteRefusedError("synthetic newer settings schema")

    monkeypatch.setattr(legacy, "save_settings", refuse)
    with pytest.raises(CommandError):
        controller._core_dispatch("apply_calibration", {
            "device": pro.device_id, "profile": {"red_gain": 0.8, "brightness": 120},
        })
    assert controller.settings == previous
    assert target.read_bytes() == before
    assert controller._core_previews["hardware"] is held

    monkeypatch.setattr(legacy, "save_settings", lambda settings: save_settings(settings, target))
    reply = controller._core_dispatch("apply_calibration", {
        "device": pro.device_id, "profile": {"red_gain": 0.8, "brightness": 120},
    })
    persisted = load_settings(target)
    assert reply["profile"] == {"red_gain": 0.8, "brightness": 120.0}
    assert persisted == controller.settings
    assert persisted.channel_gains_for_device(pro.device_id) == (0.8, 1.0, 1.0)
    assert persisted.brightness_for_device(pro.device_id) == 120
    assert "hardware" not in controller._core_previews


def test_calibration_apply_waits_for_an_older_settings_write(headless, monkeypatch, tmp_path):
    from jrbar import daemon_controller as legacy
    from jrbar.settings import load_settings, save_settings

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, _dot = _calibration_devices(controller)
    previous = controller.settings
    target = tmp_path / "calibration-settings.json"
    save_settings(previous, target)
    older_started = threading.Event()
    release_older = threading.Event()
    release_apply = threading.Event()
    apply_reached_write = threading.Event()
    original_lock = controller._core_settings_save_lock
    errors = []

    class ObservedLock:
        def __enter__(self):
            if threading.current_thread().name == "synthetic-calibration-apply":
                apply_reached_write.set()
            original_lock.acquire()

        def __exit__(self, *_args):
            original_lock.release()

    def save(settings):
        if threading.current_thread().name == "synthetic-settings-writer":
            older_started.set()
            assert release_older.wait(5)
        save_settings(settings, target)
        if threading.current_thread().name == "synthetic-calibration-apply":
            apply_reached_write.set()
            assert release_apply.wait(5)

    def apply():
        try:
            core_runtime._cmd_apply_calibration(controller, {
                "device": pro.device_id, "profile": {"red_gain": 0.8, "brightness": 120},
            })
        except Exception as error:
            errors.append(error)

    controller._core_settings_save_lock = ObservedLock()
    controller._core_settings_dirty = True
    monkeypatch.setattr(legacy, "save_settings", save)
    writer = REAL_THREAD(target=controller._core_flush_settings, name="synthetic-settings-writer")
    applying = REAL_THREAD(target=apply, name="synthetic-calibration-apply")
    writer.start()
    try:
        assert older_started.wait(5)
        applying.start()
        assert apply_reached_write.wait(5)
    finally:
        release_older.set()
        writer.join(timeout=5)
        release_apply.set()
        if applying.ident is not None:
            applying.join(timeout=5)
    assert not writer.is_alive() and not applying.is_alive()
    assert errors == []
    persisted = load_settings(target)
    assert persisted.channel_gains_for_device(pro.device_id) == (0.8, 1.0, 1.0)
    assert persisted.brightness_for_device(pro.device_id) == 120
    assert persisted == controller.settings


def test_calibration_preview_drives_the_given_gains_once__and_2_more(headless) -> None:
    # --- scenario: calibration_preview_drives_the_given_gains_once
    """Stored G=0.38, working G=1.0: the preview must write what the CALLER
    asked through the strip boundary -- not the stored profile on top, which
    is how the old double-application preview lied (a ~12 drive beside the
    applied 97 on the owner's strip)."""
    from jrbar.led_status import apply_strip_transform_to_program

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, _dot = _calibration_devices(controller)

    reply = controller._core_dispatch("preview_calibration", {
        "device": pro.device_id,
        "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
        "resting_glow": 0.0,
        "patch": "white",
    })
    assert reply["surface"] == "hardware" and reply["companion"] is None
    # The default brightness is the device's stored 200, decoded to its
    # drive code by the same transfer pass as the colours.
    expected = apply_strip_transform_to_program(
        "brightness 200\n#FFFFFF 500ms\nrepeat", resting_glow=0.0, gains=(1.0, 1.0, 1.0)
    )
    led = controller.agent_led_controllers_by_device[pro.device_id]
    assert led.last_program == expected == reply["program"]
    # A nominal white at unity gains transfers to full drive -- the stored
    # 0.38 green die correction never touched it.
    assert "#FFFFFF" in reply["program"]

    reply = controller._core_dispatch("preview_calibration", {
        "device": pro.device_id,
        "gains": {"red": 1.0, "green": 0.38, "blue": 1.0},
        "patch": "white",
    })
    expected = apply_strip_transform_to_program(
        "brightness 200\n#FFFFFF 500ms\nrepeat", resting_glow=0.1, gains=(1.0, 0.38, 1.0)
    )
    # The default glow is the device's STORED one, and the given gains run
    # once -- the second preview wrote different bytes, so it was not deduped.
    assert led.last_program == expected == reply["program"]
    assert "#FFFFFF" not in reply["program"]

    # --- scenario: calibration_preview_transfers_the_patch_and_holds
    """Grey is a nominal colour, not drive bytes: it must come out the far
    side of the strip transfer, and the preview must be held on the device
    (owning its write path) for the sheet's whole session, not three
    seconds."""
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, _dot = _calibration_devices(controller)

    reply = controller._core_dispatch("preview_calibration", {
        "device": pro.device_id,
        "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
        "resting_glow": 0.0,
        "brightness": 128,
        "patch": "grey",
    })
    assert "#808080" not in reply["program"]
    assert "brightness 128" not in reply["program"]  # rewritten to a drive code
    preview = controller._core_previews["hardware"]
    assert preview.held and pro.device_id in preview.device_ids
    remaining = preview.until_monotonic - time.monotonic()
    assert 550 < remaining <= 600.0
    assert pro.device_id in controller._core_held_preview_devices()

    # Every call re-arms the hold rather than stacking another flash.
    preview.until_monotonic = time.monotonic() + 60
    reply = controller._core_dispatch("preview_calibration", {
        "device": pro.device_id,
        "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
        "patch": "white",
    })
    assert controller._core_previews["hardware"].until_monotonic - time.monotonic() > 550

    # A live request that slipped in anyway must not repaint over the hold.
    from jrbar.daemon_controller import HardwareWriteRequest
    from jrbar.models import AgentMode

    request = HardwareWriteRequest(pro, AgentMode.WORKING, None, (), None, 0.5)
    result = controller._sync_hardware_device(request)
    assert result.write.changed is False
    assert controller.agent_led_controllers_by_device[pro.device_id].last_program == reply["program"]

    lights = controller._core_build_lights()
    assert lights["surfaces"]["hardware"]["why"] == "preview"
    assert lights["surfaces"]["hardware"]["program"] == reply["program"]

    # --- scenario: calibration_preview_ends_and_rearms_the_live_program
    """End drops the hold -- the device's own and any companion's -- clears
    the dedupe identity the preview bytes left behind, and republishes."""
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, _dot = _calibration_devices(controller)
    controller._core_dispatch("preview_calibration", {
        "device": pro.device_id,
        "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
    })
    led = controller.agent_led_controllers_by_device[pro.device_id]
    led.last_attempt_monotonic = time.monotonic()

    reply = controller._core_dispatch("end_calibration_preview", {"device": pro.device_id})
    assert reply == {"device": pro.device_id, "ended": True}
    assert "hardware" not in controller._core_previews
    assert led.last_program_identity is None and led.last_attempt_monotonic == 0.0
    controller.refresh_.assert_called()

    # Idempotent: the sheet calls this on Cancel, on Apply and on disappear.
    reply = controller._core_dispatch("end_calibration_preview", {"device": pro.device_id})
    assert reply["ended"] is False
    with pytest.raises(CommandError) as invalid:
        controller._core_dispatch("end_calibration_preview", {})
    assert invalid.value.code == "invalid_args"



def test_dot_companion_preview_lights_the_strip_with_its_stored_profile__and_2_more(headless) -> None:
    # --- scenario: dot_companion_preview_lights_the_strip_with_its_stored_profile
    """Matching the Dot to the strip by eye needs the strip showing the same
    patch at the strip's OWN stored gains and brightness -- the thing the
    Dot will sit beside -- held for the same session."""
    from jrbar.led_status import apply_strip_transform_to_program

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, dot = _calibration_devices(controller)

    reply = controller._core_dispatch("preview_calibration", {
        "device": dot.device_id,
        "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
        "resting_glow": 0.0,
        "brightness": 153,
        "patch": "white",
        "companion": True,
    })
    assert reply["surface"] == "dot" and reply["companion"] == pro.device_id
    dot_led = controller.agent_led_controllers_by_device[dot.device_id]
    assert "brightness " in dot_led.last_program  # the caller's 153, rewritten
    expected_strip = apply_strip_transform_to_program(
        "brightness 200\n#FFFFFF 500ms\nrepeat",
        resting_glow=0.1,
        gains=(1.0, 0.38, 1.0),
    )
    strip_led = controller.agent_led_controllers_by_device[pro.device_id]
    assert strip_led.last_program == expected_strip
    companion = controller._core_previews["hardware"]
    assert companion.held and companion.companion_of == dot.device_id
    assert controller._core_held_preview_devices() == {pro.device_id, dot.device_id}

    # Ending the Dot's session releases the strip too.
    reply = controller._core_dispatch("end_calibration_preview", {"device": dot.device_id})
    assert reply["ended"] is True
    assert not controller._core_previews

    # --- scenario: calibration_preview_ends_when_its_device_leaves
    """A hold can outlive its device by ten minutes: a strip that goes away
    mid-calibration must take its preview (and, for a Dot, the companion's)
    with it, or a replug inside the window would find its live writes still
    suppressed by a session nobody is looking at any more."""
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, dot = _calibration_devices(controller)

    controller._core_dispatch("preview_calibration", {
        "device": dot.device_id,
        "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
        "companion": True,
    })
    assert controller._core_held_preview_devices() == {pro.device_id, dot.device_id}

    # The Dot leaves: its session -- including the held strip -- ends.
    controller.status_bar_devices = lambda *, remember=True: [pro]
    controller._core_note_device_inventory(
        [pro], [("device_disconnected", "PulseDot", dot.device_id)]
    )
    assert not controller._core_previews

    # And a held strip leaving mid-session releases its claim too.
    controller._core_dispatch("preview_calibration", {
        "device": pro.device_id,
        "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
    })
    assert "hardware" in controller._core_previews
    controller.status_bar_devices = lambda *, remember=True: []
    controller._core_note_device_inventory(
        [], [("device_disconnected", "SidePulse", pro.device_id)]
    )
    assert not controller._core_previews

    # --- scenario: calibration_preview_routes_the_screen_bar_to_its_own_surface
    """The Screen Bar is the settings device ``virtual:status-bar``; its
    preview must take the code-domain transform to the ``screen_bar``
    surface -- never the strip boundary, never the physical ``hardware``
    surface."""
    from jrbar.daemon_controller import StatusBarDevice

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    bar = StatusBarDevice(
        status_bar.VIRTUAL_DEVICE_ID, "Screen Bar", Path("/virtual"),
        Path("/virtual/LEDS.LED"), True, "agent", brightness=255,
    )
    controller.status_bar_devices = lambda *, remember=True: [bar]

    reply = controller._core_dispatch("preview_calibration", {
        "device": status_bar.VIRTUAL_DEVICE_ID,
        "gains": {"red": 1.0, "green": 0.5, "blue": 1.0},
        "patch": "white",
    })
    assert reply["surface"] == "screen_bar" and reply["companion"] is None
    # Code domain: 0.5 * 255 -> 128, no sRGB decode -- and brightness stays
    # a code too (the bar's engine multiplies the encoded code).
    assert "#FF80FF" in reply["program"]
    preview = controller._core_previews["screen_bar"]
    assert preview.held and preview.device_ids == (status_bar.VIRTUAL_DEVICE_ID,)
    lights = controller._core_build_lights()
    assert lights["surfaces"]["screen_bar"]["program"] == reply["program"]
    assert lights["surfaces"]["screen_bar"]["why"] == "preview"



def test_calibration_preview_validates_and_finds__and_2_more(headless) -> None:
    # --- scenario: calibration_preview_validates_and_finds
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, _dot = _calibration_devices(controller)

    with pytest.raises(CommandError) as missing:
        controller._core_dispatch("preview_calibration", {"device": "nope", "gains": {}})
    assert missing.value.code == "not_found"
    with pytest.raises(CommandError) as invalid:
        controller._core_dispatch("preview_calibration", {
            "device": pro.device_id, "gains": {"red": 1.0, "green": "fast", "blue": 1.0},
        })
    assert invalid.value.code == "invalid_args"
    with pytest.raises(CommandError) as bad_patch:
        controller._core_dispatch("preview_calibration", {
            "device": pro.device_id,
            "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
            "patch": "chartreuse",
        })
    assert bad_patch.value.code == "invalid_args"

    # Out-of-range numbers clamp rather than fail: a slider at its stop is
    # a valid request.
    reply = controller._core_dispatch("preview_calibration", {
        "device": pro.device_id,
        "gains": {"red": 4.0, "green": 1.0, "blue": 1.0},
        "patch": "#FF8800",
    })
    assert reply["device"] == pro.device_id

    # --- scenario: apply_calibration_persists_brightness_and_glow_on_a_new_device
    """Three fixes: brightness is part of the profile, the glow write used
    to vanish when the device had no settings row yet, and a malformed
    number must answer invalid_args instead of leaking a ValueError."""
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, _dot = _calibration_devices(controller)
    assert all(entry.device_id != pro.device_id for entry in controller.settings.devices)

    with pytest.raises(CommandError) as invalid:
        controller._core_dispatch("apply_calibration", {
            "device": pro.device_id, "profile": {"green_gain": "soon"},
        })
    assert invalid.value.code == "invalid_args"
    with pytest.raises(CommandError) as unknown:
        controller._core_dispatch("apply_calibration", {
            "device": "ghost", "profile": {"brightness": 100},
        })
    assert unknown.value.code == "not_found"

    reply = controller._core_dispatch("apply_calibration", {
        "device": pro.device_id,
        "profile": {"red_gain": 0.9, "resting_glow": 0.08, "brightness": 300},
    })
    assert controller.settings.resting_glow_for_device(pro.device_id) == pytest.approx(0.08)
    assert controller.settings.channel_gains_for_device(pro.device_id) == (0.9, 1.0, 1.0)
    # The reply echoes the persisted (clamped) value, not the request.
    assert reply["profile"] == {"red_gain": 0.9, "resting_glow": pytest.approx(0.08), "brightness": 255.0}
    assert controller.settings.brightness_for_device(pro.device_id) == 255

    # Applying ends any held preview for the device: the persisted values
    # are what the device now shows, so the hold's work is done.
    controller._core_dispatch("preview_calibration", {
        "device": pro.device_id, "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
    })
    assert "hardware" in controller._core_previews
    controller._core_dispatch("apply_calibration", {"device": pro.device_id, "profile": {"blue_gain": 0.8}})
    assert "hardware" not in controller._core_previews

    # --- scenario: calibration_preview_registers_the_hold_before_the_write
    """The write used to land before the hold existed: a live command
    scheduled in the gap painted over the patch, and the just-registered
    hold then refused every repair for the rest of its 600 s. The hold is
    on the books before ``sync_transferred_program`` runs, and a refused
    write withdraws it."""
    from jrbar.led_status import LedDisplayState

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, _dot = _calibration_devices(controller)
    led = controller.agent_led_controllers_by_device[pro.device_id]

    seen = {}
    real_sync = led.sync_transferred_program

    def spied(program, state, **kwargs):
        seen["held_at_write"] = pro.device_id in controller._core_held_preview_devices()
        seen["state"] = state
        return real_sync(program, state, **kwargs)

    led.sync_transferred_program = spied
    controller._core_dispatch("preview_calibration", {
        "device": pro.device_id,
        "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
        "patch": "white",
    })
    assert seen == {"held_at_write": True, "state": LedDisplayState.IDLE}

    # A refused write leaves no hold behind.
    def refusing(program, state, **kwargs):
        raise OSError("device gone")

    led.sync_transferred_program = refusing
    controller._core_dispatch("end_calibration_preview", {"device": pro.device_id})
    with pytest.raises(CommandError) as refused:
        controller._core_dispatch("preview_calibration", {
            "device": pro.device_id,
            "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
            "patch": "white",
        })
    assert refused.value.code == "refused"
    assert pro.device_id not in controller._core_held_preview_devices()
    assert "hardware" not in controller._core_previews



def test_preview_program_refuses_a_held_surface(headless) -> None:
    """A three-second flash must not overwrite a held calibration preview:
    it would drop the hold's entry and paint the patch away mid-match.
    Surface ``busy`` and leave the hold alone; a surface the hold does not
    own still flashes."""
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, dot = _calibration_devices(controller)

    controller._core_dispatch("preview_calibration", {
        "device": pro.device_id,
        "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
        "patch": "white",
    })
    with pytest.raises(CommandError) as busy:
        controller._core_dispatch("preview_program", {
            "surface": "hardware", "program": "#FF0000 500ms\nrepeat",
        })
    assert busy.value.code == "busy"
    assert controller._core_held_preview_devices() == {pro.device_id}
    assert "hardware" not in {
        name for name, p in controller._core_previews.items() if not p.held
    }

    # The Dot is not held: its surface still takes a flash.
    reply = controller._core_dispatch("preview_program", {
        "surface": "dot", "program": "#FF0000 500ms\nrepeat",
    })
    assert reply["devices"] == [dot.device_id]


def test_calibration_preview_leaves_the_next_ask_its_arrival_crest(headless, monkeypatch) -> None:
    """The preview's bookkeeping state must not be ASK: ``arrival_fresh``
    reads ``last_state is not ASK``, so a preview that parked ASK there
    spent the next real ask's once-only crest."""
    from jrbar import colors as colors_module
    from jrbar.colors import ColorSettings
    from jrbar.led_status import LedDisplayState
    from jrbar.models import AgentMode

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, _dot = _calibration_devices(controller)
    led = controller.agent_led_controllers_by_device[pro.device_id]

    controller._core_dispatch("preview_calibration", {
        "device": pro.device_id,
        "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
        "patch": "white",
    })
    assert led.last_state is LedDisplayState.IDLE

    captured = {}
    real_render = colors_module.program_for_snapshot

    def spy(statuses, **kwargs):
        # The live render carries the flag; the phase-zero identity render
        # does not -- record only the call that has it.
        if "include_attention_arrival" in kwargs:
            captured["arrival"] = kwargs["include_attention_arrival"]
        return real_render(statuses, **kwargs)

    monkeypatch.setattr(colors_module, "program_for_snapshot", spy)
    led.sync_snapshot((), ColorSettings.defaults(), fallback_mode=AgentMode.WAITING_FOR_INPUT)
    assert captured["arrival"] is True


def test_battery_display_uses_the_strip_transfer(headless) -> None:
    """Battery mode rendered through the code-domain gain multiply, so the
    same colour meant a different light by display mode -- including a
    ``brightness N`` never decoded. The battery boundary is now the strip's
    own transform, so the bytes match what the agent path would write for
    the same nominal program."""
    from jrbar.battery import BatteryLedController, BatterySnapshot, program_for_battery
    from jrbar.led_status import (
        AgentLedController,
        LedDisplayState,
        apply_strip_transform_to_program,
        led_count_for_target,
    )

    snapshot = BatterySnapshot(percent=64)
    gains = (1.0, 0.38, 1.0)
    battery = BatteryLedController(
        device_path=Path("/Volumes/SidePulse"), dry_run=True,
        brightness=180, channel_gains=gains,
    )
    battery.resting_glow = 0.12
    write = battery.sync_snapshot(snapshot)
    assert write.changed and write.error is None

    target = battery.last_target
    nominal = program_for_battery(
        snapshot, led_count=led_count_for_target(target), brightness=180
    )
    assert battery.last_program == apply_strip_transform_to_program(
        nominal, resting_glow=0.12, gains=gains
    )

    # The same nominal program through the agent controller's write
    # boundary produces the identical bytes.
    agent = AgentLedController(
        device_path=Path("/Volumes/SidePulse"), dry_run=True,
        brightness=180, channel_gains=gains,
    )
    agent.resting_glow = 0.12
    agent_write = agent.sync_program(nominal, LedDisplayState.WORKING)
    assert agent_write.program == battery.last_program


def _visibility_snapshot(now):
    """A snapshot shaped like the owner's report: one live session and four
    rows the panel keeps calling "Done · stale" an hour later."""
    from datetime import datetime, timedelta, timezone

    from jrbar.capacity_types import SourceKey
    from jrbar.models import AgentMode, AgentStatus
    from jrbar.provider_facts import WorkIdentifier, WorkKey

    collected_at = datetime.fromtimestamp(now, tz=timezone.utc)

    def status(agent_id, *, provider, mode, event_name, minutes_ago, stale):
        source = SourceKey(provider, "hooks", "local", "agent_events")
        return AgentStatus(
            provider=provider,
            agent_id=agent_id,
            display_name=agent_id.rsplit(":", 1)[-1],
            mode=mode,
            updated_at=collected_at - timedelta(minutes=minutes_ago),
            event_name=event_name,
            session_id=agent_id.rsplit(":", 1)[-1],
            stale=stale,
            work_key=WorkKey(source, WorkIdentifier(agent_id.replace(":", "."))),
        )

    live = status("claude:session:live", provider="claude", mode=AgentMode.WORKING, event_name="UserPromptSubmit", minutes_ago=0.2, stale=False)
    done = status("devin:session:troubled", provider="devin", mode=AgentMode.COMPLETED, event_name="Stop", minutes_ago=3.5, stale=True)
    done_18 = status("devin:session:fair-tal", provider="devin", mode=AgentMode.COMPLETED, event_name="Stop", minutes_ago=18.1, stale=True)
    closed = status("codex:session:closed", provider="codex", mode=AgentMode.COMPLETED, event_name="SessionEnd", minutes_ago=5.0, stale=True)
    quiet = status("devin:session:lapis-fl", provider="devin", mode=AgentMode.IDLE_READY, event_name="SessionStart", minutes_ago=6.0, stale=True)
    return SimpleNamespace(
        aggregate=SimpleNamespace(mode=AgentMode.WORKING),
        statuses=(live,),
        stale_statuses=(done, done_18, closed, quiet),
        collected_at=collected_at,
    )


@pytest.fixture()
def cleared(headless, tmp_path: Path):
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    controller.clear_agents_path = tmp_path / "clear-agents.json"
    controller.last_snapshot = _visibility_snapshot(time.time())
    controller._core_publish_state()
    return controller


def _listed(controller) -> list[str]:
    with controller._core_lock:
        return [row["id"] for row in (controller._core_documents["state"] or {})["sessions"]]


def test_clear_completed_leaves_only_live_sessions_and_undo_puts_them_back__and_2_more(cleared) -> None:
    # --- scenario: clear_completed_leaves_only_live_sessions_and_undo_puts_them_back
    controller = cleared
    before = _listed(controller)
    assert before == [
        "claude:session:live",
        "devin:session:troubled",
        "devin:session:fair-tal",
        "codex:session:closed",
        "devin:session:lapis-fl",
    ]

    reply = controller._core_dispatch("clear_completed", {"sessions": "all"})

    assert reply["batch"]
    # Every row that was over, including the closed session and the quiet
    # one -- not only "completed recently".
    assert reply["cleared"] == [
        "codex:session:closed",
        "devin:session:fair-tal",
        "devin:session:lapis-fl",
        "devin:session:troubled",
    ]
    assert _listed(controller) == ["claude:session:live"]
    with controller._core_lock:
        state = controller._core_documents["state"]
    assert state["hidden_count"] == 4
    assert state["unseen_completions"] == [] and state["aggregate"]["ready"] == 0
    assert controller.clear_agents_path.exists()

    undone = controller._core_dispatch("undo_clear", {"batch": reply["batch"]})
    assert undone["batch"] == reply["batch"]
    assert undone["restored"] == reply["cleared"]
    assert _listed(controller) == before

    # --- scenario: clear_completed_can_name_a_subset_and_never_touches_live_rows
    controller = cleared

    reply = controller._core_dispatch(
        "clear_completed",
        {"sessions": ["devin:session:troubled", "claude:session:live"]},
    )

    # The live row was asked for and refused; only the finished one cleared.
    assert reply["cleared"] == ["devin:session:troubled"]
    assert _listed(controller) == [
        "claude:session:live",
        "devin:session:fair-tal",
        "codex:session:closed",
        "devin:session:lapis-fl",
    ]

    # --- scenario: clearing_a_list_with_nothing_over_is_a_no_op
    controller = cleared
    controller._core_dispatch("clear_completed", {"sessions": "all"})
    again = controller._core_dispatch("clear_completed", {"sessions": "all"})
    assert again == {"batch": None, "cleared": []}
    assert controller._core_dispatch("clear_completed", {"sessions": []}) == {"batch": None, "cleared": []}
    with pytest.raises(CommandError) as bad:
        controller._core_dispatch("clear_completed", {"sessions": "some"})
    assert bad.value.code == "invalid_args"



def _restore_clear_controller(controller):
    from jrbar.clear_agents_store import ClearAgentsRestoreHealth, load_clear_agents_state

    fresh = type(controller).alloc().init()
    fresh._core = _FakeServer()
    fresh.clear_agents_path = controller.clear_agents_path
    restored = load_clear_agents_state(fresh.clear_agents_path)
    assert restored.health is ClearAgentsRestoreHealth.HEALTHY
    fresh.clear_agents_state = restored.state
    fresh.clear_agents_restore_health = restored.health
    fresh.last_snapshot = controller.last_snapshot
    assert getattr(fresh, "_clear_agents_commit_plan", None) is None
    fresh._core_publish_state()
    return fresh


def test_undo_clear_restores_persisted_batch_without_an_in_memory_plan(cleared) -> None:
    original = cleared
    before = _listed(original)
    reply = original._core_dispatch("clear_completed", {"sessions": "all"})
    restarted = _restore_clear_controller(original)
    assert _listed(restarted) == ["claude:session:live"]

    undone = restarted._core_dispatch("undo_clear", {"batch": reply["batch"]})

    assert undone == {"batch": reply["batch"], "restored": reply["cleared"]}
    assert _listed(restarted) == before
    restored_again = _restore_clear_controller(restarted)
    assert _listed(restored_again) == before
    with pytest.raises(CommandError) as repeated:
        restored_again._core_dispatch("undo_clear", {"batch": reply["batch"]})
    assert repeated.value.code == "refused"


def test_undo_clear_uses_the_saved_latest_batch_when_omitted(cleared) -> None:
    reply = cleared._core_dispatch("clear_completed", {"sessions": "all"})
    restarted = _restore_clear_controller(cleared)
    assert restarted._core_dispatch("undo_clear", {}) == {
        "batch": reply["batch"], "restored": reply["cleared"],
    }


def test_undo_clear_of_a_restored_batch_preserves_newer_activity(cleared) -> None:
    from dataclasses import replace

    from jrbar.models import AgentMode

    reply = cleared._core_dispatch("clear_completed", {"sessions": "all"})
    restarted = _restore_clear_controller(cleared)
    snapshot = restarted.last_snapshot
    previous = snapshot.stale_statuses[0]
    newer = replace(previous, mode=AgentMode.WORKING, event_name="UserPromptSubmit",
                    updated_at=snapshot.collected_at, stale=False)
    restarted.last_snapshot = SimpleNamespace(
        aggregate=snapshot.aggregate,
        statuses=(*snapshot.statuses, newer),
        stale_statuses=tuple(status for status in snapshot.stale_statuses if status.agent_id != previous.agent_id),
        collected_at=snapshot.collected_at,
    )
    restarted._core_publish_state()
    assert newer.agent_id in _listed(restarted)
    undone = restarted._core_dispatch("undo_clear", {"batch": reply["batch"]})
    assert undone["restored"] == reply["cleared"]
    assert set(_listed(restarted)) == {status.agent_id for status in (*snapshot.statuses, *snapshot.stale_statuses)}
    row = next(row for row in restarted._core_documents["state"]["sessions"] if row["id"] == newer.agent_id)
    assert row["mode"] == "working"
    assert row["updated_at"] == newer.updated_at.timestamp()
    assert restarted.last_snapshot.statuses[-1] is newer


@pytest.mark.parametrize("invalid", ["expired", "clock_backwards", "newer_generation", "unknown"])
def test_undo_clear_of_restored_batch_keeps_all_receipt_guards(cleared, monkeypatch, invalid) -> None:
    from dataclasses import replace

    from jrbar.clear_agents_store import save_clear_agents_state

    reply = cleared._core_dispatch("clear_completed", {"sessions": "all"})
    if invalid == "newer_generation":
        state = cleared.clear_agents_state
        save_clear_agents_state(cleared.clear_agents_path, replace(state, generation=state.generation + 1))
    restarted = _restore_clear_controller(cleared)
    state = restarted.clear_agents_state
    before = restarted.clear_agents_path.read_bytes()
    if invalid == "expired":
        monkeypatch.setattr(core_runtime.time, "time", lambda: state.latest_batch.undo_deadline_epoch + 1)
    elif invalid == "clock_backwards":
        monkeypatch.setattr(core_runtime.time, "time", lambda: state.latest_batch.committed_at_epoch - 1)
    batch = "synthetic-unknown" if invalid == "unknown" else reply["batch"]
    with pytest.raises(CommandError) as refused:
        restarted._core_dispatch("undo_clear", {"batch": batch})
    expected = "expired" if invalid == "expired" else "not_found" if invalid == "unknown" else "refused"
    assert refused.value.code == expected
    assert restarted.clear_agents_state is state
    assert restarted.clear_agents_path.read_bytes() == before
    assert _listed(restarted) == ["claude:session:live"]


def test_undo_clear_restore_failure_to_save_keeps_receipts_and_allows_retry(cleared, monkeypatch) -> None:
    from jrbar import clear_agents_store

    reply = cleared._core_dispatch("clear_completed", {"sessions": "all"})
    restarted = _restore_clear_controller(cleared)
    state = restarted.clear_agents_state
    before = restarted.clear_agents_path.read_bytes()

    def fail_save(*_args):
        raise OSError("synthetic save failure")

    with monkeypatch.context() as patch:
        patch.setattr(clear_agents_store, "save_clear_agents_state", fail_save)
        with pytest.raises(CommandError) as refused:
            restarted._core_dispatch("undo_clear", {"batch": reply["batch"]})
    assert refused.value.code == "refused"
    assert restarted.clear_agents_state is state
    assert restarted.clear_agents_path.read_bytes() == before
    assert _listed(restarted) == ["claude:session:live"]
    assert restarted._core_dispatch("undo_clear", {"batch": reply["batch"]})["restored"] == reply["cleared"]


def test_undo_clear_without_saved_batch_is_not_found(cleared) -> None:
    with pytest.raises(CommandError) as missing:
        cleared._core_dispatch("undo_clear", {})
    assert missing.value.code == "not_found"
    assert not cleared.clear_agents_path.exists()


def test_undo_clear_expires_after_its_window(cleared, monkeypatch: pytest.MonkeyPatch) -> None:
    controller = cleared
    reply = controller._core_dispatch("clear_completed", {"sessions": "all"})
    later = time.time() + 301.0
    monkeypatch.setattr(core_runtime.time, "time", lambda: later)
    with pytest.raises(CommandError) as expired:
        controller._core_dispatch("undo_clear", {"batch": reply["batch"]})
    assert expired.value.code == "expired"
    with pytest.raises(CommandError) as unknown:
        controller._core_dispatch("undo_clear", {"batch": "nope"})
    assert unknown.value.code == "not_found"


def test_dismiss_session_hides_a_live_row_until_it_speaks__and_2_more(cleared) -> None:
    # --- scenario: dismiss_session_hides_a_live_row_until_it_speaks
    """The row leaves ``state.sessions`` now and returns the moment the
    session's ``updated_at`` moves past the acknowledgement receipt."""
    from dataclasses import replace
    from datetime import datetime, timezone

    controller = cleared
    assert "claude:session:live" in _listed(controller)

    reply = controller._core_dispatch("dismiss_session", {"session": "claude:session:live"})

    assert reply == {"session": "claude:session:live", "dismissed": True}
    assert "claude:session:live" not in _listed(controller)
    # The receipt persists: a restarted daemon keeps the row hidden.
    assert controller.clear_agents_path.exists()

    live = controller.last_snapshot.statuses[0]
    controller.last_snapshot.statuses = (
        replace(live, updated_at=datetime.now(timezone.utc)),
    )
    controller._core_publish_state()
    assert "claude:session:live" in _listed(controller)

    # --- scenario: dismiss_session_refuses_asks_remote_and_unknown_rows
    from datetime import datetime, timedelta, timezone

    from jrbar.capacity_types import SourceKey
    from jrbar.models import AgentMode, AgentStatus
    from jrbar.provider_facts import WorkIdentifier, WorkKey

    controller = cleared
    with pytest.raises(CommandError) as missing:
        controller._core_dispatch("dismiss_session", {"session": "nope"})
    assert missing.value.code == "not_found"

    # A row pinned by an open ask stays non-dismissible.
    live = controller.last_snapshot.statuses[0]
    controller._core_ask_statuses = lambda: [live]
    with pytest.raises(CommandError) as pinned:
        controller._core_dispatch("dismiss_session", {"session": "claude:session:live"})
    assert pinned.value.code == "refused"
    del controller._core_ask_statuses

    # A mirrored remote row is the peer's to manage.
    source = SourceKey("claude", "hooks", "local", "agent_events")
    remote = AgentStatus(
        provider="claude",
        agent_id="remote:studio-mac:claude:session:1",
        display_name="remote row",
        mode=AgentMode.WORKING,
        updated_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        event_name="PreToolUse",
        work_key=WorkKey(source, WorkIdentifier("remote.work")),
    )
    controller.last_snapshot.stale_statuses = (*controller.last_snapshot.stale_statuses, remote)
    with pytest.raises(CommandError) as refused:
        controller._core_dispatch("dismiss_session", {"session": remote.agent_id})
    assert refused.value.code == "refused"

    # --- scenario: dismiss_session_rejects_a_row_without_exact_identity
    """A status whose work_key is not a real ``WorkKey`` cannot carry a
    receipt -- the command refuses instead of guessing."""
    from dataclasses import replace

    controller = cleared
    live = controller.last_snapshot.statuses[0]
    controller.last_snapshot.statuses = (replace(live, work_key=None),)
    with pytest.raises(CommandError) as refused:
        controller._core_dispatch("dismiss_session", {"session": "claude:session:live"})
    assert refused.value.code == "refused"



def test_history_rows_take_the_name_the_panel_shows_now(headless) -> None:
    """A History row is named from the last published roster, where the
    provider's own title lives; a session the roster no longer lists keeps
    the label it was recorded with, and nothing off-main asks for extras."""
    controller = headless
    controller.applicationDidFinishLaunching_(None)

    def entry(subject: str, label: str, detail: str | None, at: float) -> SimpleNamespace:
        return SimpleNamespace(
            occurred_at_epoch=at, kind=SimpleNamespace(value="completed"), provider="claude",
            subject_id=subject, label=label, detail=detail, duration_seconds=None,
        )

    now = time.time()
    ledger = SimpleNamespace(
        last_seen_epoch=now - 3600,
        entries=[
            entry("claude:session:known", "claude session 1f2e3d4c", "Fix the login flow", now - 60),
            entry("claude:session:gone", "Old prompt words", "JR-Bar", now - 30),
            entry("claude:session:same", "Refactor serve", None, now - 10),
        ],
    )
    controller.ensure_activity_ledger = lambda: ledger
    controller._core_extras_for = MagicMock(side_effect=AssertionError("extras read off-main"))
    with controller._core_lock:
        controller._core_documents["state"] = {
            "sessions": [
                {"id": "claude:session:known", "label": "Fix the login flow"},
                {"id": "claude:session:same", "label": "Refactor serve"},
                {"id": "claude:session:blank", "label": "  "},
                "not a row",
            ]
        }
    rows = {row["session"]: row for row in controller._core_dispatch("list_history", {})["rows"]}
    # The roster's title replaces the recorded guess, and the detail that
    # repeated it goes.
    assert rows["claude:session:known"]["label"] == "Fix the login flow"
    assert rows["claude:session:known"]["detail"] is None
    # A session the roster no longer lists keeps what was recorded.
    assert (rows["claude:session:gone"]["label"], rows["claude:session:gone"]["detail"]) == ("Old prompt words", "JR-Bar")
    assert rows["claude:session:same"]["label"] == "Refactor serve"
    controller._core_extras_for.assert_not_called()


def test_mark_history_seen_advances_the_watermark(headless) -> None:
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    before = controller._core_dispatch("list_history", {})
    assert before["rows"] == [] and before["last_seen"] is not None

    reply = controller._core_dispatch("mark_history_seen", {})

    assert reply["last_seen"] >= before["last_seen"]
    after = controller._core_dispatch("list_history", {})
    assert after["last_seen"] == reply["last_seen"]


def test_mark_history_seen_stamps_the_look_when_it_arrived(headless) -> None:
    """The mark waits on the slow lane behind a scan; the core server
    stamps when it arrived, and that is the look the watermark records."""
    from jrbar.core_server import SLOW_LANE_RECEIVED_AT

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    controller.mark_activity_seen_now(1_000.0)
    arrived = time.time() - 90.0

    reply = controller._core_dispatch("mark_history_seen", {SLOW_LANE_RECEIVED_AT: arrived})
    assert reply["last_seen"] == arrived

    # A stamp from the future, or one that is not a number, is not trusted:
    # the look is stamped now instead, so the watermark still moves.
    previous = reply["last_seen"]
    for bogus in (time.time() + 3_600.0, float("nan"), "soon", True):
        reply = controller._core_dispatch("mark_history_seen", {SLOW_LANE_RECEIVED_AT: bogus})
        assert previous < reply["last_seen"] <= time.time()
        previous = reply["last_seen"]


def test_serve_token_answers_the_loopback_bearer(headless, monkeypatch: pytest.MonkeyPatch) -> None:
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    monkeypatch.setenv("JRBAR_SERVE_ACCESS_TOKEN", "fixture-child-environment")
    reply = controller._core_dispatch("serve_token", {})
    assert reply["token"] is None
    controller._core_serve_access_token = "test-token-123"
    reply = controller._core_dispatch("serve_token", {})
    assert reply["token"] == "test-token-123"
    # The token never lands in a published document -- it is socket-only.
    import json

    with controller._core_lock:
        state = controller._core_documents.get("state") or {}
    assert "test-token-123" not in json.dumps(state)


def _scene_pack_payload(pack_id: str = "nightlab", *, version: int = 2) -> dict:
    scene_keys = {
        "brightness": 0.2,
        "device_selection": "active",
        "display_admission": "none",
        "label": "Night",
        "motion": "static",
        "notifications": "none",
        "scene": "night",
        "surface_role": "ambient",
    }
    payload = {
        "id": pack_id,
        "name": "Night Lab",
        "version": version,
        "safety": {"data_only": True, "network": False},
        "accessibility": {
            "reduced_motion": True,
            "high_contrast": True,
            "non_color_cues": True,
        },
        "scenes": [scene_keys],
    }
    if version == 1:
        # The v1 wire shape: ``policies`` keyed by ``id``, version implicit.
        entry = dict(scene_keys)
        entry["id"] = entry.pop("scene")
        payload = {
            "id": pack_id,
            "name": "Night Lab",
            "policies": [entry],
        }
    return payload


@pytest.fixture()
def scene_store(headless, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from jrbar import scene_pack_store

    monkeypatch.setattr(
        scene_pack_store,
        "default_scene_pack_store_path",
        lambda home=None: tmp_path / "scene-packs",
    )
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    return controller


def test_scene_packs_list_import_preview_and_conflict__and_1_more(scene_store, tmp_path: Path) -> None:
    # --- scenario: scene_packs_list_import_preview_and_conflict
    import json as _json

    controller = scene_store
    assert controller._core_dispatch("list_scene_packs", {}) == {"packs": []}
    with pytest.raises(CommandError) as unknown:
        controller._core_dispatch("preview_scene_pack", {"pack_id": "nightlab"})
    assert unknown.value.code == "not_found"

    source = tmp_path / "nightlab.json"
    source.write_text(_json.dumps(_scene_pack_payload()), encoding="utf-8")
    imported = controller._core_dispatch("import_scene_pack", {"path": str(source)})
    assert imported["pack_id"] == "nightlab" and imported["installed"] is True
    assert imported["scenes"] == ["night"] and imported["migrated"] is False

    packs = controller._core_dispatch("list_scene_packs", {})["packs"]
    assert packs == [{"id": "nightlab", "name": "Night Lab", "scenes": ["night"], "installed": True}]

    preview = controller._core_dispatch(
        "preview_scene_pack", {"pack_id": "nightlab", "led_count": 4}
    )
    assert preview["pack_id"] == "nightlab" and preview["led_count"] == 4
    # A static, dimmed scene compiles to a real (safe) program.
    assert preview["program"] and "#" in preview["program"]

    with pytest.raises(CommandError) as conflict:
        controller._core_dispatch("import_scene_pack", {"path": str(source)})
    assert conflict.value.code == "conflict"
    # Identical bytes are "already current", not a second write; a changed
    # pack under `update: true` replaces it.
    with pytest.raises(CommandError) as same:
        controller._core_dispatch(
            "import_scene_pack", {"path": str(source), "update": True}
        )
    assert same.value.code == "refused"
    changed = _scene_pack_payload()
    changed["scenes"][0]["brightness"] = 0.35
    source.write_text(_json.dumps(changed), encoding="utf-8")
    updated = controller._core_dispatch(
        "import_scene_pack", {"path": str(source), "update": True}
    )
    assert updated["pack_id"] == "nightlab" and updated["status"] == "updated"

    with pytest.raises(CommandError) as bad:
        controller._core_dispatch("import_scene_pack", {"path": str(tmp_path / "missing.json")})
    assert bad.value.code == "invalid_pack"
    with pytest.raises(CommandError) as invalid:
        bad_pack = tmp_path / "bad.json"
        bad_pack.write_text('{"id": "x"}', encoding="utf-8")
        controller._core_dispatch("import_scene_pack", {"path": str(bad_pack)})
    assert invalid.value.code == "invalid_pack"

    # --- scenario: import_scene_pack_reports_a_migrated_v1_pack
    import json as _json

    source = tmp_path / "legacy.json"
    source.write_text(_json.dumps(_scene_pack_payload("legacy-pack", version=1)), encoding="utf-8")
    reply = scene_store._core_dispatch("import_scene_pack", {"path": str(source)})
    assert reply["pack_id"] == "legacy-pack" and reply["migrated"] is True



def _dead_process_row(cleared, monkeypatch: pytest.MonkeyPatch, end_reason: str | None) -> dict:
    """The `devin:session:troubled` row (mode completed, last event `Stop`)
    with its process gone and the registry closing the record for
    ``end_reason``."""

    from jrbar import process_registry

    monkeypatch.setattr(
        process_registry,
        "load_record",
        lambda provider, session_id: SimpleNamespace(
            pid=999_999,
            cwd="/tmp/x",
            ended_at_epoch=None if end_reason is None else 1000.0,
            end_reason=end_reason,
        ),
    )
    monkeypatch.setattr(process_registry, "pid_exists", lambda pid: False)
    controller = cleared
    controller._core_extras.clear()
    controller._core_publish_state()
    with controller._core_lock:
        rows = {row["id"]: row for row in controller._core_documents["state"]["sessions"]}
    return rows["devin:session:troubled"]


def test_a_finished_one_shot_run_reads_done_though_its_process_is_gone__and_2_more(cleared, monkeypatch: pytest.MonkeyPatch) -> None:
    # --- scenario: a_finished_one_shot_run_reads_done_though_its_process_is_gone
    """A one-shot CLI run sends a real end event and then exits -- that is
    its whole normal life. The registry closed the record with
    `end_reason="hook"`, which is the provider's own `SessionEnd`, so the
    row keeps the green check."""

    done = _dead_process_row(cleared, monkeypatch, "hook")
    assert done["lifecycle"] == "completed" and done["mode"] == "completed"
    assert done["pid"] is None

    # --- scenario: a_swept_record_is_re_read_until_the_provider_end_can_land
    monkeypatch.undo()
    """A one-shot CLI can exit before its own `SessionEnd` reaches the
    daemon, so the liveness sweep sometimes closes the record first and the
    provider's event upgrades it a moment later. Caching "the sweep ended
    this" for the full extras TTL left a finished run reading `ended` for
    half a minute before flipping to Done."""

    from datetime import datetime, timezone

    from jrbar import process_registry

    reason = ["process_exited"]
    reads: list[str] = []

    def load_record(provider, session_id):
        reads.append(session_id)
        return SimpleNamespace(pid=999_999, cwd="/tmp/x", ended_at_epoch=time.time(), end_reason=reason[0])

    monkeypatch.setattr(process_registry, "load_record", load_record)
    monkeypatch.setattr(process_registry, "pid_exists", lambda pid: False)
    controller = cleared
    controller._core_extras.clear()

    def status(event_name: str, seconds_ago: float):
        return SimpleNamespace(
            agent_id="codex:session:just-finished",
            provider="codex",
            session_id="just-finished",
            event_name=event_name,
            origin=None,
            updated_at=datetime.fromtimestamp(time.time() - seconds_ago, timezone.utc),
        )

    fresh = status("SessionEnd", 1.0)
    assert controller._core_extras_for(fresh).provider_ended is False
    before = len(reads)
    # The provider's own SessionEnd lands a moment later: the next lookup
    # sees it, without waiting for the cache to expire.
    reason[0] = "hook"
    assert controller._core_extras_for(fresh).provider_ended is True
    assert len(reads) > before, "the swept record was re-read rather than trusted from cache"

    # Settled: a record the sweep closed and nobody upgraded stops costing a
    # read once its session has been quiet for a minute.
    controller._core_extras.clear()
    reason[0] = "process_exited"
    old = status("SessionEnd", core_runtime.UNSETTLED_EXTRAS_SECONDS + 5)
    assert controller._core_extras_for(old).provider_ended is False
    settled = len(reads)
    controller._core_extras_for(old)
    assert len(reads) == settled
    # So does a live-looking session: only a terminal event is worth waiting on.
    controller._core_extras.clear()
    working = status("PostToolUse", 1.0)
    controller._core_extras_for(working)
    quiet = len(reads)
    controller._core_extras_for(working)
    assert len(reads) == quiet

    # --- scenario: a_process_killed_without_an_end_event_reads_ended_not_done
    monkeypatch.undo()
    """The liveness sweep closed this record (`process_exited`) and wrote the
    synthetic `SessionEnd` itself. Nobody claimed success, so nobody gets
    the check."""

    ended = _dead_process_row(cleared, monkeypatch, "process_exited")
    assert ended["lifecycle"] == "ended" and ended["mode"] == "ended_unconfirmed"
    assert ended["stale"] is True and ended["pid"] is None



def test_shared_host_process_record_cannot_vouch_for_a_session(
    cleared, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Devin's hooks run inside a shared host (``devin acp``) that outlives
    any session, so a live pid on the record is the host's, not the
    session's. Reading it as liveness pinned a finished session on
    "Working" for as long as the host stayed up. Only the record's own
    end is session-level truth; liveness stays with the silence timer."""

    from jrbar import process_registry

    monkeypatch.setattr(
        process_registry,
        "load_record",
        lambda provider, session_id: SimpleNamespace(
            pid=424_242, cwd="/tmp/x", ended_at_epoch=None, end_reason=None
        ),
    )
    monkeypatch.setattr(process_registry, "pid_exists", lambda pid: True)

    devin = SimpleNamespace(
        agent_id="devin:session:cubic",
        provider="devin",
        session_id="cubic",
        event_name="PreToolUse",
        origin=None,
        updated_at=None,
    )
    extras = cleared._core_extras_for(devin)
    assert extras.process_alive is None
    assert extras.provider_ended is None
    assert extras.pid is None
    assert extras.cwd == "/tmp/x"

    # A non-shared provider's record still answers the same way it did.
    codex = SimpleNamespace(
        agent_id="codex:session:cubic",
        provider="codex",
        session_id="cubic",
        event_name="PreToolUse",
        origin=None,
        updated_at=None,
    )
    codex_extras = cleared._core_extras_for(codex)
    assert codex_extras.process_alive is True
    assert codex_extras.pid == 424_242


_SPAWN_EVENTS = frozenset({"subprocess.Popen", "os.posix_spawn", "os.fork", "os.forkpty", "os.system", "os.exec"})
_MAIN_THREAD_SPAWNS: list[str] = []
_SPAWN_WATCH = [False]


def _note_main_thread_spawn(event: str, _args) -> None:
    if _SPAWN_WATCH[0] and event in _SPAWN_EVENTS and threading.current_thread() is threading.main_thread():
        _MAIN_THREAD_SPAWNS.append(event)


sys.addaudithook(_note_main_thread_spawn)


def test_a_state_build_never_forks_ps_on_the_run_loop__and_1_more(cleared, monkeypatch: pytest.MonkeyPatch) -> None:
    # --- scenario: a_state_build_never_forks_ps_on_the_run_loop
    """Under load one ``ps`` took seconds, and every Settings toggle waited
    behind the run loop while it did. A live session's terminal and tty
    come from the last process table; a row that table has not seen asks
    the table worker for a newer one and the build carries on."""
    from jrbar import process_registry

    me = os.getpid()
    monkeypatch.setattr(
        process_registry,
        "load_record",
        lambda provider, session_id: SimpleNamespace(
            pid=me, cwd="/tmp/x", started_at_epoch=None, ended_at_epoch=None, end_reason=None
        ),
    )
    monkeypatch.setattr(process_registry, "pid_exists", lambda pid: True)
    stale_table = {me: process_registry.ProcessEntry(me, 1, None, "/usr/bin/node", "/dev/ttys001")}
    monkeypatch.setattr(process_registry, "_table_cache", (time.monotonic() - 1, stale_table))
    controller = cleared
    asked: list[bool] = []
    controller._core_process_table = SimpleNamespace(request=lambda: asked.append(True) or True)
    controller._core_extras.clear()
    _MAIN_THREAD_SPAWNS.clear()
    _SPAWN_WATCH[0] = True
    try:
        document = controller._core_build_state()
    finally:
        _SPAWN_WATCH[0] = False
    assert _MAIN_THREAD_SPAWNS == []
    assert asked, "the table worker was asked for the table the row needs"
    live = {row["id"]: row for row in document["sessions"]}["claude:session:live"]
    assert live["pid"] == me and live["terminal"] is None
    assert "claude:session:live" in controller._core_extras_awaiting_table

    # --- scenario: the_workers_table_fills_the_row_in
    """When the worker's read lands, the rows that were waiting are looked
    up again and published, with the tty from the same table row."""
    table = {
        me: process_registry.ProcessEntry(me, 4242, None, "/opt/homebrew/bin/node", "/dev/ttys042"),
        4242: process_registry.ProcessEntry(4242, 1, None, "/Applications/Ghostty.app/Contents/MacOS/ghostty"),
    }
    monkeypatch.setattr(process_registry, "_table_cache", (time.monotonic(), table))
    published = len(controller._core.published)
    _SPAWN_WATCH[0] = True
    try:
        controller.coreProcessTableRefreshed_(None)
    finally:
        _SPAWN_WATCH[0] = False
    assert _MAIN_THREAD_SPAWNS == []
    assert len(controller._core.published) == published + 1
    state = [document for kind, document in controller._core.published if kind == "state"][-1]
    live = {row["id"]: row for row in state["sessions"]}["claude:session:live"]
    assert live["terminal"] == {"app": "Ghostty", "bundle_id": "com.mitchellh.ghostty", "tty": "/dev/ttys042"}
    assert not controller._core_extras_awaiting_table


def test_set_setting_replies_before_its_save_and_its_refresh__and_2_more(headless, monkeypatch: pytest.MonkeyPatch) -> None:
    # --- scenario: set_setting_replies_before_its_save_and_its_refresh
    """A toggle used to write a temp file, fsync twice and run a whole
    refresh (which could wait on ``ps``) before it answered. Now the
    settings document goes out, the save is queued and the refresh runs
    after the reply."""
    from jrbar import daemon_controller as legacy

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    saved: list[int] = []
    monkeypatch.setattr(legacy, "save_settings", lambda settings: saved.append(settings.alert_burst))
    scheduled: list[str] = []
    controller.schedule_event_refresh = lambda: scheduled.append("refresh")
    controller.refresh_.reset_mock()
    published = len(controller._core.published)
    reply = controller._core_dispatch("set_setting", {"path": "alert_burst", "value": 2})
    assert reply["value"] == 2
    controller.refresh_.assert_not_called()
    assert scheduled == ["refresh"]
    assert saved == []
    assert controller._persistence_writer.snapshot().pending_count == 1
    settings_frames = [doc for kind, doc in controller._core.published[published:] if kind == "settings"]
    assert settings_frames and settings_frames[-1]["document"]["alert_burst"] == 2

    # --- scenario: a_burst_of_toggles_writes_once_with_the_last_value
    for value in (3, 4, 5):
        controller._core_dispatch("set_setting", {"path": "alert_burst", "value": value})
    assert controller._persistence_writer.snapshot().pending_count == 1
    assert controller._core_flush_settings() is True
    assert saved == [5]
    assert controller._core_flush_settings() is True
    assert saved == [5], "nothing new to write"

    # --- scenario: an_unsaved_toggle_is_written_at_quit
    import dataclasses

    controller.settings = dataclasses.replace(controller.settings, alert_burst=7)
    controller._core_settings_dirty = True
    controller._core_quit_flush()
    assert saved[-1] == 7 and not controller._core_settings_dirty



def test_failed_settings_save_retries_the_latest_change_and_flushes_at_quit(headless, monkeypatch) -> None:
    from jrbar import daemon_controller as legacy

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    attempts = []
    saved = []

    def save(settings):
        attempts.append(settings.alert_burst)
        if len(attempts) in {1, 3}:
            raise OSError("synthetic temporary save failure")
        saved.append(settings.alert_burst)

    monkeypatch.setattr(legacy, "save_settings", save)
    controller._core_dispatch("set_setting", {"path": "alert_burst", "value": 3})
    assert controller._core_flush_settings() is False
    assert controller._core_settings_dirty
    assert saved == []

    controller._core_dispatch("set_setting", {"path": "alert_burst", "value": 4})
    assert controller._core_flush_settings() is True
    assert not controller._core_settings_dirty
    assert saved == [4]

    controller._core_dispatch("set_setting", {"path": "alert_burst", "value": 5})
    assert controller._core_flush_settings() is False
    assert controller._core_settings_dirty
    controller._core_quit_flush()
    assert not controller._core_settings_dirty
    assert saved == [4, 5]
    assert attempts == [3, 4, 5, 5]


def test_the_run_loop_watchdog_starts_with_the_daemon_and_sees_the_command(headless) -> None:
    """A stall is named with the command the run loop was running; the
    watchdog only arms while a serial callback runs."""
    from jrbar.run_loop_watchdog import RunLoopWatchdog

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    watchdog = controller._core_watchdog
    assert isinstance(watchdog, RunLoopWatchdog)
    seen: list[str | None] = []
    controller._core_after_settings_change = lambda touched: seen.append(controller._core_command_in_flight)
    box = core_runtime.CoreCommandBox("set_setting", {"path": "alert_burst", "value": 4})
    controller.runCoreCommand_(box)
    assert seen and seen[0] == "set_setting"
    assert controller._core_command_in_flight is None
    loop = core_runtime._application()
    assert loop.watchdog is watchdog
    assert watchdog.next_wait_seconds() is None
    controller._core_stop_server()
    assert controller._core_watchdog is None
    assert loop.watchdog is None


def test_core_shutdown_closes_history_watch_before_teardown(headless, tmp_path) -> None:
    from jrbar.core_usage_history import UsageHistoryService
    from jrbar.history_warm_schedule import HistoryWarmSchedule

    stopped = []
    callbacks = []
    service = UsageHistoryService(lambda provider, days: [])

    def watch_factory(paths, callback):
        callbacks.append(callback)

        def close():
            assert service.stopping.is_set()
            callback(None)
            stopped.append(tuple(paths))

        return SimpleNamespace(close=close)

    schedule = HistoryWarmSchedule(watch_factory=watch_factory)
    roots = {"claude": (tmp_path,)}
    warms = []

    def warm(providers, *, force):
        warms.append(providers)
        return providers

    schedule.tick(roots, warm=warm)
    headless._core_usage_history_service = service
    headless._core_usage_warm_schedule = schedule
    headless._core_stop_server()

    assert stopped == [(tmp_path.resolve(),)]
    assert headless._core_usage_warm_schedule is None
    callbacks[0](None)
    schedule.tick(roots, warm=warm)
    assert warms == [("claude",)]
    assert len(callbacks) == 1


def test_the_panel_rows_are_checked_at_each_full_rebuild_of_the_roster(headless) -> None:
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    counts = controller._core_projection_memo.check_counts
    before = counts()["checks"]
    controller.monitor.snapshot(check=True)
    for _ in range(3):
        controller._core_build_state()
    assert counts()["checks"] == before + 1
    controller.monitor.snapshot(check=False)
    controller._core_build_state()
    controller.monitor.snapshot(check=True)
    controller._core_build_state()
    checks = controller._core_performance_document()["panel_checks"]
    assert (checks["checks"], checks["differed"]) == (before + 2, 0)


def test_the_daemon_doctor_has_no_alcove_line(headless) -> None:
    """Alcove following and its Screen Recording permission are the app's, so
    the daemon's doctor does not list a line for them."""
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    document = controller._core_doctor_document()
    checks = {check["name"]: check["detail"] for check in document["checks"]}
    assert document["performance"]["roster_checks"]["differed"] == 0
    assert "alcove_follow_state" not in checks
    assert "long individual callbacks" in checks["run loop watchdog"]


def test_every_hid_probe_runs_on_the_same_thread(headless, monkeypatch: pytest.MonkeyPatch) -> None:
    """hidapi's IOHIDManager keeps the run loop of whichever thread first
    touched it. A fresh thread per probe leaves it holding a run loop that
    went with its thread, and the next enumeration -- or a device arriving
    during one -- dies on a pointer-authentication trap inside
    CoreFoundation. That is not an exception anything can catch: it takes
    the daemon down, and the supervisor restarts it into the same crash
    ten seconds later.
    """
    monkeypatch.setattr(threading, "Thread", REAL_THREAD)
    threads: list[int] = []

    def fake_probe() -> list:
        threads.append(threading.get_ident())
        return []

    monkeypatch.setattr(core_runtime, "deck_probe", fake_probe)
    controller = headless
    for _ in range(3):
        controller._core_deck_probe_now(wait=True)
    assert len(threads) == 3
    assert len(set(threads)) == 1, "each probe enumerated on a different thread"
    assert threads[0] != threading.get_ident()


def _live_ask_state():
    """One canonical work holding one live ask, reduced through the real
    reducer so the generation and request phase are honest."""
    from jrbar.capacity_types import SourceKey
    from jrbar.operator_state import (
        BootIdentifier,
        ClockSample,
        empty_operator_state,
        reduce_operator_state,
    )
    from jrbar.provider_facts import (
        EventToken,
        NextActor,
        ObservationAuthority,
        ProviderFactBatch,
        ProviderRequestFact,
        ProviderRequestState,
        ProviderWatermark,
        ProviderWorkFact,
        RequestIdentifier,
        RequestKey,
        RequestKind,
        SourceFreshness,
        SourceHealth,
        WatermarkBasis,
        WorkIdentifier,
        WorkKey,
        WorkLifecycle,
    )

    source = SourceKey("codex", "hooks", "local:01", "live_agent_events")
    work_key = WorkKey(source, WorkIdentifier("work:01"))
    request_key = RequestKey(work_key, RequestIdentifier("request:01"))
    watermark = ProviderWatermark(
        source, WatermarkBasis.PROVIDER_EVENT_ID, 1_800_000_000.0,
        EventToken("event:001"), None, 10,
    )
    batch = ProviderFactBatch(
        source_key=source,
        observation_authority=ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        source_health=SourceHealth.HEALTHY,
        source_freshness=SourceFreshness.FRESH,
        observed_at_epoch=1_800_000_000.0,
        watermark=watermark,
        work_facts=(
            ProviderWorkFact(
                key=work_key, lifecycle=WorkLifecycle.WAITING,
                watermark=watermark, safe_label="Codex work:01",
                parent_key=None, next_actor=NextActor.USER,
            ),
        ),
        request_facts=(
            ProviderRequestFact(
                key=request_key, state=ProviderRequestState.LIVE,
                request_kind=RequestKind.PERMISSION,
                next_actor=NextActor.USER, watermark=watermark,
            ),
        ),
        diagnostics=(),
    )
    state = reduce_operator_state(
        empty_operator_state(),
        batch,
        clock=ClockSample(1_800_000_000.0, 100.0, BootIdentifier("boot:01")),
    ).state
    return state, work_key, request_key


def _answerable_status(work_key, request_key):
    from jrbar.models import AgentMode, AgentStatus

    return AgentStatus(
        provider="codex",
        agent_id="codex:session:work:01",
        display_name="Codex work:01",
        mode=AgentMode.WAITING_FOR_INPUT,
        updated_at=None,
        event_name="PermissionRequest",
        session_id="work:01",
        work_key=work_key,
        request_key=request_key,
    )


def _wire_answer_capture(controller, status, state, *, delivered=True):
    """Point the command at a captured browser-answer dispatch.

    The real surface is armed and completed exactly the way its worker
    would: ``perform_browser_answer`` is the seam between the command and
    the fenced delivery, so the command's own contract -- argument
    validation, action selection, outcome reporting -- is what is under
    test here."""
    from jrbar.answer_local import AnswerDeliveryOutcome

    controller.last_snapshot = SimpleNamespace(
        statuses=(status,), stale_statuses=()
    )
    controller.current_operator_state = state
    captured = []

    def fake_answer(command, operator_state, statuses):
        captured.append(command)
        surface = controller.local_answer_surface
        surface.last_outcome = AnswerDeliveryOutcome(
            delivered=delivered,
            code="sent" if delivered else "stale_ask",
            message="ok" if delivered else "ask resolved while sending",
            plan=None,
        )
        surface.completed.set()
        return True

    controller.answer_controller.perform_browser_answer = fake_answer
    return captured


def test_answer_ask_sends_a_typed_reply_through_the_reply_action__and_1_more(headless) -> None:
    # --- scenario: answer_ask_sends_a_typed_reply_through_the_reply_action
    from jrbar.answer_in_place import AnswerActionKind

    controller = headless
    state, work_key, request_key = _live_ask_state()
    status = _answerable_status(work_key, request_key)
    captured = _wire_answer_capture(controller, status, state)

    reply = controller._core_dispatch(
        "answer_ask",
        {
            "session": status.agent_id,
            "decision": "approve",
            "reply_text": "  yes,   proceed  ",
        },
    )

    assert reply["answered"] is True
    assert reply["decision"] == "reply"
    assert reply["delivered"] is True
    assert len(captured) == 1
    command = captured[0]
    assert command.action is AnswerActionKind.REPLY
    # The handler normalizes to one bounded single line before the surface
    # ever sees it.
    assert command.reply_text == "yes, proceed"

    # --- scenario: answer_ask_without_reply_text_still_sends_the_decision
    from jrbar.answer_in_place import AnswerActionKind

    controller = headless
    state, work_key, request_key = _live_ask_state()
    status = _answerable_status(work_key, request_key)
    captured = _wire_answer_capture(controller, status, state)

    reply = controller._core_dispatch(
        "answer_ask", {"session": status.agent_id, "decision": "deny"}
    )

    assert reply["decision"] == "deny"
    assert captured[0].action is AnswerActionKind.DENY
    assert captured[0].reply_text is None



@pytest.mark.parametrize(
    "reply_text",
    (123, "", "   ", "\x00not-printable"),
)
def test_answer_ask_refuses_malformed_reply_text(headless, reply_text) -> None:
    controller = headless
    state, work_key, request_key = _live_ask_state()
    status = _answerable_status(work_key, request_key)
    _wire_answer_capture(controller, status, state)

    with pytest.raises(CommandError) as error:
        controller._core_dispatch(
            "answer_ask",
            {"session": status.agent_id, "reply_text": reply_text},
        )
    assert error.value.code == "invalid_args"


def test_answer_ask_reports_the_surface_refusal__and_1_more(headless) -> None:
    # --- scenario: answer_ask_reports_the_surface_refusal
    controller = headless
    state, work_key, request_key = _live_ask_state()
    status = _answerable_status(work_key, request_key)
    _wire_answer_capture(controller, status, state, delivered=False)

    with pytest.raises(CommandError) as error:
        controller._core_dispatch(
            "answer_ask",
            {"session": status.agent_id, "reply_text": "yes"},
        )
    assert error.value.code == "stale_ask"

    # --- scenario: answer_ask_reply_without_a_live_ask_is_not_found
    controller = headless
    state, work_key, request_key = _live_ask_state()
    status = _answerable_status(work_key, request_key)
    controller.last_snapshot = SimpleNamespace(
        statuses=(status,), stale_statuses=()
    )
    controller.current_operator_state = state.__class__(
        schema_version=state.schema_version,
        generation=state.generation,
        works=state.works,
        requests=(),
        source_watermarks=state.source_watermarks,
        timing_uncertain_sources=state.timing_uncertain_sources,
        clock_continuity=state.clock_continuity,
        last_clock=state.last_clock,
    )

    with pytest.raises(CommandError) as error:
        controller._core_dispatch(
            "answer_ask",
            {"session": status.agent_id, "reply_text": "yes"},
        )
    assert error.value.code == "not_found"



def test_list_commands_reports_the_journal(headless) -> None:
    # The durable command ledger: a fresh journal is empty, and the
    # command answers with the shape a UI reads — counts plus the ids
    # whose outcome a restart cannot confirm.
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    reply = controller._core_dispatch("list_commands", {})
    assert reply["counts"] == {"completed": 0, "failed": 0, "pending": 0}
    assert reply["outcome_unknown"] == []
    assert reply["commands"] == []


def test_usage_graph_command_routes_and_validates(headless, monkeypatch) -> None:
    """``usage_graph`` is the Overview Usage pane's scan: it must run off
    the main thread, reach ``usage_graph_document`` with per-request
    overrides, and map a rejected pick to ``invalid_args`` — never a
    silently substituted range."""
    from jrbar import usage_graph_worker

    monkeypatch.setenv("JRBAR_USAGE_INDEX_IN_PROCESS", "1")
    controller = headless
    controller.applicationDidFinishLaunching_(None)

    seen = {}

    def document(settings, *, days=None, metric=None, provider_ids=None, t3_policy=None, native_reuse=None, indexed_only=False):
        assert indexed_only is True
        assert native_reuse is controller._core_native_graph_reuse
        seen.update(days=days, metric=metric, provider_ids=provider_ids)
        return {"graph": {"days": 30, "metric": "tokens", "series": []},
                "summary": "Last 30 days: nothing"}

    monkeypatch.setattr(usage_graph_worker, "usage_graph_document", document)

    reply = controller._core_dispatch(
        "usage_graph",
        {"days": 30, "metric": "tokens", "providers": ["claude", "codex"]},
    )

    assert reply["graph"]["days"] == 30
    assert reply["summary"].startswith("Last 30 days")
    # The wire value rides through verbatim — the document owns the
    # type check, so a wrong-typed pick is `invalid_args` too, never a
    # silent substitution.
    assert seen == {
        "days": 30,
        "metric": "tokens",
        "provider_ids": ["claude", "codex"],
    }

    def rejected(settings, **kwargs):
        raise ValueError("days is one of 7, 30, 90, 365")

    monkeypatch.setattr(usage_graph_worker, "usage_graph_document", rejected)
    with pytest.raises(CommandError) as invalid:
        controller._core_dispatch("usage_graph", {"days": 14})
    assert invalid.value.code == "invalid_args"


def test_graph_uses_the_shared_token_index_and_stops_it_at_quit(headless, monkeypatch, tmp_path):
    from collections import OrderedDict

    from jrbar import token_history_index, usage_graph_worker
    monkeypatch.setenv("JRBAR_USAGE_INDEX_IN_PROCESS", "1")
    monkeypatch.setattr(token_history_index, "_INDEXES", OrderedDict())
    monkeypatch.setattr(token_history_index, "_ENABLED", True)
    owners = []
    def document(_settings, **kwargs):
        assert "native_reuse" not in kwargs
        assert kwargs["indexed_only"] is True
        owners.append(token_history_index.shared_index(tmp_path / "token-history.sqlite3"))
        return {"graph": {}, "summary": ""}
    monkeypatch.setattr(usage_graph_worker, "usage_graph_document", document)
    headless.applicationDidFinishLaunching_(None)
    core_runtime._cmd_usage_graph(headless, {})
    core_runtime._cmd_usage_graph(headless, {})
    other = SimpleNamespace(settings=headless.settings)
    core_runtime._cmd_usage_graph(other, {})
    assert owners[0] is owners[1] is owners[2]
    headless._core_lights_off = lambda: []
    headless._core_quit_flush()
    assert owners[0].stopping.is_set()
    assert not owners[0].views


def test_confetti_journals_one_burst_in_the_sessions_colours(headless, monkeypatch) -> None:
    """``confetti`` states the fact as an event the app's toy judges; a
    loop in someone's hook coalesces instead of flooding the journal."""
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    server = controller._core
    status = SimpleNamespace(agent_id="codex:session:run", provider="codex", session_id="run",
                             display_name="sidepulse-core")
    controller.last_snapshot = SimpleNamespace(statuses=(status,), stale_statuses=())
    clock = iter((1_000.0, 1_001.0, 1_010.0))
    monkeypatch.setattr(core_runtime.time, "monotonic", lambda: next(clock))
    server.published.clear()

    reply = controller._core_dispatch("confetti", {"session": "run", "reason": "tests passed"})

    assert reply["sent"] is True and reply["coalesced"] is False
    assert reply["session"] == "codex:session:run" and reply["provider"] == "codex"
    assert server.published == [("event", {
        "kind": "confetti", "session": "codex:session:run", "provider": "codex",
        "label": "sidepulse-core", "detail": "tests passed",
    })]

    again = controller._core_dispatch("confetti", {})
    assert again["sent"] is False and again["coalesced"] is True
    assert len(server.published) == 1

    later = controller._core_dispatch("confetti", {"session": "ghost"})
    assert later["sent"] is True and later["unmatched"] == "ghost"
    assert server.published[-1] == ("event", {"kind": "confetti"})

    with pytest.raises(CommandError) as invalid:
        controller._core_dispatch("confetti", {"provider": "not a provider"})
    assert invalid.value.code == "invalid_args"



def test_confetti_unavailable_stream_does_not_consume_cooldown(headless, monkeypatch) -> None:
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    server = controller._core
    server.published.clear()
    monkeypatch.setattr(core_runtime.time, "monotonic", lambda: 1_000.0)
    controller._core = None

    with pytest.raises(CommandError) as unavailable:
        controller._core_dispatch("confetti", {})
    assert unavailable.value.code == "unavailable"

    controller._core = server
    reply = controller._core_dispatch("confetti", {})
    assert reply["sent"] is True
    assert reply["coalesced"] is False
    assert server.published == [("event", {"kind": "confetti"})]


def test_quiet_this_run_snoozes_one_row_not_its_family(headless) -> None:
    """``snooze {scope: "run"}`` quiets one worker; its session and sibling
    keep their voice, the family snooze still covers everyone, and the
    row's Unsnooze lifts whatever quiets it."""
    from jrbar.capacity_types import SourceKey
    from jrbar.mailbox_preferences import MailboxSnoozeScope
    from jrbar.provider_facts import WorkIdentifier, WorkKey

    controller = headless
    source = SourceKey("claude", "hooks", "global", "live_agent_events")
    root, w1, w2 = (WorkKey(source, WorkIdentifier(name)) for name in ("main", "w1", "w2"))
    controller.current_operator_state = SimpleNamespace(
        generation=0,
        works=(
            SimpleNamespace(key=root, parent_key=None),
            SimpleNamespace(key=w1, parent_key=root),
            SimpleNamespace(key=w2, parent_key=root),
        ),
    )
    rows = (
        SimpleNamespace(agent_id="claude:session:main", work_key=root),
        SimpleNamespace(agent_id="claude:agent:w1", work_key=w1),
        SimpleNamespace(agent_id="claude:agent:w2", work_key=w2),
    )
    controller.last_snapshot = SimpleNamespace(statuses=rows, stale_statuses=())
    controller.mailbox_preferences = ()
    saved: list[tuple] = []
    controller.mailbox_preferences_saver = saved.append

    before = time.time()
    reply = controller._core_dispatch("snooze", {"session": "claude:agent:w1", "seconds": 1_800, "scope": "run"})

    assert reply["sessions"] == ["claude:agent:w1"] and reply["scope"] == "run"
    assert before + 1_800 <= reply["until"] <= time.time() + 1_800
    (stored,) = saved[-1]
    assert stored.work_key == w1 and stored.snooze_scope is MailboxSnoozeScope.RUN
    untils = controller._core_snoozed_untils(rows)
    assert set(untils) == {"claude:agent:w1"}
    assert before + 1_800 <= untils["claude:agent:w1"] <= time.time() + 1_800

    # The family's own snooze still covers every row, the quieted one too.
    family = controller._core_dispatch("snooze", {"session": "claude:session:main", "seconds": 900})
    assert family["scope"] == "family"
    assert set(controller._core_snoozed_untils(rows)) == {row.agent_id for row in rows}
    controller._core_dispatch("snooze", {"session": "claude:session:main", "seconds": 0})
    assert set(controller._core_snoozed_untils(rows)) == {"claude:agent:w1"}

    # The row's Unsnooze (a family unsnooze by default) lifts its run quiet.
    lifted = controller._core_dispatch("snooze", {"session": "claude:agent:w1", "seconds": 0})
    assert lifted["sessions"] == ["claude:agent:w1"]
    again = controller._core_dispatch("snooze", {"session": "claude:agent:w1", "seconds": 0, "scope": "run"})
    assert again["until"] is None
    assert controller._core_snoozed_untils(rows) == {}
    assert all(item.work_key != w1 for item in controller.mailbox_preferences)

    for args, code in (
        ({"session": "claude:agent:w1", "seconds": 60, "scope": "loud"}, "invalid_args"),
        ({"session": "all", "seconds": 60, "scope": "run"}, "invalid_args"),
        ({"session": "claude:agent:w1", "seconds": 8 * 86_400, "scope": "run"}, "invalid_args"),
        ({"session": "claude:agent:nobody", "seconds": 60, "scope": "run"}, "not_found"),
    ):
        with pytest.raises(CommandError) as refused:
            controller._core_dispatch("snooze", args)
        assert refused.value.code == code, args
    controller.last_snapshot = SimpleNamespace(
        statuses=(SimpleNamespace(agent_id="pi:session:keyless", work_key=None),), stale_statuses=()
    )
    with pytest.raises(CommandError) as keyless:
        controller._core_dispatch("snooze", {"session": "pi:session:keyless", "seconds": 60, "scope": "run"})
    assert keyless.value.code == "unsupported"


def _tmp_pair(controller, tmp_path: Path):
    """A real Pro and a real Dot on scratch volumes: the controllers write
    through the whole boundary (gate, timing, firmware check, fsync)."""
    from jrbar.daemon_controller import StatusBarDevice
    from jrbar.led_status import AgentLedController

    devices = []
    for device_id, name, volume in (
        ("sidepulse:pro:1", "SidePulse Pro", "SidePulsePro"),
        ("sidepulse:dot:1", "SidePulse Dot", "PulseDot"),
    ):
        root = tmp_path / volume
        root.mkdir()
        (root / "LEDS.LED").write_text("off\n", encoding="utf-8")
        devices.append(StatusBarDevice(device_id, name, root, root / "LEDS.LED", True, "agent"))
    pro, dot = devices
    controllers = {device.device_id: AgentLedController(device_path=device.target) for device in devices}
    controller.status_bar_devices = lambda *, remember=True: list(devices)
    controller.agent_led_controllers_by_device = controllers
    controller.agent_controller_for_device = lambda device: controllers[device.device_id]
    controller.settings = controller.settings.with_devices_linked(True).with_dot_role("extend")
    controller._hardware_write_generation = 1
    controller._hardware_write_active = True
    submitted: list = []
    controller._hardware_write_worker = SimpleNamespace(
        submit=lambda command: submitted.append(command),
        discard_pending_prefix=lambda prefix: None,
    )
    return pro, dot, controllers, submitted


def _coupled(controller, submitted, pro, dot, write):
    """One coupled batch whose strip write is ``write``."""
    from jrbar.daemon_controller import HardwareWriteRequest, HardwareWriteResult
    from jrbar.models import AgentMode

    pro_request = HardwareWriteRequest(pro, AgentMode.WORKING, None, (), None, 0.5)
    dot_request = HardwareWriteRequest(dot, AgentMode.WORKING, None, (), None, 0.5)
    original = type(controller)._sync_hardware_device

    def strip_only(request):
        if request is pro_request:
            return HardwareWriteResult(
                request=request, write=write, label="SidePulse Working",
                agent_display_rendered=True, completed_at=time.monotonic(),
            )
        return original(controller, request)

    controller._sync_hardware_device = strip_only
    submitted.clear()
    controller._submit_hardware_write_requests([pro_request, dot_request], 100.0)
    result = controller._execute_hardware_write_command(submitted[0])
    _dot_command, dot_result = controller._core_linked_results[submitted[0].key]
    controller._apply_hardware_write_result(submitted[0], result)
    del controller._sync_hardware_device
    return dot_result, dot_request


def test_every_strip_restart_rewrites_the_dot_and_nothing_else_does__and_2_more(headless, tmp_path: Path) -> None:
    # --- scenario: a_changed_strip_write_with_an_identical_narrowed_dot_still_writes_the_dot
    """The strip restarts on every write, identical or not; the Dot's
    narrowed text deduped, so the Dot kept the old start (116 strip-only
    restarts in 8.7 h of one day's log). Now every strip restart forces the
    Dot, phased from the strip's new start."""
    from jrbar.led_status import LedDisplayState, LedStatusWrite
    from jrbar.linked_sync import phase_ms

    controller = headless
    pro, dot, controllers, submitted = _tmp_pair(controller, tmp_path)
    nominal = "#FF0000 500ms cosine\n#000000 500ms cosine\nrepeat"
    first_start = time.monotonic()
    strip_write = LedStatusWrite(
        LedDisplayState.WORKING, pro.target, nominal, True, nominal_program=nominal, applied_at=first_start
    )
    dot_result, dot_request = _coupled(controller, submitted, pro, dot, strip_write)
    assert dot_result.write.changed is True
    assert controller._core_linked.epoch.anchor == first_start
    second = LedStatusWrite(
        LedDisplayState.WORKING, pro.target, nominal, True, nominal_program=nominal, applied_at=first_start + 0.5
    )
    dot_result, dot_request = _coupled(controller, submitted, pro, dot, second)
    assert dot_result.write.changed is True
    assert controller._core_linked.epoch.anchor == first_start + 0.5

    # --- scenario: a_skew_change_alone_never_rewrites_the_dot
    controller._core_linked_skew_ms = 233.0
    again = controller._sync_hardware_device(dot_request)
    assert again.write.changed is False

    # --- scenario: a_dot_only_write_is_phased_from_the_strips_recorded_start
    """A Dot-only write (here the closed loop's re-anchor) rotates to where
    the strip's loop is at the moment the Dot parses, from the strip's
    recorded start -- never on the theory that the strip just restarted."""
    controller._core_linked.request_force("reanchor")
    anchored = controller._sync_hardware_device(dot_request)
    timed = anchored.write.timed
    assert anchored.write.changed is True and timed is not None
    expected = phase_ms(timed.predicted_at, first_start + 0.5, timed.lap_ms)
    assert timed.rotation == "exact"
    assert abs(timed.phase_ms - expected) < 0.5
    assert controller._core_linked.dot_write.reason == "reanchor"
    # The lights document puts the Dot on the strip's start, not its own.
    assert controller._core_hardware_anchor[dot.device_id] == controller._core_linked.epoch.anchor_epoch


def test_a_continue_dots_anchor_carries_its_origin(headless, tmp_path: Path) -> None:
    """A Continue Dot's program starts between two passes, ``origin_ms``
    into the strip's lap, so the app plays it from the strip's start plus
    that. Only the coupled stamp added it: the Dot's own anchor -- what the
    lights frame falls back to when a batch did not land as a clean pair --
    was the bare strip start, 413 ms off for a comet."""
    from jrbar.led_status import LedDisplayState, LedStatusWrite

    controller = headless
    pro, dot, controllers, submitted = _tmp_pair(controller, tmp_path)
    comet = (
        "#000203 160ms cosine\n#007280 #002B31 #001012 #000606 #000101 #000000 #000000 #000000 165ms cosine\n"
        + "roll-right 1320ms linear\n" * 6
        + "repeat"
    )
    started = time.monotonic()
    strip_write = LedStatusWrite(
        LedDisplayState.WORKING, pro.target, comet, True, nominal_program=comet, applied_at=started
    )
    dot_result, _dot_request = _coupled(controller, submitted, pro, dot, strip_write)
    assert dot_result.write.changed is True
    origin = controller._core_linked_dot_origin_ms
    assert origin > 100.0, "a comet's Dot starts between two passes"
    expected = controller._core_linked.epoch.anchor_epoch + origin / 1000.0
    assert controller._core_hardware_anchor[dot.device_id] == pytest.approx(expected)
    controllers[pro.device_id].last_program = comet
    for clean in (False, True):
        controller._core_linked_pair_ok = clean
        lights = controller._core_build_lights()
        assert lights["surfaces"]["dot"]["anchor"] == pytest.approx(expected, abs=0.005), clean


def test_a_strip_reassert_restarts_the_pair_on_one_loop__and_1_more(headless, tmp_path: Path, monkeypatch) -> None:
    # --- scenario: the_dot_derives_from_the_rotated_program_the_strip_runs
    """The Dot follows the strip's rotated program and its unchanged lap."""
    from jrbar.animation import loop_duration_ms, read_program
    from jrbar.led_status import LedDisplayState
    from jrbar.presentation_compiler import compile_presentation_program

    controller = headless
    pro, dot, controllers, submitted = _tmp_pair(controller, tmp_path)
    clock = [time.monotonic()]
    monkeypatch.setattr("jrbar.led_status.time.monotonic", lambda: clock[0])
    program = "// approach\n#101010 160ms\n#FF0000 1s cosine\n#000000 1s cosine\nrepeat"
    strip = controllers[pro.device_id]
    first = strip.sync_program(program, LedDisplayState.WORKING)
    _coupled(controller, submitted, pro, dot, first)
    clock[0] += strip.reassert_after_seconds + 1
    reassert = strip.sync_program(program, LedDisplayState.WORKING)
    assert reassert.changed and reassert.program != first.program
    assert reassert.timed.rotation == "exact"
    dot_result, _request = _coupled(controller, submitted, pro, dot, reassert)
    strip_lap = loop_duration_ms(
        read_program(compile_presentation_program(reassert.nominal_program, led_count=8).program)[0]
    )
    assert dot_result.write.timed.lap_ms == strip_lap == 2160
    assert controller._core_linked.epoch.anchor == reassert.applied_at

    # --- scenario: the_screen_bar_shares_the_strips_start_and_ignores_dot_reanchors
    """Pro, Dot and Screen Bar share one start: the bar's anchor is the
    strip's write, reasserts included, and a Dot-only re-anchor leaves it
    alone."""
    controller.settings = controller.settings.with_screen_bar_phase_offset_ms(0)
    bar_anchor = controller._core_build_lights()["surfaces"]["screen_bar"]["anchor"]
    assert bar_anchor == pytest.approx(mono_to_epoch(reassert.applied_at))
    controller._core_linked.request_force("reanchor")
    from jrbar.daemon_controller import HardwareWriteRequest
    from jrbar.models import AgentMode

    controller._sync_hardware_device(HardwareWriteRequest(dot, AgentMode.WORKING, None, (), None, 0.5))
    assert controller._core_build_lights()["surfaces"]["screen_bar"]["anchor"] == bar_anchor


def test_the_sync_tick_reanchors_at_most_once_in_twenty_seconds(headless, tmp_path: Path) -> None:
    """The closed loop at the runtime: fresh reads of a Dot drifting with an
    uncorrected program, a re-anchor request once the error passes the
    tolerance, then nothing for 20 s however far it drifts."""
    from jrbar.device_clock import DeviceClocks, DeviceStatus
    from jrbar.linked_runtime import LinkedEpoch, LinkedSync

    controller = headless
    pro, dot, _controllers, _submitted = _tmp_pair(controller, tmp_path)
    clock = [500.0]

    def reader(_root):
        return DeviceStatus(clock[0], {"ticks": f"{(clock[0] - 500.0) * 973.4 + 10_000:.0f}"})

    link = LinkedSync(DeviceClocks(None), reader=reader, spawn=lambda work: work(), now=lambda: clock[0])
    controller._core_linked = link
    link.note_epoch(LinkedEpoch(500.0, 1.0, pro.device_id))
    link.note_dot_write(
        dot_id=dot.device_id,
        write=SimpleNamespace(
            timed=SimpleNamespace(phase_ms=0.0, rate=1.0, effective_rate=1.0, lap_ms=100_000, rotation="exact"),
            applied_at=500.0,
        ),
        epoch=link.epoch,
        trim_ms=0.0,
        reason="coupled",
    )
    asked: list[float] = []
    controller._core_linked_request_dot_write = lambda reason: asked.append(clock[0]) or True
    for second in range(1, 70):
        clock[0] = 500.0 + second
        controller._core_linked_sync_tick(clock[0])
    assert asked, "the loop never re-anchored a Dot drifting 27 ms a second"
    from itertools import pairwise

    assert all(later - earlier >= 20.0 for earlier, later in pairwise(asked))
    link_doc = controller._core_build_lights()["dot_link"]
    # Asked for, but the stub never writes them: the hour's count is of
    # re-anchors written.
    assert link_doc["sync_writes_hour"] == 0
    assert link_doc["clock_rate"] is not None and link_doc["tolerance_ms"] == 40.0


def test_the_dot_plan_reads_both_devices_directions(headless, tmp_path: Path, monkeypatch) -> None:
    """Which way round each device is mounted (lane 9's ``led_direction``)
    decides which strip end a Continue Dot carries on from and which of its
    LEDs the light enters first. The planner reads the Dot's own and the
    strip's -- the strip whose start the link recorded, since this runs on
    the write worker, where the device list is not to be read.

    The strip's direction is spent turning its program back into desk order
    (lane 9's ``_core_linked_pro_desk_program``), so Continue is handed a
    forward strip: reading the strip's end round a second time put the Dot
    at the far end of the desk."""
    from dataclasses import replace

    from jrbar import dot_role
    from jrbar.linked_runtime import LinkedEpoch
    from jrbar.motion_shapes import oriented_program

    controller = headless
    pro, dot, _controllers, _submitted = _tmp_pair(controller, tmp_path)
    controller.settings = replace(
        controller.settings,
        devices=(
            SimpleNamespace(device_id=pro.device_id, led_direction="reversed", enabled=True),
            SimpleNamespace(device_id=dot.device_id, led_direction="sideways", enabled=True),
        ),
    )
    seen: list[dict] = []
    monkeypatch.setattr(dot_role, "plan_dot_surface", lambda **kwargs: seen.append(kwargs))
    controller.status_bar_devices = lambda *, remember=True: (_ for _ in ()).throw(
        AssertionError("the planner read the device list")
    )
    controller._core_linked_pro_leds = 8
    comet = "#FFFFFF #404040 #000000 #000000 #000000 #000000 #000000 #000000 160ms cosine\nroll-right 2000ms linear\nrepeat"
    controller._core_linked.note_epoch(LinkedEpoch(10.0, 1000.0, pro.device_id))
    controller._core_dot_plan(SimpleNamespace(brightness=255), comet, device=dot)
    assert seen[-1]["strip_program"] == oriented_program(comet, led_count=8, direction="reversed")
    assert "roll-left" in seen[-1]["strip_program"]
    assert seen[-1]["strip_direction"] == "forward"
    assert seen[-1]["led_direction"] == "forward"
    # No strip start recorded yet: the strip reads as forward, as written.
    controller._core_linked.forget()
    controller._core_dot_plan(SimpleNamespace(brightness=255), comet, device=dot)
    assert seen[-1]["strip_program"] == comet
    assert seen[-1]["strip_direction"] == "forward"


def test_a_screen_bar_alone_never_starts_an_sd_keepalive_worker(headless, monkeypatch) -> None:
    from jrbar import daemon_controller

    headless.agent_led_controllers_by_device = {daemon_controller.VIRTUAL_DEVICE_ID: object()}
    monkeypatch.setattr(headless, "status_keepalive_targets", lambda: [])
    starts = []
    monkeypatch.setattr(daemon_controller.threading, "Thread", lambda **_: SimpleNamespace(
        start=lambda: starts.append("SD worker"),
    ))

    for _ in range(4):
        headless._keepalive_poke_in_flight = False
        headless.poke_led_devices()
    assert starts == []


def test_sd_keepalive_targets_exclude_the_screen_bars_virtual_path(headless, tmp_path, monkeypatch):
    from jrbar import daemon_controller

    monkeypatch.setattr(daemon_controller, "MOUNT_ROOT", tmp_path)
    monkeypatch.setattr(headless, "current_led_targets", lambda: [Path(daemon_controller.VIRTUAL_DEVICE_ID)])
    monkeypatch.setattr(headless, "status_bar_devices", lambda **_: [])
    assert headless.status_keepalive_targets() == []


def test_the_reboot_watch_runs_for_a_dot_on_its_own(headless, tmp_path: Path, monkeypatch) -> None:
    """The reboot watch rides the keepalive's worker. Once the keepalive
    left the Dot alone, a Mac with only a Dot plugged in had nothing to keep
    awake and returned before the watch ran, so the Dot was never checked
    for a reboot. Every device is checked now; only the keepalive itself
    needs a card reader."""
    controller = headless
    pro, dot, controllers, _submitted = _tmp_pair(controller, tmp_path)
    del controllers[pro.device_id]
    # Nothing to keep awake -- and never the real volumes on this Mac.
    controller.status_keepalive_targets = lambda: []
    checked: list[float] = []
    controllers[dot.device_id]._device_rebooted_since_last_write = lambda now: checked.append(now) and False
    started: list = []

    class Worker:
        def __init__(self, *, target, daemon, name=None, args=()):
            self.target = target

        def start(self) -> None:
            started.append(self.target)

    monkeypatch.setattr(threading, "Thread", Worker)
    controller.poke_led_devices()
    assert len(started) == 1, "no worker started for a Dot on its own"
    started[0]()
    assert len(checked) == 1, "the Dot's reboot check never ran"
    assert controller._keepalive_poke_in_flight is False


def test_the_keepalive_touches_only_sd_reader_devices(headless, tmp_path: Path) -> None:
    """The card reader powers the Pro off when idle; the Dot on USB-C has
    no reader, and touching it once hung its I/O for more than two seconds."""
    controller = headless
    pro, dot, _controllers, _submitted = _tmp_pair(controller, tmp_path)
    controller.current_led_targets = lambda: [pro.target, dot.target]
    assert controller.status_keepalive_targets() == [pro.target]
    controller.current_led_targets = lambda: []
    assert controller.status_keepalive_targets() == [pro.target]


def test_the_daemon_starts_its_socket_with_the_authority_it_was_given__and_a_closed_one_otherwise(headless) -> None:
    from jrbar.core_auth import CoreAuthority

    headless.applicationDidFinishLaunching_(None)
    unset = headless._core.kwargs["authority"]
    assert isinstance(unset, CoreAuthority)
    assert unset.has_secret is False and unset.dev_allow_unauth is False
    assert unset.requires_app("answer_ask", {}) is True

    given = CoreAuthority(bytes(32))
    headless._core_authority = given
    headless._core_start_server()
    assert headless._core.kwargs["authority"] is given


def test_a_completed_event_carries_how_long_and_what_it_last_said(headless) -> None:
    """The finish banner's two facts ride the live event; the ledger row
    stays metadata, so the agent's words are never written to disk."""
    from jrbar.activity_ledger import ActivityEntry, ActivityKind

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    server = controller._core
    server.published.clear()
    entry = ActivityEntry(
        ActivityKind.COMPLETED, time.time(), "jr-bar", "claude", "claude:session:one", None, 252.4
    )
    other = ActivityEntry(
        ActivityKind.COMPLETED, time.time(), "other", "claude", "claude:session:two", None, None
    )
    controller._completion_summaries = {"claude:session:one": "All tests pass."}

    controller.record_activity_entries((entry, other))

    events = {e["session"]: e for kind, e in server.published if kind == "event"}
    assert events["claude:session:one"]["summary"] == "All tests pass."
    assert events["claude:session:one"]["duration"] == 252.4
    # A session first seen already finished has neither fact; absent, not guessed.
    assert "summary" not in events["claude:session:two"]
    assert "duration" not in events["claude:session:two"]
    ledger = controller.ensure_activity_ledger()
    assert "All tests pass." not in repr(ledger.entries)


@pytest.mark.parametrize("source_gains", [(1.0, 1.0, 1.0), (1.0, 0.38, 1.0)])
def test_linked_screen_bar_carries_delivered_morning_palette(headless, source_gains):
    from jrbar.daemon_controller import StatusBarDevice
    from jrbar.dot_role import replace_brightness_line
    from jrbar.led_status import apply_strip_transfer_to_program

    controller = headless
    pro, dot = _pro_and_dot(controller)
    virtual = StatusBarDevice(
        status_bar.VIRTUAL_DEVICE_ID, "Screen Bar", Path("/virtual"),
        Path("/virtual/LEDS.LED"), True, "agent", brightness=128,
        channel_gains=(0.9, 1.0, 1.1),
    )
    controller.status_bar_devices = lambda *, remember=True: [pro, dot, virtual]
    nominal = "brightness 200\n#464C62 #242833 #111218 #07080A #020203 #010101 #000000 #000000 250ms cosine\nroll right 2s\noff 100ms\nrepeat"
    delivered = apply_strip_transfer_to_program(nominal, source_gains)
    led = controller.agent_led_controllers_by_device[pro.device_id]
    led.last_program = delivered
    led.last_nominal_program = nominal
    led.channel_gains = source_gains
    controller._core_hardware_anchor[pro.device_id] = 1000.0
    controller.settings = controller.settings.with_link_screen_bar_to_hardware(True)
    controller.settings = controller.settings.with_screen_bar_phase_offset_ms(250)
    bar = controller._core_build_lights()["surfaces"]["screen_bar"]
    assert bar["program"] == replace_brightness_line(delivered, controller._core_brightness_code(virtual))
    assert bar["strip_transfer"] == {
        "channel_gains": list(source_gains),
        "display_channel_gains": [0.9, 1.0, 1.1],
        "code_to_light_exponent": 1.0,
    }
    assert bar["anchor"] == 1000.25
    assert bar["program"].count("#000000") == 5
    if source_gains == (1.0, 1.0, 1.0):
        # The two dimmest keep the hue of the colour they are a shade of.
        assert "#10121F #06080E #06070E #000000" in bar["program"]
    controller._core_brightness_code = lambda device: 0
    dark = controller._core_build_lights()["surfaces"]["screen_bar"]
    assert dark["program"].startswith("brightness 0\n")
    assert dark["brightness"] == 0
    assert dark["strip_transfer"] == bar["strip_transfer"]


def test_linked_screen_bar_preview_uses_delivered_colors_and_temporary_gains(headless):
    from jrbar.dot_role import replace_brightness_line

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    pro, _dot = _calibration_devices(controller)
    controller.settings = controller.settings.with_link_screen_bar_to_hardware(True)
    reply = controller._core_dispatch("preview_calibration", {
        "device": pro.device_id,
        "gains": {"red": 1.0, "green": 1.0, "blue": 1.0},
        "resting_glow": 0.0, "patch": "#242833",
    })
    lights = controller._core_build_lights()
    bar = lights["surfaces"]["screen_bar"]
    assert lights["surfaces"]["hardware"]["program"] == reply["program"]
    assert bar["strip_transfer"]["channel_gains"] == [1.0, 1.0, 1.0]
    assert bar["program"] == replace_brightness_line(reply["program"], round(bar["brightness"] * 255))
    controller._core_previews.clear()
    controller._core_dispatch("preview_program", {
        "surface": "hardware", "program": "#242833 500ms\nrepeat",
    })
    led = controller.agent_led_controllers_by_device[pro.device_id]
    lights = controller._core_build_lights()
    bar = lights["surfaces"]["screen_bar"]
    assert lights["surfaces"]["hardware"]["program"] == led.last_program
    assert bar["program"] == replace_brightness_line(led.last_program, round(bar["brightness"] * 255))
    assert bar["strip_transfer"]["channel_gains"] == [1.0, 0.38, 1.0]



def test_dot_failure_cue_expires_to_steady_and_startup_failures_do_not_pulse(headless, monkeypatch):
    from jrbar.attention import AttentionProjection, LifecycleMode, SignalKind, TransientSignal
    from jrbar.dot_role import beacon_program
    from jrbar.signal_coordinator import FiniteSignalCoordinator

    controller = headless
    controller._core_documents["state"] = {"aggregate": {"failed": 7, "mode": "failed"}}
    clock = [100.0]
    monkeypatch.setattr(core_runtime.time, "monotonic", lambda: clock[0])
    signal = TransientSignal("synthetic-failure", SignalKind.FAILURE, 2, "claude:session:fixture")
    projection = AttentionProjection(LifecycleMode.FAILED_VISIBLE, (), (), (signal,), "claude", None)
    coordinator = FiniteSignalCoordinator()
    controller.failure_signal_coordinator = coordinator
    coordinator.establish_watermark(projection, now=clock[0])
    restored = controller._core_dot_beacon_facts()
    assert restored.blocked and not restored.failure_active
    assert beacon_program(restored)[2] is False
    # An unrelated new failure earns its finite cue without re-alerting old rows.
    fresh = TransientSignal("synthetic-new-error", SignalKind.FAILURE, 2, "codex:session:fixture")
    projection = AttentionProjection(LifecycleMode.FAILED_VISIBLE, (), (), (fresh,), "codex", None)
    coordinator.observe(projection, now=clock[0])
    assert controller._core_dot_beacon_facts().failure_active
    assert beacon_program(controller._core_dot_beacon_facts())[2] is True
    deadline = coordinator.next_deadline
    assert deadline is not None
    scheduled = []
    controller.schedule_failure_signal_refresh = lambda now: scheduled.append(now)
    repainted = []
    controller.refresh_ = lambda _sender: repainted.append((controller._production_force_refresh, beacon_program(controller._core_dot_beacon_facts())))
    clock[0] = deadline
    controller.failureSignalExpired_(None)
    assert scheduled == [deadline]
    assert repainted[0][0] is True, "expiry must bypass unchanged-document refresh admission"
    assert repainted[0][1][1:] == ("failed", False)
    assert coordinator.next_deadline is None
    coordinator.observe(projection, now=clock[0] + 10)
    assert not controller._core_dot_beacon_facts().failure_active
    controller._core_documents["state"]["aggregate"]["needs_you"] = 1
    assert beacon_program(controller._core_dot_beacon_facts())[1] == "waiting"


def test_shared_provider_display_roundtrips_through_existing_command(headless):
    controller = headless
    controller.applicationDidFinishLaunching_(None)
    display = {"order": ["codex", "claude"], "hidden": ["claude"]}
    reply = controller._core_dispatch("set_setting", {"path": "provider_display", "value": display})
    assert reply["value"] == display
    assert controller.settings.provider_display == display
    assert controller.settings.provider_status_feeds_enabled is False
    with pytest.raises(CommandError) as caught:
        controller._core_dispatch("set_setting", {"path": "provider_display.order", "value": ["codex", "codex"]})
    assert caught.value.code == "invalid_value"
    assert controller.settings.provider_display == display


def test_mix_assignment_saves_one_setting_without_changing_provider_motion(headless, tmp_path, monkeypatch):
    controller, _store = _effects_daemon(headless, monkeypatch, tmp_path)
    original = controller.settings.colors.with_agent_animation("codex", "kitt")
    controller.settings = controller.settings.with_colors(original)
    before = controller._core_dispatch("list_assignments", {})["assignments"]
    descriptor = {"effect_id": "marquee", "parameters": {"duration_seconds": 1.8, "crests": 2}}
    reply = controller._core_dispatch("set_assignment", {"scope": "mix", **descriptor})
    assert reply["assignments"] == before
    assert reply["mix_effect"]["effect_id"] == "marquee"
    assert controller.settings.colors.blend_mode == "effect"
    assert controller.settings.colors.agent_animation("codex") == "kitt"
    assert controller.settings.colors.mix_effect["parameters"]["duration_seconds"] == 1.8
    from jrbar.settings import load_settings

    restored = load_settings(tmp_path / "pytest-sidepulse-settings.json")
    assert restored.colors.mix_effect == controller.settings.colors.mix_effect
    assert restored.colors.blend_mode == "effect"
    controller._core_dispatch("set_setting", {"path": "colors.mix_effect.parameters.duration_seconds", "value": 3.2})
    assert controller.settings.colors.mix_effect["parameters"]["duration_seconds"] == 3.2


def test_quiet_until_turned_off_survives_persistence(headless):
    from jrbar.dnd_policy import INDEFINITE_DND_OVERRIDE_EPOCH

    controller = headless
    controller.applicationDidFinishLaunching_(None)
    sink = _DndOverrideSink(applied=True)
    controller.dnd_controller = sink
    reply = core_runtime._cmd_quiet(controller, {"mode": "mute", "seconds": 3600, "indefinite": True})
    assert reply == {"until": None, "mode": "mute", "indefinite": True}
    override = sink.overrides[-1]
    assert override.until_epoch == INDEFINITE_DND_OVERRIDE_EPOCH
    assert override.active_at(override.created_epoch + 30 * 86400)
    from jrbar.dnd_policy import parse_dnd_settings, serialize_dnd_settings

    raw = {"dnd_override_mode": "mute", "dnd_override_created_epoch": override.created_epoch,
           "dnd_override_until_epoch": override.until_epoch}
    restored = parse_dnd_settings(serialize_dnd_settings(parse_dnd_settings(raw)))
    assert restored.override == override
    core_runtime._cmd_quiet(controller, {"mode": "mute", "seconds": 0})
    assert sink.overrides[-1] is None


def test_every_refresh_offers_its_snapshot_to_the_outcome_record(headless, monkeypatch, tmp_path) -> None:
    """Cleared rows and an absent light change nothing: the monitor's own rows are offered."""
    from jrbar import daemon_controller
    from tests.hook_sequence import HookSequence

    (tmp_path / "hooks").mkdir()
    submitted = []
    headless._persistence_writer = SimpleNamespace(
        submit=lambda key, write, *, replace_pending: submitted.append((key, replace_pending, write)))
    headless._core = None

    def refresh():
        type(headless).refresh_(headless, None)
        for key, replaces, write in submitted:
            assert (key, replaces) == ("outcomes", True)
            write()
        submitted.clear()

    with HookSequence(tmp_path / "hooks") as hooks:
        monkeypatch.setattr(
            daemon_controller.StatusBarController, "refresh_",
            lambda self, _sender: setattr(self, "last_snapshot", hooks.monitor.snapshot()),
        )
        runtime = core_runtime._outcomes(headless)
        runtime._clock = lambda: hooks.wall
        checked = []
        runtime._evidence = lambda *asked: checked.append(asked) or {"status": "no_folder"}
        refresh()
        assert not runtime.path.exists()
        headless._core_dispatch("outcomes_configure", {"enabled": True})
        hooks.event("claude", "UserPromptSubmit", prompt="synthetic")
        hooks.event("claude", "Stop")
        refresh()
        refresh()
        assert headless._core_dispatch("outcomes_report", {})["sessions"] == 1
        headless._core_publish_state()
        assert checked == [], "only the review may look at a session's folder"
        monkeypatch.setattr(threading, "Thread", REAL_THREAD)
        assert headless._core_dispatch("outcomes_review", {})["total"] == len(checked) == 1
