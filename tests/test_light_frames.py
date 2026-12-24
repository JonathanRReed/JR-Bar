"""What a person sees when a motion plays: measured on the firmware, after
the strip's own colour transfer, in steps of seen lightness (L*)."""

from __future__ import annotations

import pytest

from jrbar import colors as colors_module
from jrbar import light_frames as frames
from jrbar.animation import loop_duration_ms, parse_animation
from jrbar.colors import ColorSettings, hex_to_oklch, provider_motion_preview_program
from jrbar.led_status import apply_strip_transfer_to_hex, apply_strip_transfer_to_program
from jrbar.led_wasm import LedWasmUnavailableError, RawSdLedWasmController

FRAME_MS = 16
#: Motions that are never meant to be dark all along the strip.
ALWAYS_LIT = ("ember", "duotone", "chase", "gradient", "kitt", "comet", "glint", "flicker",
              "drift", "converge", "aurora", "tide", "frontier", "marquee", "pendulum")
MOTIONS = tuple(m for m in colors_module.PROVIDER_ANIMATION_CHOICES if m != colors_module.PROVIDER_ANIMATION_AUTO)


def seen(pixel) -> float:
    light = (0.2126 * pixel[0] + 0.7152 * pixel[1] + 0.0722 * pixel[2]) / 255
    return 903.3 * light if light <= 0.008856 else 116 * light ** (1 / 3) - 16


def program(motion: str, leds: int, color: str = "#D97757", **values) -> str:
    settings = ColorSettings.defaults().with_agent_animation("claude", motion)
    if values:
        settings = settings.with_agent_animation_parameters("claude", values)
    return provider_motion_preview_program("claude", color, settings, led_count=leds)


def second_loop(text: str, leds: int) -> list[list[float]]:
    try:
        engine = RawSdLedWasmController(leds)
    except LedWasmUnavailableError as error:  # pragma: no cover - macOS only
        pytest.skip(f"firmware engine unavailable: {error}")
    loop = loop_duration_ms(parse_animation(text, led_count=leds))
    assert loop
    engine.reset(0)
    assert engine.parse(apply_strip_transfer_to_program(text), 0).ok
    played = engine.step_batch(0, FRAME_MS, 2 * loop // FRAME_MS)
    return [[seen(pixel) for pixel in frame] for frame in played[loop // FRAME_MS:]]


@pytest.mark.parametrize("motion", ALWAYS_LIT)
def test_a_loop_never_blinks_dark(motion: str) -> None:
    """An ease to the resting colour used to sit inside every loop, so
    these went black at each repeat."""
    assert min(max(frame) for frame in second_loop(program(motion, 8), 8)) > 0


def test_every_motion_has_its_own_look_on_two_leds() -> None:
    """Seven travelling motions used to play the same wipe on the Dot."""
    drawn = {motion: program(motion, 2) for motion in MOTIONS}
    assert len(set(drawn.values())) == len(drawn)
    crossfade = ColorSettings.defaults().for_device(dot_travel_style="crossfade")
    for motion in ("comet", "tide", "marquee"):
        settings = crossfade.with_agent_animation("claude", motion)
        assert "roll-right" in provider_motion_preview_program("claude", "#D97757", settings, led_count=2)


def test_a_breath_fades_evenly_to_the_eye() -> None:
    """Half way up in seen lightness comes half way through the fade. A
    half-cosine in raw light spends 60 % of the loop above that line."""
    levels = [frame[0] for frame in second_loop(program("breathe", 8), 8)]
    middle = (max(levels) + min(levels)) / 2
    assert 0.45 <= sum(level >= middle for level in levels) / len(levels) <= 0.55


def test_the_coals_sink_after_every_breath() -> None:
    """Two breaths a loop, hottest on one side and then the other, and the
    bed sinks as low after the second as after the first."""
    glow = [sum(frame) for frame in second_loop(program("ember", 8), 8)]
    after_first, after_second = glow[len(glow) // 2], glow[-1]
    assert abs(after_first - after_second) < 0.1 * after_first
    assert max(glow) > 1.15 * max(after_first, after_second)


@pytest.mark.parametrize("color", ("#D97757", "#4F8BFF", "#12B886"))
def test_a_turned_hue_is_as_bright_as_the_colour_it_came_from(color: str) -> None:
    for degrees in (-60, -24, 24, 60):
        turned = frames.turned_hue(color, degrees)
        assert turned != color
        assert abs(hex_to_oklch(turned)[0] - hex_to_oklch(color)[0]) < 0.02
    assert frames.turned_hue("#808080", 40) == "#808080"


def test_a_dim_shade_keeps_its_hue_on_the_strip() -> None:
    """The dimmest shade of an orange came out mauve: its own decoded ratio
    is greyer than the colour it is a shade of."""
    def ratio(value: str) -> tuple[float, float]:
        red, green, blue = (int(value[i:i + 2], 16) for i in (1, 3, 5))
        return green / red, blue / red

    bright = ratio(apply_strip_transfer_to_hex("#D97757", (1.0, 1.0, 1.0)))
    dim = ratio(apply_strip_transfer_to_hex("#22130E", (1.0, 1.0, 1.0)))
    assert all(abs(a - b) <= 0.05 for a, b in zip(bright, dim)), (bright, dim)


def test_the_same_settings_give_the_same_bytes() -> None:
    for motion in MOTIONS:
        assert program(motion, 8) == program(motion, 8)
