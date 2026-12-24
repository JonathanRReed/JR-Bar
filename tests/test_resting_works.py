"""The reducer passes over a finished day's sessions only when it has to, with the same result."""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import replace

import pytest
from random_world import World

from jrbar import collector, ipc, operator_state
from jrbar.capacity_types import SourceKey
from jrbar.operator_state import (
    BootIdentifier,
    CanonicalRequestTruth,
    ClockSample,
    empty_operator_state,
    reduce_operator_state,
)
from jrbar.provider_facts import (
    EventToken,
    NextActor,
    ObservationAuthority,
    ProviderFactBatch,
    ProviderRequestFact,
    ProviderRequestState,
    ProviderWatermark,
    ProviderWorkFact,
    RequestIdentifier,
    RequestKey,
    RequestKind,
    SourceFreshness,
    SourceHealth,
    WatermarkBasis,
    WorkIdentifier,
    WorkKey,
    WorkLifecycle,
)

RESULT = ("state", "events", "invalidations", "diagnostics", "changed_works")


def forget_resting(state):
    """The same state, for which the reducer passes over every work."""
    return replace(state, _reduced_tables=replace(state._tables, resting=None))


def both_ways(passes):
    def reduce(previous, batch, **options):
        short = reduce_operator_state(previous, batch, **options)
        whole = reduce_operator_state(forget_resting(previous), batch, **options)
        for name in RESULT:
            assert getattr(short, name) == getattr(whole, name), name
        assert dict(short.state.works_by_key) == {work.key: work for work in short.state.works}
        resting, reference = short.state._tables.resting, whole.state._tables.resting
        if resting is not None and reference is not None:
            # Nobody rests who should not. Waking up late is allowed, not this.
            assert resting.keys <= reference.keys
            assert resting.awake == short.state.works_by_key.keys() - resting.keys
        before = previous._tables.resting
        passes["short" if before is not None and before.rest_through(batch, options["clock"]) and before.keys
               else "whole"] += 1
        return short

    return reduce


@pytest.mark.parametrize("restarts", [False, True])
@pytest.mark.parametrize("seed", [0, 1, 2, *(pytest.param(seed, marks=pytest.mark.full_suite) for seed in range(3, 12))])
def test_a_short_pass_reduces_to_what_a_whole_pass_does(tmp_path, monkeypatch, seed, restarts):
    passes = Counter()
    monkeypatch.setattr(collector, "reduce_operator_state", both_ways(passes))
    with World(seed, monkeypatch, tmp_path / "latest.json" if restarts else None, logs=tmp_path) as world:
        for step in range(1000):
            world.step()
            # What a session last said leaves with the session.
            assert world.monitor._status_overlays_by_work_key.keys() <= world.monitor.operator_state.works_by_key.keys()
            if step % 5 == 0:
                world.monitor.snapshot()
    assert passes["short"] > 100 and passes["whole"] > 50, passes


SOURCES = tuple(SourceKey(provider, adapter, "local:01", "live_agent_events")
                for provider, adapter in (("claude", "hooks"), ("codex", "transcript"), ("devin", "hooks")))
AUTHORITIES = (ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,) * 80 + (
    ObservationAuthority.FALLBACK_OBSERVATION,) * 19 + (ObservationAuthority.AUTHORITATIVE_PROVIDER,)
HEALTH = (SourceHealth.HEALTHY,) * 4 + (SourceHealth.PARTIAL, SourceHealth.UNAVAILABLE)


class Facts:
    """Random fact batches: other sources, authorities, health, order, new turns, late events and a clock that jumps."""

    def __init__(self, seed):
        self.random = random.Random(seed)
        self.wall, self.monotonic, self.count = 1_800_000_000.0, 100.0, 0
        self.health = dict.fromkeys(SOURCES, SourceHealth.HEALTHY)

    def step(self):
        pick, self.count = self.random.choice, self.count + 1
        roll = self.random.random()
        forward = pick([0.0, 0.1, 1.0, 20.0]) if roll < 0.85 else pick([600.0, 1799.0, 1801.0, 4000.0])
        if roll > 0.993:
            forward = 86_000.0
        self.wall += forward
        self.monotonic += forward
        if self.random.random() < 0.01:
            self.wall += pick([-3.0, -1700.0, -30_000.0, 40.0])  # The clock is set; no time passed.
        source = pick(SOURCES)
        if self.random.random() < 0.01:
            self.health[source] = pick(HEALTH)
        stamp = max(0.0, self.wall - pick([0.0, 0.0, 0.0, 0.0, 1.0, 900.0]))
        sequence = pick([None, None, None, self.random.randrange(self.count + 1)])
        basis = WatermarkBasis.PROVIDER_EVENT_ID if sequence is None else WatermarkBasis.PROVIDER_SEQUENCE
        mark = ProviderWatermark(source, basis, stamp, EventToken(f"event:{self.count:06}"), sequence, 10)
        key = WorkKey(source, WorkIdentifier(f"work:{self.random.randrange(40):02}"))
        works, requests = (), ()
        if self.random.random() < 0.8:
            lifecycle = pick([WorkLifecycle.ACTIVE, WorkLifecycle.ACTIVE, WorkLifecycle.COMPLETED,
                              WorkLifecycle.COMPLETED, WorkLifecycle.WAITING])
            parent = WorkKey(source, WorkIdentifier(f"work:{self.random.randrange(40):02}"))
            works = (ProviderWorkFact(
                key, lifecycle, mark, f"{source.provider_id.title()} {key.work_id.value}", parent if self.random.random() < 0.2 and parent != key else None,
                {WorkLifecycle.ACTIVE: NextActor.PROVIDER}.get(lifecycle, NextActor.USER),
                starts_turn=lifecycle is WorkLifecycle.ACTIVE and self.random.random() < 0.5),)
        if self.random.random() < 0.2:
            asked = RequestKey(key, RequestIdentifier(f"request:{self.random.randrange(3)}"))
            state = pick([ProviderRequestState.LIVE, ProviderRequestState.LIVE, ProviderRequestState.RESOLVED])
            requests = (ProviderRequestFact(asked, state, RequestKind.PERMISSION, NextActor.USER, mark),)
        batch = ProviderFactBatch(
            source_key=source, observation_authority=pick(AUTHORITIES),
            source_health=self.health[source],
            source_freshness=SourceFreshness.FRESH if self.random.random() < 0.97 else SourceFreshness.STALE,
            observed_at_epoch=self.wall, watermark=mark, work_facts=works, request_facts=requests, diagnostics=())
        late = {"_replay": ipc._ReplayAdmission(mark, self.wall, ipc._REPLAY_AUTHORITY)} if self.random.random() < 0.25 else {}
        return batch, {"clock": ClockSample(self.wall, self.monotonic, BootIdentifier("boot:01")), **late}


def putting_back_every_mark(previous, batch, **options):
    """A pass that also restores the order mark of every question, retired or not."""
    covers = operator_state._floor_covers
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(operator_state, "_floor_covers", lambda floor, row: (
            not isinstance(row, CanonicalRequestTruth) and covers(floor, row)))
        return reduce_operator_state(forget_resting(previous), batch, **options)


@pytest.mark.parametrize("seed", range(6))
def test_short_and_whole_passes_agree_on_any_facts(monkeypatch, seed):
    monkeypatch.setattr(operator_state, "MAX_CANONICAL_REQUESTS", 10)
    monkeypatch.setattr(operator_state, "MAX_CANONICAL_WORKS", 60)
    passes = Counter()
    reduce, facts, state = both_ways(passes), Facts(seed), empty_operator_state()
    for _ in range(2500):
        batch, options = facts.step()
        marked = putting_back_every_mark(state, batch, **options)
        result = reduce(state, batch, **options)
        for name in RESULT:
            assert getattr(result, name) == getattr(marked, name), name
        state = result.state
    assert passes["short"] > 500 and passes["whole"] > 100, passes


def test_a_tool_event_leaves_every_other_question_alone():
    """Hundreds of open and answered questions cost one session's event nothing."""
    source, start = SOURCES[0], 1_800_000_000.0

    def step(state, count, at, name, *, asked=None):
        mark = ProviderWatermark(source, WatermarkBasis.PROVIDER_EVENT_ID, at, EventToken(f"event:{count:06}"), None, 10)
        key = WorkKey(source, WorkIdentifier(name))
        batch = ProviderFactBatch(
            source_key=source, observation_authority=ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
            source_health=SourceHealth.HEALTHY, source_freshness=SourceFreshness.FRESH, observed_at_epoch=at, watermark=mark,
            work_facts=(ProviderWorkFact(key, WorkLifecycle.WAITING if asked else WorkLifecycle.ACTIVE, mark, f"Claude {name}", None,
                                         NextActor.USER if asked else NextActor.PROVIDER),),
            request_facts=(ProviderRequestFact(RequestKey(key, RequestIdentifier("request:1")), asked,
                                               RequestKind.PERMISSION, NextActor.USER, mark),) if asked else (),
            diagnostics=())
        return reduce_operator_state(state, batch, clock=ClockSample(at, at - start + 100.0, BootIdentifier("boot:01"))).state

    state = empty_operator_state()
    for index in range(20):
        state = step(state, index, start + index, f"work:{index:02}", asked=ProviderRequestState.LIVE)
    # Past the retention of an order mark, with one session still working.
    for index in range(20, 23):
        state = step(state, index, start + 4000.0 + index, "work:busy")
    before = state
    state = step(state, 23, start + 4100.0, "work:busy")
    assert len(state.requests) == 20
    assert all(new is old for new, old in zip(state.requests, before.requests, strict=True))
    assert state.request_order_marks is before.request_order_marks
    assert sum(new is not old for new, old in zip(state.works, before.works, strict=True)) == 1
