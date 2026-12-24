"""An appended transcript is read from where the last read stopped."""

import random
from dataclasses import replace

import pytest
from test_transcript_incremental import SESSION, encoded, header, row

from jrbar.collector import AgentMonitor, SourceSpec, _default_clock_sample

PROVIDERS = {"claude-transcripts": "claude", "codex-transcripts": "codex"}


def drain(monitor):
    seen = list(monitor.iter_transcript_replay_records(monitor.input_signature(), 100_000))
    for item in seen:
        monitor.acknowledge_transcript_record(item.key)
    return seen


@pytest.mark.parametrize("source", PROVIDERS)
@pytest.mark.parametrize("seed", range(6))
def test_an_append_matches_a_whole_read(tmp_path, monkeypatch, source, seed):
    provider = PROVIDERS[source]
    rng = random.Random(seed)
    path = tmp_path / "root" / f"{SESSION}.jsonl"
    path.parent.mkdir()
    path.write_bytes(encoded(header(provider)) + b"".join(encoded(row(provider, rng, i)) for i in range(480)))
    start = _default_clock_sample()
    now = [start]
    quick, whole = (AgentMonitor(sources=(SourceSpec(source, path.parent),), clock_sampler=lambda: now[0])
                    for _ in range(2))
    whole._extend_replay_tail = lambda *_: None
    extended = []
    extend = quick._extend_replay_tail
    monkeypatch.setattr(quick, "_extend_replay_tail", lambda *args: extended.append(extend(*args)) or extended[-1])
    pending = b""
    for index in range(120):
        now[0] = replace(start, wall_epoch=start.wall_epoch + index)
        operation = rng.randrange(24)
        if operation < 20:
            lines = b"".join(encoded(row(provider, rng, index)) for _ in range(rng.choice([1, 1, 2, 9])))
            data = pending + lines
            cut = len(data) - (rng.randrange(1, 60) if operation == 0 else 0)
            with path.open("ab") as stream:
                stream.write(data[:cut])
            pending = data[cut:]
        elif operation == 20:
            body = path.read_bytes()
            path.write_bytes(body.replace(b"0", b"1", 1) + encoded(row(provider, rng, index)))
            pending = b""
        elif operation == 21:
            path.write_bytes(path.read_bytes()[: rng.randrange(path.stat().st_size)])
            pending = b""
        elif operation == 22:
            with path.open("ab") as stream:
                stream.write('{"text":"odd\u2028break"}\n'.encode())
            pending = b""
        assert drain(quick) == drain(whole), (index, operation)
        mine, reference = (monitor._transcript_replay_files[source, str(path)] for monitor in (quick, whole))
        assert mine.keys[:-1] == reference.keys[:-1], (index, operation)
        assert list(mine.rows.values()) == list(reference.rows.values()), (index, operation)
        assert mine.first_seen == reference.first_seen
    assert sum(result is not None for result in extended) > 40


def answer(index):
    return {"type": "assistant", "timestamp": f"2026-10-25T12:00:{index % 60:02d}Z", "cwd": "/synthetic",
            "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": f"synthetic {index}"}]}}


def test_an_append_visits_only_its_own_rows(tmp_path, monkeypatch):
    from jrbar.transcript_tail import TranscriptRow

    path = tmp_path / f"{SESSION}.jsonl"
    path.write_bytes(b"".join(encoded(answer(i)) for i in range(600)))
    monitor = AgentMonitor(sources=(SourceSpec("claude-transcripts", tmp_path),))
    drain(monitor)
    visited = []
    memo = TranscriptRow.memo
    monkeypatch.setattr(TranscriptRow, "memo", lambda *args: visited.append(1) or memo(*args))
    for index in range(5):
        with path.open("ab") as stream:
            stream.write(encoded(answer(index)))
        drain(monitor)
    # One appended row each time, and at most the new first row of the window.
    assert len(visited) <= 10
