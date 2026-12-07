"""An unanswered ask stays an ask on every surface until it is settled.

The reproduction the upstream review found: a question the agent was blocked
on read "Ask" at 59 minutes and idle at 61, although ``operator_state`` promised
a waiting ask never expires into invisibility. Four modules (the reducer's live
grace, the collector's presence horizon and stale window, the mailbox section
and the accessibility counts) each carried that one hour; the 24-hour work
retention then deleted the session outright. Here the whole chain runs with an
injected clock -- no test waits for anything -- and the ask is read at 59
minutes, 61 minutes, 6 hours, 3 days and 8 days.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from jrbar.attention import LifecycleMode, project_attention, regate_actionable_attention
from jrbar.collector import AgentMonitor, LiveAgentMonitor
from jrbar.hook import process_hook_payload
from jrbar.mailbox import MailboxSectionKind, project_canonical_mailbox
from jrbar.operator_accessibility import _present_primary_works
from jrbar.operator_state import BootIdentifier, ClockSample, RequestPhase, TransitionKind
from jrbar.settings import AgentMonitorSettings

START = datetime(2026, 9, 30, 12, 0, 0, tzinfo=timezone.utc)
SESSION = "11111111-1111-4111-8111-111111111111"
NEIGHBOUR = "22222222-2222-4222-8222-222222222222"
MINUTE = 60.0
HOUR = 3_600.0
DAY = 86_400.0
AGES = [
    pytest.param(59 * MINUTE, id="59-minutes"),
    pytest.param(61 * MINUTE, id="61-minutes"),
    pytest.param(6 * HOUR, id="6-hours"),
    pytest.param(3 * DAY, id="3-days"),
    pytest.param(8 * DAY, id="8-days"),
]


class _Session:
    """One agent session driven through the real hook pipeline on a fake clock."""

    def __init__(self, tmp_path: Path, provider: str = "claude") -> None:
        self.provider = provider
        self.log = tmp_path / f"{provider}.jsonl"
        self.offset = 0.0
        self.monitor = LiveAgentMonitor(clock_sampler=self._clock)

    def _clock(self) -> ClockSample:
        return ClockSample(
            START.timestamp() + self.offset, 100.0 + self.offset, BootIdentifier("boot:ask-visible")
        )

    def at(self, seconds: float) -> None:
        self.offset = seconds

    def send(self, event: str, *, session: str = SESSION, **fields: object) -> None:
        payload = {"hook_event_name": event, "session_id": session, "cwd": "/tmp/project", **fields}
        stamp = (START + timedelta(seconds=self.offset)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        process_hook_payload(
            self.provider,
            self.log,
            json.dumps(payload),
            logged_at=stamp,
            refresh_hint_handler=lambda hint: self.monitor.reconcile_refresh_hint(hint, log_path=self.log),
        )

    def ask(self, command: str = "rm -rf build") -> None:
        self.send("PermissionRequest", tool_name="Bash", tool_input={"command": command})

    def neighbour_speaks(self) -> None:
        # Another session talking is what makes the daemon reduce again in
        # real life; without it nothing would re-evaluate the old ask.
        self.send("UserPromptSubmit", session=NEIGHBOUR, prompt="hello")

    def snapshot(self):
        return self.monitor.snapshot()

    def asks(self) -> list:
        snapshot = self.snapshot()
        live = frozenset(
            request.key
            for request in snapshot.operator_state.requests
            if request.phase in {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED}
        )
        projection = regate_actionable_attention(
            project_attention(snapshot, AgentMonitorSettings()), live
        )
        return [row for row in projection.actionable_attention if row.agent_id.endswith(SESSION)]


def _asking_session(tmp_path: Path, *, call_id: str | None = None) -> _Session:
    session = _Session(tmp_path)
    session.at(1.0)
    session.send("SessionStart")
    session.at(2.0)
    session.send("UserPromptSubmit", prompt="build it")
    session.at(3.0)
    session.send("PermissionRequest", tool_name="Bash", tool_input={"command": "rm -rf build"}, tool_use_id=call_id)
    return session


@pytest.mark.parametrize("age", AGES)
def test_the_ask_is_still_an_ask_for_the_strip_the_panel_the_mailbox_and_the_icon(
    age: float, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _asking_session(tmp_path)
    session.at(3.0 + age)
    session.neighbour_speaks()
    # The mailbox ages rows against "now" from the reducer's own clock helper,
    # which reads the real wall clock; pin it to this test's clock.
    monkeypatch.setattr(
        "jrbar.mailbox.projection_now_epoch", lambda state: START.timestamp() + session.offset
    )

    snapshot = session.snapshot()
    (status,) = [s for s in snapshot.statuses if s.agent_id.endswith(SESSION)]
    assert status.is_hard_ask and not status.stale
    assert not any(s.agent_id.endswith(SESSION) for s in snapshot.stale_statuses)

    # The strip, the Screen Bar, the deck and the panel read this projection.
    (row,) = session.asks()
    assert row.actionable and row.lifecycle_mode is LifecycleMode.WAITING

    # The request is live in canonical state, not held.
    (request,) = snapshot.operator_state.requests
    assert request.phase is RequestPhase.LIVE_UNACKNOWLEDGED

    # The mailbox keeps it under Needs You, and the menu-bar counts keep the
    # session as present, however long it has been quiet.
    mailbox = project_canonical_mailbox(snapshot.operator_state)
    assert mailbox.needs_you_count == 1
    needs_you = next(s for s in mailbox.sections if s.kind is MailboxSectionKind.NEEDS_YOU)
    assert len(needs_you.rows) == 1
    present = _present_primary_works(snapshot.operator_state)
    assert any(work.key == request.key.work_key for work in present)


def test_the_neighbour_does_not_borrow_the_ask(tmp_path: Path) -> None:
    session = _asking_session(tmp_path)
    session.at(3.0 + 8 * DAY)
    session.neighbour_speaks()
    snapshot = session.snapshot()
    neighbour = [s for s in snapshot.statuses if s.agent_id.endswith(NEIGHBOUR)]
    assert neighbour and not any(s.is_hard_ask for s in neighbour)


@pytest.mark.parametrize("age", [61 * MINUTE, 6 * HOUR, 3 * DAY, 8 * DAY])
def test_the_agent_settling_the_ask_itself_ends_it_however_old(age: float, tmp_path: Path) -> None:
    # The tool ran (PostToolUse): the person answered in the terminal.
    session = _asking_session(tmp_path, call_id="ask-tool")
    session.at(3.0 + age)
    session.send(
        "PostToolUse",
        tool_use_id="ask-tool",
        tool_name="Bash",
        tool_input={"command": "rm -rf build"},
        tool_response={},
    )
    assert session.asks() == []
    snapshot = session.snapshot()
    assert [r.phase for r in snapshot.operator_state.requests] == [RequestPhase.RESOLVED]


@pytest.mark.parametrize("age", [61 * MINUTE, 3 * DAY])
def test_a_new_prompt_closes_the_open_ask__the_ghost_ask_rule_still_holds(
    age: float, tmp_path: Path
) -> None:
    session = _asking_session(tmp_path)
    session.at(3.0 + age)
    session.send("UserPromptSubmit", prompt="no, run the tests instead")
    assert session.asks() == []


@pytest.mark.parametrize("event", ["Stop", "SessionEnd"])
@pytest.mark.parametrize("age", [61 * MINUTE, 3 * DAY])
def test_the_turn_or_the_session_ending_closes_the_ask(event: str, age: float, tmp_path: Path) -> None:
    session = _asking_session(tmp_path)
    session.at(3.0 + age)
    session.send(event)
    assert session.asks() == []
    assert all(
        request.phase is RequestPhase.RESOLVED for request in session.snapshot().operator_state.requests
    )


def test_a_decide_lane_hold_that_lapses_leaves_the_ask_and_the_agent_continuing_closes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The lane holds the agent's hook for DECISION_HOLD_SECONDS (45 s). When
    # nobody answers, the hook lets go and the agent shows its own prompt: the
    # ask is still the person's to answer, hours later, until the agent moves.
    from jrbar.answer_decisions import DECISION_HOLD_SECONDS

    path = _transcript(tmp_path, monkeypatch, "claude")
    _transcript_tool(path, "claude", 2.9, calls=[("ask-tool", "rm -rf build")])
    session = _asking_session(tmp_path)
    session.at(3.0 + DECISION_HOLD_SECONDS + 1.0)
    assert len(session.asks()) == 1
    session.at(3.0 + 2 * HOUR)
    session.neighbour_speaks()
    assert len(session.asks()) == 1
    session.at(3.0 + 2 * HOUR + 5.0)
    _transcript_tool(path, "claude", session.offset, results=["ask-tool"])
    for record in _scan(session):
        session.monitor.ingest_record(record)
    assert session.asks() == []


def test_a_second_ask_in_the_same_turn_does_not_close_the_first_even_a_day_later(
    tmp_path: Path,
) -> None:
    session = _asking_session(tmp_path)
    session.at(10.0)
    session.ask("pwd")
    session.at(10.0 + DAY)
    session.neighbour_speaks()
    live = [
        request
        for request in session.snapshot().operator_state.requests
        if request.phase is RequestPhase.LIVE_UNACKNOWLEDGED
    ]
    assert len(live) == 2


def test_the_ask_outlives_the_day_old_work_retention(tmp_path: Path) -> None:
    # The catalog retires work whose newest event is a day old; a session
    # still waiting on the person is not history.
    session = _asking_session(tmp_path)
    session.at(3.0 + 2 * DAY)
    session.neighbour_speaks()
    (row,) = session.asks()
    assert row.actionable


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("ask_id", ["ask-tool", None])
def test_an_unrelated_result_and_subagent_tool_leave_an_ask_open(tmp_path, monkeypatch, provider, ask_id):
    session = _Session(tmp_path, provider)
    session.at(3.0)
    session.send("PermissionRequest", tool_name="Bash", tool_input={"command": "pwd"}, tool_use_id=ask_id)
    session.at(3.1)
    session.send("PreToolUse", tool_name="Read", tool_use_id="next-tool")
    session.send("PostToolUse", agent_id="worker", tool_name="Bash",
                 tool_input={"command": "pwd"}, tool_use_id="ask-tool")
    path = _transcript(tmp_path, monkeypatch, provider)
    _transcript_tool(path, provider, 3.042, results=["parallel-tool" if ask_id else "ask-tool"])
    for record in _scan(session):
        session.monitor.ingest_record(record)
    assert len(session.asks()) == 1


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_transcript_result_after_the_person_answers_closes_once(tmp_path, monkeypatch, provider):
    from concurrent.futures import ThreadPoolExecutor

    from jrbar.answer_decisions import DecisionBroker, DecisionResult, DecisionVerb, permission_facts

    session = _Session(tmp_path, provider)
    path = _transcript(tmp_path, monkeypatch, provider)
    _transcript_tool(path, provider, 2.9, calls=[("ask-tool", "pwd")])
    fields = {"tool_name": "Bash", "tool_input": {"command": "pwd"}}
    session.at(3.0)
    session.send("PermissionRequest", **fields)
    broker = DecisionBroker(watching=lambda *_: False)
    facts = permission_facts(provider, json.dumps({
        "hook_event_name": "PermissionRequest", "session_id": SESSION, **fields,
    }))
    assert facts is not None
    slot = broker.park(facts, wait_limit_seconds=50)
    assert slot is not None
    with ThreadPoolExecutor(max_workers=1) as executor:
        decision = executor.submit(broker.decide, provider, facts.request_id, DecisionVerb.DENY)
        assert slot.event.wait(timeout=2)
        assert broker.wait(slot) is not None
        broker.delivered(slot, True)
        assert decision.result(timeout=2) is DecisionResult.SENT
    session.at(3.1)
    _transcript_tool(path, provider, 3.042, results=["ask-tool"])
    (record,) = _scan(session)
    session.monitor.ingest_record(record)
    session.monitor.ingest_record(record)
    snapshot = session.snapshot()
    assert not any(status.is_hard_ask for status in snapshot.statuses)
    assert [status.mode.value for status in snapshot.statuses] == ["working"]
    assert sum(
        event.kind is TransitionKind.REQUEST_RESOLVED
        for event in snapshot.operator_events
    ) == 1


@pytest.mark.parametrize("provider", ["claude", "grok"])
def test_denial_hook_resolves_a_matching_call_and_keeps_work_active(tmp_path, provider):
    session = _Session(tmp_path, provider)
    fields = {"tool_name": "Bash", "tool_input": {"command": "pwd"}}
    session.at(3.0)
    if provider == "grok":
        session.send("Notification", notification_type="permission_prompt", toolUseId="ask-tool", **fields)
    else:
        session.send("PermissionRequest", tool_use_id="ask-tool", **fields)
    session.at(3.042)
    session.send("PermissionDenied", tool_use_id="parallel-tool", **fields)
    assert len(session.asks()) == 1
    session.at(3.1)
    session.send("PermissionDenied", tool_use_id="ask-tool", **fields)
    (status,) = session.snapshot().statuses
    assert not status.is_hard_ask
    assert status.mode.value == "working"


def test_targeted_result_reaches_production_replay_behind_the_scan_watermark(tmp_path, monkeypatch):
    from jrbar import _status_bar_production as production
    from jrbar.transcript_runtime import TranscriptFallbackBatch

    session = _Session(tmp_path)
    session.at(3.0)
    session.send("PermissionRequest", tool_use_id="ask-tool", tool_name="Bash",
                 tool_input={"command": "pwd"})
    path = _transcript(tmp_path, monkeypatch, "claude")
    _transcript_tool(path, "claude", 3.042, results=["parallel-tool", "ask-tool"])
    controller = production.JRStatusBarController()
    controller.settings = AgentMonitorSettings()
    controller.monitor = session.monitor
    scanner = controller.transcript_monitor = controller.build_transcript_monitor()
    assert not scanner.sources
    session.at(4.0)
    controller.transcript_watermark = START + timedelta(seconds=4)
    records = tuple(scanner.iter_records())
    assert [record.key.request_id.value for record in records] == ["tool:ask-tool"]
    controller.applyTranscriptFallbackBatch_(
        TranscriptFallbackBatch(1, id(scanner), scanner.input_signature(), records),
    )
    assert session.asks() == []


def _scan(session):
    return AgentMonitor(sources=(), transcript_requests_supplier=session.monitor.transcript_requests).iter_records()


def _transcript(tmp_path, monkeypatch, provider, *, worker=None):
    home = tmp_path / f"{provider}-custom"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR" if provider == "claude" else "CODEX_HOME", str(home))
    if provider == "claude":
        project = home / "projects" / "project"
        path = (project / SESSION / "subagents" / f"agent-{worker}.jsonl"
                if worker else project / f"{SESSION}.jsonl")
    else:
        path = home / "sessions" / f"rollout-2026-09-30T12-00-00-{worker or SESSION}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    if provider == "codex":
        path.write_text(json.dumps({"type": "session_meta", "payload": {"id": worker or SESSION}}) + "\n")
    return path


def _transcript_tool(path, provider, offset, *, calls=(), results=(), worker=None):
    stamp = (START + timedelta(seconds=offset)).isoformat()
    if provider == "claude":
        content = ([{"type": "tool_use", "id": call, "name": "Bash", "input": {"command": command}}
                    for call, command in calls] or
                   [{"type": "tool_result", "tool_use_id": call, "is_error": True} for call in results])
        row = {"type": "assistant" if calls else "user", "timestamp": stamp, "sessionId": SESSION,
               "message": {"content": content}}
        if worker:
            row.update(agentId=worker, isSidechain=True)
        rows = [row]
    else:
        rows = [{"type": "response_item", "timestamp": stamp, "payload": payload} for payload in (
            [{"type": "function_call", "name": "exec_command", "call_id": call,
              "arguments": json.dumps({"cmd": command})} for call, command in calls] +
            [{"type": "function_call_output", "call_id": call, "output": "Rejected"} for call in results]
        )]
    with path.open("a") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("parallel", [None, "spooled", "rewritten", "identical"])
def test_unkeyed_ask_waits_for_every_transcript_candidate(tmp_path, monkeypatch, provider, parallel):
    session = _Session(tmp_path, provider)
    path = _transcript(tmp_path, monkeypatch, provider)
    calls = [("first-tool", "pwd")]
    if parallel:
        calls.append(("second-tool", "cat example" if parallel == "rewritten" else "pwd"))
    _transcript_tool(path, provider, 2.8, calls=calls)
    fields = {"tool_name": "Bash", "tool_input": {"command": "pwd"}}
    session.at(2.9)
    session.send("PreToolUse", tool_use_id="first-tool", **fields)
    if parallel in {"rewritten", "identical"}:
        session.at(2.95)
        session.send("PreToolUse", tool_use_id="second-tool", tool_name="Bash",
                     tool_input={"command": calls[1][1]})
    session.at(3.0)
    ask_input = {"command": "rewritten" if not parallel else "pwd"}
    if provider == "codex" and not parallel:
        ask_input["description"] = "Approval reason"
    session.send("PermissionRequest", tool_name="Bash", tool_input=ask_input, transcript_path=str(path))
    (opened,) = session.snapshot().operator_state.requests
    assert opened.key.request_id.value.startswith("derived:")
    if parallel == "spooled":
        process_hook_payload(provider, session.log, json.dumps({
            "hook_event_name": "PreToolUse", "session_id": SESSION, "tool_use_id": "second-tool", **fields,
        }), logged_at=(START + timedelta(seconds=2.95)).isoformat(), refresh=False)
    session.at(3.1)
    session.send("PreToolUse", tool_name="Read", tool_use_id="next-tool")
    scanner = AgentMonitor(sources=(), transcript_requests_supplier=session.monitor.transcript_requests)
    _transcript_tool(path, provider, 3.042, results=["first-tool"])
    if parallel:
        session.at(3.11)
        session.send("PostToolUse", tool_use_id="first-tool", **fields)
    for record in scanner.iter_records():
        session.monitor.ingest_record(record)
    if parallel:
        assert len(session.asks()) == 1
        _transcript_tool(path, provider, 3.12, results=["second-tool"])
        session.at(3.2)
        for record in scanner.iter_records():
            session.monitor.ingest_record(record)
    assert session.asks() == []
    (resolved,) = session.snapshot().operator_state.requests
    assert resolved.key == opened.key and resolved.phase is RequestPhase.RESOLVED


def test_only_a_workers_own_transcript_settles_its_ask(tmp_path, monkeypatch):
    session = _Session(tmp_path)
    parent = _transcript(tmp_path, monkeypatch, "claude")
    child = _transcript(tmp_path, monkeypatch, "claude", worker="worker")
    _transcript_tool(parent, "claude", 2.8, calls=[("parent-call", "pwd")])
    _transcript_tool(child, "claude", 2.8, calls=[("worker-call", "pwd")], worker="worker")
    session.at(3.0)
    session.send("PermissionRequest", tool_name="Bash", tool_input={"command": "pwd"}, transcript_path=str(parent))
    session.at(3.01)
    session.send("PermissionRequest", agent_id="worker", tool_name="Bash", tool_input={"command": "pwd"},
                 transcript_path=str(parent))
    _transcript_tool(child, "claude", 3.042, results=["worker-call"], worker="worker")
    session.at(3.1)
    scanner = AgentMonitor(sources=(), transcript_requests_supplier=session.monitor.transcript_requests)
    for record in scanner.iter_records():
        session.monitor.ingest_record(record)
    assert {r.key.work_key.work_id.value: r.phase for r in session.snapshot().operator_state.requests} == {
        SESSION: RequestPhase.LIVE_UNACKNOWLEDGED, "worker": RequestPhase.RESOLVED,
    }


def test_a_second_identical_ask_in_the_same_second_extends_the_candidate_set(tmp_path, monkeypatch):
    session = _Session(tmp_path)
    path = _transcript(tmp_path, monkeypatch, "claude")
    for when, call in ((3.0, "first-tool"), (3.02, "second-tool")):
        _transcript_tool(path, "claude", when - 0.01, calls=[(call, "pwd")])
        session.at(when)
        session.ask("pwd")
    _transcript_tool(path, "claude", 3.042, results=["first-tool"])
    session.at(3.1)
    for record in _scan(session):
        session.monitor.ingest_record(record)
    assert len(session.asks()) == 1


def test_permission_transcript_hint_selects_only_a_file_inside_the_provider_home(tmp_path, monkeypatch):
    first = _transcript(tmp_path, monkeypatch, "claude")
    second = first.parent.parent / "other-project" / first.name
    second.parent.mkdir()
    outside = tmp_path / first.name
    for path in (first, second, outside):
        _transcript_tool(path, "claude", 2.8, calls=[("ask-tool", "pwd")])
    for path in (second, outside):
        _transcript_tool(path, "claude", 3.042, results=["ask-tool"])
    link = first.parent.parent / "linked-project" / first.name
    link.parent.mkdir()
    link.symlink_to(outside)
    for index, path in enumerate((first, link, second)):
        test_dir = tmp_path / str(index)
        test_dir.mkdir()
        session = _Session(test_dir)
        session.at(3.0)
        session.send("PermissionRequest", tool_name="Bash", tool_input={"command": "pwd"}, transcript_path=str(path))
        session.at(3.1)
        for result in _scan(session):
            session.monitor.ingest_record(result)
        assert len(session.asks()) == (0 if path == second else 1)
