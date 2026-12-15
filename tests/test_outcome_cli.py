"""``jrbar outcomes`` and ``jrbar outcomes export`` against a fake monitor.

A Unix socket in a temporary folder plays the monitor: it sends ``hello``
and answers ``outcomes_report`` from a synthetic document, the acceptance
fixture in docs/CORE-PROTOCOL.md. No daemon, no real records.
"""

from __future__ import annotations

import csv
import io
import json
import os
import socket
import stat
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from jrbar import cli_entry, outcome_cli
from jrbar.cli_control import ControlError
from jrbar.outcome_cli import clean_report, csv_cell, csv_text, main, range_arguments

MIDNIGHT = 1_796_018_400  # 2026-11-30 00:00 in America/Chicago
HOUR = 3600

SUMMARY = {
    "eligible": 10, "reviewed": 7, "accepted": 5, "needs_work": 1, "discarded": 1,
    "unreviewed": 3, "ignored": 0, "attempts": 12, "first_pass": 4, "reworked": 3,
    "reopened": 1, "mature": 6, "reopened_7d": 1, "entries": 9, "timed_entries": 5,
    "timed_accepted": 4, "minutes": 62, "coverage": 0.7, "acceptance": 0.7142857142857143,
    "first_pass_rate": 0.5714285714285714, "rework_rate": 0.42857142857142855,
    "reopen_rate": 0.16666666666666666,
}


def _group(dimension: str, label: str, *counts: int) -> dict:
    return {"dimension": dimension, "label": label,
            **dict(zip(("eligible", "reviewed", "accepted", "first_pass", "reworked"), counts))}


GROUPS = [
    _group("provider", "codex", 6, 4, 3, 2, 2),
    _group("provider", "claude", 4, 3, 2, 2, 1),
    _group("category", "code", 7, 5, 4, 3, 2),
    _group("category", "uncategorized", 3, 2, 1, 1, 1),
    _group("workflow", "single_session", 8, 6, 4, 4, 2),
    _group("workflow", "delegated", 2, 1, 1, 0, 1),
]


def _row(number: int, state: str, provider: str, category: str | None, minutes: int | None,
         first_pass: bool | None, reworked: bool = False, reopened: bool = False,
         attempts: int = 1, children: int = 0) -> dict:
    return {
        "id": f"task{number:02d}", "revision": attempts + 1, "state": state, "provider": provider,
        "category": category, "completed_at": MIDNIGHT + (11 - number) * 15 * HOUR,
        "attempts": attempts, "children": children, "sessions": 1, "minutes": minutes,
        "first_pass": first_pass, "reworked": reworked, "reopened": reopened,
    }


# Newest first, as the monitor sends them.
ROWS = [
    _row(1, "accepted", "codex", "code", 12, True),
    _row(2, "accepted", "claude", "code", 20, True),
    _row(3, "accepted", "codex", None, None, True),
    _row(4, "needs_work", "claude", "code", 10, True, reworked=True, reopened=True),
    _row(5, "accepted", "codex", "code", 15, False, reworked=True, attempts=2, children=2),
    _row(6, "accepted", "claude", "code", 5, False, reworked=True, attempts=2),
    _row(7, "discarded", "codex", None, None, False),
    _row(8, "unreviewed", "codex", "code", None, None),
    _row(9, "unreviewed", "claude", None, None, None),
    _row(10, "unreviewed", "codex", "code", None, None, children=2),
]

REPORT = {
    "version": 1, "enabled": True, "retention_days": 30, "timezone": "America/Chicago",
    "start": "2026-11-30", "end": "2026-12-06", "as_of": 1_797_346_800, "partial": False,
    "summary": SUMMARY, "groups": GROUPS,
    "resources": {"processed_tokens": None, "status": "building"},
    "rows": [], "total": 10, "offset": 0,
}
EMPTY_SUMMARY = {
    **dict.fromkeys(SUMMARY, 0), "minutes": None, "coverage": None, "acceptance": None,
    "first_pass_rate": None, "rework_rate": None, "reopen_rate": None,
}


def paged(report: dict = REPORT, rows: list[dict] = ROWS) -> Callable[[dict], dict]:
    """Answers like ``outcomes_report``: rows only on request, one page of them."""

    def answer(command: dict) -> dict:
        args = command["args"]
        offset = args.get("offset", 0)
        page = rows[offset:offset + args.get("limit", 100)] if args.get("rows") else []
        return {"ok": True, "result": {**report, "rows": page, "total": len(rows), "offset": offset}}

    return answer


class FakeCore:
    """One client at a time: ``hello``, then a reply to each command from
    ``answer``. It records every command it was sent."""

    def __init__(self, path: Path, answer: Callable[[dict], dict],
                 capabilities: tuple[str, ...] = ("sessions", "history", "outcomes")) -> None:
        self.path = path
        self.answer = answer
        self.capabilities = list(capabilities)
        self.commands: list[dict] = []
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen(1)
        self.server.settimeout(5)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                connection.settimeout(5)
                try:
                    self._send(connection, {"t": "hello", "v": 1, "core_version": "test",
                                            "capabilities": self.capabilities})
                    buffer = b""
                    while chunk := connection.recv(65536):
                        buffer += chunk
                        while b"\n" in buffer:
                            line, buffer = buffer.split(b"\n", 1)
                            command = json.loads(line)
                            self.commands.append(command)
                            self._send(connection, {"t": "reply", "v": 1, "id": command["id"],
                                                    **self.answer(command)})
                except OSError:
                    continue

    @staticmethod
    def _send(connection: socket.socket, frame: dict) -> None:
        connection.sendall((json.dumps(frame) + "\n").encode())

    def close(self) -> None:
        self.server.close()


@pytest.fixture
def serve(short_tmp_path):
    """Start a fake monitor that answers with the given function."""
    cores: list[FakeCore] = []

    def start(answer: Callable[[dict], dict] | None = None, **options) -> FakeCore:
        cores.append(FakeCore(short_tmp_path / f"core{len(cores)}.sock", answer or paged(), **options))
        return cores[-1]

    yield start
    for core in cores:
        core.close()


def run(*args: str, core: FakeCore | None = None, socket_path: Path | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    path = core.path if core is not None else socket_path
    code = main([*args, *(["--socket", str(path)] if path else [])], stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def sent(core: FakeCore) -> list[dict]:
    return [command["args"] for command in core.commands]


def folder_names(folder: Path) -> list[str]:
    return sorted(entry.name for entry in folder.iterdir())


# MARK: - The report in words and as JSON


def test_the_week_in_words_uses_the_monitors_own_figures(serve) -> None:
    core = serve()
    code, out, err = run(core=core)
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "Outcomes, 2026-11-30 to 2026-12-06 (America/Chicago), as of 2026-12-15 09:00",
        "10 tasks: 5 accepted, 1 needs work, 1 discarded, 3 unreviewed",
        "",
        "Review coverage        7 of 10 (70%)  tasks with a decision",
        "Current acceptance     5 of 7 (71%)   reviewed tasks that are accepted now",
        "First-pass acceptance  4 of 7 (57%)   reviewed tasks whose first decision was Accept",
        "Rework                 3 of 7 (43%)   reviewed tasks marked Needs work or reopened",
        "Reopened in 7 days     1 of 6 (17%)   first acceptances at least 168 hours old that were reopened in that time",
        "Human review time      62 min         logged on 5 of 9 review entries, for 4 of 5 accepted tasks",
        "Attempts               12             completions across these tasks",
        "Tokens processed       building       all local sessions on these dates, not only these tasks",
        "",
        "By provider  eligible  reviewed  accepted  first pass  reworked",
        "  codex             6         4         3           2         2",
        "  claude            4         3         2           2         1",
        "",
        "By category      eligible  reviewed  accepted  first pass  reworked",
        "  code                  7         5         4           3         2",
        "  uncategorized         3         2         1           1         1",
        "",
        "By workflow       eligible  reviewed  accepted  first pass  reworked",
        "  single session         8         6         4           4         2",
        "  delegated              2         1         1           0         1",
    ]
    assert sent(core) == [{"days": 7}]


def test_json_is_the_report_document_with_no_rows_unless_asked(serve) -> None:
    core = serve()
    code, out, _ = run("--days", "30", "--json", core=core)
    assert code == 0
    assert json.loads(out) == REPORT
    assert sent(core) == [{"days": 30}]


def test_start_and_end_reach_the_monitor_as_typed_and_include_both_dates(serve) -> None:
    core = serve()
    assert run("--start", "2026-11-30", "--end", "2026-12-06", "--json", core=core)[0] == 0
    assert sent(core) == [{"start": "2026-11-30", "end": "2026-12-06"}]
    # 366 dates from the first to the last, both counted, is the most a range holds.
    assert range_arguments(None, "2026-01-01", "2027-01-01") == {"start": "2026-01-01", "end": "2027-01-01"}
    assert range_arguments(None, "2026-03-08", "2026-03-08") == {"start": "2026-03-08", "end": "2026-03-08"}


@pytest.mark.parametrize("flags", [
    ("--days", "0"),
    ("--days", "367"),
    ("--days", "7", "--start", "2026-11-30", "--end", "2026-12-06"),
    ("--start", "2026-11-30"),
    ("--end", "2026-12-06"),
    ("--start", "2026-12-06", "--end", "2026-11-30"),
    ("--start", "2026-01-01", "--end", "2027-01-02"),
    ("--start", "20261130", "--end", "2026-12-06"),
    ("--start", "2026-02-30", "--end", "2026-03-01"),
    ("--start", "yesterday", "--end", "today"),
])
def test_a_bad_range_is_refused_before_the_monitor_is_asked(serve, flags) -> None:
    core = serve()
    code, out, err = run(*flags, core=core)
    assert (code, out) == (2, "")
    assert err.startswith("jrbar outcomes: ")
    assert core.commands == []


def test_zero_denominators_say_insufficient_data_and_stay_null_in_json(serve) -> None:
    summary = {**EMPTY_SUMMARY, "eligible": 2, "unreviewed": 2, "attempts": 2, "coverage": 0.0}
    core = serve(paged({**REPORT, "summary": summary, "groups": []}, ROWS[7:9]))
    _, out, _ = run(core=core)
    lines = out.splitlines()
    assert "2 tasks: 0 accepted, 0 need work, 0 discarded, 2 unreviewed" in lines
    assert "Review coverage        0 of 2 (0%)        tasks with a decision" in lines
    for metric in ("Current acceptance", "First-pass acceptance", "Rework", "Reopened in 7 days"):
        assert any(line.startswith(metric) and "Insufficient data" in line for line in lines)
    assert any(line.startswith("Human review time      none logged") for line in lines)
    _, document, _ = run("--json", core=core)
    assert json.loads(document)["summary"]["acceptance"] is None
    assert json.loads(document)["summary"]["minutes"] is None


def test_off_partial_ignored_and_empty_are_said_in_words(serve) -> None:
    off = {**REPORT, "enabled": False, "partial": True, "summary": EMPTY_SUMMARY, "groups": [],
           "resources": {"processed_tokens": None, "status": "disabled"}}
    code, out, _ = run("--start", "2026-12-06", "--end", "2026-12-06", core=serve(paged(off, [])))
    assert code == 0
    assert out.splitlines() == [
        "Outcomes, 2026-11-30 to 2026-12-06 (America/Chicago), as of 2026-12-15 09:00",
        "No tasks to report in this range.",
        "Outcome tracking is off. Turn on Track outcomes in Settings > Advanced > Privacy to record finished work.",
        "Tracking covers only part of this range. It was off for some of it, "
        "or the range starts before the retention limit.",
    ]
    ignored = {**REPORT, "start": "2026-12-06", "summary": {**SUMMARY, "ignored": 2},
               "resources": {"processed_tokens": 48_200, "status": "ready"}}
    _, out, _ = run(core=serve(paged(ignored)))
    lines = out.splitlines()
    assert lines[0].startswith("Outcomes, 2026-12-06 (America/Chicago)")
    assert "2 ignored tasks are left out of every other figure." in lines
    assert any(line.startswith("Tokens processed       48200 ") for line in lines)


def test_a_time_zone_this_python_does_not_know_is_shown_in_utc(serve) -> None:
    _, out, _ = run("--rows", core=serve(paged({**REPORT, "timezone": "Mars/Olympus_Mons"}, ROWS[:1])))
    lines = out.splitlines()
    assert lines[0] == "Outcomes, 2026-11-30 to 2026-12-06 (Mars/Olympus_Mons), as of 2026-12-15 15:00 UTC"
    assert lines[-1].startswith("2026-12-06 12:00 UTC  accepted")


def test_rows_in_words_tell_unknown_minutes_from_zero(serve) -> None:
    rows = [{**ROWS[6], "minutes": 0}, ROWS[7]]
    _, out, _ = run("--rows", core=serve(paged(rows=rows)))
    assert out.splitlines()[-3:] == [
        "Completed         State       Provider  Category  Attempts  Minutes  Task",
        "2026-12-02 12:00  discarded   codex     -         1         0        task07",
        "2026-12-01 21:00  unreviewed  codex     code      1         unknown  task08",
    ]


# MARK: - Privacy


def test_only_documented_fields_leave_and_only_the_open_report_is_asked_for(serve, short_tmp_path) -> None:
    private = "Synthetic alias for a client"

    def answer(command: dict) -> dict:
        reply = paged()(command)
        result = reply["result"]
        result["alias"] = private
        result["summary"] = {**result["summary"], "alias": private}
        result["groups"] = [{**group, "note": private} for group in result["groups"]]
        result["rows"] = [
            {**row, "alias": private, "history": [{"action": "accept", "at": 1, "note": private}],
             "session": private, "cwd": private}
            for row in result["rows"]
        ]
        return reply

    core = serve(answer)
    written = []
    for index, flags in enumerate((("--format", "json"), ("--format", "csv"),
                                   ("--format", "json", "--rows"), ("--format", "csv", "--rows"))):
        target = short_tmp_path / f"export{index}"
        assert run("export", *flags, "--output", str(target), core=core)[0] == 0
        written.append(target.read_text(encoding="utf-8"))
    shown = [run(*flags, core=core)[1] for flags in ((), ("--rows",), ("--json",), ("--json", "--rows"))]
    for text in written + shown:
        assert private not in text
        assert "alias" not in text and "history" not in text
    assert json.loads(written[2]) == {**REPORT, "rows": ROWS}
    assert {command["name"] for command in core.commands} == {"outcomes_report"}
    for args in sent(core):
        assert set(args) <= {"days", "start", "end", "rows", "offset", "limit"}


@pytest.mark.parametrize(("where", "value"), [
    (("rows", 0, "category"), "=HYPERLINK(1)"),
    (("rows", 0, "category"), "Fix the login page"),
    (("rows", 0, "provider"), "codex, claude"),
    (("rows", 0, "id"), "../session"),
    (("rows", 0, "minutes"), -5),
    (("rows", 0, "first_pass"), "yes"),
    (("groups", 0, "label"), "Synthetic alias"),
    (("timezone",), "@zone"),
    (("start",), "2026-13-01"),
    (("summary", "coverage"), 1.5),
    (("summary", "eligible"), True),
    (("summary", "accepted"), "5"),
    (("resources", "status"), "see /tmp/notes"),
])
def test_a_value_of_the_wrong_kind_stops_the_export_and_is_not_repeated(serve, short_tmp_path, where, value) -> None:
    report = json.loads(json.dumps({**REPORT, "rows": ROWS}))
    node = report
    for key in where[:-1]:
        node = node[key]
    node[where[-1]] = value
    core = serve(lambda command: {"ok": True, "result": report})
    target = short_tmp_path / "out.csv"
    code, out, err = run("export", "--format", "csv", "--rows", "--output", str(target), core=core)
    assert (code, out) == (1, "")
    assert ".".join(str(key) for key in where if isinstance(key, str)) in err
    assert str(value) not in err
    assert not target.exists()


def test_a_missing_field_or_another_version_is_refused() -> None:
    with pytest.raises(ControlError, match=r"summary\.mature"):
        clean_report({**REPORT, "summary": {key: value for key, value in SUMMARY.items() if key != "mature"}})
    with pytest.raises(ControlError, match="rows"):
        clean_report({key: value for key, value in REPORT.items() if key != "rows"})
    for version in (2, True, "1", None):
        with pytest.raises(ControlError, match="reads version 1"):
            clean_report({**REPORT, "version": version})


def test_the_daemons_own_report_passes_unchanged_and_its_private_fields_do_not(tmp_path) -> None:
    from jrbar.outcome_report import build_report
    from jrbar.outcome_runtime import OutcomeRuntime

    now = 1_797_346_800.0
    store = tmp_path / "outcomes.sqlite3"
    empty = OutcomeRuntime(store, clock=lambda: now).report({"days": 7}, private=False)
    assert clean_report(empty) == empty
    assert not store.exists()

    alias = "Synthetic alias"
    task = {"revision": 1, "state": "unreviewed", "provider": "openai-api", "category": None, "alias": None,
            "attempts": 1, "children": 0, "sessions": 2, "history": []}
    snapshot = {
        "enabled": True, "retention_days": 30, "timezone": "America/Chicago", "since": MIDNIGHT - 24 * HOUR,
        "tasks": [
            {**task, "id": "4f1c0a9be27d4c55", "revision": 2, "state": "accepted", "provider": "codex",
             "category": "code", "alias": alias, "completed_at": MIDNIGHT + 9 * HOUR, "children": 1, "sessions": 1,
             "history": [{"action": "accept", "at": MIDNIGHT + 30 * HOUR, "minutes": 12, "undone": False}]},
            {**task, "id": "00000000000000a1", "completed_at": MIDNIGHT + 40 * HOUR},
        ],
    }
    args = {"start": "2026-11-30", "end": "2026-12-06", "rows": True}
    resources = {"processed_tokens": None, "status": "disk_full"}
    public = {**build_report(snapshot, args, now=now, private=False), "resources": resources}
    assert len(public["rows"]) == 2 and len(public["groups"]) >= 3
    assert clean_report(public) == public
    private = {**build_report(snapshot, args, now=now, private=True), "resources": resources}
    assert alias in json.dumps(private)
    assert clean_report(private) == public


# MARK: - Paging


def test_rows_are_read_page_by_page_on_the_first_pages_dates(serve, monkeypatch) -> None:
    monkeypatch.setattr(outcome_cli, "PAGE_LIMIT", 4)
    core = serve()
    code, out, _ = run("--days", "7", "--json", "--rows", core=core)
    assert code == 0
    assert json.loads(out) == {**REPORT, "rows": ROWS}
    pinned = {"start": "2026-11-30", "end": "2026-12-06"}
    assert sent(core) == [
        {"days": 7, "rows": True, "offset": 0, "limit": 4},
        {**pinned, "rows": True, "offset": 4, "limit": 4},
        {**pinned, "rows": True, "offset": 8, "limit": 4},
    ]


def test_a_task_that_arrives_between_pages_starts_the_read_again(serve, monkeypatch) -> None:
    monkeypatch.setattr(outcome_cli, "PAGE_LIMIT", 4)
    newer = _row(0, "unreviewed", "codex", None, None, None)
    grown = {**REPORT, "summary": {**SUMMARY, "eligible": 11, "unreviewed": 4}}
    core: FakeCore

    def answer(command: dict) -> dict:
        late = len(core.commands) > 1
        return paged(grown if late else REPORT, [newer, *ROWS] if late else ROWS)(command)

    core = serve(answer)
    code, out, _ = run("--json", "--rows", core=core)
    assert code == 0
    document = json.loads(out)
    assert [row["id"] for row in document["rows"]] == ["task00", *(row["id"] for row in ROWS)]
    assert (document["total"], document["summary"]["eligible"]) == (11, 11)
    assert [args["offset"] for args in sent(core)] == [0, 4, 0, 4, 8]


def test_a_decision_between_pages_starts_the_read_again_even_when_the_count_holds(serve, monkeypatch) -> None:
    monkeypatch.setattr(outcome_cli, "PAGE_LIMIT", 5)
    decided = {**REPORT, "summary": {**SUMMARY, "accepted": 6, "unreviewed": 2, "reviewed": 8}}
    core: FakeCore

    def answer(command: dict) -> dict:
        return paged(decided if len(core.commands) > 1 else REPORT)(command)

    core = serve(answer)
    code, out, _ = run("--json", "--rows", core=core)
    assert code == 0
    assert json.loads(out)["summary"]["accepted"] == 6
    assert [args["offset"] for args in sent(core)] == [0, 5, 0, 5]


def test_records_that_never_settle_write_nothing(serve, monkeypatch, short_tmp_path) -> None:
    monkeypatch.setattr(outcome_cli, "PAGE_LIMIT", 5)
    core: FakeCore

    def answer(command: dict) -> dict:
        moving = {**REPORT, "summary": {**SUMMARY, "attempts": 12 + len(core.commands)}}
        return paged(moving)(command)

    core = serve(answer)
    target = short_tmp_path / "out.json"
    before = folder_names(short_tmp_path)
    code, out, err = run("export", "--format", "json", "--rows", "--output", str(target), core=core)
    assert (code, out) == (1, "")
    assert "kept changing" in err
    assert len(core.commands) == 2 * outcome_cli.READ_ATTEMPTS
    assert folder_names(short_tmp_path) == before


@pytest.mark.parametrize("rows", [
    [*ROWS[:5], *ROWS[:5]],  # a repeated task
    ROWS[:9],  # fewer rows than the total says
])
def test_pages_that_do_not_add_up_to_the_total_are_refused(serve, monkeypatch, rows) -> None:
    monkeypatch.setattr(outcome_cli, "PAGE_LIMIT", 5)

    def answer(command: dict) -> dict:
        reply = paged(rows=rows)(command)
        reply["result"]["total"] = 10
        return reply

    code, out, err = run("--json", "--rows", core=serve(answer))
    assert (code, out) == (1, "")
    assert "kept changing" in err


# MARK: - Export files


def read_csv(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.reader(handle))


def test_csv_holds_the_same_totals_as_json_and_the_words(serve, short_tmp_path) -> None:
    core = serve()
    as_json, as_csv = short_tmp_path / "totals.json", short_tmp_path / "totals.csv"
    code, out, err = run("export", "--days", "30", "--format", "csv", "--output", str(as_csv), core=core)
    assert (code, err) == (0, "")
    assert out == f"wrote the totals for 2026-11-30 to 2026-12-06 to {as_csv}\n"
    assert run("export", "--days", "30", "--format", "json", "--output", str(as_json), core=core)[0] == 0
    document = json.loads(as_json.read_text(encoding="utf-8"))
    assert document == REPORT
    table = read_csv(as_csv)
    assert table[0] == ["section", "dimension", "label", "field", "value"]
    assert table[1:10] == [
        ["report", "", "", "version", "1"],
        ["report", "", "", "enabled", "true"],
        ["report", "", "", "retention_days", "30"],
        ["report", "", "", "timezone", "America/Chicago"],
        ["report", "", "", "start", "2026-11-30"],
        ["report", "", "", "end", "2026-12-06"],
        ["report", "", "", "as_of", "1797346800"],
        ["report", "", "", "partial", "false"],
        ["report", "", "", "total", "10"],
    ]
    cells = {tuple(line[:4]): line[4] for line in table[1:]}
    for name, value in document["summary"].items():
        assert cells[("summary", "", "", name)] == csv_cell(value)
    assert cells[("summary", "", "", "acceptance")] == "0.7142857142857143"
    for group in document["groups"]:
        for name in ("eligible", "reviewed", "accepted", "first_pass", "reworked"):
            assert cells[("group", group["dimension"], group["label"], name)] == str(group[name])
    assert cells[("resources", "", "", "processed_tokens")] == ""
    assert cells[("resources", "", "", "status")] == "building"
    assert len(table) == 1 + 9 + len(SUMMARY) + 5 * len(GROUPS) + 2
    assert as_csv.read_bytes().endswith(b"\r\n") and b"\n\n" not in as_csv.read_bytes()
    words = run("--days", "30", core=core)[1]
    assert "Current acceptance     5 of 7 (71%)" in words


def test_csv_rows_are_one_line_per_task_with_nulls_empty(serve, short_tmp_path) -> None:
    target = short_tmp_path / "rows.csv"
    code, out, _ = run("export", "--format", "csv", "--rows", "--output", str(target), core=serve())
    assert code == 0
    assert out == f"wrote 10 task rows for 2026-11-30 to 2026-12-06 to {target}\n"
    table = read_csv(target)
    assert table[0] == [
        "version", "as_of", "id", "revision", "state", "provider", "category", "completed_at",
        "attempts", "children", "sessions", "minutes", "first_pass", "reworked", "reopened",
    ]
    assert table[1] == ["1", "1797346800", "task01", "2", "accepted", "codex", "code",
                        str(ROWS[0]["completed_at"]), "1", "0", "1", "12", "true", "false", "false"]
    assert table[8] == ["1", "1797346800", "task08", "2", "unreviewed", "codex", "code",
                        str(ROWS[7]["completed_at"]), "1", "0", "1", "", "", "false", "false"]
    assert [line[2] for line in table[1:]] == [row["id"] for row in ROWS]


def test_an_export_is_a_new_file_only_its_owner_can_read(serve, short_tmp_path) -> None:
    folder = short_tmp_path / "shared"
    folder.mkdir()
    # Create the same shared-folder fixture under a private umask.
    folder.chmod(0o755)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o755
    target = folder / "outcomes.json"
    assert run("export", "--format", "json", "--output", str(target), core=serve())[0] == 0
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(folder.stat().st_mode) == 0o755, "the person's folder keeps its own mode"
    assert folder_names(folder) == ["outcomes.json"]
    assert target.read_text(encoding="utf-8").endswith("}\n")


@pytest.mark.parametrize("kind", ["file", "symlink", "dangling symlink", "folder"])
def test_an_existing_path_is_never_replaced_and_the_monitor_is_not_asked(serve, short_tmp_path, kind) -> None:
    folder = short_tmp_path / "out"
    folder.mkdir()
    kept = folder / "kept.txt"
    kept.write_text("mine", encoding="utf-8")
    target = folder / "outcomes.csv"
    if kind == "file":
        target.write_text("mine", encoding="utf-8")
    elif kind == "symlink":
        target.symlink_to(kept)
    elif kind == "dangling symlink":
        target.symlink_to(folder / "absent.txt")
    else:
        target.mkdir()
    before = folder_names(folder)
    core = serve()
    code, out, err = run("export", "--format", "csv", "--output", str(target), core=core)
    assert (code, out) == (1, "")
    assert "already exists" in err and "never replaces" in err
    assert core.commands == []
    assert kept.read_text(encoding="utf-8") == "mine"
    assert folder_names(folder) == before
    assert not (folder / "absent.txt").exists()
    if kind == "file":
        assert target.read_text(encoding="utf-8") == "mine"


def test_a_file_that_appears_while_the_report_is_read_is_kept(serve, short_tmp_path) -> None:
    target = short_tmp_path / "outcomes.json"

    def answer(command: dict) -> dict:
        target.write_text("mine", encoding="utf-8")
        return paged()(command)

    code, out, err = run("export", "--format", "json", "--output", str(target), core=serve(answer))
    assert (code, out) == (1, "")
    assert "already exists" in err
    assert target.read_text(encoding="utf-8") == "mine"
    assert folder_names(short_tmp_path) == ["core0.sock", "outcomes.json"], "no scratch file is left"


def test_a_missing_folder_is_named_and_not_created(serve, short_tmp_path) -> None:
    core = serve()
    target = short_tmp_path / "absent" / "outcomes.csv"
    code, _, err = run("export", "--format", "csv", "--output", str(target), core=core)
    assert code == 1
    assert "does not exist" in err
    assert not target.parent.exists()
    assert core.commands == []


def test_export_needs_a_format_and_an_output(serve) -> None:
    core = serve()
    for flags in (("--format", "csv"), ("--output", "x.csv"), ("--format", "xlsx", "--output", "x")):
        with pytest.raises(SystemExit) as refused:
            run("export", *flags, core=core)
        assert refused.value.code == 2
    assert core.commands == []


# MARK: - CSV cells


@pytest.mark.parametrize("text", ["=1+1", "+1", "-1", "@SUM(A1)", "\tx", "\rx", "=cmd|' /C calc'!A0"])
def test_a_text_cell_that_would_run_as_a_formula_gets_an_apostrophe(text) -> None:
    assert csv_cell(text) == "'" + text


def test_numbers_flags_and_nulls_are_written_bare() -> None:
    assert [csv_cell(value) for value in (0, 12, 0.7, None, True, False, "codex", "single_session")] == [
        "0", "12", "0.7", "", "true", "false", "codex", "single_session",
    ]


def test_cells_with_commas_quotes_and_line_breaks_are_quoted() -> None:
    text = csv_text([["a", "b"], ['say "hi", twice', "two\nlines"], ["=A1,B1", None]])
    assert text == 'a,b\r\n"say ""hi"", twice","two\nlines"\r\n"\'=A1,B1",\r\n'
    assert list(csv.reader(io.StringIO(text, newline=""))) == [
        ["a", "b"], ['say "hi", twice', "two\nlines"], ["'=A1,B1", ""],
    ]


# MARK: - The monitor


def test_no_monitor_exits_3_and_writes_nothing(short_tmp_path) -> None:
    missing = short_tmp_path / "absent.sock"
    code, out, err = run(socket_path=missing)
    assert (code, out) == (3, "")
    assert "not running" in err
    target = short_tmp_path / "out.csv"
    assert run("export", "--format", "csv", "--output", str(target), socket_path=missing)[0] == 3
    assert not target.exists()


def test_an_older_monitor_is_named_and_not_asked(serve) -> None:
    core = serve(capabilities=("sessions", "history"))
    code, out, err = run(core=core)
    assert (code, out) == (1, "")
    assert err == "jrbar outcomes: the running JR-Bar is too old to report outcomes. Update JR-Bar and try again.\n"
    assert core.commands == []


def test_the_monitors_refusal_is_passed_on(serve, short_tmp_path) -> None:
    refusal = {"ok": False, "error": {"code": "unavailable", "message": "The outcome records could not be read."}}
    target = short_tmp_path / "out.json"
    code, out, err = run("export", "--format", "json", "--output", str(target), core=serve(lambda _command: refusal))
    assert (code, out) == (1, "")
    assert "The outcome records could not be read." in err
    assert not target.exists()


def test_the_router_reaches_outcomes_and_help_lists_it(serve, capsys) -> None:
    core = serve()
    assert cli_entry.jrbar_main(["outcomes", "--json", "--socket", str(core.path)]) == 0
    assert json.loads(capsys.readouterr().out)["summary"]["accepted"] == 5
    target = core.path.with_name("routed.csv")
    assert cli_entry.jrbar_main(
        ["outcomes", "export", "--format", "csv", "--output", str(target), "--socket", str(core.path)]
    ) == 0
    assert os.path.getsize(target) > 0
    capsys.readouterr()
    with pytest.raises(SystemExit) as shown:
        cli_entry.jrbar_main(["--help"])
    assert shown.value.code == 0
    assert "outcomes" in capsys.readouterr().out
