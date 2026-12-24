"""Work the daemon must not repeat: rows, order marks and files it already read."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from jrbar import operator_state, token_history_index
from jrbar.collector import (
    CLAUDE_TRANSCRIPT_PROVIDER,
    AgentMonitor,
    LiveAgentMonitor,
    _CanonicalProjection,
    _default_clock_sample,
    iter_claude_transcript_file,
)
from jrbar.core_usage_history import ScanPass, UsageHistoryScanError, UsageHistoryService
from jrbar.models import AgentMode, AgentStatus, HookEvent, ParentLink
from jrbar.transcript_tail import TranscriptTail

START = _default_clock_sample()


class Day:
    """A live monitor whose clock moves by hand."""

    def __init__(self):
        self.sample = START
        self.monitor = LiveAgentMonitor(clock_sampler=lambda: self.sample, latest_state_path=None, sources=())

    def at(self, seconds):
        self.sample = replace(START, wall_epoch=START.wall_epoch + seconds,
                              monotonic_seconds=START.monotonic_seconds + seconds)

    def hook(self, name, session, agent=None):
        self.at(self.sample.wall_epoch - START.wall_epoch + 0.1)
        raw = {"hook_event_name": name, "session_id": session, "cwd": f"/synthetic/{session}"}
        if agent is not None:
            raw.update(agent_id=agent, agent_type="Explore")
        self.monitor.ingest_record(HookEvent(
            "claude", datetime.fromtimestamp(self.sample.wall_epoch, timezone.utc), name, raw,
            session_id=session, agent_id=agent, cwd=raw["cwd"]))

    def thread(self, session, mode, age):
        """A worker T3 Code runs under a session the hooks know."""
        at = self.sample.wall_epoch - age
        child, parent = f"claude:agent:t3-{session}", f"claude:session:{session}"
        return AgentStatus(
            provider="claude", agent_id=child, display_name="", mode=mode, session_id=session, started_at=at,
            updated_at=datetime.fromtimestamp(at, timezone.utc), event_name="T3", cwd=None,
            t3_thread_id=f"thread-{session}", parent_links=(ParentLink(child, parent, "t3code", at),))


@pytest.fixture
def day():
    """Twenty sessions with two workers each, all finished hours ago, one of
    them with a worker T3 Code still runs, and one live session with a
    finished and a running worker."""
    day = Day()
    for index in range(20):
        day.at(index)
        day.hook("SessionStart", f"old-{index}")
        for worker in ("one", "two"):
            day.hook("SubagentStart", f"old-{index}", f"{worker}-{index}")
            day.hook("SubagentStop", f"old-{index}", f"{worker}-{index}")
        day.hook("Stop", f"old-{index}")
    day.at(2 * 3600)
    day.hook("SubagentStart", "live", "finished")
    day.hook("SubagentStop", "live", "finished")
    day.at(6 * 3600)
    day.hook("SessionStart", "live")
    day.hook("UserPromptSubmit", "live")
    day.hook("SubagentStart", "live", "running")
    day.monitor.replace_external_statuses("t3code", (
        day.thread("old-3", AgentMode.COMPLETED, 5 * 3600), day.thread("old-5", AgentMode.WORKING, 1)))
    return day


def test_finished_workers_do_not_bring_the_whole_day_into_the_roster(day):
    monitor, now = day.monitor, datetime.fromtimestamp(day.sample.wall_epoch, timezone.utc)
    state = monitor.operator_state
    works, supplemental = _CanonicalProjection().select(
        state, monitor._status_overlays_by_work_key, monitor._supplemental_statuses_locked(state), now, 3600.0)
    assert len(state.works) == 63
    # A worker's name counts every worker under its head, finished ones too.
    assert {work.key.work_id.value for work in works} == {"live", "finished", "running", "old-5", "one-5", "two-5"}
    assert "claude:agent:t3-old-5" in {row.agent_id for row in supplemental}
    assert len(supplemental) < 8


def test_the_short_roster_shows_the_same_rows_as_the_whole_one(day, monkeypatch):
    day.monitor.snapshot()
    short = day.monitor.snapshot(check=False)
    monkeypatch.setattr(_CanonicalProjection, "select",
                        lambda _self, state, overlays, supplemental, *_: (state.works, supplemental))
    whole = day.monitor.snapshot(check=True)
    assert day.monitor.roster_check_counts() == {"checks": 2, "differed": 0, "fields": {}}
    assert short.statuses and short.statuses == whole.statuses
    assert short.stale_statuses == whole.stale_statuses


def test_a_hook_does_not_rebuild_the_order_marks_that_already_expired(day, monkeypatch):
    before = day.monitor.operator_state
    built = []
    mark = operator_state.RetainedOrderMark
    monkeypatch.setattr(operator_state, "RetainedOrderMark", lambda *args: built.append(args) or mark(*args))
    day.at(6 * 3600 + 5)
    day.hook("PreToolUse", "live")
    assert len(before.works) == 63
    assert len(built) < 10


def test_an_old_event_for_a_session_with_no_mark_left_is_still_refused(day):
    works = day.monitor.operator_state.works
    day.at(5)
    late = day.sample
    day.at(6 * 3600 + 5)
    raw = {"hook_event_name": "UserPromptSubmit", "session_id": "old-5", "cwd": "/synthetic/project"}
    day.monitor.ingest_record(HookEvent(
        "claude", datetime.fromtimestamp(late.wall_epoch, timezone.utc), "UserPromptSubmit", raw,
        session_id="old-5", cwd=raw["cwd"]))
    assert day.monitor.operator_state.works == works


def test_a_parsed_transcript_keeps_its_digest_and_not_its_bytes(tmp_path):
    path = tmp_path / "session.jsonl"
    path.write_text('{"n": 1}\n' * 200)
    kept, released = TranscriptTail(1024 * 1024), TranscriptTail(1024 * 1024)
    for tail in (kept, released):
        tail.update(path)
    window = kept.window()
    released.release()
    assert released.data == b""
    assert released.window() == window
    with path.open("a") as handle:
        handle.write('{"n": 2}\n')
    for tail in (kept, released):
        tail.update(path, previous_window=window)
    assert released.reused_prefix and kept.reused_prefix
    assert released.data == kept.data and released.window() == kept.window()


def test_sixteen_busy_transcripts_stay_cached(tmp_path):
    monitor = AgentMonitor(sources=())
    paths = []
    for index in range(16):
        path = tmp_path / f"{index}.jsonl"
        path.write_text("".join(json.dumps({
            "type": "assistant", "timestamp": "2026-10-25T01:00:00Z", "uuid": f"{index}-{row}",
            "sessionId": f"synthetic-{index}", "cwd": "/synthetic/project",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "synthetic " * 120}]},
        }) + "\n" for row in range(500)))
        paths.append(path)
    for path in paths:
        monitor._cached_transcript_records(CLAUDE_TRANSCRIPT_PROVIDER, path, iter_claude_transcript_file)
    assert len(monitor._transcript_records_cache) == 16


def test_a_scan_in_the_child_keeps_the_card_reading_current(tmp_path, monkeypatch):
    index = token_history_index.TokenHistoryIndex(tmp_path / "state/history.sqlite3", background_build=False)
    monkeypatch.setitem(token_history_index._INDEXES, index.path, index)
    now = time.time()
    index.checked_at.update(claude=now - 7200, codex=now - 7200)
    # One background pass ago is current; the last scan it replaced is not.
    token_history_index.note_checked({"codex": now - 900, "claude": now - 8000})
    assert index._reading_stale("claude") and not index._reading_stale("codex")


def test_only_a_finished_scan_counts_as_settled():
    def scan(provider, days):
        if provider == "codex":
            raise RuntimeError("synthetic")
        return []

    service = UsageHistoryService(scan, clock=lambda: 50.0)
    service.document("claude", "30d", budget=5)
    with pytest.raises(UsageHistoryScanError):
        service.document("codex", "30d", budget=5)
    assert service.settled() == {"claude": 50.0}


def test_a_first_read_that_failed_halfway_is_picked_up_again():
    passes = iter([ScanPass([], 3), RuntimeError("synthetic"), ScanPass([], 0)])

    def scan(provider, days):
        outcome = next(passes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    service = UsageHistoryService(scan, clock=lambda: 50.0, pass_pause=0)

    def finish():
        while (entry := service._entries["claude", 30]).inflight is not None:
            assert entry.inflight.wait(5)

    service.warm(("claude",), force=True)
    finish()
    assert service.unfinished() == ("claude",)
    assert service.settled() == {}
    assert service.warm(service.unfinished(), force=True) == {"claude"}
    finish()
    assert service.unfinished() == ()
    assert service.settled() == {"claude": 50.0}
