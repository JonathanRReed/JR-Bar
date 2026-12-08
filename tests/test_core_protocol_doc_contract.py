"""docs/CORE-PROTOCOL.md is the contract, so it has to keep up with the daemon.

These checks read the doc as text and compare it with what the daemon
registers or emits, so a command or a session field that ships without its
entry fails here instead of drifting quietly. They check names, not types or
meaning.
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


def _session_row(*, document_args: dict | None = None, **overrides) -> dict:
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
    return session_document(
        status, operator_state=None, ask_ids=frozenset({status.agent_id}), extras=None, workers=0,
        **(document_args or {}),
    )


def _session_rows() -> dict[str, dict]:
    """A plain row, and one row for each key the daemon adds only when it holds."""
    from jrbar.provider_facts import ProviderTerminalCause, SourceKey, WorkIdentifier, WorkKey

    t3_work = WorkKey(SourceKey("codex", "t3code", "example-source", "threads"), WorkIdentifier("fixture"))
    return {
        "plain": _session_row(),
        "quota_working": _session_row(quota_working=False),
        "source_integration": _session_row(work_key=t3_work),
        "workers_waiting": _session_row(document_args={"workers_waiting": 1}),
        "terminal_cause": _session_row(terminal_cause=ProviderTerminalCause.CLAUDE_RATE_LIMIT),
    }


def _state_section(doc: str) -> str:
    """The `state (full)` section, where the session row is described."""
    start = doc.index("### state (full)")
    return doc[start:doc.index("#### The Creator Micro 2 deck", start)]


def _names_key(text: str, key: str) -> bool:
    """Whether `key` is named exactly, as `key` or `sessions[].key`; a longer
    name that starts with it does not count."""
    return re.search(r"`(?:sessions\[\]\.)?" + re.escape(key) + "`", text) is not None


def test_the_conditional_session_keys_are_exercised() -> None:
    rows = _session_rows()
    plain = rows.pop("plain")
    for key, row in rows.items():
        assert key in row and key not in plain, f"{key} should appear only on the row built for it"


def test_every_session_row_key_is_named_in_the_state_section(protocol_doc) -> None:
    """Every key a session row can carry is named exactly in the state
    section: the app, and every agent changing it, read the contract rather
    than the code."""
    keys = set().union(*(row.keys() for row in _session_rows().values()))
    state = _state_section(protocol_doc)
    missing = sorted(key for key in keys if not _names_key(state, key))
    assert missing == [], f"session row keys the state section of CORE-PROTOCOL.md never names: {missing}"


@pytest.mark.parametrize(("text", "key", "named"), [
    ("`workers_waiting` is how many", "workers_waiting", True),
    ("`sessions[].source_integration` may be", "source_integration", True),
    ("`workers_waiting_total` is", "workers_waiting", False),  # a longer name
    ("`event.review_new` is", "review", False),  # another document's path
    ("workers_waiting, without backticks", "workers_waiting", False),
])
def test_a_key_counts_only_when_named_exactly(text: str, key: str, named: bool) -> None:
    assert _names_key(text, key) is named
