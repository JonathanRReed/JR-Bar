"""When a working agent has gone quiet.

An agent is quiet when it is listed as working, has sent nothing for ten
minutes and has no tool call open. Quiet is a plain fact on its row: it
leaves the working count, and nothing lights, sounds or alerts for it.

Calling a working agent quiet is the worse mistake, so doubt waits an hour.
Claude and Codex name each tool call they start and finish, so with every
call settled ten silent minutes mean silence. The other providers report no
tool starts (OpenClaw, Antigravity), lose some of them (about a quarter of
Devin's and a third of Grok's finished calls had no recorded start), or
have not been measured, so a long tool there can look like silence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

from .operator_state import PRESENCE_HORIZON_SECONDS
from .provider_adapters import ProviderEventName

QUIET_SECONDS: Final = 600.0
#: The silence after which this app already calls a row history.
DOUBTFUL_QUIET_SECONDS: Final = PRESENCE_HORIZON_SECONDS
NAMES_EVERY_TOOL_CALL: Final = frozenset({"claude", "codex"})
MAX_AGENTS: Final = 4096

_FINISHES: Final = frozenset({ProviderEventName.POST_TOOL_USE, ProviderEventName.POST_TOOL_USE_FAILURE})
_NEW_TURNS: Final = frozenset({ProviderEventName.USER_PROMPT_SUBMIT, ProviderEventName.SESSION_START})
_ENDS: Final = frozenset({
    ProviderEventName.STOP, ProviderEventName.STOP_FAILURE, ProviderEventName.STOP_INTERRUPTED,
    ProviderEventName.STOP_INCOMPLETE, ProviderEventName.SUBAGENT_STOP, ProviderEventName.INTERRUPT,
    ProviderEventName.SESSION_END, ProviderEventName.SESSION_FINALIZE,
})
_BACKGROUND: Final = "background work"


@dataclass(slots=True)
class _Calls:
    #: Open call -> when it started. A provider that names no calls has one.
    open: dict[str | None, float] = field(default_factory=dict)
    #: Finishes with no start: two hooks raced, or this began mid-turn.
    early: set[str] = field(default_factory=set)
    #: The newest finish or prompt. A call opened before it may have lost
    #: its own finish, so it only counts as doubt.
    settled_at: float = 0.0


class ToolCalls:
    """The tool calls each agent has open, from its own hooks."""

    def __init__(self) -> None:
        self._agents: dict[str, _Calls] = {}

    def note(self, agent_id: str, event: ProviderEventName, call: str | None, at: float) -> None:
        if event in _ENDS:
            self._agents.pop(agent_id, None)
            return
        calls = self._agents.get(agent_id)
        if calls is None:
            if len(self._agents) >= MAX_AGENTS:
                self._agents.pop(next(iter(self._agents)))
            calls = self._agents[agent_id] = _Calls()
        if event is ProviderEventName.PRE_TOOL_USE:
            if call in calls.early:
                calls.early.discard(call)
            else:
                calls.open[call] = at
        elif event is ProviderEventName.STOP_BACKGROUND:
            # The turn ended with a job still running that will wake it.
            calls.open = {_BACKGROUND: at}
            calls.early.clear()
        elif event in _FINISHES:
            if calls.open.pop(call, None) is None and call is not None:
                calls.early.add(call)
            calls.settled_at = max(calls.settled_at, at)
        elif event in _NEW_TURNS:
            calls.settled_at = max(calls.settled_at, at)

    def quiet_after(self, agent_id: str) -> float | None:
        """Seconds of silence that make this agent quiet; None while it is
        inside a tool call."""
        calls = self._agents.get(agent_id)
        if calls is None:
            return DOUBTFUL_QUIET_SECONDS
        if any(at >= calls.settled_at for at in calls.open.values()):
            return None
        if calls.open or calls.early or agent_id.split(":", 1)[0] not in NAMES_EVERY_TOOL_CALL:
            return DOUBTFUL_QUIET_SECONDS
        return QUIET_SECONDS

    def thresholds(self) -> dict[str, float | None]:
        return {agent_id: self.quiet_after(agent_id) for agent_id in self._agents}


__all__ = ["DOUBTFUL_QUIET_SECONDS", "NAMES_EVERY_TOOL_CALL", "QUIET_SECONDS", "ToolCalls"]
