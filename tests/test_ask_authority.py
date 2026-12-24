"""An approval no person will be asked about never alerts, and a real one does.

Each case goes through the real hook pipeline: payload, normalized log line,
reducer, attention projection. ``alert`` opens the notch and counts, ``quiet``
is listed with Dismiss and does nothing else, ``none`` is no ask at all.
"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from jrbar import ask_authority
from jrbar.answer_decisions import DecisionBroker
from jrbar.attention import quiet_worker_request_keys
from jrbar.collector import LiveAgentMonitor
from jrbar.core_projection import build_state_document
from jrbar.daemon_controller import ask_statuses
from jrbar.hook_ingress import HookIngressService
from jrbar.hook_ingress_protocol import HookIngressRequest
from jrbar.operator_state import RequestPhase, TransitionKind
from jrbar.settings import AgentMonitorSettings
from jrbar.t3_compat import t3_pending_approvals
from tests.test_ask_stays_visible import SESSION, START, _Session
from tests.test_t3_v2_compat import _request, _run, _thread, _v2

TURN = "turn-synthetic"
DRIVERS = {"claude": "claudeAgent", "codex": "codex"}
COMMAND, SUBAGENT, QUESTION, PLAN, ELICITATION = "command", "sub-agent", "question", "plan", "elicitation"

#: provider -> kind -> (hook event, tool name). Codex raises no hook of its
#: own for a question or a plan; the rows hold it to the rule if it ever does.
TOOLS = {
    "claude": {
        COMMAND: ("PermissionRequest", "Bash"), SUBAGENT: ("PermissionRequest", "Agent"),
        QUESTION: ("PermissionRequest", "AskUserQuestion"), PLAN: ("PermissionRequest", "ExitPlanMode"),
        ELICITATION: ("Elicitation", None),
    },
    "codex": {
        COMMAND: ("PermissionRequest", "Bash"), SUBAGENT: ("PermissionRequest", "mcp__synthetic__delegate_task"),
        QUESTION: ("PermissionRequest", "request_user_input"), PLAN: ("PermissionRequest", "ExitPlanMode"),
        ELICITATION: ("PermissionRequest", "mcp__synthetic__lookup"),
    },
}

#: (provider, mode, T3 runtime mode the host uses for it, quiet kinds in a
#: terminal, quiet kinds in T3). Every other cell alerts.
APPROVALS = frozenset({COMMAND, SUBAGENT})
CODEX_APPROVALS = APPROVALS | {ELICITATION}
MATRIX = [
    ("claude", "default", "approval-required", frozenset(), frozenset()),
    ("claude", "acceptEdits", "auto-accept-edits", frozenset(), frozenset()),
    ("claude", "plan", "approval-required", frozenset(), frozenset()),
    ("claude", "auto", "auto", frozenset(), frozenset()),
    ("claude", "dontAsk", "approval-required", APPROVALS, APPROVALS),
    ("claude", "bypassPermissions", "full-access", frozenset(), APPROVALS),
    ("codex", "on-request", "auto-accept-edits", frozenset(), frozenset()),
    ("codex", "auto_review", "auto", CODEX_APPROVALS, CODEX_APPROVALS),
    ("codex", "granular", "full-access", frozenset(), CODEX_APPROVALS),
    ("codex", "never", "full-access", CODEX_APPROVALS, CODEX_APPROVALS),
]


@pytest.fixture
def t3(tmp_path, monkeypatch):
    """A synthetic T3 home whose host is running."""
    base = tmp_path / "t3"
    monkeypatch.setenv("T3CODE_HOME", str(base))
    monkeypatch.setattr("jrbar.t3_process.t3_code_running", lambda *, base_dir=None: True)
    return base


def _host(base, provider, mode="full-access", run="running"):
    database = _v2(base)
    stamp = START.isoformat()
    _thread(database, provider=DRIVERS[provider], updated_at=stamp)
    _run(database, "thread-1", 1, run, requested_at=stamp)
    with sqlite3.connect(database) as db:
        db.execute("UPDATE orchestration_v2_projection_threads SET runtime_mode=?", (mode,))
        db.execute("CREATE TABLE orchestration_v2_projection_provider_threads "
                   "(provider_thread_id TEXT, thread_id TEXT, driver TEXT, payload_json TEXT)")
        db.execute("INSERT INTO orchestration_v2_projection_provider_threads VALUES (?,?,?,?)", (
            "provider-thread-1", "thread-1", DRIVERS[provider],
            json.dumps({"nativeThreadRef": {"driver": DRIVERS[provider], "nativeId": SESSION}})))
    return database


def _rollout(tmp_path, reviewer, turn=TURN):
    path = tmp_path / "rollout.jsonl"
    path.write_text("\n".join(json.dumps(row, separators=(",", ":")) for row in (
        {"type": "turn_context", "payload": {"turn_id": "earlier", "approvals_reviewer": "user"}},
        {"type": "turn_context", "payload": {"turn_id": turn, "approvals_reviewer": reviewer}},
        {"type": "response_item", "payload": {"output": 'text naming "type":"turn_context" is not a row'}},
    )) + "\n")
    return str(path)


def _fields(tmp_path, provider, mode, kind):
    event, tool = TOOLS[provider][kind]
    fields = {"permission_mode": mode} if tool else {"mcp_server_name": "synthetic", "elicitation_id": "form-1"}
    if tool:
        fields |= {"tool_name": tool, "tool_input": {"value": kind}}
    if provider == "codex":
        fields |= {
            "permission_mode": "bypassPermissions" if mode == "never" else "default", "turn_id": TURN,
            "transcript_path": _rollout(tmp_path, "auto_review" if mode == "auto_review" else "user"),
        }
    return event, fields


def _working(tmp_path, provider):
    session = _Session(tmp_path, provider)
    session.at(1)
    session.send("UserPromptSubmit", prompt="synthetic")
    session.at(2)
    session.send("PreToolUse", tool_name="Bash", tool_use_id="call-1")
    session.at(3)
    return session


def _document(session):
    snapshot = session.snapshot()
    return build_state_document(
        snapshot=snapshot, operator_state=snapshot.operator_state, generation=1,
        now=START.timestamp() + session.offset, unseen_completion_ids=(),
        ask_statuses=ask_statuses(snapshot, AgentMonitorSettings(), include_quieted=True),
    )


def _outcome(session):
    alerting = bool(session.asks())
    document = _document(session)
    assert document["aggregate"]["needs_you"] == int(alerting)
    if not document["asks"]:
        assert not alerting
        return "none"
    (card,), (row,) = document["asks"], document["sessions"]
    assert bool(card.get("quieted")) is not alerting
    assert row["mode"] in ({"waiting_for_input"} if alerting else {"working", "tool_running"})
    assert alerting or (card["dismissible"] and not card["answerable"])
    return "alert" if alerting else "quiet"


@pytest.mark.parametrize("hosted", [False, True], ids=["terminal", "t3"])
@pytest.mark.parametrize("kind", [COMMAND, SUBAGENT, QUESTION, PLAN, ELICITATION])
@pytest.mark.parametrize("provider,mode,runtime,quiet_terminal,quiet_t3", MATRIX,
                         ids=[f"{row[0]}-{row[1]}" for row in MATRIX])
def test_who_answers_decides_whether_an_ask_alerts(
    tmp_path, t3, provider, mode, runtime, quiet_terminal, quiet_t3, kind, hosted,
):
    if hosted:
        _host(t3, provider, runtime)
    session = _working(tmp_path, provider)
    assert _outcome(session) == "none"

    event, fields = _fields(tmp_path, provider, mode, kind)
    session.send(event, **fields)

    assert _outcome(session) == ("quiet" if kind in (quiet_t3 if hosted else quiet_terminal) else "alert")


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_the_record_carries_the_one_answer_and_no_opening_edge(tmp_path, t3, provider):
    _host(t3, provider)
    session = _working(tmp_path, provider)
    session.snapshot()
    event, fields = _fields(tmp_path, provider, "bypassPermissions" if provider == "claude" else "granular", COMMAND)
    session.send(event, **fields)

    assert json.loads(session.log.read_text().splitlines()[-1])["host_settles"] is True
    snapshot = session.snapshot()
    (request,) = snapshot.operator_state.requests
    assert request.quieted and request.phase is RequestPhase.LIVE_UNACKNOWLEDGED
    # History, sounds and lights all start from this edge or this set.
    assert not [edge for edge in snapshot.operator_events if edge.kind is TransitionKind.REQUEST_OPENED]
    for workers_alert in (False, True):
        assert request.key in quiet_worker_request_keys(snapshot.operator_state, subagent_asks_alert=workers_alert)


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_t3s_own_pending_request_makes_the_same_ask_alert_until_it_is_gone(tmp_path, t3, provider):
    database = _host(t3, provider)
    session = _working(tmp_path, provider)
    event, fields = _fields(tmp_path, provider, "bypassPermissions" if provider == "claude" else "granular", COMMAND)
    session.send(event, **fields)
    session.at(4)
    session.send(event, **{**fields, "tool_input": {"value": "newer"}})
    assert _outcome(session) == "quiet"

    def poll():
        return session.monitor.follow_t3_asks(lambda: t3_pending_approvals(base_dir=t3))

    assert poll()
    assert _outcome(session) == "quiet"

    _request(database, "thread-1", "command")
    assert poll()
    # A parallel tool finishing does not hide the question.
    session.at(5)
    session.send("PreToolUse", tool_name="Read", tool_use_id="parallel")
    assert _outcome(session) == "alert"
    (asked,) = [request for request in session.snapshot().operator_state.requests if not request.quieted]
    assert asked.watermark.occurred_at_epoch == START.timestamp() + 4
    # An unreadable T3 changes nothing, and a prompt left open stops the quick checks.
    session.at(4 + 60)
    assert not session.monitor.follow_t3_asks(lambda: None) and _outcome(session) == "alert"

    with sqlite3.connect(database) as db:
        db.execute("UPDATE orchestration_v2_projection_runtime_requests SET status='resolved'")
    assert not poll()
    assert _outcome(session) == "quiet"


def test_the_controller_checks_t3_again_soon_while_an_ask_may_need_a_person(monkeypatch):
    from jrbar import daemon_controller, t3_compat

    monkeypatch.setattr(t3_compat, "update_t3_snapshot_runtime", lambda *_: SimpleNamespace(base_dir=None))
    again, timers, refreshes = [True], [], []
    controller = SimpleNamespace(
        monitor=SimpleNamespace(follow_t3_asks=lambda read: again[0]),
        performSelector_withObject_afterDelay_=lambda *call: timers.append(call),
        refresh_=refreshes.append,
    )
    look = daemon_controller.StatusBarController._request_t3_snapshot
    follow_up = daemon_controller.StatusBarController.t3AskFollowUp_
    look = getattr(look, "callable", look)
    follow_up = getattr(follow_up, "callable", follow_up)
    look(controller)
    look(controller)
    assert timers == [("t3AskFollowUp:", None, 1.0)]
    follow_up(controller, None)
    assert refreshes == [None]
    look(controller)
    assert len(timers) == 2
    follow_up(controller, None)
    again[0] = False
    look(controller)
    assert len(timers) == 2


def test_a_settled_ask_stays_quiet_across_a_restart(tmp_path, t3):
    _host(t3, "claude")
    session = _working(tmp_path, "claude")
    session.monitor.latest_state_path = tmp_path / "latest.json"
    event, fields = _fields(tmp_path, "claude", "bypassPermissions", COMMAND)
    session.send(event, **fields)
    session.monitor.write_latest_state()

    session.monitor = LiveAgentMonitor(clock_sampler=session._clock, latest_state_path=tmp_path / "latest.json")
    (request,) = session.snapshot().operator_state.requests
    assert request.quieted and request.host_settles and not session.asks()


@pytest.mark.parametrize("case", ["idle-thread", "other-mode", "stopped", "another-session", "locked-out", "background"])
def test_only_a_running_full_access_t3_session_counts_as_hosted(tmp_path, t3, monkeypatch, case):
    database = _host(t3, "claude", "approval-required" if case == "other-mode" else "full-access",
                     "completed" if case in {"idle-thread", "background"} else "running")
    if case == "stopped":
        monkeypatch.setattr("jrbar.t3_process.t3_code_running", lambda *, base_dir=None: False)
    with sqlite3.connect(database) as db:
        if case == "locked-out":
            db.execute("DROP TABLE orchestration_v2_projection_provider_threads")
        if case == "background":
            db.execute("UPDATE orchestration_v2_projection_provider_threads "
                       "SET payload_json=json_set(payload_json, '$.pendingBackgroundTasks', json('[{}]'))")
    payload = {"tool_name": "Bash", "session_id": "other" if case == "another-session" else SESSION}
    assert ask_authority.host_settles_ask("claude", json.dumps(payload)) is (case == "background")


@pytest.mark.parametrize("change", [
    {"turn_id": "another-turn"}, {"turn_id": None}, {"transcript_path": "/missing/rollout.jsonl"},
    {"transcript_path": None}, {"tool_name": "mcp__codex_apps__calendar"},
])
def test_an_unproven_automatic_reviewer_still_alerts(tmp_path, t3, change):
    payload = {"tool_name": "Bash", "turn_id": TURN, "session_id": SESSION,
               "transcript_path": _rollout(tmp_path, "auto_review")}
    assert ask_authority.host_settles_ask("codex", json.dumps(payload))
    assert not ask_authority.host_settles_ask("codex", json.dumps(payload | change))


@pytest.mark.parametrize("payload", ["", "[]", "{", '{"tool_name": 3, "session_id": 4}'])
def test_an_unreadable_payload_alerts(t3, payload):
    assert not ask_authority.host_settles_ask("claude", payload)


@pytest.mark.parametrize("mode,held", [("dontAsk", False), ("default", True)])
def test_a_settled_ask_never_holds_the_agents_hook(tmp_path, t3, mode, held):
    broker = DecisionBroker()
    service = HookIngressService(socket_path=tmp_path / "s.sock", decision_broker=broker)
    payload = {"hook_event_name": "PermissionRequest", "session_id": SESSION, "cwd": "/tmp/project",
               "permission_mode": mode, "tool_name": "Bash", "tool_input": {"command": "make check"}}
    request = HookIngressRequest("claude", str(tmp_path / "claude.jsonl"), json.dumps(payload), decide_ms=50_000)
    slot = service._park_decision(request)
    assert (slot is not None) is held
    if slot is not None:
        service._unpark(slot)


#: The 33 permission hooks one Mac recorded, as shapes: 5 Claude commands under
#: bypassPermissions and 28 Codex ones under T3's granular policy, all in T3
#: Full access threads, none with a T3 request near it.
RECORDED = [("claude", "bypassPermissions", COMMAND)] * 5 + [
    ("codex", "granular", COMMAND)] * 2 + [("codex", "granular", SUBAGENT)] * 26


@pytest.mark.parametrize("decided,alerts", [(False, 33), (True, 0)], ids=["before", "after"])
def test_the_recorded_asks_no_longer_alert(tmp_path, t3, monkeypatch, decided, alerts):
    if not decided:
        monkeypatch.setattr(ask_authority, "host_settles_ask", lambda provider, payload: False)
    for provider in DRIVERS:
        _host(t3 / provider, provider)
    alerted = quiet = 0
    for index, (provider, mode, kind) in enumerate(RECORDED):
        monkeypatch.setenv("T3CODE_HOME", str(t3 / provider))
        home = tmp_path / str(index)
        home.mkdir()
        session = _working(home, provider)
        event, fields = _fields(home, provider, mode, kind)
        session.send(event, **fields)
        outcome = _outcome(session)
        alerted += outcome == "alert"
        quiet += outcome == "quiet"
    assert (alerted, quiet) == (alerts, 33 - alerts)
