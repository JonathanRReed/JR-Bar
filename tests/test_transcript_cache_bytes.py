import json
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

from jrbar.collector import AgentMonitor
from jrbar.models import HookEvent


def test_shared_metadata_keeps_the_same_conservative_byte_budget():
    from jrbar.collector import _transcript_retained_bytes

    record = HookEvent("claude", datetime(2026, 10, 25, tzinfo=timezone.utc), "Stop",
                       {"metadata": [{"message": "synthetic message"}]})
    one = (record,)
    two = (record, record)
    one_record_bytes = _transcript_retained_bytes(one) - sys.getsizeof(one)
    assert _transcript_retained_bytes(two) == sys.getsizeof(two) + 2 * one_record_bytes


def test_daemon_fallback_uses_the_standard_transcript_cache_bound(tmp_path, monkeypatch):
    from jrbar import daemon_controller
    from jrbar.collector import (
        CLAUDE_TRANSCRIPT_PROVIDER,
        TRANSCRIPT_RECORDS_CACHE_MAX_BYTES,
        LiveAgentMonitor,
        SourceSpec,
    )
    from jrbar.settings import AgentMonitorSettings

    sources = (SourceSpec(CLAUDE_TRANSCRIPT_PROVIDER, tmp_path),)
    monkeypatch.setattr(daemon_controller, "default_sources", lambda _: sources)
    controller = SimpleNamespace(settings=AgentMonitorSettings(claude_transcripts_enabled=True),
                                 monitor=LiveAgentMonitor(sources=()),
                                 _acknowledged_request_keys=frozenset)
    monitor = daemon_controller._DaemonController.build_transcript_monitor(controller)
    assert monitor is not None and monitor.transcript_records_cache_max_bytes == TRANSCRIPT_RECORDS_CACHE_MAX_BYTES


def test_metadata_cache_drops_tool_output_and_enforces_total_byte_bound(tmp_path):
    monitor = AgentMonitor(sources=(), transcript_records_cache_max_bytes=4096)
    for offset in range(4):
        path = tmp_path / f"{offset}.jsonl"
        path.write_text("{}")

        def parser(_path):
            yield HookEvent(
                "claude",
                datetime(2026, 10, 25, tzinfo=timezone.utc),
                "PostToolUse",
                {"source": "claude-transcripts", "tool_response": "x" * 100_000},
            )

        records = monitor._cached_transcript_records("claude", path, parser)
        assert "tool_response" not in records[0].raw
    assert sum(row.retained_bytes for row in monitor._transcript_records_cache.values()) <= 4096


def test_a_single_large_message_is_served_but_never_retained(tmp_path):
    monitor = AgentMonitor(sources=(), transcript_records_cache_max_bytes=1024)
    path = tmp_path / "one.jsonl"
    path.write_text("{}")
    text = "synthetic " * 1000
    records = monitor._cached_transcript_records(
        "claude",
        path,
        lambda _: [
            HookEvent(
                "claude",
                datetime(2026, 10, 25, tzinfo=timezone.utc),
                "Stop",
                {"last_assistant_message": text},
                message=text,
            )
        ],
    )
    assert records[0].message == text
    assert monitor._transcript_records_cache == {}


def test_incremental_byte_estimates_match_full_estimates_and_retire_old_records():
    from jrbar.collector import _transcript_cached_bytes, _transcript_retained_bytes

    stamp = datetime(2026, 10, 25, tzinfo=timezone.utc)
    shared = {"metadata": [{"message": "synthetic message"}]}
    first = HookEvent("claude", stamp, "Stop", shared)
    second = HookEvent("claude", stamp, "Stop", shared)
    previous = {}
    for records in [(first,), (first, second, first), (second,), ()]:
        count, previous = _transcript_cached_bytes(records, previous)
        assert count == _transcript_retained_bytes(records)
        assert set(previous) == {id(record) for record in records}


def test_every_busy_transcript_keeps_its_place_in_the_cache_with_long_provider_paths(tmp_path):
    from jrbar.collector import _TRANSCRIPT_FILE_LIMITS, iter_claude_transcript_file

    root = tmp_path / ("x" * 120)
    root.mkdir()
    monitor = AgentMonitor(sources=())
    for session in range(4):
        path = root / f"00000000-0000-4000-8000-{session:012d}.jsonl"
        rows = [json.dumps({
            "type": "assistant", "timestamp": "2026-10-25T12:00:00Z",
            "sessionId": f"00000000-0000-4000-8000-{session:012d}", "cwd": "/synthetic/" + "x" * 80,
            "message": {"id": str(turn), "role": "assistant", "model": "synthetic-model",
                        "stop_reason": "end_turn", "content": [{"type": "text", "text": "Synthetic work"}],
                        "usage": {"input_tokens": 100, "output_tokens": 20}},
        }) for turn in range(500)]
        path.write_text("\n".join(rows) + "\n")
        monitor._cached_transcript_records("claude", path, iter_claude_transcript_file)
    assert len(monitor._transcript_records_cache) == 4
    counted = sum(entry.retained_bytes for entry in monitor._transcript_records_cache.values())
    assert counted / 4 * sum(_TRANSCRIPT_FILE_LIMITS.values()) <= monitor.transcript_records_cache_max_bytes


def test_deeply_nested_tool_arguments_and_pi_rows_do_not_abort_sizing(tmp_path):
    from jrbar.collector import iter_claude_transcript_file
    from jrbar.transcript_sessions import iter_pi_transcript_file

    nested = 0
    for _ in range(600):
        nested = [nested]

    claude_path = tmp_path / "00000000-0000-4000-8000-000000000001.jsonl"
    claude_row = {
        "type": "assistant",
        "timestamp": "2026-10-25T12:00:00Z",
        "sessionId": "00000000-0000-4000-8000-000000000001",
        "cwd": "/synthetic",
        "message": {
            "id": "m1",
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"deep": nested}}],
        },
    }
    claude_path.write_text(json.dumps(claude_row) + "\n")

    pi_path = tmp_path / "00000000-0000-4000-8000-000000000002.jsonl"
    pi_header = {"type": "session", "id": "00000000-0000-4000-8000-000000000002", "cwd": "/synthetic", "timestamp": "2026-10-25T12:00:00Z"}
    pi_row = {
        "type": "message",
        "id": "p1",
        "timestamp": "2026-10-25T12:00:01Z",
        "message": {
            "role": "assistant",
            "content": [{"type": "toolCall", "id": "tc1", "name": "Read", "arguments": nested}],
        },
    }
    pi_path.write_text(json.dumps(pi_header) + "\n" + json.dumps(pi_row) + "\n")

    monitor = AgentMonitor(sources=())
    claude_records = monitor._cached_transcript_records("claude", claude_path, iter_claude_transcript_file)
    pi_records = monitor._cached_transcript_records("pi", pi_path, iter_pi_transcript_file)
    assert any(record.event_name == "PreToolUse" for record in claude_records)
    assert len(pi_records) == 1 and pi_records[0].event_name == "PreToolUse"
