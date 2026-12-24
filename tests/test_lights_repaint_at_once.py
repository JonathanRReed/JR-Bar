"""The moments that change what a strip should show, in one real daemon.

Each of these used to ask for a repaint and be refused as "nothing changed",
so the strip kept the old light until the next heartbeat, up to 15 seconds on.
The daemon, its refresh check and its device writer are the real ones; the
strip is a folder in a temporary home.
"""

from __future__ import annotations

from tests.test_refresh_admission import _in_a_daemon

_STRIP = r"""
import dataclasses
import datetime

from jrbar import colors, presentation_policy
from jrbar.accessibility_display import AccessibilityDisplayPreferences
from jrbar.device_writer import DeviceCandidate
from jrbar.dnd_policy import DndMode

# A running light starts where the clock puts it, a step each 200 ms. Hold it
# still, so two readings differ only when the light does.
colors.relay_phase_index = presentation_policy.relay_phase_index = lambda *_, **__: 0

root = tmp / "SidePulse"
root.mkdir()
(root / "STATUS.TXT").write_text("release_version 1.1.0\nserial SPP-000901\nuptime_ms 5\n")
strip = root / "LEDS.LED"
strip.write_text("off\n")


class Writer:
    '''The hardware worker without its queue: off the main thread, and done on return.'''

    def __init__(self, real):
        self.real = real

    def __getattr__(self, name):
        return getattr(self.real, name)

    def submit(self, command):
        box = []
        worker = threading.Thread(target=lambda: box.append(controller._execute_hardware_write_command(command)))
        worker.start()
        worker.join(30)
        controller._apply_hardware_write_result(command, box[0])
        return True


controller._hardware_write_worker = Writer(controller._hardware_write_worker)
controller._device_discovery_cache = None
controller._device_inventory_candidates = (DeviceCandidate(root, strip, "synthetic"),)
controller._hardware_write_active = True
controller._accessibility_display_preferences = AccessibilityDisplayPreferences(False, False, False, False)
controller.performSelector_withObject_afterDelay_ = lambda *_: None
session = "0c0ffee0-5a5a-4b4b-8c8c-000000000001"


def force():
    controller._production_force_refresh = True
    controller.refresh_(None)


def settle():
    force()
    for _ in range(4):
        controller.refresh_(None)


out = {}


def moment(name, act, *, flush=False):
    '''What the strip shows right after ``act``, beside what it should show.'''
    settle()
    before = strip.read_text()
    act()
    if flush:
        controller._last_event_refresh_at = 0.0
        controller.refreshFromEvent_(None)
    now = strip.read_text()
    force()
    out[name] = {"before": before, "now": now, "wanted": strip.read_text()}
"""

_MOMENTS = _STRIP + r"""
def mix(name):
    controller.settings = dataclasses.replace(controller.settings, colors=controller.settings.colors.with_blend_mode(name))


def assign(effect):
    core_runtime._cmd_set_assignment(controller, {"effect_id": effect, "scope": "provider", "target_id": "claude"})


hook(session, "SessionStart")
hook(session, "UserPromptSubmit")
mix("color_blend")
assign("water")
still = strip.read_text()
out["lid_on_a_calm_mix"] = {**core_runtime._cmd_lid_moved(controller, {"push": 1.0}), "moves": "repeat" in still,
                            "asked_for": bool(controller._core_documents["lights"].get("lid_motion"))}
mix("cycle")
moment("motion_chosen", lambda: assign("comet"))


def lose_the_last_write():
    controller.dndWorkspaceWillSleep_(None)
    strip.write_text("#FF0000 #00FF00")
    controller.dndWorkspaceDidWake_(None)


moment("wake", lose_the_last_write)

program = "#FF0000 #00FF00 #0000FF #FF0000 #00FF00 #0000FF #FF0000 #00FF00"
settle()
core_runtime._cmd_preview_program(controller, {"surface": "hardware", "program": program, "seconds": 3})
shown = strip.read_text()
for preview in controller._core_previews.values():
    object.__setattr__(preview, "until_monotonic", time.monotonic() - 0.01)
controller.coreVisualExpiry_(None)
out["preview_ended"] = {"before": shown, "now": strip.read_text()}
force()
out["preview_ended"]["wanted"] = strip.read_text()

assign("water")
moment("lid_moved", lambda: core_runtime._cmd_lid_moved(controller, {"push": 1.0}), flush=True)
out["lid_asked_for"] = bool(controller._core_documents["lights"].get("lid_motion"))


def slosh_ends():
    controller.water_light._pushes[-1] -= 6.0
    controller.waterCalm_(None)


moment("water_calm_again", slosh_ends, flush=True)
moment("motion_cleared", lambda: core_runtime._cmd_clear_assignment(controller, {"scope": "provider", "target_id": "claude"}))

del controller._refresh_dnd_environment
clock = [time.time()]
start = datetime.datetime.fromtimestamp(clock[0] + 3600)
minute = start.hour * 60 + start.minute
dnd = controller.dnd_controller
dnd._wall_clock = lambda: clock[0]
dnd._observes_focus = lambda: False
controller.settings = controller.settings.with_dnd_schedule(
    enabled=True, start_minutes=minute, end_minutes=(minute + 480) % 1440, mode=DndMode.DARK)
dnd.start()
controller._runtime_started = True


def quiet_hours_begin():
    clock[0] += 7200
    dnd.refresh()


moment("dark_on_schedule", quiet_hours_begin)
out["dark"] = controller.current_dnd_projection().lights_off
controller.applicationWillTerminate_(None)
print(json.dumps(out))
"""

#: Each moment that must reach the strip before anything else happens.
_AT_ONCE = ("motion_chosen", "wake", "preview_ended", "lid_moved", "water_calm_again", "motion_cleared", "dark_on_schedule")


def test_the_strip_follows_every_change_at_once() -> None:
    out = _in_a_daemon(_MOMENTS)
    late = [name for name in _AT_ONCE if out[name]["now"] != out[name]["wanted"]]
    assert late == [], "still showing the old light"
    # The wake puts back the light it had; every other moment changes it.
    same = [name for name in _AT_ONCE if out[name]["before"] == out[name]["wanted"]]
    assert same == ["wake"]
    assert out["dark"] is True

    # The lid is only read while some light can show it.
    assert out["lid_asked_for"] is True
    assert out["lid_on_a_calm_mix"] == {"sloshed": False, "moves": False, "asked_for": False}
