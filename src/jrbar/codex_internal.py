"""Codex's own background jobs, which are not the person's agents.

Codex writes its memory notes and predicts a next message by running short
sessions of its own. They fire the same hooks as a chat, so they lit the
lights and kept the Mac awake with nobody's work running, and a memory job
that sends no Stop did so until it went stale (upstream SidePulse #96, #112).

Both kinds are recognised only when Codex keeps no transcript for the session
(``transcript_path`` is null). A chat the person opened has one, whatever its
folder or its words.
"""

from __future__ import annotations

import os
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Final

_MEMORY_FOLDERS: Final = frozenset({"memories", "memories_v2"})
_PROMPTS: Final = (
    "generate 0 to 3 hyperpersonalized suggestions",
    "you are an expert at upholding safety and compliance standards",
    "this is an app-generated request for a suggested next user message.",
)
_MAX_REMEMBERED: Final = 256
#: Sessions a prompt gave away: their later hooks carry no prompt.
_known_jobs: OrderedDict[str, None] = OrderedDict()


def is_internal_prompt(text: str) -> bool:
    lowered = text.lower()
    return any(prompt in lowered for prompt in _PROMPTS)


def is_internal_hook(event: object) -> bool:
    """Whether this raw Codex hook payload belongs to one of Codex's own jobs."""
    if not isinstance(event, Mapping) or event.get("transcript_path", "") is not None:
        return False
    if _in_memory_folder(event.get("cwd")):
        return True
    session, prompt = event.get("session_id"), event.get("prompt")
    if type(session) is not str or not session:
        return False
    if type(prompt) is str and is_internal_prompt(prompt):
        _known_jobs[session] = None
        while len(_known_jobs) > _MAX_REMEMBERED:
            _known_jobs.popitem(last=False)
    # Its start was shown before the prompt gave it away, so its end is too.
    return session in _known_jobs and event.get("hook_event_name") != "SessionEnd"


def _in_memory_folder(cwd: object) -> bool:
    if type(cwd) is not str or os.path.basename(cwd.rstrip("/")) not in _MEMORY_FOLDERS:
        return False
    from .provider_homes import codex_homes

    try:
        parent = Path(cwd).parent.resolve()
        return any(parent == home.resolve() for home in codex_homes())
    except (OSError, RuntimeError, ValueError):
        return False


__all__ = ["is_internal_hook", "is_internal_prompt"]
