"""What a refresh remembers between events equals what it would work out afresh."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from random_world import START, World

from jrbar import agent_groups
from jrbar import ambient_effect_runtime as lights
from jrbar.agent_groups import AgentGroup, AgentGroupResolution, resolve_agent_groups
from jrbar.attention import quiet_worker_request_keys
from jrbar.models import AgentMode, AgentStatus, HookEvent, ParentLink
from jrbar.provider_facts import SourceHealth, SourceKey, WorkIdentifier, WorkKey

SEEDS = [0, 1, 2, *(pytest.param(seed, marks=pytest.mark.full_suite) for seed in range(3, 10))]


def snapshots(seed, monkeypatch, steps=250):
    world = World(seed, monkeypatch)
    for _ in range(steps):
        world.step()
        yield world, world.monitor.snapshot(check=False)


@pytest.mark.parametrize("seed", SEEDS)
def test_the_fleet_plan_is_remembered_only_while_nothing_in_it_moved(monkeypatch, seed):
    remembering, plans = SimpleNamespace(), set()
    for world, snapshot in snapshots(seed, monkeypatch):
        state = world.monitor.operator_state
        remembering.last_snapshot = snapshot
        before = getattr(remembering, "_ambient_fleet_plan", None)
        fresh = lights._fleet_plan(SimpleNamespace(last_snapshot=snapshot, _ambient_fleet_plan=before), state)
        assert lights._fleet_plan(remembering, state) == fresh
        plans.add((fresh.mode, fresh.member_slots))
    assert len(plans) > 5


def test_the_fleet_is_planned_again_when_any_part_of_it_moves(monkeypatch):
    """A parent, a group, or which work a row stands for: each one alone moves the bands."""
    world = World(0, monkeypatch)
    for name in ("one", "two"):
        world.offset += 1.0
        world.monitor.ingest_record(HookEvent("claude", world.stamp(world.now), "UserPromptSubmit", {
            "hook_event_name": "UserPromptSubmit", "session_id": name}, session_id=name))
    snapshot, state = world.monitor.snapshot(check=False), world.monitor.operator_state
    one, two = state.works
    rows = {row.work_key: row for row in snapshot.statuses}
    joined = AgentGroup("group:one", rows[one.key].agent_id, "claude",
                        (rows[one.key].agent_id, rows[two.key].agent_id), ())
    swapped = tuple(replace(row, work_key=other) for row, other in (
        (rows[one.key], two.key), (rows[two.key], one.key)))

    def seen(statuses, *groups):
        return SimpleNamespace(statuses=statuses, stale_statuses=(),
                               agent_group_resolution=AgentGroupResolution(groups, frozenset()))

    apart = replace(state, works=(one, replace(two, parent_key=one.key)))
    controller, bands = SimpleNamespace(), []
    for snapshot, works in ((seen(snapshot.statuses), state), (seen(snapshot.statuses), apart),
                            (seen(snapshot.statuses), state), (seen(snapshot.statuses, joined), state),
                            (seen(swapped, joined), state)):
        controller.last_snapshot = snapshot
        bands.append(tuple(name for name, _, _ in lights._fleet_plan(controller, works).member_slots))
    first, second = (lights._opaque_work_identity(work.key, "fleet") for work in (one, two))
    assert [set(names) for names in bands] == [{first, second}, {first}, {first, second}, {first}, {second}]


@pytest.mark.parametrize("seed", SEEDS)
def test_a_remembered_grouping_is_the_one_the_rows_have_now(monkeypatch, seed):
    calls, kept = Counter(), agent_groups._resolve_agent_groups

    def resolve(*args):
        calls["worked out"] += 1
        return kept(*args)

    monkeypatch.setattr(agent_groups, "_resolve_agent_groups", resolve)
    monkeypatch.setattr(agent_groups, "_resolved", {})
    for world, snapshot in snapshots(seed, monkeypatch):
        rows, now = (*snapshot.statuses, *snapshot.stale_statuses), snapshot.collected_at.timestamp()
        # As a refresh asks: every row, in another order, some, and one twice.
        for some in (rows, rows[::-1], rows[: len(rows) // 2], (*rows, *rows[:1]), (*rows, *(
                replace(row, work_key=None) for row in rows[:1]))):
            before = calls["worked out"]
            found = resolve_agent_groups(some, now=now)
            calls["here"] += calls["worked out"] - before
            assert found == kept(some, (), now, agent_groups.LINEAGE_MAX_AGE_SECONDS)
    assert 0 < calls["here"] < 250 * 5 * 0.8


def test_a_grouping_is_worked_out_again_when_a_devin_session_stops_or_an_id_is_claimed_twice():
    now = START.wall_epoch
    stamp = datetime.fromtimestamp(now, timezone.utc)

    def row(agent_id, **options):
        return AgentStatus(provider=agent_id.split(":")[0], agent_id=agent_id, display_name="", updated_at=stamp,
                           event_name="Synthetic", mode=options.pop("mode", AgentMode.WORKING), **options)

    one, two, lost = row("devin:session:one"), row("devin:session:two"), row("devin:agent:lost")
    assert resolve_agent_groups((one, two, lost), now=now).unlinked_workers == {lost.agent_id}
    for done in (replace(two, mode=AgentMode.COMPLETED), replace(two, stale=True)):
        assert not resolve_agent_groups((one, done, lost), now=now).unlinked_workers

    source = SourceKey("claude", "hooks", "local:01", "live_agent_events")
    main = row("claude:session:main", work_key=WorkKey(source, WorkIdentifier("main")))
    other = replace(main, work_key=WorkKey(source, WorkIdentifier("other")))
    helper = row("codex:session:helper", parent_links=(ParentLink("codex:session:helper", main.agent_id, "t3code", now),))
    assert not resolve_agent_groups((main, helper), now=now).unlinked_workers
    assert resolve_agent_groups((other, main, helper), now=now).unlinked_workers == {helper.agent_id}


@pytest.mark.parametrize("seed", SEEDS)
def test_quiet_worker_asks_match_a_pass_over_every_work(monkeypatch, seed):
    asks = 0
    for world, snapshot in snapshots(seed, monkeypatch):
        state, resolution = world.monitor.operator_state, snapshot.agent_group_resolution
        statuses = (*snapshot.statuses, *snapshot.stale_statuses)
        grouped = {(row.provider, row.agent_id.split(":", 2)[2]) for row in statuses
                   if row.is_subagent and row.agent_id not in resolution.unlinked_workers}
        seen = {(row.provider, row.agent_id.split(":", 2)[-1]) for row in statuses}
        works = {work.key: (work.key.source_key.provider_id, work.key.work_id.value) for work in state.works}
        workers = {work.key for work in state.works if works[work.key] in grouped
                   or (work.parent_key in works and works[work.key] not in seen)}
        expected = {request.key for request in state.requests if request.quieted or request.key.work_key in workers}
        assert quiet_worker_request_keys(
            state, subagent_asks_alert=False, statuses=statuses, resolution=resolution) == expected
        asks += len(state.requests)
    assert asks


def test_a_recovery_reads_the_first_unhealthy_reading_of_its_source():
    def work(source, health):
        return SimpleNamespace(key=SimpleNamespace(source_key=source), source_health=health)

    healthy, partial, lost = SourceHealth.HEALTHY, SourceHealth.PARTIAL, SourceHealth.UNAVAILABLE
    works = (work("a", healthy), work("b", lost), work("a", partial), work("a", lost), work("c", healthy))
    assert [lights._source_health(works, name) for name in "abcd"] == [partial, lost, healthy, None]
