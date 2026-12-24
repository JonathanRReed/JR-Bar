"""How many sessions the person kept, by project.

``build_report`` turns what the outcome store holds into the
``outcomes_report`` document in ``docs/CORE-PROTOCOL.md``, "Outcomes". It
opens no file. The caller passes the clock and the projects.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from .outcome_store import STATES, UNREVIEWED

REPORT_VERSION: Final = 2
DEFAULT_DAYS: Final = 7
MAX_DAYS: Final = 366
#: A session nobody answered leaves the review after this many days.
QUEUE_DAYS: Final = 7
#: The most rows one reply holds, so it always fits in a frame.
MAX_REPORT_ROWS: Final = 3000
DAY_SECONDS: Final = 86_400.0


def waiting(row: Mapping[str, Any], now: float) -> bool:
    """Whether this session is still in the review."""
    return row["state"] == UNREVIEWED and row["latest_at"] > now - QUEUE_DAYS * DAY_SECONDS


def build_report(
    record: Mapping[str, Any], projects: Mapping[str, str | None], *, days: int, now: float, rows: bool = False,
) -> dict[str, Any]:
    """The report on sessions whose latest turn finished in the last ``days`` days.

    ``record`` is ``OutcomeStore.snapshot`` and ``projects`` names each
    session's project by its digest. ``complete_from`` is null when tracking
    ran, and nothing had expired, for the whole time asked for.
    """
    start = now - days * DAY_SECONDS
    listed = [row for row in record["sessions"] if row["latest_at"] > start]
    totals = dict.fromkeys(STATES, 0)
    by_project: dict[str | None, dict[str, int]] = {}
    for row in listed:
        counts = by_project.setdefault(projects.get(row["session"]), dict.fromkeys(STATES, 0))
        for tally in (totals, counts):
            tally[row["state"]] += 1
    complete_from = None
    if record["since"] is not None:
        complete_from = max(record["since"], now - record["retention_days"] * DAY_SECONDS)
    return {
        "version": REPORT_VERSION,
        "enabled": record["enabled"],
        "days": days,
        "as_of": now,
        "complete_from": complete_from if complete_from is not None and complete_from > start else None,
        "sessions": len(listed),
        **totals,
        # The project with the most sessions first, and unknown ones last.
        "projects": [
            {"project": project, "sessions": sum(counts.values()), **counts}
            for project, counts in sorted(
                by_project.items(), key=lambda item: (item[0] is None, -sum(item[1].values()), item[0] or ""))
        ],
        "rows": [
            {
                "id": row["id"], "finished_at": row["latest_at"], "provider": row["provider"],
                "project": projects.get(row["session"]), "state": row["state"], "turns": row["turns"],
            }
            for row in listed[:MAX_REPORT_ROWS]
        ] if rows else [],
    }
