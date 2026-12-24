"""Codex's own background sessions never reach the lights. Synthetic data only."""

from __future__ import annotations

import pytest
from hook_sequence import HookSequence

from jrbar import codex_internal
from jrbar.models import AgentMode

PREDICTION = (
    "This is an app-generated request for a suggested next user message. The user did not write this message.\n"
    "synthetic context"
)
TOOL = {"tool_name": "Bash", "tool_use_id": "call_1", "tool_input": {}}


@pytest.fixture
def codex(tmp_path, monkeypatch):
    home = tmp_path / "codex-home"
    for folder in ("memories", "memories_v2", "project"):
        (home / folder).mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(home))
    codex_internal._known_jobs.clear()
    with HookSequence(tmp_path) as sequence:
        def send(name: str, *, folder: str, **fields):
            payload = {"transcript_path": None, "cwd": str(home / folder), **fields}
            sequence.event("codex", name, **payload)
            return sequence.monitor.snapshot().statuses

        yield send
    codex_internal._known_jobs.clear()


@pytest.mark.parametrize("folder", ["memories", "memories_v2"])
def test_a_memory_job_is_never_shown(codex, folder: str) -> None:
    # The recorded job sends no Stop: read as work it stayed Working for an hour.
    for name, fields in (("SessionStart", {}), ("UserPromptSubmit", {"prompt": "synthetic"}),
                         ("PreToolUse", TOOL), ("PostToolUse", TOOL)):
        assert codex(name, folder=folder, **fields) == (), name


def test_a_chat_the_person_opened_in_that_folder_is_shown(codex) -> None:
    (status,) = codex("UserPromptSubmit", folder="memories", transcript_path="/tmp/rollout.jsonl", prompt="tidy up")
    assert status.mode is AgentMode.WORKING


def test_an_unsaved_session_elsewhere_is_shown(codex, tmp_path) -> None:
    (status,) = codex("UserPromptSubmit", folder="project", prompt="go")
    assert status.mode is AgentMode.WORKING
    # A folder of that name outside Codex's own home is a project.
    (status,) = codex("PreToolUse", folder="project", cwd=str(tmp_path / "memories"), **TOOL)
    assert status.mode is AgentMode.TOOL_RUNNING


def test_a_predicted_message_never_reads_as_work_or_as_done(codex) -> None:
    codex("SessionStart", folder="project")
    for name, fields in (("UserPromptSubmit", {"prompt": PREDICTION}), ("PreToolUse", TOOL),
                         ("Stop", {"last_assistant_message": "ok"})):
        assert all(status.mode is AgentMode.IDLE_READY for status in codex(name, folder="project", **fields)), name


def test_quoting_the_words_in_a_real_chat_hides_nothing(codex) -> None:
    (status,) = codex("UserPromptSubmit", folder="project", transcript_path="/tmp/rollout.jsonl", prompt=PREDICTION)
    assert status.mode is AgentMode.WORKING
