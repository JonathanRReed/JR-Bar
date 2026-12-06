"""docs/CORE-PROTOCOL.md is the contract, so it has to keep up with the daemon.

A new command or field goes into the doc first (AGENTS.md). These checks read
the doc as text and compare it with what the daemon registers, so a command or
a field that ships without its entry fails here instead of drifting quietly.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from jrbar import core_runtime

DOC = Path(__file__).resolve().parents[1] / "docs" / "CORE-PROTOCOL.md"


@pytest.fixture(scope="module")
def protocol_doc() -> str:
    return DOC.read_text(encoding="utf-8")


def _names(text: str, token: str) -> bool:
    """Whether `token` appears as a backticked word, however it is punctuated."""
    return re.search("`" + re.escape(token) + r"\b", text) is not None


def _names_field(text: str, token: str) -> bool:
    """Like `_names`, but a field may be named by its path: `usage.providers[].incident`."""
    return re.search(r"`(?:[\w-]+(?:\[\])?\.)*" + re.escape(token) + r"\b", text) is not None


def _section(doc: str, heading: str) -> str:
    """The text from `heading` to the next same-level heading."""
    start = doc.index(heading)
    end = doc.find("\n### ", start + len(heading))
    return doc[start:] if end < 0 else doc[start:end]


def _row(doc: str, command: str) -> str:
    """The command table row that starts with `command`."""
    prefix = f"| `{command}` |"
    rows = [line for line in doc.splitlines() if line.startswith(prefix)]
    assert len(rows) == 1, f"expected one command table row for {command}, found {len(rows)}"
    return rows[0]


def test_every_registered_command_is_named_in_the_protocol_doc(protocol_doc) -> None:
    names = core_runtime.command_names()
    assert names, "the daemon registered no commands"
    missing = [name for name in names if not _names(protocol_doc, name)]
    assert missing == [], f"commands the daemon answers but CORE-PROTOCOL.md never names: {missing}"


def test_the_deck_settings_row_names_its_ownership_arguments(protocol_doc) -> None:
    row = _row(protocol_doc, "deck_set_settings")
    missing = [token for token in ("ownership", "layer_owners") if not _names(row, token)]
    assert missing == [], f"the deck_set_settings row does not name: {missing}"


def test_the_state_section_names_the_fields_the_daemon_sends(protocol_doc) -> None:
    state = _section(protocol_doc, "### state (full)")
    fields = ("incident", "ownership", "layer_owners", "owner", "axes")
    missing = [token for token in fields if not _names_field(state, token)]
    assert missing == [], f"the state section does not name: {missing}"


def _session_row(**overrides) -> dict:
    from datetime import datetime, timezone

    from jrbar.core_projection import session_document
    from jrbar.models import AgentMode, AgentStatus

    fields = dict(
        provider="claude", agent_id="claude:session:fixture", display_name="fixture",
        mode=AgentMode.WAITING_FOR_INPUT, event_name="PermissionRequest", session_id="fixture",
        updated_at=datetime.fromtimestamp(1_800_000_000, tz=timezone.utc), cwd="/Users/someone/project",
        tool_name="Bash", origin="Claude App", work_key="wk-fixture", t3_thread_id="fixture-thread",
        started_at=1_799_999_000,
    )
    fields.update(overrides)
    status = AgentStatus(**fields)
    return session_document(status, operator_state=None, ask_ids=frozenset({status.agent_id}), extras=None, workers=0)


def test_every_field_of_a_session_row_is_named_in_the_protocol_doc(protocol_doc) -> None:
    """A field the daemon adds to session rows is documented with it: the app,
    and every agent changing it, read the contract rather than the code."""
    row = _session_row()
    missing = sorted(key for key in row if not _names_field(protocol_doc, key))
    assert missing == [], f"session row fields CORE-PROTOCOL.md never names: {missing}"
