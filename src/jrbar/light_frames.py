"""Whole-strip drawings built from a few keyframes the eye reads as even.

``motion_shapes`` draws with the firmware's own envelopes. The shapes here
start from what a person sees instead: each one is a short closed loop of
pictures of the strip, and the firmware blends from each picture to the
next. Three rules shape them.

* **A fade is even to the eye.** The strip blends in linear light, where a
  plain half-cosine from dark reaches half of the *seen* brightness in the
  first quarter of its time, then sits near the top. ``rise`` and ``fall``
  split a fade a little past half way, which follows an even fade to within
  about two steps of lightness out of a hundred (``cosine`` alone is off by
  nine). The split is above the level where the strip lifts a dim colour to
  keep its hue, so the lift does not bend the fade.
* **A loop has no seam.** Every line names where each LED goes, never a bump
  that returns to wherever it was, and the last picture leads back into the
  first. The same rule makes one effect hand over to the next: the first
  line starts from whatever is lit and eases to its own picture.
* **The same inputs give the same bytes**, so an unchanged light is never
  written again.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from functools import lru_cache, wraps

from .animation import format_time

#: Where an even fade is split: the level and the share of the time.
FADE_KNEE_LEVEL = 0.55
FADE_KNEE_TIME = 0.55
#: The dimmest a moving picture goes without going out. Below about a tenth
#: of full light the strip cannot hold a colour and shows black, so a level
#: that wanders across that line switches an LED off and on.
DIMMEST_LEVEL = 0.24


def _kept(draw: Callable[..., list[str]]) -> Callable[..., list[str]]:
    """Works a drawing out once. The lights are asked for again on every
    event, nearly always for the same picture."""
    remembered = lru_cache(maxsize=32)(lambda *args, **values: tuple(draw(*args, **values)))

    @wraps(draw)
    def drawing(*args, **values) -> list[str]:
        return list(remembered(*args, **values))

    return drawing


def _shade(color: str, level: float) -> str:
    from .motion_shapes import shade

    return shade(color, level)


def _mix(color: str, other: str, weight: float) -> str:
    from .motion_shapes import mix

    return mix(color, other, weight)


def turned_hue(color: str, degrees: float) -> str:
    """``color`` turned round the hue wheel at the same seen lightness.

    Turning the hue in HLS keeps a number called lightness, not the light: a
    blue turned to violet and one turned to cyan came out twice as bright
    and half as bright as the colour they started from, so a two-tone motion
    pulsed when it was only meant to change colour. A grey has no hue and is
    returned as it is.
    """
    from .colors import hex_to_oklch, oklch_hex

    try:
        lightness, chroma, hue = hex_to_oklch(color)
    except (ValueError, IndexError):
        return color
    if chroma < 0.01 or not degrees:
        return color
    return oklch_hex(lightness, chroma, hue + float(degrees))


def picture(colors: Sequence[str], milliseconds: float, easing: str = "linear",
            before: Sequence[str] | None = None) -> str:
    """One line that blends the strip to ``colors``.

    Written the shortest way: one colour for the whole strip, the full list,
    or only the LEDs that differ from ``before`` when that is given.
    """
    timing = f"{format_time(max(1, round(milliseconds)))} {easing}"
    if len(set(colors)) == 1:
        return f"{colors[0]} {timing}"
    full = f"{' '.join(colors)} {timing}"
    if before is None:
        return full
    changed = [f"{index}:{color}" for index, (old, color) in enumerate(zip(before, colors)) if old != color]
    partial = f"{' '.join(changed) or f'0:{colors[0]}'} {timing}"
    return min((full, partial), key=len)


def closed_loop(pictures: Sequence[tuple[Sequence[str], float, str]]) -> list[str]:
    """Lines for a loop of pictures. The first names every LED, because it
    is also the line that takes over from another light."""
    lines = []
    before = None
    for colors, milliseconds, easing in pictures:
        lines.append(picture(colors, milliseconds, easing, before))
        before = colors
    return lines


def rise(low: Sequence[str] | str, high: Sequence[str] | str, milliseconds: float) -> list[str]:
    """An even fade up from ``low`` to ``high`` (one colour, or one per LED)."""
    low, high = _lists(low, high)
    knee = [_mix(a, b, FADE_KNEE_LEVEL) for a, b in zip(low, high)]
    return [
        picture(knee, milliseconds * FADE_KNEE_TIME, "ease-in"),
        picture(high, milliseconds * (1.0 - FADE_KNEE_TIME), "ease-out"),
    ]


def fall(high: Sequence[str] | str, low: Sequence[str] | str, milliseconds: float) -> list[str]:
    """The same fade backwards, which is as even to the eye."""
    low, high = _lists(low, high)
    knee = [_mix(a, b, FADE_KNEE_LEVEL) for a, b in zip(low, high)]
    return [
        picture(knee, milliseconds * (1.0 - FADE_KNEE_TIME), "ease-in"),
        picture(low, milliseconds * FADE_KNEE_TIME, "ease-out"),
    ]


def _lists(first, second) -> tuple[list[str], list[str]]:
    first = [first] if isinstance(first, str) else list(first)
    second = [second] if isinstance(second, str) else list(second)
    size = max(len(first), len(second))
    return (first * size if len(first) == 1 else first), (second * size if len(second) == 1 else second)


def field_loop(
    paint: Callable[[float, int], str], *, led_count: int, period_ms: float, keys: int = 6
) -> list[str]:
    """A slow moving cloth of light: ``paint(phase, led)`` sampled at evenly
    spaced phases round one closed cycle, blended at an even pace so nothing
    stops and starts at the pictures."""
    return closed_loop([
        ([paint(key / keys, led) for led in range(led_count)], period_ms / keys, "linear")
        for key in range(keys)
    ])


def _swirl(phase: float, place: float, waves: float, seed: float) -> float:
    """0-1: two slow waves crossing in opposite directions. Smooth in both
    directions, closed over one cycle, and never the same at two LEDs."""
    first = math.sin(math.tau * (phase + place * waves + seed))
    second = math.sin(math.tau * (phase - place * waves * 0.62 + seed * 2.7 + 0.31))
    return max(0.0, min(1.0, 0.5 + 0.31 * first + 0.27 * second))


#: How bright Drift's cloud gets, as a share of the agent's own light: it is
#: the quiet one of the effects that move.
CLOUD_CREST = 0.85


@_kept
def cloud(peak: str, *, led_count: int, cycle_ms: int, detune: float) -> list[str]:
    """Drift: one dim patch of light wandering up and down a dark strip, in
    no hurry. ``detune`` (0-1) is how small the patch is, and so how far
    each LED strays from its neighbours."""
    last = max(1, led_count - 1)
    width = 0.38 - 0.16 * detune

    def paint(phase: float, led: int) -> str:
        turn = math.tau * phase
        centre = 0.5 - 0.42 * math.cos(turn) + 0.14 * math.sin(2.0 * turn)
        level = CLOUD_CREST * math.exp(-(((led / last - centre) / width) ** 2))
        return _shade(peak, level) if level > DIMMEST_LEVEL else "#000000"

    return field_loop(paint, led_count=led_count, period_ms=cycle_ms * 3.6)


#: How far round the colour wheel Aurora's curtains reach, end to end.
AURORA_HUES = 96.0


@_kept
def aurora(peak: str, *, led_count: int, cycle_ms: int, waves: int, seed: int,
           palette: tuple[str, ...] = ()) -> list[str]:
    """Curtains of colour that never go dark: the neighbouring hues on
    either side of the agent's own pass through it, or those of
    ``palette``. The colour is the motion; the brightness only sways."""
    offset = (seed * 0.137) % 1.0

    def paint(phase: float, led: int) -> str:
        place = led / max(1, led_count - 1)
        level = 0.42 + 0.58 * _swirl(phase, place, 0.28 * waves, offset)
        turn = _swirl(phase + 0.35, place, 0.22 * waves, offset + 0.4)
        if palette:
            spot = turn * (len(palette) - 1)
            index = min(len(palette) - 2, int(spot))
            tone = _mix(palette[index], palette[index + 1], spot - index)
        else:
            tone = turned_hue(peak, (turn - 0.5) * AURORA_HUES)
        return _shade(tone, level)

    return field_loop(paint, led_count=led_count, period_ms=cycle_ms * 3.4)


#: A flame's own pace: it burns, a draught catches it, it half recovers, is
#: caught again, and stands up. A lean of None is the whole flame at once.
CANDLE_BEATS: tuple[tuple[float, float, float | None], ...] = (
    # share of the loop, height, lean
    (0.36, 0.94, -0.30),
    (0.05, 0.00, None),
    (0.08, 0.72, None),
    (0.06, 0.15, None),
    (0.13, 1.00, 0.35),
    (0.22, 0.86, None),
    (0.04, 0.20, None),
    (0.06, 0.96, None),
)


@_kept
def candle(peak: str, *, led_count: int, cycle_ms: int, bed: float, variation: float,
           seed: int) -> list[str]:
    """Flicker: one flame, so every LED moves together. It burns, ducks
    suddenly in a draught, and stands up again, and never goes out.
    ``bed`` is how bright the ducked flame stays and ``variation`` how deep
    it ducks."""
    middle = (led_count - 1) / 2.0
    start = seed % len(CANDLE_BEATS)
    nudge = math.sin(seed * 1.7) * 0.25
    pictures = []
    for share, height, lean in CANDLE_BEATS[start:] + CANDLE_BEATS[:start]:
        tall = 1.0 - (1.0 - height) * min(1.0, 0.3 + 1.4 * variation)
        colors = []
        for led in range(led_count):
            away = 0.0 if lean is None else abs(led - middle - (lean + nudge) * middle) / max(1.0, middle)
            colors.append(_shade(peak, bed + (1.0 - bed) * tall * max(0.0, 1.0 - 0.3 * away**1.6)))
        pictures.append((colors, max(100.0, share * cycle_ms * 1.5), "linear"))
    return closed_loop(pictures)


#: How warm the cooler of the Dot's two coals gets beside the hotter one.
DOT_COAL = 0.92


@_kept
def coals(peak: str, floor_color: str, *, led_count: int, cycle_ms: int, bed: float) -> list[str]:
    """Ember: a bed of coals that swells and sinks, hottest a little left of
    the middle on one breath and a little right on the next."""
    middle = (led_count - 1) / 2.0

    def profile(centre: float, heat: float) -> list[str]:
        colors = []
        for led in range(led_count):
            away = abs(led - middle - centre) / max(1.0, middle)
            # Two LEDs are two coals in one bed: they glow together, and one
            # is the hotter of the two on each breath.
            warmth = max(0.14 if led_count > 2 else DOT_COAL, 1.0 - min(1.0, away) ** 1.6)
            colors.append(_mix(floor_color, _shade(peak, bed + (1.0 - bed) * heat * warmth),
                               0.45 + 0.55 * warmth))
        return colors

    swing = middle * 0.42 if led_count > 2 else 0.5
    return closed_loop([
        (profile(-swing, 1.0), cycle_ms * 0.42, "cosine"),
        (profile(0.0, 0.0), cycle_ms * 0.58, "cosine"),
        (profile(swing, 1.0), cycle_ms * 0.42, "cosine"),
        (profile(0.0, 0.0), cycle_ms * 0.58, "cosine"),
    ])


#: How bright the Scanner's line is beside what it finds.
RADAR_LINE = 0.45
#: Where the line finds something, in steps from the start of the first of
#: two passes, for eight LEDs. Three finds, on LEDs 5, 2 and 7.
RADAR_FINDS = (5, 10, 15)


@_kept
def radar(peak: str, floor_color: str, *, led_count: int, step_ms: int, line_leds: float,
          glow: float) -> list[str]:
    """Scanner: a thin dim line runs along the strip, always the same way.
    Where it finds something that LED flares and dies away slowly behind it,
    and the second pass finds something else.

    Each program line runs from one find to the next: the last find fades
    while the sweep goes on, and the flare tops out just as the line ends.
    ``glow`` (0-1) is how long a find takes to die away.
    """
    half = (led_count + 1) // 2
    finds = RADAR_FINDS if led_count == 8 else (half, led_count + half - 1)
    dim = _mix(floor_color, peak, RADAR_LINE)
    lines = [f"{floor_color} 0ms; {finds[-1] % led_count}:{peak} 0ms"]
    before = finds[-1] - 2 * led_count
    for find in finds:
        span = (find - before) * step_ms
        faded = before % led_count
        segments = [f"{faded}:{floor_color} {format_time(round(span * (0.7 + 0.3 * glow)))}"]
        # The LED beside a flare is lost in its light, so the line picks up
        # again one further on.
        for place in range(before + 2, find):
            led = place % led_count
            if led != faded:
                # A wide line narrows beside a find, so its width never
                # makes the pass take longer.
                passing = (place - before) * step_ms
                reach = min(round(step_ms * line_leds), passing, span - passing)
                segments.append(f"{led}:{dim} {format_time(2 * reach)} pulse {format_time(passing - reach)}")
        rise = min(step_ms, 160)
        segments.append(f"{find % led_count}:{peak} {format_time(rise)} {format_time(span - rise)}")
        lines.append("; ".join(segments))
        before = find
    return lines


def dot_radar(peak: str, floor_color: str, *, pass_ms: int, glow: float, brief: bool = False) -> list[str]:
    """Scanner on two LEDs: a find flares on one and dies away slowly, then
    another on the other, sooner than the eye expects. The old find goes out
    as the new one flares, so the two are never lit alike.

    ``brief`` is for four agents taking turns: it fades in from the turn
    before, and a find always takes until the next one to die away."""
    dim = _mix(floor_color, peak, RADAR_LINE)
    rise = 140
    lines = [f"{floor_color} 0ms; 0:{dim} 0ms"]
    for found, old, share in ((1, 0, 1.2), (0, 1, 0.8)):
        fade = round(pass_ms * share) - rise
        dying = fade if brief else round(fade * (0.5 + 0.5 * glow))
        # The LED that went out keeps the time, so the wait needs no line.
        lines += [
            f"{found}:{peak} {format_time(rise)}; {old}:{floor_color} {format_time(rise)}",
            f"{found}:{dim} {format_time(dying)} ease-out; {old}:{floor_color} {format_time(fade)}" + (" ease-out" if brief else ""),
        ]
    return lines[1:] if brief else lines


def gleam(peak: str, spark: str, *, led_count: int, cycle_ms: int, bed: float) -> list[str]:
    """Glint: a strip that stays lit, and now and then one quick spark that
    runs along it and is gone, the way light catches the rim of a glass."""
    held = _shade(peak, bed)
    step = max(60, round(cycle_ms * 0.32 / led_count))
    flash = max(240, 2 * step)
    segments = [
        f"{led}:{spark} {format_time(flash)} pulse" + (f" {format_time(led * step)}" if led else "")
        for led in range(led_count)
    ]
    crossing = (led_count - 1) * step + flash
    return [f"{held} {format_time(max(200, cycle_ms - crossing))} cosine", "; ".join(segments)]


def heart(peak: str, floor_color: str, *, led_count: int, cycle_ms: int, rest_ratio: float) -> list[str]:
    """Heartbeat: a strong beat, a softer one close behind, and a long rest.
    Two LEDs are the two halves of the heart, one for each beat."""
    beats = cycle_ms * (1.0 - rest_ratio)
    up, down = max(90.0, beats * 0.24), max(110.0, beats * 0.26)
    rest = max(160.0, cycle_ms - 2 * (up + down))
    softer, between = _shade(peak, 0.8), _mix(floor_color, peak, 0.08)
    if led_count == 2:
        return closed_loop([
            ((peak, floor_color), up, "ease-in"),
            ((between, floor_color), down, "ease-out"),
            ((between, softer), up, "ease-in"),
            ((floor_color, between), down, "ease-out"),
            ((floor_color, floor_color), rest, "ease-out"),
        ])
    return [
        picture([peak], up, "ease-in"),
        picture([between], down, "ease-out"),
        picture([softer], up, "ease-in"),
        picture([between], down, "ease-out"),
        picture([floor_color], rest, "ease-out"),
    ]


def held_fill(peak: str, floor_color: str, *, led_count: int, cycle_ms: int, level: float) -> list[str]:
    """Frontier: the lit part holds still and only the LED at its edge
    reaches forward and draws back."""
    tip = min(max(0, min(led_count, round(led_count * level))), led_count - 1)
    held = _shade(peak, 0.88)

    def at(edge: str) -> list[str]:
        return [held if led < tip else edge if led == tip else floor_color for led in range(led_count)]

    knee = _mix(floor_color, peak, FADE_KNEE_LEVEL)
    return closed_loop([
        (at(knee), cycle_ms * 0.23, "ease-in"),
        (at(peak), cycle_ms * 0.20, "ease-out"),
        (at(knee), cycle_ms * 0.26, "ease-in"),
        (at(floor_color), cycle_ms * 0.31, "ease-out"),
    ])


def flower(peak: str, floor_color: str, *, led_count: int, cycle_ms: int, hold_ms: int) -> list[str]:
    """Bloom: opens from the middle, stays open, and folds in from the rim.
    Two LEDs open one after the other and fold in the other order."""
    middle = 0.0 if led_count == 2 else (led_count - 1) / 2.0
    offset = 0.0 if led_count == 2 else 0.5
    reach = max(1.0, led_count - 1 - middle - offset)

    def line(target: str, span: float, easing: str, *, inward: bool) -> str:
        segments: dict[int, list[str]] = {}
        step = span * 0.62 / reach
        for led in range(led_count):
            away = max(0.0, abs(led - middle) - offset)
            delay = round((reach - away if inward else away) * step)
            segments.setdefault(delay, []).append(f"{led}:{target}")
        return "; ".join(
            f"{' '.join(leds)} {format_time(round(span * 0.38))} {easing}"
            + (f" {format_time(delay)}" if delay else "")
            for delay, leds in segments.items()
        )

    lines = [line(peak, cycle_ms * 0.40, "ease-in", inward=False)]
    lines.append(f"{peak} {format_time(max(60, round(cycle_ms * 0.12) + int(hold_ms)))} cosine")
    lines.append(line(floor_color, cycle_ms * 0.48, "ease-out", inward=True))
    return lines


# --- The Dot -----------------------------------------------------------------
# Two LEDs cannot carry a head and a tail, so for a long time every motion that
# travels played the same wipe there and seven choices looked alike. Each of
# these keeps one thing its motion is about.


def dot_comet(peak: str, floor_color: str, *, lap_ms: int, reverse: bool, head: str | None) -> list[str]:
    """Something quick goes past and its tail hangs in the air."""
    step = max(120.0, lap_ms * 0.10)
    glow, faint = _shade(peak, 0.45), _shade(peak, 0.16)
    order = [
        ((peak, floor_color), step, "ease-in"),
        ((glow, head or peak), step * 1.2, "ease-out"),
        ((faint, glow), lap_ms * 0.26, "ease-out"),
        ((floor_color, faint), lap_ms * 0.26, "ease-out"),
        ((floor_color, floor_color), lap_ms * 0.26, "ease-out"),
    ]
    return closed_loop([(pair[::-1] if reverse else pair, span, easing) for pair, span, easing in order])


def dot_swap(first: str, second: str, *, lap_ms: int, move: float = 0.5) -> list[str]:
    """The two LEDs hold two colours and trade them. ``move`` is the share of
    the time spent moving; the rest is held."""
    half = lap_ms / 2.0
    moving = max(180.0, half * move)
    lines = []
    for pair in ((first, second), (second, first)):
        lines.append(picture(pair, min(half, moving), "cosine"))
        if half - moving >= 40.0:
            lines.append(picture(pair, half - moving, "linear"))
    return lines


def dot_shades(shades: Sequence[str], *, lap_ms: int) -> list[str]:
    """Gradient on two LEDs: both run through the same shades, there and
    back, the second a quarter of the way behind the first."""
    first, middle, last = shades
    ring = (first, middle, last, middle)
    return closed_loop([
        ((ring[turn], ring[turn - 1]), lap_ms / 4.0, "linear") for turn in range(4)
    ])


def dot_tide(peak: str, *, lap_ms: int, low: float, high: float) -> list[str]:
    """Water going back and forth between the two: one is full a quarter of
    the way ahead of the other, and neither runs dry."""
    middle = (low + high) / 2.0
    levels = ((high, middle), (middle, high), (low, middle), (middle, low))
    return closed_loop([
        ((_shade(peak, a), _shade(peak, b)), lap_ms / 4.0, "linear") for a, b in levels
    ])


def dot_meet(peak: str, floor_color: str, *, cycle_ms: int) -> list[str]:
    """One, two, together: each side answers the other, then they meet."""
    near, bed = _shade(peak, 0.5), _mix(floor_color, peak, 0.14)
    return closed_loop([
        ((near, bed), cycle_ms * 0.18, "cosine"),
        ((bed, near), cycle_ms * 0.20, "cosine"),
        ((peak, peak), cycle_ms * 0.18, "ease-in"),
        ((bed, bed), cycle_ms * 0.44, "ease-out"),
    ])


def dot_echo(peak: str, floor_color: str, *, cycle_ms: int, fade: float) -> list[str]:
    """A drop on one side, then its ring answering back and forth, weaker
    each time."""
    def ring(turn: int) -> str:
        return _mix(floor_color, peak, max(0.1, (1.0 - fade) ** turn))

    return closed_loop([
        ((peak, floor_color), cycle_ms * 0.14, "ease-in"),
        ((_mix(floor_color, peak, 0.2), ring(2)), cycle_ms * 0.20, "cosine"),
        ((ring(4), _mix(floor_color, peak, 0.12)), cycle_ms * 0.22, "cosine"),
        ((floor_color, floor_color), cycle_ms * 0.44, "ease-out"),
    ])
