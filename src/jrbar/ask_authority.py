"""Whether a permission hook will be settled without a person.

An agent raises its PermissionRequest hook before it knows who will answer.
Often nobody has to: the agent's own mode refuses, an automatic reviewer
decides, or the app hosting the session approves. This is the one place that
question is asked, when the payload is first read, and the answer travels on
the record. A True here opens the ask quiet. It never answers or closes one.

Every rule needs positive evidence. A missed question costs more than a false
alert, so anything missing, unreadable or unknown is False.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

#: A person is always asked these, whatever the mode says.
QUESTION_TOOLS: Final = frozenset({"AskUserQuestion", "ExitPlanMode", "request_user_input"})
#: The ``permission_mode`` in which the agent refuses rather than asks. Codex
#: writes ``bypassPermissions`` for approval policy ``never``. Claude's own
#: ``bypassPermissions`` is not here: Claude raises the hook in that mode only
#: for what the mode will not approve (an ask rule, a dangerous removal).
_NEVER_ASKS: Final = {"claude": "dontAsk", "codex": "bypassPermissions"}
#: Each Codex app connector can name its own reviewer, which no hook reports.
_CODEX_APP_TOOLS: Final = "mcp__codex_apps__"
#: How much of a rollout's end is searched for the turn's settings.
_ROLLOUT_TAIL_BYTES: Final = 8 * 1024 * 1024
_TURN_CONTEXT: Final = b'"type":"turn_context"'


def host_settles_ask(provider: str, payload_text: str) -> bool:
    """True when this permission hook is one no person will be asked about."""
    if provider not in _NEVER_ASKS:
        return False
    try:
        payload = json.loads(payload_text)
    except ValueError:
        return False
    if type(payload) is not dict or payload.get("tool_name") in QUESTION_TOOLS:
        return False
    if payload.get("permission_mode") == _NEVER_ASKS[provider]:
        return True
    if provider == "codex" and _codex_reviews_automatically(payload):
        return True
    session = payload.get("session_id")
    if type(session) is not str or not session:
        return False
    from .integration_settings import load_integration_settings
    from .t3_compat import project_t3_read_only_policy, t3_answers_approvals

    try:
        base_dir = project_t3_read_only_policy(load_integration_settings().settings).base_dir
        return t3_answers_approvals(session, base_dir=base_dir)
    except Exception:
        return False


def _codex_reviews_automatically(payload: dict) -> bool:
    """Whether the rollout says this very turn sends approvals to Codex's reviewer."""
    path, turn, tool = (payload.get(key) for key in ("transcript_path", "turn_id", "tool_name"))
    if not all(type(value) is str and value for value in (path, turn, tool)):
        return False
    if tool.startswith(_CODEX_APP_TOOLS) or not (path.startswith("/") and path.endswith(".jsonl")):
        return False
    try:
        if not Path(path).is_file():
            return False
        with open(path, "rb") as rollout:
            size = rollout.seek(0, 2)
            rollout.seek(max(0, size - _ROLLOUT_TAIL_BYTES))
            tail = rollout.read(_ROLLOUT_TAIL_BYTES)
        at = tail.rfind(_TURN_CONTEXT)
        if at < 0:
            return False
        end = tail.find(b"\n", at)
        row = json.loads(tail[tail.rfind(b"\n", 0, at) + 1 : end if end >= 0 else len(tail)])
        context = row["payload"]
        return context["turn_id"] == turn and context["approvals_reviewer"] in {"auto_review", "guardian_subagent"}
    except (OSError, ValueError, KeyError, TypeError):
        return False


__all__ = ["QUESTION_TOOLS", "host_settles_ask"]
