"""Exercise resident deduplication through the single-hook socket."""

import json
import os
import tempfile
import threading
from pathlib import Path

import pytest

from jrbar import hook
from jrbar.hook_dedupe import HookEventDeduplicator, ResidentDeduplicators, ResidentHookDeduplicator
from jrbar.hook_ingress import AppOwnedHookIngressProcessor, HookIngressRequest, HookIngressService
from jrbar.hook_ingress_protocol import HookIngressDisposition, submit_hook_ingress


def payload(index):
    return json.dumps({
        "hook_event_name": "PreToolUse", "session_id": "fixture-session",
        "event_id": f"fixture-event-{index:07d}", "tool_name": "Read", "tool_use_id": f"tool-{index:07d}",
    })


def test_300_single_hooks_stay_under_checkpoint_write_budget(tmp_path, monkeypatch):
    path = tmp_path / "claude.jsonl"
    checkpoint = hook.hook_dedupe_path(path)
    resident = ResidentDeduplicators()
    received = threading.Condition()
    receipts = []
    created = []
    written = 0
    open_file, write = os.open, os.write

    def record_open(name, flags, *args, **kwargs):
        if flags & os.O_CREAT and str(name).startswith(checkpoint.name + ".") and str(name).endswith(".tmp"):
            created.append(name)
        return open_file(name, flags, *args, **kwargs)

    def record_write(descriptor, data):
        nonlocal written
        size = write(descriptor, data)
        written += size
        return size

    def complete(receipt):
        with received:
            receipts.append(receipt)
            received.notify_all()

    with tempfile.TemporaryDirectory(prefix="jrbd-rf-", dir="/tmp") as socket_dir:
        service = HookIngressService(
            process=AppOwnedHookIngressProcessor(lambda _: None, lambda *_: None, resident, tmp_path),
            receipt_handler=complete, socket_path=Path(socket_dir).resolve() / "h.sock",
        )
        service.start()

        def deliver(index):
            req = HookIngressRequest("claude", str(path), payload(index))
            assert submit_hook_ingress(req, socket_path=service.socket_path, timeout_seconds=1.0) is HookIngressDisposition.ACCEPTED
            with received:
                expected = index + 41
                assert received.wait_for(lambda: len(receipts) == expected, timeout=5)
                assert receipts[-1].outcome.value == "succeeded"

        try:
            for index in range(-40, 0):
                deliver(index)
            monkeypatch.setattr(os, "open", record_open)
            monkeypatch.setattr(os, "write", record_write)
            for index in range(300):
                deliver(index)
        finally:
            assert service.close(timeout_seconds=5)
            resident.close()

    # Main rewrites its 128-token window on each singleton. Even including
    # shutdown publication, the log plus checkpoints fit below 2 KiB/hook.
    assert written <= 300 * 2048
    assert len(created) <= 4
    assert len(path.read_bytes().splitlines()) == 340
    assert json.loads(checkpoint.read_bytes())["tokens"][-1] == "fixture-event-0000299"


@pytest.mark.parametrize("state", ["legacy", "missing", "torn", "past-end", "rotated", "large-delta"])
def test_first_hook_checks_only_a_bounded_tail(tmp_path, monkeypatch, state):
    path = tmp_path / "claude.jsonl"
    checkpoint = hook.hook_dedupe_path(path)
    _, _, shaped = hook.routed_hook_payload("claude", path, payload(0))
    record = hook._normalized_hook_record("claude", shaped)
    template = hook._encode_hook_record(record)
    tokens = [f"fixture-event-{index:07d}" for index in range(3000)]
    path.write_text("".join(template.replace("fixture-event-0000000", token) for token in tokens))
    stat = path.stat()
    document = {"version": 1, "tokens": tokens[-128:]}
    if state in {"past-end", "rotated", "large-delta"}:
        inode = stat.st_ino + int(state == "rotated")
        offset = 0 if state == "large-delta" else stat.st_size + int(state == "past-end")
        document["log_cursor"] = [stat.st_dev, inode, offset]
    if state != "missing":
        raw = json.dumps(document, separators=(",", ":"))
        if state == "torn":
            raw = raw[:-2] + ',"unfinished'
        checkpoint.write_text(raw)
    read = os.read
    examined = []

    def count_log_reads(descriptor, size):
        result = read(descriptor, size)
        if os.fstat(descriptor).st_ino == stat.st_ino:
            examined.append(len(result))
        return result

    monkeypatch.setattr(os, "read", count_log_reads)
    resident = ResidentHookDeduplicator(checkpoint)
    try:
        assert not resident.accept(tokens[-1])
        assert resident.run_once("new-event", lambda: None)
        assert sum(examined) <= 128 * 1024
    finally:
        resident.close()


def test_checkpointed_compaction_leaves_no_recovery_delta(tmp_path, monkeypatch):
    path = tmp_path / "claude.jsonl"
    checkpoint = hook.hook_dedupe_path(path)
    resident = ResidentDeduplicators()
    read = os.read
    first_recovery = []

    def count_log_reads(descriptor, size):
        result = read(descriptor, size)
        if os.fstat(descriptor).st_ino == path.stat().st_ino:
            first_recovery.append(len(result))
        return result

    # Start with real normalized rows, then force the next group over the
    # threshold without using a real-size log in the unit suite.
    hook.process_hook_payload("claude", path, payload(-1), refresh=False)
    monkeypatch.setattr(hook.audit, "TRIM_THRESHOLD_BYTES", 1)
    old_inode = path.stat().st_ino
    try:
        hook.process_live_hook_batch("claude", path, (payload(1), payload(2)),
                                     deduplicator_for=resident, publish=lambda *_: None)
        stat = path.stat()
        assert stat.st_ino != old_inode
        assert json.loads(checkpoint.read_bytes())["log_cursor"] == [stat.st_dev, stat.st_ino, stat.st_size]
        monkeypatch.setattr(os, "read", count_log_reads)
        assert not HookEventDeduplicator(checkpoint).accept("fixture-event-0000002")
        assert sum(first_recovery) == 0
    finally:
        resident.close()


def test_idle_worker_checkpoints_after_publishing_hook(tmp_path, monkeypatch):
    from jrbar import hook_dedupe, hook_ingress

    path = tmp_path / "claude.jsonl"
    checkpoint = hook.hook_dedupe_path(path)
    resident = ResidentDeduplicators()
    saved = threading.Event()
    published = []
    atomic_write = hook_dedupe.atomic_private_write

    def observed(target, data, **kwargs):
        written = atomic_write(target, data, **kwargs)
        if target == checkpoint:
            saved.set()
        return written

    monkeypatch.setattr(hook_dedupe, "atomic_private_write", observed)
    monkeypatch.setattr(hook_ingress, "_CHECKPOINT_IDLE_SECONDS", 0.0, raising=False)
    service = HookIngressService(process=AppOwnedHookIngressProcessor(
        lambda _: None, lambda *_: published.append(checkpoint.exists()), resident, tmp_path,
    ))
    try:
        assert service.submit(HookIngressRequest("claude", str(path), payload(1))).value == "accepted"
        assert saved.wait(5)
        assert published == [False]
        assert HookEventDeduplicator(checkpoint).tokens() == ("fixture-event-0000001",)
    finally:
        assert service.close(timeout_seconds=5)
        resident.close()
