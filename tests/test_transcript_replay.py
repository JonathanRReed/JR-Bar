import json
import os
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_transcript_scan_consistency import Replay, append, record, sources_for, stamp, touch

from jrbar import _status_bar_production as production
from jrbar.collector import CLAUDE_TRANSCRIPT_PROVIDER, AgentMonitor, SourceSpec
from jrbar.core_server import CoreServer, _Client
from jrbar.transcript_runtime import TranscriptFallbackBatch
from jrbar.transcript_tail import TranscriptTail


def collect_applied(monitor, signature, limit=10):
    observations = tuple(monitor.iter_transcript_replay_records(signature, limit))
    for item in observations:
        monitor.acknowledge_transcript_record(item.key)
    return tuple(item.record for item in observations)


@pytest.fixture
def replay_rig(monkeypatch):
    controller = production.JRStatusBarController()
    queued = deque()
    ingested = []
    refreshes = []
    clock = [0.0]
    edge = []
    controller.transcript_monitor = object()
    controller.transcript_watermark = 0
    controller.transcript_fallback_signature = "prior scan"
    controller._runtime_started = True

    def ingest(record):
        clock[0] += 0.002
        ingested.append(record.value)
        if record.value == "ask":
            edge.append("ask")

    controller.monitor = SimpleNamespace(ingest_record=ingest, current_statuses_by_key=lambda: {})
    monkeypatch.setattr(production.time, "thread_time", lambda: clock[0])
    monkeypatch.setattr(controller, "_event_refresh_edge", lambda: tuple(edge))
    monkeypatch.setattr(controller, "schedule_event_refresh", lambda *, urgent: refreshes.append(urgent))
    monkeypatch.setattr(
        controller, "performSelector_withObject_afterDelay_",
        lambda selector, payload, delay: queued.append(
            lambda: getattr(controller, selector.replace(":", "_"))(payload)
        ),
    )
    return controller, queued, ingested, refreshes, clock


def batch(controller, generation, signature, *values):
    records = tuple(SimpleNamespace(logged_at=1, value=value) for value in values)
    return TranscriptFallbackBatch(generation, id(controller.transcript_monitor), signature, records)


def test_cold_batch_yields_to_first_state_and_publishes_an_ask(replay_rig):
    controller, queued, ingested, refreshes, clock = replay_rig
    values = ("start", "ask", *range(1498))
    controller.applyTranscriptFallbackBatch_(batch(controller, 1, "cold", *values))

    # The next callback can answer a client and process a hook while the
    # transcript still has work to do. The injected clock charges 2 ms per row.
    assert clock[0] <= 0.008
    assert len(ingested) == 3
    assert refreshes == [True]
    assert controller.transcript_fallback_signature == "prior scan"
    frames = []
    server = CoreServer(
        dispatch=lambda *_: {},
        initial_documents=lambda: [{"t": "state", "sessions": list(ingested)}],
    )
    server._greet(_Client(SimpleNamespace(sendall=frames.append), 1))
    first_state = next(json.loads(frame) for frame in frames if frame.startswith(b'{"t":"state",'))
    first_state_at = clock[0]
    ingested.append("live hook")
    while queued:
        queued.popleft()()

    assert first_state["sessions"] == ["start", "ask", 0]
    assert first_state_at == pytest.approx(0.006)
    assert ingested == [*values[:3], "live hook", *values[3:]]
    assert controller.transcript_watermark == 1
    assert controller.transcript_fallback_signature == "cold"


def test_newer_batch_waits_and_provider_switch_discards_old_continuation(replay_rig):
    controller, queued, ingested, _, _ = replay_rig
    controller.applyTranscriptFallbackBatch_(batch(controller, 1, "first", *range(12)))
    newer = batch(controller, 2, "newer", "same timestamp")
    controller.applyTranscriptFallbackBatch_(newer)
    assert controller.transcript_fallback_signature == "prior scan"
    while queued:
        queued.popleft()()
    assert ingested == list(range(12))
    assert controller.transcript_fallback_signature == "newer"

    # A reload resets its own watermark. A queued old continuation must
    # neither ingest into the replacement nor publish the old signature.
    controller.transcript_watermark = 0
    controller.applyTranscriptFallbackBatch_(batch(controller, 3, "old provider", *range(12)))
    before_switch = list(ingested)
    controller.transcript_monitor = object()
    controller.transcript_watermark = 0
    controller.applyTranscriptFallbackBatch_(batch(controller, 1, "replacement", "replacement"))
    while queued:
        queued.popleft()()
    assert ingested == [*before_switch, "replacement"]
    assert controller.transcript_fallback_signature == "replacement"


def test_cold_replay_respects_seeded_watermark(tmp_path):
    sources, (path, _) = sources_for(tmp_path, "claude")
    replay = Replay(tmp_path, sources)
    path.write_bytes(record("claude", 10, ending=True))
    touch(path, 10)
    replay.controller.transcript_watermark = datetime.fromisoformat(stamp(20))

    assert not replay.scan().records
    append(path, record("claude", 15, ending=True), 22)
    stop, = replay.scan().records
    assert stop.event_name == "Stop"
    assert stop.logged_at.isoformat() == stamp(15)


def test_replay_skips_unchanged_evicted_files_after_discovery(tmp_path, monkeypatch):
    left = tmp_path / "00000000-0000-4000-8000-000000000001.jsonl"
    right = tmp_path / "00000000-0000-4000-8000-000000000002.jsonl"
    old = datetime(2026, 10, 1, tzinfo=timezone.utc)
    newer = datetime(2026, 10, 2, tzinfo=timezone.utc)

    def write(path, stamp, mode):
        with path.open(mode) as stream:
            stream.write(json.dumps({
                "timestamp": stamp.isoformat(), "type": "assistant",
                "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Synthetic."}]},
            }) + "\n")

    for path in (left, right):
        write(path, old, "w")
    sources = (SourceSpec(CLAUDE_TRANSCRIPT_PROVIDER, tmp_path),)
    monitor = AgentMonitor(sources=sources, transcript_records_cache_max_bytes=1)
    assert len(collect_applied(monitor, monitor.input_signature())) == 2
    assert not monitor._transcript_records_cache
    write(right, newer, "a")
    # Discovery can race a write. Replay should verify the old file's
    # signature and leave its bytes on disk even when its tail was evicted.
    signature = monitor.input_signature()
    expected = tuple(row for row in AgentMonitor(sources=sources).iter_records() if row.logged_at > old)
    stats = []
    reads = []
    original_stat = Path.stat
    original_update = TranscriptTail.update

    def count_stat(path, **kwargs):
        stats.append(path)
        return original_stat(path, **kwargs)

    def count_read(tail, path, **kwargs):
        reads.append(path)
        return original_update(tail, path, **kwargs)

    monkeypatch.setattr(Path, "stat", count_stat)
    monkeypatch.setattr(TranscriptTail, "update", count_read)
    records = collect_applied(monitor, signature)
    assert records == expected
    assert reads == [right]
    assert stats.count(left) == 1
    with pytest.raises(OverflowError):
        collect_applied(monitor, signature, limit=2)


def test_empty_transcript_batch_skips_projection_and_publication(replay_rig, monkeypatch):
    controller, queued, _, refreshes, _ = replay_rig
    projections = []
    monkeypatch.setattr(controller, "_event_refresh_edge", lambda: projections.append("project"))

    controller.applyTranscriptFallbackBatch_(batch(controller, 1, "unchanged"))

    assert controller.transcript_fallback_signature == "unchanged"
    assert not projections
    assert not queued
    assert not refreshes


@pytest.mark.parametrize("cache_bytes", [1, 128 * 1024])
def test_replay_detects_an_in_place_rewrite_with_preserved_size_and_mtime(tmp_path, cache_bytes):
    path = tmp_path / "00000000-0000-4000-8000-000000000001.jsonl"
    path.write_text('{"type":"user","timestamp":"2026-10-01T00:00:00Z","message":{"content":"first"}}\n')
    stamp = datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp()
    os.utime(path, (stamp, stamp))
    monitor = AgentMonitor(sources=(SourceSpec(CLAUDE_TRANSCRIPT_PROVIDER, tmp_path),),
                           transcript_records_cache_max_bytes=cache_bytes)
    first_signature = monitor.input_signature()
    collect_applied(monitor, first_signature)
    before = path.stat()
    path.write_text('{"type":"user","timestamp":"2026-10-02T00:00:00Z","message":{"content":"other"}}\n')
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino, before.st_size, before.st_mtime_ns,
    )
    signature = monitor.input_signature()
    assert signature != first_signature
    record, = collect_applied(monitor, signature)
    assert record.message == "other"


def test_replay_rechecks_a_file_that_grew_after_discovery(tmp_path):
    first = tmp_path / "00000000-0000-4000-8000-000000000001.jsonl"
    second = tmp_path / "00000000-0000-4000-8000-000000000002.jsonl"

    def append(path, second, text, mode="a"):
        row = {"type": "user", "timestamp": f"2026-10-01T00:00:{second:02d}Z", "message": {"content": text}}
        with path.open(mode) as stream:
            stream.write(json.dumps(row) + "\n")
        stamp = datetime(2026, 10, 1, 0, 0, second, tzinfo=timezone.utc).timestamp()
        os.utime(path, (stamp, stamp))

    append(first, 0, "first", "w")
    append(second, 1, "second", "w")
    monitor = AgentMonitor(sources=(SourceSpec(CLAUDE_TRANSCRIPT_PROVIDER, tmp_path),),
                           transcript_records_cache_max_bytes=1)
    collect_applied(monitor, monitor.input_signature())
    append(second, 3, "later")
    discovered = monitor.input_signature()
    append(first, 2, "earlier")
    new = sorted(collect_applied(monitor, discovered), key=lambda row: row.logged_at)
    assert [row.message for row in new] == ["earlier", "later"]


@pytest.mark.parametrize("failure", ["snapshot", "queue-refresh"])
def test_failed_chunk_leaves_last_watermark_and_later_scans_run(replay_rig, monkeypatch, failure):
    controller, queued, ingested, _, _ = replay_rig
    requests = []
    log = []
    monkeypatch.setattr(production._legacy, "log_status_bar", log.append)
    monkeypatch.setattr(controller, "_transcript_service",
                        lambda: SimpleNamespace(request=lambda *args, **kwargs: requests.append(kwargs)))

    # The second chunk includes a row tied with the committed watermark
    # and two newer rows. Cutting a rescan at 1 would skip the tied row.
    records = tuple(SimpleNamespace(logged_at=1 if index < 4 else 2, value=index) for index in range(9))
    controller.applyTranscriptFallbackBatch_(
        TranscriptFallbackBatch(1, id(controller.transcript_monitor), "cold", records),
    )
    assert controller.transcript_watermark == 1
    later = TranscriptFallbackBatch(2, id(controller.transcript_monitor), "newer",
                                    (SimpleNamespace(logged_at=3, value="newer"),))
    controller.applyTranscriptFallbackBatch_(later)
    def fail(*args, **kwargs):
        raise RuntimeError("transient reducer failure")

    with monkeypatch.context() as transient:
        if failure == "snapshot":
            transient.setattr(controller.monitor, "current_statuses_by_key", fail)
        else:
            transient.setattr(controller, "schedule_event_refresh", fail)
        with pytest.raises(RuntimeError, match="transient reducer failure"):
            queued.popleft()()

    assert controller._transcript_replay is None
    assert controller.transcript_watermark == 1
    assert controller.transcript_fallback_signature == "prior scan"
    assert not queued
    controller.ingest_transcript_fallback()
    assert [request["known_signature"] for request in requests] == ["prior scan"]
    while queued:
        queued.popleft()()
    assert ingested == [*range(9), "newer"]
    assert controller.transcript_watermark == 3
    assert controller.transcript_fallback_signature == "newer"
    assert log == ["transcript fallback replay interrupted: RuntimeError"]


def test_expanded_rows_and_repetitive_rewrites_stay_bounded(tmp_path):
    from jrbar.transcript_tail import _MAX_EXPANDED_ROWS, TranscriptRow, _match_rewritten_rows

    path = tmp_path / "expanded.jsonl"
    messages = [{"id": "dup", "text": "x"}] * 2000
    path.write_text(json.dumps({"messages": messages}) + "\n")

    seen: dict[bytes, datetime] = {}
    stamp = datetime(2026, 10, 25, tzinfo=timezone.utc)

    def first_seen(digest, matched):
        key = matched or digest
        seen.setdefault(key, stamp)
        return key, seen[key]

    tail = TranscriptTail(1024 * 1024)
    tail.first_seen = first_seen
    tail.update(path)
    rows = list(tail.parsed(
        tail.lines(10),
        identify=lambda row: (row.get("id"), False),
        expand=lambda row: row.get("messages") if isinstance(row, dict) else None,
    ))
    assert len(rows) == _MAX_EXPANDED_ROWS
    assert len(tail.replay_rows) == _MAX_EXPANDED_ROWS

    # Repetitive keys with edits at both ends use the linear matcher without quadratic stalls.
    same = b"a" * 16
    old_map = {(index, 1): (same + index.to_bytes(4, "big"), False) for index in range(3000)}
    new_items = {(index, 1): TranscriptRow(None, key=same) for index in range(3000)}
    new_items[(0, 1)] = TranscriptRow(None, key=b"b" * 16)
    new_items[(2999, 1)] = TranscriptRow(None, key=b"c" * 16)
    matched = _match_rewritten_rows(old_map, new_items)
    assert len(matched) == 2998
    assert (0, 1) not in matched and (2999, 1) not in matched
