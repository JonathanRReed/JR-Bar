"""``jrbar report``: tokens and estimated cost by project, model, provider or day.

It asks the running monitor for ``usage_report`` (docs/CORE-PROTOCOL.md, "Usage
report") and prints it. It reads none of the monitor's files.

    jrbar report                                    the last 30 days by project
    jrbar report --from 2026-12-01 --by day --csv   one line per day, for a spreadsheet
    jrbar report --json                             the report document
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from .cli_control import ControlError, CoreConnection, default_socket_path
from .outcome_cli import FORMULA_STARTS, OTHER_VERSION
from .terminal_text import sanitize_terminal_text
from .usage_cli import provider_name
from .usage_report import GROUPS, REPORT_VERSION

#: The reply may queue behind a chart scan, as the app allows.
REPLY_TIMEOUT = 150.0
#: How long to keep asking while the index is still being read.
READING_SECONDS = 120.0
COUNTS = ("tokens", "tokens_in", "tokens_out", "cache_read", "cost_usd", "cost_share_pct",
          "estimated_tokens", "unpriced_tokens", "agents")
UNKNOWN_PROJECT = "Unknown project"
TOO_OLD = "the running JR-Bar is too old to report usage. Update JR-Bar and try again."


def read_report(
    socket_path: Path, args: dict[str, Any], *,
    clock: Callable[[], float] = time.monotonic, wait: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    end_by = clock() + READING_SECONDS
    while True:
        try:
            with CoreConnection(socket_path, timeout=REPLY_TIMEOUT) as core:
                report = core.command("usage_report", args)
        except ControlError as error:
            if error.code == "unknown_command":
                raise ControlError(TOO_OLD, 1) from None
            raise
        if report.get("version") != REPORT_VERSION:
            raise ControlError(OTHER_VERSION, 1)
        if not report["reading_files"] or clock() >= end_by:
            return report
        wait(1.0)


def _name(report: dict[str, Any], row: dict[str, Any]) -> str:
    if row["name"] is None:
        return UNKNOWN_PROJECT
    return provider_name(row["name"]) if report["by"] == "provider" else sanitize_terminal_text(row["name"])


def notes(report: dict[str, Any]) -> list[str]:
    """What the numbers leave out or guess, one sentence each."""
    total = report["total"]
    lines = [f"Costs are list-price estimates, not a bill. Prices are from {report['prices_as_of']}."]
    if total["estimated_tokens"]:
        models = ", ".join(
            f"{row['model']} as {row['priced_as']}" if row["priced_as"] not in (None, row["model"]) else row["model"]
            for row in report["estimated_models"]
        )
        lines.append(f"{total['estimated_tokens']:,} tokens use a stand-in price: {models}.")
    if total["unpriced_tokens"]:
        lines.append(f"{total['unpriced_tokens']:,} tokens have no price and add no cost: "
                     f"{', '.join(report['unpriced_models'])}.")
    if report["reading_files"]:
        lines.append("JR-Bar is still reading local history. These are the records read so far.")
    if report["unread_files"]:
        lines.append(f"{report['unread_files']:,} transcripts could not be read.")
    if report["unread_providers"]:
        lines.append("No history could be read for " + ", ".join(map(provider_name, report["unread_providers"])) + ".")
    return [sanitize_terminal_text(line) for line in lines]


def _cost(row: dict[str, Any]) -> str:
    return "No price" if row["tokens"] and row["unpriced_tokens"] == row["tokens"] else f"${row['cost_usd']:,.2f}"


def render_text(report: dict[str, Any]) -> str:
    title = f"{report['from']} to {report['to']} ({report['timezone']})"
    if not report["rows"]:
        return "\n".join([title, "", "No token history in these days.", *notes(report)[1:]]) + "\n"
    table = [(report["by"].title(), "Tokens", "Est. cost", "Share of cost", "Agents")]
    for row in [*report["rows"], report["total"]]:
        is_total = row is report["total"]
        share = None if is_total else row["cost_share_pct"]
        table.append((
            "Total" if is_total else _name(report, row), f"{row['tokens']:,}", _cost(row),
            "" if share is None else f"{share:.1f}%", f"{row['agents']:,}",
        ))
    widths = [max(map(len, column)) for column in zip(*table, strict=True)]
    lines = ["  ".join([line[0].ljust(widths[0]), *(cell.rjust(width) for cell, width in zip(line[1:], widths[1:]))])
             for line in table]
    return "\n".join([title, "", *lines, "", *notes(report)]) + "\n"


def write_csv(report: dict[str, Any], out: TextIO) -> None:
    """One line per row, each with the dates and the price date."""
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow((report["by"], *COUNTS, "from", "to", "prices_as_of"))
    for row in report["rows"]:
        name = UNKNOWN_PROJECT if row["name"] is None else row["name"]
        counts = ["" if row[key] is None else f"{row[key]:.6f}" if key == "cost_usd" else row[key] for key in COUNTS]
        # A cell a spreadsheet would run gets an apostrophe.
        writer.writerow(("'" + name if name.startswith(FORMULA_STARTS) else name, *counts,
                         report["from"], report["to"], report["prices_as_of"]))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jrbar report",
        description="Tokens and estimated cost of your agents' work on this Mac, from the running JR-Bar.",
    )
    parser.add_argument("--from", dest="first", metavar="DATE", help="first day, like 2026-12-01 (default 30 days)")
    parser.add_argument("--to", dest="last", metavar="DATE", help="last day, included (default today)")
    parser.add_argument("--by", choices=GROUPS, default="project", help="what each line is (default project)")
    form = parser.add_mutually_exclusive_group()
    form.add_argument("--csv", action="store_true", help="one line per row, for a spreadsheet")
    form.add_argument("--json", action="store_true", help="the report document")
    parser.add_argument("--socket", type=Path, default=None, help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None, *, stdout: TextIO | None = None, stderr: TextIO | None = None) -> int:
    options = build_parser().parse_args(argv)
    out, err = stdout or sys.stdout, stderr or sys.stderr
    args = {"by": options.by, "from": options.first, "to": options.last}
    try:
        report = read_report(options.socket or default_socket_path(), {k: v for k, v in args.items() if v is not None})
    except ControlError as exc:
        print(f"jrbar report: {exc}", file=err)
        return 2 if exc.code == "invalid_args" else exc.status
    if options.json:
        out.write(json.dumps(report, indent=2) + "\n")
    elif options.csv:
        write_csv(report, out)
        for note in notes(report):
            print(f"jrbar report: {note}", file=err)
    else:
        out.write(render_text(report))
    return 0


__all__ = ["main", "notes", "read_report", "render_text", "write_csv"]
