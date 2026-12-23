"""Where a recorded session's title and project come from, with a synthetic home."""

from __future__ import annotations

import json
import os

import pytest

from jrbar import outcome_sessions
from jrbar.outcome_sessions import SessionLookup, session_digest
from jrbar.process_registry import AgentProcessRecord, write_record

FIRST, SECOND = ("00000000-0000-4000-8000-00000000000" + last for last in "12")
CLAUDE, CODEX = f"claude:session:{FIRST}", f"codex:session:{SECOND}"


def write(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


@pytest.fixture
def home(tmp_path):
    write(tmp_path / ".claude/projects/-work-parser" / f"{FIRST}.jsonl",
          {"type": "user", "cwd": "/work/parser"}, {"type": "ai-title", "aiTitle": "Fix the parser"},
          {"type": "custom-title", "customTitle": "Parser, second try"})
    write(tmp_path / ".codex/sessions/2026/12/06" / f"rollout-2026-12-06T10-00-00-{SECOND}.jsonl",
          {"type": "session_meta", "payload": {"id": SECOND, "cwd": "/work/website"}})
    write(tmp_path / ".codex/session_index.jsonl", {"id": SECOND, "thread_name": "Add a footer"})
    return tmp_path


def find(home, *sessions, lookup=None, **sources):
    lookup = lookup or SessionLookup(home / "state", home=home)
    found = lookup.find([session_digest(session) for session in sessions], **sources)
    return [found[session_digest(session)] for session in sessions]


def test_an_old_session_is_named_from_its_transcript(home):
    claude, codex = find(home, CLAUDE, CODEX)
    assert (claude.title, claude.project, claude.live_id) == ("Parser, second try", "parser", None)
    assert (codex.title, codex.project, codex.folder) == ("Add a footer", "website", "/work/website")


def test_jrbars_own_process_record_gives_the_folder_and_start(home):
    write_record(AgentProcessRecord("codex", SECOND, 4242, 100.0, "codex", "/work/store", 100.0), state_dir=home / "state")
    [codex] = find(home, CODEX)
    assert (codex.project, codex.started_at, codex.title) == ("store", 100.0, "Add a footer")


def test_the_live_row_comes_first_and_a_made_up_label_is_not_a_title(home):
    row = {"id": CODEX, "provider": "codex", "label": "Renamed today", "project": "live", "cwd": "/work/live"}
    [codex] = find(home, CODEX, roster=[row])
    assert (codex.title, codex.project, codex.live_id) == ("Renamed today", "live", CODEX)
    for label in ("Codex session", "Codex session in live", "Codex session in live · 10:00:00", SECOND, None):
        [codex] = find(home, CODEX, roster=[{**row, "label": label}])
        assert codex.title == "Add a footer", label


def test_history_names_a_session_nothing_else_does(home):
    [other] = find(home, "devin:session:synthetic", history=[
        {"session": "devin:session:synthetic", "label": "Sort the list"}, {"session": None}, None])
    assert (other.title, other.project) == ("Sort the list", None)


def test_an_unknown_session_has_no_name_and_is_looked_for_once(home, monkeypatch):
    lookup = SessionLookup(home / "state", home=home)
    [unknown] = find(home, "codex:session:unknown", lookup=lookup)
    assert (unknown.title, unknown.project, unknown.folder) == (None, None, None)
    monkeypatch.setattr(outcome_sessions, "_transcripts", lambda _home: pytest.fail("listed every transcript again"))
    find(home, "codex:session:unknown", lookup=lookup)


def test_a_torn_or_unreadable_transcript_names_nothing(home):
    [path] = (home / ".claude").rglob("*.jsonl")
    path.write_text('{"cwd": 7}\n{"type": "custom-title", "customTitle": 3}\n{"torn')
    assert find(home, CLAUDE)[0].title is None
    if os.geteuid():
        path.chmod(0)
        assert find(home, CLAUDE)[0].project is None
