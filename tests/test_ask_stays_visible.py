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
from jrbar.operator_state import BootIdentifier, ClockSample, RequestPhase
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

    path = _result_file(tmp_path, monkeypatch, "claude")
    session = _Session(tmp_path)
    session.at(2.9)
    session.send("PreToolUse", tool_use_id="ask-tool", tool_name="Bash")
    session.at(3.0)
    session.ask()
    session.at(3.0 + DECISION_HOLD_SECONDS + 1.0)
    assert len(session.asks()) == 1
    session.at(3.0 + 2 * HOUR)
    session.neighbour_speaks()
    assert len(session.asks()) == 1
    session.at(3.0 + 2 * HOUR + 5.0)
    _result(path, "claude", "ask-tool", session.offset)
    _settle(session)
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


def _result_file(tmp_path, monkeypatch, provider, owner=SESSION):
    home = tmp_path / f"{provider}-custom"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR" if provider == "claude" else "CODEX_HOME", str(home))
    if provider == "claude":
        project = home / "projects" / "project"
        path = (project / f"{SESSION}.jsonl" if owner == SESSION
                else project / SESSION / "subagents" / f"agent-{owner}.jsonl")
    else:
        path = home / "sessions" / f"rollout-2026-09-30T12-00-00-{owner}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "session_meta", "payload": {"id": owner}}) + "\n" if provider == "codex" else "")
    return path


def _result(path, provider, call, offset=3.042):
    at = (START + timedelta(seconds=offset)).isoformat()
    row = ({"type": "user", "timestamp": at, "sessionId": SESSION, "message": {"content": [
        {"type": "tool_result", "tool_use_id": call, "is_error": True},
    ]}} if provider == "claude" else {"type": "response_item", "timestamp": at, "payload": {
        "type": "function_call_output", "call_id": call, "output": "Rejected",
    }})
    with path.open("a") as handle:
        handle.write(json.dumps(row) + "\n")


def _settle(session):
    scanner = AgentMonitor(sources=(), transcript_requests_supplier=session.monitor.transcript_requests)
    for record in scanner.iter_targeted_settlements():
        session.monitor.ingest_record(record)


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("unkeyed_post", [False, True])
def test_terminal_approval_of_unkeyed_ask_keeps_working(tmp_path, monkeypatch, provider, unkeyed_post):
    from jrbar.core_projection import build_state_document
    from jrbar.daemon_controller import ask_statuses

    session = _Session(tmp_path, provider)
    path = _result_file(tmp_path, monkeypatch, provider)
    session.at(1)
    session.send("SessionStart")
    session.at(2)
    session.send("UserPromptSubmit", prompt="run the checks")
    session.at(2.8)
    session.send("PreToolUse", tool_name="Bash", tool_use_id="first")
    session.at(3)
    session.send("PermissionRequest", tool_name="Bash", transcript_path=str(path),
                 tool_input={"command": "make check"})
    (opened,) = session.snapshot().operator_state.requests
    assert opened.key.request_id.value.startswith("derived:")
    session.at(9)
    # A successful tool result is the observation after a terminal approval.
    session.send("PostToolUse", tool_name="Bash", tool_input={"command": "make check"},
                 **({} if unkeyed_post else {"tool_use_id": "first"}))
    if unkeyed_post:
        # The exact result comes from the provider transcript when the hook
        # itself did not name a call.
        row = {"type": "user", "sessionId": SESSION, "message": {"content": [
            {"type": "tool_result", "tool_use_id": "first", "content": "Passed"},
        ]}} if provider == "claude" else {"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": "first", "output": "Passed",
        }}
        with path.open("a") as handle:
            handle.write(json.dumps(row) + "\n")
    _settle(session)
    for index in range(3):
        session.at(10 + index * 60)
        session.send("PreToolUse", tool_name="Bash", tool_use_id=f"step-{index}")
        session.at(40 + index * 60)
        session.send("PostToolUse", tool_name="Bash", tool_use_id=f"step-{index}")

    snapshot = session.snapshot()
    (quieted,) = snapshot.operator_state.requests
    assert quieted.key == opened.key and quieted.quieted
    document = build_state_document(
        snapshot=snapshot, operator_state=snapshot.operator_state,
        generation=1, now=session._clock().wall_epoch, unseen_completion_ids=(),
        ask_statuses=ask_statuses(snapshot, AgentMonitorSettings(), include_quieted=True),
    )
    assert document["aggregate"]["mode"] == "working"
    assert document["aggregate"]["active"] == 1
    assert document["aggregate"]["needs_you"] == 0
    (row,) = document["sessions"]
    assert row["mode"] == "working" and row["next_actor"] == "provider"
    (card,) = document["asks"]
    assert card["quieted"] and card["dismissible"]
    assert row["ask"]["request"] == card["request"]
    session.at(165)
    session.send("Stop")
    assert session.snapshot().operator_state.requests[0].phase is RequestPhase.RESOLVED


def test_quiet_card_without_a_held_hook_refuses_terminal_answers(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from jrbar.core_projection import SessionExtras, build_state_document
    from jrbar.core_runtime import _cmd_answer_ask
    from jrbar.core_server import CommandError
    from jrbar.daemon_controller import ask_statuses
    from jrbar.providers import negotiated_provider_sources
    from jrbar.serve_answers import public_asks
    from tests.test_answer_decisions import _broker

    session = _Session(tmp_path)
    path = _result_file(tmp_path, monkeypatch, "claude")
    session.at(2.8)
    session.send("PreToolUse", tool_name="Bash", tool_use_id="first")
    session.at(3)
    session.ask("pwd")
    _result(path, "claude", "first")
    session.at(3.1)
    _settle(session)
    monkeypatch.setattr("jrbar.answer_decisions.default_decision_broker", _broker)

    def publish():
        snapshot = session.snapshot()
        (status,) = snapshot.statuses
        source = status.request_key.work_key.source_key
        contract = next(item.contract for item in negotiated_provider_sources() if item.source_key == source)
        document = build_state_document(
            snapshot=snapshot, operator_state=snapshot.operator_state,
            generation=1, now=session._clock().wall_epoch, unseen_completion_ids=(),
            ask_statuses=ask_statuses(snapshot, AgentMonitorSettings(), include_quieted=True),
            answer_contracts={source: contract}, has_answer_handler=lambda _: True,
            extras_by_id={status.agent_id: SessionExtras(terminal={"bundle_id": "com.apple.Terminal"})},
        )
        controller = SimpleNamespace(last_snapshot=snapshot, current_operator_state=snapshot.operator_state)
        return document, controller

    document, controller = publish()
    (card,) = document["asks"]
    assert card["quieted"] and card["dismissible"] and not card["answerable"]
    assert not public_asks(document)[0]["decisions"]
    for decision in ("approve", "deny"):
        with pytest.raises(CommandError) as refused:
            _cmd_answer_ask(
                controller, {"session": card["session"], "request": card["request"], "decision": decision},
            )
        assert refused.value.code == "stale_ask"

    session.at(3.2)
    session.send("PreToolUse", tool_name="Bash", tool_use_id="second")
    session.at(3.3)
    session.ask("pwd")
    document, fresh_controller = publish()
    (fresh,) = document["asks"]
    assert fresh["request"] != card["request"] and not fresh.get("quieted", False)
    with pytest.raises(CommandError) as stale:
        _cmd_answer_ask(
            fresh_controller, {"session": fresh["session"], "request": card["request"], "decision": "approve"},
        )
    assert stale.value.code == "stale_request"
    assert fresh["answerable"] and public_asks(document)[0]["decisions"] == ["approve", "deny"]


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("sequence,skew", [("incident", 0), ("parallel", -5), ("parallel", 5),
                                          ("spooled", 0), ("private", 0), ("hook", 0)])
def test_permission_settlement_uses_hook_admission_and_exact_results(tmp_path, monkeypatch, provider, sequence, skew):
    from jrbar.hook_ingress import AppOwnedHookIngressProcessor, DeferredRefreshHints
    from jrbar.hook_pending import drain_pending_hooks, spool_pending_hook

    session = _Session(tmp_path, provider)
    path = _result_file(tmp_path, monkeypatch, provider)
    session.at(2.8)
    session.send("PreToolUse", tool_use_id="first", tool_name="Bash", tool_input={"command": "pwd"})
    session.at(2.9)
    if sequence == "parallel":
        session.send("PreToolUse", tool_use_id="second", tool_name="Bash", tool_input={"command": "pwd"})
    elif sequence in {"spooled", "private"}:
        payload = json.dumps({"hook_event_name": "PreToolUse", "session_id": SESSION,
                              "tool_use_id": "second", "tool_name": "Bash"})
        assert spool_pending_hook(provider, payload, state_dir=tmp_path, now=lambda: START.timestamp() + 2.9)
        if sequence == "private":
            (tmp_path / f"{provider}.pending.jsonl").rename(
                tmp_path / f".{provider}.pending-stage-fixture.pending.jsonl.draining-0-1",
            )
    session.at(3.0)
    session.send("PermissionRequest", tool_name="Bash", transcript_path=str(path),
                 tool_input={"command": "rewritten", "description": "Approval reason"})
    (opened,) = session.snapshot().operator_state.requests
    assert opened.key.request_id.value.startswith("derived:")
    session.at(3.1)
    if sequence == "hook":
        session.send("PostToolUse", tool_use_id="first")
    else:
        _result(path, provider, "first")
    _settle(session)
    if sequence in {"parallel", "spooled", "private"}:
        assert len(session.asks()) == 1
        if sequence in {"spooled", "private"}:
            monkeypatch.setattr("jrbar.hook_ingress.time.time", lambda: START.timestamp() + session.offset)
            hints = DeferredRefreshHints(
                lambda hint: session.monitor.reconcile_refresh_hint(hint, log_path=session.log),
            )
            assert drain_pending_hooks(AppOwnedHookIngressProcessor(hints.note), state_dir=tmp_path,
                                       log_path_for=lambda _: str(session.log)) == 1
            for flush in (False, True):
                if flush:
                    hints.flush()
                _settle(session)
                assert len(session.asks()) == 1
        _result(path, provider, "second", 3.06 + skew)
        _settle(session)
    snapshot = session.snapshot()
    (quieted,) = snapshot.operator_state.requests
    assert quieted.key == opened.key and quieted.phase is RequestPhase.LIVE_UNACKNOWLEDGED
    assert quieted.quieted
    assert not session.asks()
    assert not any(event.kind.value == "request_resolved" for event in snapshot.operator_events)
    session.at(4.0)
    session.send("SessionEnd")
    assert [request.phase for request in session.snapshot().operator_state.requests] == [RequestPhase.RESOLVED]


@pytest.mark.parametrize("event", ["PermissionRequest", "Notification"])
def test_a_fresh_permission_prompt_restores_an_alert(tmp_path, monkeypatch, event):
    from jrbar.core_projection import aggregate_counts, ask_document
    from jrbar.core_runtime import _ask_event_identity, _diff_ask_episodes
    from jrbar.mailbox import MailboxSectionKind, project_canonical_mailbox

    session = _Session(tmp_path)
    path = _result_file(tmp_path, monkeypatch, "claude")
    session.at(2.9)
    session.send("PreToolUse", tool_name="Bash", tool_use_id="call")
    session.at(3.0)
    session.ask("pwd")
    (active,) = session.snapshot().statuses
    _result(path, "claude", "call")
    session.at(3.1)
    _settle(session)
    snapshot = session.snapshot()
    (status,) = snapshot.statuses
    ask = ask_document(status, snapshot.operator_state, with_session=True)
    assert not ask["answerable"]
    assert ask["quieted"] and ask["dismissible"]
    assert aggregate_counts([{"id": status.agent_id}], asks=[ask])["needs_you"] == 0
    mailbox = project_canonical_mailbox(snapshot.operator_state)
    assert mailbox.needs_you_count == 0
    assert next(section for section in mailbox.sections if section.kind is MailboxSectionKind.NEEDS_YOU).rows
    identity = _ask_event_identity(status)
    assert _diff_ask_episodes({status.agent_id: (active, identity)}, {status.agent_id: (status, identity)}) == []
    session.at(3.15)
    session.ask("pwd")
    assert not session.asks()
    session.at(3.2)
    session.send(event, tool_name="Bash", tool_input={"command": "pwd"}, notification_type="permission_prompt",
                 request_id=status.request_key.request_id.value)
    assert len(session.asks()) == 1
    _settle(session)
    assert len(session.asks()) == 1
    (active,) = session.snapshot().statuses
    assert [event[0] for event in _diff_ask_episodes({status.agent_id: (status, identity)},
                                                   {status.agent_id: (active, identity)})] == ["ask_opened"]


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("owner", [SESSION, "worker"])
def test_a_result_settles_only_the_transcript_owner(tmp_path, monkeypatch, provider, owner):
    session = _Session(tmp_path, provider)
    parent = _result_file(tmp_path, monkeypatch, provider)
    worker = _result_file(tmp_path, monkeypatch, provider, "worker")
    for index, agent in enumerate((SESSION, "worker")):
        session.at(2.9 + index * 0.01)
        session.send("PreToolUse", agent_id=agent, tool_name="Bash", tool_use_id="same-id")
        session.at(3 + index * 0.01)
        session.send("PermissionRequest", agent_id=agent, tool_name="Bash", tool_input={"command": "pwd"},
                     transcript_path=str(worker if provider == "codex" and agent == "worker" else parent))
    _result(parent if owner == SESSION else worker, provider, "same-id")
    session.at(3.1)
    _settle(session)
    requests = session.snapshot().operator_state.requests
    assert all(request.phase is RequestPhase.LIVE_UNACKNOWLEDGED for request in requests)
    assert [request.key.work_key.work_id.value for request in requests if request.quieted] == [owner]


def test_a_keyed_ask_closes_from_its_exact_transcript_result(tmp_path, monkeypatch):
    session = _Session(tmp_path)
    path = _result_file(tmp_path, monkeypatch, "claude")
    session.at(3)
    session.send("PermissionRequest", tool_name="Bash", tool_use_id="exact-call")
    _result(path, "claude", "other-call")
    _settle(session)
    assert len(session.asks()) == 1
    _result(path, "claude", "exact-call")
    _settle(session)
    (request,) = session.snapshot().operator_state.requests
    assert request.phase is RequestPhase.RESOLVED and not request.quieted


@pytest.mark.parametrize("explicit_match", [False, True])
def test_a_supplied_path_must_match_inside_the_configured_home(tmp_path, monkeypatch, explicit_match):
    session = _Session(tmp_path)
    path = _result_file(tmp_path, monkeypatch, "claude")
    _result(path, "claude", "ask-tool")
    session.at(2.9)
    session.send("PreToolUse", tool_use_id="ask-tool", tool_name="Bash")
    session.at(3)
    session.send("PermissionRequest", tool_name="Bash", tool_input={"command": "pwd"},
                 transcript_path=str(path if explicit_match else tmp_path / "outside" / path.name))
    session.at(3.1)
    _settle(session)
    assert len(session.asks()) == (0 if explicit_match else 1)


def test_same_second_asks_and_newer_broad_rows_keep_targeted_delivery(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import jrbar.session_timeline as timeline
    from jrbar import _status_bar_production as production
    from jrbar.transcript_runtime import TranscriptFallbackService, TranscriptObservation, _Request

    session = _Session(tmp_path)
    path = _result_file(tmp_path, monkeypatch, "claude")
    for when, call in ((3, "first"), (3.02, "second")):
        session.at(when - 0.005)
        session.send("PreToolUse", tool_use_id=call, tool_name="Bash")
        session.at(when)
        session.ask("pwd")
    _result(path, "claude", "first")
    controller = production.JRStatusBarController()
    controller.settings = AgentMonitorSettings()
    controller.monitor = session.monitor
    scanner = controller.transcript_monitor = controller.build_transcript_monitor()
    service = TranscriptFallbackService()
    reads = []
    original = timeline.read_private_bytes

    def read(file, **kwargs):
        reads.append(file)
        return original(file, **kwargs)

    monkeypatch.setattr(timeline, "read_private_bytes", read)
    for generation in (1, 2):
        assert not service._scan(_Request(generation, scanner, None, (), False, cutoff=None)).settlements
    assert reads == [path]
    _result(path, "claude", "second")
    broad = [SimpleNamespace(logged_at=START + timedelta(seconds=4 + i)) for i in range(4000)]
    monkeypatch.setattr(scanner, "iter_transcript_replay_records",
                        lambda *_: (TranscriptObservation(row, None) for row in broad))
    batch = service._scan(_Request(3, scanner, None, (), False, cutoff=None))
    assert batch.records == tuple(broad) and len(batch.settlements) == 1
    assert reads == [path, path]
    session.at(4)
    controller.transcript_watermark = broad[-1].logged_at
    controller.applyTranscriptFallbackBatch_(batch)
    assert not session.asks()
