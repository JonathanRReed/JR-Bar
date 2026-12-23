"""``jrbar outcomes``: which agent sessions the person kept, by project.

It asks the running monitor for ``outcomes_report`` (docs/CORE-PROTOCOL.md,
"Outcomes") and prints it. It computes nothing, reads none of the monitor's
files, and never sends ``outcomes_review``, so no session title can reach its
output.

    jrbar outcomes                     the last 7 days, in words
    jrbar outcomes --days 30 --csv     one line per session, for a spreadsheet
    jrbar outcomes --days 30 --json    the report document with every session
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from .cli_control import ControlError, CoreConnection, default_socket_path
from .outcome_report import DEFAULT_DAYS, MAX_DAYS, REPORT_VERSION

#: A report may queue behind other reads.
REPLY_TIMEOUT = 10.0
#: A spreadsheet reads a cell that starts with one of these as a formula.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
CSV_FIELDS = ("finished_at", "provider", "project", "state", "turns")
COLUMNS = (("kept", "Kept"), ("not_kept", "Not kept"), ("skipped", "Skipped"), ("unreviewed", "Not reviewed"))
TOO_OLD = "the running JR-Bar is too old to report outcomes. Update JR-Bar and try again."
OTHER_VERSION = "the running JR-Bar and this jrbar command are different versions. Update them together."


def read_report(socket_path: Path, *, days: int, rows: bool) -> dict[str, Any]:
    with CoreConnection(socket_path, timeout=REPLY_TIMEOUT) as core:
        if "outcomes" not in (core.document("hello").get("capabilities") or ()):
            raise ControlError(TOO_OLD, 1)
        report = core.command("outcomes_report", {"days": days, "rows": rows})
    if report.get("version") != REPORT_VERSION:
        raise ControlError(OTHER_VERSION, 1)
    return report


def _local(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M")


def _span(days: int) -> str:
    return "last day" if days == 1 else f"last {days} days"


def sentence(report: dict[str, Any]) -> str:
    """The report in one sentence, as History says it."""
    count, span = report["sessions"], _span(report["days"])
    if not count:
        return f"No sessions finished in the {span}."
    left = f", with {report['unreviewed']} not reviewed" if report["unreviewed"] else ""
    return f"You kept {report['kept']} of the {count} session{'' if count == 1 else 's'} that finished in the {span}{left}."


def render_text(report: dict[str, Any]) -> str:
    lines = [sentence(report)]
    if not report["enabled"]:
        lines.append("Outcome tracking is off. Turn on Track outcomes in Settings > Advanced > Privacy.")
    if report["complete_from"] is not None:
        lines.append(f"Records are complete only from {_local(report['complete_from'])}.")
    if report["projects"]:
        table = [("Project", *(title for _, title in COLUMNS))]
        table += [
            (row["project"] or "Unknown project", *(str(row[name]) for name, _ in COLUMNS))
            for row in report["projects"]
        ]
        widths = [max(map(len, column)) for column in zip(*table, strict=True)]
        lines.append("")
        lines += [
            "  ".join([line[0].ljust(widths[0]), *(cell.rjust(width) for cell, width in zip(line[1:], widths[1:]))])
            for line in table
        ]
    return "\n".join(lines) + "\n"


def write_csv(report: dict[str, Any], out: TextIO) -> None:
    """One line per session. A cell a spreadsheet would run gets an apostrophe."""
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_FIELDS)
    for row in report["rows"]:
        values = {**row, "finished_at": _local(row["finished_at"]), "project": row["project"] or ""}
        cells = [str(values[name]) for name in CSV_FIELDS]
        writer.writerow(["'" + cell if cell.startswith(FORMULA_STARTS) else cell for cell in cells])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jrbar outcomes",
        description="Which finished agent sessions you kept, by project, from the running JR-Bar.",
    )
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS, help=f"how far back, 1 to {MAX_DAYS} (default {DEFAULT_DAYS})")
    form = parser.add_mutually_exclusive_group()
    form.add_argument("--csv", action="store_true", help="one line per session, without its title")
    form.add_argument("--json", action="store_true", help="the report document, with every session")
    parser.add_argument("--socket", type=Path, default=None, help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None, *, stdout: TextIO | None = None, stderr: TextIO | None = None) -> int:
    options = build_parser().parse_args(argv)
    out, err = stdout or sys.stdout, stderr or sys.stderr
    rows = options.csv or options.json
    try:
        if not 1 <= options.days <= MAX_DAYS:
            raise ControlError(f"--days takes 1 to {MAX_DAYS}", 2)
        report = read_report(options.socket or default_socket_path(), days=options.days, rows=rows)
    except ControlError as exc:
        print(f"jrbar outcomes: {exc}", file=err)
        return exc.status
    if options.json:
        out.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    elif options.csv:
        write_csv(report, out)
    else:
        out.write(render_text(report))
    if rows and len(report["rows"]) < report["sessions"]:
        print(f"jrbar outcomes: only the newest {len(report['rows'])} of {report['sessions']} sessions are listed", file=err)
    return 0


__all__ = ["main", "read_report", "render_text", "sentence", "write_csv"]
