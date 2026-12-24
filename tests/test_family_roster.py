"""The roster recomputes only what an event touched, and says what a full rebuild says."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

import pytest
from random_world import World

from jrbar import collector, ipc
from jrbar.family_roster import roster_differences
from jrbar.live_captions import current_captions
from jrbar.models import AgentMode, AgentStatus, HookEvent, ParentLink
from jrbar.operator_state import active_silence_seconds_for
from jrbar.providers import PROVIDER_SPECS


def assert_same(world, step):
    """Both ways from the same inputs, for the panel's rows and the liveness sweep's."""
    monitor = world.monitor
    now = collector._canonical_datetime(world.now)
    with monitor.lock:
        monitor._expire_restored_asks_locked(now)
        monitor._reapply_acknowledgements_locked()
        state = monitor.operator_state
        overlays = {**monitor._status_overlays_by_work_key,
                    **current_captions(monitor._caption_overlays, state.works_by_key)}
        inputs = (state, overlays, monitor._supplemental_statuses_locked(state), now)
    for retain in (False, True):
        options = {"health": monitor.restore_health, "retain_liveness_candidates": retain}
        quick = monitor._roster_snapshot(*inputs, **options)
        supplemental = inputs[2]
        projection = collector._CanonicalProjection()
        works, supplemental = projection.select(state, inputs[1], supplemental, now, 3600.0)
        whole = collector._snapshot_from_operator_state(
            state, events=(), sources=(), collected_at=now, restore_health=monitor.restore_health,
            supplemental_statuses=supplemental, stale_after_seconds=monitor.stale_after_seconds,
            tool_running_timeout_seconds=monitor.tool_running_timeout_seconds,
            completed_visible_seconds=monitor.completed_visible_seconds,
            idle_visible_seconds=monitor.idle_visible_seconds,
            post_tool_working_visible_seconds=monitor.post_tool_working_visible_seconds,
            canonical_projected_uses_age_windows=False, session_is_live=monitor.session_is_live,
            dismissed_asks=world.dismissed, retain_liveness_candidates=retain,
            project_works=lambda requests, works=works: projection.project(works, inputs[1], requests))
        for name in ("statuses", "stale_statuses", "aggregate"):
            assert getattr(quick, name) == getattr(whole, name), (step, retain, name)
        for name in ("statuses", "stale_statuses"):
            assert not roster_differences(getattr(whole, name), getattr(quick, name)), (step, retain, name)
        if retain:
            shown = monitor.liveness_statuses_by_key()
        else:
            snapshot = monitor.snapshot(check=False)
            shown = {row.agent_id: row for row in (*snapshot.statuses, *snapshot.stale_statuses)}
        assert shown == {row.agent_id: row for row in (*whole.statuses, *whole.stale_statuses)}, (step, retain)
    return (*whole.statuses, *whole.stale_statuses)


@pytest.mark.parametrize("restarts", [False, True])
@pytest.mark.parametrize("seed", [0, 1, 2, *(pytest.param(seed, marks=pytest.mark.full_suite) for seed in range(3, 10))])
def test_the_roster_matches_a_full_rebuild_after_every_event(tmp_path, monkeypatch, seed, restarts):
    seen, claim = Counter(), ipc._claim_admission

    def claimed(*args):
        admission = claim(*args)
        seen["late"] += admission is not None
        return admission

    monkeypatch.setattr(ipc, "_claim_admission", claimed)
    with World(seed, monkeypatch, tmp_path / "latest.json" if restarts else None, logs=tmp_path) as world:
        for step in range(250):
            world.step()
            rows = assert_same(world, step)
            seen["rows"] += len(rows)
            seen["tools"] += sum(row.tool_name is not None for row in rows)
            seen["compacting"] += sum(row.event_name == "PreCompact" for row in rows)
            seen["jobs"] += sum(row.mode is AgentMode.LONG_TASK_PROGRESS and row.event_name == "Stop" for row in rows)
    assert seen["rows"] > 1000 and all(seen[kind] for kind in ("late", "tools", "compacting", "jobs")), seen


def test_a_worker_known_only_by_a_link_keeps_its_parent_working_until_its_limit(monkeypatch):
    """The link is what makes them one family, and 600 seconds is what ends it."""
    world = World(0, monkeypatch)
    parent, child = "claude:session:main", "codex:session:helper"
    world.monitor.ingest_record(HookEvent("claude", world.stamp(world.now), "Stop",
                                          {"hook_event_name": "Stop", "session_id": "main"}, session_id="main"))
    assert_same(world, "alone")
    row = AgentStatus(
        provider="codex", agent_id=child, display_name="", mode=AgentMode.TOOL_RUNNING, session_id="helper",
        updated_at=world.stamp(world.now), event_name="T3", parent_links=(ParentLink(child, parent, "t3code", world.now),))
    world.monitor.replace_external_statuses("t3code", [row])

    def parent_mode():
        # Its process is seen, so the shorter silence rule does not end it first.
        world.monitor.note_live_sessions([("claude", "main")])
        assert_same(world, world.offset)
        snapshot = world.monitor.snapshot(check=False)
        return next((status.mode for status in (*snapshot.statuses, *snapshot.stale_statuses)
                     if status.agent_id == parent), None)

    assert parent_mode() is AgentMode.WORKING
    world.offset = 599.9
    assert parent_mode() is AgentMode.WORKING
    world.offset = 600.1
    assert parent_mode() is not AgentMode.WORKING
    assert world.monitor.roster_check_counts()["differed"] == 0


def two_sessions(monkeypatch):
    world = World(0, monkeypatch)
    for name in ("one", "two"):
        world.monitor.ingest_record(HookEvent(
            "claude", world.stamp(world.now), "UserPromptSubmit",
            {"hook_event_name": "UserPromptSubmit", "session_id": name, "cwd": f"/synthetic/{name}"},
            session_id=name, cwd=f"/synthetic/{name}"))
    world.monitor.snapshot()
    # A full rebuild starts the families over; this pass fills them again,
    # past the limits an event reaches at once.
    world.offset = 1.0
    world.monitor.snapshot(check=False)
    return world


def test_the_roster_knows_every_providers_silence_limit(monkeypatch):
    """A limit missing here ends a row late, once something else touches it."""
    roster = World(0, monkeypatch).monitor._family_roster(False)
    assert {active_silence_seconds_for(spec.provider) for spec in PROVIDER_SPECS} <= set(roster._limits)


def test_a_hook_recomputes_its_own_session_and_leaves_the_other_row_alone(monkeypatch):
    world = two_sessions(monkeypatch)
    before = {row.session_id: row for row in world.monitor.snapshot(check=False).statuses}
    roster = world.monitor._family_roster(False)
    counted = roster.recomputed
    world.offset = 2.0
    world.monitor.ingest_record(HookEvent(
        "claude", world.stamp(world.now), "PreToolUse",
        {"hook_event_name": "PreToolUse", "session_id": "one", "tool_name": "Read", "tool_use_id": "t1"},
        session_id="one", tool_name="Read"))
    after = {row.session_id: row for row in world.monitor.snapshot(check=False).statuses}
    assert roster.recomputed - counted == 1
    assert after["one"].mode is AgentMode.TOOL_RUNNING
    assert after["two"] is before["two"]


def test_a_missed_change_is_corrected_and_counted_without_its_content(monkeypatch):
    world = two_sessions(monkeypatch)
    family = world.monitor._family_roster(False)._families()[0]
    world.monitor.liveness_statuses_by_key()
    sweep = world.monitor._family_roster(True)
    assert sweep._families()
    family.rows = tuple(replace(row, message="synthetic wrong text") for row in family.rows)
    assert any(row.message for row in world.monitor.snapshot(check=False).statuses)
    assert world.monitor.roster_unchecked
    world.offset = collector.ROSTER_CHECK_SECONDS + 1
    assert not any(row.message for row in world.monitor.snapshot().statuses)
    assert not world.monitor.roster_unchecked
    assert not sweep._families()  # The process sweep's rows start over too.
    assert world.monitor.roster_check_counts() == {"checks": 2, "differed": 1, "fields": {"message": 1}}
    assert not any(row.message for row in world.monitor.snapshot(check=False).statuses)


def test_rows_t3_no_longer_reports_are_not_recomputed(monkeypatch):
    """T3 Code closed: its rows stay for their links, and stay the same objects."""
    world = two_sessions(monkeypatch)
    row = AgentStatus(
        provider="claude", agent_id="claude:session:one", display_name="", mode=AgentMode.WORKING, session_id="one",
        updated_at=world.stamp(world.now), event_name="T3", t3_thread_id="th-1")
    world.monitor.replace_external_statuses("t3code", [row])
    world.monitor.replace_external_statuses("t3code", ())
    world.offset = 2.0
    world.monitor.snapshot(check=False)
    roster = world.monitor._family_roster(False)
    counted, revision = roster.recomputed, world.monitor.revision
    for _ in range(3):
        world.monitor.replace_external_statuses("t3code", ())
        world.monitor.snapshot(check=False)
    assert (roster.recomputed, world.monitor.revision) == (counted, revision)
