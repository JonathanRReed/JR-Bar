"""Water's live side: true minutes, rationed sloshes, and endings that never
look like an ask, a failure or somebody else's finish."""

from __future__ import annotations

import itertools
from dataclasses import replace
from types import SimpleNamespace

import pytest

from jrbar import core_runtime, daemon_controller, light_physics
from jrbar.attention import LifecycleMode
from jrbar.light_physics import SLOSH_SECONDS
from jrbar.water_light import SLOSH_GAP_SECONDS, SLOSHES_AN_HOUR, WaterLight
from tests.test_core_runtime import headless  # noqa: F401


def agent(name: str, provider: str = "claude", helper: bool = False):
    return SimpleNamespace(agent_id=name, provider=provider, is_subagent=helper)


def test_the_minutes_are_the_oldest_main_agents_own() -> None:
    water = WaterLight()
    since = {"old": 100.0, "new": 700.0, "helper": 0.0, "other": 400.0}
    water.note_working(
        [agent("old"), agent("new"), agent("helper", helper=True), agent("other", "codex")], since, 1000.0)
    assert water.working_minutes(1000.0) == {"claude": 15, "codex": 10}
    # Only its helpers still work: theirs is the work there is.
    water.note_working([agent("helper", helper=True)], since, 1000.0)
    assert water.working_minutes(1000.0) == {"claude": 16}


def test_a_stop_keeps_the_level_for_the_finish_and_the_next_turn_starts_low() -> None:
    water = WaterLight()
    water.note_working([agent("a")], {"a": 0.0}, 0.0)
    water.note_working([], {}, 1230.0)
    assert water.minutes("claude", 9999.0) == 20
    assert water.working_minutes(9999.0) == {}
    water.note_working([agent("a")], {"a": 2000.0}, 2000.0)
    assert water.minutes("claude", 2059.0) == 0


def test_a_restless_lid_spends_a_fixed_ration() -> None:
    water = WaterLight()
    assert not water.nudge(0.1, 0.0)
    assert not water.nudge(float("nan"), 0.0)
    moved = [second for second in range(3600) if water.nudge(1.0, float(second))]
    assert len(moved) == SLOSHES_AN_HOUR
    assert min(b - a for a, b in itertools.pairwise(moved)) >= SLOSH_GAP_SECONDS
    assert water.nudge(-3.0, 3601.0)
    assert water.push(3601.0) == -1.0
    assert water.push(3601.01 + SLOSH_SECONDS) == 0.0


@pytest.fixture
def desk(headless, monkeypatch):  # noqa: F811
    """The daemon with one Claude agent working alone, its motion Water."""
    row = SimpleNamespace(provider="claude", lifecycle_mode=LifecycleMode.ACTIVE)
    clock = [5000.0]
    monkeypatch.setattr(core_runtime.time, "monotonic", lambda: clock[0])
    headless.settings = replace(
        headless.settings, colors=headless.settings.colors.with_agent_animation("claude", "water").with_blend_mode("cycle"))
    headless.current_attention_projection = SimpleNamespace(light_rows=(row,))
    headless._accessibility_display_preferences = SimpleNamespace(reduce_motion=False)
    calls: list[str] = []
    monkeypatch.setattr(headless, "schedule_water_calm", lambda: calls.append("calm"), raising=False)
    monkeypatch.setattr(headless, "schedule_event_refresh", lambda *, urgent: calls.append("refresh"), raising=False)
    return SimpleNamespace(controller=headless, row=row, clock=clock, calls=calls)


def moved(desk, push=1.0) -> bool:
    return core_runtime._cmd_lid_moved(desk.controller, {"push": push})["sloshed"]


def test_a_moved_lid_rocks_the_water_once(desk) -> None:
    assert moved(desk)
    assert desk.calls == ["calm", "refresh"]
    colors = desk.controller.agent_render_colors()
    assert (colors.render_push, colors.render_push_at) == (1.0, 5000.0)
    desk.clock[0] += SLOSH_SECONDS + 0.01
    assert desk.controller.agent_render_colors().render_push == 0.0
    assert not moved(desk)


def test_the_lid_moves_nothing_unless_water_is_all_there_is_to_see(desk) -> None:
    controller = desk.controller
    colors = controller.settings.colors
    controller.settings = replace(controller.settings, colors=colors.with_agent_animation("claude", "breathe"))
    assert not moved(desk)
    controller.settings = replace(controller.settings, colors=colors)
    desk.row.lifecycle_mode = LifecycleMode.WAITING
    assert not moved(desk)
    desk.row.lifecycle_mode = LifecycleMode.ACTIVE
    controller.current_attention_projection.light_rows = (desk.row, desk.row)
    assert not moved(desk)
    controller.current_attention_projection.light_rows = (desk.row,)
    controller._accessibility_display_preferences.reduce_motion = True
    assert not moved(desk)
    assert desk.calls == []
    with pytest.raises(core_runtime.CommandError):
        core_runtime._cmd_lid_moved(controller, {"push": "hard"})


@pytest.mark.parametrize("motion", ("water", "blocks", "breathe"))
def test_a_finish_plays_the_agents_own_ending(desk, motion) -> None:
    controller = desk.controller
    controller.settings = replace(
        controller.settings, colors=controller.settings.colors.with_agent_animation("claude", motion))
    controller.completion_sweep_provider = "claude"
    controller.completion_sweep_color = "#30D158"
    plain = daemon_controller.style_to_program(
        controller.budgeted_signal_style("completion"), 255, color="#30D158", led_count=8)
    played = controller.completion_program(255)
    assert (played != plain) == (motion != "breathe")
    assert "repeat" not in played or motion == "breathe"
    controller._accessibility_display_preferences.reduce_motion = True
    assert controller.completion_program(255) == plain


def test_an_ending_is_over_before_its_hold_is() -> None:
    from jrbar.animation import animation_duration_ms, parse_animation

    for motion in ("water", "blocks"):
        for leds in (2, 8):
            for minutes in (0, 9, 30):
                program = light_physics.finish_program(
                    motion, "#30D158", led_count=leds, minutes=minutes, fill_minutes=None)
                lasts = animation_duration_ms(parse_animation(program, led_count=leds))
                assert lasts <= light_physics.FINISH_SECONDS * 1000


def test_an_hour_of_water_and_a_restless_lid_is_a_fixed_number_of_writes() -> None:
    """The strip is written only when the program changes: at most once a
    minute for the level, and twice for each rationed slosh."""
    from jrbar.colors import ColorSettings, provider_motion_preview_program

    settings = ColorSettings.defaults().with_agent_animation("claude", "water")

    def writes(lid_moves: bool) -> int:
        water, before, count = WaterLight(), "", 0
        water.note_working([agent("a")], {"a": 0.0}, 0.0)
        for second in range(3600):
            if lid_moves:
                water.nudge(1.0, float(second))
            live = replace(settings, render_working_minutes=water.working_minutes(second),
                           render_push=water.push(second))
            program = provider_motion_preview_program("claude", "#D97757", live, led_count=8)
            count += program != before
            before = program
        return count

    still = writes(False)
    assert still <= 30
    assert writes(True) <= still + 2 * SLOSHES_AN_HOUR


@pytest.mark.parametrize("state", ("ask", "failed", "done"))
@pytest.mark.parametrize("leds", (2, 8))
def test_water_changes_nothing_about_an_ask_a_failure_or_a_finish(state: str, leds: int) -> None:
    from jrbar.colors import ColorSettings, program_for_snapshot
    from tests.light_audit import statuses

    plain = ColorSettings.defaults().with_agent_animation("claude", "steady")
    rocking = replace(plain.with_agent_animation("claude", "water"),
                      render_working_minutes={"claude": 20}, render_push=1.0, render_push_at=1.0)
    rows = statuses((1,), state)
    assert program_for_snapshot(rows, led_count=leds, colors=rocking) == program_for_snapshot(
        rows, led_count=leds, colors=plain)
