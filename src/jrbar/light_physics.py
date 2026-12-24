"""Little machines that play on the lights: water, falling blocks, a ball.

Each one is a small piece of physics worked out here, once, and handed to
the strip as a program: the firmware (and the Screen Bar) then play it on
their own, with nothing for JR-Bar to do while it runs. The same inputs
always give the same bytes, so a motion can be tested by hand and an
unchanged light is never written again.

``fit`` is what makes that possible. It takes the motion as a function of
time and finds the few pictures of the strip that, blended from one to the
next, stay closest to it within the firmware's 20 lines and 512 bytes.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Sequence
from functools import lru_cache

from .light_frames import closed_loop, picture
from .motion_shapes import (
    BLOCKS,
    FILL_MINUTES,
    MAX_PROGRAM_BYTES,
    MAX_PROGRAM_LINES,
    RENDER_RESERVE_BYTES,
    WATER,
    mix,
    shade,
)

#: How finely a motion is looked at while its pictures are chosen.
SAMPLE_MS = 40
#: How many brightness steps a level is rounded to. Nobody can tell two
#: neighbours apart, and equal shades are left out of the next line.
LEVEL_STEPS = 24

#: What a motion leaves free when it has the program to itself, and when it
#: takes turns with other agents' motions: two turns fit a strip, three a Dot.
ALONE = RENDER_RESERVE_BYTES


def turn_reserve(led_count: int) -> int:
    return MAX_PROGRAM_BYTES - (150 if led_count == 2 else 215)


Levels = Sequence[float]


def _light(level: float) -> float:
    return max(0.0, min(1.0, level)) ** 2.2


def fit(
    motion: Callable[[float], Levels],
    paint: Callable[[int, float], str],
    *,
    span_ms: int,
    loop: bool,
    reserve_bytes: int = RENDER_RESERVE_BYTES,
    most_lines: int = MAX_PROGRAM_LINES - 2,
    must: Sequence[float] = (),
    good_enough: float = 0.03,
) -> list[str]:
    """``motion`` (seconds to one level per LED) as program lines.

    Starts from the first and last pictures and keeps adding the moment the
    blend is furthest from the motion, until it is close enough or the next
    picture would not fit. ``must`` names moments that are always kept: the
    instant a block lands is more important than its average error.
    """
    count = max(2, round(span_ms / SAMPLE_MS))
    frames = [
        [round(max(0.0, min(1.0, v)) * LEVEL_STEPS) / LEVEL_STEPS for v in motion(span_ms * i / count / 1000.0)]
        for i in range(count + 1)
    ]
    if loop:
        frames[-1] = frames[0]
    lit = [[_light(v) for v in frame] for frame in frames]
    knots = sorted({0, count, *(min(count, max(0, round(t * 1000.0 / span_ms * count))) for t in must)})

    def lines(at: list[int]) -> list[str]:
        steps = []
        for before, here in itertools.pairwise(at):
            colors = [paint(led, level) for led, level in enumerate(frames[here])]
            steps.append((colors, (here - before) * span_ms / count, "linear"))
        if loop:
            return closed_loop(steps)
        first = picture([paint(led, level) for led, level in enumerate(frames[0])], 160, "cosine")
        return [first, *closed_loop(steps)]

    def worst(at: list[int]) -> tuple[float, int]:
        found = (0.0, -1)
        for before, here in itertools.pairwise(at):
            for i in range(before + 1, here):
                share = (i - before) / (here - before)
                error = sum(
                    abs((a + (b - a) * share) ** (1 / 2.2) - v)
                    for a, b, v in zip(lit[before], lit[here], frames[i])
                )
                if error > found[0]:
                    found = (error, i)
        return found

    room = MAX_PROGRAM_BYTES - reserve_bytes
    chosen = lines(knots)
    while len(chosen) < most_lines:
        error, index = worst(knots)
        if error < good_enough:
            break
        trial = sorted([*knots, index])
        text = lines(trial)
        if len("\n".join(text).encode()) > room:
            break
        knots, chosen = trial, text
    return chosen


def _time(milliseconds: float) -> str:
    from .animation import format_time

    return format_time(max(1, round(milliseconds)))


def _bell(place: float, centre: float, width: float) -> float:
    return math.exp(-(((place - centre) / width) ** 2))


# --- Water -------------------------------------------------------------------

#: How bright still water is under the surface, as a share of the crest.
WATER_BODY = 0.50
#: The same on two LEDs, where the deep water is half of all there is to see.
WATER_BODY_DOT = 0.76
#: How much white the crest carries: foam, not another colour.
WATER_FOAM = 0.22
#: How far the calm surface moves, in LEDs.
WATER_LAP = 0.7
#: How many heights the water can stand at between a first puddle and full.
WATER_LEVELS = 28
#: The slosh: how often a full strip's water swings a second, how quickly it
#: settles, how far it may climb, and how long until it lies still.
SLOSH_HERTZ = 0.62
SLOSH_DAMPING = 0.11
SLOSH_REACH = 0.42
SLOSH_SECONDS = 5.2


def water_level(minutes: float, fill_minutes: float) -> int:
    """How high the water stands after this long at work, 0 to
    ``WATER_LEVELS``. Full at ``fill_minutes``; it never rises more than one
    step a minute, so a rising level is at most one write a minute."""
    minutes = max(0.0, float(minutes))
    full = max(1.0, float(fill_minutes))
    steps = max(1, min(WATER_LEVELS, int(full)))
    risen = int(min(1.0, minutes / full) * steps + 1e-9)
    return round(risen * WATER_LEVELS / steps)


def _surface(level: int, led_count: int) -> float:
    """Where the water's edge stands, in LEDs. A turn that has just begun is
    already a puddle on the first LED: working is never dark."""
    share = max(0, min(WATER_LEVELS, int(level))) / WATER_LEVELS
    least = 0.9 if led_count > 2 else 0.7
    return least + (led_count - least) * share


def _water_picture(edge: float, led_count: int, shimmer: Callable[[int], float]) -> list[float]:
    """Levels of water standing up to ``edge``: a bright crest at the edge,
    deeper water behind it, nothing beyond."""
    levels = []
    still = WATER_BODY if led_count > 2 else WATER_BODY_DOT
    for led in range(led_count):
        covered = max(0.0, min(1.0, edge - led))
        if led and led_count == 2:
            covered **= 0.6  # the second light answers early, or rising water would look dimmer
        crest = _bell(led + 0.5, max(0.5, edge - 0.35), 0.85 if led_count > 2 else 0.62)
        body = min(1.0, still + shimmer(led))
        levels.append(covered * min(1.0, body + (1.0 - body) * crest))
    return levels


def _water_paint(color: str) -> Callable[[int, float], str]:
    foam = mix(color, "#FFFFFF", WATER_FOAM * max(_parts(color)) / 255.0)

    def paint(_led: int, level: float) -> str:
        if level < 0.1:
            return "#000000"
        above = max(0.0, (level - 0.75) / 0.25)
        return shade(mix(color, foam, above), max(0.26, level))

    return paint


def _parts(color: str) -> tuple[int, int, int]:
    cleaned = color.lstrip("#")
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def _swell(seconds: float, period: float, led: int, edge: float) -> float:
    """A soft light that leaves the wall, runs through the deep part and
    meets the surface as it rises."""
    if edge < 2.0:
        return 0.0
    return 0.26 * _bell(led + 0.5, (seconds / period % 1.0) * (edge + 2.4) - 1.2, 1.0)


@lru_cache(maxsize=64)
def water(color: str, *, led_count: int, level: int, cycle_ms: int, reserve: int = ALONE) -> tuple[str, ...]:
    """Calm water at a level: the crest laps to and fro and a soft light
    wanders underneath. Closed, so it runs for as long as nothing changes."""
    period = max(2.4, cycle_ms / 1000.0 * 2.4)
    edge = _surface(level, led_count)
    lap = WATER_LAP * (1.0 if led_count > 2 else 0.5)

    def motion(seconds: float) -> list[float]:
        at = edge + lap * (math.sin(math.tau * seconds / period) - 1.0) / 2.0
        return _water_picture(max(0.55, at), led_count, lambda led: _swell(seconds, period, led, edge))

    return tuple(fit(motion, _water_paint(color), span_ms=round(period * 1000), loop=True, most_lines=8,
                     reserve_bytes=reserve))


def _slosh_hertz(rest: float, led_count: int) -> float:
    return SLOSH_HERTZ * (1.35 - 0.35 * rest / led_count)


def _sloshing_edge(seconds: float, rest: float, led_count: int, push: float) -> float:
    """A weight of water on a spring. More water swings slower and further
    from rest than a puddle does, and the ends of the strip stop it."""
    hertz = _slosh_hertz(rest, led_count)
    swing = SLOSH_REACH * led_count * push * math.exp(-SLOSH_DAMPING * math.tau * hertz * seconds)
    at = rest + swing * math.sin(math.tau * hertz * seconds)
    # Water that reaches a wall climbs back over itself.
    if at > led_count:
        at = 2 * led_count - at
    return max(0.6, at)


@lru_cache(maxsize=64)
def water_slosh(color: str, *, led_count: int, level: int, push: float) -> tuple[str, ...]:
    """The Mac moved: the water runs to one end, back, and settles. Played
    once; it comes to rest where the calm loop begins. ``push`` is how hard
    and which way, -1 to 1."""
    rest = _surface(level, led_count)
    calm_lap = WATER_LAP * (1.0 if led_count > 2 else 0.5) / 2.0
    # Even full water shows a push: it draws back from the far end.
    if rest > led_count * 0.85:
        push = -abs(push)

    def motion(seconds: float) -> list[float]:
        edge = _sloshing_edge(seconds, rest - calm_lap, led_count, push)
        return _water_picture(edge, led_count, lambda _led: 0.0)

    quarter = 0.25 / _slosh_hertz(rest, led_count)
    turns = tuple(quarter * turn for turn in (1, 3, 5, 7, 9) if quarter * turn < SLOSH_SECONDS)
    return tuple(fit(motion, _water_paint(color), span_ms=round(SLOSH_SECONDS * 1000), loop=False,
                     must=turns, good_enough=0.08))


@lru_cache(maxsize=16)
def water_finish(color: str, *, led_count: int, level: int) -> tuple[str, ...]:
    """The turn is done: the water tops up to the brim, rocks once, lies
    still in the finished colour, and goes."""
    start = _surface(level, led_count)
    rise, still = 1.1, 2.6

    def motion(seconds: float) -> list[float]:
        if seconds < rise:
            share = seconds / rise
            edge = start + (led_count + 0.35 - start) * share * share * (3.0 - 2.0 * share)
            return _water_picture(edge, led_count, lambda _led: 0.0)
        after = seconds - rise
        rock = 0.9 * math.exp(-2.2 * after) * math.sin(math.tau * 0.9 * after)
        calm = min(1.0, after / (still - rise))
        picture_now = _water_picture(led_count + 0.35 - abs(rock), led_count, lambda _led: 0.0)
        return [value + (0.8 - value) * calm for value in picture_now]

    lines = fit(motion, _water_paint(color), span_ms=round(still * 1000), loop=False, reserve_bytes=80,
                good_enough=0.08)
    return (*lines, f"{shade(color, 0.8)} 500ms cosine", "off 900ms ease-out")


# --- Falling blocks ------------------------------------------------------------

#: Rows of eight that fit the program: each is the length of three pieces.
BLOCK_ROWS: tuple[tuple[int, ...], ...] = ((3, 3, 2), (4, 2, 2), (3, 2, 3), (4, 3, 1), (3, 4, 1), (4, 1, 3))
#: The hue each piece is turned from the agent's own colour.
BLOCK_HUES: tuple[float, ...] = (0.0, -34.0, 30.0)


def _falling_piece(color: str, *, size: int, floor: int, step: float) -> str:
    """One piece entering at LED 0, falling to rest with its front on
    ``floor``. One line: the LEDs it passes light and go out again, and the
    ones it lands on stay lit."""
    first = floor - size + 1
    segments = []
    for led in range(floor + 1):
        delay = led * step
        tail = f" {_time(delay)}" if delay else ""
        if led < first:
            segments.append(f"{led}:{color} {_time((size + 1) * step)} pulse{tail}")
        else:
            segments.append(f"{led}:{color} {_time(step)}{tail}")
    return "; ".join(segments)


@lru_cache(maxsize=64)
def falling_blocks(color: str, *, led_count: int, cycle_ms: int, seed: int) -> tuple[str, ...]:
    """Tetris on one row: pieces fall and lock, the full row clicks bright,
    clears from the middle, and the next one starts."""
    from .light_frames import turned_hue

    tones = [turned_hue(color, turn) for turn in BLOCK_HUES]
    tones = tones[seed % 3:] + tones[:seed % 3]
    step = max(70.0, cycle_ms / 20.0)
    bright = mix(color, "#FFFFFF", 0.45 * max(_parts(color)) / 255.0)
    if led_count == 2:
        fall = step * 2.6
        return (
            f"off {_time(step * 3)} ease-out",
            f"0:{tones[0]} {_time(fall * 2)} pulse; 1:{tones[0]} {_time(fall)} {_time(fall)}",
            f"1:{bright} {_time(step * 2.4)} pulse",
            f"0:{tones[1]} {_time(fall)} {_time(step * 2)}",
            f"{bright} {_time(step * 4)} pulse",
            f"{tones[0]} {tones[1]} {_time(step * 2)}",
        )
    row = BLOCK_ROWS[seed % len(BLOCK_ROWS)] if led_count == 8 else (max(1, led_count - 2), 1, 1)
    lines = [f"off {_time(step * 4)} ease-out"]
    floor = led_count - 1
    for size, tone in zip(row, tones):
        lines.append(_falling_piece(tone, size=size, floor=floor, step=step))
        floor -= size
    lines.append(f"{bright} {_time(step * 4)} pulse")
    return tuple(lines)


@lru_cache(maxsize=16)
def last_block(color: str, *, led_count: int) -> tuple[str, ...]:
    """The turn is done: the piece the row was waiting for drops in, the
    whole row clicks bright, glows, and goes."""
    bright = mix(color, "#FFFFFF", 0.45)
    size = 3 if led_count > 2 else 1
    waiting = [color if led >= size else "#000000" for led in range(led_count)]
    step = 120.0
    arrive = "; ".join(
        f"{led}:{color} {_time(step)} ease-in" + (f" {_time(led * step)}" if led else "") for led in range(size)
    )
    return (
        f"{' '.join(waiting)} 280ms cosine",
        f"{' '.join(waiting)} 320ms cosine",
        arrive,
        f"{bright} 420ms pulse",
        f"{color} 700ms cosine",
        "off 900ms ease-out",
    )


# --- Newton's cradle -----------------------------------------------------------


@lru_cache(maxsize=32)
def cradle(color: str, *, led_count: int, cycle_ms: int, reserve: int = ALONE) -> tuple[str, ...]:
    """Newton's cradle: a ball swings out, falls back, and the knock comes
    out of the other side. Two LEDs are the two end balls. The loop begins
    with a ball at the top of its swing, where it hardly moves, so a turn
    that hands over there does not jump."""
    period = max(1.4, cycle_ms / 1000.0)
    resting = 0.34

    def motion(seconds: float) -> list[float]:
        swing = math.cos(math.tau * seconds / period)
        right, left = max(0.0, swing), max(0.0, -swing)
        since = (seconds + period / 4.0) % (period / 2.0)
        knock = max(0.0, 1.0 - min(since, period / 2.0 - since) / 0.09)
        if led_count == 2:
            return [max(resting + (1.0 - resting) * left**0.6, 0.62 * knock),
                    max(resting + (1.0 - resting) * right**0.6, 0.62 * knock)]
        levels = [resting + 0.42 * knock] * led_count
        last = led_count - 1
        for out, near, far in ((left, 1, 0), (right, last - 1, last)):
            levels[far] = _bell(out, 1.0, 0.55) if out else 0.0
            levels[near] = max(_bell(out, 0.0, 0.5), levels[near] if not out else 0.0)
        return levels

    return tuple(fit(motion, lambda _led, level: shade(color, level) if level > 0.1 else "#000000",
                     span_ms=round(period * 1000), loop=True, must=(period / 4.0, period * 0.75), most_lines=12,
                     reserve_bytes=reserve))


# --- Rain ------------------------------------------------------------------------


@lru_cache(maxsize=32)
def rain(color: str, *, led_count: int, cycle_ms: int, seed: int, drops: int = 4) -> tuple[str, ...]:
    """Rain on a window: a drop lands somewhere, its ring slides outward and
    dims, then another lands somewhere else, never in time."""
    from .light_frames import DIMMEST_LEVEL

    bed = shade(color, DIMMEST_LEVEL)
    pace = max(0.6, cycle_ms / 2200.0)
    # Two LEDs both light for every drop, so the drops keep further apart.
    apart = 180 if led_count == 2 else 60
    places = [(seed * 3 + index * 5 + index // 2) % led_count for index in range(drops)]
    lines = [f"{bed} {_time(180)} cosine"]
    for index, place in enumerate(places):
        wait = (apart + (seed * 97 + index * 211) % 420) * pace
        segments = [f"{place}:{color} {_time(340)} pulse {_time(wait)}"]
        for ring, level in ((1, 0.8), (2, 0.66)):
            leds = [led for led in (place - ring, place + ring) if 0 <= led < led_count]
            if leds:
                cells = " ".join(f"{led}:{shade(color, level)}" for led in leds)
                segments.append(f"{cells} {_time(380 + 60 * ring)} pulse {_time(wait + 120 * ring)}")
        lines.append("; ".join(segments))
    return tuple(lines)


# --- Caterpillar -------------------------------------------------------------------


@lru_cache(maxsize=32)
def caterpillar(color: str, *, led_count: int, cycle_ms: int) -> tuple[str, ...]:
    """A caterpillar: it reaches forward, then gathers itself up, and is off
    the end and back on at the start before you have finished smiling."""
    step = max(150.0, cycle_ms / 11.0)
    dark = "#000000"
    if led_count == 2:
        return (
            f"0:{color} {_time(step)} cosine; 1:{dark} {_time(step)} cosine",
            f"1:{color} {_time(step * 2)}",
            f"0:{dark} {_time(step * 2)} {_time(step * 0.6)}",
            f"0:{color} {_time(step * 2)} {_time(step * 0.4)}",
            f"1:{dark} {_time(step * 2)} {_time(step * 0.6)}",
        )
    lines = []
    for start in range(0, led_count, 2):
        a, b, c, d = ((start + offset) % led_count for offset in range(4))
        # No delays: a linked Dot plays this narrowed to two lights, where
        # every delayed line would cost it two.
        lines += [f"{c}:{color} {_time(step * 1.5)}", f"{d}:{color} {_time(step * 1.5)}",
                  f"{a}:{dark} {b}:{dark} {_time(step * 2.2)}"]
    return tuple(lines)


# --- Finishing ----------------------------------------------------------------------

#: Long enough for either ending to play out before the resting light.
FINISH_SECONDS = 4.2


def finish_program(motion: str, color: str, *, led_count: int, minutes: float, fill_minutes: object) -> str | None:
    """The ending a motion plays when its agent finishes, or None when it has
    none of its own."""
    if motion == BLOCKS:
        return "\n".join(last_block(color, led_count=led_count))
    if motion == WATER:
        full = fill_minutes if isinstance(fill_minutes, (int, float)) else FILL_MINUTES
        return "\n".join(water_finish(color, led_count=led_count, level=water_level(minutes, full)))
    return None
