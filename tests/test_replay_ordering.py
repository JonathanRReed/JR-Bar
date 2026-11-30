"""Event ordering survives replay, while activity ages from arrival."""
import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from jrbar import collector
from jrbar.capacity_types import SourceKey
from jrbar.collector import LiveAgentMonitor, _operator_state_from_document, _state_to_document
from jrbar.hook_ingress import AppOwnedHookIngressProcessor
from jrbar.hook_ingress_protocol import HookIngressRequest
from jrbar.ipc import _hint_from_wire, _hint_to_payload, _replay_admission, _ReplayAdmission
from jrbar.models import AgentMode, AgentStatus
from jrbar.operator_state import (
    BootIdentifier,
    ClockSample,
    RequestPhase,
    RetainedOrderMark,
    active_work_went_silent,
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

NOW = 1_800_000_000.0
SOURCE = SourceKey("codex", "hooks", "global", "live_agent_events")


def clock(wall=NOW, monotonic=10):
    return ClockSample(wall, monotonic, BootIdentifier("boot:replay"))


def batch(epoch, identity="session:one", lifecycle=WorkLifecycle.ACTIVE, request=None,
          authority=ObservationAuthority.DIRECT_PROVIDER_OBSERVATION):
    watermark = ProviderWatermark(SOURCE, WatermarkBasis.PROVIDER_EVENT_ID,
                                  epoch, EventToken(f"event:{identity}:{epoch}:{request}"), None, 10)
    key = WorkKey(SOURCE, WorkIdentifier(identity))
    requests = () if request is None else (ProviderRequestFact(
        RequestKey(key, RequestIdentifier("request:one")), request,
        RequestKind.PERMISSION, NextActor.USER if request is ProviderRequestState.LIVE else NextActor.NONE,
        watermark),)
    return ProviderFactBatch(SOURCE, authority, SourceHealth.HEALTHY, SourceFreshness.FRESH,
                            NOW, watermark,
                            (ProviderWorkFact(key, lifecycle, watermark, f"Codex {identity}", None,
                                              NextActor.PROVIDER),), requests, ())


def replay(state, incoming, admission=None, sampled=None):
    return reduce_operator_state(state, incoming, clock=sampled or clock(),
                                 _replay=admission or _replay_admission(incoming.watermark, NOW)).state


def seed(incoming):
    return reduce_operator_state(empty_operator_state(), incoming, clock=clock()).state


def test_recent_ingress_orders_same_session_and_preserves_second_session_arrival(tmp_path, monkeypatch):
    monkeypatch.setattr("time.time", lambda: NOW)
    monitor = LiveAgentMonitor(clock_sampler=clock)
    log = tmp_path / "codex.jsonl"
    processor = AppOwnedHookIngressProcessor(
        refresh_hint_handler=lambda hint: monitor.reconcile_refresh_hint(hint, log_path=log),
        appended_handler=lambda hint, appended: monitor.reconcile_appended_line(hint, appended, log_path=log),
        confine_to=tmp_path,
    )

    def deliver(name, identity, queued, token):
        processor(HookIngressRequest("codex", str(log), json.dumps({
            "hook_event_name": name, "session_id": identity, "event_id": token,
        }), queued_at_epoch=queued))

    deliver("Stop", "session:one", NOW - 20, "stop:one")
    deliver("UserPromptSubmit", "session:one", NOW - 600, "old:one")
    assert monitor.operator_state.works[0].lifecycle is WorkLifecycle.COMPLETED
    deliver("UserPromptSubmit", "session:two", NOW - 600, "old:two")
    second = next(work for work in monitor.operator_state.works if work.key.work_id.value == "session:two")
    assert second.lifecycle is WorkLifecycle.ACTIVE
    assert second.watermark.occurred_at_epoch == NOW - 600
    assert second.observed_at_epoch == NOW
    assert not active_work_went_silent(second, NOW)
    deliver("UserPromptSubmit", "session:one", NOW - 10, "new:one")
    assert next(work for work in monitor.operator_state.works if work.key.work_id.value == "session:one").lifecycle is WorkLifecycle.ACTIVE
    deliver("UserPromptSubmit", "session:history", NOW - 1801, "history")
    assert not any(work.key.work_id.value == "session:history" for work in monitor.operator_state.works)


def test_unopened_resolution_retains_order_without_materializing_request():
    resolved = batch(NOW - 10, request=ProviderRequestState.RESOLVED)
    state = seed(resolved)
    assert state.requests == ()
    assert len(state.request_order_marks) == 1
    state = replay(state, batch(NOW - 20, request=ProviderRequestState.LIVE))
    assert state.requests == ()


def test_live_hook_leaves_fresh_order_history_unsorted_by_age(monkeypatch):
    state = seed(batch(NOW - 10, request=ProviderRequestState.RESOLVED))
    ((key, mark),) = state.request_order_marks
    history = tuple(
        (RequestKey(key.work_key, RequestIdentifier(f"history:{i}")), mark)
        for i in range(512)
    )
    state = replace(state, request_order_marks=history)
    formatted = []
    constructed = []
    format_key = RequestKey.__repr__
    validate_mark = RetainedOrderMark.__post_init__

    def record_format(key):
        formatted.append(key)
        return format_key(key)

    def record_construction(mark):
        constructed.append(mark)
        validate_mark(mark)

    monkeypatch.setattr(RequestKey, "__repr__", record_format)
    monkeypatch.setattr(RetainedOrderMark, "__post_init__", record_construction)
    result = reduce_operator_state(state, batch(NOW + 1), clock=clock(NOW + 1, 11))

    assert dict(result.state.request_order_marks) == dict(history)
    assert result.state.works[0].observed_at_epoch == NOW + 1
    assert not formatted
    assert len(constructed) == 1


def test_one_new_order_mark_retires_the_oldest_at_capacity_without_formatting_keys(monkeypatch):
    state = seed(batch(NOW - 10, request=ProviderRequestState.RESOLVED))
    ((key, mark),) = state.request_order_marks
    history = tuple(
        (
            RequestKey(key.work_key, RequestIdentifier(f"history:{i}")),
            replace(mark, observed_at_epoch=NOW - 1000 + i),
        )
        for i in range(512)
    )
    monkeypatch.setattr("jrbar.operator_state.MAX_CANONICAL_REQUESTS", len(history))
    state = replace(state, request_order_marks=history)
    formatted = []
    format_key = RequestKey.__repr__

    def record_format(key):
        formatted.append(key)
        return format_key(key)

    monkeypatch.setattr(RequestKey, "__repr__", record_format)
    incoming = batch(NOW + 1, request=ProviderRequestState.RESOLVED)
    result = reduce_operator_state(state, incoming, clock=clock(NOW + 1, 11)).state

    oldest, retained = history[0]
    assert len(result.request_order_marks) == len(history)
    assert oldest not in dict(result.request_order_marks)
    assert key in dict(result.request_order_marks)
    assert result.source_order_floors == ((SOURCE, retained),)
    assert not formatted


def test_hook_for_another_session_reuses_an_unchanged_closed_request():
    state = seed(batch(NOW - 20, request=ProviderRequestState.LIVE))
    closed = batch(NOW - 10, request=ProviderRequestState.RESOLVED)
    state = reduce_operator_state(state, closed, clock=clock()).state
    (request,) = state.requests
    assert request.phase is RequestPhase.RESOLVED

    updated = reduce_operator_state(
        state, batch(NOW + 1, "session:two"), clock=clock(NOW + 1, 11),
    ).state

    assert updated.requests[0] is request


def test_pre_tool_event_reuses_the_retained_request_order_table():
    state = seed(batch(NOW - 10, request=ProviderRequestState.RESOLVED))
    ((key, mark),) = state.request_order_marks
    history = tuple(
        (RequestKey(key.work_key, RequestIdentifier(f"history:{i:03}")), mark)
        for i in range(512)
    )
    state = replace(state, request_order_marks=history)

    after = reduce_operator_state(state, batch(NOW + 1), clock=clock(NOW + 1, 11)).state

    assert after.request_order_marks is history
    assert after.requests is state.requests


def test_activity_only_batch_reuses_untouched_work_rows():
    state = seed(batch(NOW - 10))
    incoming = replace(batch(NOW + 1), work_facts=())

    result = reduce_operator_state(state, incoming, clock=clock(NOW + 1, 11))

    assert result.state.works is state.works
    assert result.state.works_by_key is state.works_by_key
    assert result.changed_works == frozenset()


def test_live_snapshot_projects_only_the_touched_work_again(monkeypatch):
    now = clock()
    monitor = LiveAgentMonitor(clock_sampler=lambda: now)
    finished = tuple(
        seed(batch(NOW - 7_200, f"finished:{i}", WorkLifecycle.COMPLETED)).works[0]
        for i in range(64)
    )
    monitor.operator_state = replace(empty_operator_state(), works=finished)
    monitor.ingest_batch(batch(NOW - 2, "live:one"))
    monitor.ingest_batch(batch(NOW - 1, "live:two"))
    projected = []
    project = collector.agent_status_from_canonical_work

    def count(work, **kwargs):
        projected.append(work.key.work_id.value)
        return project(work, **kwargs)

    monkeypatch.setattr(collector, "agent_status_from_canonical_work", count)
    first = monitor.snapshot()
    assert set(projected) == {"live:one", "live:two"}
    assert len(projected) == 2
    projected.clear()
    now = clock(NOW + 1, 11)
    monitor.ingest_batch(batch(NOW + 1, "live:two"))
    second = monitor.snapshot()

    assert projected == ["live:two"]
    assert len(second.operator_state.works) == 66
    assert {row.agent_id for row in second.statuses} == {row.agent_id for row in first.statuses}


def test_projection_keeps_an_old_request_until_it_closes():
    monitor = LiveAgentMonitor(clock_sampler=clock)
    waiting = batch(NOW - 7200, lifecycle=WorkLifecycle.WAITING, request=ProviderRequestState.LIVE)
    monitor.ingest_batch(waiting)
    assert monitor.snapshot().statuses[0].mode is AgentMode.WAITING_FOR_INPUT
    monitor.ingest_batch(batch(NOW - 1, "session:other"))
    assert any(row.is_hard_ask for row in monitor.snapshot().statuses)

    monitor.ingest_batch(batch(NOW, lifecycle=WorkLifecycle.COMPLETED, request=ProviderRequestState.RESOLVED))
    snapshot = monitor.snapshot()
    assert all(not row.is_hard_ask for row in (*snapshot.statuses, *snapshot.stale_statuses))
    assert any(row.mode is AgentMode.COMPLETED for row in snapshot.stale_statuses)


def test_startup_replayed_completions_stay_out_of_the_live_merge(tmp_path, monkeypatch):
    from jrbar import daemon_controller
    from jrbar.hook import _normalized_hook_record
    from jrbar.provider_adapters import normalized_provider_record_to_payload

    stamp = datetime.fromtimestamp(NOW - 7200, timezone.utc)
    path = tmp_path / "codex.jsonl"
    with path.open("w") as stream:
        for i in range(32):
            row = _normalized_hook_record("codex", {
                "logged_at": stamp.isoformat(),
                "event": {"hook_event_name": "Stop", "session_id": f"finished:{i}"},
            })
            stream.write(json.dumps(normalized_provider_record_to_payload(row)) + "\n")
    monkeypatch.setattr(daemon_controller, "detect_log_path", lambda _provider: path)
    monitor = LiveAgentMonitor(clock_sampler=clock)
    assert daemon_controller.replay_recent_debug_logs(monitor, providers=("codex",)) == 32
    monitor.ingest_batch(batch(NOW - 1, "active:one"))
    monitor.replace_external_statuses("t3code", (AgentStatus(
        "codex", "codex:session:active:one", "Synthetic task", AgentMode.WORKING,
        stamp, "PreToolUse", session_id="active:one", session_title="Synthetic task",
        t3_thread_id="fixture-thread",
    ),))
    merged = []
    original = collector._merged_status_candidates

    def observe(statuses):
        inputs = tuple(statuses)
        merged.extend(row.agent_id for row in inputs)
        return original(inputs)

    monkeypatch.setattr(collector, "_merged_status_candidates", observe)
    snapshot = monitor.snapshot()

    assert set(merged) == {"codex:session:active:one"}
    assert len(monitor._compatibility_statuses_by_agent_id) == 32
    assert snapshot.statuses[0].session_title == "Synthetic task"
    assert snapshot.statuses[0].t3_thread_id == "fixture-thread"


def test_old_canonical_completion_still_blocks_a_conflicting_working_row(monkeypatch):
    monkeypatch.setattr(collector.time, "time", lambda: NOW)
    monitor = LiveAgentMonitor(clock_sampler=clock)
    monitor.ingest_batch(batch(NOW - 7200, "finished", WorkLifecycle.COMPLETED))
    monitor.note_live_sessions((("codex", "finished"),))
    row = AgentStatus(
        "codex", "codex:session:finished", "Synthetic task", AgentMode.WORKING,
        datetime.fromtimestamp(NOW - 7300, timezone.utc), "PreToolUse",
        session_id="finished", t3_thread_id="fixture-thread",
    )
    monitor.replace_external_statuses("t3code", (row,))
    assert monitor.snapshot().statuses == ()
    assert monitor.liveness_statuses_by_key() == {}

    monitor.replace_external_statuses("t3code", (
        replace(row, updated_at=datetime.fromtimestamp(NOW - 1, timezone.utc)),
    ))
    snapshot = monitor.snapshot()
    assert snapshot.statuses[0].mode is AgentMode.WORKING
    assert snapshot.statuses[0].t3_thread_id == "fixture-thread"


def test_new_worker_can_bring_an_old_finished_parent_back_into_presence():
    monitor = LiveAgentMonitor(clock_sampler=clock)
    parent = batch(NOW - 7200, "session:parent", WorkLifecycle.COMPLETED)
    monitor.ingest_batch(parent)
    assert monitor.snapshot().statuses == ()
    child = batch(NOW - 1, "worker:one")
    child = replace(child, work_facts=(replace(child.work_facts[0], parent_key=parent.work_facts[0].key),))
    monitor.ingest_batch(child)

    snapshot = monitor.snapshot()
    rows = {row.agent_id: row for row in snapshot.statuses}
    assert rows["codex:session:session:parent"].mode is AgentMode.WORKING
    assert snapshot.agent_group_resolution.groups[0].members == (
        "codex:agent:worker:one", "codex:session:session:parent",
    )


def test_finished_row_ages_out_at_the_existing_presence_boundary():
    now = clock()
    monitor = LiveAgentMonitor(clock_sampler=lambda: now)
    monitor.ingest_batch(batch(NOW - collector.PRESENCE_HORIZON_SECONDS, lifecycle=WorkLifecycle.COMPLETED))
    initial = monitor.snapshot()
    assert len(initial.statuses) + len(initial.stale_statuses) == 1

    now = clock(NOW + 1, 11)
    later = monitor.snapshot()
    assert later.statuses == later.stale_statuses == ()
    assert later.operator_state.works is initial.operator_state.works


def test_cached_projection_rechecks_process_proof_at_the_presence_boundary(monkeypatch):
    monkeypatch.setattr(collector.time, "time", lambda: NOW)
    monitor = LiveAgentMonitor(clock_sampler=clock)
    monitor.ingest_batch(batch(NOW - 7200))
    assert monitor.snapshot().statuses == ()
    assert "codex:session:session:one" in monitor.liveness_statuses_by_key()

    monitor.note_live_sessions((("codex", "session:one"),))
    assert monitor.snapshot().statuses[0].mode is AgentMode.WORKING
    monitor.note_live_sessions(())
    assert monitor.snapshot().statuses == ()


def test_clean_idle_checkpoints_do_not_serialize_again(tmp_path, monkeypatch):
    elapsed = 1_000.0
    monkeypatch.setattr(collector.time, "monotonic", lambda: elapsed)
    monitor = LiveAgentMonitor(latest_state_path=tmp_path / "latest.json", clock_sampler=clock)
    monitor.ingest_batch(batch(NOW))
    initial = monitor.latest_state_path.read_bytes()

    def unexpected(*_args, **_kwargs):
        pytest.fail("clean idle tick serialized the restore checkpoint")

    with monkeypatch.context() as idle:
        idle.setattr(collector, "_serialize_latest_state", unexpected)
        for _ in range(3):
            elapsed += collector.LATEST_STATE_WRITE_INTERVAL_SECONDS
            monitor.snapshot()
            monitor.maybe_write_latest_state()

    assert monitor.latest_state_path.read_bytes() == initial


def test_order_history_ties_retire_the_same_key_at_capacity(monkeypatch):
    monkeypatch.setattr("jrbar.operator_state.MAX_CANONICAL_REQUESTS", 2)
    state = seed(batch(NOW - 10, request=ProviderRequestState.RESOLVED))
    ((key, mark),) = state.request_order_marks
    sibling = RequestKey(key.work_key, RequestIdentifier("request:one-extra"))
    state = replace(state, request_order_marks=((sibling, mark), (key, mark)))
    incoming = batch(NOW + 1, "session:two", request=ProviderRequestState.RESOLVED)

    result = reduce_operator_state(state, incoming, clock=clock(NOW + 1, 11)).state

    retained = dict(result.request_order_marks)
    assert key not in retained
    assert retained[sibling] == mark
    assert result.source_order_floors == ((SOURCE, mark),)


@pytest.mark.parametrize("expire", [False, True])
def test_order_history_compaction_keeps_the_same_coverage(monkeypatch, expire):
    monkeypatch.setattr("jrbar.operator_state.MAX_CANONICAL_REQUESTS", 2)
    old = NOW - (1800 if expire else 20)
    state = seed(batch(old, "session:one", request=ProviderRequestState.RESOLVED))
    state = reduce_operator_state(state, batch(old + 10, "session:two", request=ProviderRequestState.RESOLVED),
                                  clock=clock()).state
    incoming = batch(NOW + 1, request=None if expire else ProviderRequestState.RESOLVED, identity="session:three")
    result = reduce_operator_state(state, incoming, clock=clock(NOW + 1, 11)).state

    assert tuple(key.work_key.work_id.value for key, _ in result.request_order_marks) == (
        ("session:two",) if expire else ("session:three", "session:two")
    )
    ((source, floor),) = result.source_order_floors
    assert source == SOURCE
    assert floor.watermark.occurred_at_epoch == old
    assert floor.authority == ObservationAuthority.DIRECT_PROVIDER_OBSERVATION


def test_replayed_request_age_starts_at_arrival():
    incoming = batch(NOW - 600, request=ProviderRequestState.LIVE)
    state = replay(empty_operator_state(), incoming)
    assert state.requests[0].opened_at_epoch == NOW
    assert state.requests[0].eligible_elapsed_seconds == 0
    assert state.requests[0].observed_at_epoch == NOW


def test_evicted_work_and_authority_remain_covered(monkeypatch):
    monkeypatch.setattr("jrbar.operator_state.MAX_CANONICAL_WORKS", 1)
    state = seed(batch(NOW - 100, lifecycle=WorkLifecycle.COMPLETED,
                       authority=ObservationAuthority.AUTHORITATIVE_PROVIDER))
    state = reduce_operator_state(state, batch(NOW - 10, "session:two",
                                  authority=ObservationAuthority.AUTHORITATIVE_PROVIDER), clock=clock()).state
    assert state.works[0].key.work_id.value == "session:two"
    assert state.source_order_floors
    state = replay(state, batch(NOW - 101))
    assert all(work.key.work_id.value != "session:one" for work in state.works)


def test_snapshot_round_trip_preserves_event_arrival_and_resolution_order():
    state = replay(empty_operator_state(), batch(NOW - 600, request=ProviderRequestState.RESOLVED))
    document = _state_to_document(state)
    assert document["version"] == 3
    restored, _ = _operator_state_from_document(document, restore_work_keys=())
    assert restored.works[0].observed_at_epoch == NOW
    assert restored.request_order_marks == state.request_order_marks
    restored = replay(restored, batch(NOW - 601, request=ProviderRequestState.LIVE))
    assert restored.requests == ()


def test_legacy_snapshot_unknown_older_identity_is_refused():
    document = _state_to_document(seed(batch(NOW - 10)))
    document["version"] = 2
    for field in ("work_order_marks", "request_order_marks", "source_order_floors"):
        document.pop(field)
    restored, _ = _operator_state_from_document(document, restore_work_keys=())
    restored = replay(restored, batch(NOW - 20, "session:unknown"))
    assert all(work.key.work_id.value != "session:unknown" for work in restored.works)


@pytest.mark.parametrize("kind", ["forged", "different_event", "expired", "lower_authority", "clock_jump"])
def test_replay_admission_does_not_bypass_other_guards(kind):
    state = seed(batch(NOW - 10))
    incoming = batch(NOW - 20, "session:two")
    admission = _replay_admission(incoming.watermark, NOW)
    sampled = clock()
    if kind == "forged":
        admission = _ReplayAdmission(incoming.watermark, NOW, object())
    elif kind == "different_event":
        admission = _replay_admission(batch(NOW - 21, "session:two").watermark, NOW)
    elif kind == "expired":
        admission = _replay_admission(incoming.watermark, NOW + 1801)
    elif kind == "lower_authority":
        incoming = replace(incoming, observation_authority=ObservationAuthority.FALLBACK_OBSERVATION)
    else:
        sampled = clock(NOW - 1, 11)
    state = replay(state, incoming, admission, sampled)
    assert all(work.key.work_id.value != "session:two" for work in state.works)


def test_ipc_round_trip_cannot_carry_replay_capability():
    from jrbar.ipc import ProviderRefreshHint
    incoming = batch(NOW - 20)
    hint = ProviderRefreshHint(SOURCE, incoming.watermark.event_token,
                               _replay_admission(incoming.watermark, NOW))
    payload = _hint_to_payload(hint)
    assert "_replay" not in payload
    decoded = _hint_from_wire(json.dumps(payload).encode())
    assert decoded is not None and decoded._replay is None
    payload["_replay"] = {"observed_at_epoch": NOW}
    assert _hint_from_wire(json.dumps(payload).encode()) is None


@pytest.mark.parametrize("restore", [False, True])
def test_resolution_order_survives_request_eviction_in_the_same_batch(monkeypatch, restore):
    monkeypatch.setattr("jrbar.operator_state.MAX_CANONICAL_REQUESTS", 1)
    state = seed(batch(NOW - 100, request=ProviderRequestState.LIVE))
    stop = batch(NOW - 10, lifecycle=WorkLifecycle.COMPLETED)
    other = batch(NOW - 10, "session:two", request=ProviderRequestState.LIVE)
    incoming = replace(stop, work_facts=stop.work_facts + other.work_facts,
                       request_facts=other.request_facts)
    state = reduce_operator_state(state, incoming, clock=clock()).state
    assert all(request.key.work_key.work_id.value != "session:one" for request in state.requests)
    assert state.source_order_floors or any(
        mark.watermark == stop.watermark
        for key, mark in state.request_order_marks if key.work_key.work_id.value == "session:one"
    )
    if restore:
        state, _ = _operator_state_from_document(_state_to_document(state), restore_work_keys=())
    state = replay(state, batch(NOW - 50, request=ProviderRequestState.LIVE))
    assert all(request.key.work_key.work_id.value != "session:one" for request in state.requests)


def test_first_seen_work_evicted_in_its_first_batch_remains_covered(monkeypatch):
    monkeypatch.setattr("jrbar.operator_state.MAX_CANONICAL_WORKS", 1)
    first = batch(NOW - 10, lifecycle=WorkLifecycle.COMPLETED)
    other = batch(NOW - 5, "session:two")
    incoming = replace(other, work_facts=first.work_facts + other.work_facts)
    state = seed(incoming)
    assert state.works[0].key.work_id.value == "session:two"
    state, _ = _operator_state_from_document(_state_to_document(state), restore_work_keys=())
    state = replay(state, batch(NOW - 20))
    assert all(work.key.work_id.value != "session:one" for work in state.works)


@pytest.mark.parametrize("wall,monotonic", [(NOW + 1801, 1811), (NOW - 1, 10)])
def test_replay_admission_expires_at_consumption_and_rejects_future_arrival(wall, monotonic):
    incoming = batch(NOW - 20, "session:unknown", request=ProviderRequestState.LIVE)
    admission = _replay_admission(incoming.watermark, NOW)
    state = reduce_operator_state(empty_operator_state(), incoming,
                                  clock=clock(wall, monotonic), _replay=admission).state
    assert state.requests == ()
    assert state.works == ()


def test_replay_consumption_checks_the_total_original_queue_horizon():
    incoming = batch(NOW - 1799, "session:unknown", request=ProviderRequestState.LIVE)
    admission = _replay_admission(incoming.watermark, NOW)
    state = reduce_operator_state(empty_operator_state(), incoming,
                                  clock=clock(NOW + 2, 12), _replay=admission).state
    assert state.requests == ()
    assert state.works == ()
    restored, _ = _operator_state_from_document(_state_to_document(state), restore_work_keys=())
    assert restored.requests == ()
    assert restored.works == ()
