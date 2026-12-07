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
from jrbar.collector import LiveAgentMonitor, iter_claude_transcript_file, iter_codex_transcript_file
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


def _asking_session(tmp_path: Path) -> _Session:
    session = _Session(tmp_path)
    session.at(1.0)
    session.send("SessionStart")
    session.at(2.0)
    session.send("UserPromptSubmit", prompt="build it")
    session.at(3.0)
    session.ask()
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
    session = _asking_session(tmp_path)
    session.at(3.0 + age)
    session.send(
        "PostToolUse",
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
    tmp_path: Path,
) -> None:
    # The lane holds the agent's hook for DECISION_HOLD_SECONDS (45 s). When
    # nobody answers, the hook lets go and the agent shows its own prompt: the
    # ask is still the person's to answer, hours later, until the agent moves.
    from jrbar.answer_decisions import DECISION_HOLD_SECONDS

    session = _asking_session(tmp_path)
    session.at(3.0 + DECISION_HOLD_SECONDS + 1.0)
    assert len(session.asks()) == 1
    session.at(3.0 + 2 * HOUR)
    session.neighbour_speaks()
    assert len(session.asks()) == 1
    session.at(3.0 + 2 * HOUR + 5.0)
    session.send(
        "PostToolUse",
        tool_name="Bash",
        tool_input={"command": "rm -rf build"},
        tool_response={},
    )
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


def _permission_result_records(session: _Session, *call_ids: str, offset: float = 3.042):
    path = session.log.parent / f"transcript-{SESSION}.jsonl"
    at = (START + timedelta(seconds=offset)).isoformat()
    if session.provider == "claude":
        rows = [{
            "type": "user",
            "timestamp": at,
            "sourceToolAssistantUUID": "assistant-message",
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call_id, "is_error": True,
                 "content": "Tool use rejected by policy."}
                for call_id in call_ids
            ]},
        }]
        parser = iter_claude_transcript_file
    else:
        rows = [
            {"type": "response_item", "timestamp": at, "payload": {
                "type": "function_call_output", "call_id": call_id,
                "output": "Tool use rejected by policy.",
            }}
            for call_id in call_ids
        ]
        parser = iter_codex_transcript_file
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return parser(path)


@pytest.mark.parametrize("provider", ["claude", "codex", "opencode", "grok"])
def test_a_provider_rejection_resolves_only_its_ask(tmp_path: Path, provider: str) -> None:
    session = _Session(tmp_path, provider)
    session.at(3.0)
    if provider in {"claude", "codex"}:
        ask = {"tool_use_id": "ask-tool"}
    else:
        ask = {"request_id": "ask-tool"}
    session.send(
        "Notification" if provider == "grok" else "PermissionRequest",
        notification_type="permission_prompt",
        tool_name="Bash", tool_input={"command": "pwd"}, **ask,
    )
    assert len(session.asks()) == 1
    session.at(3.042)
    if provider == "opencode":
        session.send("PostToolUse", request_id="ask-tool")
    elif provider == "grok":
        session.send("PermissionDenied", request_id="ask-tool")
    session.at(3.1)
    session.send("PreToolUse", tool_name="Read", tool_use_id="next-tool")
    if provider in {"claude", "codex"}:
        # The next hook can reach the daemon before the transcript scan.
        for record in _permission_result_records(session, "parallel-tool", "ask-tool"):
            session.monitor.ingest_record(record)
    assert session.asks() == []
    assert [r.phase for r in session.snapshot().operator_state.requests] == [RequestPhase.RESOLVED]


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("ask_id", ["ask-tool", None])
def test_an_unrelated_result_and_subagent_tool_leave_an_ask_open(tmp_path, provider, ask_id):
    session = _Session(tmp_path, provider)
    session.at(3.0)
    session.send("PermissionRequest", tool_name="Bash", tool_input={"command": "pwd"}, tool_use_id=ask_id)
    session.at(3.1)
    session.send("PreToolUse", tool_name="Read", tool_use_id="next-tool")
    session.send("PostToolUse", agent_id="worker", tool_name="Bash",
                 tool_input={"command": "pwd"}, tool_use_id="ask-tool")
    for record in _permission_result_records(session, "parallel-tool" if ask_id else "ask-tool"):
        session.monitor.ingest_record(record)
    assert len(session.asks()) == 1


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_transcript_result_after_the_person_answers_closes_once(tmp_path, short_tmp_path, monkeypatch, provider):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from jrbar.answer_decisions import (
        DecisionBroker,
        DecisionResult,
        DecisionVerb,
        ask_preview_for_request,
        parked_decision_for_request,
    )
    from jrbar.hook_ingress import AppOwnedHookIngressProcessor, HookIngressService
    from jrbar.hook_ingress_protocol import (
        HOOK_DECISION_WAIT_MS,
        HookIngressDisposition,
        HookIngressRequest,
        submit_hook_ingress_for_decision,
    )

    session = _Session(tmp_path, provider)
    fields = {"tool_name": "Bash", "tool_input": {"command": "pwd"}}
    session.at(2.9)
    session.send("PreToolUse", tool_use_id="ask-tool", **fields)
    session.at(3.0)
    monkeypatch.setattr("jrbar.hook.hook_logged_at", lambda: (START + timedelta(seconds=session.offset)).isoformat())
    broker = DecisionBroker(watching=lambda *_: False)
    ready = Event()

    def refresh(hint):
        session.monitor.reconcile_refresh_hint(hint, log_path=session.log)
        ready.set()

    socket_path = short_tmp_path / "ingress.sock"
    service = HookIngressService(
        process=AppOwnedHookIngressProcessor(refresh), socket_path=socket_path,
        rejection_path=tmp_path / "rejected.jsonl", decision_broker=broker,
    )
    payload = json.dumps({
        "hook_event_name": "PermissionRequest", "session_id": SESSION, **fields,
    })
    request = HookIngressRequest(provider, str(session.log), payload, decide_ms=HOOK_DECISION_WAIT_MS)
    service.start()
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            reply = executor.submit(submit_hook_ingress_for_decision, request, socket_path=socket_path)
            try:
                assert ready.wait(timeout=5)
                (ask,) = session.snapshot().operator_state.requests
                assert ask.key.request_id.value == "tool:ask-tool"
                assert parked_decision_for_request(ask, broker) is not None
                assert ask_preview_for_request(ask)[0] == "pwd"
                assert broker.decide(provider, "tool:ask-tool", DecisionVerb.DENY) is DecisionResult.SENT
                disposition, verdict = reply.result(timeout=5)
                assert disposition is HookIngressDisposition.ACCEPTED and verdict
            finally:
                broker.release_all()
    finally:
        assert service.close(timeout_seconds=2)
    session.at(3.1)
    (record,) = _permission_result_records(session, "ask-tool")
    session.monitor.ingest_record(record)
    session.monitor.ingest_record(record)
    snapshot = session.snapshot()
    assert not any(status.is_hard_ask for status in snapshot.statuses)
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


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_targeted_result_reaches_production_replay_behind_the_scan_watermark(tmp_path, monkeypatch, provider):
    from jrbar import _status_bar_production as production
    from jrbar.transcript_runtime import TranscriptFallbackBatch

    session = _Session(tmp_path, provider)
    session.at(2.9)
    session.send("PreToolUse", tool_use_id="ask-tool", tool_name="Bash", tool_input={"command": "pwd"})
    session.at(3.0)
    session.ask("pwd")
    assert len(session.asks()) == 1
    tuple(_permission_result_records(session, "parallel-tool", "ask-tool"))
    path = tmp_path / f"transcript-{SESSION}.jsonl"
    monkeypatch.setattr("jrbar.session_timeline.find_transcript", lambda provider, sid: path)
    controller = production.JRStatusBarController()
    controller.settings = AgentMonitorSettings()
    controller.monitor = session.monitor
    scanner = controller.transcript_monitor = controller.build_transcript_monitor()
    assert not scanner.sources
    session.at(3.1)
    session.send("PreToolUse", tool_use_id="next-tool", tool_name="Read", tool_input={"path": "example"})
    session.at(4.0)
    controller.transcript_watermark = START + timedelta(seconds=4)
    records = tuple(scanner.iter_records())
    assert [record.raw["tool_use_id"] for record in records] == ["ask-tool"]
    controller.applyTranscriptFallbackBatch_(
        TranscriptFallbackBatch(1, id(scanner), scanner.input_signature(), records),
    )
    assert session.asks() == []


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_identical_parallel_calls_leave_an_unkeyed_ask_open(tmp_path, provider):
    session = _Session(tmp_path, provider)
    for offset, call_id in ((2.8, "first-tool"), (2.9, "second-tool")):
        session.at(offset)
        session.send("PreToolUse", tool_use_id=call_id, tool_name="Bash", tool_input={"command": "pwd"})
    session.at(3.0)
    session.ask("pwd")
    (request,) = session.snapshot().operator_state.requests
    assert request.key.request_id.value.startswith("derived:")
    session.at(3.1)
    for record in _permission_result_records(session, "first-tool", "second-tool"):
        session.monitor.ingest_record(record)
    assert len(session.asks()) == 1


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_call_already_resolved_in_the_transcript_is_not_a_candidate(tmp_path, monkeypatch, provider):
    session = _Session(tmp_path, provider)
    for offset, call_id in ((2.7, "finished-tool"), (2.9, "ask-tool")):
        session.at(offset)
        session.send("PreToolUse", tool_use_id=call_id, tool_name="Bash", tool_input={"command": "pwd"})
    tuple(_permission_result_records(session, "finished-tool", offset=2.8))
    path = tmp_path / f"transcript-{SESSION}.jsonl"
    monkeypatch.setattr("jrbar.session_timeline.find_transcript", lambda *_args: path)
    session.at(3.0)
    session.ask("pwd")
    (request,) = session.snapshot().operator_state.requests
    assert request.key.request_id.value == "tool:ask-tool"


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_binding_uses_only_unresolved_calls_in_the_same_session_and_agent(tmp_path, provider):
    session = _Session(tmp_path, provider)
    fields = {"tool_name": "Bash", "tool_input": {"command": "pwd"}}
    session.at(2.1)
    session.send("PreToolUse", tool_use_id="finished-tool", **fields)
    session.at(2.2)
    session.send("PostToolUse", tool_use_id="finished-tool")
    session.at(2.3)
    session.send("PreToolUse", tool_use_id="parent-tool", **fields)
    session.at(2.4)
    session.send("PreToolUse", agent_id="worker", tool_use_id="worker-tool", **fields)
    session.at(2.5)
    session.send("PreToolUse", session=NEIGHBOUR, agent_id="worker", tool_use_id="other-tool", **fields)
    session.at(2.6)
    session.send("PreToolUse", agent_id="worker", tool_use_id="different-tool", tool_name="Bash",
                 tool_input={"command": "pwd", "description": "Different input"})
    session.at(3.0)
    session.send("PermissionRequest", agent_id="worker", **fields)
    session.at(3.01)
    session.ask("pwd")
    assert {request.key.work_key.work_id.value: request.key.request_id.value
            for request in session.snapshot().operator_state.requests} == {
        SESSION: "tool:parent-tool", "worker": "tool:worker-tool",
    }
    session.at(3.1)
    session.send("PostToolUse", agent_id="worker", tool_use_id="worker-tool")
    live = [r.key.request_id.value for r in session.snapshot().operator_state.requests
            if r.phase is RequestPhase.LIVE_UNACKNOWLEDGED]
    assert live == ["tool:parent-tool"]


@pytest.mark.parametrize("terminal", ["PostToolUseFailure", "PermissionDenied"])
def test_a_matching_claude_terminal_hook_closes_the_bound_ask(tmp_path, terminal):
    session = _Session(tmp_path)
    session.at(2.9)
    session.send("PreToolUse", tool_use_id="ask-tool", tool_name="Bash", tool_input={"command": "pwd"})
    session.at(3.0)
    session.ask("pwd")
    session.at(3.042)
    session.send(terminal, tool_use_id="ask-tool")
    assert session.asks() == []


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_binding_survives_a_restart_and_spooled_retry(tmp_path, monkeypatch, provider):
    from jrbar.hook_ingress import AppOwnedHookIngressProcessor
    from jrbar.hook_pending import drain_pending_hooks, spool_pending_hook

    session = _Session(tmp_path, provider)
    checkpoint = tmp_path / "latest.json"
    session.at(2.9)
    session.send("PreToolUse", tool_use_id="ask-tool", tool_name="Bash", tool_input={"command": "pwd"})
    session.monitor = LiveAgentMonitor(clock_sampler=session._clock, latest_state_path=checkpoint)
    processor = AppOwnedHookIngressProcessor(
        lambda hint: session.monitor.reconcile_refresh_hint(hint, log_path=session.log),
    )
    payload = json.dumps({"hook_event_name": "PermissionRequest", "session_id": SESSION,
                          "tool_name": "Bash", "tool_input": {"command": "pwd"}})
    queued_at = START.timestamp() + 3.0
    session.at(3.02)
    monkeypatch.setattr("jrbar.hook_ingress.time.time", lambda: session._clock().wall_epoch)
    for _ in range(2):
        assert spool_pending_hook(provider, payload, state_dir=tmp_path, now=lambda: queued_at)
        assert drain_pending_hooks(processor, state_dir=tmp_path, log_path_for=lambda _: str(session.log)) == 1
        assert [r.key.request_id.value for r in session.snapshot().operator_state.requests] == ["tool:ask-tool"]
        session.monitor.write_latest_state()
        session.monitor = LiveAgentMonitor(clock_sampler=session._clock, latest_state_path=checkpoint)
    rows = [json.loads(line) for line in session.log.read_text().splitlines()]
    assert [row["provider_request_id"] for row in rows if row["event_name"] == "permission_request"] == [
        "tool:ask-tool",
    ]
    session.at(3.1)
    (restored,) = session.snapshot().operator_state.requests
    assert restored.key.request_id.value == "tool:ask-tool"
    assert restored.phase is RequestPhase.STALE_HOLD
    (record,) = _permission_result_records(session, "ask-tool")
    assert session.monitor.has_pending_transcript_result(record)
    session.monitor.ingest_record(record)
    assert [r.phase for r in session.snapshot().operator_state.requests] == [RequestPhase.RESOLVED]
