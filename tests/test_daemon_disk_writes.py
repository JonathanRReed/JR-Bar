"""Count writes on synthetic stores and interrupt publication before commit."""

import json
import os
import sqlite3
import stat
import subprocess
import sys
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest

from jrbar import private_io, token_history_index, usage_percent_history
from jrbar.hook import _append_hook_lines, process_hook_payload
from jrbar.hook_dedupe import HookEventDeduplicator, ResidentDeduplicators
from jrbar.hook_ingress import AppOwnedHookIngressProcessor, HookIngressOutcome, HookIngressRequest, HookIngressService
from jrbar.hook_ingress_protocol import HookIngressDisposition
from jrbar.percent_history_store import read_rows
from jrbar.persistence_writer import SerialPersistenceWriter
from jrbar.provider_adapters import normalized_provider_record_from_payload
from tests.test_token_history_index import claude


@pytest.fixture
def history_clock(monkeypatch):
    monkeypatch.setattr(token_history_index, "time", SimpleNamespace(
        time=lambda: 1796572800, monotonic=lambda: 0.0, tzname=("UTC", "UTC"), timezone=0,
    ))


def test_a_hook_log_syncs_its_parent_only_on_creation(tmp_path, monkeypatch):
    log = tmp_path / "claude.jsonl"
    fsync = os.fsync
    calls = []

    def observe(descriptor):
        calls.append("directory" if stat.S_ISDIR(os.fstat(descriptor).st_mode) else "file")
        fsync(descriptor)

    monkeypatch.setattr(os, "fsync", observe)
    _append_hook_lines(log, "claude", ("{}\n", "{}\n"), compact=False)
    _append_hook_lines(log, "claude", ("{}\n",), compact=False)

    assert calls == ["file", "directory", "file"]


def test_unchanged_token_history_start_has_no_wal_frames(tmp_path, history_clock):
    path = tmp_path / "token-history.sqlite3"
    source = tmp_path / "transcripts"
    source.mkdir()
    rows = 1024
    (source / "session.jsonl").write_text("".join(
        claude(f"event-{index}", "2026-10-25T01:00:00Z") for index in range(rows)
    ))
    roots = {"claude": (source,)}
    index = token_history_index.TokenHistoryIndex(path, background_build=False)
    assert sum(row.record_count for row in index.scan(roots).records) == rows
    index.close()
    saved = path.read_bytes()

    index = token_history_index.TokenHistoryIndex(path)
    try:
        assert sum(row.record_count for row in index.scan(roots).records) == rows
        wal = path.with_name(path.name + "-wal")
        assert not wal.exists() or wal.stat().st_size <= 32
    finally:
        index.close()
    assert path.read_bytes() == saved


def test_pending_reconcile_does_not_rewrite_unchanged_facts(tmp_path, history_clock):
    path = tmp_path / "token-history.sqlite3"
    source = tmp_path / "transcripts"
    source.mkdir()
    (source / "session.jsonl").write_text("".join(
        claude(f"event-{index}", "2026-10-25T01:00:00Z") for index in range(1024)
    ))
    index = token_history_index.TokenHistoryIndex(path, background_build=False)
    try:
        index.scan({"claude": (source,)})
        database = index.writer
        database.execute("INSERT INTO dirty SELECT dedupe FROM raw")
        database.commit()
        changes = database.total_changes
        index._reconcile(database)
        # The only persistent changes are the cleared dirty keys.
        assert database.total_changes - changes == 1024
        assert database.execute("SELECT sum(active) FROM raw").fetchone() == (1024,)
    finally:
        index.close()


def _quota_row(percent, epoch):
    return dict(provider_id="claude", source_instance_id="default", lane_id="weekly",
                remaining_percent=percent, observed_at_epoch=epoch)


def test_ready_quota_rows_share_one_durable_transaction(tmp_path, monkeypatch):
    path = tmp_path / "usage-percent-history.sqlite3"
    epoch = 1796572800
    usage_percent_history.append_percent_observations(path, [_quota_row(90.0, epoch)])
    monkeypatch.setattr(usage_percent_history, "default_percent_history_path", lambda: path)
    connect = sqlite3.connect
    statements = []
    modes = []

    class ObservedConnection(sqlite3.Connection):
        def commit(self):
            modes.append((self.execute("PRAGMA journal_mode").fetchone()[0],
                          self.execute("PRAGMA synchronous").fetchone()[0]))
            super().commit()

    def traced(*args, **kwargs):
        db = connect(*args, **kwargs, factory=ObservedConnection)
        db.set_trace_callback(statements.append)
        return db

    monkeypatch.setattr(sqlite3, "connect", traced)
    clock = [epoch]
    monkeypatch.setattr(usage_percent_history, "time", SimpleNamespace(time=lambda: clock[0]))
    controller = SimpleNamespace()
    ready = threading.Event()
    release = threading.Event()
    receipts = []
    writer = SerialPersistenceWriter(receipt_handler=receipts.append)

    def block():
        ready.set()
        assert release.wait(5)

    writer.submit("fixture-blocker", block)
    try:
        assert ready.wait(5)
        for percent in (70, 69, 68, 67):
            clock[0] += 15
            snapshot = SimpleNamespace(provider_id="claude", lanes=(
                SimpleNamespace(lane_id="weekly", remaining_percent=percent),
            ))
            assert usage_percent_history.record_state_observations(controller, (snapshot,), writer=writer)
    finally:
        release.set()
        assert writer.close(timeout_seconds=5)
    assert statements.count("COMMIT") == 1
    assert statements.count("BEGIN IMMEDIATE") == 1
    assert len(modes) == 1
    journal, synchronous = modes[0]
    assert journal == "delete" and synchronous >= 2
    assert [receipt.result for receipt in receipts[1:]] == [1, 1, 1, 1]
    assert [row[3] for row in read_rows(path)] == [90, 70, 69, 68, 67]
    assert not controller._jrbar_percent_history_pending


def test_interrupted_quota_commit_keeps_prior_rows(tmp_path):
    path = tmp_path / "usage-percent-history.sqlite3"
    first, second = _quota_row(91.0, 100), _quota_row(88.0, 115)
    usage_percent_history.append_percent_observations(path, [first])
    code = r"""
import json, os, sqlite3, sys
from pathlib import Path
from jrbar.usage_percent_history import append_percent_observations
connect = sqlite3.connect
def interrupt(statement):
    if statement == "COMMIT":
        os._exit(47)
def traced(*args, **kwargs):
    db = connect(*args, **kwargs)
    db.set_trace_callback(interrupt)
    return db
sqlite3.connect = traced
append_percent_observations(Path(sys.argv[1]), [json.loads(sys.argv[2])])
"""
    result = subprocess.run([sys.executable, "-B", "-c", code, str(path), json.dumps(second)], timeout=10)
    assert result.returncode == 47
    assert [row[3] for row in read_rows(path)] == [91]
    usage_percent_history.append_percent_observations(path, [second])
    assert [row[3] for row in read_rows(path)] == [91, 88]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)


def _hook_payload(index):
    return json.dumps(dict(hook_event_name="PreToolUse", session_id="fixture-session",
                           event_id=f"fixture-event-{index}", tool_use_id=f"fixture-tool-{index}", tool_name="Read"))


def test_queued_live_hooks_share_one_sync_before_in_order_receipts(tmp_path, monkeypatch):
    path = tmp_path / "claude.jsonl"
    hold = threading.Event()
    resident = ResidentDeduplicators()
    lines = []
    receipts = []
    synced = []
    fsync = os.fsync

    def counted(descriptor):
        fsync(descriptor)
        if path.exists() and os.fstat(descriptor).st_ino == path.stat().st_ino:
            synced.append(path.stat().st_size)

    def applied(_hint, appended):
        assert len(synced) == 1
        lines.append(appended)

    monkeypatch.setattr(os, "fsync", counted)
    service = HookIngressService(
        process=AppOwnedHookIngressProcessor(lambda _hint: None, applied, resident),
        receipt_handler=receipts.append,
        hold_until=hold,
    )
    try:
        for index in range(4):
            assert service.submit(HookIngressRequest("claude", str(path), _hook_payload(index))) is (
                HookIngressDisposition.ACCEPTED
            )
    finally:
        hold.set()
        assert service.close(timeout_seconds=5)
        resident.close()
    assert len(synced) == 1
    assert [receipt.sequence for receipt in receipts] == [1, 2, 3, 4]
    assert all(receipt.outcome is HookIngressOutcome.SUCCEEDED for receipt in receipts)
    data = path.read_bytes()
    assert data == "".join(line.line for line in lines).encode()
    for line in lines:
        assert data[line.at[2]:line.at[3]] == line.line.encode()


def test_resident_dedupe_publishes_only_the_legacy_window(tmp_path):
    path = tmp_path / "claude.jsonl.dedupe.json"
    resident = ResidentDeduplicators(max_tokens=4)
    live = resident(path)
    standalone = HookEventDeduplicator(path, max_tokens=4)
    try:
        assert live.run_batch(("one", "two", "three", "four"), lambda _: None) == (0, 1, 2, 3)
        assert live.run_batch(("five", "one", "five"), lambda _: None) == (0, 1)
        assert json.loads(path.read_bytes())["tokens"] == ["three", "four", "five", "one"]
        assert standalone.tokens() == ("three", "four", "five", "one")
        assert standalone.accept("two")
        assert live.run_batch(("two", "six"), lambda _: None) == (1,)
        assert standalone.tokens() == ("five", "one", "two", "six")
    finally:
        resident.close()


def test_interrupted_hook_append_leaves_acknowledged_lines_replayable(tmp_path):
    path = tmp_path / "claude.jsonl"
    process_hook_payload("claude", path, _hook_payload(0), refresh=False)
    prior = path.read_bytes()
    code = r"""
import os, sys
from pathlib import Path
from jrbar.private_io import append_private_text_at
write = os.write
def interrupt(descriptor, data):
    write(descriptor, data[:12])
    os._exit(47)
os.write = interrupt
append_private_text_at(Path(sys.argv[1]), '{"partial":true}\n', repair_line_end=True)
"""
    result = subprocess.run([sys.executable, "-B", "-c", code, str(path)], timeout=10)
    assert result.returncode == 47
    process_hook_payload("claude", path, _hook_payload(1), refresh=False)
    first, last = path.read_bytes().splitlines(keepends=True)
    assert first == prior
    recovered = normalized_provider_record_from_payload(json.loads(last))
    assert recovered is not None
    original = normalized_provider_record_from_payload(json.loads(first))
    assert original is not None
    assert recovered.event_token != original.event_token


def test_snapshot_clones_unchanged_blocks_and_preserves_old_file_on_failure(tmp_path, monkeypatch):
    path = tmp_path / "latest.json"
    initial = b"a" * 16384
    updated = initial[:5000] + b"b" + initial[5001:]
    private_io.atomic_private_write(path, initial)
    write = os.write
    payloads = []

    def clone(source, parent, name, _flags):
        descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
        try:
            write(descriptor, os.pread(source, len(initial), 0))
        finally:
            os.close(descriptor)
        return 0

    def counted(descriptor, data):
        payloads.append(len(data))
        return write(descriptor, data)

    def interrupted(*_args):
        raise OSError("interrupted before rename")

    monkeypatch.setattr(private_io, "_snapshot_clone", lambda: clone)
    monkeypatch.setattr(os, "write", counted)
    with monkeypatch.context() as fault:
        fault.setattr(private_io, "_replace_private_leaf", interrupted)
        with pytest.raises(OSError, match="interrupted"):
            private_io.atomic_private_write(path, updated, reuse_snapshot_blocks=True)
    assert path.read_bytes() == initial
    assert list(tmp_path.iterdir()) == [path]
    private_io.atomic_private_write(path, updated, reuse_snapshot_blocks=True)
    assert path.read_bytes() == updated
    assert payloads == [4096, 4096]


def test_replayed_group_after_log_sync_keeps_one_copy(tmp_path):
    path = tmp_path / "claude.jsonl"
    process_hook_payload("claude", path, _hook_payload(0), refresh=False)
    code = r"""
import json, os, sys
from pathlib import Path
from jrbar.hook import process_live_hook_batch
from jrbar.hook_dedupe import ResidentDeduplicators
path = Path(sys.argv[1])
sync = os.fsync
def cut(descriptor):
    sync(descriptor)
    if path.exists() and os.fstat(descriptor).st_ino == path.stat().st_ino:
        os._exit(47)
os.fsync = cut
process_live_hook_batch("claude", path, json.loads(sys.argv[2]),
    deduplicator_for=ResidentDeduplicators(), publish=lambda *_: None)
"""
    payloads = [_hook_payload(index) for index in range(1, 4)]
    run = subprocess.run([sys.executable, "-B", "-c", code, str(path), json.dumps(payloads)], timeout=15)
    assert run.returncode == 47
    assert len(path.read_bytes().splitlines()) == 4
    hints = []
    for payload in payloads:
        process_hook_payload("claude", path, payload, refresh_hint_handler=hints.append)
    assert len(path.read_bytes().splitlines()) == 4
    assert hints == []


def test_dedupe_replacement_survives_process_interruption(tmp_path):
    path = tmp_path / "claude.jsonl.dedupe.json"
    resident = ResidentDeduplicators(max_tokens=4)
    try:
        assert resident(path).run_batch(("one", "two", "three", "four"), lambda _: None) == (0, 1, 2, 3)
    finally:
        resident.close()
    code = """
import os, sys
from pathlib import Path
from jrbar.hook_dedupe import ResidentDeduplicators
sync = os.write
def cut(descriptor, data):
    sync(descriptor, data[:32])
    os._exit(47)
os.write = cut
ResidentDeduplicators(max_tokens=4)(Path(sys.argv[1])).accept("five")
"""
    run = subprocess.run([sys.executable, "-B", "-c", code, str(path)], timeout=15)
    assert run.returncode == 47
    assert HookEventDeduplicator(path, max_tokens=4).tokens() == ("one", "two", "three", "four")
    assert json.loads(path.read_bytes())["tokens"] == ["one", "two", "three", "four"]


@pytest.mark.parametrize("tail", [b'to', b'to\xc3'])
def test_dedupe_reader_skips_torn_legacy_append(tmp_path, tail):
    path = tmp_path / "claude.jsonl.dedupe.json"
    path.write_bytes(b'{"version":1,"tokens":["one","two","' + tail)
    assert HookEventDeduplicator(path, max_tokens=4).tokens() == ("one", "two")


def test_group_applies_registry_effects_in_receipt_order(tmp_path, monkeypatch):
    from jrbar import hook_ingress

    path = tmp_path / "claude.jsonl"
    order = []
    resident = ResidentDeduplicators()
    processor = AppOwnedHookIngressProcessor(
        lambda _: None, lambda *_: order.append("applied"), resident, tmp_path,
    )
    monkeypatch.setattr(hook_ingress, "register_shim_process", lambda row: order.append(
        json.loads(row.payload_text)["event_id"],
    ))
    try:
        rows = (HookIngressRequest("claude", str(path), _hook_payload(1)),
                HookIngressRequest("claude", str(path), json.dumps(dict(
                    hook_event_name="SessionEnd", session_id="fixture-session", event_id="end",
                ))))
        processor.process_batch(rows)
        assert order == ["fixture-event-1", "applied", "end", "applied"]
    finally:
        resident.close()


def test_short_shared_append_retries_individually_and_spools_failed_ask(tmp_path, monkeypatch):
    from jrbar.hook_pending import orphaned_drain_files

    path = tmp_path / "claude.jsonl"
    hold = threading.Event()
    resident = ResidentDeduplicators()
    receipts = []
    write = os.write
    first_partial = False
    break_continuation = False

    def faulty(descriptor, data):
        nonlocal first_partial, break_continuation
        if path.exists() and os.fstat(descriptor).st_ino == path.stat().st_ino:
            payload = bytes(data)
            if payload.count(b"\n") > 1 and not first_partial:
                first_partial = break_continuation = True
                return write(descriptor, payload[:payload.index(b"\n") + 8])
            if break_continuation:
                break_continuation = False
                raise OSError("partial shared write")
            if b'"event_name":"permission_request"' in payload:
                raise OSError("ask log unavailable")
        return write(descriptor, data)

    monkeypatch.setattr(os, "write", faulty)
    service = HookIngressService(
        process=AppOwnedHookIngressProcessor(lambda _: None, lambda *_: None, resident, tmp_path),
        receipt_handler=receipts.append, hold_until=hold,
    )
    ask = json.dumps(dict(hook_event_name="PermissionRequest", session_id="fixture-session",
                          event_id="fixture-ask", tool_name="Read", tool_use_id="ask"))
    try:
        for payload in [_hook_payload(1), ask, _hook_payload(3)]:
            assert service.submit(HookIngressRequest("claude", str(path), payload)) is HookIngressDisposition.ACCEPTED
    finally:
        hold.set()
        assert service.close(timeout_seconds=5)
        resident.close()
    assert first_partial
    assert [row.outcome for row in receipts] == [
        HookIngressOutcome.SUCCEEDED, HookIngressOutcome.FAILED, HookIngressOutcome.SUCCEEDED,
    ]
    assert len(path.read_bytes().splitlines()) == 2
    retry, = orphaned_drain_files(tmp_path)
    assert json.loads(retry.read_text())["payload"] == ask


def test_monitor_cold_cursor_applies_one_group_member_at_a_time(tmp_path, monkeypatch):
    from jrbar import hook_ingress
    from jrbar.collector import LiveAgentMonitor

    path = tmp_path / "claude.jsonl"
    order = []
    published_sizes = []
    resident = ResidentDeduplicators()
    monitor = LiveAgentMonitor()
    monkeypatch.setattr(hook_ingress, "register_shim_process", lambda row: order.append(
        ("register", json.loads(row.payload_text)["event_id"]),
    ))
    monkeypatch.setattr(monitor, "_ingest_hint_lines", lambda _hint, _source, lines: order.extend(
        ("apply", json.loads(line)["event_token"]) for line in lines
    ))
    def applied(hint, appended):
        published_sizes.append(len(path.read_bytes().splitlines()))
        monitor.reconcile_appended_line(hint, appended, log_path=path)

    processor = AppOwnedHookIngressProcessor(
        lambda _: None,
        applied,
        resident, tmp_path,
    )
    try:
        rows = tuple(HookIngressRequest("claude", str(path), _hook_payload(i)) for i in (1, 2))
        processor.process_batch(rows)
        assert published_sizes == [2, 2]
        assert order == [
            ("register", "fixture-event-1"), ("apply", "fixture-event-1"),
            ("register", "fixture-event-2"), ("apply", "fixture-event-2"),
        ]
    finally:
        resident.close()


def test_snapshot_callers_skip_identical_checkpoints(tmp_path, monkeypatch):
    from jrbar.collector import LiveAgentMonitor
    from jrbar.core_usage_samples import UsageSampleBuffer

    latest = tmp_path / "latest.json"
    forecast = tmp_path / "usage-samples.json"
    monitor = LiveAgentMonitor(latest_state_path=latest)
    samples = UsageSampleBuffer(forecast)
    monitor.write_latest_state()
    assert samples.save(now=0.0)
    prior = latest.stat().st_ino, forecast.stat().st_ino
    writes = []
    write = os.write

    def recorded(descriptor, payload):
        writes.append(len(payload))
        return write(descriptor, payload)

    monkeypatch.setattr(os, "write", recorded)
    monitor.write_latest_state()
    assert samples.save(now=60.0)
    assert writes == []
    assert (latest.stat().st_ino, forecast.stat().st_ino) == prior


def test_reconcile_commits_each_bounded_dirty_chunk(tmp_path, history_clock, monkeypatch):
    index = token_history_index.TokenHistoryIndex(tmp_path / "history.sqlite3", background_build=False)
    db = index._connect()
    try:
        db.execute("INSERT INTO files VALUES (1, 'key', 'claude', 'fixture', 'fixture', NULL, 0)")
        db.executemany("INSERT INTO strings(value) VALUES (?)", [("claude",), ("session",), ("model",)])
        db.execute("""
            WITH RECURSIVE keys(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM keys WHERE n<4100)
            INSERT INTO raw SELECT CAST(printf('%032x', n) AS BLOB),
                1,n,1,2,3,1996192,0,1,0,0,0,0,0 FROM keys
        """)
        db.execute("INSERT INTO dirty SELECT dedupe FROM raw")
        db.commit()
        sizes = []

        def after_commit():
            if not db.in_transaction:
                sizes.append(db.execute("SELECT count(*) FROM dirty").fetchone()[0])

        monkeypatch.setattr(index, "checkpoint", after_commit)
        index.scan({})
        assert sizes == [4, 0]
        assert db.execute("SELECT sum(active) FROM raw").fetchone() == (4100,)
        assert db.execute("PRAGMA temp.cache_size").fetchone() == (-16384,)
    finally:
        index.close()


def test_duplicate_ingest_orders_destination_keys(tmp_path, history_clock):
    source = tmp_path / "transcripts"
    source.mkdir()
    data = "".join(claude(f"message-{i}", "2026-10-25T01:00:00Z") for i in range(20))
    (source / "first.jsonl").write_text(data)
    index = token_history_index.TokenHistoryIndex(tmp_path / "history.sqlite3", background_build=False)
    try:
        index.scan({"claude": (source,)})
        statements = []
        index.writer.set_trace_callback(statements.append)
        (source / "second.jsonl").write_text(data)
        index.scan({"claude": (source,)})
        assert index.writer.execute("SELECT count(*) FROM copies").fetchone() == (20,)
        copies_insert, = [sql for sql in statements if sql.startswith("INSERT OR IGNORE INTO copies")]
        assert "ORDER BY i.dedupe,i.file,i.seq" in copies_insert
    finally:
        index.close()


def test_synced_hook_is_delivered_if_derived_checkpoint_fails(tmp_path, monkeypatch):
    from jrbar import hook_dedupe
    from jrbar.hook import HookProcessingOutcome, process_live_hook_batch

    def unavailable(*args, **kwargs):
        raise OSError("checkpoint unavailable")

    monkeypatch.setattr(hook_dedupe, "atomic_private_write", unavailable)
    path = tmp_path / "claude.jsonl"
    hints = []
    resident = ResidentDeduplicators()
    try:
        payloads = tuple(_hook_payload(i) for i in range(2))
        for outcome in (HookProcessingOutcome.WRITTEN, HookProcessingOutcome.DUPLICATE):
            assert process_live_hook_batch(
                "claude", path, payloads, deduplicator_for=resident,
                publish=lambda hint, _: hints.append(hint.event_token.value),
            ) == (outcome, outcome)
        assert hints == ["fixture-event-0", "fixture-event-1"]
        assert len(path.read_bytes().splitlines()) == 2
    finally:
        resident.close()


def test_hook_group_compaction_holds_the_stable_append_lock(tmp_path, monkeypatch):
    import fcntl

    from jrbar import hook
    from jrbar.hook import process_live_hook_batch

    path = tmp_path / "claude.jsonl"
    lock_path = tmp_path / "claude.jsonl.dedupe.json.lock"
    compacted_with_lock = []

    def check_lock(_path, **_kwargs):
        with lock_path.open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                compacted_with_lock.append(True)
            else:
                compacted_with_lock.append(False)
        return False

    monkeypatch.setattr(hook.audit, "compact_jsonl_file", check_lock)
    monkeypatch.setattr(hook.audit, "TRIM_THRESHOLD_BYTES", 1)
    resident = ResidentDeduplicators()
    try:
        process_live_hook_batch("claude", path, (_hook_payload(1), _hook_payload(2)),
                                deduplicator_for=resident, publish=lambda *_: None)
        assert compacted_with_lock == [True]
    finally:
        resident.close()
