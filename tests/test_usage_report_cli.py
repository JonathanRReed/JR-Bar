"""``jrbar report`` against a fake monitor that answers with the protocol's example."""
from __future__ import annotations

import csv
import io
import json
import re

import pytest

from jrbar import cli_entry
from jrbar.usage_report_cli import main, read_report
from tests.test_outcome_cli import PROTOCOL, FakeCore

REPORT = json.loads(re.search(
    r"```json\n(.*?)```", PROTOCOL.read_text().partition("\n### Usage report\n")[2], re.DOTALL)[1])


@pytest.fixture
def run(tmp_path):
    def call(*args, **changes):
        answers = changes.pop("answers", None) or [{"ok": True, "result": {**REPORT, **changes}}]
        core = FakeCore(tmp_path / "s", lambda _command: answers.pop(0))
        out, err = io.StringIO(), io.StringIO()
        try:
            status = main([*args, "--socket", str(core.path)], stdout=out, stderr=err)
        finally:
            core.server.close()
            core.path.unlink()
        return SimpleRun(status, out.getvalue(), err.getvalue(), core.commands)

    return call


class SimpleRun:
    def __init__(self, status, out, err, commands):
        self.status, self.out, self.err, self.commands = status, out, err, commands


def test_the_table_ends_in_the_total_and_dates_the_prices(run):
    found = run("--from", "2026-12-01", "--to", "2026-12-07")
    assert found.status == 0 and found.err == ""
    assert found.commands[0]["name"] == "usage_report"
    assert found.commands[0]["args"] == {"by": "project", "from": "2026-12-01", "to": "2026-12-07"}
    assert found.out == """2026-12-01 to 2026-12-07 (CET)

Project          Tokens  Est. cost  Share of cost  Agents
work/app            900      $0.75          75.0%       2
Unknown project     300      $0.25          25.0%       1
Total             1,200      $1.00                      3

Costs are list-price estimates, not a bill. Prices are from 2026-12-23.
300 tokens use a stand-in price: example-7 as example-6.
"""


def test_csv_is_one_line_per_row_and_a_name_cannot_run_as_a_formula(run):
    row = {**REPORT["rows"][0], "name": "=app", "cost_usd": 1e-06, "cost_share_pct": None}
    found = run("--csv", rows=[row, REPORT["rows"][1]])
    header, first, unknown = csv.reader(io.StringIO(found.out))
    assert dict(zip(header, first, strict=True)) == {
        "project": "'=app", "tokens": "900", "tokens_in": "300", "tokens_out": "100", "cache_read": "500",
        "cost_usd": "0.000001", "cost_share_pct": "", "estimated_tokens": "0", "unpriced_tokens": "0",
        "agents": "2", "from": "2026-12-01", "to": "2026-12-07", "prices_as_of": "2026-12-23"}
    assert unknown[0] == "Unknown project"
    assert "Prices are from 2026-12-23" in found.err and "stand-in price" in found.err


def test_json_is_the_document(run):
    assert json.loads(run("--json", "--by", "day").out) == REPORT


def test_what_is_missing_is_said(run):
    unpriced = {**REPORT["rows"][0], "unpriced_tokens": 900, "cost_usd": 0.0}
    found = run(rows=[unpriced], total={**REPORT["total"], "unpriced_tokens": 900}, unpriced_models=["mystery"],
                unread_files=2, unread_providers=["pi"])
    assert "No price" in found.out
    assert "900 tokens have no price and add no cost: mystery." in found.out
    assert "2 transcripts could not be read." in found.out and "No history could be read for Pi." in found.out
    assert "No token history in these days." in run(rows=[]).out


def test_it_asks_again_until_the_index_is_read(tmp_path):
    answers = [{"ok": True, "result": {**REPORT, "reading_files": left}} for left in (5, 1, 0)]
    core = FakeCore(tmp_path / "s", lambda _command: answers.pop(0))
    waits = []
    try:
        assert read_report(core.path, {}, clock=lambda: 0.0, wait=waits.append)["reading_files"] == 0
        assert waits == [1.0, 1.0]
    finally:
        core.server.close()


@pytest.mark.parametrize("error,status,words", [
    ("unknown_command", 1, "Update JR-Bar"), ("invalid_args", 2, "no"), ("disabled", 1, "no"),
])
def test_a_refusal_is_one_plain_line(run, error, status, words):
    found = run(answers=[{"ok": False, "error": {"code": error, "message": "no"}}])
    assert found.status == status and found.out == ""
    assert found.err.startswith("jrbar report: ") and words in found.err


def test_the_jrbar_command_routes_to_it(monkeypatch):
    seen = []
    monkeypatch.setattr("jrbar.usage_report_cli.main", lambda args: seen.append(args) or 0)
    assert cli_entry.jrbar_main(["report", "--by", "day"]) == 0
    assert seen == [["--by", "day"]]
