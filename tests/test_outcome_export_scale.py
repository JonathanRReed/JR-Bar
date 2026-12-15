"""Reading every outcome row reads the records once, however many pages.

The runtime, the store, the report, the command line and the socket server are
the real ones, on synthetic completions in a temporary folder. A hand-turned
clock stands in for the 60 seconds a reading is kept, and the cost is counted
in reads of the store, never in seconds.
"""

from __future__ import annotations

import csv
import io
import json
import shutil

import pytest

from jrbar import outcome_runtime
from jrbar.core_auth import CoreAuthority
from jrbar.core_server import CommandError, CommandRouter, CoreServer
from jrbar.outcome_cli import READ_ATTEMPTS, clean_report, csv_text, main, rows_table
from jrbar.outcome_runtime import READING_SECONDS, OutcomeRuntime
from jrbar.outcome_store import OutcomeStore

NOW = 1_797_346_800.0  # 2026-12-15 15:00 UTC
DAY = 86_400.0
TASKS = 230  # three pages of 100
ALIAS = "Synthetic alias"


class Desk:
    """One runtime over a store of synthetic completions, a minute apart.

    A folder that already holds a store is opened as it is.
    """

    def __init__(self, folder, tasks: int = TASKS) -> None:
        path = folder / "outcomes.sqlite3"
        new = not path.exists()
        self.now = NOW - 6 * DAY
        self.runtime = OutcomeRuntime(path, clock=lambda: self.now)
        if new:
            self.runtime.configure({"enabled": True, "timezone": "UTC"})
        self.now = NOW
        self.store = OutcomeStore(path)
        if new:
            self.finish(range(tasks))

    def finish(self, numbers) -> None:
        for number in numbers:
            self.store.observe(
                key=f"completion-{number}", session=f"session-{number}", provider="codex",
                at=NOW - 5 * DAY + number * 60, now=NOW,
            )

    def report(self, **args) -> dict:
        return self.runtime.report({"days": 7, **args}, private=False)

    def page(self, reading: str, offset: int, limit: int = 100) -> dict:
        return self.runtime.report(
            {"reading": reading, "rows": True, "offset": offset, "limit": limit}, private=False)

    def later_rows_by_offset(self) -> list[dict]:
        """The rows after the first page, as a client that knows no reading
        gets them: one fresh report for every page, until one is empty."""
        rows: list[dict] = []
        while page := self.report(rows=True, offset=100 + len(rows))["rows"]:
            rows += page
        return rows


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    """One store with ``TASKS`` completions. Each test works on its own copy."""
    folder = tmp_path_factory.mktemp("seeded")
    folder.chmod(0o700)
    Desk(folder)
    return folder / "outcomes.sqlite3"


@pytest.fixture
def desk(tmp_path, seeded) -> Desk:
    (tmp_path / "state").mkdir(mode=0o700)
    shutil.copy(seeded, tmp_path / "state")
    return Desk(tmp_path / "state")


@pytest.fixture
def reads(monkeypatch) -> list[float]:
    """One entry per read of every record in the store."""
    made: list[float] = []
    read = OutcomeStore.snapshot

    def counted(self, *, now):
        made.append(now)
        return read(self, now=now)

    monkeypatch.setattr(OutcomeStore, "snapshot", counted)
    return made


def gone(desk: Desk, reading: str) -> bool:
    with pytest.raises(CommandError) as refusal:
        desk.page(reading, 100)
    return refusal.value.code == "not_found"


# One reading.


@pytest.mark.parametrize("limit", [100, 7])
def test_every_page_comes_from_one_read_of_the_records(desk, reads, limit) -> None:
    first = desk.report(rows=True, limit=limit)
    pages = [first]
    while sum(len(page["rows"]) for page in pages) < first["total"]:
        pages.append(desk.page(first["reading"], sum(len(page["rows"]) for page in pages), limit))

    assert len(reads) == 1 and len(pages) == -(-TASKS // limit)
    rows = [row for page in pages for row in page["rows"]]
    assert len(rows) == len({row["id"] for row in rows}) == first["total"] == TASKS
    assert [row["completed_at"] for row in rows] == sorted((row["completed_at"] for row in rows), reverse=True)
    for page in pages:
        assert {**page, "rows": [], "offset": 0} == {**first, "rows": []}
    assert [page["offset"] for page in pages] == list(range(0, TASKS, limit))


def test_a_reading_ends_with_its_last_row(desk) -> None:
    first = desk.report(rows=True)
    assert len(desk.page(first["reading"], 200)["rows"]) == 30
    assert gone(desk, first["reading"])
    assert desk.runtime._reading is None


def test_a_page_past_the_last_row_is_empty_and_a_bad_page_is_refused(desk) -> None:
    reading = desk.report(rows=True)["reading"]
    for args in ({"offset": -1}, {"limit": 0}, {"limit": 101}, {"offset": "100"}):
        with pytest.raises(CommandError) as refusal:
            desk.runtime.report({"reading": reading, "rows": True, **args}, private=False)
        assert refusal.value.code == "invalid_args"
    assert len(desk.page(reading, 100)["rows"]) == 100
    assert desk.page(reading, TASKS)["rows"] == []


def test_a_task_or_a_decision_that_arrives_later_is_not_in_the_reading(desk, reads) -> None:
    first = desk.report(rows=True)
    before = desk.later_rows_by_offset()[:100]
    reads.clear()
    target = before[0]
    desk.now += 5
    desk.runtime.decide({"id": target["id"], "revision": target["revision"], "action": "accept", "minutes": 3})
    desk.finish([TASKS])

    page = desk.page(first["reading"], 100)

    assert reads == []
    assert page["rows"] == before and page["rows"][0]["state"] == "unreviewed"
    assert (page["as_of"], page["total"], page["summary"]) == (first["as_of"], TASKS, first["summary"])
    fresh = desk.report(rows=True)
    assert (fresh["total"], fresh["summary"]["accepted"], fresh["as_of"]) == (TASKS + 1, 1, first["as_of"] + 5)


# What ends a reading early.


@pytest.mark.parametrize("change", [
    {"delete": True}, {"enabled": False}, {"retention_days": 90}, {"timezone": "America/Chicago"},
])
def test_deleting_the_records_or_changing_a_preference_ends_the_reading(desk, change) -> None:
    reading = desk.report(rows=True)["reading"]

    desk.runtime.configure(change)

    assert desk.runtime._reading is None
    assert gone(desk, reading)


def test_reading_the_preferences_or_a_refused_decision_keeps_the_reading(desk) -> None:
    reading = desk.report(rows=True)["reading"]
    desk.runtime.configure({})
    with pytest.raises(CommandError):
        desk.runtime.decide({"id": "missing", "revision": 1, "action": "accept"})
    assert len(desk.page(reading, 100)["rows"]) == 100


def test_a_store_that_cannot_be_read_ends_the_reading(desk, monkeypatch) -> None:
    reading = desk.report(rows=True)["reading"]

    def broken(self, *, now):
        raise OSError("synthetic")

    monkeypatch.setattr(OutcomeStore, "snapshot", broken)
    with pytest.raises(CommandError) as refusal:
        desk.report()
    assert refusal.value.code == "unavailable"
    assert gone(desk, reading)


def test_a_reading_is_served_for_sixty_seconds_and_freed_by_the_next_command(desk) -> None:
    reading = desk.report(rows=True)["reading"]
    desk.now += READING_SECONDS - 0.5
    assert len(desk.page(reading, 100)["rows"]) == 100
    desk.now += 0.5
    assert gone(desk, reading)

    late = desk.report(rows=True)["reading"]
    desk.now += READING_SECONDS
    desk.runtime.configure({})
    assert desk.runtime._reading is None
    assert gone(desk, late)


def test_a_clock_set_back_ends_the_reading(desk) -> None:
    reading = desk.report(rows=True)["reading"]
    desk.now -= 1
    assert gone(desk, reading)


def test_a_new_first_page_replaces_the_reading(desk) -> None:
    older = desk.report(rows=True)["reading"]
    newer = desk.report(rows=True)["reading"]
    assert older != newer
    assert gone(desk, older)
    assert len(desk.page(newer, 100)["rows"]) == 100


# What is kept, and what is not.


def test_nothing_is_kept_when_no_page_follows(desk, tmp_path) -> None:
    assert "reading" not in desk.report()
    assert "reading" not in desk.report(rows=True, offset=100)
    assert "reading" not in desk.runtime.report({"days": 7, "rows": True}, private=True)
    assert desk.runtime._reading is None

    (tmp_path / "small").mkdir(mode=0o700)
    small = Desk(tmp_path / "small", tasks=100)
    whole = small.report(rows=True)
    assert len(whole["rows"]) == whole["total"] == 100
    assert "reading" not in whole and small.runtime._reading is None


def test_more_rows_than_the_limit_keep_no_reading_and_still_page(desk, monkeypatch) -> None:
    monkeypatch.setattr(outcome_runtime, "MAX_READING_ROWS", TASKS - 1)
    first = desk.report(rows=True)
    assert "reading" not in first and desk.runtime._reading is None
    assert len(first["rows"]) == 100 and first["total"] == TASKS
    assert len(desk.later_rows_by_offset()) == TASKS - 100


def test_the_reading_limit_is_the_stores_own() -> None:
    from jrbar.outcome_store import MAX_COMPLETIONS

    assert outcome_runtime.MAX_READING_ROWS == MAX_COMPLETIONS == 50_000


def test_a_reading_holds_no_alias_history_or_session(desk) -> None:
    [row] = desk.report(rows=True, limit=1)["rows"]
    desk.runtime.decide(
        {"id": row["id"], "revision": row["revision"], "action": "accept", "minutes": 4, "alias": ALIAS})
    review = desk.runtime.report({"days": 7}, private=True)
    assert ALIAS in json.dumps(review) and "history" in review["rows"][0]

    first = desk.report(rows=True)
    kept = desk.runtime._reading
    held = json.dumps([kept.document, kept.rows])
    for private in (ALIAS, "history", "latest_at", "alias", "session-", "completion-", "live_session"):
        assert private not in held
    assert kept.rows[0] == first["rows"][0] and first["rows"][0]["state"] == "accepted"
    assert set(kept.rows[0]) == set(clean_report(first)["rows"][0])


def test_the_review_refuses_a_reading_and_a_token_must_be_text(desk) -> None:
    reading = desk.report(rows=True)["reading"]
    for args, private in (({"reading": reading}, True), ({"reading": 7}, False), ({"reading": True}, False)):
        with pytest.raises(CommandError) as refusal:
            desk.runtime.report(args, private=private)
        assert refusal.value.code == "invalid_args"
    assert gone(desk, "0" * 32) is True
    assert len(desk.page(reading, 100)["rows"]) == 100


def test_the_token_total_is_the_first_pages_on_every_page(desk) -> None:
    asked = []

    def tokens(start, end, now):
        asked.append(now)
        return 1234, "ready"

    desk.runtime._tokens = tokens
    first = desk.report(rows=True)
    later = desk.page(first["reading"], 100)
    assert first["resources"] == later["resources"] == {"processed_tokens": 1234, "status": "ready"}
    assert len(asked) == 1


# Unknown values.


def test_unknown_values_stay_in_every_page_and_in_the_files(tmp_path, monkeypatch) -> None:
    def task(number: int) -> dict:
        return {
            "id": f"task{number:03d}", "revision": 1, "state": "unreviewed",
            "provider": None if number % 2 else "codex", "category": None, "alias": None,
            "completed_at": NOW - DAY - number, "attempts": 1, "children": 0,
            "sessions": None if number % 3 else 1, "history": [],
        }

    snapshot = {
        "enabled": True, "retention_days": 30, "timezone": "UTC", "since": NOW - 6 * DAY,
        "tasks": [task(number) for number in range(150)],
    }
    monkeypatch.setattr(OutcomeStore, "snapshot", lambda self, *, now: snapshot)
    (tmp_path / "state").mkdir(mode=0o700)
    runtime = OutcomeRuntime(tmp_path / "state" / "outcomes.sqlite3", clock=lambda: NOW)

    first = runtime.report({"days": 7, "rows": True}, private=False)
    second = runtime.report({"reading": first["reading"], "rows": True, "offset": 100}, private=False)

    rows = [*first["rows"], *second["rows"]]
    assert first["total"] == len(rows) == 150
    assert sum(row["provider"] == "unknown" for row in rows) == 75
    assert sum(row["sessions"] is None for row in rows) == 100
    assert all(row["minutes"] is None and row["first_pass"] is None for row in rows)
    assert any(row["provider"] == "unknown" and row["sessions"] is None for row in second["rows"])
    labels = {(group["dimension"], group["label"]): group["eligible"] for group in first["groups"]}
    assert labels["provider", "unknown"] == 75 and labels["workflow", "unknown"] == 100

    report = clean_report({**first, "rows": rows})
    assert report["rows"] == rows
    lines = list(csv.reader(io.StringIO(csv_text(rows_table(report)), newline="")))
    assert len(lines) == 151
    column = {name: index for index, name in enumerate(lines[0])}
    assert sum(line[column["sessions"]] == "" for line in lines[1:]) == 100
    assert sum(line[column["provider"]] == "unknown" for line in lines[1:]) == 75


# The command line, through a real server on a temporary socket.


@pytest.fixture
def served(desk, short_tmp_path):
    """The desk's open report on a socket, with every request it was sent."""
    desk.requests = []
    desk.before_answer = lambda number: None

    def answer(args: dict) -> dict:
        desk.requests.append(dict(args))
        desk.before_answer(len(desk.requests))
        return desk.runtime.report(args, private=False)

    router = CommandRouter()
    router.register("outcomes_report", answer)
    server = CoreServer(
        dispatch=router, initial_documents=lambda: [], socket_path=short_tmp_path / "core.sock",
        core_version="0.0.0-test", log=lambda _line: None,
        authority=CoreAuthority(bytes(range(32)), wait=lambda _seconds: None),
    )
    server.start()
    desk.socket = server.socket_path
    try:
        yield desk
    finally:
        server.stop()


def run(desk: Desk, *args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main([*args, "--socket", str(desk.socket)], stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def test_the_command_line_reads_every_row_from_one_reading(served, reads) -> None:
    code, out, _ = run(served, "--days", "7", "--json", "--rows")

    assert code == 0
    document = json.loads(out)
    assert len(document["rows"]) == document["total"] == TASKS and "reading" not in document
    assert len(reads) == 1
    first, *later = served.requests
    assert first == {"days": 7, "rows": True, "offset": 0, "limit": 100}
    token = served.requests[1]["reading"]
    dates = {"start": document["start"], "end": document["end"]}
    assert later == [
        {**dates, "reading": token, "rows": True, "offset": offset, "limit": 100} for offset in (100, 200)
    ]
    assert served.runtime._reading is None


def test_both_export_files_hold_every_task_once(served, reads, tmp_path) -> None:
    for kind in ("json", "csv"):
        code, _, err = run(served, "export", "--format", kind, "--rows", "--output", str(tmp_path / f"out.{kind}"))
        assert (code, err) == (0, "")
    assert len(reads) == 2
    document = json.loads((tmp_path / "out.json").read_text())
    with (tmp_path / "out.csv").open(newline="") as handle:
        header, *lines = csv.reader(handle)
    ids = [row["id"] for row in document["rows"]]
    assert len(ids) == len(set(ids)) == TASKS
    assert [line[header.index("id")] for line in lines] == ids
    assert "reading" not in document and "reading" not in header


def test_a_reading_dropped_mid_read_starts_the_read_again(served, reads) -> None:
    def change_a_preference(number: int) -> None:
        if number == 2:
            served.runtime.configure({"retention_days": 90})

    served.before_answer = change_a_preference
    code, out, _ = run(served, "--json", "--rows")

    assert code == 0
    document = json.loads(out)
    assert len(document["rows"]) == TASKS and document["retention_days"] == 90
    assert [args["offset"] for args in served.requests] == [0, 100, 0, 100, 200]
    assert len(reads) == 2


def test_records_deleted_mid_read_are_not_exported(served, tmp_path) -> None:
    def delete(number: int) -> None:
        if number == 2:
            served.runtime.configure({"delete": True})

    served.before_answer = delete
    target = tmp_path / "out.json"
    code, _, err = run(served, "export", "--format", "json", "--rows", "--output", str(target))

    assert (code, err) == (0, "")
    document = json.loads(target.read_text())
    assert document["rows"] == [] and document["total"] == 0


def test_a_reading_that_is_always_dropped_writes_nothing(served, tmp_path) -> None:
    served.before_answer = lambda number: number % 2 or served.runtime.configure({"timezone": "UTC"})
    target = tmp_path / "out.csv"
    code, out, err = run(served, "export", "--format", "csv", "--rows", "--output", str(target))

    assert (code, out) == (1, "")
    assert "kept changing" in err
    assert len(served.requests) == 2 * READ_ATTEMPTS
    assert not target.exists()


def test_a_command_line_that_knows_no_reading_still_gets_every_row(desk, reads) -> None:
    first = desk.report(rows=True)
    rows = [*first["rows"], *desk.later_rows_by_offset()]
    assert len(rows) == len({row["id"] for row in rows}) == TASKS
    assert len(reads) == 4  # the first page, two more pages and the empty one that ends the loop


def test_abandoned_export_releases_rows_on_the_next_refresh_without_another_reader(desk):
    desk.runtime.write_pending()
    assert desk.report(rows=True)["reading"]
    desk.now += READING_SECONDS
    desk.runtime.capture(None, lambda write: write())
    assert desk.runtime._reading is None
