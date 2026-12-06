"""File-edit cases adapted from the independent daemon CPU review."""

from __future__ import annotations

import json
import os
from collections import deque
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from jrbar import _status_bar_production as production
from jrbar import collector
from jrbar.collector import AgentMonitor, LiveAgentMonitor, SourceSpec
from jrbar.core_projection import build_state_document
from jrbar.core_server import CoreServer, _Client, encode_frame
from jrbar.models import AgentMode, HookEvent
from jrbar.operator_state import BootIdentifier, ClockSample
from jrbar.transcript_runtime import TRANSCRIPT_REASON_SCAN_FAILED, TranscriptFallbackService

BASE = datetime(2026, 11, 1, tzinfo=timezone.utc)


def identity(index):
    return f"00000000-0000-4000-8000-{index:012d}"


def stamp(offset):
    return (BASE + timedelta(seconds=offset)).isoformat()


def line(value):
    return json.dumps(value, separators=(",", ":")).encode() + b"\n"


def header(provider, index):
    if provider == "codex":
        return line({"type": "turn_context", "timestamp": stamp(0),
                     "payload": {"cwd": "/synthetic", "turn_id": f"turn-{index}"}})
    if provider == "pi":
        return line({"type": "session", "id": identity(index), "cwd": "/synthetic", "timestamp": stamp(0)})
    if provider == "gemini":
        return line({"sessionId": identity(index), "startTime": stamp(0)})
    return b""


def record(provider, offset, *, ending=False, text="Synthetic work is complete.", width=0):
    if provider == "claude":
        message = ({"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}
                   if ending else {"content": text})
        value = {"type": "assistant" if ending else "user", "timestamp": stamp(offset),
                 "cwd": "/synthetic", "message": message}
    elif provider == "codex":
        value = {"type": "response_item", "timestamp": stamp(offset), "payload": {
            "type": "message", "role": "assistant" if ending else "user", "content": text}}
    elif provider == "pi":
        value = {"type": "message", "timestamp": stamp(offset), "message": {
            "role": "assistant" if ending else "user", "stopReason": "stop", "content": text}}
    else:
        value = {"type": "gemini" if ending else "user", "id": str(offset),
                 "timestamp": stamp(offset), "content": text}
    raw = line(value)
    return raw if not width else raw[:-1] + b" " * (width - len(raw)) + b"\n"


def append(path, row, offset):
    with path.open("ab") as stream:
        stream.write(row)
    touch(path, offset)


def touch(path, offset):
    epoch = BASE.timestamp() + offset
    os.utime(path, (epoch, epoch))


class Replay:
    def __init__(self, root, sources, *, cap=1):
        self.root = root
        self.scanner = AgentMonitor(sources=sources, transcript_records_cache_max_bytes=cap)
        self.live = LiveAgentMonitor(clock_sampler=lambda: ClockSample(
            BASE.timestamp() + 100, 100, BootIdentifier("synthetic-replay"),
        ))
        self.controller = production.JRStatusBarController()
        self.controller.transcript_monitor = self.scanner
        self.controller.monitor = self.live
        self.controller.transcript_watermark = None
        self.controller.transcript_fallback_signature = None
        self.service = TranscriptFallbackService()
        self.callbacks = deque()
        self.controller._event_refresh_edge = lambda: ()
        self.controller.performSelector_withObject_afterDelay_ = (
            lambda selector, payload, _: self.callbacks.append((selector, payload))
        )
        self.generation = 0

    def scan(self):
        self.generation += 1
        batch = self.service._scan(SimpleNamespace(
            monitor=self.scanner, generation=self.generation, force=False,
            cutoff=self.controller.transcript_watermark,
            known_signature=self.controller.transcript_fallback_signature,
        ))
        self.controller.applyTranscriptFallbackBatch_(batch)
        while self.callbacks:
            selector, payload = self.callbacks.popleft()
            getattr(self.controller, selector.replace(":", "_"))(payload)
        return batch

    def mode(self, index):
        snapshot = self.live.snapshot()
        return next(row.mode for row in (*snapshot.statuses, *snapshot.stale_statuses)
                    if row.session_id == identity(index))


def sources_for(root, provider):
    root = root / provider
    folder = root / "synthetic"
    folder.mkdir(parents=True)
    paths = [folder / f"{identity(index)}.jsonl" for index in (1, 2)]
    for index, path in enumerate(paths, start=1):
        path.write_bytes(header(provider, index) + record(provider, 1, width=384))
        touch(path, 10 - index)  # Keep the first file ahead of the second.
    return (SourceSpec(provider + "-transcripts", root),), paths


@pytest.mark.parametrize("provider,ending", [
    ("claude", "ask"), ("claude", "completion"), ("codex", "ask"), ("codex", "completion"),
    ("pi", "completion"), ("gemini", "completion"),
])
@pytest.mark.parametrize("boundary", ["discovery", "after-read"])
def test_raced_transcript_is_applied_before_later_watermark(tmp_path, monkeypatch, provider, ending, boundary):
    sources, (first, second) = sources_for(tmp_path, provider)
    replay = Replay(tmp_path, sources)
    replay.scan()
    append(second, record(provider, 82, ending=True), 11)
    text = "Which option should I use?" if ending == "ask" else "Synthetic work is complete."

    if boundary == "after-read":
        append(first, record(provider, 80), 12)

    def mutate():
        nonlocal changed
        if not changed:
            append(first, record(provider, 81, ending=True, text=text), 13)
            changed = True

    changed = False
    if boundary == "discovery":
        original = replay.scanner.input_signature

        def interleaved():
            signature = original()
            mutate()
            return signature

        monkeypatch.setattr(replay.scanner, "input_signature", interleaved)
    else:
        original = replay.scanner._cached_transcript_records

        def interleaved(provider, path, parser):
            rows = original(provider, path, parser)
            if path == first:
                mutate()
            return rows

        monkeypatch.setattr(replay.scanner, "_cached_transcript_records", interleaved)
    batch = replay.scan()

    assert batch.accepted
    assert any(row.session_id == identity(1) and row.logged_at.isoformat() == stamp(81) for row in batch.records)
    if provider in {"claude", "codex"}:
        assert replay.mode(1) is (AgentMode.WAITING_FOR_INPUT if ending == "ask" else AgentMode.COMPLETED)


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("operation", ["same-size", "regrow"])
def test_rewritten_prompt_is_replaced_by_completion(tmp_path, provider, operation):
    sources, (first, second) = sources_for(tmp_path, provider)
    tail = line({"ignore": "x" * (4 * 1024**2 + 64 * 1024)})
    first.write_bytes(header(provider, 1) + record(provider, 1, width=384) + tail)
    touch(first, 9)
    replay = Replay(tmp_path, sources, cap=32 * 1024**2)
    replay.scan()
    assert replay.mode(1) is AgentMode.WORKING
    before = first.stat()
    first.write_bytes(header(provider, 1) + record(provider, 80, ending=True, width=384) + tail
                      + (b"\n" if operation == "regrow" else b""))
    os.utime(first, ns=(before.st_atime_ns, before.st_mtime_ns))
    append(second, b"\n", 11)
    replay.scan()
    assert replay.mode(1) is AgentMode.COMPLETED


def test_a_scan_that_never_settles_leaves_the_watermark_in_place(tmp_path, monkeypatch):
    sources, (first, second) = sources_for(tmp_path, "claude")
    replay = Replay(tmp_path, sources)
    replay.scan()
    previous = replay.controller.transcript_watermark
    append(second, record("claude", 82, ending=True), 11)
    original = replay.scanner.input_signature

    def changing():
        signature = original()
        append(first, b"\n", 12)
        return signature

    with monkeypatch.context() as edit:
        edit.setattr(replay.scanner, "input_signature", changing)
        assert replay.scan().reason == TRANSCRIPT_REASON_SCAN_FAILED
    assert replay.controller.transcript_watermark == previous
    assert replay.scan().accepted
    assert replay.controller.transcript_watermark > previous


def test_mixed_transcript_edits_preserve_full_and_delta_frames(tmp_path, monkeypatch):
    claude, (first, sidechain) = sources_for(tmp_path, "claude")
    codex, (second, _) = sources_for(tmp_path, "codex")
    optimized = Replay(tmp_path, claude + codex, cap=1024)
    reference = Replay(tmp_path, claude + codex, cap=1024)
    monkeypatch.setattr(reference.scanner, "iter_transcript_replay_records", None)
    clock = [100.0]
    monkeypatch.setattr(collector, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    clients = []
    streams = []
    for _ in range(2):
        server = CoreServer(dispatch=lambda *_: {}, initial_documents=lambda: [])
        output = [[], []]
        for index, frames in enumerate(output):
            client = _Client(SimpleNamespace(sendall=frames.append), index)
            client.state_slices = index == 1
            client.finish_priming()
            server._clients.append(client)
        clients.append(server)
        streams.append(output)

    def step():
        records = []
        for replay, server in zip((optimized, reference), clients, strict=True):
            batch = replay.scan()
            assert batch.accepted
            records.append(batch.records)
            snapshot = replay.live.snapshot()
            document = build_state_document(
                now=BASE.timestamp() + clock[0], generation=replay.generation, snapshot=snapshot,
                ask_statuses=tuple(row for row in snapshot.statuses if row.is_hard_ask),
                unseen_completion_ids=(), operator_state=snapshot.operator_state,
            )
            server._fan_out(encode_frame(document))
        assert records[0] == records[1]
        assert streams[0] == streams[1]
        return records[0]

    step()
    ask = HookEvent(
        provider="claude", logged_at=datetime.fromisoformat(stamp(40)), session_id=identity(1),
        event_name="PermissionRequest", tool_name="Read",
        raw={"session_id": identity(1), "hook_event_name": "PermissionRequest", "tool_name": "Read",
             "tool_use_id": "synthetic-call", "tool_input": {"file_path": "/synthetic/fixture.txt"}},
    )
    worker = HookEvent(
        provider="claude", logged_at=datetime.fromisoformat(stamp(41)), session_id=identity(1),
        agent_id="synthetic-worker", event_name="SubagentStart",
        raw={"session_id": identity(1), "agent_id": "synthetic-worker", "agent_type": "Explore"},
    )
    for replay in (optimized, reference):
        replay.live.ingest_record(ask)
        replay.live.ingest_record(ask)
        replay.live.ingest_record(worker)
    assert not step()
    assert len(optimized.live.snapshot().operator_state.requests) == 1
    snapshot = optimized.live.snapshot()
    assert any(row.is_subagent for row in (*snapshot.statuses, *snapshot.stale_statuses))

    append(sidechain, line({"type": "assistant", "timestamp": stamp(42), "isSidechain": True,
                           "message": {"stop_reason": "end_turn", "content": "Which option should I use?"}}), 42)
    assert [(row.provider, row.event_name) for row in step()] == [("claude", "Stop")]
    append(first, line({"type": "user", "message": {"content": "Uses the file timestamp"}}), 43)
    fresh = step()
    assert any(row.logged_at.isoformat() == stamp(43) for row in fresh)

    completion = record("codex", 45, ending=True)
    append(second, completion[:len(completion) // 2], 44)
    assert not step()
    append(second, completion[len(completion) // 2:], 45)
    assert [row.event_name for row in step()] == ["Stop"]
    append(first, record("claude", 44, ending=True), 46)
    assert not step()  # The existing watermark excludes the late embedded stamp.

    new = first.with_name(f"{identity(3)}.jsonl")
    append(new, record("claude", 50, ending=True), 50)
    clock[0] = 144
    assert not step()
    clock[0] = 145
    assert [row.session_id for row in step()] == [identity(3)]
