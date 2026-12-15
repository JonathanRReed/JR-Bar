"""The review totals for a range of local dates, from one store snapshot.

``build_report`` turns what the outcome store holds into the
``outcomes_report`` and ``outcomes_review`` document in
``docs/CORE-PROTOCOL.md``, "Outcomes". It opens no file and writes nothing.
The caller passes the clock. The only thing read from the machine is the
name of its time zone, when the saved zone is ``local``.

The rules that keep the totals honest:

- A date is a real local date. Its length follows the zone, so it can be 23
  or 25 hours long.
- A task belongs to the range of its first completion. Its decisions count
  whenever they were made.
- An undone entry counts in no metric.
- The reopen rate counts only first acceptances followed by 168 hours of
  unbroken tracking, also when tracking was turned off after that. An
  acceptance older than the retention period is left out, because retention
  keeps only the tasks of that age that were touched again.
- An unknown provider or session count is reported as ``unknown``. It is
  never filed under a real label.
"""

from __future__ import annotations

import math
import os
from collections.abc import Iterable
from datetime import date, datetime, time, timedelta
from typing import Any, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .local_time_boundary import resolve_local_epoch
from .outcome_overlap import Run, overlap_labels

REPORT_VERSION: Final = 1
DEFAULT_DAYS: Final = 7
MAX_DAYS: Final = 366
MAX_LIMIT: Final = 100
MAX_MINUTES: Final = 1440
MATURITY_SECONDS: Final = 168 * 3600
DAY_SECONDS: Final = 86_400

STATES: Final = ("accepted", "needs_work", "discarded", "unreviewed", "ignored")
SCOPES: Final = ("all", "needs_work")
REVIEW_ACTIONS: Final = frozenset({"accept", "needs_work", "discard"})
GROUP_FIELDS: Final = ("eligible", "reviewed", "accepted", "first_pass", "reworked")
DIMENSIONS: Final = ("provider", "category", "workflow", "overlap")
_HISTORY_FIELDS: Final = ("action", "at", "minutes", "undone")


class OutcomeReportError(ValueError):
    """A report that cannot be built. ``code`` is the protocol's error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def build_report(
    snapshot: dict[str, Any],
    args: dict[str, Any],
    *,
    now: float,
    private: bool = False,
    every_row: bool = False,
) -> dict[str, Any]:
    """Build the report document for one range of local dates.

    ``private`` builds the ``outcomes_review`` document. Its rows are always
    filled, and each carries its latest completion, alias and history. Without
    it none of the three can reach the result, and ``queue`` and ``scope`` are
    ignored.

    ``every_row`` fills ``rows`` with all of them from ``offset`` 0, for a
    caller that keeps the reading and cuts the pages itself with ``page_of``.
    """
    if not isinstance(snapshot, dict):
        raise _unreadable()
    if not isinstance(args, dict):
        raise _invalid("The arguments must be an object.")
    clock = _epoch(now)
    enabled = snapshot.get("enabled")
    retention_days = snapshot.get("retention_days")
    tasks = snapshot.get("tasks")
    if type(enabled) is not bool or type(retention_days) is not int or retention_days < 1 or type(tasks) is not list:
        raise _unreadable()
    since = None if snapshot.get("since") is None else _epoch(snapshot["since"])
    zone = _zone(snapshot.get("timezone"))
    first_day, last_day = _dates(args, zone, clock)
    try:
        day_after = last_day + timedelta(days=1)
    except OverflowError:
        raise _invalid("The range is outside the dates a report can cover.") from None
    starts, ends = _midnight(first_day, zone), _midnight(day_after, zone)
    with_rows = private or _flag(args, "rows")
    queue = private and _flag(args, "queue")
    scope = _scope(args) if private else None
    if queue and scope is not None:
        raise _invalid("Send queue or scope, not both.")
    offset, limit = page_of(args)
    if every_row:
        offset, limit = 0, len(tasks)

    # Each stretch of time tracking ran without a break, up to now. Two are
    # never joined: after the clock is set back they can overlap although
    # tracking was off between them.
    tracked = [(start, min(end, clock)) for start, end in _intervals(snapshot.get("tracked"))]
    if enabled and since is not None:
        tracked.append((since, clock))
    covered_to = min(ends, clock)
    counts = dict.fromkeys(_COUNTS, 0)
    groups: dict[tuple[str, str], list[int]] = {}
    runs: list[Run] = []
    cohort: dict[str, tuple[int, ...]] = {}
    minutes_sum = 0
    selected: list[tuple[float, str, dict[str, Any], _Review]] = []
    total = 0

    for task in tasks:
        if not isinstance(task, dict):
            raise _unreadable()
        task_id, state = task.get("id"), task.get("state")
        if type(task_id) is not str or state not in STATES or type(task.get("revision")) is not int:
            raise _unreadable()
        completed_at = _epoch(task.get("completed_at"))
        latest_at = _latest(task, completed_at)
        attempts = _count(task.get("attempts"))
        children = _count(task.get("children"))
        review = _replay(task.get("history"))
        accepted_at = review.accepted_at

        if (
            state != "ignored"
            and accepted_at is not None
            and starts <= accepted_at < ends
            # Retention has deleted the older acceptances nobody touched
            # again, so the ones left would all be reopened tasks.
            and accepted_at > clock - retention_days * DAY_SECONDS
            and any(start <= accepted_at and end - accepted_at >= MATURITY_SECONDS for start, end in tracked)
        ):
            counts["mature"] += 1
            counts["reopened_7d"] += review.reopened_in_time

        if state != "ignored":
            runs += _runs(task)
        in_range = starts <= completed_at < ends
        if scope is not None:
            listed = scope == "all" or state == scope
        else:
            listed = state == "unreviewed" if queue else in_range
        if listed:
            total += 1
            if with_rows:
                # A scope puts the task with the newest attempt first.
                selected.append((-(completed_at if scope is None else latest_at), task_id, task, review))
        if not in_range:
            continue
        if state == "ignored":
            counts["ignored"] += 1
            continue

        reviewed = review.first is not None
        first_pass = review.first == "accept"
        accepted = state == "accepted"
        reworked = reviewed and review.reworked
        counts["eligible"] += 1
        counts[state] += 1
        counts["attempts"] += attempts
        counts["reviewed"] += reviewed
        counts["first_pass"] += first_pass
        counts["reworked"] += reworked
        counts["reopened"] += reviewed and review.reopened
        counts["entries"] += len(review.minutes)
        timed = [minutes for minutes in review.minutes if minutes is not None]
        counts["timed_entries"] += len(timed)
        counts["timed_accepted"] += accepted and bool(timed)
        minutes_sum += sum(timed)
        labels = (_provider(task), _category(task) or "uncategorized", _workflow(children, task.get("sessions")))
        cohort[task_id] = (1, reviewed, accepted, first_pass, reworked)  # in GROUP_FIELDS order
        for key in zip(DIMENSIONS, labels):
            _tally(groups, key, cohort[task_id])

    # Last, because a task outside the range can be what ran alongside.
    for task_id, label in overlap_labels(runs, cohort).items():
        _tally(groups, ("overlap", label), cohort[task_id])

    selected.sort(key=lambda item: item[:2])
    reviewed_total = counts["reviewed"]
    summary: dict[str, Any] = {name: counts[name] for name in _COUNTS}
    summary["minutes"] = minutes_sum if counts["timed_entries"] else None
    summary["coverage"] = _rate(reviewed_total, counts["eligible"])
    summary["acceptance"] = _rate(counts["accepted"], reviewed_total)
    summary["first_pass_rate"] = _rate(counts["first_pass"], reviewed_total)
    summary["rework_rate"] = _rate(counts["reworked"], reviewed_total)
    summary["reopen_rate"] = _rate(counts["reopened_7d"], counts["mature"])

    return {
        "version": REPORT_VERSION,
        "enabled": enabled,
        "retention_days": retention_days,
        "timezone": zone.key,
        "start": first_day.isoformat(),
        "end": last_day.isoformat(),
        "as_of": math.floor(clock),
        "partial": (
            starts < clock - retention_days * DAY_SECONDS
            or not any(start <= starts and covered_to <= end for start, end in tracked)
        ),
        "summary": summary,
        "groups": [
            {"dimension": dimension, "label": label, **dict(zip(GROUP_FIELDS, groups[dimension, label]))}
            for dimension in DIMENSIONS
            for label in sorted(label for group, label in groups if group == dimension)
        ],
        # The daemon replaces this with the token history index's reading.
        "resources": {"processed_tokens": None, "status": "unavailable"},
        "rows": [_row(task, review, private) for _, _, task, review in selected[offset : offset + limit]],
        "total": total,
        "offset": offset,
    }


def page_of(args: dict[str, Any]) -> tuple[int, int]:
    """The ``offset`` and ``limit`` of the page of rows that ``args`` asks for."""
    return (
        _whole(args, "offset", default=0, low=0, high=None),
        _whole(args, "limit", default=MAX_LIMIT, low=1, high=MAX_LIMIT),
    )


# The summary counts, in the order the protocol lists them.
_COUNTS: Final = (
    "eligible", "reviewed", "accepted", "needs_work", "discarded", "unreviewed", "ignored", "attempts",
    "first_pass", "reworked", "reopened", "mature", "reopened_7d", "entries", "timed_entries", "timed_accepted",
)  # fmt: skip


class _Review:
    """What a task's standing history says about how it was reviewed."""

    __slots__ = ("accepted_at", "first", "minutes", "reopened", "reopened_in_time", "reworked")

    def __init__(self) -> None:
        self.first: str | None = None  # the first review action
        self.accepted_at: float | None = None  # the first acceptance
        self.reworked = False
        self.reopened = False
        self.reopened_in_time = False  # within 168 hours of the first acceptance
        self.minutes: list[int | None] = []  # one per review entry


def _replay(history: object) -> _Review:
    if type(history) is not list:
        raise _unreadable()
    review = _Review()
    for entry in history:
        if not isinstance(entry, dict) or type(entry.get("undone")) is not bool:
            raise _unreadable()
        if entry["undone"]:
            continue
        action = entry.get("action")
        if action in REVIEW_ACTIONS:
            if review.first is None:
                review.first = action
            review.minutes.append(_minutes(entry.get("minutes")))
            if action == "needs_work":
                review.reworked = True
            elif action == "accept" and review.accepted_at is None:
                review.accepted_at = _epoch(entry.get("at"))
        elif action == "reopen":
            review.reworked = review.reopened = True
            # A reopen stamped before the acceptance means the clock was set
            # back, so how long it took is unknown.
            if (
                review.accepted_at is not None
                and 0 <= _epoch(entry.get("at")) - review.accepted_at <= MATURITY_SECONDS
            ):
                review.reopened_in_time = True
        elif action == "edit" and review.minutes:
            # An edit that names minutes corrects the latest review entry.
            # Undo is last in, first out, so that entry is still standing.
            # The store has already written the correction on the review. A
            # review without minutes was cleared by a later edit, so an
            # earlier one must not bring its value back.
            corrected = _minutes(entry.get("minutes"))
            if corrected is not None and review.minutes[-1] is not None:
                review.minutes[-1] = corrected
    return review


def _row(task: dict[str, Any], review: _Review, private: bool) -> dict[str, Any]:
    timed = [minutes for minutes in review.minutes if minutes is not None]
    sessions = task.get("sessions")
    row = {
        "id": task["id"],
        "revision": task["revision"],
        "state": task["state"],
        "provider": _provider(task),
        "category": _category(task),
        "completed_at": task["completed_at"],
        "attempts": task["attempts"],
        "children": task["children"],
        "sessions": sessions if type(sessions) is int and sessions > 0 else None,
        "minutes": sum(timed) if timed else None,
        "first_pass": None if review.first is None else review.first == "accept",
        "reworked": review.reworked,
        "reopened": review.reopened,
    }
    if private:
        if task.get("latest_at") is not None:
            row["latest_at"] = task["latest_at"]
        alias = task.get("alias")
        row["alias"] = alias if type(alias) is str else None
        row["history"] = [{name: entry.get(name) for name in _HISTORY_FIELDS} for entry in task["history"]]
    return row


def _latest(task: dict[str, Any], completed_at: float) -> float:
    """The task's latest completion. A snapshot without one has only the first."""
    latest = task.get("latest_at")
    return completed_at if latest is None else _epoch(latest)


def _tally(groups: dict[tuple[str, str], list[int]], key: tuple[str, str], marks: tuple[int, ...]) -> None:
    groups[key] = [count + mark for count, mark in zip(groups.get(key, [0] * len(marks)), marks)]


def _runs(task: dict[str, Any]) -> list[Run]:
    """The task's attempts with a known start. The store leaves ``runs`` out when there are none."""
    try:
        runs = [
            Run(task["id"], session, _epoch(start), _epoch(end), first)
            for session, start, end, first in task.get("runs", ())
        ]
    except (TypeError, ValueError):
        raise _unreadable() from None
    if not all(run.start < run.end for run in runs):
        raise _unreadable()
    return runs


def _provider(task: dict[str, Any]) -> str:
    provider = task.get("provider")
    return provider if type(provider) is str and provider else "unknown"


def _category(task: dict[str, Any]) -> str | None:
    category = task.get("category")
    return category if type(category) is str and category else None


def _workflow(children: int, sessions: object) -> str:
    if children > 0:
        return "delegated"
    if type(sessions) is not int or sessions < 1:
        return "unknown"
    return "multi_session" if sessions > 1 else "single_session"


def _minutes(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= MAX_MINUTES else None


def _rate(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def _epoch(value: object) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise _unreadable()
    return float(value)


def _intervals(value: object) -> list[tuple[float, float]]:
    if value is None:
        return []
    if type(value) is not list or any(type(pair) not in (list, tuple) or len(pair) != 2 for pair in value):
        raise _unreadable()
    return [(_epoch(start), _epoch(end)) for start, end in value]


def _count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise _unreadable()
    return value


def _flag(args: dict[str, Any], name: str) -> bool:
    value = args.get(name)
    if value is None:
        return False
    if type(value) is not bool:
        raise _invalid(f"{name} must be true or false.")
    return value


def _scope(args: dict[str, Any]) -> str | None:
    value = args.get("scope")
    if value is not None and (type(value) is not str or value not in SCOPES):
        raise _invalid("scope must be all or needs_work.")
    return value


def _whole(args: dict[str, Any], name: str, *, default: int, low: int, high: int | None) -> int:
    value = args.get(name)
    if value is None:
        return default
    if type(value) is not int or value < low or (high is not None and value > high):
        limits = f"from {low} to {high}" if high is not None else f"{low} or more"
        raise _invalid(f"{name} must be a whole number, {limits}.")
    return value


def _dates(args: dict[str, Any], zone: ZoneInfo, now: float) -> tuple[date, date]:
    """The first and last local date of the range, both inside it."""
    start, end = args.get("start"), args.get("end")
    if start is None and end is None:
        days = _whole(args, "days", default=DEFAULT_DAYS, low=1, high=MAX_DAYS)
        try:
            today = datetime.fromtimestamp(now, zone).date()
            return today - timedelta(days=days - 1), today
        except (OSError, OverflowError, ValueError):
            raise _invalid("The clock is outside the dates a report can cover.") from None
    if args.get("days") is not None or start is None or end is None:
        raise _invalid("Send days, or start and end together.")
    first, last = _date(start), _date(end)
    if not 0 <= (last - first).days < MAX_DAYS:
        raise _invalid(f"The range must run forward and cover at most {MAX_DAYS} dates.")
    return first, last


def _date(value: object) -> date:
    try:
        parsed = date.fromisoformat(value) if type(value) is str else None
    except ValueError:
        parsed = None
    if parsed is None or parsed.isoformat() != value:
        raise _invalid("A date must be written as YYYY-MM-DD.")
    return parsed


def _midnight(day: date, zone: ZoneInfo) -> float:
    """The first instant of a local date, also when the clocks skip midnight."""
    epoch = resolve_local_epoch(day, time(), zone)
    if epoch is None:
        raise _invalid("The range is outside the dates a report can cover.")
    return epoch


def _zone(saved: object) -> ZoneInfo:
    """The saved zone, or the Mac's own zone by name when the saved value is ``local``."""
    if saved == "local":
        for name in _local_zone_names():
            zone = _named_zone(name)
            if zone is not None:
                return zone
        return ZoneInfo("UTC")
    zone = _named_zone(saved)
    if zone is None:
        raise _unreadable()
    return zone


def _local_zone_names() -> Iterable[str]:
    yield os.environ.get("TZ", "").lstrip(":")
    try:
        # /etc/localtime links to .../zoneinfo/<Area>/<City>.
        yield os.readlink("/etc/localtime").partition("zoneinfo/")[2]
    except OSError:
        return


def _named_zone(name: object) -> ZoneInfo | None:
    if type(name) is not str or not name:
        return None
    try:
        return ZoneInfo(name)
    except (OSError, ValueError, ZoneInfoNotFoundError):
        return None


def _invalid(message: str) -> OutcomeReportError:
    return OutcomeReportError("invalid_args", message)


def _unreadable() -> OutcomeReportError:
    return OutcomeReportError("unavailable", "The outcome records could not be read.")
