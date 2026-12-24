"""The log-only check of each live row against the agent's own record."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from jrbar import row_check
from jrbar.models import AgentMode, AgentStatus
from jrbar.process_registry import ClaudeSessionActivity
from jrbar.row_check import RowChecker

NOW = 1_796_600_000.0
MINUTE = 60.0


def stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def row(session: str = "s1", *, worker: str | None = None, provider: str = "claude", mode=AgentMode.WORKING,
        event: str = "PostToolUse", quiet: float = 10 * MINUTE, **fields) -> AgentStatus:
    agent_id = f"{provider}:agent:{worker}" if worker else f"{provider}:session:{session}"
    return AgentStatus(provider=provider, agent_id=agent_id, display_name="Secret title", mode=mode,
                       updated_at=datetime.fromtimestamp(NOW - quiet, timezone.utc), event_name=event,
                       session_id=session, cwd="/secret/folder", **fields)


def said(role: str, at: float, *, stop: str | None = None, block: dict | None = None, text: str = "secret words", **extra):
    content = [block] if block else [{"type": "text", "text": text}]
    return {"type": role, "timestamp": stamp(at), "message": {"role": role, "stop_reason": stop, "content": content}, **extra}


ENDED = said("assistant", NOW - 9 * MINUTE, stop="end_turn")
TOOL_OPEN = said("assistant", NOW - 9 * MINUTE, stop="tool_use", block={"type": "tool_use", "id": "t1"})
TOOL_DONE = said("user", NOW - 9 * MINUTE, block={"type": "tool_result", "tool_use_id": "t1"})
STOPPED = said("user", NOW - 9 * MINUTE, text="[Request interrupted by user]")


class Lane:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.activity: dict[str, ClaudeSessionActivity] = {}
        self.checker = RowChecker(root / "state" / "row-checks.log", lambda: (root / "claude",),
                                  lambda: (root / "codex",), claude_activity=lambda: self.activity)
        self.now = NOW

    def transcript(self, *entries, session="s1", worker=None) -> Path:
        leaf = f"{session}/subagents/agent-{worker}.jsonl" if worker else f"{session}.jsonl"
        path = self.root / "claude" / "-secret-folder" / leaf
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
        return path

    def look(self, *rows, times: int = 2, t3=None) -> list[dict]:
        for _ in range(times):
            self.checker.run(rows, t3=t3 or {}, now=self.now)
            self.now += MINUTE
        return self.lines()

    def lines(self) -> list[dict]:
        path = self.checker.log_path
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def lane(tmp_path):
    return Lane(tmp_path)


def test_a_sub_agent_whose_stop_never_came_would_finish(lane):
    lane.transcript(TOOL_DONE, ENDED, {"type": "cost-state"}, worker="w1")
    ghost = row(worker="w1")
    assert lane.look(ghost, times=1) == [], "one look is not enough"
    (line,) = lane.look(ghost, times=4)
    assert (line["would"], line["why"], line["shows"], line["kind"]) == (
        "finished", ["transcript_turn_ended"], "working", "sub-agent")


@pytest.mark.parametrize("entries", [
    (ENDED, TOOL_OPEN), (TOOL_OPEN, TOOL_DONE), (said("assistant", NOW - 9 * MINUTE),), (),
    (said("assistant", NOW - 30 * MINUTE, stop="end_turn"),),
], ids=["tool-open", "thinking", "half-written", "empty", "older-than-the-row"])
def test_a_working_agent_is_never_called_finished(lane, entries):
    lane.transcript(*entries, worker="w1")
    assert lane.look(row(worker="w1"), times=5) == []


def test_a_stopped_turn_is_told_apart_from_a_finished_one(lane):
    lane.transcript(TOOL_OPEN, STOPPED, worker="w1")
    assert lane.look(row(worker="w1"))[0]["would"] == "interrupted"


@pytest.mark.parametrize(("status", "logged"), [("busy", 0), ("idle", 1)])
def test_two_records_that_disagree_change_nothing(lane, status, logged):
    lane.transcript(ENDED)
    lane.activity["s1"] = ClaudeSessionActivity(status, NOW - 9 * MINUTE)
    assert len(lane.look(row())) == logged


def test_a_background_job_is_not_a_finished_turn(lane):
    lane.transcript(ENDED)
    assert lane.look(row(mode=AgentMode.LONG_TASK_PROGRESS, event="Stop"), times=4) == []


def test_an_ask_is_only_ever_quieted(lane):
    ask = row(mode=AgentMode.WAITING_FOR_INPUT, event="PermissionRequest")
    assert ask.is_hard_ask
    lane.transcript(TOOL_OPEN)
    assert lane.look(ask) == [], "the call it asks about is still open"
    lane.transcript(TOOL_OPEN, TOOL_DONE, ENDED)
    assert {line["would"] for line in lane.look(ask)} == {"quiet_ask"}


def codex(lane, owner: str, *events) -> None:
    made = datetime.fromtimestamp(int(owner[:8] + owner[9:13], 16) / 1000)
    path = lane.root / "codex" / made.strftime("%Y/%m/%d") / f"rollout-x-{owner}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(
        {"timestamp": stamp(at), "type": kind, "payload": {"type": name}}) + "\n" for at, kind, name in events))


@pytest.mark.parametrize(("last", "would"), [
    ("task_complete", "finished"), ("turn_aborted", "interrupted"), ("task_started", None), ("token_count", None),
])
def test_codex_says_so_in_its_session_file(lane, last, would):
    made = int((NOW - 3600) * 1000)
    owner = f"{made:012x}"[:8] + "-" + f"{made:012x}"[8:] + "-7000-8000-000000000001"
    codex(lane, owner, (NOW - 9.5 * MINUTE, "response_item", "message"), (NOW - 9 * MINUTE, "event_msg", last))
    assert [line["would"] for line in lane.look(row(owner, provider="codex"))] == ([would] if would else [])


def test_a_row_ended_by_silence_is_settled_by_the_record(lane):
    lane.transcript(ENDED, worker="w1")
    lane.transcript(TOOL_DONE, worker="w2")
    silent = [row(worker=name, mode=AgentMode.ENDED_UNCONFIRMED) for name in ("w1", "w2")]
    assert {line["would"] for line in lane.look(*silent)} == {"finished", "working"}


def test_t3s_reading_counts(lane):
    t3 = {"codex:session:s1": row(provider="codex", mode=AgentMode.COMPLETED, event="T3", quiet=9 * MINUTE,
                                  t3_thread_id="thread")}
    (line,) = lane.look(row(provider="codex"), t3=t3)
    assert line["why"] == ["t3_completed"]


def test_a_claim_is_graded_by_what_the_row_did_next(lane):
    lane.transcript(ENDED, worker="w1")
    lane.look(row(worker="w1"))
    assert lane.look(row(worker="w1", quiet=8 * MINUTE), times=1)[-1]["later"] == "working"
    lane.transcript(ENDED, worker="w2")
    lane.look(row(worker="w2"))
    assert lane.look(times=1)[-1]["later"] == "left"
    assert lane.checker.report()["would"] == {"finished": 2}
    assert lane.checker.report()["later"] == {"working": 1, "left": 1}


def test_the_log_names_nobody_and_stays_small(lane, monkeypatch):
    lane.transcript(ENDED, worker="w1")
    lane.look(row(worker="w1"))
    text = lane.checker.log_path.read_text()
    for private in ("ecret", "s1", "w1", "/", "claude:"):
        assert private not in text
    monkeypatch.setattr(row_check, "MAX_LOG_BYTES", 2000)
    for _ in range(60):
        lane.checker._write({"at": 1, "would": "finished"})
    assert lane.checker.log_path.stat().st_size <= 2000
    assert all(line["would"] for line in lane.lines())


def test_an_unchanged_file_is_read_once_and_a_big_one_only_at_its_end(lane, monkeypatch):
    path = lane.transcript(*[TOOL_DONE] * 2000, ENDED, worker="w1")
    assert path.stat().st_size > 3 * row_check.TAIL_BYTES
    reads, real = [], row_check._tail
    monkeypatch.setattr(row_check, "_tail", lambda found: reads.append(sum(map(len, lines := real(found)))) or lines)
    lane.look(row(worker="w1"), times=10)
    assert len(reads) == 1 and reads[0] <= row_check.TAIL_BYTES
    with path.open("a") as stream:
        stream.write(json.dumps(TOOL_DONE) + "\n")
    lane.look(row(worker="w1"), times=3)
    assert len(reads) == 2


def test_each_row_is_looked_at_once_a_minute_and_a_pass_is_bounded(lane):
    rows = [row(f"n{index}") for index in range(100)]
    for second in range(0, 60, 5):
        lane.checker.run(rows, t3={}, now=NOW + second)
    assert lane.checker.checked == 2 * row_check.MAX_ROWS_PER_PASS
    lane.checker.run([row("fresh", quiet=-50)], t3={}, now=NOW + 60)
    assert lane.checker.checked == 2 * row_check.MAX_ROWS_PER_PASS, "a moving row is left alone"


def test_a_missing_file_is_not_searched_for_on_every_pass(lane, monkeypatch):
    searches = []
    monkeypatch.setattr(RowChecker, "_find", lambda _self, found: searches.append(found.agent_id))
    rows = [row(f"n{index}") for index in range(10)]
    lane.look(*rows, times=1)
    assert len(searches) == row_check.MAX_SEARCHES_PER_PASS
    lane.look(*rows, times=30)
    assert sorted(searches) == sorted(status.agent_id for status in rows)


def test_a_file_that_disappears_is_not_an_error(lane):
    path = lane.transcript(ENDED, worker="w1")
    lane.look(row(worker="w1"), times=1)
    os.unlink(path)
    assert lane.look(row(worker="w1"), times=3) == []


def test_the_daemon_logs_and_changes_no_row(tmp_path):
    from types import SimpleNamespace

    from jrbar import core_runtime
    from jrbar.doctor import render_row_checks
    from tests.hook_sequence import HookSequence

    with HookSequence(tmp_path) as run:
        run.event("claude", "UserPromptSubmit", prompt="go")
        run.event("claude", "SubagentStart", agent_id="w1")
        started = run.wall
        run.tick(5 * MINUTE)
        run.monitor.note_live_sessions([("claude", "s1")])  # only the parent's process is there
        lane = Lane(tmp_path)
        lane.transcript(said("assistant", started + 20, stop="end_turn"), worker="w1")
        controller = SimpleNamespace(
            monitor=run.monitor, last_snapshot=run.monitor.snapshot(), _core_row_checker=lane.checker)
        check = core_runtime.build_headless_controller_class()._core_check_rows
        before, revision = run.monitor.snapshot().statuses, run.monitor.revision
        assert any(status.is_subagent and status.mode is AgentMode.WORKING for status in before)
        with pytest.MonkeyPatch.context() as patch:
            for step in range(3):
                patch.setattr(core_runtime.time, "time", lambda at=run.wall + step * MINUTE: at)
                getattr(check, "callable", check)(controller)
        (line,) = lane.lines()
        assert (line["kind"], line["would"]) == ("sub-agent", "finished")
        assert run.monitor.snapshot().statuses == before and run.monitor.revision == revision
        text = render_row_checks(lane.checker.report())
        assert "would change: finished=1" in text and "later: none" in text
