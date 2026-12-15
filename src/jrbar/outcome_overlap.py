"""Which tasks had other work running during their first attempt.

``docs/CORE-PROTOCOL.md`` ("Outcomes", the ``overlap`` group) has the rules.
This module reads no store and no clock.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Collection
from typing import Final, NamedTuple

OBSERVED: Final = "observed"
NONE_OBSERVED: Final = "none_observed"
UNKNOWN: Final = "unknown"


class Run(NamedTuple):
    """One top-level attempt with a known start. It must end after it starts."""

    task: str
    session: str
    start: float
    end: float
    first: bool  # whether it is its task's first attempt


def overlap_labels(runs: Collection[Run], tasks: Collection[str]) -> dict[str, str]:
    """A label for each of ``tasks``, or nothing when none has a timed first attempt.

    ``runs`` holds every attempt that may count, also from tasks that are not
    in ``tasks``. Runs of the same task or the same session never count
    against each other.
    """
    firsts = {run.task: run for run in runs if run.first}
    if not any(task in firsts for task in tasks):
        return {}

    # The sorted starts and ends of all runs, of each task, of each session
    # and of each task's share of a session.
    spans: dict[tuple[str | None, str | None], tuple[list[float], list[float]]] = {}
    for run in runs:
        for key in _keys(run):
            starts, ends = spans.setdefault(key, ([], []))
            starts.append(run.start)
            ends.append(run.end)
    for starts, ends in spans.values():
        starts.sort()
        ends.sort()

    def label(task: str) -> str:
        run = firsts.get(task)
        if run is None:
            return UNKNOWN
        # Those that started before this run ended, less those that had ended
        # by the time it started.
        everyone, own_task, own_session, both = (
            bisect_left(spans[key][0], run.end) - bisect_right(spans[key][1], run.start) for key in _keys(run)
        )
        # A run of the same task in the same session was taken off twice.
        return OBSERVED if everyone - own_task - own_session + both else NONE_OBSERVED

    return {task: label(task) for task in tasks}


def _keys(run: Run) -> tuple[tuple[str | None, str | None], ...]:
    return (None, None), (run.task, None), (None, run.session), (run.task, run.session)
