"""Water, falling blocks and the other little machines: the same inputs give
the same light, on a clock turned by hand, inside the firmware's limits."""

from __future__ import annotations

import itertools

import pytest

from jrbar import light_physics as physics
from jrbar.animation import animation_duration_ms, loop_duration_ms, parse_animation
from jrbar.flash_analysis import analyse
from jrbar.led_status import apply_strip_transfer_to_program
from jrbar.led_wasm import LedWasmUnavailableError, RawSdLedWasmController

CLAUDE = "#D97757"
COUNTS = (2, 8)
FLASH_LIMIT_HZ = 2.0


def text(lines) -> str:
    return "\n".join(lines)


def looped(lines) -> str:
    return text([*lines, "repeat"])


def played(program: str, leds: int, until_ms: int, step_ms: int = 20):
    """The strip's own pictures, ``step_ms`` apart, from the firmware."""
    try:
        engine = RawSdLedWasmController(leds)
    except LedWasmUnavailableError as error:  # pragma: no cover - macOS only
        pytest.skip(f"firmware engine unavailable: {error}")
    engine.reset(0)
    result = engine.parse(apply_strip_transfer_to_program(program), 0)
    assert result.ok, result
    return engine.step_batch(0, step_ms, until_ms // step_ms)


def weight(frame) -> int:
    return sum(sum(pixel) for pixel in frame)


@pytest.mark.parametrize("leds", COUNTS)
def test_the_same_water_is_the_same_bytes(leds: int) -> None:
    first = physics.water_slosh(CLAUDE, led_count=leds, level=12, push=0.8)
    physics.water_slosh.cache_clear()
    again = physics.water_slosh(CLAUDE, led_count=leds, level=12, push=0.8)
    assert first == again
    assert first != physics.water_slosh(CLAUDE, led_count=leds, level=12, push=-0.8)


@pytest.mark.parametrize("leds", COUNTS)
def test_every_drawing_fits_the_device_and_stays_calm(leds: int) -> None:
    loops, once = [], [physics.last_block(CLAUDE, led_count=leds)]
    for level in range(physics.WATER_LEVELS + 1):
        loops.append(physics.water(CLAUDE, led_count=leds, level=level, cycle_ms=1200))
        once.append(physics.water_finish(CLAUDE, led_count=leds, level=level))
        once += [physics.water_slosh(CLAUDE, led_count=leds, level=level, push=push) for push in (-1.0, 0.3, 1.0)]
    loops += [physics.falling_blocks(CLAUDE, led_count=leds, cycle_ms=1800, seed=seed) for seed in range(6)]
    loops += [physics.rain(CLAUDE, led_count=leds, cycle_ms=1200, seed=seed) for seed in range(24)]
    loops += [physics.cradle(CLAUDE, led_count=leds, cycle_ms=1400),
                 physics.caterpillar(CLAUDE, led_count=leds, cycle_ms=1200)]
    for program in (*map(looped, loops), *map(text, once)):
        assert len(program.encode()) <= 512 and program.count("\n") < 20, program
        assert analyse(parse_animation(program, led_count=leds), led_count=leds).hertz <= FLASH_LIMIT_HZ, program


@pytest.mark.parametrize("leds", COUNTS)
def test_water_is_lit_from_the_first_minute_and_never_falls(leds: int) -> None:
    """Working is never dark, and more work is never less water."""
    before = 0
    for level in range(0, physics.WATER_LEVELS + 1, 4):
        program = looped(physics.water(CLAUDE, led_count=leds, level=level, cycle_ms=2200))
        loop = loop_duration_ms(parse_animation(program, led_count=leds))
        frames = played(program, leds, 2 * loop)[loop // 20:]
        assert min(weight(frame) for frame in frames) > 0
        here = sum(weight(frame) for frame in frames) / len(frames)
        assert here > before * 0.98
        before = here


@pytest.mark.parametrize("full", (5, 12, 28, 30, 45, 120))
def test_the_level_is_the_time_worked(full: int) -> None:
    levels = [physics.water_level(minutes, full) for minutes in range(full + 3)]
    assert levels[0] == 0
    assert levels[full] == levels[-1] == physics.WATER_LEVELS
    assert levels == sorted(levels)
    # Nothing between two whole minutes: a rising level is one write a minute at most.
    changes = [physics.water_level(second / 60, full) for second in range(full * 60)]
    assert sum(a != b for a, b in itertools.pairwise(changes)) <= full


@pytest.mark.parametrize("leds", COUNTS)
@pytest.mark.parametrize("level", (2, 14, 28))
def test_a_slosh_swings_less_each_time_and_comes_to_rest_where_it_began(leds: int, level: int) -> None:
    frames = played(text(physics.water_slosh(CLAUDE, led_count=leds, level=level, push=1.0)), leds, 5400)
    marks = [weight(frame) for frame in frames]
    early = max(marks[10:130]) - min(marks[10:130])
    late = max(marks[230:]) - min(marks[230:])
    assert early > 2 * late
    calm = looped(physics.water(CLAUDE, led_count=leds, level=level, cycle_ms=2200))
    loop = loop_duration_ms(parse_animation(calm, led_count=leds))
    around = [weight(frame) for frame in played(calm, leds, 2 * loop)[loop // 20:]]
    assert min(around) * 0.75 <= marks[-1] <= max(around) * 1.25


@pytest.mark.parametrize("leds", COUNTS)
def test_a_finish_fills_the_strip_and_then_goes_out(leds: int) -> None:
    for lines in (physics.water_finish(CLAUDE, led_count=leds, level=6),
                  physics.last_block(CLAUDE, led_count=leds)):
        assert "repeat" not in lines
        length = animation_duration_ms(parse_animation(text(lines), led_count=leds))
        frames = played(text(lines), leds, length + 200)
        assert any(all(max(pixel) > 0 for pixel in frame) for frame in frames)
        assert weight(frames[-1]) == 0


@pytest.mark.parametrize("seed", range(len(physics.BLOCK_ROWS)))
def test_the_blocks_land_until_the_row_is_full(seed: int) -> None:
    """Each piece stays where it fell, so the row fills from the far end
    before the bright click, which lights every LED whatever landed."""
    lines = physics.falling_blocks(CLAUDE, led_count=8, cycle_ms=2200, seed=seed)
    program = looped(lines)
    loop = loop_duration_ms(parse_animation(program, led_count=8))
    frames = played(program, 8, loop)
    assert any(weight(frame) == 0 for frame in frames)
    landed = 0
    for count, size in enumerate(physics.BLOCK_ROWS[seed], start=2):
        landed += size
        rested = animation_duration_ms(parse_animation(text(lines[:count]), led_count=8))
        frame = frames[rested // 20 - 1]
        lit = [led for led, pixel in enumerate(frame) if max(pixel) > 60]
        assert lit == list(range(8 - landed, 8)), (count, frame)
    assert landed == 8
