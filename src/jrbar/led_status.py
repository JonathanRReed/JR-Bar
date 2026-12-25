"""The LED renderer: turns an agent state into the light program a strip shows.

It holds the display states, the brightness and strip-colour transfer, the
motion and cue programs, and the controller that writes them to a device.
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from .device_writer import (
    DEFAULT_FILE_NAME,
    DeviceWriteError,
    normalize_led_text,
    resolve_target_path,
    write_led_program,
)
from .models import AgentMode, AgentStatus

if TYPE_CHECKING:
    # Deferred to avoid a circular import at runtime -- colors.py imports
    # from this module. Only used for the sync_snapshot() type hint below.
    from .colors import ColorSettings


class LedDisplayState(str, Enum):
    IDLE = "idle"
    WORKING = "working"
    DONE = "done"
    ASK = "ask"
    FAILED = "failed"


LED_STATE_LABELS: dict[LedDisplayState, str] = {
    LedDisplayState.IDLE: "Idle",
    LedDisplayState.WORKING: "Working",
    LedDisplayState.DONE: "Done",
    LedDisplayState.ASK: "Ask",
    LedDisplayState.FAILED: "Failed",
}


ASK_AMBER = "#FF3A00"
WORKING_CYAN = "#00E5FF"
DONE_GREEN = "#00FF66"
IDLE_DIM = "#020204"
# "It broke" is its own light, not a shade of "it needs you". Until
# 2026-09-10 FAILED rendered in ask_color, so a crashed agent and one
# holding a permission prompt were the same colour on every surface.
#
# #B00020 is a deep crimson, chosen and measured rather than reached for:
#   * dE 39 from the shipped ask (#FF3A00) in the WORST of normal,
#     deuteranopic and protanopic vision -- pure red #FF0000 manages 2.8,
#     i.e. the obvious "just use red" is the same light as the default ask.
#   * >= dE 20 from every provider colour and every curated/identity
#     palette slot, so no agent ever wears the failure colour (the bar
#     test_provider_colour_dichromacy holds providers to is dE 12).
#   * dE 87 from the violet an owner has picked for Ask today.
#   * Y 0.093 against ask's 0.243: a failure is DARKER as well as a
#     different hue, and lightness is the one channel a dichromat keeps.
#   * red 0xB0 (176) is below presentation_compiler._is_saturated_red's
#     192 threshold, so the failure blink is governed by the ordinary 2 Hz
#     accessibility ceiling instead of the 1 Hz saturated-red one the
#     bright ask beat is held to -- the two rhythms stay visibly apart.
# A user is free to set either colour to anything; colors.separated_error_color
# is what stops the pair collapsing back into one light.
ERROR_RED = "#B00020"
# How often a program that has not changed is looked for on the device. It is
# written again only when the file there is no longer ours (or cannot be
# read): the firmware restarts a program from line 1 on every write, a
# visible hitch. Remounts and restarts are caught elsewhere, at once.
LED_REASSERT_SECONDS = 240.0
DEVICE_LED_COUNTS = {
    "sidepulsedot": 2,
    # Old-firmware Dots mount as "PulseDot" (STATUS.TXT may not carry a serial).
    "pulsedot": 2,
    "sidepulsepro": 8,
}
# Firmware serial prefixes in STATUS.TXT are the canonical identity: SPD
# is a Dot (2 LEDs), SPP a Pro (8). The mount name is only a hint -- the
# live Pro mounts as bare "SidePulse", which no name rule can classify,
# and a user renaming a volume must never change its LED count.
DEVICE_SERIAL_LED_COUNTS = {
    "SPD": 2,
    "SPP": 8,
}

# STATUS.TXT answers which firmware a volume runs, and this file once read
# it per call -- on the main thread, per device, per refresh (an inline read
# on a slow FAT volume once blocked that thread 13.7 s). Memoized per root
# for 60 s; a disconnect invalidates the root so a swapped device is
# re-read (2026-09-11 audit).
#
# A read that raised OSError says nothing about the firmware, so it is not
# "no serial": a serial never changes for a mount, and the disconnect
# invalidation above is what protects a swapped device. A failed read keeps
# the last good count (honest states: the last good reading survives) and is
# tried again after _LED_COUNT_RETRY_SECONDS, not after a minute (2026-09-29).
_LED_COUNT_TTL_SECONDS = 60.0
_LED_COUNT_RETRY_SECONDS = 5.0
_LED_COUNT_CACHE: dict[Path, tuple[float, int | None]] = {}
# The expiry is the other half of that story. On 2026-10-08 the minute's
# end landed on the main thread three times in one day (``pipeline=`` of
# 2.2 s, 2.4 s, 1.6 s in the refresh timing line, a 2.2 s run-loop stall
# inside ``read_text``). Once a root has an entry, an expired one is served
# as it is and a worker reads the volume again; only the first read of a
# mount waits. The runner is a seam: tests run the job inline.
_LED_COUNT_LOCK = threading.Lock()
_LED_COUNT_REVALIDATING: set[Path] = set()
_LED_COUNT_GENERATION: dict[Path, int] = {}


def _start_count_worker(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="JRBarLedCount", daemon=True).start()


_count_refresh_runner: Callable[[Callable[[], None]], None] = _start_count_worker


def invalidate_led_count_cache(root: Path) -> None:
    """Forget a cached LED count -- the device at ``root`` disconnected."""
    with _LED_COUNT_LOCK:
        _LED_COUNT_CACHE.pop(root, None)
        # A read still out for the old device must not land on the next one.
        _LED_COUNT_GENERATION[root] = _LED_COUNT_GENERATION.get(root, 0) + 1


def _read_led_count(root: Path) -> tuple[bool, int | None]:
    """``(read, count)``: whether STATUS.TXT could be read, and its count."""
    try:
        text = (root / "STATUS.TXT").read_text(errors="replace")[:4096]
    except OSError:
        return False, None
    count: int | None = None
    for line in text.splitlines():
        if not line.startswith("serial "):
            continue
        parts = line.split()
        if len(parts) == 2:
            prefix = parts[1].split("-", 1)[0].upper()
            count = DEVICE_SERIAL_LED_COUNTS.get(prefix)
        break
    return True, count


def _store_led_count(root: Path, read: bool, count: int | None, *, generation: int | None = None) -> int | None:
    """Keep one read's outcome; a failed read keeps the last good count."""
    now = time.monotonic()
    with _LED_COUNT_LOCK:
        if generation is not None and generation != _LED_COUNT_GENERATION.get(root, 0):
            return count
        if read:
            _LED_COUNT_CACHE[root] = (now, count)
            return count
        cached = _LED_COUNT_CACHE.get(root)
        held = cached[1] if cached is not None else None
        _LED_COUNT_CACHE[root] = (now - (_LED_COUNT_TTL_SECONDS - _LED_COUNT_RETRY_SECONDS), held)
        return held


def _revalidate_led_count(root: Path) -> None:
    with _LED_COUNT_LOCK:
        if root in _LED_COUNT_REVALIDATING:
            return
        _LED_COUNT_REVALIDATING.add(root)
        generation = _LED_COUNT_GENERATION.get(root, 0)

    def job() -> None:
        try:
            read, count = _read_led_count(root)
            _store_led_count(root, read, count, generation=generation)
        finally:
            with _LED_COUNT_LOCK:
                _LED_COUNT_REVALIDATING.discard(root)

    try:
        _count_refresh_runner(job)
    except Exception:
        with _LED_COUNT_LOCK:
            _LED_COUNT_REVALIDATING.discard(root)


def _led_count_from_serial(root: Path) -> int | None:
    now = time.monotonic()
    cached = _LED_COUNT_CACHE.get(root)
    if cached is not None:
        if now - cached[0] >= _LED_COUNT_TTL_SECONDS:
            _revalidate_led_count(root)
        return cached[1]
    read, count = _read_led_count(root)
    return _store_led_count(root, read, count)


def _led_count_from_name(name: str) -> int:
    normalized = normalized_device_name(name)
    for hint, led_count in DEVICE_LED_COUNTS.items():
        if hint in normalized:
            return led_count
    return 8


def led_count_for_target(target: Path) -> int:
    """LED count for the volume holding ``target``.

    The serial in STATUS.TXT outranks the mount name: a Dot that mounts
    as ``/Volumes/SidePulse`` still gets two segments, and a Pro whose
    owner renamed it does not shrink to two. The serial read is memoized
    per root for a minute (see ``_led_count_from_serial``); the name check
    stays live.
    """
    count = _led_count_from_serial(target.parent)
    if count is None:
        count = _led_count_from_name(target.parent.name)
    return count


@dataclass(frozen=True)
class LedStatusWrite:
    state: LedDisplayState
    target: Path | None
    program: str
    changed: bool
    error: str | None = None
    #: The same program BEFORE the strip transfer (nominal sRGB colours, a
    #: nominal ``brightness N``). Anything that re-renders this program for
    #: another device -- a linked Dot extending the strip -- must start from
    #: this, never from ``program``: transferring an already-transferred
    #: program decodes it twice and drives the second device nearly black.
    #: Like ``program`` it is what RUNS: a reassert's trimmed variant, not
    #: the full text it was trimmed from.
    nominal_program: str = ""
    #: The monotonic moment the device took the bytes (the write's fsync
    #: return): the program's clock starts here. ``None`` for a write that
    #: did not reach a device (dry runs, unchanged, errors, test doubles).
    applied_at: float | None = None
    #: A linked Dot's timing, as baked in at the write boundary
    #: (``linked_sync.TimedProgram``), when there was any.
    timed: object | None = None

    @property
    def label(self) -> str:
        return LED_STATE_LABELS[self.state]


def display_state_for_mode(mode: AgentMode) -> LedDisplayState:
    # BLOCKED_ERROR is a FAILURE, not an ask -- every other mapping in the
    # codebase already said so (attention -> FAILED_VISIBLE, core_projection
    # -> "failed", deck_session_board -> "failure", the collector's
    # WorkLifecycle.FAILED -> BLOCKED_ERROR) and this one function said ASK.
    # It is the aggregate/Classic/no-statuses path, so on that path a
    # crashed agent rendered as a permission prompt.
    if mode is AgentMode.BLOCKED_ERROR:
        return LedDisplayState.FAILED
    if mode == AgentMode.WAITING_FOR_INPUT:
        return LedDisplayState.ASK
    if mode in {
        AgentMode.WORKING,
        AgentMode.TOOL_RUNNING,
        AgentMode.LONG_TASK_PROGRESS,
    }:
        return LedDisplayState.WORKING
    if mode == AgentMode.COMPLETED:
        return LedDisplayState.DONE
    return LedDisplayState.IDLE


def scale_hex_brightness(hex_color: str, fraction: float) -> str:
    """Scale a hex color's RGB channels by ``fraction`` (0.0-1.0), preserving
    hue. Used to compute a pulse's floor/ceiling brightness relative to its
    own configured color -- independent of the separate device-wide
    ``brightness`` dimmer applied by ``apply_brightness()``.
    """
    fraction = max(0.0, min(1.0, float(fraction)))
    cleaned = hex_color.lstrip("#")
    try:
        red = int(cleaned[0:2], 16)
        green = int(cleaned[2:4], 16)
        blue = int(cleaned[4:6], 16)
    except (ValueError, IndexError):
        return hex_color
    return f"#{round(red * fraction):02X}{round(green * fraction):02X}{round(blue * fraction):02X}"


# --- What a palette hex MEANS ----------------------------------------------
# Every hex in this app -- the mode colours, the identity palette, the signal
# styles, the swatch in the Colors window -- is a gamma-encoded sRGB code.
# That is not a convention we chose; it is what NSColorWell hands back and what
# colors.oklch_hex writes out. So the *meaning* of "#00E5FF" is fixed: it is
# the light an sRGB display emits for that code, and nothing else.
#
# The bug this pair of functions exists to close is that the two surfaces did
# not agree on that. The same code produced two different amounts of light:
#
#   LED strip   light proportional to (code/255)**1.0   (linear PWM)
#   Screen Bar  light proportional to (code/255)**1.89  (a per-channel tone
#                                                        map, then the panel)
#
# so idle emitted 12.9x more light on the strip than on screen relative to
# full, #FF3A00 read red on one and orange on the other, and a "50% fade" was
# a 50% breath on the strip and a 21% breath on screen. These two functions are
# the only place the app crosses between code and light. They are the exact IEC
# 61966-2-1 piecewise curve, not the 2.2 power approximation -- the
# approximation is off by enough in the shadows to move a drive code, and drive
# codes are what the owner calibrated against.


def srgb_to_linear(value: float) -> float:
    """Gamma-encoded sRGB (0.0-1.0) -> relative linear light (0.0-1.0)."""
    value = float(value)
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


def linear_to_srgb(value: float) -> float:
    """Relative linear light (0.0-1.0) -> gamma-encoded sRGB (0.0-1.0)."""
    value = max(0.0, min(1.0, float(value)))
    if value <= 0.0031308:
        return value * 12.92
    return 1.055 * (value ** (1 / 2.4)) - 0.055


# --- The strip's own transfer, and the one number to correct ---------------
# ASSUMPTION, NOT MEASUREMENT. LEDS_FORMAT.md documents the brightness command
# as "Brightness scales the RGB values" and never mentions gamma anywhere in
# the DSL spec, which is the signature of a controller that PWMs the byte
# directly: light proportional to (code/255)**1.0. The owner's own calibration
# datum agrees -- codes (255, 97, 255) look neutral white on his strip, which
# under linear PWM means a green die about 2.6x more efficient than red/blue
# (ordinary for a cheap RGB LED) and under an sRGB-decoding firmware would mean
# 8.4x (implausible for any real emitter).
#
# One physical test settles it: drive #808080 and hold the strip beside a
# #808080 screen patch. If the strip is much brighter than the patch, PWM is
# linear and 1.0 is right. If they match, the firmware decodes sRGB itself and
# this becomes 2.4 -- at which point every transform below collapses to
# identity on its own, with no other edit anywhere.
STRIP_CODE_TO_LIGHT_EXPONENT = 1.0
# 8-bit linear PWM cannot represent an sRGB shadow: nominal #020204 is 0.06% of
# full light, which rounds to drive code 0. "Lit" is a state the user reads off
# this surface, so a lit LED never goes dark -- it bottoms out one code above
# off. The cost is that the strip's dimmest ember stays a few times brighter
# than the screen's; the alternative is idle silently going black on hardware.
STRIP_MIN_LIT_DRIVE = 1
# ...but a floor is only honest if it can hold its HUE. At drive 1-2 the
# physical dies dominate the math: green emits several times more light
# per code than red or blue, so "barely-visible white" #010101 renders as
# a clearly GREEN glow ("why is the JR-Bar green when it should be
# off", 2026-08-20, photographed). A whole LED whose brightest computed
# drive lands below this threshold cannot say its own color -- it goes
# honestly dark instead of lying in green. Colors with at least one
# channel at or above it keep the classic floor behavior.
STRIP_HUE_HOLDING_DRIVE = 3
# The fidelity floor for colors that are MEANT to be seen. Between
# drives 3 and ~13 the strip has so few PWM steps that a ratio like
# teal's collapses into whatever the rounding leaves (measured live:
# nominal #085240 -- clearly green-dominant -- landed at drives
# (1, 6, 11) and read blue beside the Screen Bar's faithful render;
# "why is the color on the jrbar different from the screenbar",
# 2026-08-21). A color whose NOMINAL intent carries real chroma is
# lifted, in the light domain so the calibrated ratio holds exactly,
# until its peak drive reaches this level. Whisper intents (nominal
# peak below STRIP_CHROMA_INTENT_CODE) keep the honest-black crush --
# the fix for the green-glow arc stays intact.
STRIP_HUE_READABLE_DRIVE = 14
STRIP_CHROMA_INTENT_CODE = 24
# --- the `brightness N` command, which is NOT a colour ----------------------
# The firmware multiplies every drive byte by N/255. Decoding N through the
# sRGB curve like a colour code is right about the PHYSICS and wrong about the
# CONTROL: a perceptual half really is a fifth of the light, but it means the
# bottom third of a 0-100% slider lands in drive codes 1-18 out of 255, and
# below about drive 8 the strip is either black or visibly unstable. Measured
# on the owner's Dot, 2026-09-10 (before this constant existed):
#
#     5% -> 1    10% -> 3    20% -> 8    30% -> 18    50% -> 55
#
# and after (measured the same way on the same Dot):
#
#     5% -> 5    10% -> 7    20% -> 12   30% -> 22   50% -> 58
#
# which is the whole of "if you take it below 90% it just breaks". So the
# perceptual curve stays -- it is what makes a step near the top feel like the
# same step near the bottom -- but it is COMPRESSED into [floor, 255] instead
# of [0, 255]. Every nonzero percentage is then a distinct, lit drive code,
# and the curve is still monotonic and still gamma-shaped.
#
# The floor is the drive at which a colour whose peak channel is full scale
# still emits real light: 255 * 4/255 = 4 drive codes, above
# STRIP_HUE_HOLDING_DRIVE, where the firmware's own rounding stops deciding
# what the LED shows. It is deliberately the SMALLEST floor that clears that
# line -- the strip now reads a touch brighter than the Screen Bar at the
# very bottom of the range (at most 4/255 of full light), and a whisper that
# is slightly too bright is a far smaller error than a whisper that is black.
STRIP_MIN_LIT_BRIGHTNESS_DRIVE = 4

MIN_CHANNEL_GAIN = 0.3
MAX_CHANNEL_GAIN = 1.5
DEFAULT_CHANNEL_GAIN = 1.0
NEUTRAL_CHANNEL_GAINS = (DEFAULT_CHANNEL_GAIN, DEFAULT_CHANNEL_GAIN, DEFAULT_CHANNEL_GAIN)

_HEX_COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")
_BRIGHTNESS_RE = re.compile(r"(?i)\bbrightness[ \t]+(\d{1,3})\b")


def strip_drive_code(code: int, gain: float = 1.0) -> int:
    """One nominal sRGB code -> the byte that makes the strip emit that light.

    This is the whole reconciliation in four lines. Decode the code to the
    light it means, apply the channel's calibration gain to that LIGHT (which
    is what a white balance is a statement about), then encode for the strip's
    own transfer rather than the screen's.

    The gain arithmetic is deliberately unchanged from what the owner tuned
    against: under linear PWM the drive byte *is* the light, so ``light *
    gain`` and the old ``code * gain`` are the same multiply, and at the
    calibration reference (white, every channel at full) this still writes the
    exact byte he matched by eye -- 255 * 1.0 * 0.380417 = 97. What is new is
    that the ratio now holds at *every* level instead of only at full scale:
    drive_green/drive_red is exactly the gain all the way down the fade, which
    is the promise a white balance actually makes.
    """
    try:
        code = int(code)
    except (TypeError, ValueError):
        return 0
    code = max(0, min(255, code))
    if code <= 0:
        return 0
    light = srgb_to_linear(code / 255.0) * max(0.0, float(gain))
    if light <= 0.0:
        return 0
    drive = 255.0 * (light ** (1.0 / STRIP_CODE_TO_LIGHT_EXPONENT))
    return max(STRIP_MIN_LIT_DRIVE, min(255, round(drive)))


def brightness_drive_code(code: int) -> int:
    """A nominal ``brightness N`` -> the byte the firmware should scale by.

    The one function that decides what a brightness percentage MEANS on a
    strip, so nothing else has to guess and nothing can apply it twice.

    ``0`` is off and stays off. Every other level is the sRGB decode of ``N``
    compressed into ``[STRIP_MIN_LIT_BRIGHTNESS_DRIVE, 255]``, so the curve is
    still perceptual, still strictly increasing, and never lands a lit program
    on a drive the firmware renders as black.
    """
    try:
        code = int(code)
    except (TypeError, ValueError):
        return 0
    code = max(0, min(255, code))
    if code <= 0:
        return 0
    if code >= 255:
        return 255
    floor = STRIP_MIN_LIT_BRIGHTNESS_DRIVE
    light = srgb_to_linear(code / 255.0)
    return max(floor, min(255, round(floor + (255.0 - floor) * light)))


def finite_cue_duration_ms(program: str) -> int | None:
    """How long a program moves for, or ``None`` when it loops forever.

    A cue that ends -- ``repeat 8``, or no repeat at all -- stops on whatever
    its last line painted and holds it until something writes again. On the
    strip that reads as "the Pro was left dark"; on a two-LED Dot it reads as
    one LED stuck on a colour nobody can explain. Both need the live status
    program put back, and this is the number that says when.
    """
    from .animation import (
        RepeatStep,
        errors_only,
        loop_duration_ms,
        read_program,
        step_duration_ms,
    )

    if not isinstance(program, str) or not program.strip():
        return None
    try:
        animation, problems = read_program(program)
    except Exception:
        return None
    if errors_only(problems):
        return None
    repeat_at = next(
        (index for index, step in enumerate(animation.steps) if type(step) is RepeatStep),
        None,
    )
    if repeat_at is not None and animation.steps[repeat_at].count is None:
        return None  # an unbounded repeat: it never stops on its own
    if repeat_at is None:
        # A single static paint is not a cue -- it IS the resting state, and
        # nothing has to put anything back after it.
        painted = [step for step in animation.steps if step_duration_ms(step)]
        if len(painted) < 2:
            return None
        total = sum(step_duration_ms(step) for step in animation.steps)
    else:
        loop = loop_duration_ms(animation) or 0
        tail = sum(step_duration_ms(step) for step in animation.steps[repeat_at + 1 :])
        total = loop * int(animation.steps[repeat_at].count) + tail
    return int(total) if total else None


def delivered_brightness(program: str) -> float:
    """What a WRITTEN program actually drives the device at, 0.0-1.0.

    Reads the ``brightness N`` the firmware will obey (the last one wins) out
    of the exact bytes on the device, so ``lights.surfaces.*.brightness``
    reports the hardware rather than the policy that aimed at it. No line at
    all means the firmware's own default, full scale.
    """
    value = 255
    for match in _BRIGHTNESS_RE.finditer(program or ""):
        value = max(0, min(255, int(match.group(1))))
    return value / 255.0


def scale_nominal_brightness(code: int, fraction: float) -> int:
    """A nominal brightness scaled by ``fraction`` of LIGHT, still nominal.

    ``linked_dot_scale`` and every other "this surface runs at a fraction of
    that one" ratio belongs here. Multiplying the CODE looks like the same
    thing and is not: the write boundary decodes the result through sRGB, so
    a 0.3 code multiply arrived at the hardware as 0.067 of the light. This
    scales the light and re-encodes, so the single decode at the write
    boundary lands on exactly the fraction that was asked for.
    """
    code = normalize_brightness(code)
    fraction = max(0.0, min(1.0, float(fraction)))
    if code <= 0 or fraction <= 0.0:
        return 0
    if fraction >= 1.0:
        return code
    light = srgb_to_linear(code / 255.0) * fraction
    return normalize_brightness(round(255.0 * linear_to_srgb(light)))


def _strip_drive_float(code: int, gain: float) -> float:
    """strip_drive_code before rounding/clamping -- the true ratio."""
    code = max(0, min(255, int(code)))
    if code <= 0:
        return 0.0
    light = srgb_to_linear(code / 255.0) * max(0.0, float(gain))
    if light <= 0.0:
        return 0.0
    return 255.0 * (light ** (1.0 / STRIP_CODE_TO_LIGHT_EXPONENT))


def apply_strip_transfer_to_hex(hex_color: str, gains: tuple[float, float, float]) -> str:
    """``strip_drive_code`` over one hex literal, with the fidelity floor."""
    cleaned = hex_color.lstrip("#")
    try:
        channels = (
            int(cleaned[0:2], 16),
            int(cleaned[2:4], 16),
            int(cleaned[4:6], 16),
        )
    except (ValueError, IndexError):
        return hex_color
    floats = [
        _strip_drive_float(value, gain) for value, gain in zip(channels, gains)
    ]
    peak = max(floats)
    if peak <= 0.0:
        return "#000000"
    nominal_peak = max(channels)
    saturated = (
        nominal_peak > 0
        and (nominal_peak - min(channels)) >= nominal_peak * 0.25
    )
    if nominal_peak >= STRIP_CHROMA_INTENT_CODE and saturated:
        # A COLOR meant to be seen: lift the whole triplet, ratio intact,
        # until its hue survives 8-bit PWM quantization. Grays are
        # exempt -- they have no hue to protect, and the white-balance
        # ratio is finest at the unlifted drive.
        if peak < STRIP_HUE_READABLE_DRIVE:
            # The hue is read off the same colour at full strength. sRGB is
            # straight, not curved, near black, so a dimmed colour's own
            # decoded ratio is greyer than the colour: the tail of an orange
            # wave came out mauve.
            full = [
                _strip_drive_float(round(value * 255 / nominal_peak), gain)
                for value, gain in zip(channels, gains)
            ]
            scale = STRIP_HUE_READABLE_DRIVE / max(full)
            floats = [value * scale for value in full]
    elif peak < STRIP_HUE_HOLDING_DRIVE:
        # A whisper: too dim to hold a hue, and not worth lifting -- the
        # die imbalance would paint it green.
        return "#000000"
    red, green, blue = (
        max(STRIP_MIN_LIT_DRIVE, min(255, round(value))) if value > 0.0 else 0
        for value in floats
    )
    return f"#{red:02X}{green:02X}{blue:02X}"


def apply_strip_transfer_to_program(
    program: str, gains: tuple[float, float, float] = NEUTRAL_CHANNEL_GAINS
) -> str:
    """The strip's last step: nominal sRGB program text -> drive bytes.

    Applied once, at the write boundary, on the finished program -- deliberately
    the same shape and the same place as the channel gain it replaces, so
    everything upstream (fade floors and ceilings, resting glow, idle dimming,
    night warmth, relay phase) keeps operating on nominal colours that mean
    what the Colors window says they mean.

    The ``brightness`` command is rewritten too, and it has to be: the firmware
    multiplies the drive bytes by ``N/255``, so on this surface brightness is a
    scale on LIGHT, while the Screen Bar's engine multiplies the encoded code.
    Decoding N as well is what makes "half brightness" the same amount of dim
    on both surfaces instead of 50% on one and 21% on the other. (sRGB is very
    nearly a power law, so decoding the colour and the scalar separately gives
    the same product as decoding once at the end, to within a rounding step.)
    """
    program = _HEX_COLOR_RE.sub(
        lambda match: apply_strip_transfer_to_hex(match.group(0), gains), program
    )
    return _BRIGHTNESS_RE.sub(
        lambda match: f"brightness {brightness_drive_code(int(match.group(1)))}", program
    )


def apply_strip_transform_to_program(
    program: str,
    *,
    resting_glow: float,
    gains: tuple[float, float, float],
) -> str:
    """The whole write boundary for a physical strip, in the one order
    that is right: resting glow first -- the ember is a nominal colour and
    the transfer should shape it like any other -- then the surface
    transfer, which carries the channel gains and decodes ``brightness N``
    into the light domain.

    ``AgentLedController._for_strip``, the battery display, and the
    calibration preview all produce device bytes through this one helper so
    a colour cannot drift between display modes, and so what the
    calibration sheet previews is exactly what ``apply_calibration`` will
    write afterwards.
    """
    program = apply_resting_glow_to_program(program, resting_glow)
    return apply_strip_transfer_to_program(program, gains)


# --- What the strip actually EMITS --------------------------------------------
# Two separate things dim a program on the strip, and until 2026-10-07 each
# guarded its own half: the colour bytes (the hue-readable lift in
# apply_strip_transfer_to_hex) and the ``brightness N`` scalar (the ambient
# visibility floor in brightness_policy). The firmware multiplies them, so a
# programme with a modest colour peak (a working roll painted at the Colors
# window's 50% ceiling, a blended pair, a turn-length ember) under the floor's
# ``brightness 16`` reached the die at 24 * 16 / 255 = 1.5 drive codes. At that
# level every channel rounds to the same one or two codes and the green die's
# extra efficiency decides the hue: the owner's "the SidePulse has been green
# all night even though agents are working". Done, Ask and Failed were fine
# (11-16 codes) only because their colours happen to be brighter, so working
# read as idle while the quiet states shouted.
#
# This is the missing guard on the PRODUCT. A state a person is meant to read
# is lifted, through the brightness scalar alone (the colour ratios the
# program was authored with stay exact), until its brightest channel emits at
# least the drive-12 visibility target that brightness_policy's floor was
# written for. Explicit zero stays zero, and a program with no brightness line
# is already at full scale and has nothing left to lift.
STRIP_VISIBLE_EMISSION_DRIVE = 12
# Idle is a whisper by design, so it is only held at the level where a colour
# still has a hue (STRIP_HUE_HOLDING_DRIVE), never made a signal.
STRIP_IDLE_EMISSION_DRIVE = STRIP_HUE_HOLDING_DRIVE


def emitted_peak_drive(program: str) -> float:
    """The brightest channel the firmware would drive for this program.

    The program's largest colour byte times the ``brightness`` it obeys (the
    last one wins; none means full scale), on the 0-255 drive scale. Zero for
    a program that paints nothing or is switched off by ``brightness 0``.
    """
    text = program or ""
    peak = 0
    for match in _HEX_COLOR_RE.finditer(text):
        digits = match.group(0)[1:]
        peak = max(peak, int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16))
    if peak <= 0:
        return 0.0
    level = 255
    for match in _BRIGHTNESS_RE.finditer(text):
        level = max(0, min(255, int(match.group(1))))
    return peak * level / 255.0


def lift_emission_to_floor(program: str, floor: float) -> str:
    """Raise a program's ``brightness`` until it emits at least ``floor``.

    Applied to the finished drive bytes, after the strip transfer. Only the
    scalar moves, so every colour ratio is exactly the one authored. Left
    alone: a program that already emits the floor, one switched off with
    ``brightness 0``, one that paints nothing, and one with no brightness line
    (full scale: nothing is left to raise).
    """
    text = program or ""
    matches = list(_BRIGHTNESS_LINE_RE.finditer(text))
    if not matches:
        return program
    level = max(0, min(255, int(matches[-1].group(2))))
    if level <= 0:
        return program
    emitted = emitted_peak_drive(text)
    if emitted <= 0.0 or emitted >= float(floor):
        return program
    peak = emitted * 255.0 / level
    wanted = min(255, int(math.ceil(float(floor) * 255.0 / peak)))
    if wanted <= level:
        return program
    last = matches[-1]
    return f"{text[: last.start(2)]}{wanted}{text[last.end(2) :]}"


#: The display states a person reads off the strip and so must be visible:
#: Working is told from Done by motion and hue, and neither survives a drive
#: of one or two codes.
_VISIBLE_EMISSION_STATES = frozenset(
    {
        LedDisplayState.WORKING,
        LedDisplayState.ASK,
        LedDisplayState.DONE,
        LedDisplayState.FAILED,
    }
)


def emission_floor_for_state(state: LedDisplayState | None) -> float | None:
    """The emission floor a display state is held to, or ``None`` for none."""
    if state is None:
        return None
    if state in _VISIBLE_EMISSION_STATES:
        return float(STRIP_VISIBLE_EMISSION_DRIVE)
    if state is LedDisplayState.IDLE:
        return float(STRIP_IDLE_EMISSION_DRIVE)
    return None


def normalize_channel_gain(value: float | None) -> float:
    if value is None:
        return DEFAULT_CHANNEL_GAIN
    try:
        value = float(value)
    except (TypeError, ValueError):
        return DEFAULT_CHANNEL_GAIN
    return max(MIN_CHANNEL_GAIN, min(MAX_CHANNEL_GAIN, value))



def strip_transfer_metadata(
    channel_gains: tuple[float, float, float] = NEUTRAL_CHANNEL_GAINS,
    display_channel_gains: tuple[float, float, float] = NEUTRAL_CHANNEL_GAINS,
) -> dict[str, object]:
    """The transfer a display applies after sampling strip drive colors."""
    def bounded(values: tuple[float, float, float]) -> list[float]:
        result = []
        for value in values:
            try:
                value = float(value)
            except (TypeError, ValueError):
                value = DEFAULT_CHANNEL_GAIN
            result.append(normalize_channel_gain(value) if math.isfinite(value) else DEFAULT_CHANNEL_GAIN)
        return result

    return {
        "channel_gains": bounded(channel_gains),
        "display_channel_gains": bounded(display_channel_gains),
        "code_to_light_exponent": STRIP_CODE_TO_LIGHT_EXPONENT,
    }

def apply_channel_gain_to_hex(hex_color: str, gains: tuple[float, float, float]) -> str:
    """Scale a hex color's channels independently by ``(red, green, blue)``
    gain factors -- a per-*channel* correction, unlike scale_hex_brightness's
    single uniform fraction. Used to compensate for a specific physical
    LED's own die imbalance (commonly an over-bright green die) so a color
    reads perceptually closer to its intended hue on that hardware, without
    changing the "true" hex value shown anywhere in the UI.

    A plain multiply on the code, exactly as the owner tuned it. Under the
    strip's linear PWM the drive byte IS the light, so this multiply already
    lands in the right domain and the stored 0.38 is a correct linear-light
    white balance -- see strip_drive_code, which keeps this same arithmetic and
    only fixes what the code means before it gets here.

    Kept encoded-domain and unchanged on purpose. This function is still the
    Screen Bar's write boundary (its on-screen engine multiplies the encoded
    code, unlike the strip's linear PWM), and a surface that has no die
    imbalance to correct must not have this applied at all -- see the Screen
    Bar note in strip_drive_code's module comment. Physical strips take the
    sRGB/light-domain strip transfer instead, battery display included, so
    one colour reads the same in every display mode.
    """
    cleaned = hex_color.lstrip("#")
    try:
        red = int(cleaned[0:2], 16)
        green = int(cleaned[2:4], 16)
        blue = int(cleaned[4:6], 16)
    except (ValueError, IndexError):
        return hex_color
    red_gain, green_gain, blue_gain = gains

    def channel(value: int, gain: float) -> int:
        return max(0, min(255, round(value * gain)))

    return f"#{channel(red, red_gain):02X}{channel(green, green_gain):02X}{channel(blue, blue_gain):02X}"


def apply_resting_glow_to_program(program: str, fraction: float) -> str:
    """Replaces every fully-dark token (the word `off`, the literal
    #000000) with a faint gray ember so unlit LEDs stay barely visible
    -- "the dots appear more physical". Applied per device, BEFORE
    channel gains so calibration shapes the ember too. fraction <= 0 is
    a no-op (classic full dark)."""
    if fraction <= 0.004:
        return program
    level = max(1, min(90, round(255 * fraction)))
    glow_hex = f"#{level:02X}{level:02X}{level:02X}"
    import re as _re

    program = program.replace("#000000", glow_hex)
    return _re.sub(r"\boff\b", glow_hex, program)


def apply_channel_gain_to_program(program: str, gains: tuple[float, float, float]) -> str:
    """Rewrites every literal ``#RRGGBB`` color in a rendered LED DSL
    program through apply_channel_gain_to_hex, leaving everything else
    (durations, easings, delays, ``off``, ``repeat``, ``brightness N``)
    untouched. This is intentionally a post-processing pass over the final
    program text rather than a change to how colors.py/led_status.py
    compute colors -- it applies uniformly to every blend mode and
    animation style without needing to touch any of that rendering logic,
    and callers that don't want it (the Screen Bar's on-screen preview,
    which has no hardware LED die to compensate for) simply never call it.
    """
    if gains == NEUTRAL_CHANNEL_GAINS:
        # Fast path: skip the regex pass entirely when there's nothing to
        # correct, so the common (uncalibrated) case is byte-identical to
        # before this existed -- no risk to the write-dedup logic that
        # compares against the exact previously-written string.
        return program
    return _HEX_COLOR_RE.sub(lambda match: apply_channel_gain_to_hex(match.group(0), gains), program)


def _pulse_floor_color(color: str, floor: float) -> str:
    if floor <= 0.0:
        return "off"
    return scale_hex_brightness(color, floor)


def _pulse_ceiling_color(color: str, ceiling: float) -> str:
    if ceiling >= 1.0:
        return color
    return scale_hex_brightness(color, ceiling)


# Animation styles selectable per mode (Idle/Working/Ask -- Done stays a
# fixed solid color, there's nothing to animate there). Each is built from
# the same LEDS.LED DSL primitives (pulse/roll/none easing), just recombined
# differently, rather than adding new device-side capability.
ANIMATION_STYLE_PULSE = "pulse"
ANIMATION_STYLE_ROLL = "roll"
ANIMATION_STYLE_SOLID = "solid"
ANIMATION_STYLE_BLINK = "blink"
ANIMATION_STYLE_CHOICES = (
    ANIMATION_STYLE_PULSE,
    ANIMATION_STYLE_ROLL,
    ANIMATION_STYLE_SOLID,
    ANIMATION_STYLE_BLINK,
)

_STATE_DURATION_TEXT: dict[LedDisplayState, str] = {
    LedDisplayState.IDLE: "6s",
    LedDisplayState.ASK: "1.6s",
    LedDisplayState.WORKING: "760ms",
}

# Numeric (ms) companion to _STATE_DURATION_TEXT, used only to scale the
# settle transition below -- kept separate so the DSL text above stays
# hand-readable.
_STATE_DURATION_MS: dict[LedDisplayState, int] = {
    LedDisplayState.IDLE: 6000,
    LedDisplayState.ASK: 1600,
    LedDisplayState.WORKING: 760,
}

# Every loop needs exactly one "return to the resting color" line so a fresh
# write (the device always starts a new program from the *current* visible
# color) has a known baseline to pulse from -- see settle_duration_ms()'s
# docstring for why this must never be a bare, un-eased color assignment.
# The idle breath, tuned to Apple's own sleep light rather than a sine:
# the patent (US6658577B2) chose the resting human breath rate on
# purpose, and the measured curve on a real MacBook is ASYMMETRIC --
# inhale faster than exhale, with a dark dwell between breaths, at
# ~11-12 cycles/min. A symmetric 6s sinusoid (10/min, no dwell) is
# precisely what read as "mechanical" here for four versions.
IDLE_BREATH_APPROACH_MS = 160
IDLE_BREATH_INHALE_MS = 1900
IDLE_BREATH_EXHALE_MS = 2550
IDLE_BREATH_DWELL_MS = 850

# First light: the startup chime's job, done with light -- one soft
# white cycle of the same asymmetric breath, then live status takes
# over. Finite, ends dark, expressive exactly once (2026-08-26).
FIRST_LIGHT_WHITE = "#6E7278"
FIRST_LIGHT_SECONDS = (
    IDLE_BREATH_APPROACH_MS + IDLE_BREATH_INHALE_MS + IDLE_BREATH_EXHALE_MS
) / 1000.0


def first_light_program() -> str:
    return "\n".join(
        [
            f"off {IDLE_BREATH_APPROACH_MS}ms cosine",
            f"{FIRST_LIGHT_WHITE} {IDLE_BREATH_INHALE_MS}ms cosine",
            f"off {IDLE_BREATH_EXHALE_MS}ms cosine",
        ]
    )


SETTLE_MIN_MS = 40
SETTLE_MAX_MS = 160
SETTLE_FRACTION = 0.12


def settle_duration_ms(reference_ms: int) -> int:
    """Duration for a loop's one-time-per-cycle "return to rest" line.

    Two failure modes to avoid, both of which read as the animation
    "stopping" rather than breathing smoothly:

    1. A bare, no-duration color assignment (the DSL's implicit ``none``,
       one 60Hz frame) is an instant, un-eased snap. Once steady-state, it's
       invisible (already at rest, no color change) -- but the very moment
       a real status change interrupts a pulse mid-breath, the device's
       "resume from current visible color" behavior means this line makes
       that interruption an abrupt jump-cut instead of a smooth ease.
    2. A *fixed* settle duration (e.g. a flat 160ms) is fine for a lazy 6s
       idle breathe, but becomes a large fraction of dead time on a fast,
       user-configured Round-Robin/Cycle speed (down to 300ms per cycle) --
       every loop pauses flat at the floor for nearly half the cycle.

    Scaling the settle time to the animation's own duration (capped to a
    sensible range) keeps it long enough to read as a soft cosine ease, but
    never long enough to dominate a fast cycle.
    """
    return max(SETTLE_MIN_MS, min(SETTLE_MAX_MS, round(reference_ms * SETTLE_FRACTION)))


def _render_full_strip(
    style: str,
    state: LedDisplayState,
    color: str,
    *,
    led_count: int,
    floor: float,
    ceiling: float,
    dot_travel: str | None = None,
) -> str:
    """Renders one mode's full-strip animation in the requested style.
    ``color`` is the mode's own configured color (unscaled) -- floor/ceiling
    scaling is applied here, per style, not by the caller. ``dot_travel`` is
    how a roll moves on two LEDs (``DeviceDisplaySetting.dot_travel_style``)."""
    peak = _pulse_ceiling_color(color, ceiling)
    duration = _STATE_DURATION_TEXT[state]

    if style == ANIMATION_STYLE_SOLID:
        return peak
    if style == ANIMATION_STYLE_BLINK:
        floor_color = _pulse_floor_color(color, floor)
        return "\n".join([f"{peak} {duration} none", f"{floor_color} {duration} none", "repeat"])
    if style == ANIMATION_STYLE_ROLL:
        return rolling_program(peak, led_count=led_count, floor=floor, dot_travel=dot_travel)
    # Default: pulse. The settle line eases to the floor rather than
    # snapping to it -- see settle_duration_ms().
    floor_color = _pulse_floor_color(color, floor)
    if state is LedDisplayState.IDLE:
        # The asymmetric breath (constants above): approach, inhale,
        # slower exhale, dwell. One cycle is ~5.46s, ~11 breaths/min.
        return "\n".join(
            [
                f"{floor_color} {IDLE_BREATH_APPROACH_MS}ms cosine",
                f"{peak} {IDLE_BREATH_INHALE_MS}ms cosine",
                f"{floor_color} {IDLE_BREATH_EXHALE_MS}ms cosine",
                f"{floor_color} {IDLE_BREATH_DWELL_MS}ms none",
                "repeat",
            ]
        )
    settle_ms = settle_duration_ms(_STATE_DURATION_MS[state])
    settle_line = f"{floor_color} {settle_ms}ms cosine"
    return "\n".join([settle_line, f"{peak} {duration} pulse", "repeat"])


# A brief one-shot twinkle-then-bloom flourish for settling into Done,
# instead of an instant snap to the solid color -- see
# _done_celebration_program. Timings are fixed (not user/speed-scaled like
# the breathing loops) since this only ever plays once, not repeatedly.
DONE_CELEBRATION_SETTLE_MS = 90
DONE_CELEBRATION_STEP_MS = 45
DONE_CELEBRATION_FLASH_MS = 135
DONE_CELEBRATION_PAUSE_MS = 70
DONE_CELEBRATION_BLOOM_MS = 280
# The celebration is the completion signal; holding the strip lit afterwards
# read as an agent still wanting something. The bloom now basks briefly at
# the done colour and then fades out -- the ledger, not the periphery,
# carries "ready for review".
DONE_CELEBRATION_BASK_MS = 1400
DONE_CELEBRATION_FADE_MS = 900
# The crest: the bloom overshoots its final color once and settles back
# -- the Face ID checkmark's physics, not a linear arrive-and-stop.
# Expressive exactly once, then quiet.
DONE_CELEBRATION_CREST_MS = 240
DONE_CELEBRATION_CREST_SETTLE_MS = 200
# Blend toward white, not multiply: the default done green already has
# a saturated channel at 255, so a multiplicative overdrive changed
# nothing and the crest was invisible exactly where it mattered most
# (tuned 2026-08-27). An 18% white blend brightens every hue visibly
# while keeping its identity.
DONE_CELEBRATION_CREST_BLEND = 0.18


def _crest_color(hex_color: str, blend: float = DONE_CELEBRATION_CREST_BLEND) -> str:
    """Lift a color toward white by ``blend`` for one luminous crest."""
    cleaned = hex_color.lstrip("#")
    try:
        channels = [int(cleaned[i : i + 2], 16) for i in (0, 2, 4)]
    except (ValueError, IndexError):
        return hex_color
    return "#" + "".join(
        f"{min(255, round(value + (255 - value) * blend)):02X}" for value in channels
    )


def _done_celebration_program(done_color: str, led_count: int) -> str:
    """A twinkle sweeps once across the strip, briefly flashes off, blooms
    up to the done colour, basks for a moment, then fades to dark and rests
    there -- no "repeat" line, so once played the device simply holds the
    final (dark) state. Safe to dedup against (the controllers compare the
    fully rendered program string), so the twinkle plays exactly once per
    transition into Done, never on an unchanged re-render.
    """
    count = max(1, int(led_count))
    # The twinkle is a `pulse` per LED, three steps wide, not a hard `none`
    # flash: at 45 ms steps the bumps overlap by two thirds, so the spark
    # travels the strip as one crest instead of eight separate hard taps
    # (the old shape jumped a whole strip-width of luminance between two
    # frames, which is exactly what "doesn't look smooth" means).
    segments = [
        f"{index}:{done_color} {DONE_CELEBRATION_FLASH_MS}ms pulse"
        + (f" {index * DONE_CELEBRATION_STEP_MS}ms" if index else "")
        for index in range(count)
    ]
    return "\n".join(
        [
            f"off {DONE_CELEBRATION_SETTLE_MS}ms cosine",
            "; ".join(segments),
            f"off {DONE_CELEBRATION_PAUSE_MS}ms cosine",
            f"{done_color} {DONE_CELEBRATION_BLOOM_MS}ms cosine",
            f"{_crest_color(done_color)} {DONE_CELEBRATION_CREST_MS}ms cosine",
            f"{done_color} {DONE_CELEBRATION_CREST_SETTLE_MS}ms cosine",
            f"{done_color} {DONE_CELEBRATION_BASK_MS}ms none",
            f"off {DONE_CELEBRATION_FADE_MS}ms cosine",
        ]
    )


def program_for_display_state(
    state: LedDisplayState,
    *,
    led_count: int = 8,
    brightness: float = 255,
    idle_color: str = IDLE_DIM,
    ask_color: str = ASK_AMBER,
    done_color: str = DONE_GREEN,
    working_color: str = WORKING_CYAN,
    error_color: str = ERROR_RED,
    idle_floor: float = 0.0,
    idle_ceiling: float = 1.0,
    ask_floor: float = 0.0,
    ask_ceiling: float = 1.0,
    working_floor: float = 0.0,
    working_ceiling: float = 1.0,
    idle_style: str = ANIMATION_STYLE_PULSE,
    ask_style: str = ANIMATION_STYLE_PULSE,
    working_style: str = ANIMATION_STYLE_ROLL,
    done_celebrate: bool = False,
    dot_travel: str | None = None,
) -> str:
    """Render the LED program for one display state.

    The five ``*_color`` keyword arguments default to this module's original
    hardcoded constants, so every existing caller (and Classic blend mode in
    colors.py) keeps producing byte-identical output -- except a FAILED
    render, which now defaults to ERROR_RED instead of reusing ask_color.
    Passing a different
    color lets colors.py reuse this same animation shape (pulse/roll/solid)
    for customized mode colors and per-agent single-block rendering, instead
    of duplicating the animation logic.

    The ``*_floor``/``*_ceiling`` arguments (0.0-1.0, default 0.0/1.0) let a
    pulse breathe between two brightness fractions of its own color instead
    of always swinging fully off-to-on -- e.g. floor=0.01, ceiling=0.5 pulses
    gently between 1% and 50% instead of 0% and 100%. Defaults reproduce
    today's exact off-to-full pulse.

    The ``*_style`` arguments (default idle/ask=pulse, working=roll --
    today's exact behavior) select the animation shape itself: pulse
    (breathe between floor and ceiling), roll (per-LED staggered chase, the
    original Working behavior), solid (steady, no animation), or blink
    (hard on/off snap between floor and ceiling, no easing). Done has no
    style parameter of its own (there's nothing to fade between -- it's
    always the solid done_color at rest) but does take done_celebrate: when
    True, a one-shot twinkle-then-bloom flourish plays on the way to that
    same solid color instead of an instant snap (see
    _done_celebration_program). Defaults to False, reproducing today's
    exact plain-solid-color output.

    ``dot_travel`` is how a roll moves on a two-LED device: ``wipe`` (the
    default) or ``crossfade`` (``motion_shapes.dot_travel_tail``). It changes
    nothing on a longer strip.
    """
    if state == LedDisplayState.IDLE:
        return apply_brightness(
            _render_full_strip(
                idle_style,
                state,
                idle_color,
                led_count=led_count,
                floor=idle_floor,
                ceiling=idle_ceiling,
                dot_travel=dot_travel,
            ),
            brightness,
        )
    if state == LedDisplayState.ASK:
        return apply_brightness(
            _render_full_strip(
                ask_style,
                state,
                ask_color,
                led_count=led_count,
                floor=ask_floor,
                ceiling=ask_ceiling,
                dot_travel=dot_travel,
            ),
            brightness,
        )
    if state == LedDisplayState.DONE:
        if done_celebrate:
            return apply_brightness(_done_celebration_program(done_color, led_count), brightness)
        # Without the flourish there is still no held light: completion is a
        # finite cue, and a lit strip after it read as a phantom ask.
        return "off"
    if state == LedDisplayState.FAILED:
        # Failure stays visible after its finite two-pulse cue without
        # becoming the persistent Ask animation. It has its own colour --
        # this used to render in ask_color, which made "it broke" and "it
        # needs you" the same light everywhere the strip was the only thing
        # you looked at.
        return apply_brightness(error_color, brightness)
    if state == LedDisplayState.WORKING:
        return apply_brightness(
            _render_full_strip(
                working_style,
                state,
                working_color,
                led_count=led_count,
                floor=working_floor,
                ceiling=working_ceiling,
                dot_travel=dot_travel,
            ),
            brightness,
        )
    raise ValueError(f"Unknown LED display state: {state}")


def display_state_for_projection(projection, active_signal=None) -> LedDisplayState:
    """Map shared projection semantics to one renderer state."""
    from .attention import LifecycleMode, SignalKind

    if active_signal is not None and active_signal.signal.kind is SignalKind.FAILURE:
        return LedDisplayState.FAILED
    return {
        LifecycleMode.IDLE: LedDisplayState.IDLE,
        LifecycleMode.ACTIVE: LedDisplayState.WORKING,
        LifecycleMode.WAITING: LedDisplayState.ASK,
        LifecycleMode.COMPLETED_RECENTLY: LedDisplayState.DONE,
        LifecycleMode.FAILED_VISIBLE: LedDisplayState.FAILED,
        LifecycleMode.UNKNOWN: LedDisplayState.IDLE,
    }[projection.lifecycle_mode]


def failure_signal_program(
    color: str,
    active_signal,
    *,
    brightness: float = 255,
    led_count: int = 8,
) -> str:
    """Render the active failure's exact finite cycles, then steady failure."""
    from .signals import PATTERN_DOUBLE_BLINK, SignalStyle

    repetitions = min(2, max(1, int(active_signal.signal.repetitions)))
    cycle_seconds = max(
        0.001,
        (active_signal.ends_at - active_signal.started_at) / repetitions,
    )
    style = SignalStyle(
        color,
        PATTERN_DOUBLE_BLINK,
        cycle_seconds,
        1.0,
        finite_repetitions=repetitions,
    ).normalized()
    cycle_ms = max(1, round(style.speed_seconds * 1000.0))
    flash_ms = max(1, round(cycle_ms * 17 / 30))
    gap_ms = max(1, cycle_ms - flash_ms)
    cycle = (
        f"{style.color} {flash_ms}ms cosine\n"
        f"off {gap_ms}ms cosine"
    )
    body = "\n".join([cycle] * repetitions + [style.color])
    return apply_brightness(body, normalize_brightness(brightness) * style.intensity)


def rolling_program(
    color: str, *, led_count: int = 8, floor: float = 0.0, dot_travel: str | None = None
) -> str:
    """The Working relay: a breath travelling down the strip.

    Retuned 2026-08-20 from 760ms/95ms ("skittish, almost glitchy") to a
    slow travelling swell -- these lights are meant to read as small art
    pieces breathing beside the work, not as activity spinners.

    Rebuilt 2026-09-10 on ``roll`` after sampling the firmware: eight
    overlapping ``pulse`` segments all have to die before their line can end,
    so the old relay was a wave that swept across and then blinked the whole
    strip dark before starting again ("blinks so much it doesn't look
    smooth"). ``roll`` crossfades between the shifted states, so a painted
    head-and-tail profile circulates with no seam at all -- and it costs a
    quarter of the bytes, so several laps fit and even the once-per-set
    profile repaint is amortised away.

    On two LEDs the relay travels the way the Dot's Travel row says
    (``dot_travel``: the wipe by default, or the older crossfade), exactly
    as a chosen travelling motion does there.
    """
    from . import motion_shapes as shapes

    count = max(2, min(8, int(led_count)))
    # 250 ms per LED. The roll interpolates linearly in the firmware's drive
    # codes, so the crest's steepest step is set by how long it spends between
    # neighbours; at 200 ms it was measurably the harshest frame-to-frame move
    # in the whole vocabulary, and this is meant to be the calm one.
    lap_ms = 2200 if count <= 2 else 250 * count
    tail = shapes.dot_travel_tail(dot_travel) if count <= 2 else shapes.CHASE_TAIL
    lines = shapes.travelling_wave(
        color,
        led_count=count,
        lap_ms=lap_ms,
        tail=tail,
        laps=shapes.MAX_PROGRAM_LINES // 3,
        floor=floor,
    )
    return "\n".join([*lines, "repeat"])


def write_mode_to_leds(
    mode: AgentMode,
    *,
    device_path: Path | None = None,
    file_name: str = DEFAULT_FILE_NAME,
    dry_run: bool = False,
    brightness: float = 255,
    channel_gains: tuple[float, float, float] = NEUTRAL_CHANNEL_GAINS,
) -> LedStatusWrite:
    target = resolve_target_path(device_path=device_path, file_name=file_name)
    state = display_state_for_mode(mode)
    program = program_for_display_state(
        state,
        led_count=led_count_for_target(target),
        brightness=brightness,
    )
    program = apply_strip_transfer_to_program(program, channel_gains)
    written_target = write_led_program(
        program,
        device_path=target,
        file_name=file_name,
        dry_run=dry_run,
        preserve_existing_inode=not dry_run,
    )
    return LedStatusWrite(
        state=state,
        target=written_target,
        program=program,
        changed=True,
    )


def normalized_device_name(name: str) -> str:
    return "".join(char for char in name.lower() if char.isalnum())


def normalize_brightness(value: float | None) -> int:
    if value is None:
        return 255
    return max(0, min(255, int(round(float(value)))))


def brightness_percent(value: float | None) -> int:
    return round(normalize_brightness(value) / 255 * 100)


def quota_runway_program(
    fraction_left: float,
    *,
    led_count: int = 8,
    brightness: float = 255,
    color: str = "#10A37F",
) -> str:
    """Remaining quota headroom as a static left-anchored fill -- the
    honest shape for a slow-moving number (no trickle, no motion). Same
    indexed-fill body keeps the invariant that unlit segments are
    #000000, never `off` (firmware parse law)."""
    fraction_left = max(0.0, min(1.0, float(fraction_left)))
    filled = fraction_left * max(1, led_count)
    stripped = color.lstrip("#")
    red, green, blue = (int(stripped[i : i + 2], 16) for i in (0, 2, 4))
    segments = []
    for index in range(led_count):
        level = max(0.0, min(1.0, filled - index))
        if level <= 0.0:
            segments.append(f"{index}:#000000 60000ms linear")
            continue
        lit = scale_hex_brightness(
            f"#{red:02X}{green:02X}{blue:02X}", level * (brightness / 255.0)
        )
        segments.append(f"{index}:{lit} 60000ms linear")
    return "\n".join(["; ".join(segments), "repeat"])


#: The three travelling signal patterns and the profile each one carries.
_SIGNAL_TAILS = {
    "sweep": "CHASE_TAIL",
    "ripple": "TIDE_TAIL",
    "comet": "COMET_TAIL",
}


def _travelling_signal(
    hex_color: str,
    speed_ms: int,
    led_count: int,
    *,
    shapes_tail: str,
) -> str:
    """One circulating signal cue, sized so a finite cue keeps its length."""
    from . import motion_shapes as shapes

    tail = getattr(shapes, _SIGNAL_TAILS[shapes_tail])
    lap_ms = min(65535, max(1, int(speed_ms)))
    lines = shapes.travelling_wave(
        hex_color,
        led_count=led_count,
        lap_ms=lap_ms,
        tail=tail,
        laps=1,
        lead_ms=shapes.ROLL_LEAD_MS,
    )
    return "\n".join([*lines, "repeat"])


def style_to_program(
    style,
    brightness: float = 255,
    *,
    color: str | None = None,
    led_count: int = 8,
) -> str:
    """The Signal Engine's ONE renderer: any SignalStyle -> device DSL.
    ``color`` overrides the style's own (the notification signal passes
    the notifying app's color). Every pattern emits whole-bar lines
    except sweep (indexed chase); all durations/delays stay within the
    firmware's 65535ms cap and the 512B/20-line program limits at every
    legal speed (asserted by tests)."""
    style = style.normalized()
    hex_color = color or style.color
    speed_ms = max(1, round(style.speed_seconds * 1000.0))
    effective = normalize_brightness(brightness) * style.intensity

    if style.pattern == "breathe":
        body = f"off 400ms cosine\n{hex_color} {speed_ms}ms pulse\nrepeat"
    elif style.pattern == "blink":
        # A SQUARE, and the only shape here with no easing at all. It used
        # to be `cosine` on both halves, which is a triangle -- measured
        # through the firmware, a cosine blink and a breathe are the same
        # smooth bump at different ratios, so "blink" was a second name for
        # "breathe" rather than its own signal. Hard edges are the whole
        # point of the word, and they are what a dichromat can still read
        # when the hue is gone.
        flash = max(1, round(speed_ms * 17 / 30))
        gap = max(1, round(speed_ms * 13 / 30))
        body = "\n".join([f"{hex_color} {flash}ms none\noff {gap}ms none"] * 3)
    elif style.pattern == "double-blink":
        # A KNOCK: two hard taps close together, then a rest that is half
        # the cycle. It used to be literally `blink` truncated to two
        # cycles -- byte-for-byte the same two lines, so a knock and a
        # blink were indistinguishable in a still frame AND in motion until
        # the third flash that never came. The rest is what makes it a
        # knock: rap-rap, pause.
        tap = max(1, round(speed_ms / 6))
        rest = max(1, speed_ms - 3 * tap)
        body = (
            f"{hex_color} {tap}ms none\noff {tap}ms none\n"
            f"{hex_color} {tap}ms none\noff {rest}ms none"
        )
    elif style.pattern == "solid":
        body = hex_color
    elif style.pattern == "sweep":
        # A travelling swell. Rebuilt on `roll` (2026-09-10): eight
        # overlapping `pulse` segments cannot outlive their own line, so the
        # old sweep lit the strip across and then blanked it to start again.
        # A rolled profile crossfades between the shifted states, so the
        # crest simply keeps going.
        body = _travelling_signal(hex_color, speed_ms, led_count, shapes_tail="sweep")
    elif style.pattern == "ripple":
        # A broad swell through a strip that never goes dark -- the on-screen
        # twin of Relay's chase.
        body = _travelling_signal(hex_color, speed_ms, led_count, shapes_tail="ripple")
    elif style.pattern == "comet":
        # A short bright head racing the strip with a long dim tail.
        body = _travelling_signal(hex_color, speed_ms, led_count, shapes_tail="comet")
    elif style.pattern == "sparkle":
        # Deterministic scatter (a fixed co-prime offset per LED, so it
        # renders identically everywhere) of short soft twinkles.
        from . import motion_shapes as shapes

        lines = shapes.scatter(
            hex_color,
            "#000000",
            led_count=led_count,
            cycle_ms=speed_ms,
            spark_fraction=0.22,
            seed=5,
        )
        body = "\n".join([*lines, "repeat"])
    elif style.pattern == "heartbeat":
        # LUB-dub. Three things make this a heartbeat rather than a third
        # spelling of blink, and the old version had none of them:
        #
        #   * each beat is a `pulse`, so it rises AND falls inside its own
        #     duration -- a thump. The old one ramped up with `cosine` and
        #     then held until the line ended, so beat two was a 180ms rise
        #     followed by a 520ms fade: a long sigh, not a beat.
        #   * the rest is a flat `none` hold at dark. A cosine rest is a
        #     decay, and a decay is indistinguishable from the beat it is
        #     decaying from.
        #   * the second beat is dimmer than the first. Two equal taps is a
        #     knock; unequal ones are a pulse you can feel.
        thump = max(1, round(speed_ms * 0.14))
        gap = max(1, round(speed_ms * 0.10))
        rest = max(1, speed_ms - 2 * thump - gap)
        dub = scale_hex_brightness(hex_color, 0.55)
        body = (
            f"{hex_color} {thump}ms pulse\noff {gap}ms none\n"
            f"{dub} {thump}ms pulse\noff {rest}ms none\nrepeat"
        )
    else:  # pragma: no cover - normalized() forbids this
        body = hex_color
    if style.finite_repetitions is not None and any(
        line.strip() == "repeat" for line in body.splitlines()
    ):
        body = "\n".join(
            [
                *(line for line in body.splitlines() if line.strip() != "repeat"),
                hex_color,
            ]
        )
    return apply_brightness(body, effective)


def notification_blink_program(color: str, brightness: float = 255) -> str:
    """The notification signal's DEFAULT style (app color override)
    through the one renderer."""
    from .signals import DEFAULT_SIGNAL_STYLES, SIGNAL_NOTIFICATION

    return style_to_program(
        DEFAULT_SIGNAL_STYLES[SIGNAL_NOTIFICATION], brightness, color=color
    )


_BRIGHTNESS_LINE_RE = re.compile(r"(?im)^([ \t]*)brightness[ \t]+(\d{1,3})[ \t]*$")


def fold_brightness(program: str, cap: float = 255) -> str:
    """A device's brightness cap applied to a program, by one rule.

    Every authored ``brightness M`` becomes ``round(M * N / 255)``, and a
    program with none gets ``brightness N`` in front -- only when N is below
    full scale. The strip used to stack ``brightness N`` in front of the
    author's own line, and the firmware obeys the LAST one, so a custom
    ``brightness 255`` escaped "Maximum brightness" entirely; the Dot
    deleted authored lines instead, so one program read differently on the
    two devices. Ported from upstream #38, identically for both. Nominal
    codes are close to a power law of light, so the product of two codes is
    the product of their light to within a few codes.
    """
    value = normalize_brightness(cap)
    if _BRIGHTNESS_LINE_RE.search(program or ""):
        return _BRIGHTNESS_LINE_RE.sub(
            lambda match: (
                f"{match.group(1)}brightness "
                f"{int(round(min(255, int(match.group(2))) * value / 255.0))}"
            ),
            program,
        )
    if value >= 255:
        return program
    return f"brightness {value}\n{program}"


def scale_program_brightness(program: str, fraction: float) -> str:
    """Every brightness line scaled by ``fraction`` of LIGHT
    (``scale_nominal_brightness``), or one in front when there is none:
    ``linked_dot_scale`` applied to a program that already carries the
    strip's brightness policy."""
    fraction = max(0.0, min(1.0, float(fraction)))
    if fraction >= 1.0:
        return program
    if _BRIGHTNESS_LINE_RE.search(program or ""):
        return _BRIGHTNESS_LINE_RE.sub(
            lambda match: (
                f"{match.group(1)}brightness "
                f"{scale_nominal_brightness(int(match.group(2)), fraction)}"
            ),
            program,
        )
    return f"brightness {scale_nominal_brightness(255, fraction)}\n{program}"


def apply_brightness(program: str, brightness: float = 255) -> str:
    """The device's brightness cap on a program (``fold_brightness``)."""
    return fold_brightness(program, brightness)


class AgentLedController:
    def __init__(
        self,
        *,
        device_path: Path | None = None,
        file_name: str = DEFAULT_FILE_NAME,
        dry_run: bool = False,
        error_retry_seconds: float = 10.0,
        reassert_after_seconds: float = LED_REASSERT_SECONDS,
        brightness: float = 255,
        channel_gains: tuple[float, float, float] = NEUTRAL_CHANNEL_GAINS,
    ) -> None:
        self.device_path = device_path
        self.file_name = file_name
        self.dry_run = dry_run
        self.error_retry_seconds = error_retry_seconds
        self.reassert_after_seconds = max(1.0, float(reassert_after_seconds))
        self.brightness = normalize_brightness(brightness)
        # Per-channel gain correction for this physical device's own LED
        # die response -- applied only to what actually gets written here,
        # never to the "true" hex shown in the Colors window or the Screen
        # Bar's on-screen preview. See apply_channel_gain_to_program.
        self.channel_gains = channel_gains
        self.last_state: LedDisplayState | None = None
        self.last_brightness: int | None = None
        self.last_channel_gains: tuple[float, float, float] | None = None
        self.last_program: str | None = None
        self.last_nominal_program: str | None = None
        self.last_program_identity: object | None = None
        self.last_error: str | None = None
        self.last_target: Path | None = None
        self.last_attempt_monotonic = 0.0
        self.last_applied_monotonic: float | None = None
        #: The looping program on the device as it was asked for, and when it
        #: would have started had nothing carried its motion on.
        self._motion: tuple[str, float] | None = None
        self.last_device_uptime_ms: float | None = None
        self.last_uptime_check_monotonic = 0.0
        self.pending_reboot_repaint = False
        # The exact bytes the device holds after our last write, and the
        # foreign-write watch that compares a fresh read against them at
        # the reassert cadence (never faster).
        self.last_device_bytes: str | None = None
        self.foreign_writes: list[float] = []
        self.foreign_write_paused = False
        self.foreign_status_reader = None
        #: A linked Dot's look at its own file, answered on another thread:
        #: empty while the read runs, then the text (``None``: unreadable).
        self._linked_read: list[str | None] | None = None

    def reset(self) -> None:
        self.last_state = None
        self.last_brightness = None
        self.last_channel_gains = None
        self.last_program = None
        self.last_nominal_program = None
        self.last_program_identity = None
        self.last_error = None
        self.last_target = None
        self.last_attempt_monotonic = 0.0
        self.last_applied_monotonic = None
        self._motion = None

    def _for_strip(self, program: str, state: LedDisplayState | None = None) -> str:
        """The strip's last step, in the one place every write goes through.

        Resting glow, then the surface transfer (which carries the channel
        gain with it -- see strip_drive_code). Deliberately the very end of the
        pipeline: everything before this point is nominal sRGB, the same
        numbers the Colors window shows and the same numbers the Screen Bar
        receives, so the two surfaces differ only in the final translation into
        their own units rather than diverging somewhere upstream.

        With a ``state``, the finished bytes are also held to the emission
        floor that state is read at (``emission_floor_for_state``): the colour
        bytes times ``brightness N`` must leave the die at a level that holds a
        hue. Without one -- the Dot's finalizer, calibration -- nothing is
        lifted.
        """
        transformed = apply_strip_transform_to_program(
            program,
            resting_glow=getattr(self, "resting_glow", 0.0),
            gains=self.channel_gains,
        )
        floor = emission_floor_for_state(state)
        if floor is None:
            return transformed
        return lift_emission_to_floor(transformed, floor)

    def sync_mode(self, mode: AgentMode) -> LedStatusWrite:
        state = display_state_for_mode(mode)
        brightness = normalize_brightness(self.brightness)
        gains = self.channel_gains
        now = time.monotonic()
        unchanged = (
            state == self.last_state and brightness == self.last_brightness and gains == self.last_channel_gains
        )
        if (
            unchanged
            and self.last_error is None
            and now - self.last_attempt_monotonic < self.reassert_after_seconds
        ):
            return LedStatusWrite(
                state=state,
                target=self.last_target,
                program="",
                changed=False,
            )
        if (
            unchanged
            and self.last_error is not None
            and now - self.last_attempt_monotonic < self.error_retry_seconds
        ):
            return LedStatusWrite(
                state=state,
                target=self.last_target,
                program="",
                changed=False,
                error=self.last_error,
            )

        self.last_attempt_monotonic = now
        try:
            result = write_mode_to_leds(
                mode,
                device_path=self.device_path,
                file_name=self.file_name,
                dry_run=self.dry_run,
                brightness=brightness,
                channel_gains=gains,
            )
        except (DeviceWriteError, OSError) as exc:
            self.last_state = state
            self.last_brightness = brightness
            self.last_channel_gains = gains
            self.last_error = str(exc)
            return LedStatusWrite(
                state=state,
                target=self.last_target,
                program="",
                changed=False,
                error=self.last_error,
            )

        self.last_state = state
        self.last_brightness = brightness
        self.last_channel_gains = gains
        self.last_error = None
        self.last_target = result.target
        return result

    def _phase_free_identity(
        self,
        render,
        relay_elapsed_seconds: float,
        state: LedDisplayState | None = None,
    ):
        """Identity = what the strip WOULD look like at a fixed phase.

        Dedupe must compare the visual RESULT, not the inputs and not the
        raw text. Relay bakes a wall-clock phase into the program, so a
        raw text compare differed on essentially every call and the 60s
        reassert window never engaged -- the device was rewritten every
        refresh at ~25-40 syscalls plus an fsync and a readback each. But
        comparing inputs is wrong in the other direction: a 2-LED Dot
        genuinely cannot show a third agent changing, and that write
        should still be skipped. Re-rendering at phase zero gets both:
        motion alone never writes, and anything that would actually look
        different does.
        """
        # Always render at phase zero, including when the live phase is
        # already zero: an identity that sometimes falls back to the raw
        # program compares unequal against a token-shaped one, which
        # costs an extra device write every time the phase leaves zero.
        try:
            identity = render(0.0)
        except Exception:
            return None
        # Same post-processing as the live program: calibration gains and
        # resting glow change what reaches the device, so they must be
        # able to invalidate the identity too.
        return self._for_strip(identity, state)

    def sync_snapshot(
        self,
        statuses: tuple[AgentStatus, ...],
        colors: ColorSettings,
        *,
        fallback_mode: AgentMode = AgentMode.IDLE_READY,
        relay_elapsed_seconds: float = 0.0,
        ambient=None,
    ) -> LedStatusWrite:
        """Multi-agent-aware sibling of ``sync_mode``.

        Renders through ``colors.program_for_snapshot`` (imported locally to
        avoid a circular import -- colors.py imports from this module) and
        dedups on the fully rendered program string rather than just the
        display state, since two different agent layouts/blend outputs can
        share the same representative state (e.g. two different Working
        splits are both "Working" but render different LEDs).
        """
        from .colors import program_for_snapshot

        target = resolve_target_path(device_path=self.device_path, file_name=self.file_name)
        led_count = led_count_for_target(target)
        brightness = normalize_brightness(self.brightness)
        # The ask crest plays exactly once, on ARRIVAL: this controller
        # is the one thing that knows whether the strip was already
        # asking (2026-08-27 audit: the tuned crest was only ever
        # rendered by tests). With no ask in the render the arrival
        # program IS the base program, so the flag is inert otherwise.
        arrival_fresh = self.last_state is not LedDisplayState.ASK
        state, program = program_for_snapshot(
            statuses,
            led_count=led_count,
            colors=colors,
            brightness=brightness,
            fallback_mode=fallback_mode,
            relay_elapsed_seconds=relay_elapsed_seconds,
            include_attention_arrival=arrival_fresh,
        )
        # Applied before the dedup check below (not after) so both the
        # comparison and self.last_program reflect the exact bytes actually
        # written -- a gain change alone (with statuses/colors unchanged)
        # still produces a different string here and correctly triggers a
        # rewrite, with no separate "did gains change" tracking needed.
        nominal = program
        program = self._for_strip(program, state)
        # Dedupe on the INPUTS, never the rendered text. Relay bakes a
        # wall-clock phase into the program, so a text compare differs on
        # essentially every call -- the 60s reassert window never engaged
        # and the device was rewritten every refresh, each write costing
        # ~25-40 syscalls plus an fsync and a full readback.
        identity = self._phase_free_identity(
            lambda phase: program_for_snapshot(
                statuses,
                colors=colors,
                fallback_mode=fallback_mode,
                led_count=led_count,
                brightness=brightness,
                relay_elapsed_seconds=phase,
            )[1],
            relay_elapsed_seconds,
            state,
        )
        if ambient is not None and state not in {LedDisplayState.ASK, LedDisplayState.FAILED}:
            return self.sync_program(nominal, state, ambient=ambient, starts_at_zero=identity == program,
                single_track=self._single_provider(statuses, colors))
        self.ambient_layer_until = None
        return self._write_deduped_program(
            state,
            program,
            dedupe_token=("snapshot", identity) if identity is not None else None,
            starts_at_zero=identity == program,
            nominal=nominal,
            single_track=self._single_provider(statuses, colors),
            cadence_token=("program", nominal),
        )

    def sync_projection(
        self,
        projection,
        colors: ColorSettings,
        *,
        active_signal=None,
        relay_elapsed_seconds: float = 0.0,
        ambient=None,
    ) -> LedStatusWrite:
        """Projection-aware renderer used by every live controller surface."""
        from .colors import program_for_projection

        target = resolve_target_path(device_path=self.device_path, file_name=self.file_name)
        # Same once-on-arrival crest discipline as sync_snapshot above.
        arrival_fresh = self.last_state is not LedDisplayState.ASK
        state, program = program_for_projection(
            projection,
            active_signal=active_signal,
            led_count=led_count_for_target(target),
            colors=colors,
            brightness=normalize_brightness(self.brightness),
            relay_elapsed_seconds=relay_elapsed_seconds,
            include_attention_arrival=arrival_fresh,
        )
        nominal = program
        program = self._for_strip(program, state)
        identity = self._phase_free_identity(
            lambda phase: program_for_projection(
                projection,
                active_signal=active_signal,
                led_count=led_count_for_target(target),
                colors=colors,
                brightness=normalize_brightness(self.brightness),
                relay_elapsed_seconds=phase,
            )[1],
            relay_elapsed_seconds,
            state,
        )
        if ambient is not None and state not in {LedDisplayState.ASK, LedDisplayState.FAILED}:
            return self.sync_program(nominal, state, ambient=ambient, starts_at_zero=identity == program,
                single_track=self._single_provider(projection, colors))
        self.ambient_layer_until = None
        return self._write_deduped_program(
            state,
            program,
            dedupe_token=("projection", identity) if identity is not None else None,
            starts_at_zero=identity == program,
            nominal=nominal,
            single_track=self._single_provider(projection, colors),
            cadence_token=("program", nominal),
        )

    @staticmethod
    def _single_provider(state, colors):
        from .colors import _active_agents, projection_mix_agents
        from .light_mix import selected_agents

        agents = (projection_mix_agents(state, colors, 8) if hasattr(state, "light_rows")
                  else _active_agents(tuple(state), colors))
        return len({agent.provider for agent in selected_agents(agents)}) <= 1

    def sync_program(
        self,
        program: str,
        state: LedDisplayState,
        *,
        dedupe_token: object | None = None,
        force: bool = False,
        trim_on_reassert: bool = True,
        single_track: bool = False,
        timing: object | None = None,
        hold_visible: bool = True,
        ambient=None,
        starts_at_zero: bool | None = None,
    ) -> LedStatusWrite:
        """Writes a pre-rendered program through the same gain/dedup/retry
        path sync_snapshot uses -- for displays that aren't derived from
        agent statuses at all (e.g. the low-battery reminder).

        ``hold_visible`` keeps a Working/Ask/Done/Failed program from leaving
        the die below the emission floor (see ``emission_floor_for_state``). A
        linked Dot turns it off: its level is the strip's scaled by a ratio the
        person chose, and lifting it would undo that ratio.

        A linked Dot passes ``force`` when the strip just restarted (its
        program must restart with it whatever the deduper thinks),
        ``trim_on_reassert=False`` because its program is already derived
        from the strip's running one, and ``timing`` for the write boundary
        to rotate and retime it (``linked_sync.DeviceTiming``).

        ``starts_at_zero`` is false for a program that already starts part of
        the way round. Left out, only one with no token of its own counts."""
        if starts_at_zero is None:
            starts_at_zero = dedupe_token is None
        self.ambient_layer_until = None
        cadence_token = ("program", program)
        if ambient is not None and state not in {LedDisplayState.ASK, LedDisplayState.FAILED}:
            from .ambient_layers import compose_ambient_layer

            layered = compose_ambient_layer(program, state, ambient)
            if layered != program:
                cue_identity = ambient.dedupe_token
                if ambient.output.family.value == "turn_length_ember":
                    cue_identity = ("ember", ambient.nominal_program)
                dedupe_token = (dedupe_token, cue_identity, layered)
                self.ambient_layer_until = ambient.next_visual_change_at
                program = layered
        nominal = program
        program = self._for_strip(program, state if hold_visible else None)
        return self._write_deduped_program(
            state,
            program,
            dedupe_token=dedupe_token,
            nominal=nominal,
            force=force,
            trim_on_reassert=trim_on_reassert,
            single_track=single_track,
            cadence_token=cadence_token,
            timing=timing,
            starts_at_zero=starts_at_zero,
        )

    def sync_transferred_program(
        self,
        program: str,
        state: LedDisplayState,
        *,
        dedupe_token: object | None = None,
    ) -> LedStatusWrite:
        """``sync_program`` for bytes that have ALREADY been through the
        strip transform -- a calibration preview hands in finished drive
        text (glow and the caller's gains applied upstream), so running
        ``_for_strip`` again would decode the colours and the brightness a
        second time. That double transfer is exactly what made the first
        calibration sheet's preview useless: at a stored G=0.38 its white
        drove the green die at ~12 while the applied profile drove 97.
        Dedupe and the write log still run, so the lights document and the
        reassert clock keep telling the truth about what is on the device.
        """
        return self._write_deduped_program(
            state,
            program,
            dedupe_token=dedupe_token,
            nominal=program,
            starts_at_zero=dedupe_token is None,
        )

    UPTIME_CHECK_SECONDS = 60.0

    def _status_root(self) -> Path | None:
        """The device's volume root. Production controllers carry the
        LEDS.LED FILE path, not the volume root -- appending STATUS.TXT to
        that yields <volume>/LEDS.LED/STATUS.TXT and a silent failure:
        reboot detection had never fired in the shipped app (audit,
        2026-08-26)."""
        if self.device_path is None:
            return None
        from .device_writer import KNOWN_LED_FILE_NAMES

        root = Path(self.device_path)
        if root.name.upper() in KNOWN_LED_FILE_NAMES:
            root = root.parent
        return root

    def _device_rebooted_since_last_write(self, now: float) -> bool:
        """True when the firmware's clock went BACKWARDS -- the device
        rebooted (wake-time USB re-enumeration, replug) and whatever it
        is displaying no longer corresponds to what this writer believes
        it last delivered. Live incident 2026-08-20: the device rebooted
        on lid-open mid-flourish and looped the lid greens for two hours
        while every dedupe-skipped tick assumed the steady program was
        still showing.

        The read is FRESH (``device_clock.read_fresh_status``): the host
        caches STATUS.TXT, and a plain read returned the same ``uptime_ms``
        for ten minutes and more, so a reboot could hide behind the cache.
        The Pro reports ``uptime_ms``; the Dot has no such field, only
        ``ticks``, which counts the same way. Read at most once a minute,
        off the main thread, never longer than half a second; an unreadable
        STATUS.TXT is not evidence of a reboot."""
        if self.device_path is None or self.dry_run:
            return False
        if now - self.last_uptime_check_monotonic < self.UPTIME_CHECK_SECONDS:
            return False
        self.last_uptime_check_monotonic = now
        root = self._status_root()
        if root is None:
            return False
        from .device_clock import read_fresh_status

        status = read_fresh_status(root)
        if status is None or status.clock_ms is None:
            return False
        previous = self.last_device_uptime_ms
        self.last_device_uptime_ms = status.clock_ms
        if previous is not None and status.clock_ms < previous:
            self.pending_reboot_repaint = True
            return True
        return False

    #: Two foreign writes inside this window stop the reassert from
    #: fighting whoever else is writing the device.
    FOREIGN_WRITE_WINDOW_SECONDS = 600.0

    def _linked_foreign_write_seen(self, now: float) -> bool | None:
        """``_foreign_write_seen`` for a linked Dot, which shares its write
        worker with the strip: the read runs on a thread of its own and a
        later sync takes the answer. ``None`` until there is one."""
        read = self._linked_read
        if read is None:
            read = self._linked_read = []

            def work() -> None:
                read.append(self._read_device_text())

            threading.Thread(target=work, name="jrbar-linked-look", daemon=True).start()
            return None
        if not read:
            return None
        self._linked_read = None
        # Looked at, whatever the answer: not again before the next cadence.
        self._reassert_cadence_at = now
        return self._is_foreign(read[0], now)

    def _foreign_write_seen(self, now: float) -> bool | None:
        """A fresh read of LEDS.LED against the bytes we last wrote there.

        ``True``: someone else wrote the device (upstream's app, a shell
        ``echo``, a second JR-Bar); ``False``: our program is still there;
        ``None``: nothing to compare or the read failed. Runs only at the
        reassert cadence, never faster (upstream b675ff5 and gourneau's
        contention badge are the prior art).

        This waits for the read, so it is for a device with the write worker
        to itself: the strip, and a Dot drawing its own display. A linked Dot
        goes through ``_linked_foreign_write_seen`` (a stalled Dot read once
        held the strip's next command)."""
        return self._is_foreign(self._read_device_text(), now)

    def _read_device_text(self) -> str | None:
        if not self.last_device_bytes or self.device_path is None or self.dry_run:
            return None
        reader = self.foreign_status_reader
        if reader is None:
            from .device_clock import read_fresh_file

            reader = read_fresh_file
        target = Path(self.device_path)
        if target.name.upper() not in ("LEDS.LED", "INIT.LED"):
            target = target / self.file_name
        try:
            return reader(target)
        except Exception:
            return None

    def _is_foreign(self, text: str | None, now: float) -> bool | None:
        expected = self.last_device_bytes
        if text is None or not expected:
            return None
        seen = normalize_led_text(text).strip()
        mine = normalize_led_text(expected).strip()
        if seen == mine:
            return False
        self.foreign_writes = [
            at for at in self.foreign_writes if now - at < self.FOREIGN_WRITE_WINDOW_SECONDS
        ]
        self.foreign_writes.append(now)
        self.foreign_write_paused = len(self.foreign_writes) >= 2
        return True

    def _write_deduped_program(
        self,
        state: LedDisplayState,
        program: str,
        *,
        dedupe_token: object | None = None,
        nominal: str | None = None,
        force: bool = False,
        trim_on_reassert: bool = True,
        single_track: bool = False,
        cadence_token: object | None = None,
        timing: object | None = None,
        starts_at_zero: bool = False,
    ) -> LedStatusWrite:
        now = time.monotonic()
        nominal = program if nominal is None else nominal
        identity = (
            ("token", dedupe_token)
            if dedupe_token is not None
            else ("program", program)
        )

        cadence_token = identity if cadence_token is None else cadence_token
        cadence_changed = cadence_token != getattr(self, "_reassert_cadence_token", None)
        cadence_at = getattr(self, "_reassert_cadence_at", now)

        if getattr(self, "pending_reboot_repaint", False):
            # Set by the background keepalive poke after it saw the
            # firmware's uptime go backwards. The 2026-08-21 flight
            # recorder caught the ORIGINAL inline STATUS.TXT read
            # blocking the main thread for up to 13.7s -- a slow SD FAT
            # read is exactly the settings lag it caused. The write path
            # now only consumes this memory flag.
            self.pending_reboot_repaint = False
            self.last_program_identity = None
            self.last_attempt_monotonic = 0.0
            self.last_applied_monotonic = None
            self._motion = None

        if (
            not force
            and identity == self.last_program_identity
            and self.last_error is None
            and now - cadence_at < self.reassert_after_seconds
        ):
            return LedStatusWrite(state=state, target=self.last_target, program="", changed=False)
        if (
            not force
            and identity == self.last_program_identity
            and self.last_error is not None
            and now - self.last_attempt_monotonic < self.error_retry_seconds
        ):
            return LedStatusWrite(
                state=state,
                target=self.last_target,
                program="",
                changed=False,
                error=self.last_error,
            )

        reassert = (
            not force
            and identity == self.last_program_identity
            and self.last_error is None
        )
        if identity != self.last_program_identity:
            # Our own new program: whatever another writer did, the person's
            # state changed and has to show.
            self.foreign_write_paused = False
        # A forced write (a linked Dot riding a strip restart or the closed
        # loop) is never checked.
        foreign = None
        if reassert:
            if timing is None:
                foreign = self._foreign_write_seen(now)
            else:
                foreign = self._linked_foreign_write_seen(now)
                if foreign is None:
                    return LedStatusWrite(state=state, target=self.last_target, program="", changed=False)
            if foreign is False or (foreign and self.foreign_write_paused):
                # Our program is still there: writing it again would only
                # restart it. Or a second writer twice inside ten minutes:
                # stop fighting it (and wearing the flash); the device card
                # says so. A device that restarted is painted again by
                # ``pending_reboot_repaint``, not here.
                self.last_attempt_monotonic = now
                self._reassert_cadence_at = now
                return LedStatusWrite(state=state, target=self.last_target, program="", changed=False)
        self.last_attempt_monotonic = now
        from .device_writer import apply_latency_ms, take_receipt
        from .linked_sync import DeviceTiming, PhaseRotationUnavailable, same_motion, turn_wave

        to_write = program
        running_nominal = nominal
        motion = self._motion
        # Another colour of the light that is playing goes on from where that
        # light is. Every write starts its program from the first line, so
        # each tool an agent picked up used to send the light back to LED 0.
        # So did the tint of a small notice, once as it came and once as it left.
        # Another state, such as an ask, is news and starts from its beginning.
        carries = (starts_at_zero and state is self.last_state and not force and not reassert
                   and timing is None and self.last_error is None
                   and motion is not None and nominal != motion[0] and same_motion(nominal, motion[0]))
        if carries:
            count = led_count_for_target(self.last_target)
            phase = (time.monotonic() - motion[1]) * 1000.0 + apply_latency_ms(self.last_target)
            turned, turned_nominal = (turn_wave(text, phase, led_count=count) for text in (program, nominal))
            if turned is not None and turned_nominal is not None:
                to_write, running_nominal = turned, turned_nominal
            else:
                timing = DeviceTiming(anchor=motion[1], preserve_phase=True, nominal_program=nominal)
        resumes = reassert and self.last_applied_monotonic is not None and timing is None
        if resumes:
            # Rotate the program actually running, including its full loop.
            # Dropping an approach here would change the period on every lap.
            to_write = self.last_program or program
            running_nominal = self.last_nominal_program or nominal
            timing = DeviceTiming(anchor=self.last_applied_monotonic, preserve_phase=True,
                                  nominal_program=running_nominal)

        def put() -> Path:
            return write_led_program(
                to_write,
                device_path=self.device_path,
                file_name=self.file_name,
                dry_run=self.dry_run,
                preserve_existing_inode=not self.dry_run,
                **({} if timing is None else {"timing": timing}),
            )

        take_receipt()
        try:
            try:
                written_target = put()
            except PhaseRotationUnavailable:
                if not carries and not (resumes and foreign):
                    raise
                # Something else is on the device, so there is no running
                # clock of ours to keep: start the program again. So does a
                # new colour whose cut does not fit.
                to_write, running_nominal, timing, carries = program, nominal, None, False
                written_target = put()
        except PhaseRotationUnavailable:
            # A full program can have no room for a sliced curve. Keep its
            # running clock rather than restart it at a different phase.
            self._reassert_cadence_at = now
            return LedStatusWrite(state=state, target=self.last_target, program="", changed=False)
        except (DeviceWriteError, OSError) as exc:
            self.last_state = state
            self.last_program = program
            self.last_program_identity = identity
            self.last_error = str(exc)
            return LedStatusWrite(
                state=state,
                target=self.last_target,
                program="",
                changed=False,
                error=self.last_error,
            )
        receipt = take_receipt()
        applied_at = receipt.applied_at if receipt is not None else time.monotonic()
        if receipt is not None and timing is not None and getattr(timing, "preserve_phase", False):
            running_nominal = receipt.timed.nominal_program
            to_write = receipt.program
        if receipt is not None:
            to_write = receipt.program
        self.last_applied_monotonic = applied_at
        if carries:
            # The first start still holds: rounding to an LED never adds up.
            self._motion = nominal, motion[1]
        elif timing is None:
            self._motion = (nominal, applied_at) if starts_at_zero and nominal.rstrip().endswith("repeat") else None
        elif not resumes:
            self._motion = None
        # Cue apply/restore writes do not move the base's reassert clock.
        if force or cadence_changed or now - cadence_at >= self.reassert_after_seconds:
            self._reassert_cadence_at = now
        self._reassert_cadence_token = cadence_token

        self.last_state = state
        # Publish the rotated bytes with their new write anchor so every
        # linked surface samples the same running phase.
        self.last_program = to_write
        self.last_nominal_program = running_nominal
        self.last_program_identity = identity
        self.last_error = None
        self.last_target = written_target
        self.last_device_bytes = receipt.program if receipt is not None else to_write
        # A look that was under way saw the program before this one.
        self._linked_read = None
        return LedStatusWrite(
            state=state,
            target=written_target,
            program=to_write,
            changed=True,
            nominal_program=running_nominal,
            applied_at=receipt.applied_at if receipt is not None else None,
            timed=receipt.timed if receipt is not None else None,
        )
