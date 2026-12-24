"""Focused regression tests for rendering, numeric bounds, cycle planning, and save retries."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from light_audit import statuses

from jrbar import deck_board_store, session_usage, usage_stats
from jrbar.colors import ColorSettings, _active_agents
from jrbar.light_mix import plan_agent_mix
from jrbar.provider_usage_parsers import parse_codex_usage, parse_openai_api_usage
from jrbar.provider_usage_platform import normalize_dynamic_lane


class _SyntheticBoard:
    def __init__(self, revision: int = 1) -> None:
        self.revision = revision

    def serialize(self) -> dict:
        return {"version": 1, "revision": self.revision, "slots": {"a": "slot-1"}}

    def restore(self, data: dict) -> None:
        self.revision = int(data.get("revision", 0))


def test_retiring_slot_writer_does_not_mark_a_new_save_idle(tmp_path: Path, monkeypatch) -> None:
    store = deck_board_store.DeckBoardStore(tmp_path / "slots.json")
    started, finish = threading.Event(), threading.Event()

    def write(path, payload):
        started.set()
        assert finish.wait(3)
        path.write_text(payload)

    class SubmitOnRetirement(threading.Condition):
        submitted = False

        def __exit__(self, *args):
            submit = not self.submitted and not store._running
            if submit:
                self.submitted = True
            super().__exit__(*args)
            if submit:
                store.submit(_SyntheticBoard(revision=2))
                assert started.wait(2)

    monkeypatch.setattr(deck_board_store, "atomic_private_write", write)
    store._lock = SubmitOnRetirement()
    store._running = True
    try:
        store._write()  # The first writer retires just as a new revision arrives.
        assert not store.wait_until_idle(timeout=0)
    finally:
        finish.set()
    assert store.wait_until_idle()
    assert json.loads(store.path.read_text())["revision"] == 2


def test_deck_board_store_recovers_after_1025_consecutive_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    failing = [True]
    writes: list[str] = []

    def fake_write(path: Path, payload: str) -> None:
        if failing[0]:
            raise OSError("disk full")
        writes.append(payload)
        path.write_text(payload, encoding="utf-8")

    monkeypatch.setattr(deck_board_store, "atomic_private_write", fake_write)
    store = deck_board_store.DeckBoardStore(tmp_path / "slots.json", monotonic=lambda: now[0])
    board = _SyntheticBoard(revision=1)

    # Simulate 1,030 consecutive failures past the 2**1024 float overflow boundary.
    store._failures = 1020
    for step in range(10):
        board.revision += 1
        store.submit(board)
        # Wait on the condition variable for the single writer thread to finish.
        assert store.wait_until_idle(timeout=2.0) is False
        assert store._running is False
        assert store._retry_at is not None
        delay = store._retry_at - now[0]
        assert delay == pytest.approx(deck_board_store.WRITE_RETRY_CAP_SECONDS)
        now[0] = store._retry_at + 1.0

    assert store._failures == 1030

    # Once storage recovers, the next submit saves cleanly.
    failing[0] = False
    board.revision += 1
    store.submit(board)
    assert store.wait_until_idle(timeout=2.0) is True
    assert store.write_error is None
    assert store._failures == 0
    assert len(writes) == 1
    assert (tmp_path / "slots.json").exists()


def test_cycle_planning_solid_mode_avoids_quadratic_retries() -> None:
    settings = ColorSettings().with_blend_mode("cycle").with_mode_animation("working", "solid")
    rows = statuses((1, 1), "working")
    # This thread's own CPU time: a busy Mac does not count against the plan.
    t0 = time.thread_time()
    plan = plan_agent_mix(_active_agents(rows, settings), settings, led_count=8)
    elapsed = time.thread_time() - t0
    assert elapsed < 0.5
    assert plan.played == "cycle"
    assert len(plan.program.splitlines()) <= 19

    # 32 distinct ASK sessions stay individual in selected_agents; cycle must bail out immediately.
    ask_rows = statuses((16, 16), "ask")
    t1 = time.thread_time()
    ask_plan = plan_agent_mix(_active_agents(ask_rows, settings), settings, led_count=8)
    ask_elapsed = time.thread_time() - t1
    assert ask_elapsed < 0.5
    assert ask_plan.program


def test_codex_rollout_and_limit_labels_are_bounded(tmp_path: Path) -> None:
    huge_label = " ".join(["token"] * 20_000)
    assert len(huge_label) > 100_000

    # Untrusted rollout rate_limits must not smuggle _inventory_windows.
    rollout_file = tmp_path / "rollout.jsonl"
    rollout_record = {
        "timestamp": "2026-10-30T12:00:00Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": None,
            "rate_limits": {
                "_inventory_windows": [{"label": huge_label, "used_percent": 25}],
            },
        },
    }
    rollout_file.write_text(json.dumps(rollout_record) + "\n", encoding="utf-8")
    with rollout_file.open("r", encoding="utf-8") as handle:
        _, windows, _, _, _ = usage_stats._scan_codex_lines(
            handle,
            fallback_session_id="synthetic-session",
            dedupe_secret=b"synthetic-secret",
        )
    assert windows == ()

    # Direct _inventory_windows sanitization and parse_codex_usage both cap label length.
    sanitized = usage_stats.codex_windows_from_limits(
        {"_inventory_windows": [{"label": huge_label, "used_percent": 25}]}
    )
    assert len(sanitized) == 1
    assert len(sanitized[0]["label"]) <= 64

    snapshot = parse_codex_usage(
        windows=[
            {"label": huge_label, "used_percent": 40},
            {"label": "Spark Weekly", "used_percent": 10, "account_limit": False, "limit_name": "GPT-5.3-Codex-Spark"},
        ],
        observed_at=1_700_000_000.0,
    )
    assert all(len(lane.label) <= 64 for lane in snapshot.lanes)
    assert any("Spark" in lane.label for lane in snapshot.lanes)

    lane = normalize_dynamic_lane(
        provider_id="codex",
        lane_id="custom",
        label=huge_label,
        remaining_percent=50.0,
        reset_at=None,
        source_id="test",
        known_lane_ids=frozenset(),
    )
    assert len(lane.label) <= 64


def test_openai_usage_parser_bounds_token_counts() -> None:
    valid = parse_openai_api_usage(
        {
            "usage": {
                "data": [
                    {
                        "results": [
                            {"input_tokens": 1_000_000, "input_cached_tokens": 250_000, "output_tokens": 50_000}
                        ]
                    }
                ]
            },
            "costs": {"data": []},
        },
        observed_at=1_700_000_000.0,
    )
    assert valid.input_tokens == 750_000
    assert valid.cached_input_tokens == 250_000
    assert valid.output_tokens == 50_000

    for oversized in (9223372036854774784, 2**62, 10**19, 10**400):
        with pytest.raises(ValueError):
            parse_openai_api_usage(
                {
                    "usage": {"data": [{"results": [{"input_tokens": oversized, "output_tokens": 0}]}]},
                    "costs": {"data": []},
                },
                observed_at=1_700_000_000.0,
            )


def test_transcript_token_parsers_reject_oversized_counts(tmp_path: Path) -> None:
    keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
    assert usage_stats._token_counts({"input_tokens": 1200, "output_tokens": 300}, keys) == (1200, 0, 0, 300)
    for oversized in (2**62, 10**19, 10**400, float("inf"), float("nan"), -1, True):
        assert usage_stats._token_counts({"input_tokens": oversized, "output_tokens": 0}, keys) is None

    assert session_usage._count({"input_tokens": 4200}, "input_tokens") == 4200
    for oversized in (4611686018427387904, 5_000_000_000_000_000_000, 10**400, float("inf"), float("nan"), -5, True):
        assert session_usage._count({"input_tokens": oversized}, "input_tokens") == 0

    transcript = tmp_path / "claude-session.jsonl"
    line = json.dumps(
        {
            "type": "assistant",
            "timestamp": "2026-10-02T10:00:00Z",
            "message": {
                "id": "msg-1",
                "model": "claude-sonnet-4-5",
                "usage": {
                    "input_tokens": 4611686018427387904,
                    "output_tokens": 4611686018427387904,
                },
            },
        }
    )
    transcript.write_text(line + "\n", encoding="utf-8")
    records, malformed = usage_stats._claude_line(line, "s1", b"secret")
    assert records == []
    assert malformed is True
