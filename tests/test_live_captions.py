"""A working row says what it is doing, and nothing about it is saved."""

from __future__ import annotations

import json

import pytest

from jrbar.models import AgentMode
from tests.hook_sequence import HookSequence
from tests.test_completion_receipts import restart_monitor

BASH = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_use_id": "t1"}


@pytest.fixture
def run(tmp_path, monkeypatch):
    with HookSequence(tmp_path) as sequence:
        monkeypatch.setattr("time.time", lambda: sequence.wall)
        sequence.monitor = restart_monitor(sequence)
        yield sequence


def row(run):
    (status,) = run.monitor.snapshot().statuses
    return status.mode, status.event_name, status.tool_name


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_turn_reads_as_each_thing_it_does(run, provider):
    run.event(provider, "UserPromptSubmit", prompt="go")
    assert row(run) == (AgentMode.WORKING, "UserPromptSubmit", None)
    run.event(provider, "PreToolUse", **BASH)
    assert row(run) == (AgentMode.TOOL_RUNNING, "PreToolUse", "Bash")
    run.event(provider, "PostToolUse", **BASH)
    assert row(run) == (AgentMode.WORKING, "PostToolUse", "Bash")
    run.event(provider, "PreCompact", trigger="auto")
    assert row(run) == (AgentMode.WORKING, "PreCompact", None)
    run.event(provider, "PostCompact", trigger="auto")
    assert row(run) == (AgentMode.WORKING, "PostToolUse", None)
    run.event(provider, "PreToolUse", tool_name="Edit", tool_input={}, tool_use_id="t2")
    assert row(run) == (AgentMode.TOOL_RUNNING, "PreToolUse", "Edit")
    run.event(provider, "Stop")
    assert not any(status.tool_name for status in run.monitor.current_statuses_by_key().values())


def test_a_failed_tool_is_named_and_the_row_keeps_working(run):
    run.event("claude", "UserPromptSubmit", prompt="go")
    run.event("claude", "PostToolUseFailure", **BASH)
    assert row(run) == (AgentMode.WORKING, "PostToolUseFailure", "Bash")


def test_compacting_never_covers_an_ask(run):
    run.event("claude", "UserPromptSubmit", prompt="go")
    run.event("claude", "PermissionRequest", tool_name="Bash", tool_input={"command": "ls"})
    run.event("claude", "PreCompact", trigger="auto")
    assert row(run)[:2] == (AgentMode.WAITING_FOR_INPUT, "PermissionRequest")


def test_compacting_never_wakes_a_row_whose_turn_is_over(run):
    run.event("claude", "UserPromptSubmit", prompt="go")
    run.event("claude", "Stop", background_tasks=[{"type": "shell", "status": "running"}])
    run.event("claude", "PreCompact", trigger="auto")
    assert row(run)[:2] == (AgentMode.LONG_TASK_PROGRESS, "Stop")
    run.event("claude", "Stop")
    run.event("claude", "PreCompact", trigger="manual")
    assert all(status.mode is AgentMode.COMPLETED for status in run.monitor.current_statuses_by_key().values())


def test_a_tool_name_is_never_written_down(run):
    run.event("claude", "UserPromptSubmit", prompt="go")
    run.event("claude", "PreToolUse", tool_name="mcp__synthetic_server__look", tool_input={}, tool_use_id="t1")
    assert row(run)[2] == "mcp__synthetic_server__look"
    run.monitor.write_latest_state()
    written = [path for path in run.root.rglob("*") if path.is_file()]
    assert {path.name for path in written} >= {"claude.jsonl", "latest.json"}
    assert not any(b"synthetic_server" in path.read_bytes() for path in written)
    assert json.loads((run.root / "latest.json").read_text())["presentation_hints"] == []
    run.monitor = restart_monitor(run)
    (status,) = run.monitor.current_statuses_by_key().values()
    assert (status.mode, status.event_name, status.tool_name) == (AgentMode.TOOL_RUNNING, "PreToolUse", None)


@pytest.mark.parametrize("name", ["rm -rf /tmp/x", "a" * 97, "", None, "two\nlines"])
def test_a_tool_name_that_is_not_a_name_is_dropped(run, name):
    run.event("claude", "UserPromptSubmit", prompt="go")
    run.event("claude", "PreToolUse", tool_name=name, tool_input={}, tool_use_id="t1")
    assert row(run) == (AgentMode.TOOL_RUNNING, "PreToolUse", None)


def test_an_agent_thinking_after_a_tool_is_not_called_over_sooner(run):
    """Two quiet minutes after a tool result is a model thinking."""
    run.event("claude", "UserPromptSubmit", prompt="go")
    run.event("claude", "PostToolUse", **BASH)
    run.tick(200)
    assert row(run)[0] is AgentMode.WORKING
    run.tick(100)
    assert all(status.mode is AgentMode.ENDED_UNCONFIRMED for status in run.monitor.current_statuses_by_key().values())


def test_one_tool_after_another_does_not_rewrite_the_shared_ledger(run):
    from jrbar.daemon_controller import local_ledger_signature

    run.event("claude", "UserPromptSubmit", prompt="go")
    started = local_ledger_signature(run.monitor.snapshot().statuses)
    run.event("claude", "PreToolUse", **BASH)
    assert local_ledger_signature(run.monitor.snapshot().statuses) == started
    run.event("claude", "PermissionRequest", tool_name="Bash", tool_input={"command": "ls"})
    assert local_ledger_signature(run.monitor.snapshot().statuses) != started
