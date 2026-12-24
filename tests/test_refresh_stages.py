"""What a refresh remembers between events equals what it would work out afresh."""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from random_world import START, World

from jrbar import agent_groups, core_projection
from jrbar import ambient_effect_runtime as lights
from jrbar.agent_groups import AgentGroup, AgentGroupResolution, resolve_agent_groups
from jrbar.attention import actionable_request, quiet_waiting_worker_ids, quiet_worker_request_keys
from jrbar.core_projection import SessionExtras, StateProjectionMemo, build_state_document
from jrbar.models import AgentMode, AgentStatus, HookEvent, ParentLink
from jrbar.provider_facts import NextActor, SourceHealth, SourceKey, WorkIdentifier, WorkKey
from jrbar.session_navigation import t3_open_targets
from jrbar.settings import AgentMonitorSettings

SEEDS = [0, 1, 2, *(pytest.param(seed, marks=pytest.mark.full_suite) for seed in range(3, 10))]


def snapshots(seed, monkeypatch, logs, steps=250):
    with World(seed, monkeypatch, logs=logs) as world:
        for _ in range(steps):
            world.step()
            yield world, world.monitor.snapshot(check=False)


@pytest.mark.parametrize("seed", SEEDS)
def test_the_fleet_plan_is_remembered_only_while_nothing_in_it_moved(tmp_path, monkeypatch, seed):
    remembering, plans = SimpleNamespace(), set()
    for world, snapshot in snapshots(seed, monkeypatch, tmp_path):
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
def test_a_remembered_grouping_is_the_one_the_rows_have_now(tmp_path, monkeypatch, seed):
    calls, kept = Counter(), agent_groups._resolve_agent_groups

    def resolve(*args):
        calls["worked out"] += 1
        return kept(*args)

    monkeypatch.setattr(agent_groups, "_resolve_agent_groups", resolve)
    monkeypatch.setattr(agent_groups, "_resolved", {})
    for world, snapshot in snapshots(seed, monkeypatch, tmp_path):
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
def test_quiet_worker_asks_match_a_pass_over_every_work(tmp_path, monkeypatch, seed):
    asks = 0
    for world, snapshot in snapshots(seed, monkeypatch, tmp_path):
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


class ProcessFacts:
    """What the process registry says about sessions, moving on its own."""

    def __init__(self, seed):
        self.random, self.by_id, self.snoozed, self.cleared = random.Random(seed), {}, {}, {}

    def step(self, world, rows):
        pick, some = self.random.choice, [row for row in rows if self.random.random() < 0.1]
        for row in some:
            name, now = row.agent_id, world.now
            kind = self.random.randrange(4)
            if kind == 0:
                self.by_id[name] = SessionExtras(
                    pid=pick([None, 7]), origin=pick([None, {"kind": "synthetic"}]), process_alive=pick([None, True, False]),
                    cwd=pick([None, "/synthetic/p2"]), name=pick([None, "Synthetic title"]),
                    provider_ended=pick([None, True, False]), started_at=pick([None, now - 50]))
            elif kind == 1:
                self.snoozed[name] = pick([None, now + 60])
            elif kind == 2:
                self.cleared[name] = now
            else:
                self.by_id.pop(name, None)


@pytest.mark.parametrize("seed", SEEDS)
def test_a_state_document_from_remembered_rows_is_the_one_built_afresh(tmp_path, monkeypatch, seed):
    memo, facts, seen = StateProjectionMemo(), ProcessFacts(seed), Counter()
    settings = AgentMonitorSettings()
    built = core_projection.session_document

    def count(*args, **options):
        seen["built"] += 1
        return built(*args, **options)

    monkeypatch.setattr(core_projection, "session_document", count)
    for world, snapshot in snapshots(seed, monkeypatch, tmp_path):
        rows = (*snapshot.statuses, *snapshot.stale_statuses)
        facts.step(world, rows)
        waiting = quiet_waiting_worker_ids(rows, settings, resolution=snapshot.agent_group_resolution)
        turned = replace(snapshot.operator_state, works=tuple(
            replace(work, next_actor=NextActor.NONE) for work in snapshot.operator_state.works))
        for later, state in ((0.0, snapshot.operator_state), (0.0, turned), (700.0, turned)):
            # Time alone moves quiet agents, asks and failures: no event came.
            options = {
                "now": world.now + later, "generation": 1, "snapshot": snapshot,
                "ask_statuses": [row for row in rows if actionable_request(row, settings)],
                "unseen_completion_ids": {row.agent_id for row in rows if row.mode is AgentMode.COMPLETED},
                "operator_state": state, "extras_by_id": dict(facts.by_id),
                "snoozed_until_by_id": dict(facts.snoozed), "acknowledged_keys": [
                    SimpleNamespace(agent_id=name, completed_at_epoch=at) for name, at in facts.cleared.items()],
                "quiet_worker_ids": waiting,
            }
            before = seen["built"]
            document = build_state_document(**options, projection_memo=memo)
            if seen["frames"] % 50 == 49:
                assert document == build_state_document(**options, projection_memo=memo, check_memo=True)
            seen["frames"] += 1
            seen["again"] += seen["built"] - before
            seen["rows"] += len(rows)
            seen["quiet"] += sum(bool(row.get("quiet")) for row in document["sessions"])
            seen["asks"] += len(document["asks"])
            assert document == build_state_document(**options)
    # A row with an ask is always made again. Most others are not.
    assert seen["again"] - seen["asks"] < (seen["rows"] - seen["asks"]) * 0.7, seen
    assert seen["quiet"] and seen["asks"], seen
    assert memo.check_counts() == {"checks": 15, "differed": 0, "fields": {}}


def test_a_check_counts_a_wrong_panel_row_and_puts_it_right(monkeypatch):
    world = World(0, monkeypatch)
    world.monitor.ingest_record(HookEvent("claude", world.stamp(world.now), "UserPromptSubmit", {
        "hook_event_name": "UserPromptSubmit", "session_id": "one"}, session_id="one"))
    memo, options = StateProjectionMemo(), {
        "now": world.now, "generation": 1, "snapshot": world.monitor.snapshot(check=False), "ask_statuses": [],
        "unseen_completion_ids": ()}
    right = build_state_document(**options, projection_memo=memo)
    (_, remembered), = memo.sessions.values()
    remembered["cwd"] = "/synthetic/elsewhere"
    assert build_state_document(**options, projection_memo=memo) != right
    assert build_state_document(**options, projection_memo=memo, check_memo=True) == right
    assert memo.check_counts() == {"checks": 1, "differed": 1, "fields": {"cwd": 1}}
    assert build_state_document(**options, projection_memo=memo) == right
    build_state_document(**options, projection_memo=memo, check_memo=True)
    assert memo.check_counts() == {"checks": 2, "differed": 1, "fields": {"cwd": 1}}


def test_each_fact_a_name_or_an_open_target_is_made_from_makes_it_afresh():
    now = START.wall_epoch
    link = ParentLink("codex:session:helper", "claude:session:main", "t3code", now)
    main = AgentStatus(provider="claude", agent_id="claude:session:main", display_name="", mode=AgentMode.WORKING,
                       updated_at=datetime.fromtimestamp(now, timezone.utc), event_name="Synthetic", session_id="main",
                       cwd="/synthetic/p1", session_title="Synthetic task", t3_thread_id="th-1")
    helper = replace(main, provider="codex", agent_id=link.child, session_id="helper", session_title=None,
                     t3_thread_id=None, parent_links=(link,))
    untitled = replace(main, session_title=None)
    untitled_worker = replace(helper, agent_id="codex:agent:helper", parent_links=(
        replace(link, child="codex:agent:helper"),))

    def both(memo, rows, extras):
        grouped = resolve_agent_groups(rows, now=now)
        names, dated = memo.names(rows, extras, grouped)
        fresh, fresh_dated = core_projection.session_name_parts(rows, extras_by_id=extras, group_resolution=grouped)
        targets = memo.open_targets(rows, grouped, now=now)
        assert {key: (name, dated[key]() if key in dated else None) for key, name in names.items()} == {
            key: (name, fresh_dated[key]() if key in fresh_dated else None) for key, name in fresh.items()}
        assert targets == t3_open_targets(rows, now=now, resolution=grouped)
        return names, [*dated], targets

    # One fact at a time, each against the frame before it.
    for before, after, extras in (
        (main, replace(main, session_title="Another task"), {}), (untitled, replace(untitled, cwd="/synthetic/p2"), {}),
        (untitled, replace(untitled, project="Named"), {}), (untitled, replace(untitled, started_at=now), {}),
        (untitled, replace(untitled, display_name="Shown name"), {}), (untitled, replace(untitled, provider="grok"), {}),
        (untitled, untitled, {main.agent_id: SessionExtras(name="From its file")}),
        (main, replace(main, t3_thread_id=None), {}), (main, replace(main, t3_open_url="t3code://threads/env/th-1"), {}),
    ):
        memo = StateProjectionMemo()
        assert both(memo, (before, helper), {}) != both(memo, (after, helper), extras)
    for rows in ((main, helper), (main, replace(helper, parent_links=()))), ((helper, main), (helper, replace(
            main, agent_id="claude:session:other"))), ((main, untitled_worker), (main, replace(untitled_worker, parent_links=(
            replace(link, child=untitled_worker.agent_id, parent="claude:session:gone"),)))):
        memo = StateProjectionMemo()
        assert both(memo, rows[0], {}) != both(memo, rows[1], {})
