"""Sanitize untrusted display text before writing it to a terminal.

Provider titles, window names, and ask summaries can contain terminal
escape sequences (such as OSC 52 clipboard writes or CSI cursor rewrites)
and raw control bytes. Strip escape sequences and neutralize remaining
control characters at the terminal-rendering boundary.
"""

from __future__ import annotations

import re

# Strip ANSI/VT escape sequences (7-bit ESC and 8-bit C1 forms), including
# unterminated OSC/DCS/SOS/PM/APC payloads so truncated sequences cannot
# leave raw escape bytes or trailing command arguments behind.
_TERMINAL_ESCAPE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|\x9d[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?"
    r"|\x1b[PX^_][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|[\x90\x98\x9e\x9f][^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?"
    r"|\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x9b[0-?]*[ -/]*[@-~]"
    r"|\x1b[ -/]*[@-~]"
)
_LINE_BREAK_OR_TAB = re.compile(r"[\r\n\t\v\f\u0085\u2028\u2029]+")
_CONTROL_OR_BIDI = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]"
)


def sanitize_terminal_text(value: object) -> str:
    """Return single-line text free of terminal escape and control sequences."""
    text = "" if value is None else str(value)
    if not text:
        return ""
    cleaned = _TERMINAL_ESCAPE.sub("", text)
    cleaned = _LINE_BREAK_OR_TAB.sub(" ", cleaned)
    cleaned = _CONTROL_OR_BIDI.sub("", cleaned)
    return cleaned


__all__ = ["sanitize_terminal_text"]
