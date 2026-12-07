"""File-edit cases adapted from the independent daemon CPU review."""

from __future__ import annotations

import json
import os
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from jrbar import _status_bar_production as production
from jrbar import collector
from jrbar.collector import AgentMonitor, LiveAgentMonitor, SourceSpec
from jrbar.core_projection import build_state_document
from jrbar.core_server import CoreServer, _Client, encode_frame
from jrbar.models import AgentMode, HookEvent
from jrbar.operator_state import BootIdentifier, ClockSample
from jrbar.transcript_runtime import TranscriptFallbackService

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
        self.wall = 100

        def sample():
            return ClockSample(BASE.timestamp() + self.wall, self.wall, BootIdentifier("synthetic-replay"))

        self.scanner = AgentMonitor(sources=sources, transcript_records_cache_max_bytes=cap, clock_sampler=sample)
        self.live = LiveAgentMonitor(clock_sampler=sample)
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
    if boundary == "after-read":
        # The first pass delivers both captured prefixes. An append after
        # reading belongs to the next pass and keeps its file-local order.
        assert replay.mode(2) is AgentMode.COMPLETED
        batch = replay.scan()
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


def test_repeated_discovery_writes_do_not_repeat_or_refuse_quiet_rows(tmp_path, monkeypatch):
    sources, (first, second) = sources_for(tmp_path, "claude")
    replay = Replay(tmp_path, sources)
    replay.scan()
    append(second, record("claude", 82, ending=True), 11)
    original = replay.scanner.input_signature

    def changing():
        signature = original()
        append(first, b"\n", 12)
        return signature

    with monkeypatch.context() as edit:
        edit.setattr(replay.scanner, "input_signature", changing)
        assert replay.scan().accepted
    assert replay.mode(2) is AgentMode.COMPLETED
    assert not replay.scan().records


@pytest.mark.parametrize("provider", ["claude", "codex", "pi", "gemini"])
def test_a_busy_writer_cannot_hide_questions_or_other_files(tmp_path, monkeypatch, provider):
    sources, (busy, quiet) = sources_for(tmp_path, provider)
    replay = Replay(tmp_path, sources, cap=8 * 1024**2)
    replay.scan()
    append(busy, record(provider, 81, ending=True, text="Which option should I use?"), 81)
    append(quiet, record(provider, 82, ending=True), 82)
    reader = replay.scanner._cached_transcript_records
    reads = []

    def writing(provider, path, parser):
        rows = reader(provider, path, parser)
        reads.append(path)
        if path == busy:
            append(busy, line({"ignore": "writer output"}), 83)
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(replay.scanner, "_cached_transcript_records", writing)
        assert replay.scan().accepted
    assert reads.count(busy) == reads.count(quiet) == 1
    append(busy, line({"ignore": "more output"}) * 510, 84)
    replay.scan()
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT
    assert replay.mode(2) is AgentMode.COMPLETED


@pytest.mark.parametrize("provider", ["claude", "codex", "pi", "gemini"])
def test_growth_inside_a_read_keeps_the_complete_prefix_and_resumes_the_next_scan(tmp_path, monkeypatch, provider):
    sources, (path, _) = sources_for(tmp_path, provider)
    replay = Replay(tmp_path, sources, cap=8 * 1024**2)
    replay.scan()
    completion = record(provider, 82, ending=True)
    split = len(completion) // 2
    append(path, record(provider, 81, ending=True, text="Which option should I use?") + completion[:split], 81)
    open_file = Path.open
    reads = []

    class ChangingFile:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            self.handle.__enter__()
            return self

        def __exit__(self, *exc):
            return self.handle.__exit__(*exc)

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def read(self, size=-1):
            data = self.handle.read(size)
            if not reads:
                reads.append(None)
                append(path, completion[split:], 82)
            return data

    def opened(target, mode="r", *args, **kwargs):
        handle = open_file(target, mode, *args, **kwargs)
        return ChangingFile(handle) if target == path and mode == "rb" else handle

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", opened)
        first = replay.scan()
    assert first.accepted and reads
    assert [event.logged_at.isoformat() for event in first.records] == [stamp(81)]
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT
    assert [event.logged_at.isoformat() for event in replay.scan().records] == [stamp(82)]
    assert replay.mode(1) is AgentMode.COMPLETED


@pytest.mark.parametrize("provider", ["claude", "codex", "pi", "gemini"])
@pytest.mark.parametrize("existing", [True, False])
def test_a_later_completion_cannot_hide_an_independent_ask(tmp_path, provider, existing):
    sources, (ask, done) = sources_for(tmp_path, provider)
    root = sources[0].path
    replay = Replay(tmp_path, sources)
    replay.scan()
    append(done, record(provider, 82, ending=True), 82)
    replay.scan()

    if not existing:
        ask = root / f"{identity(3)}.jsonl"
        ask.write_bytes(header(provider, 3))
    append(ask, record(provider, 81, ending=True, text="Which option should I use?"), 83)
    touch(root, 83)
    replay.scan()
    assert replay.mode(1 if existing else 3) is AgentMode.WAITING_FOR_INPUT


@pytest.mark.parametrize("provider", ["claude", "codex", "pi", "gemini"])
def test_touch_cannot_restage_an_old_untimed_row_or_hide_a_question(tmp_path, provider):
    sources, (old, ask) = sources_for(tmp_path, provider)
    row = json.loads(record(provider, 80, ending=True))
    del row["timestamp"]
    start = header(provider, 1)
    if start:
        initial = json.loads(start)
        initial.pop("timestamp", None)
        initial.pop("startTime", None)
        start = line(initial)
    bytes_written = start + line(row)
    old.write_bytes(bytes_written)
    touch(old, 78)
    replay = Replay(tmp_path, sources)
    replay.wall = 80
    first = replay.scan()
    stop, = [event for event in first.records if event.event_name == "Stop"]
    assert stop.logged_at.isoformat() == stamp(80)

    replay.wall = 90
    touch(old, 90)
    assert not replay.scan().records
    append(ask, record(provider, 85, ending=True, text="Which option should I use?"), 91)
    assert old.read_bytes() == bytes_written
    replay.scan()
    assert replay.mode(2) is AgentMode.WAITING_FOR_INPUT


@pytest.mark.parametrize("provider", ["claude", "codex", "pi", "gemini"])
@pytest.mark.parametrize("timestamped", [True, False])
def test_compaction_does_not_reopen_an_answered_question(tmp_path, provider, timestamped):
    sources, (path, _) = sources_for(tmp_path, provider)
    prelude = header(provider, 1) + record(provider, 10)
    question = json.loads(record(provider, 60, ending=True, text="Which option should I use?"))
    if not timestamped:
        del question["timestamp"]
    path.write_bytes(prelude + line({"ignore": "obsolete prefix"}) + line(question))
    touch(path, 77)
    replay = Replay(tmp_path, sources, cap=8 * 1024**2)
    replay.wall = 78
    replay.scan()
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT

    next_turn = record(provider, 82, text="Use the first option.")
    append(path, next_turn, 82)
    replay.wall = 83
    replay.scan()
    assert replay.mode(1) is AgentMode.WORKING

    path.write_bytes(prelude + line(question) + next_turn)
    touch(path, 90)
    replay.wall = 91
    batch = replay.scan()
    assert replay.mode(1) is AgentMode.WORKING
    assert not batch.records


@pytest.mark.parametrize("provider", ["claude", "codex", "pi", "gemini"])
def test_a_later_identical_untimed_question_is_a_new_row(tmp_path, provider):
    sources, (path, _) = sources_for(tmp_path, provider)
    question = json.loads(record(provider, 60, ending=True, text="Which option should I use?"))
    del question["timestamp"]
    replay = Replay(tmp_path, sources, cap=8 * 1024**2)
    replay.wall = 78
    append(path, line(question), 77)
    replay.scan()
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT

    replay.wall = 83
    append(path, record(provider, 82, text="Use the first option."), 82)
    replay.scan()
    assert replay.mode(1) is AgentMode.WORKING

    replay.wall = 91
    append(path, line(question), 90)
    assert [event.logged_at.isoformat() for event in replay.scan().records] == [stamp(91)]
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT


@pytest.mark.parametrize("provider", ["pi", "gemini"])
def test_transcript_alias_does_not_replay_a_session_question(tmp_path, monkeypatch, provider):
    sources, (path, _) = sources_for(tmp_path, provider)
    replay = Replay(tmp_path, sources, cap=8 * 1024**2)
    question = json.loads(record(provider, 60, ending=True, text="Which option should I use?"))
    del question["timestamp"]
    replay.wall = 78
    append(path, line(question), 77)
    replay.scan()
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT

    replay.wall = 83
    append(path, record(provider, 82, text="Use the first option."), 82)
    replay.scan()
    assert replay.mode(1) is AgentMode.WORKING
    applied = []
    ingest = replay.live.ingest_record

    def capture(event):
        applied.append(event)
        return ingest(event)

    monkeypatch.setattr(replay.live, "ingest_record", capture)
    alias = path.with_name(f"{identity(3)}.jsonl")
    alias.hardlink_to(path)
    touch(sources[0].path, 90)
    replay.wall = 91
    replay.scan()
    assert not applied
    assert replay.mode(1) is AgentMode.WORKING

    replay.wall = 93
    append(alias, record(provider, 92, ending=True), 92)
    replay.scan()
    assert [(event.event_name, event.logged_at.isoformat()) for event in applied] == [("Stop", stamp(92))]


def test_mixed_transcript_edits_preserve_full_and_delta_frames(tmp_path, monkeypatch):
    claude, (first, sidechain) = sources_for(tmp_path, "claude")
    codex, (second, _) = sources_for(tmp_path, "codex")
    optimized = Replay(tmp_path, claude + codex, cap=1024)
    reference = Replay(tmp_path, claude + codex)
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
        # Force the reference to read every selected file. Use the same
        # row identity, time assignment and controller on both arms.
        reference.controller.transcript_fallback_signature = None
        for state in reference.scanner._transcript_replay_files.values():
            state.stamp = None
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
    assert any(row.logged_at.isoformat() == stamp(100) for row in fresh)

    completion = record("codex", 45, ending=True)
    append(second, completion[:len(completion) // 2], 44)
    assert not step()
    append(second, completion[len(completion) // 2:], 45)
    assert [row.event_name for row in step()] == ["Stop"]
    append(first, record("claude", 44, ending=True), 46)
    assert [row.logged_at.isoformat() for row in step()] == [stamp(44)]

    new = first.with_name(f"{identity(3)}.jsonl")
    append(new, record("claude", 50, ending=True), 50)
    clock[0] = 144
    assert [row.session_id for row in step()] == [identity(3)]


def test_active_tail_rechecks_a_hidden_prefix_edit_at_the_verification_deadline(tmp_path, monkeypatch):
    sources, (path, _) = sources_for(tmp_path, "claude")
    padding = line({"ignore": "x" * 512})
    original = record("claude", 1, width=384) + padding
    path.write_bytes(original)
    touch(path, 1)
    replay = Replay(tmp_path, sources, cap=8 * 1024**2)
    timer = [100]
    monkeypatch.setattr(collector, "time", SimpleNamespace(monotonic=lambda: timer[0]))
    replay.scan()
    path.write_bytes(record("claude", 80, ending=True, width=384) + padding + b"\n")
    touch(path, 20)
    assert not replay.scan().records  # Only the append guard was sampled.
    timer[0] += collector.TRANSCRIPT_PREFIX_VERIFY_SECONDS
    assert [item.event_name for item in replay.scan().records] == ["Stop"]
    assert replay.mode(1) is AgentMode.COMPLETED


def test_recently_displaced_transcript_can_reenter_the_replay_list(tmp_path, monkeypatch):
    sources, (first, second) = sources_for(tmp_path, "claude")
    monkeypatch.setitem(collector._TRANSCRIPT_FILE_LIMITS, "claude-transcripts", 2)
    monkeypatch.setattr(collector, "time", SimpleNamespace(monotonic=lambda: 100))
    replay = Replay(tmp_path, sources)
    replay.scan()
    third = second.with_name(f"{identity(3)}.jsonl")
    append(third, record("claude", 30), 30)
    append(second, record("claude", 31), 31)
    replay.scan()

    append(first, record("claude", 32, ending=True), 32)
    batch = replay.scan()
    assert [(row.session_id, row.event_name) for row in batch.records] == [(identity(1), "Stop")]
    assert replay.mode(1) is AgentMode.COMPLETED


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="A growing rewrite can preserve the guards and leave the replay window before the five-minute check.",
)
@pytest.mark.parametrize("keep_head_guard", [False, True])
def test_growing_rewrite_keeps_the_question_in_the_replay_window(tmp_path, monkeypatch, keep_head_guard):
    folder = tmp_path / "claude" / "synthetic"
    folder.mkdir(parents=True)
    paths = [folder / f"{identity(index)}.jsonl" for index in range(1, 25)]
    head = line({"ignore": "stable head" * 128}) if keep_head_guard else b""
    initial = head + record("claude", 1, width=384) + line({"ignore": "x" * 200_000})
    for index, path in enumerate(paths, start=1):
        path.write_bytes(initial)
        touch(path, 1 + index)
    target = paths[0]
    ticks = [100]
    monkeypatch.setattr(collector, "time", SimpleNamespace(monotonic=lambda: ticks[0]))
    replay = Replay(tmp_path, (SourceSpec("claude-transcripts", folder.parent),), cap=8 * 1024**2)
    replay.scan()
    assert replay.mode(1) is AgentMode.WORKING

    question = record("claude", 80, ending=True, text="Which option should I use?", width=384)
    edited = head + question + initial[len(head) + 384:] + line({"ignore": "growing"})
    if keep_head_guard:
        assert edited[:256] == initial[:256]
    assert edited[len(initial) - 256:len(initial)] == initial[-256:]
    target.write_bytes(edited)
    touch(target, 100)
    replay.wall = 101
    replay.scan()
    mode_before_verification = replay.mode(1)

    append(target, line({"ignore": "new output"}) * 510, 101)
    replay.scan()
    ticks[0] += collector.TRANSCRIPT_PREFIX_VERIFY_SECONDS
    replay.scan()
    assert mode_before_verification is AgentMode.WAITING_FOR_INPUT
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT
