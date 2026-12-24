"""No two effects in the list look alike.

Scanner was a narrower Knight Rider and Aurora a slightly brighter Drift. Each
effect is played at its defaults through the firmware and compared with every
other the way a person would: whatever moment you look up at, whichever end the
strip starts from, and at the same, half or double the pace.
"""

from __future__ import annotations

import itertools
import math
from functools import cache
from operator import mul

import pytest

from jrbar import colors as colors_module
from jrbar.animation import RollStep, loop_duration_ms, parse_animation, step_duration_ms
from jrbar.colors import ColorSettings, provider_motion_preview_program
from jrbar.led_status import apply_strip_transfer_to_program
from jrbar.led_wasm import LedWasmUnavailableError, RawSdLedWasmController

MOTIONS = tuple(m for m in colors_module.PROVIDER_ANIMATION_CHOICES if m != colors_module.PROVIDER_ANIMATION_AUTO)
#: Moments compared in one turn of an effect.
MOMENTS = 32
FRAME_MS = 10
#: How far apart two effects must be at their best match, in hundredths of
#: OKLab, the moments that differ most counting most. Two shades a tenth of
#: the lightness scale apart are 10. The nearest pair measures 4.5.
LEAST_DISTANCE = 4.0
#: Two effects that move as one (1.0 is the same movement) must be further
#: apart than this: a narrower or quicker copy is still a copy.
SAME_MOVEMENT = 0.95
SAME_MOVEMENT_DISTANCE = 10.0


@cache
def oklab(pixel: tuple[int, int, int]) -> tuple[float, float, float]:
    red, green, blue = (channel / 255.0 for channel in pixel)
    long = (0.4122214708 * red + 0.5363325363 * green + 0.0514459929 * blue) ** (1 / 3)
    medium = (0.2119034982 * red + 0.6806995451 * green + 0.1073969566 * blue) ** (1 / 3)
    short = (0.0883024619 * red + 0.2817188376 * green + 0.6299787005 * blue) ** (1 / 3)
    return (
        100 * (0.2104542553 * long + 0.7936177850 * medium - 0.0040720468 * short),
        100 * (1.9779984951 * long - 2.4285922050 * medium + 0.4505937099 * short),
        100 * (0.0259040371 * long + 0.7827717662 * medium - 0.8086757660 * short),
    )


def one_turn(motion: str, leds: int, color: str) -> list[list[tuple[float, float, float]]]:
    """``MOMENTS`` pictures of what repeats: a lap, for a motion that rolls
    the same lap several times before its program starts over."""
    settings = ColorSettings.defaults().with_agent_animation("claude", motion)
    program = provider_motion_preview_program("claude", color, settings, led_count=leds)
    animation = parse_animation(program, led_count=leds)
    start = turn = loop_duration_ms(animation)
    assert turn
    spans = [step_duration_ms(step) for step in animation.steps]
    rolls = [index for index, step in enumerate(animation.steps) if type(step) is RollStep]
    if len(rolls) > 1:
        start, turn = start + sum(spans[: rolls[0]]), spans[rolls[0]]
    try:
        engine = RawSdLedWasmController(leds)
    except LedWasmUnavailableError as error:  # pragma: no cover - macOS only
        pytest.skip(f"firmware engine unavailable: {error}")
    engine.reset(0)
    assert engine.parse(apply_strip_transfer_to_program(program), 0).ok
    frames = engine.step_batch(0, FRAME_MS, (start + turn) // FRAME_MS + 2)
    return [
        [oklab(tuple(pixel)) for pixel in frames[round((start + turn * moment / MOMENTS) / FRAME_MS)]]
        for moment in range(MOMENTS)
    ]


def flat(turn) -> list[tuple[float, ...]]:
    return [tuple(itertools.chain.from_iterable(picture)) for picture in turn]


def movement(turn) -> list[tuple[float, ...]]:
    """What changes, seen a little out of focus, at unit strength."""
    leds = len(turn[0])
    size = len(turn)

    def soft(moment: int, led: int, channel: int) -> float:
        near = [turn[(moment + step) % size][led][channel] for step in (-1, 0, 0, 1)]
        if leds > 2:
            near += [turn[moment][min(leds - 1, max(0, led + side))][channel] for side in (-1, 1)] * 2
        return sum(near) / len(near)

    rows = [[soft(moment, led, channel) for led in range(leds) for channel in range(3)] for moment in range(size)]
    centre = [sum(row[channel::3][led] for row in rows for led in range(leds)) / (size * leds) for channel in range(3)]
    rows = [[value - centre[index % 3] for index, value in enumerate(row)] for row in rows]
    strength = math.sqrt(sum(value * value for row in rows for value in row))
    if strength < 2.0 * math.sqrt(size * leds):
        return []  # barely moves, so it has no movement to share
    return [tuple(value / strength for value in row) for row in rows]


#: Every way two turns can be laid over each other: from any moment, at the
#: same pace, twice it and half of it.
ALIGNMENTS = tuple(
    tuple(((first * moment) % MOMENTS, (second * moment + shift) % MOMENTS) for moment in range(MOMENTS))
    for first, second in ((1, 1), (1, 2), (2, 1)) for shift in range(MOMENTS)
)


def distance(left, right, leds: int) -> float:
    apart = [[(math.dist(a, b) ** 2 / leds) ** 2 for b in right] for a in left]
    return min(sum(apart[a][b] for a, b in pairs) for pairs in ALIGNMENTS) ** 0.25 / MOMENTS**0.25


def match(left, right) -> float:
    if not left or not right:
        return 0.0
    alike = [[sum(map(mul, a, b)) for b in right] for a in left]
    return max(sum(alike[a][b] for a, b in pairs) for pairs in ALIGNMENTS)


@pytest.mark.parametrize("color", ("#D97757", "#2B8FFF"))
@pytest.mark.parametrize("leds", (8, 2))
def test_no_two_effects_look_alike(leds: int, color: str) -> None:
    turns = {motion: one_turn(motion, leds, color) for motion in MOTIONS}
    pictures = {motion: flat(turn) for motion, turn in turns.items()}
    moves = {motion: movement(turn) for motion, turn in turns.items()}
    mirrored = {motion: [picture[::-1] for picture in turn] for motion, turn in turns.items()}
    alike = []
    for one, other in itertools.combinations(MOTIONS, 2):
        apart = min(distance(pictures[one], pictures[other], leds),
                    distance(pictures[one], flat(mirrored[other]), leds))
        same = 0.0
        if apart < SAME_MOVEMENT_DISTANCE:
            same = max(match(moves[one], moves[other]), match(moves[one], movement(mirrored[other])))
        if apart < LEAST_DISTANCE or same > SAME_MOVEMENT:
            alike.append((one, other, round(apart, 1), round(same, 2)))
    assert not alike


@pytest.mark.parametrize("color", ("#D97757", "#2B8FFF"))
@pytest.mark.parametrize("leds", (8, 2))
def test_every_effect_keeps_the_colour_a_person_chose(leds: int, color: str) -> None:
    """Some effects play with neighbouring hues, but over one turn the light
    is still the chosen colour."""
    def hue(motion: str) -> float:
        pixels = [pixel for picture in one_turn(motion, leds, color) for pixel in picture]
        return math.atan2(sum(pixel[2] for pixel in pixels), sum(pixel[1] for pixel in pixels))

    chosen = hue("steady")
    strayed = {motion: round(math.degrees(math.remainder(hue(motion) - chosen, math.tau))) for motion in MOTIONS}
    assert {motion: degrees for motion, degrees in strayed.items() if abs(degrees) > 35} == {}
