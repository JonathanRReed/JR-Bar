"""``jrbar outcomes``: which finished agent work the person kept.

It asks the running monitor for ``outcomes_report`` (docs/CORE-PROTOCOL.md,
"Outcomes") and prints the totals or writes them to a file. It computes no
total and no rate, reads none of the monitor's files, and never sends
``outcomes_review``, so no alias or review history can reach its output.

    jrbar outcomes                        the last 7 days, in words
    jrbar outcomes --days 30 --json       the report document
    jrbar outcomes --start 2026-11-30 --end 2026-12-06 --rows
    jrbar outcomes export --days 30 --format csv --output ./outcomes.csv

Only the fields the protocol names are kept, and each must have its
documented type. A text field must be an identifier, a date or a time zone
name, so free text cannot pass. docs/OUTCOMES-EXPORT.md has the file formats.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import re
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime, tzinfo
from pathlib import Path
from typing import Any, TextIO
from zoneinfo import ZoneInfo

from .cli_control import ControlError, CoreConnection, default_socket_path
from .private_io import atomic_private_write

REPORT_VERSION = 1
DEFAULT_DAYS = 7
MAX_DAYS = 366
#: Rows asked for at a time, the most ``outcomes_report`` returns.
PAGE_LIMIT = 100
#: How often a read of every row starts again after the records changed.
READ_ATTEMPTS = 3
#: A report over a year of records may queue behind other reads.
REPLY_TIMEOUT = 10.0
#: A spreadsheet reads a cell that starts with one of these as a formula.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")

TOO_OLD = "the running JR-Bar is too old to report outcomes. Update JR-Bar and try again."
KEPT_CHANGING = "the outcome records kept changing while they were read. Try again."

_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_ZONE = re.compile(r"[A-Za-z][A-Za-z0-9._+/-]{0,63}")


class _Unreadable(Exception):
    """A report field is missing or is not its documented type. The message
    is the field's name, never its value."""


def _count(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise ValueError
    return value


def _number(value: Any) -> int | float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError
    return value


def _rate(value: Any) -> int | float:
    if _number(value) > 1:
        raise ValueError
    return value


def _flag(value: Any) -> bool:
    if type(value) is not bool:
        raise ValueError
    return value


def _matching(pattern: re.Pattern[str]) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError
        return value

    return check


def _day(value: Any) -> str:
    if not isinstance(value, str) or not _DAY.fullmatch(value):
        raise ValueError
    date.fromisoformat(value)
    return value


def _or_null(check: Callable[[Any], Any]) -> Callable[[Any], Any]:
    return lambda value: None if value is None else check(value)


_word = _matching(_WORD)

# Each table is the whole list of fields kept from that part of the reply,
# in the order the CSV writes them.
_REPORT_FIELDS: dict[str, Callable[[Any], Any]] = {
    "version": _count,
    "enabled": _flag,
    "retention_days": _count,
    "timezone": _matching(_ZONE),
    "start": _day,
    "end": _day,
    "as_of": _number,
    "partial": _flag,
    "total": _count,
    "offset": _count,
}
_SUMMARY_FIELDS: dict[str, Callable[[Any], Any]] = {
    **dict.fromkeys(
        (
            "eligible", "reviewed", "accepted", "needs_work", "discarded", "unreviewed",
            "ignored", "attempts", "first_pass", "reworked", "reopened", "mature",
            "reopened_7d", "entries", "timed_entries", "timed_accepted",
        ),
        _count,
    ),
    "minutes": _or_null(_count),
    **dict.fromkeys(
        ("coverage", "acceptance", "first_pass_rate", "rework_rate", "reopen_rate"),
        _or_null(_rate),
    ),
}
_GROUP_COUNTS = ("eligible", "reviewed", "accepted", "first_pass", "reworked")
_GROUP_FIELDS: dict[str, Callable[[Any], Any]] = {
    "dimension": _word,
    "label": _word,
    **dict.fromkeys(_GROUP_COUNTS, _count),
}
_RESOURCE_FIELDS: dict[str, Callable[[Any], Any]] = {
    "processed_tokens": _or_null(_count),
    "status": _word,
}
_ROW_FIELDS: dict[str, Callable[[Any], Any]] = {
    "id": _word,
    "revision": _count,
    "state": _word,
    "provider": _word,
    "category": _or_null(_word),
    "completed_at": _number,
    "attempts": _count,
    "children": _count,
    "sessions": _or_null(_count),
    "minutes": _or_null(_count),
    "first_pass": _or_null(_flag),
    "reworked": _flag,
    "reopened": _flag,
}


def _keep(source: Any, fields: dict[str, Callable[[Any], Any]], where: str) -> dict[str, Any]:
    if not isinstance(source, dict):
        raise _Unreadable(where)
    kept = {}
    for name, check in fields.items():
        try:
            kept[name] = check(source[name])
        except (KeyError, ValueError):
            raise _Unreadable(f"{where}.{name}" if where else name) from None
    return kept


def _keep_each(source: Any, fields: dict[str, Callable[[Any], Any]], where: str) -> list[dict[str, Any]]:
    if not isinstance(source, list):
        raise _Unreadable(where)
    return [_keep(item, fields, where) for item in source]


def clean_report(result: dict[str, Any]) -> dict[str, Any]:
    """The reply with only its documented fields, each of its documented
    type. Anything else the monitor sent is dropped."""
    version = result.get("version")
    if version != REPORT_VERSION or type(version) is not int:
        raise ControlError(
            f"this jrbar reads version {REPORT_VERSION} of the outcomes report and the "
            "running JR-Bar sent another. Update JR-Bar and the jrbar command together.",
            1,
        )
    try:
        report = _keep(result, _REPORT_FIELDS, "")
        report["summary"] = _keep(result.get("summary"), _SUMMARY_FIELDS, "summary")
        report["groups"] = _keep_each(result.get("groups"), _GROUP_FIELDS, "groups")
        report["resources"] = _keep(result.get("resources"), _RESOURCE_FIELDS, "resources")
        report["rows"] = _keep_each(result.get("rows"), _ROW_FIELDS, "rows")
    except _Unreadable as exc:
        raise ControlError(
            f"the outcomes report from the running JR-Bar has no usable {exc} field. Nothing was written.",
            1,
        ) from None
    return report


# MARK: - Reading


def range_arguments(days: int | None, start: str | None, end: str | None) -> dict[str, Any]:
    """The ``outcomes_report`` range for the flags as typed. ``--start`` and
    ``--end`` are both included in the range."""
    if days is not None:
        if start is not None or end is not None:
            raise ControlError("give --days, or --start with --end, not both", 2)
        if not 1 <= days <= MAX_DAYS:
            raise ControlError(f"--days takes 1 to {MAX_DAYS}", 2)
        return {"days": days}
    if start is None and end is None:
        return {"days": DEFAULT_DAYS}
    if start is None or end is None:
        raise ControlError("--start and --end go together", 2)
    try:
        first, last = date.fromisoformat(_day(start)), date.fromisoformat(_day(end))
    except ValueError:
        raise ControlError("--start and --end take a date like 2026-11-30", 2) from None
    if last < first:
        raise ControlError("--end is before --start", 2)
    if (last - first).days >= MAX_DAYS:
        raise ControlError(f"a range covers at most {MAX_DAYS} dates", 2)
    return {"start": start, "end": end}


def _page(core: CoreConnection, where: dict[str, Any], offset: int) -> tuple[dict[str, Any], str | None]:
    """One page of rows, and the token of the reading the monitor kept for
    the pages after it. An older monitor keeps none."""
    result = core.command("outcomes_report", {**where, "rows": True, "offset": offset, "limit": PAGE_LIMIT})
    report = clean_report(result)
    if report["offset"] != offset:
        raise ControlError("the running JR-Bar answered with a different page of rows than the one asked for", 1)
    reading = result.get("reading")
    return report, reading if isinstance(reading, str) and _WORD.fullmatch(reading) else None


def _counted(report: dict[str, Any]) -> tuple[Any, ...]:
    """What every page of one read must agree on."""
    return (
        report["start"], report["end"], report["timezone"], report["total"],
        report["summary"], report["groups"],
    )


def _with_every_row(core: CoreConnection, where: dict[str, Any]) -> dict[str, Any]:
    """The report with all of its task rows. Each page carries the totals, so
    a page whose totals differ from the first page's means the records
    changed between the two, and the read starts again."""
    for _attempt in range(READ_ATTEMPTS):
        first, reading = _page(core, where, 0)
        # ``days`` ends today. Later pages name the first page's dates so a
        # read across midnight stays on one range.
        rest = {"start": first["start"], "end": first["end"]}
        if reading is not None:
            # The monitor answers these pages from the reading it kept, so it
            # reads its records once for the whole report.
            rest["reading"] = reading
        rows = list(first["rows"])
        try:
            while len(rows) < first["total"]:
                page, _ = _page(core, rest, len(rows))
                if _counted(page) != _counted(first) or not page["rows"]:
                    break
                rows.extend(page["rows"])
        except ControlError as refusal:
            if reading is None or refusal.code != "not_found":
                raise
            continue  # The monitor dropped the reading. Read again.
        if len(rows) == first["total"] == len({row["id"] for row in rows}):
            return {**first, "rows": rows}
    raise ControlError(KEPT_CHANGING, 1)


def read_report(socket_path: Path, where: dict[str, Any], *, rows: bool) -> dict[str, Any]:
    """One cleaned report from the monitor at ``socket_path``."""
    with CoreConnection(socket_path, timeout=REPLY_TIMEOUT) as core:
        capabilities = core.document("hello").get("capabilities")
        if not isinstance(capabilities, list) or "outcomes" not in capabilities:
            raise ControlError(TOO_OLD, 1)
        if rows:
            return _with_every_row(core, where)
        return clean_report(core.command("outcomes_report", where))


# MARK: - Words


def _zone(name: str) -> tuple[tzinfo, str]:
    try:
        return ZoneInfo(name), ""
    except (KeyError, OSError, ValueError):  # a zone this Python has no data for
        return UTC, " UTC"


def _local(epoch: float, zone: tuple[tzinfo, str]) -> str:
    return datetime.fromtimestamp(epoch, zone[0]).strftime("%Y-%m-%d %H:%M") + zone[1]


def _share(part: int, whole: int, rate: float | None) -> str:
    """"7 of 10 (70%)", with the monitor's own rate."""
    return "Insufficient data" if rate is None else f"{part} of {whole} ({rate:.0%})"


def _aligned(table: list[tuple[str, ...]], *, numbers_from: int | None = None) -> list[str]:
    """Columns padded to their widest cell, numbers to the right."""
    widths = [max(len(line[column]) for line in table) for column in range(len(table[0]))]
    return [
        "  ".join(
            cell.rjust(widths[column])
            if numbers_from is not None and column >= numbers_from
            else cell.ljust(widths[column])
            for column, cell in enumerate(line)
        ).rstrip()
        for line in table
    ]


def _words(value: str | None) -> str:
    return "-" if value is None else value.replace("_", " ")


def render_text(report: dict[str, Any]) -> str:
    """The report in words. Every figure is one the monitor sent."""
    summary = report["summary"]
    zone = _zone(report["timezone"])
    dates = report["start"] if report["start"] == report["end"] else f"{report['start']} to {report['end']}"
    lines = [f"Outcomes, {dates} ({report['timezone']}), as of {_local(report['as_of'], zone)}"]
    eligible = summary["eligible"]
    if eligible:
        lines.append(
            f"{eligible} task{'s' if eligible != 1 else ''}: {summary['accepted']} accepted, "
            f"{summary['needs_work']} need{'s' if summary['needs_work'] == 1 else ''} work, "
            f"{summary['discarded']} discarded, "
            f"{summary['unreviewed']} unreviewed"
        )
    else:
        lines.append("No tasks to report in this range.")
    if not report["enabled"]:
        lines.append(
            "Outcome tracking is off. Turn on Track outcomes in Settings > Advanced > Privacy to record finished work."
        )
    if report["partial"]:
        lines.append(
            "Tracking covers only part of this range. It was off for some of it, "
            "or the range starts before the retention limit."
        )
    ignored = summary["ignored"]
    if ignored:
        lines.append(f"{ignored} ignored task{' is' if ignored == 1 else 's are'} left out of every other figure.")
    if not eligible:
        return "\n".join(lines)
    minutes = summary["minutes"]
    resources = report["resources"]
    tokens = resources["processed_tokens"]
    reviewed = summary["reviewed"]
    lines.append("")
    lines += _aligned([
        ("Review coverage", _share(reviewed, eligible, summary["coverage"]),
         "tasks with a decision"),
        ("Current acceptance", _share(summary["accepted"], reviewed, summary["acceptance"]),
         "reviewed tasks that are accepted now"),
        ("First-pass acceptance", _share(summary["first_pass"], reviewed, summary["first_pass_rate"]),
         "reviewed tasks whose first decision was Accept"),
        ("Rework", _share(summary["reworked"], reviewed, summary["rework_rate"]),
         "reviewed tasks marked Needs work or reopened"),
        ("Reopened in 7 days", _share(summary["reopened_7d"], summary["mature"], summary["reopen_rate"]),
         "first acceptances at least 168 hours old that were reopened in that time"),
        ("Human review time", "none logged" if minutes is None else f"{minutes} min",
         f"logged on {summary['timed_entries']} of {summary['entries']} review entries, "
         f"for {summary['timed_accepted']} of {summary['accepted']} accepted tasks"),
        ("Attempts", str(summary["attempts"]), "completions across these tasks"),
        ("Tokens processed", _words(resources["status"]) if tokens is None else str(tokens),
         "all local sessions on these dates, not only these tasks"),
    ])
    dimensions = list(dict.fromkeys(group["dimension"] for group in report["groups"]))
    for dimension in dimensions:
        table = [(f"By {_words(dimension)}", *(_words(name) for name in _GROUP_COUNTS))]
        table += [
            (f"  {_words(group['label'])}", *(str(group[name]) for name in _GROUP_COUNTS))
            for group in report["groups"]
            if group["dimension"] == dimension
        ]
        lines.append("")
        lines += _aligned(table, numbers_from=1)
    if report["rows"]:
        table = [("Completed", "State", "Provider", "Category", "Attempts", "Minutes", "Task")]
        table += [
            (
                _local(row["completed_at"], zone), _words(row["state"]), row["provider"],
                _words(row["category"]), str(row["attempts"]),
                "unknown" if row["minutes"] is None else str(row["minutes"]), row["id"],
            )
            for row in report["rows"]
        ]
        lines.append("")
        lines += _aligned(table)
    return "\n".join(lines)


# MARK: - Files


def csv_cell(value: Any) -> str:
    """One CSV cell. Null is empty, a number is written bare, and a text
    cell a spreadsheet would run as a formula gets a leading apostrophe."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    text = str(value)
    return "'" + text if text.startswith(FORMULA_STARTS) else text


def csv_text(table: list[list[Any]]) -> str:
    """The table as RFC 4180 CSV: CRLF line ends, and a cell holding a comma,
    a quote or a line break is quoted with its quotes doubled."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, dialect="excel")
    for line in table:
        writer.writerow([csv_cell(value) for value in line])
    return buffer.getvalue()


def totals_table(report: dict[str, Any]) -> list[list[Any]]:
    """One line per figure: the range, the summary, each group, the resources."""
    table: list[list[Any]] = [["section", "dimension", "label", "field", "value"]]
    table += [["report", "", "", name, report[name]] for name in _REPORT_FIELDS if name != "offset"]
    table += [["summary", "", "", name, value] for name, value in report["summary"].items()]
    table += [
        ["group", group["dimension"], group["label"], name, group[name]]
        for group in report["groups"]
        for name in _GROUP_COUNTS
    ]
    table += [["resources", "", "", name, value] for name, value in report["resources"].items()]
    return table


def rows_table(report: dict[str, Any]) -> list[list[Any]]:
    """One line per task, each stamped with the report version and ``as_of``."""
    table: list[list[Any]] = [["version", "as_of", *_ROW_FIELDS]]
    table += [
        [report["version"], report["as_of"], *(row[name] for name in _ROW_FIELDS)]
        for row in report["rows"]
    ]
    return table


def json_text(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2, sort_keys=True) + "\n"


def _already_there(path: Path) -> ControlError:
    return ControlError(
        f"{path} already exists. An export never replaces a file. Name a new file, or move that one first.",
        1,
    )


def refuse_taken_path(path: Path) -> None:
    """Refuse before the monitor is asked for anything."""
    if os.path.lexists(path):
        raise _already_there(path)
    if not path.parent.is_dir():
        raise ControlError(f"the folder {path.parent} does not exist", 1)


def write_new_file(path: Path, text: str) -> None:
    """Publish ``text`` at ``path`` whole, readable by the owner only, and
    only when nothing is there. The folder's own mode is left alone."""
    try:
        atomic_private_write(path, text, overwrite=False, tighten_parent=False)
    except FileExistsError:
        raise _already_there(path) from None
    except OSError as exc:
        raise ControlError(f"could not write {path}: {exc.strerror or exc}", 1) from None


# MARK: - Commands


def _add_shared(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--days", type=int, help=f"this many local dates ending today, 1 to {MAX_DAYS} (default {DEFAULT_DAYS})"
    )
    parser.add_argument("--start", metavar="YYYY-MM-DD", help="the first date of a range, with --end")
    parser.add_argument("--end", metavar="YYYY-MM-DD", help="the last date of the range, included")
    parser.add_argument(
        "--rows", action="store_true", help="also one line per task, with no alias and no review history"
    )
    parser.add_argument("--socket", type=Path, default=None, help=argparse.SUPPRESS)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jrbar outcomes",
        description="Which finished agent work you kept, from the running JR-Bar. Totals only unless you add --rows.",
        epilog="jrbar outcomes export --format csv --output FILE writes the same report to a new file. "
        "See jrbar outcomes export --help.",
    )
    _add_shared(parser)
    parser.add_argument("--json", action="store_true", help='the report document, with "version": 1')
    return parser


def build_export_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jrbar outcomes export",
        description="Write the outcomes report to a new file that only you can read. An existing file is never replaced.",
    )
    _add_shared(parser)
    parser.add_argument(
        "--format", required=True, choices=("json", "csv"),
        help="json is the report document. csv is the totals, or with --rows the task lines.",
    )
    parser.add_argument("--output", required=True, type=Path, metavar="FILE", help="the file to create")
    return parser


def main(argv: list[str] | None = None, *, stdout: TextIO | None = None, stderr: TextIO | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    out, err = stdout or sys.stdout, stderr or sys.stderr
    exporting = args[:1] == ["export"]
    options = build_export_parser().parse_args(args[1:]) if exporting else build_parser().parse_args(args)
    try:
        where = range_arguments(options.days, options.start, options.end)
        socket_path = options.socket or default_socket_path()
        if not exporting:
            report = read_report(socket_path, where, rows=options.rows)
            out.write(json_text(report) if options.json else render_text(report) + "\n")
            return 0
        path = options.output.expanduser()
        refuse_taken_path(path)
        report = read_report(socket_path, where, rows=options.rows)
        if options.format == "json":
            text = json_text(report)
        else:
            text = csv_text(rows_table(report) if options.rows else totals_table(report))
        write_new_file(path, text)
        held = f"{len(report['rows'])} task rows" if options.rows else "the totals"
        print(f"wrote {held} for {report['start']} to {report['end']} to {path}", file=out)
        return 0
    except ControlError as exc:
        print(f"jrbar outcomes: {exc}", file=err)
        return exc.status


__all__ = [
    "FORMULA_STARTS",
    "PAGE_LIMIT",
    "REPORT_VERSION",
    "clean_report",
    "csv_cell",
    "csv_text",
    "json_text",
    "main",
    "range_arguments",
    "read_report",
    "render_text",
    "rows_table",
    "totals_table",
]
