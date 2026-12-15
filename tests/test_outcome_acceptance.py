"""The Outcomes acceptance fixture, from recorded completions to the exported file.

The ten synthetic tasks of docs/CORE-PROTOCOL.md ("Outcomes") are recorded in a
real ``OutcomeStore``, counted by ``build_report`` and written by ``jrbar
outcomes``. The monitor's reply is built in this process, so no socket opens.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import Counter

import pytest

from jrbar import outcome_cli
from jrbar.outcome_report import build_report
from jrbar.outcome_store import OutcomeStore

HOUR = 3600
DAY = 24 * HOUR
RANGE = {"start": "2026-11-30", "end": "2026-12-06"}
RANGE_START = 1_796_018_400  # 2026-11-30 00:00 in America/Chicago
NOW = 1_797_346_800  # 2026-12-15 09:00 in America/Chicago
#: Ten sessions finish an hour apart on 2026-12-02, the first at 05:00.
DONE = [1_796_209_200 + index * HOUR for index in range(10)]
ALIAS = "Synthetic alias"

STATES = {"accepted": 5, "needs_work": 1, "discarded": 1, "unreviewed": 3}
SUMMARY = {
    "eligible": 10, "reviewed": 7, **STATES, "ignored": 0, "attempts": 12, "first_pass": 4,
    "reworked": 3, "reopened": 1, "mature": 6, "reopened_7d": 1, "entries": 9, "timed_entries": 5,
    "timed_accepted": 4, "minutes": 62, "coverage": 7 / 10, "acceptance": 5 / 7,
    "first_pass_rate": 4 / 7, "rework_rate": 3 / 7, "reopen_rate": 1 / 6,
}  # fmt: skip


def digest(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


def finish(store, name, at, *, session=None, parent=None, provider="codex"):
    store.observe(
        key=digest(f"key:{name}"), session=digest(f"session:{session or name}"), provider=provider,
        at=at, now=at, parent=None if parent is None else digest(f"session:{parent}"),
    )  # fmt: skip


def row_at(store, completed_at, now):
    return next(row for row in store.snapshot(now=now)["tasks"] if row["completed_at"] == completed_at)


def decide(store, completed_at, action, now, **details):
    row = row_at(store, completed_at, now)
    store.decide({"id": row["id"], "revision": row["revision"], "action": action, **details}, now=now)


def link(store, source, target, now):
    into = row_at(store, target, now)
    decide(store, source, "link", now, target_id=into["id"], target_revision=into["revision"])


@pytest.fixture(scope="module")
def records(tmp_path_factory):
    """The store's snapshot before and after the duplicate and worker events."""
    path = tmp_path_factory.mktemp("outcomes") / "state" / "outcomes.sqlite3"
    store = OutcomeStore(path)
    store.configure({"enabled": True, "timezone": "America/Chicago"}, now=RANGE_START - DAY)
    for index, at in enumerate(DONE):
        finish(store, f"work-{index}", at)

    # Four are accepted on the first pass. The first is reopened and stays open.
    for at, minutes in zip(DONE[:4], (20, 10, 45, None)):
        decide(store, at, "accept", at + DAY, minutes=minutes)
    decide(store, DONE[0], "reopen", DONE[0] + 2 * DAY)
    # Two corrections: 45 minutes was a typing mistake and a reopen was a wrong click.
    decide(store, DONE[2], "edit", DONE[2] + DAY + 60, minutes=20)
    decide(store, DONE[3], "reopen", DONE[3] + DAY + 60)
    decide(store, DONE[3], "undo", DONE[3] + DAY + 120)

    # Two are accepted after rework. One retry comes from the same session and
    # joins by itself. The other comes from a new session, and the person links
    # it to the wrong task, undoes that and links it to the right one.
    for at in DONE[4:6]:
        decide(store, at, "needs_work", at + DAY)
    retry = DONE[5] + 2 * DAY
    finish(store, "work-4-again", DONE[4] + 2 * DAY, session="work-4")
    finish(store, "work-5-again", retry)
    link(store, retry, DONE[4], retry + 60)
    decide(store, DONE[4], "undo", retry + 120)
    link(store, retry, DONE[5], retry + 180)
    decide(store, DONE[4], "accept", DONE[4] + 3 * DAY, minutes=12, category="code", alias=ALIAS)
    decide(store, DONE[5], "accept", DONE[5] + 3 * DAY, minutes=0)

    decide(store, DONE[6], "discard", DONE[6] + DAY)
    before = store.snapshot(now=NOW)

    # After a restart two completions arrive again and four workers report.
    store = OutcomeStore(path)
    finish(store, "work-0", DONE[0])
    finish(store, "work-4-again", DONE[4] + 2 * DAY, session="work-4")
    for name, parent, at in (
        ("worker-0", "work-0", DONE[0] - 120),
        ("worker-1", "work-0", DONE[0] - 60),
        ("worker-2", "work-1", DONE[1] - 60),
        ("worker-3", "work-4", DONE[4] + 2 * DAY - 60),
    ):
        finish(store, name, at, parent=parent, provider="claude")
    return before, store.snapshot(now=NOW)


def read_csv(path):
    with path.open(newline="") as file:
        return list(csv.reader(file))


def test_recorded_work_gives_the_protocol_totals(records):
    before, after = (build_report(record, {**RANGE, "rows": True}, now=NOW) for record in records)

    assert after["summary"] == SUMMARY
    assert (after["timezone"], after["as_of"], after["partial"]) == ("America/Chicago", NOW, False)
    assert Counter(row["state"] for row in after["rows"]) == STATES
    # The duplicates and the workers change no task total. Only the worker count moves.
    assert before["summary"] == SUMMARY
    assert (before["total"], after["total"]) == (10, 10)
    assert [sum(row["children"] for row in report["rows"]) for report in (before, after)] == [0, 4]

    counts = ("eligible", "reviewed", "accepted", "first_pass", "reworked")
    groups = {(group["dimension"], group["label"]): tuple(group[name] for name in counts) for group in after["groups"]}
    assert groups == {
        ("provider", "codex"): (10, 7, 5, 4, 3),
        ("category", "code"): (1, 1, 1, 0, 1),
        ("category", "uncategorized"): (9, 6, 4, 4, 2),
        ("workflow", "delegated"): (3, 3, 2, 2, 2),
        ("workflow", "multi_session"): (1, 1, 1, 0, 1),
        ("workflow", "single_session"): (6, 3, 2, 2, 0),
    }

    example = next(row for row in after["rows"] if row["completed_at"] == DONE[4])
    del example["id"], example["revision"]
    assert example == {
        "state": "accepted", "provider": "codex", "category": "code", "completed_at": DONE[4],
        "attempts": 2, "children": 1, "sessions": 1, "minutes": 12,
        "first_pass": False, "reworked": True, "reopened": False,
    }  # fmt: skip


def test_words_json_and_csv_carry_the_same_totals_and_no_alias(records, tmp_path, monkeypatch):
    def read_report(_socket, where, *, rows):
        # What the monitor answers ``outcomes_report`` with.
        return outcome_cli.clean_report(build_report(records[1], {**where, "rows": rows}, now=NOW))

    monkeypatch.setattr(outcome_cli, "read_report", read_report)
    dates = ["--start", RANGE["start"], "--end", RANGE["end"], "--socket", str(tmp_path / "unused.sock")]

    def run(*args):
        out = io.StringIO()
        assert outcome_cli.main([*args, *dates], stdout=out, stderr=out) == 0
        return out.getvalue()

    words = run()
    assert "10 tasks: 5 accepted, 1 needs work, 1 discarded, 3 unreviewed" in words
    for figure in ("7 of 10 (70%)", "5 of 7 (71%)", "4 of 7 (57%)", "3 of 7 (43%)", "1 of 6 (17%)", "62 min"):
        assert figure in words

    document = run("--json")
    assert json.loads(document)["summary"] == SUMMARY

    totals, rows = tmp_path / "totals.csv", tmp_path / "rows.csv"
    run("export", "--format", "csv", "--output", str(totals))
    run("export", "--format", "csv", "--output", str(rows), "--rows")
    summary = {field: json.loads(value) for section, _, _, field, value in read_csv(totals)[1:] if section == "summary"}
    assert summary == SUMMARY
    header, *lines = read_csv(rows)
    assert header == ["version", "as_of", "id", "revision", "state", "provider", "category", "completed_at",
                      "attempts", "children", "sessions", "minutes", "first_pass", "reworked", "reopened"]  # fmt: skip
    assert Counter(line[header.index("state")] for line in lines) == STATES

    # The review document names the alias. Nothing the command writes does,
    # and the command's own field list drops it even from that document.
    review = build_report(records[1], RANGE, now=NOW, private=True)
    assert ALIAS in json.dumps(review)
    cleaned = json.dumps(outcome_cli.clean_report(review))
    for text in (words, document, totals.read_text(), rows.read_text(), cleaned):
        assert ALIAS not in text and "history" not in text
