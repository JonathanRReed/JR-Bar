"""The private record of which agent sessions the person kept."""

from __future__ import annotations

import hashlib
import sqlite3
import stat
from contextlib import closing

import pytest

from jrbar import outcome_store
from jrbar.outcome_store import OutcomeError, OutcomeStore, OutcomeUnavailable

DAY = 86_400.0
START = 1_800_000_000.0


def digest(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


@pytest.fixture
def path(tmp_path):
    return tmp_path / "state" / "outcomes.sqlite3"


@pytest.fixture
def store(path):
    opened = OutcomeStore(path)
    opened.configure({"enabled": True}, now=START)
    return opened


def finish(store, name, at, *, session=None, now=None, **fields):
    store.observe(key=digest(f"key:{name}"), session=digest(f"session:{session or name}"), provider="claude",
                  at=at, now=at if now is None else now, **fields)


def sessions(store, now):
    return store.snapshot(now=now)["sessions"]


def decide(store, state, now, row=0):
    store.decide({"id": sessions(store, now)[row]["id"], "state": state}, now=now)


def test_nothing_is_written_until_tracking_is_on(path):
    store = OutcomeStore(path)
    assert store.configure({"retention_days": 90}, now=START) == {"enabled": False, "retention_days": 90}
    finish(store, "work", START + 1)
    store.prune(now=START)
    assert store.snapshot(now=START)["sessions"] == [] and not path.exists()
    with pytest.raises(OutcomeError) as refused:
        store.decide({"id": "x", "state": "kept"}, now=START)
    assert refused.value.code == "disabled"
    assert store.configure({"enabled": True}, now=START) == {"enabled": True, "retention_days": 90}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_turns_of_one_session_are_one_line(store):
    for index in range(3):
        finish(store, f"turn-{index}", START + 100 * (index + 1), session="chat", began=START + 100 * index + 50)
    finish(store, "other", START + 150)
    first, second = sessions(store, START + 300)
    assert (first["turns"], first["began"], first["first_at"], first["latest_at"]) == (
        3, START + 50, START + 100, START + 300)
    assert (second["turns"], second["began"]) == (1, None)
    assert [turn["at"] for turn in store.turns(first["session"], limit=2)] == [START + 300, START + 200]


def test_an_answer_can_be_changed_and_taken_back_and_newer_work_keeps_it(store, path):
    finish(store, "one", START + 1, session="chat")
    for state in ("kept", "not_kept", "skipped", "unreviewed", "kept"):
        decide(store, state, START + 2)
        assert sessions(OutcomeStore(path), START + 2)[0]["state"] == state
    finish(store, "two", START + 3, session="chat")
    [row] = sessions(store, START + 3)
    assert (row["state"], row["turns"]) == ("kept", 2)


@pytest.mark.parametrize(("args", "code"), [
    ({"id": "missing", "state": "kept"}, "not_found"), ({"id": "a/path", "state": "kept"}, "invalid_args"),
    ({"state": "kept"}, "invalid_args"), ({"id": "missing", "state": "accepted"}, "invalid_value"),
    ({"id": "missing"}, "invalid_args"),
])
def test_a_bad_decision_changes_nothing(store, args, code):
    finish(store, "work", START + 1)
    before = sessions(store, START + 2)
    with pytest.raises(OutcomeError) as refused:
        store.decide(args, now=START + 2)
    assert refused.value.code == code and sessions(store, START + 2) == before


def test_a_repeat_an_early_and_a_future_turn_are_not_recorded(store, path):
    finish(store, "early", START)
    finish(store, "future", START + 9, now=START + 1)
    assert sessions(store, START + 1) == []
    finish(store, "one", START + 10, session="chat", began=START + 5)
    finish(OutcomeStore(path), "one", START + 10, session="chat")
    # A second Stop of the turn that began at START + 5.
    finish(store, "echo", START + 20, session="chat", turn=START + 5)
    assert [row["turns"] for row in sessions(store, START + 20)] == [1]


def test_a_start_from_before_tracking_or_after_the_turn_is_left_out(store):
    finish(store, "one", START + 10, began=START - 5)
    finish(store, "two", START + 20, began=START + 20)
    assert [row["began"] for row in sessions(store, START + 20)] == [None, None]


@pytest.mark.parametrize("bad", ["/Users/someone/project", "Fix the parser", "", None])
def test_only_opaque_identifiers_are_stored(store, bad):
    fields = {"key": "k", "session": "s", "provider": "claude"}
    for name in fields:
        with pytest.raises(OutcomeError):
            store.observe(**{**fields, name: bad}, at=START + 1, now=START + 1)
    assert sessions(store, START + 1) == []


def test_a_turn_that_was_a_workers_is_taken_back_unless_the_person_answered(store):
    for name in ("helper", "answered"):
        finish(store, name, START + 1)
    row = next(row for row in sessions(store, START + 2) if row["session"] == digest("session:answered"))
    store.decide({"id": row["id"], "state": "kept"}, now=START + 2)
    for name in ("helper", "answered", "unseen"):
        finish(store, name, START + 1, now=START + 3, worker=True)
    assert [row["state"] for row in sessions(store, START + 3)] == ["kept"]


# Turning tracking off, deleting and retention.


def test_turning_off_keeps_records_and_stops_captures_and_answers(store, path):
    finish(store, "work", START + 1)
    OutcomeStore(path).configure({"enabled": False}, now=START + 2)
    finish(store, "later", START + 3)
    assert store.enabled is False and len(sessions(store, START + 3)) == 1
    with pytest.raises(OutcomeError) as refused:
        decide(store, "kept", START + 3)
    assert refused.value.code == "disabled"
    store.configure({"enabled": True}, now=START + 4)
    finish(store, "later", START + 3, now=START + 5)
    assert len(sessions(store, START + 5)) == 1, "work finished while it was off is never imported"


@pytest.mark.parametrize("args", [{"retention_days": 8}, {"retention_days": True}, {"enabled": 1}, {"delete": 1}])
def test_a_bad_preference_changes_nothing(store, args):
    before = store.snapshot(now=START)
    with pytest.raises(OutcomeError):
        store.configure({"enabled": False, **args}, now=START + 1)
    assert store.snapshot(now=START) == before


@pytest.mark.parametrize("enabled", [True, False])
def test_delete_removes_every_record_and_keeps_the_preferences(store, path, enabled):
    finish(store, "recognizable", START + 1)
    store.configure({"enabled": enabled, "retention_days": 7}, now=START + 2)
    assert store.configure({"delete": True}, now=START + 3) == {"enabled": enabled, "retention_days": 7}
    assert digest("session:recognizable").encode() not in path.read_bytes()
    store.configure({"enabled": True}, now=START + 4)
    finish(store, "recognizable", START + 1, now=START + 5)
    assert sessions(store, START + 5) == []


def test_a_session_expires_after_its_latest_turn_or_answer(store):
    finish(store, "quiet", START + DAY)
    finish(store, "answered", START + DAY)
    row = next(row for row in sessions(store, START + 2 * DAY) if row["session"] == digest("session:answered"))
    store.decide({"id": row["id"], "state": "kept"}, now=START + 3 * DAY)
    assert len(sessions(store, START + 31 * DAY - 1)) == 2
    assert [row["state"] for row in sessions(store, START + 31 * DAY)] == ["kept"]
    assert sessions(store, START + 33 * DAY) == []


def test_old_turns_of_a_session_still_in_use_expire_by_themselves(store):
    finish(store, "old", START + DAY, session="chat")
    finish(store, "new", START + 20 * DAY, session="chat")
    [row] = sessions(store, START + 31 * DAY)
    assert (row["turns"], row["first_at"]) == (1, START + 20 * DAY)


def test_a_longer_retention_does_not_claim_what_the_shorter_one_deleted(store):
    finish(store, "work", START + DAY)
    store.configure({"retention_days": 7}, now=START + 10 * DAY)
    store.configure({"retention_days": 90}, now=START + 10 * DAY)
    record = store.snapshot(now=START + 10 * DAY)
    assert record["sessions"] == [] and record["since"] == START + 3 * DAY
    finish(store, "work", START + DAY, now=START + 10 * DAY)
    assert sessions(store, START + 10 * DAY) == []


def test_growth_is_bounded_and_the_oldest_goes_first(store, monkeypatch):
    monkeypatch.setattr(outcome_store, "MAX_TURNS", 20)
    for index in range(21):
        finish(store, f"work-{index}", START + index + 1)
    record = store.snapshot(now=START + 30)
    assert [row["latest_at"] for row in record["sessions"]] == [START + index for index in range(21, 3, -1)]
    assert record["since"] == START + 3
    finish(store, "work-0", START + 1, now=START + 30)
    assert len(sessions(store, START + 30)) == 18, "a deleted turn must not come back"


# A file that cannot be used.


def test_a_locked_store_is_unavailable_and_kept(store, path, monkeypatch):
    finish(store, "work", START + 1)
    before = sessions(store, START + 1)
    connect = sqlite3.connect
    monkeypatch.setattr(outcome_store.sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0}))
    with closing(connect(path, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(OutcomeUnavailable) as caught:
            finish(store, "next", START + 2)
        assert str(path) not in str(caught.value)
    assert store.enabled is True and sessions(store, START + 2) == before


def damage_whole_file(path):
    path.write_bytes(b"not a database" * 100)


def damage_schema(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("DELETE FROM preferences")
        db.commit()


@pytest.mark.parametrize("damage", [damage_whole_file, damage_schema])
def test_a_damaged_file_is_set_aside_and_tracking_is_off(store, path, damage):
    finish(store, "work", START + 1)
    damage(path)
    opened = OutcomeStore(path)
    assert opened.enabled is False
    [copy] = path.parent.iterdir()
    assert copy.name.startswith("outcomes.sqlite3.corrupt-")
    assert opened.configure({"enabled": True}, now=START + 2)["enabled"] is True
    assert sessions(opened, START + 2) == []
    opened.configure({"delete": True}, now=START + 3)
    assert list(path.parent.iterdir()) == [path]


def test_a_damaged_copy_expires(store, path):
    damage_whole_file(path)
    opened = OutcomeStore(path)
    [copy] = path.parent.iterdir()
    written = copy.stat().st_mtime
    opened.prune(now=written + 30 * DAY - 10)
    assert copy.exists()
    opened.prune(now=written + 30 * DAY + 10)
    assert not copy.exists()


def test_a_newer_store_is_left_alone(store, path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 3")
    before = path.read_bytes()
    opened = OutcomeStore(path)
    assert opened.enabled is False
    with pytest.raises(OutcomeUnavailable):
        opened.configure({"enabled": True}, now=START)
    assert path.read_bytes() == before


def test_a_link_in_place_of_the_file_is_refused(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_bytes(b"keep me")
    path = tmp_path / "outcomes.sqlite3"
    path.symlink_to(elsewhere)
    with pytest.raises(OutcomeUnavailable):
        OutcomeStore(path).configure({"enabled": True}, now=START)
    assert elsewhere.read_bytes() == b"keep me"
