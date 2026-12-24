"""What the Water effect knows beyond its drawing: how long each provider has
been at work without a stop, and the last push the lid gave the Mac.

Both are kept here so the strip is written rarely. The level moves at most
once a minute (``light_physics.water_level``), and a slosh is two writes
(the slosh, then calm water again), so pushes are rationed: one in
``SLOSH_GAP_SECONDS`` and ``SLOSHES_AN_HOUR`` in any hour."""

from __future__ import annotations

import math
from collections import deque

from .light_physics import SLOSH_SECONDS

SLOSH_GAP_SECONDS = 12.0
SLOSHES_AN_HOUR = 30
#: A gentler move than this does not disturb the water.
LEAST_PUSH = 0.2


class WaterLight:
    def __init__(self) -> None:
        self._since: dict[str, float] = {}
        self._stopped: dict[str, int] = {}
        self._pushes: deque[float] = deque(maxlen=SLOSHES_AN_HOUR)
        self._push = 0.0

    def note_working(self, statuses, since_by_agent, now: float) -> None:
        """The start of each provider's longest unbroken work: its main
        agents', or its sub-agents' while no main one is working."""
        mains: dict[str, float] = {}
        helpers: dict[str, float] = {}
        for status in statuses or ():
            since = since_by_agent.get(status.agent_id)
            if since is not None:
                into = helpers if status.is_subagent else mains
                into[status.provider] = min(since, into.get(status.provider, since))
        working = {**helpers, **mains}
        for provider in self._since.keys() - working.keys():
            self._stopped[provider] = self.minutes(provider, now)
        self._since = working

    def minutes(self, provider: str, now: float) -> int:
        """Whole minutes at work without a stop; after the stop, how many
        there had been, for the finish to start from."""
        since = self._since.get(provider)
        if since is None:
            return self._stopped.get(provider, 0)
        return max(0, int((now - since) // 60))

    def working_minutes(self, now: float) -> dict[str, int]:
        return {provider: self.minutes(provider, now) for provider in self._since}

    def nudge(self, push: float, now: float) -> bool:
        """The lid moved: -1 (closing, hard) to 1 (opening, hard). False when
        the move is too small or the ration is spent."""
        if not math.isfinite(push) or abs(push) < LEAST_PUSH:
            return False
        if self._pushes and now - self._pushes[-1] < SLOSH_GAP_SECONDS:
            return False
        if len(self._pushes) == SLOSHES_AN_HOUR and now - self._pushes[0] < 3600.0:
            return False
        self._pushes.append(now)
        self._push = round(max(-1.0, min(1.0, push)), 1)
        return True

    @property
    def pushed_at(self) -> float:
        return self._pushes[-1] if self._pushes else 0.0

    def push(self, now: float) -> float:
        """The push still rocking the water, or 0 once it lies calm."""
        if self._pushes and now - self._pushes[-1] < SLOSH_SECONDS:
            return self._push
        return 0.0
