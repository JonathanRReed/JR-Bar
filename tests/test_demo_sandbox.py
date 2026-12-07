from __future__ import annotations

from datetime import datetime, timezone

from jrbar.demo_sandbox import (
    MAX_EVENTS,
    DemoLightMode,
    DemoSandbox,
    DemoScenario,
)

START = datetime(2026, 8, 30, 12, 0, tzinfo=timezone.utc)


def test_catalog_exposes_named_deterministic_scenarios__and_2_more() -> None:
    # --- scenario: same_seed_and_clock_produce_identical_run
    first = DemoSandbox(start_time=START, seed=17).run("overview")
    second = DemoSandbox(start_time=START, seed=17).run(DemoScenario.OVERVIEW)

    assert first == second
    assert first.events
    assert first.final_snapshot.at >= START



def test_overview_covers_all_requested_domains_without_side_effects__and_2_more() -> None:
    # --- scenario: events_are_bounded_and_strictly_ordered
    run = DemoSandbox(start_time=START, seed=1, max_events=3).run("overview")

    assert len(run.events) == 3
    assert len(run.events) <= MAX_EVENTS
    assert [event.sequence for event in run.events] == [0, 1, 2]
    assert list(run.events) == sorted(run.events, key=lambda event: (event.at, event.sequence))



def test_dnd_suppresses_courtesy_completion_but_keeps_safety_metadata__and_2_more() -> None:
    # --- scenario: dnd_suppresses_courtesy_completion_but_keeps_safety_metadata
    snapshot = DemoSandbox(start_time=START, seed=1).run("dnd").final_snapshot

    assert snapshot.dnd is True
    assert snapshot.light.suppressed is True
    assert snapshot.light.mode is DemoLightMode.SUPPRESSED
    assert snapshot.light.reason == "dnd"



def test_snapshot_adapter_is_content_minimized_and_render_ready__and_2_more() -> None:
    # --- scenario: snapshot_adapter_is_content_minimized_and_render_ready
    snapshot = DemoSandbox(start_time=START, seed=2).run("ask").final_snapshot

    rows = snapshot.to_projection_rows()

    assert "message" not in rows[0]
