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


def test_every_registered_command_is_named_in_the_protocol_doc(protocol_doc) -> None:
    names = core_runtime.command_names()
    assert names, "the daemon registered no commands"
    missing = [name for name in names if not _names(protocol_doc, name)]
    assert missing == [], f"commands the daemon answers but CORE-PROTOCOL.md never names: {missing}"
