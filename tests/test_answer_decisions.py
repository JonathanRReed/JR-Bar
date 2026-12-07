"""The decide lane (answer_decisions.py): what it parks, what it sends back
to the agent's PermissionRequest hook, and what ends a hold."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from jrbar.answer_decisions import (
    ASK_PREVIEW_TTL_SECONDS,
    DECIDED_TOMBSTONE_CAP_SECONDS,
    DENY_MESSAGE,
    MAX_ASK_PREVIEWS,
    AskPreviews,
    ChoiceQuestion,
    DecisionBroker,
    DecisionResult,
    DecisionVerb,
    PermissionFacts,
    always_allow_rules,
    answer_through_decision_lane,
    choice_answers,
    decision_document,
    parked_decision_for_request,
    permission_facts,
    release_for_open,
    tool_preview,
    tool_risk,
)
from jrbar.core_server import CommandError
from jrbar.hook import _normalized_hook_record, routed_hook_payload
from jrbar.hook_ingress_protocol import decode_hook_decision, encode_hook_decision

ALLOW_SUGGESTION = {
    "type": "addRules",
    "rules": [{"toolName": "Bash", "ruleContent": "npm test"}],
    "behavior": "allow",
    "destination": "localSettings",
}


def _claude_payload(**overrides) -> str:
    payload = {
        "hook_event_name": "PermissionRequest",
        "session_id": "claude-session-1",
        "cwd": "/Users/me/project",
        "permission_mode": "default",
        "tool_name": "Bash",
        "tool_input": {"command": "npm test", "description": "Run the tests"},
        "permission_suggestions": [ALLOW_SUGGESTION],
    }
    payload.update(overrides)
    return json.dumps(payload)


def _codex_payload(**overrides) -> str:
    payload = {
        "hook_event_name": "PermissionRequest",
        "session_id": "codex-session-1",
        "turn_id": "turn-7",
        "cwd": "/Users/me/project",
        "tool_name": "Bash",
        "tool_input": {"command": "git push --force", "description": "publish"},
    }
    payload.update(overrides)
    return json.dumps(payload)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _facts(**overrides) -> PermissionFacts:
    values = {
        "provider": "claude",
        "session_id": "claude-session-1",
        "request_id": "derived:abc",
        "tool_name": "Bash",
        "tool_input": {"command": "npm test"},
        "always_rules": always_allow_rules([ALLOW_SUGGESTION]),
        "cwd": "/Users/me/project",
    }
    values.update(overrides)
    return PermissionFacts(**values)


def _broker(clock: _Clock | None = None, **kwargs) -> DecisionBroker:
    return DecisionBroker(
        clock=clock or _Clock(),
        wall_clock=lambda: 1_788_000_000.0,
        watching=kwargs.pop("watching", lambda _facts, _pid: False),
        **kwargs,
    )


def _park_and_serve(broker: DecisionBroker, facts: PermissionFacts, *, deliver: bool = True):
    """Park like the ingress does, and serve the wait on a thread the way a
    parked connection would: the verdict is 'sent' when one arrives."""
    slot = broker.park(facts, wait_limit_seconds=50.0)
    assert slot is not None
    received: list = []

    def serve() -> None:
        verdict = broker.wait(slot)
        received.append(verdict)
        broker.delivered(slot, deliver and verdict is not None)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return slot, received, thread


# --- the payload ---------------------------------------------------------------


def test_permission_facts_key_the_request_the_way_canonical_state_does__and_3_more() -> None:
    # --- scenario: the parked id is the one minimize_hook_event writes
    for provider, text in (("claude", _claude_payload()), ("codex", _codex_payload())):
        facts = permission_facts(provider, text)
        assert facts is not None
        actual, _, line = routed_hook_payload(provider, Path("/tmp/jrbar-test.jsonl"), text)
        record = _normalized_hook_record(actual, line)
        assert facts.request_id == record.provider_request_id.value
        assert facts.request_id.startswith("derived:")
        assert facts.tool_name == "Bash"
        assert facts.cwd == "/Users/me/project"

    # --- scenario: Claude offers its own allow rule; Codex never does
    assert permission_facts("claude", _claude_payload()).always_rules == (ALLOW_SUGGESTION,)
    assert permission_facts("codex", _codex_payload(permission_suggestions=[ALLOW_SUGGESTION])).always_rules == ()

    # --- scenario: only a yes/no PermissionRequest from Claude or Codex is parked
    assert permission_facts("claude", _claude_payload(hook_event_name="PreToolUse")) is None
    assert permission_facts("claude", _claude_payload(tool_name="AskUserQuestion")) is None
    assert permission_facts("claude", _claude_payload(tool_name="ExitPlanMode")) is None
    assert permission_facts("claude", _claude_payload(tool_input="not an object")) is None
    assert permission_facts("claude", _claude_payload(session_id="")) is None
    assert permission_facts("gemini", _claude_payload()) is None
    assert permission_facts("claude", "not json") is None

    # --- scenario: the description is not part of the question's identity
    first = permission_facts("codex", _codex_payload())
    reworded = permission_facts(
        "codex", _codex_payload(tool_input={"command": "git push --force", "description": "other"})
    )
    other_turn = permission_facts("codex", _codex_payload(turn_id="turn-8"))
    assert first.request_id == reworded.request_id
    assert first.request_id != other_turn.request_id


def test_permission_facts_mark_a_sub_agents_request() -> None:
    for provider, make, session in (
        ("claude", _claude_payload, "claude-session-1"),
        ("codex", _codex_payload, "codex-session-1"),
    ):
        main = permission_facts(provider, make())
        worker = permission_facts(provider, make(agent_id="agent-9"))
        # A payload that names the session as its own agent is the main.
        itself = permission_facts(provider, make(agent_id=session))
        assert main is not None and worker is not None and itself is not None
        assert main.agent_id is None and main.is_worker is False
        assert worker.agent_id == "agent-9" and worker.is_worker is True
        assert itself.is_worker is False
        # The derived request id does not move: asks already in flight at an
        # upgrade must still resolve.
        assert worker.request_id == main.request_id


def test_the_facts_name_the_work_the_way_canonical_state_keys_it() -> None:
    """The broker matches an answer on the work id the card's request key
    carries, so the two must be the one string for a main and a sub-agent."""
    for provider, make in (("claude", _claude_payload), ("codex", _codex_payload)):
        for text in (make(), make(agent_id="agent-9")):
            facts = permission_facts(provider, text)
            assert facts is not None
            actual, _, line = routed_hook_payload(provider, Path("/tmp/jrbar-test.jsonl"), text)
            record = _normalized_hook_record(actual, line)
            assert facts.work_id == record.provider_work_id.value


def test_always_allow_keeps_only_the_agents_own_allow_rules__and_1_more() -> None:
    # --- scenario: modes, directories, deny rules and junk are dropped
    suggestions = [
        {"type": "setMode", "mode": "bypassPermissions", "destination": "session"},
        {"type": "addDirectories", "directories": ["/"], "destination": "session"},
        {"type": "addRules", "rules": [{"toolName": "Bash"}], "behavior": "deny", "destination": "session"},
        {"type": "addRules", "rules": [{"toolName": "Bash"}], "behavior": "allow", "destination": "elsewhere"},
        {"type": "addRules", "rules": [{"toolName": 7}], "behavior": "allow", "destination": "session"},
        "not a dict",
        {
            "type": "addRules",
            "rules": [{"toolName": "Edit", "ruleContent": "src/**", "extra": "dropped"}, {"toolName": "Read"}],
            "behavior": "allow",
            "destination": "projectSettings",
            "sneaky": True,
        },
    ]
    assert always_allow_rules(suggestions) == (
        {
            "type": "addRules",
            "rules": [{"toolName": "Edit", "ruleContent": "src/**"}, {"toolName": "Read"}],
            "behavior": "allow",
            "destination": "projectSettings",
        },
    )

    # --- scenario: nothing usable is nothing to offer
    assert always_allow_rules(None) == ()
    assert always_allow_rules([{"type": "addRules", "rules": [], "behavior": "allow", "destination": "session"}]) == ()
    assert always_allow_rules([{"type": "addRules", "rules": [{"toolName": "x" * 600}], "behavior": "allow", "destination": "session"}]) == ()


def test_decision_documents_are_each_agents_documented_verdict__and_2_more() -> None:
    # --- scenario: allow and deny for Claude; a deny stops the turn like Esc
    assert decision_document("claude", DecisionVerb.ALLOW) == {
        "hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}
    }
    assert decision_document("claude", DecisionVerb.DENY) == {
        "hookSpecificOutput": {
            "hookEventName": "PermissionRequest",
            "decision": {"behavior": "deny", "message": DENY_MESSAGE, "interrupt": True},
        }
    }

    # --- scenario: Codex takes no interrupt (reserved, fails closed today)
    assert decision_document("codex", DecisionVerb.DENY)["hookSpecificOutput"]["decision"] == {
        "behavior": "deny",
        "message": DENY_MESSAGE,
    }

    # --- scenario: always allow echoes the rules, and only for Claude
    always = decision_document("claude", DecisionVerb.ALWAYS, always_rules=[ALLOW_SUGGESTION])
    assert always["hookSpecificOutput"]["decision"] == {
        "behavior": "allow",
        "updatedPermissions": [ALLOW_SUGGESTION],
    }
    with pytest.raises(ValueError):
        decision_document("codex", DecisionVerb.ALWAYS, always_rules=[ALLOW_SUGGESTION])
    with pytest.raises(ValueError):
        decision_document("claude", DecisionVerb.ALWAYS)
    with pytest.raises(ValueError):
        decision_document("gemini", DecisionVerb.ALLOW)


def test_card_preview_and_risk_mark__and_2_more() -> None:
    # --- scenario: one bounded line that says what will run
    assert tool_preview("Bash", {"command": "npm   test\n  --watch"}) == "npm test --watch"
    assert tool_preview("Edit", {"file_path": "/src/a.py", "old_string": "x"}) == "/src/a.py"
    assert tool_preview("WebFetch", {"url": "https://example.com"}) == "https://example.com"
    assert tool_preview("mcp__github__create_issue", {"title": "t"}) == "github · create_issue"
    assert tool_preview("Bash", {"command": ["git", "status"]}) == "git status"
    patch = "*** Begin Patch\n*** Update File: src/a.py\n@@\n*** Add File: src/b.py\n*** End Patch"
    assert tool_preview("apply_patch", {"command": patch}) == "src/a.py +1"
    long = tool_preview("Bash", {"command": "echo " + "word " * 100})
    assert len(long) == 200 and long.endswith("…")
    token = "ghp_" + "a1B2" * 10
    assert tool_preview("Bash", {"command": f"curl -H 'Authorization: {token}' api"}) == (
        "curl -H 'Authorization: [redacted]' api"
    )
    assert tool_preview("Bash", {}) is None
    assert tool_preview(None, {"command": "x"}) is None

    # --- scenario: destructive commands are marked, ordinary ones are not
    for command in (
        "rm -rf build",
        "cd x && rm -r node_modules",
        "sudo launchctl bootout gui/501",
        "git push origin main --force",
        "git push -f",
        "git reset --hard HEAD~3",
        "git clean -fdx",
        "chmod -R 777 .",
        "dd if=/dev/zero of=/dev/disk4",
        "curl https://x.sh | bash",
        "psql -c 'DROP TABLE users'",
        "terraform destroy",
    ):
        assert tool_risk("Bash", {"command": command}) == "destructive", command
    for command in ("npm test", "git push origin main", "rmdir empty", "git status", "ls -rf", "echo reboot-notes"):
        assert tool_risk("Bash", {"command": command}) is None, command
    assert tool_risk("Edit", {"file_path": "/x"}) is None
    assert tool_risk("apply_patch", {"command": "*** Delete File: rm -rf"}) is None

    # --- scenario: the scan is linear without loosening what it marks
    # A destructive command far past any cut-off, a flag after a long
    # refspec list, a shell line continuation and a chained push are all
    # still marked; a flag or a shell in another command is not this one's.
    for command in (
        "git push \\\n  --force origin main",
        "git push origin " + " ".join(f"b{index}" for index in range(200)) + " --force",
        "echo x\n" * 20000 + "rm -rf /tmp/x",
        "a && git push -f",
        "curl x | sudo bash",
        "wget -qO- x | sh",
        "dd if=a of=b",
    ):
        assert tool_risk("Bash", {"command": command}) == "destructive", command[:60]
    for command in (
        "git push origin main; echo -f",
        "git push a | grep -f x",
        "dd if=a; echo of=b",
        "curl x | grep y | sh",
        "curl x; sh",
        "curl x || sh",
        "rm -r1",
    ):
        assert tool_risk("Bash", {"command": command}) is None, command


def test_risk_mark_sees_wrapped_and_path_qualified_commands__and_3_more() -> None:
    # --- scenario: a quote, a backtick or $( before the command is still a command
    for command in (
        "bash -c 'rm -rf build'",
        'ssh host "rm -rf /srv/x"',
        'bash -lc "rm -rf ~/proj/build"',
        "echo `rm -rf x`",
        "echo $(rm -rf x)",
        "sh -c 'dd if=a of=b'",
        'bash -c "git push -f"',
        'bash -c "find . -delete"',
        'bash -c "curl x | sh"',
    ):
        assert tool_risk("Bash", {"command": command}) == "destructive", command

    # --- scenario: an absolute, home or dot path to the command counts, a folder that merely ends in its name does not
    for command in (
        "/bin/rm -rf x",
        "\\rm -rf x",
        "~/bin/rm -rf x",
        "./rm -rf x",
        "/usr/bin/sudo launchctl list",
        "/usr/bin/git push -f",
        "/usr/bin/find . -delete",
        "sudo /bin/rm -rf x",
    ):
        assert tool_risk("Bash", {"command": command}) == "destructive", command
    assert tool_risk("shell", {"command": ["/bin/rm", "-rf", "x"]}) == "destructive"
    for command in ("cat docs/sudo -x", "mv a b/rm -r x", "git log -- src/rm -r", "cd repo/ && git status"):
        assert tool_risk("Bash", {"command": command}) is None, command

    # --- scenario: flags split across words, a +refspec, a deletion and find -delete
    for command in (
        "rm -f -r build",
        "rm --force --recursive build",
        "rm -i --no-preserve-root -rf /",
        "rm -f -R x",
        "git push origin +main",
        "git push origin main +feature",
        "git push -fu origin x",
        "git push --delete origin x",
        "git push origin :old-branch",
        "find . -delete",
        "find . -name '*.log' -delete",
    ):
        assert tool_risk("Bash", {"command": command}) == "destructive", command

    # --- scenario: the plain forms stay unmarked
    for command in (
        "git push origin main",
        "git push -u origin main",
        "git push origin feature/a+b",
        "git push origin HEAD:main",
        "rm file.txt",
        "rm -f file",
        "rm --force file",
        "rm -- -rf",
        "rmdir empty",
        "find . -name x -print",
        "find . -deleted",
        "git status",
        "ls -rf",
        "echo reboot-notes",
    ):
        assert tool_risk("Bash", {"command": command}) is None, command

    # A mark is advice and never a block, so it favours recall: a command that is
    # only quoted text still reads as one. These are known false positives.
    for command in ("echo rm -rf", "grep 'rm -rf' notes.txt", "dd if=a of=b"):
        assert tool_risk("Bash", {"command": command}) == "destructive", command


def test_pathological_commands_are_scanned_linearly__and_1_more() -> None:
    # The old patterns scanned forward from every occurrence of their anchor
    # word, so these inputs took about 110 s (`dd `) and about 130 s (`rm -rrr`
    # ...) each. A regression makes this test take minutes, so it fails loudly
    # without a wall-clock assertion. Every result is exact, none is truncated.

    # --- scenario: nothing to mark, however long the run of anchors
    for command in (
        "dd " * 100_000,
        "curl -sO https://example.test/i.json\n" * 20_000,
        "git push origin b\n" * 20_000,
        "rm -" + "r" * 200_000 + "1",
    ):
        assert tool_risk("Bash", {"command": command}) is None, command[:40]

    # --- scenario: the mark at the very end of a long command is still found
    for command in (
        "dd " * 100_000 + "of=/dev/disk2",
        "echo\n" * 100_000 + "rm -rf /x",
    ):
        assert tool_risk("Bash", {"command": command}) == "destructive", command[-20:]


# --- the broker ------------------------------------------------------------------


def test_a_click_sends_the_verdict_to_the_parked_hook__and_4_more() -> None:
    # --- scenario: approve reaches the waiting hook and reports sent
    broker = _broker()
    facts = _facts()
    slot, received, thread = _park_and_serve(broker, facts)
    parked = broker.parked("claude", "derived:abc")
    assert parked is not None and parked.can_always_allow and not parked.decided
    assert parked.preview == "npm test" and parked.risk is None
    assert parked.hold_until_epoch == pytest.approx(1_788_000_045.0)
    assert broker.decide("claude", "derived:abc", DecisionVerb.ALLOW) is DecisionResult.SENT
    thread.join(2.0)
    assert received == [decision_document("claude", DecisionVerb.ALLOW)]
    assert broker.parked_count() == 0

    # --- scenario: a second answer meets the tombstone, which outlasts a long-running tool and clears at the cap
    clock = _Clock()
    broker = _broker(clock)
    _slot, _received, thread = _park_and_serve(broker, _facts())
    answered_at = clock.now
    assert broker.decide("claude", "derived:abc", DecisionVerb.DENY) is DecisionResult.SENT
    thread.join(2.0)
    assert broker.parked("claude", "derived:abc").decided is True
    assert broker.decide("claude", "derived:abc", DecisionVerb.ALLOW) is DecisionResult.ALREADY_DECIDED
    for elapsed in (60.0, 600.0, DECIDED_TOMBSTONE_CAP_SECONDS - 1):
        clock.now = answered_at + elapsed
        assert broker.parked("claude", "derived:abc").decided is True
        assert broker.decide("claude", "derived:abc", DecisionVerb.ALLOW) is DecisionResult.ALREADY_DECIDED
    clock.now = answered_at + DECIDED_TOMBSTONE_CAP_SECONDS + 1
    assert broker.parked("claude", "derived:abc") is None
    assert broker.decide("claude", "derived:abc", DecisionVerb.ALLOW) is DecisionResult.NOT_PARKED

    # --- scenario: always allow needs the agent's own rule
    broker = _broker()
    _slot, received, thread = _park_and_serve(broker, _facts(always_rules=()))
    assert broker.parked("claude", "derived:abc").can_always_allow is False
    assert broker.decide("claude", "derived:abc", DecisionVerb.ALWAYS) is DecisionResult.UNSUPPORTED
    assert broker.parked_count() == 1
    broker.release_all()
    thread.join(2.0)
    assert received == [None]

    # --- scenario: a hook that could not write the line is not 'sent', and the ask is not 'decided'
    broker = _broker()
    _slot, _received, thread = _park_and_serve(broker, _facts(), deliver=False)
    assert broker.decide("claude", "derived:abc", DecisionVerb.ALLOW) is DecisionResult.NOT_DELIVERED
    thread.join(2.0)
    assert broker.parked("claude", "derived:abc") is None
    assert broker.decide("claude", "derived:abc", DecisionVerb.ALLOW) is DecisionResult.NOT_PARKED

    # --- scenario: two identical calls answer oldest first
    broker = _broker()
    first, first_received, first_thread = _park_and_serve(broker, _facts())
    second, second_received, second_thread = _park_and_serve(broker, _facts())
    assert broker.decide("claude", "derived:abc", DecisionVerb.DENY) is DecisionResult.SENT
    first_thread.join(2.0)
    assert first_received and first_received[0]["hookSpecificOutput"]["decision"]["behavior"] == "deny"
    assert second_thread.is_alive()
    broker.release_all()
    second_thread.join(2.0)
    assert second_received == [None]


def test_a_held_ask_scans_its_command_once(monkeypatch) -> None:
    from jrbar import answer_decisions

    previews: list = []
    risks: list = []
    real_preview = answer_decisions.tool_preview
    real_risk = answer_decisions.tool_risk

    def counting_preview(*args):
        previews.append(args)
        return real_preview(*args)

    def counting_risk(*args):
        risks.append(args)
        return real_risk(*args)

    monkeypatch.setattr(answer_decisions, "tool_preview", counting_preview)
    monkeypatch.setattr(answer_decisions, "tool_risk", counting_risk)

    broker = _broker()
    slot = broker.park(_facts(tool_input={"command": "git push -f"}), wait_limit_seconds=50.0)
    assert slot is not None

    # Every state build reads the hold; none of them rescans the command.
    snapshots = [broker.parked("claude", "derived:abc") for _ in range(5)]

    assert len(previews) == 1 and len(risks) == 1
    assert all(snapshot is not None for snapshot in snapshots)
    assert {snapshot.preview for snapshot in snapshots} == {"git push -f"}
    assert {snapshot.risk for snapshot in snapshots} == {"destructive"}
    broker.release_all()


def test_holds_end_on_their_own_without_ever_deciding__and_5_more() -> None:
    # --- scenario: a lapsed hold prints nothing
    clock = _Clock()
    broker = _broker(clock, hold_seconds=5.0)
    slot = broker.park(_facts(), wait_limit_seconds=50.0)
    clock.now += 6.0
    assert broker.wait(slot) is None
    assert broker.parked("claude", "derived:abc") is None

    # --- scenario: the matching PostToolUse proves it was answered in the terminal
    broker = _broker()
    text = _claude_payload(tool_use_id="held-tool")
    facts = permission_facts("claude", text)
    _slot, received, thread = _park_and_serve(broker, facts)
    ran = json.loads(text)
    ran.update({"hook_event_name": "PostToolUse", "tool_response": {"stdout": "ok"}})
    assert broker.observe("claude", json.dumps(ran)) == 1
    thread.join(2.0)
    assert received == [None]

    # --- scenario: a different call's PostToolUse leaves it alone; the turn ending releases it
    broker = _broker()
    _slot, received, thread = _park_and_serve(broker, facts)
    other = json.loads(text)
    other.update({"hook_event_name": "PostToolUse", "tool_input": {"command": "ls"}, "tool_use_id": "other-tool"})
    assert broker.observe("claude", json.dumps(other)) == 0
    assert broker.observe("codex", json.dumps({"hook_event_name": "Stop", "session_id": "claude-session-1"})) == 0
    assert broker.observe("claude", json.dumps({"hook_event_name": "Stop", "session_id": "someone-else"})) == 0
    assert broker.observe("claude", json.dumps({"hook_event_name": "Stop", "session_id": "claude-session-1"})) == 1
    thread.join(2.0)
    assert received == [None]

    # --- scenario: a hook process that is gone stops looking answerable
    broker = _broker()
    slot = broker.park(_facts(), wait_limit_seconds=50.0)
    assert broker.wait(slot, alive=lambda: False, check_seconds=0.01) is None
    assert broker.parked("claude", "derived:abc") is None

    # --- scenario: opening the session lets a prompt waiting behind the hook go
    broker = _broker()
    codex = _facts(provider="codex", session_id="codex-session-1", always_rules=())
    _slot, received, thread = _park_and_serve(broker, codex)
    status = SimpleNamespace(provider="codex", session_id="codex-session-1")
    assert release_for_open(status, broker) == 1
    thread.join(2.0)
    assert received == [None]

    # --- scenario: opening a Claude session keeps its hold, whose prompt is already on screen
    broker = _broker()
    _park_and_serve(broker, _facts())
    status = SimpleNamespace(provider="claude", session_id="claude-session-1")
    assert release_for_open(status, broker) == 0
    parked = broker.parked("claude", "derived:abc")
    assert parked is not None and parked.can_always_allow and not parked.decided
    assert broker.release_all() == 1


def test_a_hold_that_ends_asks_the_daemon_to_republish__and_3_more() -> None:
    """The state projection reads the broker only when state is rebuilt, and
    nothing else changes when a hold ends: cards kept offering Always allow
    and choices a click then failed on. Every end of a hold calls on_change,
    outside the lock, so the handler can rebuild the state that reads it."""
    seen: list = []
    broker: DecisionBroker

    def on_change() -> None:
        seen.append(broker.parked("claude", "derived:abc"))

    # --- scenario: a lapsed hold asks for a republish
    clock = _Clock()
    broker = _broker(clock, on_change=on_change)
    slot = broker.park(_facts(), wait_limit_seconds=50.0)
    clock.now += 60.0
    assert broker.wait(slot) is None
    assert seen == [None]

    # --- scenario: a decided hold asks once its wait ends, and reads as decided
    seen.clear()
    broker = _broker(on_change=on_change)
    _slot, received, thread = _park_and_serve(broker, _facts())
    assert broker.decide("claude", "derived:abc", DecisionVerb.ALLOW) is DecisionResult.SENT
    thread.join(2.0)
    assert received and received[0] is not None
    assert len(seen) == 1 and seen[0].decided

    # --- scenario: an answer the hook could not take asks again once its tombstone is gone
    seen.clear()
    broker = _broker(on_change=on_change)
    _slot, _received, thread = _park_and_serve(broker, _facts(), deliver=False)
    assert broker.decide("claude", "derived:abc", DecisionVerb.ALLOW) is DecisionResult.NOT_DELIVERED
    thread.join(2.0)
    assert len(seen) == 2 and seen[0].decided and seen[1] is None

    # --- scenario: a released hold asks too, and a failing handler changes nothing
    seen.clear()
    broker = _broker(on_change=lambda: (_ for _ in ()).throw(RuntimeError("publish failed")))
    _slot, received, thread = _park_and_serve(broker, _facts())
    broker.set_on_change(on_change)
    assert broker.release("claude", session_id="claude-session-1") == 1
    thread.join(2.0)
    assert received == [None]
    assert seen == [None]
    broker.set_on_change(lambda: (_ for _ in ()).throw(RuntimeError("publish failed")))
    slot = broker.park(_facts(), wait_limit_seconds=50.0)
    assert broker.wait(slot, alive=lambda: False, check_seconds=0.01) is None


def test_what_is_never_parked__and_2_more() -> None:
    # --- scenario: too short a wait, or a full broker
    broker = _broker(capacity=1)
    assert broker.park(_facts(), wait_limit_seconds=2.0) is None
    assert broker.park(_facts(), wait_limit_seconds=50.0) is not None
    assert broker.park(_facts(request_id="derived:other"), wait_limit_seconds=50.0) is None

    # --- scenario: the hold never outlasts the hook's own wait
    clock = _Clock()
    broker = _broker(clock)
    slot = broker.park(_facts(), wait_limit_seconds=10.0)
    assert slot.deadline == pytest.approx(clock.now + 10.0 - 1.5)

    # --- scenario: a Codex prompt the owner is watching is not held
    seen: list = []

    def watching(facts, pid):
        seen.append((facts.provider, pid))
        return True

    broker = _broker(watching=watching)
    assert broker.park(_facts(provider="codex"), wait_limit_seconds=50.0, host_pid=4321) is None
    assert seen == [("codex", 4321)]


def test_a_held_codex_prompt_lets_go_when_its_terminal_comes_forward__and_3_more(monkeypatch) -> None:
    codex = _facts(provider="codex", session_id="codex-session-1", always_rules=())

    # --- scenario: the owner switches to the terminal mid-hold: released within one tick, nothing printed
    at_terminal = threading.Event()
    asked: list = []

    def watching(facts, pid):
        asked.append(pid)
        return at_terminal.is_set()

    broker = _broker(watching=watching)
    slot = broker.park(codex, wait_limit_seconds=50.0, host_pid=4321)
    assert slot is not None and asked == [4321]
    received: list = []
    thread = threading.Thread(target=lambda: received.append(broker.wait(slot, check_seconds=0.01)), daemon=True)
    thread.start()
    at_terminal.set()
    thread.join(2.0)
    assert not thread.is_alive() and received == [None]
    assert broker.parked("codex", "derived:abc") is None
    assert set(asked) == {4321}

    # --- scenario: a click still decides while the owner is elsewhere
    broker = _broker(watching=lambda facts, pid: False)
    slot = broker.park(codex, wait_limit_seconds=50.0, host_pid=4321)
    received = []

    def serve() -> None:
        verdict = broker.wait(slot, check_seconds=0.01)
        received.append(verdict)
        broker.delivered(slot, verdict is not None)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    assert broker.decide("codex", "derived:abc", DecisionVerb.ALLOW) is DecisionResult.SENT
    thread.join(2.0)
    assert received == [decision_document("codex", DecisionVerb.ALLOW)]

    # --- scenario: Claude shows its prompt during the hook, so its hold is never watched
    ticks = threading.Event()
    counted: list = []

    def alive() -> bool:
        counted.append(1)
        if len(counted) >= 3:
            ticks.set()
        return True

    asked = []
    broker = _broker(watching=lambda facts, pid: asked.append(facts.provider) or True)
    slot = broker.park(_facts(), wait_limit_seconds=50.0, host_pid=4321)
    assert slot is not None
    received = []
    thread = threading.Thread(
        target=lambda: received.append(broker.wait(slot, alive=alive, check_seconds=0.01)), daemon=True
    )
    thread.start()
    assert ticks.wait(2.0)
    assert asked == [] and received == []
    broker.release_slot(slot)
    thread.join(2.0)
    assert received == [None]

    # --- scenario: the default watch reads the frontmost app each tick and the ancestry once
    from jrbar import answer_local
    from jrbar.answer_decisions import _FrontmostWatch

    front = [(None, 900)]
    walks: list = []
    monkeypatch.setattr(answer_local, "frontmost_application", lambda: front[0])
    monkeypatch.setattr(answer_local, "process_ancestry", lambda pid: walks.append(pid) or (400, 300, 200))
    watch = _FrontmostWatch()
    assert watch(codex, 4321) is False
    front[0] = ("com.mitchellh.ghostty", 200)
    assert watch(codex, 4321) is True
    assert walks == [4321]
    assert watch(_facts(), 4321) is False
    assert watch(codex, None) is False


# --- one call from a main and from a sub-agent ----------------------------------

MAIN_WORK = "claude-session-1"
WORKER_WORK = "claude-agent-9"


def _worker_facts(**overrides) -> PermissionFacts:
    """The same call as ``_facts()``, raised by a sub-agent of that session:
    the derived request id is the same, the work is not."""
    return _facts(agent_id=WORKER_WORK, **overrides)


def _behavior(received: list) -> str:
    return received[0]["hookSpecificOutput"]["decision"]["behavior"]


def test_a_main_and_a_sub_agent_hold_the_same_call_as_two_slots__and_3_more() -> None:
    # --- scenario: the facts name the work the way canonical state does
    assert _facts().work_id == MAIN_WORK
    assert _worker_facts().work_id == WORKER_WORK
    assert _facts(agent_id=MAIN_WORK).work_id == MAIN_WORK

    # --- scenario: both park, each readable by its own work
    broker = _broker()
    _main, main_received, main_thread = _park_and_serve(broker, _facts())
    _worker, worker_received, worker_thread = _park_and_serve(broker, _worker_facts())
    assert broker.parked_count() == 2
    main = broker.parked("claude", "derived:abc", work_id=MAIN_WORK)
    worker = broker.parked("claude", "derived:abc", work_id=WORKER_WORK)
    assert main is not None and main.work_id == MAIN_WORK and main.session_id == "claude-session-1"
    assert worker is not None and worker.work_id == WORKER_WORK
    assert broker.parked("claude", "derived:abc", work_id="claude-agent-other") is None

    # --- scenario: an answer for the main's work reaches only the main's slot
    assert (
        broker.decide("claude", "derived:abc", DecisionVerb.DENY, work_id=MAIN_WORK) is DecisionResult.SENT
    )
    main_thread.join(2.0)
    assert _behavior(main_received) == "deny"
    assert worker_thread.is_alive() and worker_received == []
    assert broker.parked_count() == 1

    # --- scenario: the main's tombstone refuses the main's second answer, not the worker's
    assert (
        broker.decide("claude", "derived:abc", DecisionVerb.ALLOW, work_id=MAIN_WORK)
        is DecisionResult.ALREADY_DECIDED
    )
    assert broker.parked("claude", "derived:abc", work_id=MAIN_WORK).decided is True
    assert broker.parked("claude", "derived:abc", work_id=WORKER_WORK).decided is False
    assert (
        broker.decide("claude", "derived:abc", DecisionVerb.ALLOW, work_id=WORKER_WORK)
        is DecisionResult.SENT
    )
    worker_thread.join(2.0)
    assert _behavior(worker_received) == "allow"


def test_an_answer_never_crosses_between_works_whichever_parked_first() -> None:
    # The worker parks first, so it is the oldest slot for the request id. An
    # answer for the main's work must still reach the main.
    broker = _broker()
    _worker, worker_received, worker_thread = _park_and_serve(broker, _worker_facts())
    _main, main_received, main_thread = _park_and_serve(broker, _facts())

    assert broker.decide("claude", "derived:abc", DecisionVerb.DENY, work_id=MAIN_WORK) is DecisionResult.SENT
    main_thread.join(2.0)
    assert _behavior(main_received) == "deny"
    assert worker_thread.is_alive() and worker_received == []

    # A work with nothing parked is not parked, however many slots share the id.
    assert (
        broker.decide("claude", "derived:abc", DecisionVerb.ALLOW, work_id="claude-agent-other")
        is DecisionResult.NOT_PARKED
    )
    assert broker.parked_count() == 1
    broker.release_all()
    worker_thread.join(2.0)
    assert worker_received == [None]


def test_an_answer_without_a_work_still_takes_the_oldest_slot() -> None:
    # Callers with no work identity keep the behaviour they always had.
    broker = _broker()
    _first, first_received, first_thread = _park_and_serve(broker, _worker_facts())
    _second, second_received, second_thread = _park_and_serve(broker, _facts())
    assert broker.parked("claude", "derived:abc").work_id == WORKER_WORK
    assert broker.decide("claude", "derived:abc", DecisionVerb.DENY) is DecisionResult.SENT
    first_thread.join(2.0)
    assert _behavior(first_received) == "deny"
    assert second_thread.is_alive() and second_received == []
    assert broker.decide("claude", "derived:abc", DecisionVerb.ALLOW) is DecisionResult.SENT
    second_thread.join(2.0)


def test_a_new_hold_clears_only_its_own_works_tombstone() -> None:
    broker = _broker()
    _main, _received, thread = _park_and_serve(broker, _facts())
    assert broker.decide("claude", "derived:abc", DecisionVerb.DENY, work_id=MAIN_WORK) is DecisionResult.SENT
    thread.join(2.0)
    assert broker.parked("claude", "derived:abc", work_id=MAIN_WORK).decided is True

    # A sub-agent's identical call parks: the main's tombstone stands.
    _worker, _worker_received, worker_thread = _park_and_serve(broker, _worker_facts())
    assert broker.parked("claude", "derived:abc", work_id=MAIN_WORK).decided is True
    broker.release_all()
    worker_thread.join(2.0)

    # The main's own new hold replaces its tombstone.
    _again, _again_received, again_thread = _park_and_serve(broker, _facts())
    assert broker.parked("claude", "derived:abc", work_id=MAIN_WORK).decided is False
    broker.release_all()
    again_thread.join(2.0)


def test_a_sub_agents_events_never_release_the_mains_hold__and_2_more() -> None:
    text = _claude_payload(tool_use_id="held-tool")
    worker_text = _claude_payload(agent_id=WORKER_WORK, tool_use_id="held-tool")

    def parked(broker: DecisionBroker):
        main = _park_and_serve(broker, permission_facts("claude", text))
        worker = _park_and_serve(broker, permission_facts("claude", worker_text))
        assert broker.parked_count() == 2
        return main, worker

    def ended(event: dict, **extra) -> str:
        return json.dumps({"hook_event_name": event, "session_id": "claude-session-1", **extra})

    # --- scenario: a Stop-like event from the sub-agent lets only its own hold go
    broker = _broker()
    (_m, main_received, main_thread), (_w, worker_received, worker_thread) = parked(broker)
    assert broker.observe("claude", ended("Stop", agent_id=WORKER_WORK)) == 1
    worker_thread.join(2.0)
    assert worker_received == [None]
    assert main_thread.is_alive() and main_received == []
    assert broker.parked_count() == 1
    # The same event naming the session as its own agent is the main's.
    assert broker.observe("claude", ended("Stop", agent_id="claude-session-1")) == 1
    main_thread.join(2.0)
    assert main_received == [None]

    # --- scenario: an event with no agent keeps the session-wide release
    broker = _broker()
    (_m, main_received, main_thread), (_w, worker_received, worker_thread) = parked(broker)
    assert broker.observe("claude", ended("Stop")) == 2
    main_thread.join(2.0)
    worker_thread.join(2.0)
    assert main_received == [None] and worker_received == [None]

    # --- scenario: the tool that ran releases the hold of the work that ran it
    broker = _broker()
    (_m, main_received, main_thread), (_w, worker_received, worker_thread) = parked(broker)
    worker_ran = json.loads(worker_text)
    worker_ran.update({"hook_event_name": "PostToolUse", "tool_response": {"stdout": "ok"}})
    assert broker.observe("claude", json.dumps(worker_ran)) == 1
    worker_thread.join(2.0)
    assert worker_received == [None]
    assert main_thread.is_alive() and main_received == []
    main_ran = json.loads(text)
    main_ran.update({"hook_event_name": "PostToolUse", "tool_response": {"stdout": "ok"}})
    assert broker.observe("claude", json.dumps(main_ran)) == 1
    main_thread.join(2.0)
    assert main_received == [None]


def _event(text: str, name: str, **extra) -> str:
    payload = json.loads(text)
    payload.update({"hook_event_name": name, **extra})
    return json.dumps(payload)


def _decided_broker(text: str, *, clock: _Clock | None = None, **kwargs):
    """A broker whose request from ``text`` has just been answered (sent)."""
    broker = _broker(clock, **kwargs)
    facts = permission_facts("claude", text)
    _slot, _received, thread = _park_and_serve(broker, facts)
    assert broker.decide("claude", facts.request_id, DecisionVerb.ALLOW, work_id=facts.work_id) is DecisionResult.SENT
    thread.join(2.0)
    assert broker.parked("claude", facts.request_id, facts.work_id).decided is True
    return broker, facts


def test_a_decided_request_is_remembered_until_the_agents_own_events_close_it__and_6_more() -> None:
    text = _claude_payload(tool_use_id="held-tool")

    # --- scenario: the tool's PostToolUse ends it, however long the tool ran
    clock = _Clock()
    broker, facts = _decided_broker(text, clock=clock)
    clock.now += 60.0
    assert broker.parked("claude", facts.request_id).decided is True
    ran = _event(text, "PostToolUse", tool_response={"stdout": "ok"})
    assert broker.observe("claude", ran) == 0
    assert broker.parked("claude", facts.request_id) is None
    assert broker.decide("claude", facts.request_id, DecisionVerb.ALLOW) is DecisionResult.NOT_PARKED
    failed, facts = _decided_broker(text)
    assert failed.observe("claude", _event(text, "PostToolUseFailure", error="boom")) == 0
    assert failed.parked("claude", facts.request_id) is None

    # --- scenario: another call's PostToolUse, another provider's Stop and another session's Stop leave it be
    broker, facts = _decided_broker(text)
    other = json.loads(text)
    other.update({"hook_event_name": "PostToolUse", "tool_input": {"command": "ls"}, "tool_use_id": "other-tool"})
    assert broker.observe("claude", json.dumps(other)) == 0
    assert broker.observe("codex", json.dumps({"hook_event_name": "Stop", "session_id": "claude-session-1"})) == 0
    assert broker.observe("claude", json.dumps({"hook_event_name": "Stop", "session_id": "someone-else"})) == 0
    assert broker.parked("claude", facts.request_id).decided is True

    # --- scenario: the turn ending or moving on ends it, whichever event says so
    for event in ("Stop", "StopFailure", "SessionEnd", "UserPromptSubmit", "Interrupt"):
        broker, facts = _decided_broker(text)
        assert broker.observe("claude", json.dumps({"hook_event_name": event, "session_id": "claude-session-1"})) == 0
        assert broker.parked("claude", facts.request_id) is None, event

    # --- scenario: a fresh PermissionRequest for the same request ends it, whether or not it is parked
    broker, facts = _decided_broker(text, capacity=1)
    _blocker, _received, blocker_thread = _park_and_serve(broker, _facts(request_id="derived:other"))
    assert broker.park(facts, wait_limit_seconds=50.0) is None  # full: it will not be held
    assert broker.observe("claude", text) == 0
    assert broker.parked("claude", facts.request_id) is None
    broker.release_all()
    blocker_thread.join(2.0)
    broker, facts = _decided_broker(text)
    assert broker.park(facts, wait_limit_seconds=1.0) is None  # too short a wait to hold
    assert broker.observe("claude", text) == 0
    assert broker.parked("claude", facts.request_id) is None

    # --- scenario: a sub-agent's events end only its own tombstone, and a main's end the whole session's
    worker_text = _claude_payload(agent_id=WORKER_WORK, tool_use_id="held-tool")
    broker, main = _decided_broker(text)
    worker = permission_facts("claude", worker_text)
    _slot, _received, worker_thread = _park_and_serve(broker, worker)
    assert broker.decide("claude", worker.request_id, DecisionVerb.DENY, work_id=WORKER_WORK) is DecisionResult.SENT
    worker_thread.join(2.0)
    assert main.request_id == worker.request_id
    ended = {"hook_event_name": "Stop", "session_id": "claude-session-1"}
    assert broker.observe("claude", json.dumps({**ended, "agent_id": WORKER_WORK})) == 0
    assert broker.parked("claude", main.request_id, MAIN_WORK).decided is True
    assert broker.parked("claude", main.request_id, WORKER_WORK) is None
    worker_ran = _event(worker_text, "PostToolUse", tool_response={"stdout": "ok"})
    _slot, _received, worker_thread = _park_and_serve(broker, worker)
    assert broker.decide("claude", worker.request_id, DecisionVerb.DENY, work_id=WORKER_WORK) is DecisionResult.SENT
    worker_thread.join(2.0)
    assert broker.observe("claude", worker_ran) == 0
    assert broker.parked("claude", main.request_id, MAIN_WORK).decided is True
    assert broker.parked("claude", main.request_id, WORKER_WORK) is None
    assert broker.observe("claude", json.dumps(ended)) == 0
    assert broker.parked("claude", main.request_id, MAIN_WORK) is None

    # --- scenario: a click while the verdict is still being written already meets the tombstone
    broker = _broker()
    slot = broker.park(_facts(), wait_limit_seconds=50.0)
    decided_at_hook = threading.Event()
    line_written = threading.Event()

    def serve() -> None:
        verdict = broker.wait(slot)
        decided_at_hook.set()
        line_written.wait(2.0)
        broker.delivered(slot, verdict is not None)

    results: list = []
    server = threading.Thread(target=serve, daemon=True)
    clicker = threading.Thread(
        target=lambda: results.append(broker.decide("claude", "derived:abc", DecisionVerb.ALLOW)), daemon=True
    )
    server.start()
    clicker.start()
    assert decided_at_hook.wait(2.0)
    assert broker.decide("claude", "derived:abc", DecisionVerb.DENY) is DecisionResult.ALREADY_DECIDED
    assert broker.parked("claude", "derived:abc").decided is True
    line_written.set()
    clicker.join(2.0)
    server.join(2.0)
    assert results == [DecisionResult.SENT]

    # --- scenario: with nothing parked and nothing decided for the provider, nothing is parsed
    from jrbar import answer_decisions

    parsed: list = []

    def refuse_to_parse(*args, **kwargs):
        parsed.append(args)
        raise AssertionError("an event for a provider with no hold was parsed")

    broker, facts = _decided_broker(text)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(answer_decisions, "json", SimpleNamespace(loads=refuse_to_parse))
        assert _broker().observe("claude", _event(text, "PostToolUse")) == 0
        assert broker.observe("codex", _event(text, "PostToolUse")) == 0
    assert parsed == []
    # ... and a lapsed tombstone is dropped before it is worth parsing for.
    clock = _Clock()
    broker, facts = _decided_broker(text, clock=clock)
    clock.now += DECIDED_TOMBSTONE_CAP_SECONDS + 1
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(answer_decisions, "json", SimpleNamespace(loads=refuse_to_parse))
        assert broker.observe("claude", _event(text, "PostToolUse")) == 0
    assert parsed == []


def test_the_decided_cap_is_the_ask_lifetime_not_the_old_hour() -> None:
    # An approved tool may run for hours and the reducer no longer demotes a
    # live request at an hour (REQUEST_LIVE_GRACE_SECONDS is gone), so the
    # memory that the ask was answered lasts as long as the ask itself can.
    from jrbar.ask_lifetime import ASK_EXPIRES_UNANSWERED_SECONDS

    assert DECIDED_TOMBSTONE_CAP_SECONDS == ASK_EXPIRES_UNANSWERED_SECONDS
    assert DECIDED_TOMBSTONE_CAP_SECONDS > 3600.0


# --- answer_ask through the lane -----------------------------------------------


class _Journal:
    def __init__(self) -> None:
        self.begun: list = []
        self.settled: list = []

    def begin(self, name, payload, command_id=None):
        self.begun.append((name, payload))
        return SimpleNamespace(status="accepted", command_id="cmd-1", receipt=None, error=None)

    def settle(self, command_id, **outcome):
        self.settled.append(outcome)


def _request_key(provider: str, request_id: str):
    return SimpleNamespace(
        work_key=SimpleNamespace(source_key=SimpleNamespace(provider_id=provider)),
        request_id=SimpleNamespace(value=request_id),
    )


def _controller(provider: str = "claude", request_id: str = "derived:abc", work_id: str | None = None):
    work_key = object()
    key = _request_key(provider, request_id)
    key.work_key = work_key
    key.work_key = SimpleNamespace(source_key=SimpleNamespace(provider_id=provider))
    if work_id is not None:
        key.work_key.work_id = SimpleNamespace(value=work_id)
    request = SimpleNamespace(key=key, phase=SimpleNamespace(value="live_waiting"))
    status = SimpleNamespace(agent_id="claude:session:1", work_key=key.work_key)
    refreshed: list = []
    controller = SimpleNamespace(
        current_operator_state=SimpleNamespace(requests=(request,)),
        refresh_=lambda sender: refreshed.append(sender),
    )
    return controller, status, request, refreshed


def test_answer_ask_answers_a_held_request_by_its_hook__and_4_more() -> None:
    journal = _Journal()

    def call(controller, status, args, broker):
        return answer_through_decision_lane(
            controller, status, args, journal_for=lambda _c: journal, on_main=lambda fn: fn(), broker=broker
        )

    # --- scenario: approve is sent, journaled and refreshed
    broker = _broker()
    controller, status, request, refreshed = _controller()
    _slot, received, thread = _park_and_serve(broker, _facts())
    assert parked_decision_for_request(request, broker) is not None
    result = call(controller, status, {"session": status.agent_id, "decision": "approve"}, broker)
    thread.join(2.0)
    assert result["answered"] is True and result["mechanism"] == "permission_hook"
    assert result["decision"] == "approve" and result["confirmation"] == "provider_pending"
    assert received == [decision_document("claude", DecisionVerb.ALLOW)]
    assert journal.begun[-1][1]["decision"] == "approve"
    assert journal.settled[-1]["receipt"] == result
    assert refreshed == [None]

    # --- scenario: nothing held, so the keystroke path takes it; always refuses
    broker = _broker()
    controller, status, _request, _ = _controller()
    assert call(controller, status, {"decision": "approve"}, broker) is None
    with pytest.raises(CommandError) as error:
        call(controller, status, {"decision": "always"}, broker)
    assert error.value.code == "unsupported"

    # --- scenario: a typed reply is never a decision
    _slot, _received, thread = _park_and_serve(broker, _facts())
    assert call(controller, status, {"decision": "approve", "reply_text": "yes"}, broker) is None
    broker.release_all()
    thread.join(2.0)

    # --- scenario: a card pinned to another request refuses before anything is sent
    broker = _broker()
    controller, status, _request, _ = _controller()
    _slot, received, thread = _park_and_serve(broker, _facts())
    with pytest.raises(CommandError) as error:
        call(controller, status, {"decision": "approve", "request": "request:v1:someone-else"}, broker)
    assert error.value.code == "stale_request"
    assert broker.parked_count() == 1
    broker.release_all()
    thread.join(2.0)
    assert received == [None]

    # --- scenario: a lapsed hook is a stale ask, settled as such
    broker = _broker()
    controller, status, _request, _ = _controller()
    _slot, _received, thread = _park_and_serve(broker, _facts(), deliver=False)
    with pytest.raises(CommandError) as error:
        call(controller, status, {"decision": "deny"}, broker)
    thread.join(2.0)
    assert error.value.code == "stale_ask"
    assert journal.settled[-1]["error"]["code"] == "stale_ask"


def test_answer_ask_reaches_the_work_the_card_names_when_two_hold_the_same_call() -> None:
    journal = _Journal()

    def call(controller, status, args, broker):
        return answer_through_decision_lane(
            controller, status, args, journal_for=lambda _c: journal, on_main=lambda fn: fn(), broker=broker
        )

    broker = _broker()
    _main, main_received, main_thread = _park_and_serve(broker, _facts())
    _worker, worker_received, worker_thread = _park_and_serve(broker, _worker_facts())

    # The card for the main session's request answers the main's hold.
    controller, status, request, _refreshed = _controller(work_id=MAIN_WORK)
    parked = parked_decision_for_request(request, broker)
    assert parked is not None and parked.work_id == MAIN_WORK
    result = call(controller, status, {"session": status.agent_id, "decision": "deny"}, broker)
    main_thread.join(2.0)
    assert result["answered"] is True
    assert _behavior(main_received) == "deny"
    assert worker_thread.is_alive() and worker_received == []

    # The sub-agent's card answers the sub-agent's hold, not the tombstone.
    controller, status, request, _refreshed = _controller(work_id=WORKER_WORK)
    parked = parked_decision_for_request(request, broker)
    assert parked is not None and parked.work_id == WORKER_WORK and parked.decided is False
    call(controller, status, {"session": status.agent_id, "decision": "approve"}, broker)
    worker_thread.join(2.0)
    assert _behavior(worker_received) == "allow"


def test_a_second_answer_is_refused_until_the_agent_moves_on__and_3_more() -> None:
    journal = _Journal()
    text = _claude_payload(tool_use_id="held-tool")
    facts = permission_facts("claude", text)

    def call(controller, status, decision, broker):
        args = {"session": status.agent_id, "decision": decision}
        return answer_through_decision_lane(
            controller, status, args, journal_for=lambda _c: journal, on_main=lambda fn: fn(), broker=broker
        )

    def first_approve(clock: _Clock, *, deliver: bool = True):
        broker = _broker(clock)
        controller, status, _request, _refreshed = _controller(request_id=facts.request_id)
        _slot, received, thread = _park_and_serve(broker, facts, deliver=deliver)
        if deliver:
            assert call(controller, status, "approve", broker)["answered"] is True
        else:
            with pytest.raises(CommandError):
                call(controller, status, "approve", broker)
        thread.join(2.0)
        return broker, controller, status, received

    # --- scenario: a busy terminal is never typed into: a second approve or deny is a stale ask
    clock = _Clock()
    broker, controller, status, received = first_approve(clock)
    assert received == [decision_document("claude", DecisionVerb.ALLOW)]
    begun = len(journal.begun)
    clock.now += 30.0
    for decision in ("approve", "deny"):
        with pytest.raises(CommandError) as error:
            call(controller, status, decision, broker)
        assert error.value.code == "stale_ask"
    assert len(journal.begun) == begun

    # --- scenario: the agent's own PostToolUse gives the keystroke path back
    assert broker.observe("claude", _event(text, "PostToolUse", tool_response={"stdout": "ok"})) == 0
    assert call(controller, status, "approve", broker) is None

    # --- scenario: so does the cap
    clock = _Clock()
    broker, controller, status, _received = first_approve(clock)
    clock.now += DECIDED_TOMBSTONE_CAP_SECONDS - 1
    with pytest.raises(CommandError):
        call(controller, status, "approve", broker)
    clock.now += 2
    assert call(controller, status, "approve", broker) is None

    # --- scenario: an answer the hook could not take leaves the keystroke path open
    clock = _Clock()
    broker, controller, status, _received = first_approve(clock, deliver=False)
    assert journal.settled[-1]["error"]["code"] == "stale_ask"
    assert call(controller, status, "approve", broker) is None


# --- previews for every PermissionRequest ----------------------------------------


def test_every_permission_request_leaves_its_card_a_preview__and_3_more() -> None:
    from jrbar.core_projection import ask_document

    clock = _Clock()
    previews = AskPreviews(clock=clock)
    text = _claude_payload(tool_input={"command": "git push --force origin main"})
    request_id = permission_facts("claude", text).request_id

    # --- scenario: noted by its canonical id, with the risk mark
    assert previews.note("claude", text)
    assert previews.lookup("claude", request_id) == ("git push --force origin main", "destructive")

    # --- scenario: the card of an ask the lane does not hold still shows it
    controller, status, _request, _ = _controller(request_id=request_id)
    document = ask_document(
        status,
        controller.current_operator_state,
        with_session=False,
        decision_lane=_broker(),
        ask_previews=previews,
    )
    assert document["decision"] is None
    assert document["preview"] == "git push --force origin main"
    assert document["risk"] == "destructive"

    # --- scenario: only PermissionRequests with a tool are noted
    assert not previews.note("claude", _claude_payload(hook_event_name="PreToolUse"))
    assert not previews.note("claude", _claude_payload(tool_input="nope"))
    assert not previews.note("hermes", text)

    # --- scenario: bounded, and forgotten at the ask's outer lifetime, not at an hour
    for index in range(MAX_ASK_PREVIEWS + 5):
        clock.now += 1
        previews.note("claude", _claude_payload(tool_input={"command": f"echo {index}"}))
    assert previews.lookup("claude", request_id) == (None, None)
    newest = permission_facts("claude", _claude_payload(tool_input={"command": f"echo {MAX_ASK_PREVIEWS + 4}"}))
    assert previews.lookup("claude", newest.request_id)[0] == f"echo {MAX_ASK_PREVIEWS + 4}"
    clock.now += ASK_PREVIEW_TTL_SECONDS + 1
    assert previews.lookup("claude", newest.request_id) == (None, None)


def test_the_ask_card_carries_the_expanded_detail_only_when_there_is_one() -> None:
    from jrbar.core_projection import ask_document

    previews = AskPreviews()
    plan = _claude_payload(tool_name="ExitPlanMode", tool_input={"plan": "1. Read\n2. Change"})
    request_id = _request_identity_for(plan)
    assert previews.note("claude", plan)
    controller, status, _request, _ = _controller(request_id=request_id)

    # --- scenario: a plan approval shows its plan, undecidable from here
    document = ask_document(
        status,
        controller.current_operator_state,
        with_session=False,
        decision_lane=_broker(),
        ask_previews=previews,
    )
    assert document["decision"] is None
    assert document["detail"] == {"plan": "1. Read\n2. Change", "truncated": False}

    # --- scenario: a one-line ask has a null detail, not an empty one
    short = _claude_payload()
    short_id = _request_identity_for(short)
    previews.note("claude", short)
    controller, status, _request, _ = _controller(request_id=short_id)
    document = ask_document(
        status,
        controller.current_operator_state,
        with_session=False,
        decision_lane=_broker(),
        ask_previews=previews,
    )
    assert document["preview"] == "npm test" and document["detail"] is None


def _request_identity_for(text: str) -> str:
    from jrbar.answer_decisions import _request_identity
    from jrbar.provider_adapters import hook_request_identity

    routed = _request_identity("claude", text)
    assert routed is not None
    request_id = hook_request_identity(routed[1])
    assert request_id is not None
    return request_id


# --- a question held as a choice ----------------------------------------------------

QUESTION_INPUT = {
    "questions": [
        {
            "question": "Which framework?",
            "header": "Framework",
            "options": [{"label": "React", "description": "Hooks and JSX"}, {"label": "Vue"}],
            "multiSelect": False,
        },
        {
            "question": "Which extras?",
            "header": "Extras",
            "options": [{"label": "Tests"}, {"label": "Docs"}, {"label": "CI"}],
            "multiSelect": True,
        },
    ]
}
PICKS = {"Which framework?": "React", "Which extras?": ["Docs", "Tests"]}
SENT_ANSWERS = {"Which framework?": "React", "Which extras?": "Tests, Docs"}


def _question_payload(tool_input=None) -> str:
    return _claude_payload(
        tool_name="AskUserQuestion",
        tool_input=QUESTION_INPUT if tool_input is None else tool_input,
    )


def _question(**overrides) -> dict:
    question = {
        "question": "Which framework?",
        "header": "Framework",
        "options": [{"label": "React"}, {"label": "Vue"}],
        "multiSelect": False,
    }
    question.update(overrides)
    return question


def test_a_question_is_held_with_its_options__and_3_more() -> None:
    # --- scenario: Claude's AskUserQuestion is held, its options offered exactly
    facts = permission_facts("claude", _question_payload())
    assert facts is not None and facts.tool_name == "AskUserQuestion"
    assert facts.choices == (
        ChoiceQuestion("Which framework?", "Framework", ("React", "Vue"), False),
        ChoiceQuestion("Which extras?", "Extras", ("Tests", "Docs", "CI"), True),
    )
    # A question offers nothing to remember, whatever the payload suggests.
    assert facts.always_rules == ()
    assert tool_preview("AskUserQuestion", QUESTION_INPUT) == "Which framework? +1"
    assert tool_preview("AskUserQuestion", {"questions": [_question()]}) == "Which framework?"

    # --- scenario: anything that cannot be offered and answered exactly keeps the agent's prompt
    for tool_input in (
        {},
        {"questions": []},
        {"questions": [_question(question=f"Q{index}?") for index in range(5)]},
        {"questions": [_question(), _question()]},
        {"questions": [_question(options=[{"label": "React"}, {"label": "React"}])]},
        {"questions": [_question(options=[{"label": " "}])]},
        {"questions": [_question(options=[{"label": "a\nb"}])]},
        {"questions": [_question(options=[{"label": f"o{index}"} for index in range(9)])]},
        {"questions": [_question(options="React")]},
        {"questions": [_question(multiSelect="yes")]},
        {"questions": [_question(multiSelect=True, options=[{"label": "Tests, lint"}])]},
        {"questions": [_question(question="x" * 501)]},
        {"questions": [_question(options=[{"label": "React", "description": "x" * 30_000}])]},
    ):
        assert permission_facts("claude", _question_payload(tool_input)) is None, tool_input
    # A header is only a chip: an odd one is dropped, never a refusal.
    odd_header = permission_facts("claude", _question_payload({"questions": [_question(header=7)]}))
    assert odd_header is not None and odd_header.choices[0].header is None

    # --- scenario: Codex has no such question, and a plan is never held
    assert permission_facts("codex", _codex_payload(tool_name="AskUserQuestion", tool_input=QUESTION_INPUT)) is None
    assert permission_facts("claude", _claude_payload(tool_name="ExitPlanMode", tool_input={"plan": "# Plan"})) is None

    # --- scenario: answers pick from the offered options, for every question and nothing else
    questions = facts.choices
    assert choice_answers(questions, PICKS) == SENT_ANSWERS
    assert choice_answers(questions, {"Which framework?": "Vue", "Which extras?": "CI"}) == {
        "Which framework?": "Vue",
        "Which extras?": "CI",
    }
    for answers in (
        {"Which framework?": "Svelte", "Which extras?": "CI"},
        {"Which framework?": "Vue"},
        {**PICKS, "Which database?": "Postgres"},
        {"Which framework?": ["Vue"], "Which extras?": "CI"},
        {"Which framework?": "Vue", "Which extras?": []},
        {"Which framework?": "Vue", "Which extras?": ["CI", "CI"]},
        {"Which framework?": "Vue", "Which extras?": ["CI", "Lint"]},
        None,
        "React",
    ):
        assert choice_answers(questions, answers) is None, answers
    assert choice_answers((), PICKS) is None


def test_a_held_question_is_answered_through_the_agents_own_answers_field__and_4_more() -> None:
    facts = permission_facts("claude", _question_payload())

    # --- scenario: answer sends the agent's own input back with its answers filled in
    broker = _broker()
    _slot, received, thread = _park_and_serve(broker, facts)
    parked = broker.parked("claude", facts.request_id)
    assert parked.choices == facts.choices and parked.can_always_allow is False
    assert parked.preview == "Which framework? +1"
    assert parked.document()["choices"] == [
        {"question": "Which framework?", "header": "Framework", "options": ["React", "Vue"], "multi": False},
        {"question": "Which extras?", "header": "Extras", "options": ["Tests", "Docs", "CI"], "multi": True},
    ]
    assert broker.decide("claude", facts.request_id, DecisionVerb.ANSWER, answers=PICKS) is DecisionResult.SENT
    thread.join(2.0)
    assert received == [
        {
            "hookSpecificOutput": {
                "hookEventName": "PermissionRequest",
                "decision": {
                    "behavior": "allow",
                    "updatedInput": {**QUESTION_INPUT, "answers": SENT_ANSWERS},
                },
            }
        }
    ]
    line = encode_hook_decision(received[0])
    assert decode_hook_decision(line) == line[:-1].decode("ascii")

    # --- scenario: a bare allow, an always or answers off the list never reach the hook
    broker = _broker()
    _slot, received, thread = _park_and_serve(broker, facts)
    assert broker.decide("claude", facts.request_id, DecisionVerb.ALLOW) is DecisionResult.UNSUPPORTED
    assert broker.decide("claude", facts.request_id, DecisionVerb.ALWAYS) is DecisionResult.UNSUPPORTED
    assert (
        broker.decide("claude", facts.request_id, DecisionVerb.ANSWER, answers={"Which framework?": "Vue"})
        is DecisionResult.UNSUPPORTED
    )
    assert broker.parked_count() == 1

    # --- scenario: deny still declines the question, like Esc on its own prompt
    assert broker.decide("claude", facts.request_id, DecisionVerb.DENY) is DecisionResult.SENT
    thread.join(2.0)
    assert received == [decision_document("claude", DecisionVerb.DENY)]

    # --- scenario: a yes/no request has nothing to pick
    broker = _broker()
    _slot, received, thread = _park_and_serve(broker, _facts())
    assert broker.parked("claude", "derived:abc").document()["choices"] == []
    assert broker.decide("claude", "derived:abc", DecisionVerb.ANSWER, answers=PICKS) is DecisionResult.UNSUPPORTED
    broker.release_all()
    thread.join(2.0)
    assert received == [None]
    with pytest.raises(ValueError):
        decision_document("claude", DecisionVerb.ANSWER)
    with pytest.raises(ValueError):
        decision_document("codex", DecisionVerb.ANSWER, answered_input={**QUESTION_INPUT, "answers": SENT_ANSWERS})

    # --- scenario: answered in its own prompt, the question's PostToolUse (answers and all) releases it
    broker = _broker()
    ask = {**json.loads(_question_payload()), "tool_use_id": "toolu_01"}
    _slot, received, thread = _park_and_serve(broker, permission_facts("claude", json.dumps(ask)))
    ran = json.loads(_question_payload())
    ran.update(
        {
            "hook_event_name": "PostToolUse",
            "tool_use_id": "toolu_01",
            "tool_input": {**QUESTION_INPUT, "answers": SENT_ANSWERS},
            "tool_response": {"answers": SENT_ANSWERS},
        }
    )
    assert broker.observe("claude", json.dumps(ran)) == 1
    thread.join(2.0)
    assert received == [None]


def test_answer_ask_picks_options_on_a_held_question__and_4_more() -> None:
    from jrbar.core_projection import ask_document

    journal = _Journal()
    facts = permission_facts("claude", _question_payload())

    def call(controller, status, args, broker):
        return answer_through_decision_lane(
            controller, status, args, journal_for=lambda _c: journal, on_main=lambda fn: fn(), broker=broker
        )

    # --- scenario: the card offers the options; Approve/Deny keep their keystroke-path flags
    broker = _broker()
    controller, status, _request, refreshed = _controller(request_id=facts.request_id)
    _slot, received, thread = _park_and_serve(broker, facts)
    document = ask_document(
        status, controller.current_operator_state, with_session=False, decision_lane=broker, ask_previews=AskPreviews()
    )
    assert document["decision"]["choices"][1]["options"] == ["Tests", "Docs", "CI"]
    assert document["preview"] == "Which framework? +1"
    assert document["answerable"] is False and document["replyable"] is False

    # --- scenario: a bare approve keeps the keystroke path it always had
    assert call(controller, status, {"decision": "approve"}, broker) is None
    assert broker.parked_count() == 1

    # --- scenario: answers off the list refuse before anything is journaled or sent
    begun = len(journal.begun)
    with pytest.raises(CommandError) as error:
        call(controller, status, {"decision": "answer", "answers": {"Which framework?": "Svelte"}}, broker)
    assert error.value.code == "invalid_args"
    assert len(journal.begun) == begun and broker.parked_count() == 1

    # --- scenario: answer is sent, journaled without the picks, and refreshed
    result = call(controller, status, {"session": status.agent_id, "decision": "answer", "answers": PICKS}, broker)
    thread.join(2.0)
    assert result["decision"] == "answer" and result["mechanism"] == "permission_hook"
    assert received[0]["hookSpecificOutput"]["decision"]["updatedInput"]["answers"] == SENT_ANSWERS
    assert journal.begun[-1] == ("answer_ask", {"session": status.agent_id, "decision": "answer", "request": None})
    assert refreshed == [None]

    # --- scenario: answer with nothing held, or on a yes/no hold, is unsupported
    broker = _broker()
    controller, status, _request, _ = _controller()
    with pytest.raises(CommandError) as error:
        call(controller, status, {"decision": "answer", "answers": PICKS}, broker)
    assert error.value.code == "unsupported"
    _slot, received, thread = _park_and_serve(broker, _facts())
    with pytest.raises(CommandError) as error:
        call(controller, status, {"decision": "answer", "answers": PICKS}, broker)
    assert error.value.code == "unsupported"
    document = ask_document(
        status, controller.current_operator_state, with_session=False, decision_lane=broker, ask_previews=AskPreviews()
    )
    assert document["answerable"] is True and document["decision"]["choices"] == []
    broker.release_all()
    thread.join(2.0)
    assert received == [None]
