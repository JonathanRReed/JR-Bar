"""Count writes on synthetic stores and interrupt publication before commit."""

import json
import os
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest

from jrbar import private_io, token_history_index, usage_percent_history
from jrbar.hook import process_hook_payload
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
    syncs = []
    fsync = os.fsync

    def traced(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_trace_callback(statements.append)
        return db

    def counted(descriptor):
        syncs.append(os.fstat(descriptor).st_ino)
        fsync(descriptor)

    monkeypatch.setattr(sqlite3, "connect", traced)
    monkeypatch.setattr(os, "fsync", counted)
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
    assert syncs == []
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


def test_resident_dedupe_appends_and_shares_the_recent_window(tmp_path):
    path = tmp_path / "claude.jsonl.dedupe.json"
    resident = ResidentDeduplicators(max_tokens=4)
    live = resident(path)
    standalone = HookEventDeduplicator(path, max_tokens=4)
    try:
        assert live.run_batch(("one", "two", "three", "four"), lambda _: None) == (0, 1, 2, 3)
        prior = path.read_bytes()
        assert live.run_batch(("five", "one", "five"), lambda _: None) == (0, 1)
        assert path.read_bytes().startswith(prior[:-2])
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
    first, interrupted, last = path.read_bytes().splitlines(keepends=True)
    assert first == prior
    with pytest.raises(ValueError):
        json.loads(interrupted)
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
