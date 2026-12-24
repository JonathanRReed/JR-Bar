"""A question Codex asks through its question tool is an ask.

Codex raises no permission hook for ``request_user_input``: the only news is
the tool call itself. Read as work, the lights said Working while Codex
waited for the person (upstream SidePulse 64c9274). The blocking tool's
result is the answer. The asynchronous one's result only says the question
was shown; the answer arrives as the next prompt. Synthetic data only.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hook_sequence import HookSequence

from jrbar.hook import _normalized_hook_record, routed_hook_payload
from jrbar.models import AgentMode
from jrbar.provider_adapters import ProviderEventName

ASK = {"tool_input": {"questions": [{"title": "Red or blue?", "options": ["Red", "Blue"]}]}, "tool_use_id": "call_q"}
SHOWN = {**ASK, "tool_response": "{\"accepted\":true}"}
WAIT = AgentMode.WAITING_FOR_INPUT


@pytest.fixture
def codex(tmp_path):
    with HookSequence(tmp_path) as sequence:
        def send(name: str, **fields):
            sequence.event("codex", name, **fields)
            (status,) = sequence.monitor.snapshot().statuses
            return status

        send("UserPromptSubmit", prompt="ask me")
        yield send


def test_a_blocking_question_waits_until_its_own_answer(codex) -> None:
    asking = codex("PreToolUse", tool_name="request_user_input", **ASK)
    assert asking.mode is WAIT and asking.is_hard_ask
    # Another call finishing says nothing about this question.
    assert codex("PostToolUse", tool_name="Bash", tool_use_id="call_b", tool_input={}).mode is WAIT
    answered = codex("PostToolUse", tool_name="request_user_input", tool_response="{\"answers\":{}}", **ASK)
    assert answered.mode is AgentMode.WORKING and not answered.is_hard_ask
    assert codex("Stop", last_assistant_message="Done.").mode is AgentMode.COMPLETED


def test_a_shown_question_is_not_an_answered_one(codex) -> None:
    tool = "functions.request_user_input_async"
    assert codex("PreToolUse", tool_name=tool, **ASK).mode is WAIT
    assert codex("PostToolUse", tool_name=tool, **SHOWN).mode is WAIT
    # Codex goes on working beside the open question.
    assert codex("PreToolUse", tool_name="Bash", tool_use_id="call_b", tool_input={}).mode is WAIT
    assert codex("PostToolUse", tool_name="Bash", tool_use_id="call_b", tool_input={}).mode is WAIT
    assert codex("UserPromptSubmit", prompt="red").mode is AgentMode.WORKING
    assert codex("Stop", last_assistant_message="Red.").mode is AgentMode.COMPLETED


def test_a_question_that_could_not_be_shown_is_not_an_ask(codex) -> None:
    tool = "request_user_input_async"
    codex("PreToolUse", tool_name=tool, **ASK)
    refused = codex("PostToolUse", tool_name=tool, tool_response="{\"accepted\":false}", **ASK)
    assert refused.mode is AgentMode.WORKING


def test_the_end_of_the_turn_closes_the_question(codex) -> None:
    codex("PreToolUse", tool_name="request_user_input", **ASK)
    assert codex("Stop", last_assistant_message="Never mind.").mode is AgentMode.COMPLETED


@pytest.mark.parametrize(("provider", "tool"), [("claude", "request_user_input"), ("codex", "Bash")])
def test_only_codex_question_tools_are_read_this_way(provider: str, tool: str) -> None:
    payload = {"hook_event_name": "PreToolUse", "session_id": "s", "cwd": "/work/demo", "tool_name": tool, **ASK}
    actual, _path, line = routed_hook_payload(provider, Path(f"/tmp/{provider}.jsonl"), json.dumps(payload))
    assert _normalized_hook_record(actual, line).event_name is ProviderEventName.PRE_TOOL_USE
