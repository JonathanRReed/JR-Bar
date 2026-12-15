"""The review totals for a range of local dates, built from one store snapshot."""

from __future__ import annotations

import copy
import json
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from jrbar.outcome_report import OutcomeReportError, build_report

HOUR = 3600
DAY = 24 * HOUR
WEEK = 168 * HOUR
CHICAGO = ZoneInfo("America/Chicago")

# The acceptance fixture in docs/CORE-PROTOCOL.md, "Outcomes".
RANGE = {"start": "2026-11-30", "end": "2026-12-06"}
RANGE_START = 1_796_018_400  # 2026-11-30 00:00 in Chicago
RANGE_END = 1_796_623_200  # 2026-12-07 00:00 in Chicago
NOW = 1_797_346_800  # 2026-12-15 09:00 in Chicago
EXAMPLE_ID = "4f1c0a9be27d4c55"
EXAMPLE_COMPLETED_AT = 1_796_223_600  # 2026-12-02 09:00 in Chicago

STATE_AFTER = {
    "accept": "accepted",
    "needs_work": "needs_work",
    "discard": "discarded",
    "ignore": "ignored",
    "reopen": "needs_work",
}

PROTOCOL_SUMMARY = {
    "eligible": 10,
    "reviewed": 7,
    "accepted": 5,
    "needs_work": 1,
    "discarded": 1,
    "unreviewed": 3,
    "ignored": 0,
    "attempts": 12,
    "first_pass": 4,
    "reworked": 3,
    "reopened": 1,
    "mature": 6,
    "reopened_7d": 1,
    "entries": 9,
    "timed_entries": 5,
    "timed_accepted": 4,
    "minutes": 62,
    "coverage": 0.7,
    "acceptance": 0.7142857142857143,
    "first_pass_rate": 0.5714285714285714,
    "rework_rate": 0.42857142857142855,
    "reopen_rate": 0.16666666666666666,
}

EMPTY_SUMMARY = {
    **dict.fromkeys(PROTOCOL_SUMMARY, 0),
    "minutes": None,
    "coverage": None,
    "acceptance": None,
    "first_pass_rate": None,
    "rework_rate": None,
    "reopen_rate": None,
}


def entry(action, at, minutes=None, *, undone=False):
    return {"action": action, "at": at, "minutes": minutes, "undone": undone}


def task(task_id, completed_at, *history, state=None, **fields):
    """One snapshot task. The state follows the last standing decision, as the store's does."""
    if state is None:
        standing = [item["action"] for item in history if not item["undone"] and item["action"] in STATE_AFTER]
        state = STATE_AFTER[standing[-1]] if standing else "unreviewed"
    return {
        "id": task_id,
        "revision": 1,
        "state": state,
        "provider": "codex",
        "category": None,
        "alias": None,
        "completed_at": completed_at,
        "attempts": 1,
        "children": 0,
        "sessions": 1,
        "history": list(history),
        **fields,
    }


def snapshot(*tasks, **fields):
    return {
        "enabled": True,
        "retention_days": 30,
        "timezone": "America/Chicago",
        "since": RANGE_START - DAY,
        "tasks": list(tasks),
        **fields,
    }


def summary(tasks, args=RANGE, *, now=NOW, **fields):
    return build_report(snapshot(*tasks, **fields), args, now=now)["summary"]


def chicago(*parts):
    return datetime(*parts, tzinfo=CHICAGO).timestamp()


def acceptance_fixture():
    """Ten eligible tasks: four accepted first, one of those reopened and still
    open, two accepted after rework, one discarded and three unreviewed."""
    done = [EXAMPLE_COMPLETED_AT + (index - 4) * HOUR for index in range(10)]
    names = [f"{index:016x}" for index in range(10)]
    names[4] = EXAMPLE_ID
    first_minutes = [20, 10, 20, None]
    tasks = [
        task(names[index], done[index], entry("accept", done[index] + DAY, first_minutes[index]))
        for index in range(4)
    ]
    tasks[0]["history"].append(entry("reopen", done[0] + 2 * DAY))
    tasks[0].update(state="needs_work", children=2)
    tasks[1].update(children=1)
    for index, minutes in ((4, 12), (5, 0)):
        tasks.append(
            task(
                names[index],
                done[index],
                entry("needs_work", done[index] + DAY),
                entry("accept", done[index] + 3 * DAY, minutes),
                attempts=2,
            )
        )
    tasks[4].update(revision=3, category="code", children=1)
    tasks.append(task(names[6], done[6], entry("discard", done[6] + DAY)))
    tasks.extend(task(names[index], done[index]) for index in (7, 8, 9))
    return snapshot(*tasks)


# --- The acceptance fixture


def test_acceptance_fixture_matches_the_protocol_example():
    report = build_report(acceptance_fixture(), {**RANGE, "rows": True}, now=NOW)

    assert list(report) == [
        "version", "enabled", "retention_days", "timezone", "start", "end", "as_of",
        "partial", "summary", "groups", "resources", "rows", "total", "offset",
    ]  # fmt: skip
    assert {key: report[key] for key in list(report)[:8]} == {
        "version": 1,
        "enabled": True,
        "retention_days": 30,
        "timezone": "America/Chicago",
        "start": "2026-11-30",
        "end": "2026-12-06",
        "as_of": 1_797_346_800,
        "partial": False,
    }
    assert report["summary"] == PROTOCOL_SUMMARY
    assert list(report["summary"]) == list(PROTOCOL_SUMMARY)
    assert report["groups"][0] == {
        "dimension": "provider", "label": "codex", "eligible": 10, "reviewed": 7,
        "accepted": 5, "first_pass": 4, "reworked": 3,
    }  # fmt: skip
    assert next(row for row in report["rows"] if row["id"] == EXAMPLE_ID) == {
        "id": EXAMPLE_ID, "revision": 3, "state": "accepted", "provider": "codex",
        "category": "code", "completed_at": 1_796_223_600, "attempts": 2, "children": 1,
        "sessions": 1, "minutes": 12, "first_pass": False, "reworked": True, "reopened": False,
    }  # fmt: skip
    assert (report["total"], report["offset"], len(report["rows"])) == (10, 0, 10)
    assert report["resources"] == {"processed_tokens": None, "status": "unavailable"}
    json.dumps(report, allow_nan=False)


def test_fixture_counts_by_state_add_up_to_eligible():
    totals = build_report(acceptance_fixture(), RANGE, now=NOW)["summary"]

    assert totals["accepted"] + totals["needs_work"] + totals["discarded"] + totals["unreviewed"] == 10
    assert totals["coverage"] == 7 / 10
    assert totals["acceptance"] == 5 / 7
    assert totals["first_pass_rate"] == 4 / 7
    assert totals["rework_rate"] == 3 / 7
    assert totals["reopen_rate"] == 1 / 6


def test_children_and_extra_attempts_change_no_task_total():
    plain = acceptance_fixture()
    for item in plain["tasks"]:
        item.update(attempts=1, children=0)

    with_children = build_report(acceptance_fixture(), RANGE, now=NOW)["summary"]
    without = build_report(plain, RANGE, now=NOW)["summary"]

    assert without.pop("attempts") == 10
    assert with_children.pop("attempts") == 12
    assert with_children == without


# --- Empty, off and unreviewed


def test_no_records_gives_zeros_and_nulls():
    report = build_report(
        {"enabled": False, "retention_days": 30, "timezone": "America/Chicago", "since": None, "tasks": []},
        {},
        now=NOW,
    )

    assert report["summary"] == EMPTY_SUMMARY
    assert (report["groups"], report["rows"], report["total"], report["offset"]) == ([], [], 0, 0)
    assert (report["enabled"], report["partial"]) == (False, True)
    assert (report["start"], report["end"]) == ("2026-12-09", "2026-12-15")


def test_unreviewed_work_is_not_a_failure():
    totals = summary([task("a", RANGE_START), task("b", RANGE_START + 1)])

    assert (totals["eligible"], totals["unreviewed"], totals["reviewed"]) == (2, 2, 0)
    assert totals["coverage"] == 0.0
    for rate in ("acceptance", "first_pass_rate", "rework_rate", "reopen_rate"):
        assert totals[rate] is None


def test_tracking_off_still_describes_the_retained_records():
    records = acceptance_fixture()
    records["enabled"] = False

    report = build_report(records, RANGE, now=NOW)

    expected = {**PROTOCOL_SUMMARY, "mature": 0, "reopened_7d": 0, "reopen_rate": None}
    assert report["summary"] == expected
    assert (report["enabled"], report["partial"]) == (False, True)


# --- Corrections and revisions


def test_an_undone_entry_counts_in_no_metric():
    done = RANGE_START + HOUR
    corrected = task(
        "a",
        done,
        entry("accept", done + 60, 30, undone=True),
        entry("needs_work", done + 120, 4),
        entry("accept", done + 180, 6),
        entry("reopen", done + 240, undone=True),
        attempts=2,
    )

    report = build_report(snapshot(corrected), {**RANGE, "rows": True}, now=NOW)

    totals = report["summary"]
    assert (totals["reviewed"], totals["accepted"], totals["first_pass"]) == (1, 1, 0)
    assert (totals["reworked"], totals["reopened"], totals["reopened_7d"], totals["mature"]) == (1, 0, 0, 1)
    assert (totals["entries"], totals["timed_entries"], totals["minutes"]) == (2, 2, 10)
    row = report["rows"][0]
    assert (row["first_pass"], row["reworked"], row["reopened"], row["minutes"]) == (False, True, False, 10)


def test_a_mistaken_reopen_that_was_undone_is_not_a_reopen():
    done = RANGE_START + HOUR
    totals = summary([task("a", done, entry("accept", done + 60), entry("reopen", done + 120, undone=True))])

    assert (totals["accepted"], totals["first_pass"], totals["reworked"], totals["reopened"]) == (1, 1, 0, 0)
    assert (totals["mature"], totals["reopened_7d"], totals["reopen_rate"]) == (1, 0, 0.0)


def test_first_acceptance_is_the_first_one_still_standing():
    done = RANGE_START + HOUR
    retried = task(
        "a",
        done,
        entry("accept", done + 60, undone=True),
        entry("accept", NOW - WEEK + 60),
    )

    totals = summary([retried], {"days": 30})

    assert (totals["accepted"], totals["first_pass"], totals["mature"]) == (1, 1, 0)


def test_several_reopens_count_one_reopened_task():
    done = RANGE_START + HOUR
    looped = task(
        "a",
        done,
        entry("accept", done + 60, 5),
        entry("reopen", done + 120),
        entry("accept", done + 180, 5),
        entry("reopen", done + 240),
        entry("accept", done + 300, 5),
        attempts=3,
    )

    totals = summary([looped])

    assert (totals["reopened"], totals["reworked"], totals["reopened_7d"], totals["mature"]) == (1, 1, 1, 1)
    assert (totals["first_pass"], totals["accepted"], totals["entries"], totals["minutes"]) == (1, 1, 3, 15)
    assert totals["attempts"] == 3


def test_an_edit_corrects_the_minutes_of_the_latest_review_entry():
    done = RANGE_START + HOUR
    edited = task(
        "a",
        done,
        entry("edit", done + 30, 99),
        entry("needs_work", done + 60, 7),
        entry("accept", done + 120, 45),
        entry("edit", done + 180, 15),
        entry("edit", done + 240, 500, undone=True),
        entry("edit", done + 300),
    )

    report = build_report(snapshot(edited), {**RANGE, "rows": True}, now=NOW)

    assert (report["summary"]["entries"], report["summary"]["timed_entries"]) == (2, 2)
    assert report["summary"]["minutes"] == 22
    assert report["rows"][0]["minutes"] == 22


def test_unknown_minutes_and_zero_minutes_are_different():
    done = RANGE_START + HOUR
    tasks = [
        task("zero", done, entry("accept", done + 60, 0)),
        task("unknown", done, entry("accept", done + 60)),
        task("bad", done, entry("accept", done + 60, 2000)),
        task("timed", done, entry("needs_work", done + 60, 8)),
    ]

    report = build_report(snapshot(*tasks), {**RANGE, "rows": True}, now=NOW)

    totals = report["summary"]
    assert (totals["entries"], totals["timed_entries"], totals["timed_accepted"], totals["minutes"]) == (4, 2, 1, 8)
    assert {row["id"]: row["minutes"] for row in report["rows"]} == {
        "zero": 0, "unknown": None, "bad": None, "timed": 8,
    }  # fmt: skip
    assert summary([tasks[1]])["minutes"] is None


def test_summary_minutes_is_the_sum_of_the_eligible_rows():
    report = build_report(acceptance_fixture(), {**RANGE, "rows": True}, now=NOW)

    assert sum(row["minutes"] or 0 for row in report["rows"]) == report["summary"]["minutes"]
    assert sum(row["attempts"] for row in report["rows"]) == report["summary"]["attempts"]


# --- Ignored tasks


def test_an_ignored_task_leaves_every_total_except_ignored():
    done = RANGE_START + HOUR
    ignored = task(
        "skip", done, entry("accept", done + 60, 9), entry("reopen", done + 120), entry("ignore", done + 180), attempts=4
    )
    kept = task("keep", done, entry("accept", done + 60, 3))

    report = build_report(snapshot(ignored, kept), {**RANGE, "rows": True}, now=NOW)

    totals = report["summary"]
    assert (totals["ignored"], totals["eligible"], totals["reviewed"], totals["accepted"]) == (1, 1, 1, 1)
    assert (totals["attempts"], totals["entries"], totals["minutes"]) == (1, 1, 3)
    assert (totals["reworked"], totals["reopened"], totals["mature"], totals["reopened_7d"]) == (0, 0, 1, 0)
    assert [group["eligible"] for group in report["groups"]] == [1, 1, 1]
    assert report["total"] == 2
    assert {row["id"]: row["state"] for row in report["rows"]} == {"skip": "ignored", "keep": "accepted"}


# --- The seven-day reopen cohort


def test_reopen_cohort_waits_a_full_168_hours():
    young = task("young", NOW - 8 * DAY, entry("accept", NOW - WEEK + 1), entry("reopen", NOW - DAY))
    ripe = task("ripe", NOW - 8 * DAY, entry("accept", NOW - WEEK))

    totals = summary([young, ripe], {"days": 30})

    assert (totals["accepted"], totals["reopened"], totals["first_pass"]) == (1, 1, 2)
    assert (totals["mature"], totals["reopened_7d"], totals["reopen_rate"]) == (1, 0, 0.0)


def test_reopen_counts_only_within_168_hours_of_the_first_acceptance():
    accepted = NOW - 20 * DAY
    on_time = task("on-time", accepted - HOUR, entry("accept", accepted), entry("reopen", accepted + WEEK))
    late = task("late", accepted - HOUR, entry("accept", accepted), entry("reopen", accepted + WEEK + 1))
    second = task(
        "second",
        accepted - HOUR,
        entry("accept", accepted),
        entry("reopen", accepted + WEEK + 1),
        entry("accept", accepted + WEEK + 2),
        entry("reopen", accepted + WEEK + 3),
    )

    totals = summary([on_time, late, second], {"days": 30}, since=accepted - DAY)

    assert (totals["mature"], totals["reopened_7d"], totals["reopened"]) == (3, 1, 3)
    assert totals["reopen_rate"] == 1 / 3


def test_reopen_cohort_goes_by_the_first_acceptance_date():
    before = RANGE_START - DAY
    late_review = task("late-review", RANGE_START + HOUR, entry("accept", RANGE_END + HOUR))
    old_task = task("old-task", before, entry("accept", RANGE_START + HOUR), entry("reopen", RANGE_START + 2 * HOUR))
    old_review = task("old-review", before, entry("accept", before + HOUR))

    totals = summary([late_review, old_task, old_review], since=before - DAY)

    assert (totals["eligible"], totals["accepted"], totals["reopened"]) == (1, 1, 0)
    assert (totals["mature"], totals["reopened_7d"], totals["reopen_rate"]) == (1, 1, 1.0)


def test_reopen_cohort_needs_tracking_on_since_the_acceptance():
    done = RANGE_START + HOUR
    accepted = task("a", done, entry("accept", done + HOUR))

    assert summary([accepted], since=done)["mature"] == 1
    assert summary([accepted], since=done + HOUR)["mature"] == 1
    assert summary([accepted], since=done + HOUR + 1)["mature"] == 0
    assert summary([accepted], since=None)["mature"] == 0
    assert summary([accepted], enabled=False)["mature"] == 0


def test_an_ignored_task_is_not_in_the_reopen_cohort():
    done = RANGE_START + HOUR
    dropped = task("a", done, entry("accept", done + 60), entry("reopen", done + 120), entry("ignore", done + 180))

    assert summary([dropped])["mature"] == 0


# --- Ranges and time zones


def test_days_counts_local_dates_and_ends_today():
    late = chicago(2026, 12, 15, 23, 59, 59)
    week = build_report(snapshot(), {}, now=late)
    today = build_report(snapshot(), {"days": 1}, now=late)
    year = build_report(snapshot(), {"days": 366}, now=late)

    assert (week["start"], week["end"]) == ("2026-12-09", "2026-12-15")
    assert (today["start"], today["end"]) == ("2026-12-15", "2026-12-15")
    assert (year["start"], year["end"]) == ("2025-12-15", "2026-12-15")
    assert build_report(snapshot(), {"days": 1}, now=late + 1)["start"] == "2026-12-16"


def test_today_follows_the_saved_zone_not_utc():
    evening = chicago(2026, 12, 15, 20)
    tasks = [
        task("small-hours", chicago(2026, 12, 15, 2)),
        task("morning", chicago(2026, 12, 15, 10)),
        task("evening", chicago(2026, 12, 15, 19)),
    ]

    def today(zone):
        report = build_report(snapshot(*tasks, timezone=zone), {"days": 1, "rows": True}, now=evening)
        return report["timezone"], report["start"], [row["id"] for row in report["rows"]]

    assert today("America/Chicago") == ("America/Chicago", "2026-12-15", ["evening", "morning", "small-hours"])
    assert today("UTC") == ("UTC", "2026-12-16", ["evening"])
    assert today("Asia/Tokyo") == ("Asia/Tokyo", "2026-12-16", ["evening", "morning"])


def test_range_is_half_open_from_midnight_to_midnight():
    tasks = [
        task("before", RANGE_START - 1),
        task("first", RANGE_START),
        task("last", RANGE_END - 1),
        task("after", RANGE_END),
    ]

    report = build_report(snapshot(*tasks), {**RANGE, "rows": True}, now=NOW)

    assert [row["id"] for row in report["rows"]] == ["last", "first"]
    assert report["summary"]["eligible"] == 2


@pytest.mark.parametrize(
    ("day", "hours"),
    [("2026-03-08", 23), ("2026-11-01", 25), ("2026-07-04", 24)],
)
def test_a_local_date_keeps_its_real_length_across_daylight_saving(day, hours):
    parts = tuple(int(part) for part in day.split("-"))
    opens = chicago(*parts)
    closes = opens + hours * HOUR
    assert datetime.fromtimestamp(closes, CHICAGO).strftime("%d %H:%M") == f"{parts[2] + 1:02d} 00:00"
    tasks = [
        task("before", opens - 1),
        task("first", opens),
        task("last", closes - 1),
        task("after", closes),
    ]

    named = build_report(snapshot(*tasks), {"start": day, "end": day, "rows": True}, now=closes + DAY)

    assert [row["id"] for row in named["rows"]] == ["last", "first"]


def test_days_window_is_calendar_dates_not_multiples_of_24_hours():
    noon = chicago(2026, 11, 2, 12)
    midnight = chicago(2026, 11, 1)
    assert noon - midnight == 37 * HOUR
    tasks = [task("in", midnight), task("out", midnight - 1)]

    report = build_report(snapshot(*tasks, since=midnight - DAY), {"days": 2, "rows": True}, now=noon)

    assert (report["start"], report["end"]) == ("2026-11-01", "2026-11-02")
    assert [row["id"] for row in report["rows"]] == ["in"]


def test_a_date_whose_midnight_does_not_exist_starts_at_the_first_real_instant():
    # Havana skips 00:00 to 01:00 on 2026-03-08, so that date is 23 hours long.
    opens = datetime(2026, 3, 8, 5, tzinfo=timezone.utc).timestamp()
    closes = datetime(2026, 3, 9, 4, tzinfo=timezone.utc).timestamp()
    tasks = [
        task("before", opens - 1),
        task("first", opens),
        task("last", closes - 1),
        task("after", closes),
    ]
    records = snapshot(*tasks, timezone="America/Havana")

    that_day = build_report(records, {"start": "2026-03-08", "end": "2026-03-08", "rows": True}, now=closes + DAY)
    day_before = build_report(records, {"start": "2026-03-07", "end": "2026-03-07", "rows": True}, now=closes + DAY)

    assert [row["id"] for row in that_day["rows"]] == ["last", "first"]
    assert [row["id"] for row in day_before["rows"]] == ["before"]


def test_local_resolves_to_the_systems_zone_name(monkeypatch):
    monkeypatch.setenv("TZ", "America/Chicago")
    local = acceptance_fixture()
    local["timezone"] = "local"

    report = build_report(local, RANGE, now=NOW)

    assert report["timezone"] == "America/Chicago"
    assert report["summary"] == PROTOCOL_SUMMARY


@pytest.mark.parametrize(
    ("zone", "day", "hours"),
    [("America/New_York", "2026-03-08", 23), ("Europe/London", "2026-10-25", 25), ("Asia/Tokyo", "2026-03-08", 24)],
)
def test_local_uses_true_calendar_boundaries(monkeypatch, zone, day, hours):
    monkeypatch.setenv("TZ", zone)
    opens = datetime(*(int(part) for part in day.split("-")), tzinfo=ZoneInfo(zone)).timestamp()
    closes = opens + hours * HOUR
    tasks = [task("before", opens - 1), task("first", opens), task("last", closes - 1), task("after", closes)]

    report = build_report(
        snapshot(*tasks, timezone="local"), {"start": day, "end": day, "rows": True}, now=closes + DAY
    )

    assert report["timezone"] == zone
    assert [row["id"] for row in report["rows"]] == ["last", "first"]


def test_local_without_a_tz_variable_still_names_a_real_zone(monkeypatch):
    monkeypatch.delenv("TZ", raising=False)

    name = build_report(snapshot(timezone="local"), {}, now=NOW)["timezone"]

    assert name != "local"
    assert ZoneInfo(name).key == name


def test_an_unusable_tz_variable_falls_through(monkeypatch):
    monkeypatch.setenv("TZ", "Not/AZone")

    name = build_report(snapshot(timezone="local"), {}, now=NOW)["timezone"]

    assert ZoneInfo(name).key == name


@pytest.mark.parametrize(
    "args",
    [
        {"days": 0},
        {"days": 367},
        {"days": "7"},
        {"days": 7.0},
        {"days": True},
        {"start": "2026-11-30"},
        {"end": "2026-12-06"},
        {"days": 7, **RANGE},
        {"start": "2026-12-06", "end": "2026-11-30"},
        {"start": "2026-01-01", "end": "2027-01-02"},
        {"start": "20261130", "end": "2026-12-06"},
        {"start": "2026-11-30T00:00", "end": "2026-12-06"},
        {"start": "2026-02-30", "end": "2026-03-01"},
        {"start": 20261130, "end": 20261206},
        {"start": "9999-12-31", "end": "9999-12-31"},
        {"rows": 1},
        {"rows": "true"},
        {"offset": -1},
        {"offset": 1.5},
        {"limit": 0},
        {"limit": 101},
        {"limit": True},
    ],
)
def test_a_bad_argument_is_invalid_args(args):
    with pytest.raises(OutcomeReportError) as refused:
        build_report(acceptance_fixture(), args, now=NOW)

    assert refused.value.code == "invalid_args"


def test_a_range_can_cover_366_dates_and_no_more():
    report = build_report(snapshot(), {"start": "2026-01-01", "end": "2027-01-01"}, now=NOW)

    assert (report["start"], report["end"]) == ("2026-01-01", "2027-01-01")


def test_unknown_arguments_are_ignored():
    report = build_report(acceptance_fixture(), {**RANGE, "colour": "teal", "queue": "yes"}, now=NOW)

    assert report["summary"] == PROTOCOL_SUMMARY


# --- Partial coverage


def test_partial_when_tracking_started_after_the_range_did():
    assert build_report(snapshot(since=RANGE_START), RANGE, now=NOW)["partial"] is False
    assert build_report(snapshot(since=RANGE_START + 1), RANGE, now=NOW)["partial"] is True
    assert build_report(snapshot(since=None), RANGE, now=NOW)["partial"] is True
    assert build_report(snapshot(enabled=False), RANGE, now=NOW)["partial"] is True


def test_partial_when_the_range_starts_before_the_retention_limit():
    edge = RANGE_START + 30 * DAY

    assert build_report(snapshot(), RANGE, now=edge)["partial"] is False
    assert build_report(snapshot(), RANGE, now=edge + 1)["partial"] is True
    assert build_report(snapshot(retention_days=7), RANGE, now=NOW)["partial"] is True
    assert build_report(snapshot(retention_days=366), RANGE, now=edge + 1)["partial"] is False


# --- Groups


def test_groups_cover_the_same_tasks_in_each_dimension():
    done = RANGE_START + HOUR
    tasks = [
        task("a", done, entry("accept", done + 60), provider="claude", category="code", sessions=1),
        task("b", done, entry("needs_work", done + 60), provider="claude", category="writing", sessions=2),
        task("c", done, provider="codex", category=None, sessions=3, children=2),
        task("d", done, entry("discard", done + 60), provider="codex", category="code", sessions=0),
        task("e", done, provider=None, category="research", sessions=None),
        task("f", done, entry("ignore", done + 60), provider="pi", category="other", sessions=1),
    ]

    groups = build_report(snapshot(*tasks), RANGE, now=NOW)["groups"]

    assert [(group["dimension"], group["label"], group["eligible"]) for group in groups] == [
        ("provider", "claude", 2),
        ("provider", "codex", 2),
        ("provider", "unknown", 1),
        ("category", "code", 2),
        ("category", "research", 1),
        ("category", "uncategorized", 1),
        ("category", "writing", 1),
        ("workflow", "delegated", 1),
        ("workflow", "multi_session", 1),
        ("workflow", "single_session", 1),
        ("workflow", "unknown", 2),
    ]
    assert groups[0] == {
        "dimension": "provider", "label": "claude", "eligible": 2, "reviewed": 2,
        "accepted": 1, "first_pass": 1, "reworked": 1,
    }  # fmt: skip
    for dimension in ("provider", "category", "workflow"):
        assert sum(group["eligible"] for group in groups if group["dimension"] == dimension) == 5


def test_every_dimension_adds_up_to_the_summary():
    report = build_report(acceptance_fixture(), RANGE, now=NOW)

    for dimension in ("provider", "category", "workflow"):
        mine = [group for group in report["groups"] if group["dimension"] == dimension]
        for field in ("eligible", "reviewed", "accepted", "first_pass", "reworked"):
            assert sum(group[field] for group in mine) == report["summary"][field]
    workflow = {group["label"]: group["eligible"] for group in report["groups"] if group["dimension"] == "workflow"}
    assert workflow == {"delegated": 3, "single_session": 7}


def test_workflow_is_unknown_without_a_session_count():
    done = RANGE_START + HOUR
    tasks = [
        task("none", done, sessions=None),
        task("zero", done, sessions=0),
        task("flag", done, sessions=True),
        task("children", done, sessions=None, children=1),
    ]

    groups = build_report(snapshot(*tasks), RANGE, now=NOW)["groups"]

    workflow = {group["label"]: group["eligible"] for group in groups if group["dimension"] == "workflow"}
    assert workflow == {"delegated": 1, "unknown": 3}


# --- Rows and privacy


def test_rows_are_empty_unless_asked_for_and_total_still_counts():
    report = build_report(acceptance_fixture(), RANGE, now=NOW)

    assert (report["rows"], report["total"], report["offset"]) == ([], 10, 0)


def test_rows_are_newest_first_then_by_id_and_paged():
    done = RANGE_START + HOUR
    tasks = [task("b", done), task("c", done + 60), task("a", done), task("d", done - 60)]

    def page(**args):
        report = build_report(snapshot(*tasks), {**RANGE, "rows": True, **args}, now=NOW)
        return [row["id"] for row in report["rows"]], report["total"], report["offset"]

    assert page() == (["c", "a", "b", "d"], 4, 0)
    assert page(offset=1, limit=2) == (["a", "b"], 4, 1)
    assert page(offset=3) == (["d"], 4, 3)
    assert page(offset=9) == ([], 4, 9)


def test_limit_defaults_to_100_rows():
    tasks = [task(f"{index:04d}", RANGE_START + index) for index in range(250)]

    report = build_report(snapshot(*tasks), {**RANGE, "rows": True}, now=NOW)

    assert (len(report["rows"]), report["total"]) == (100, 250)
    assert report["rows"][0]["id"] == "0249"


def test_an_open_report_never_contains_an_alias_or_a_history():
    records = acceptance_fixture()
    for index, item in enumerate(records["tasks"]):
        item["alias"] = f"SECRET-ALIAS-{index}"
        item["session"] = "SECRET-SESSION"
        for step in item["history"]:
            step["note"] = "SECRET-NOTE"

    for args in (RANGE, {**RANGE, "rows": True}, {**RANGE, "rows": True, "queue": True}, {"days": 366, "rows": True}):
        report = build_report(records, args, now=NOW)
        text = json.dumps(report)
        assert "SECRET" not in text
        assert "alias" not in text
        assert "history" not in text
        for row in report["rows"]:
            assert list(row) == [
                "id", "revision", "state", "provider", "category", "completed_at", "attempts",
                "children", "sessions", "minutes", "first_pass", "reworked", "reopened",
            ]  # fmt: skip


def test_an_open_report_ignores_queue():
    old = task("old", RANGE_START - 5 * DAY)

    report = build_report(snapshot(old), {**RANGE, "rows": True, "queue": True}, now=NOW)

    assert (report["rows"], report["total"]) == ([], 0)


def test_review_always_carries_rows_with_alias_and_history():
    records = acceptance_fixture()
    records["tasks"][4]["alias"] = "Synthetic alias"
    records["tasks"][4]["history"][0]["note"] = "not for the wire"

    report = build_report(records, RANGE, now=NOW, private=True)

    assert (len(report["rows"]), report["total"]) == (10, 10)
    row = next(row for row in report["rows"] if row["id"] == EXAMPLE_ID)
    assert list(row)[-2:] == ["alias", "history"]
    assert row["alias"] == "Synthetic alias"
    assert row["history"] == [
        {"action": "needs_work", "at": EXAMPLE_COMPLETED_AT + DAY, "minutes": None, "undone": False},
        {"action": "accept", "at": EXAMPLE_COMPLETED_AT + 3 * DAY, "minutes": 12, "undone": False},
    ]
    assert all(row["alias"] is None for row in report["rows"] if row["id"] != EXAMPLE_ID)
    assert report["summary"] == PROTOCOL_SUMMARY


def test_review_history_keeps_undone_edit_and_link_entries():
    done = RANGE_START + HOUR
    history = [
        entry("link", done + 30),
        entry("edit", done + 60),
        entry("accept", done + 90, 5, undone=True),
    ]

    report = build_report(snapshot(task("a", done, *history)), RANGE, now=NOW, private=True)

    assert report["rows"][0]["history"] == history
    assert report["rows"][0]["state"] == "unreviewed"
    assert report["rows"][0]["first_pass"] is None


def test_review_queue_lists_every_retained_unreviewed_task_whatever_the_range():
    records = acceptance_fixture()
    records["tasks"].append(task("older", RANGE_START - 9 * DAY))
    records["tasks"].append(task("newer", RANGE_END + DAY))
    records["tasks"].append(task("ignored", RANGE_START + HOUR, entry("ignore", RANGE_START + 2 * HOUR)))

    report = build_report(records, {**RANGE, "queue": True}, now=NOW, private=True)

    assert [row["id"] for row in report["rows"]] == [
        "newer", "0000000000000009", "0000000000000008", "0000000000000007", "older",
    ]  # fmt: skip
    assert report["total"] == 5
    assert {row["state"] for row in report["rows"]} == {"unreviewed"}
    assert report["summary"] == {**PROTOCOL_SUMMARY, "ignored": 1}
    paged = build_report(records, {**RANGE, "queue": True, "offset": 4, "limit": 1}, now=NOW, private=True)
    assert ([row["id"] for row in paged["rows"]], paged["total"], paged["offset"]) == (["older"], 5, 4)


def test_review_over_366_days_lists_ignored_tasks_too():
    records = acceptance_fixture()
    records["tasks"].append(task("ignored", NOW - 300 * DAY, entry("ignore", NOW - 299 * DAY)))
    records["tasks"].append(task("open", NOW - 200 * DAY, entry("needs_work", NOW - 199 * DAY)))

    report = build_report(records, {"days": 366}, now=NOW, private=True)

    assert report["total"] == 12
    states = [row["state"] for row in report["rows"]]
    assert states.count("ignored") == 1
    assert states.count("needs_work") == 2
    assert report["rows"][-1]["id"] == "ignored"
    assert report["rows"][-1]["history"] == [
        {"action": "ignore", "at": NOW - 299 * DAY, "minutes": None, "undone": False}
    ]


@pytest.mark.parametrize("flag", ["yes", 1, 0])
def test_review_refuses_a_queue_that_is_not_a_boolean(flag):
    with pytest.raises(OutcomeReportError) as refused:
        build_report(acceptance_fixture(), {"queue": flag}, now=NOW, private=True)

    assert refused.value.code == "invalid_args"


# --- Review scopes and the latest completion


def scoped_records():
    done = RANGE_START + HOUR
    return snapshot(
        task("in-range", done, latest_at=done),
        task("old-open", done - 20 * DAY, entry("needs_work", done - 19 * DAY), latest_at=done + 2 * DAY, attempts=2),
        task("old-kept", done - 20 * DAY, entry("accept", done - 19 * DAY), latest_at=done - 20 * DAY),
        task("old-ignored", done - 30 * DAY, entry("ignore", done - 29 * DAY), latest_at=done - 30 * DAY),
        task("new-open", RANGE_END + DAY, entry("needs_work", RANGE_END + 2 * DAY), latest_at=RANGE_END + DAY),
        task("tie-b", done - 5 * DAY, entry("needs_work", done - 4 * DAY), latest_at=done + DAY, attempts=2),
        task("tie-a", done - 6 * DAY, entry("needs_work", done - 4 * DAY), latest_at=done + DAY, attempts=2),
    )


def test_scope_all_lists_every_retained_task_with_the_latest_attempt_first():
    report = build_report(scoped_records(), {**RANGE, "scope": "all"}, now=NOW, private=True)

    assert [row["id"] for row in report["rows"]] == [
        "new-open", "old-open", "tie-a", "tie-b", "in-range", "old-kept", "old-ignored",
    ]  # fmt: skip
    assert report["total"] == 7
    assert (report["summary"]["eligible"], report["summary"]["unreviewed"]) == (1, 1)
    assert [group["eligible"] for group in report["groups"]] == [1, 1, 1]


def test_scope_needs_work_lists_every_retained_task_that_needs_work():
    report = build_report(scoped_records(), {**RANGE, "scope": "needs_work", "limit": 2}, now=NOW, private=True)
    second = build_report(
        scoped_records(), {**RANGE, "scope": "needs_work", "offset": 2, "limit": 2}, now=NOW, private=True
    )

    assert ([row["id"] for row in report["rows"]], report["total"]) == (["new-open", "old-open"], 4)
    assert ([row["id"] for row in second["rows"]], second["total"], second["offset"]) == (["tie-a", "tie-b"], 4, 2)


def test_without_a_scope_rows_keep_to_the_range_and_the_first_completion():
    records = scoped_records()
    records["tasks"].append(task("late-attempt", RANGE_START, latest_at=RANGE_END + 5 * DAY, attempts=2))

    report = build_report(records, RANGE, now=NOW, private=True)

    assert [row["id"] for row in report["rows"]] == ["in-range", "late-attempt"]


@pytest.mark.parametrize(
    "args",
    [{"scope": "accepted"}, {"scope": "unreviewed"}, {"scope": True}, {"scope": ""}, {"scope": "all", "queue": True}],
)
def test_review_refuses_a_scope_it_does_not_know_or_a_scope_with_queue(args):
    with pytest.raises(OutcomeReportError) as refused:
        build_report(scoped_records(), args, now=NOW, private=True)

    assert refused.value.code == "invalid_args"


def test_a_scope_with_queue_false_is_a_scope():
    report = build_report(scoped_records(), {"scope": "needs_work", "queue": False}, now=NOW, private=True)

    assert report["total"] == 4


def test_an_open_report_ignores_scope_and_never_sends_latest_at():
    for scope in ("all", "needs_work", "nonsense", 7):
        report = build_report(scoped_records(), {**RANGE, "rows": True, "scope": scope}, now=NOW)

        assert ([row["id"] for row in report["rows"]], report["total"]) == (["in-range"], 1)
        assert "latest_at" not in json.dumps(report)


def test_review_rows_carry_the_latest_completion_when_the_store_has_one():
    done = RANGE_START + HOUR
    records = snapshot(
        task("joined", done, latest_at=done + DAY, attempts=2),
        task("single", done + 1, latest_at=done + 1),
        task("older-store", done + 2),
    )

    rows = build_report(records, RANGE, now=NOW, private=True)["rows"]

    assert [(row["id"], row.get("latest_at")) for row in rows] == [
        ("older-store", None), ("single", done + 1), ("joined", done + DAY),
    ]  # fmt: skip
    assert list(rows[1])[-3:] == ["latest_at", "alias", "history"]
    assert "latest_at" not in rows[0]
    scoped = build_report(records, {"scope": "all"}, now=NOW, private=True)["rows"]
    assert [row["id"] for row in scoped] == ["joined", "older-store", "single"]


def test_a_latest_completion_that_is_not_a_time_is_unavailable():
    with pytest.raises(OutcomeReportError) as refused:
        build_report(snapshot(task("a", RANGE_START, latest_at="soon")), RANGE, now=NOW)

    assert refused.value.code == "unavailable"


# --- A pure function


def test_the_snapshot_and_arguments_are_left_alone_and_nothing_is_shared():
    records = acceptance_fixture()
    args = {**RANGE, "rows": True}
    before = copy.deepcopy((records, args))

    first = build_report(records, args, now=NOW, private=True)
    again = build_report(records, args, now=NOW, private=True)

    assert (records, args) == before
    assert first == again
    first["rows"][0]["history"].append("changed")
    for row in first["rows"]:
        for step in row["history"]:
            if isinstance(step, dict):
                step["undone"] = True
    assert (records, args) == before
    assert build_report(records, args, now=NOW, private=True) == again


def test_as_of_is_a_whole_epoch_second():
    assert build_report(snapshot(), RANGE, now=NOW + 0.75)["as_of"] == NOW
    assert type(build_report(snapshot(), RANGE, now=float(NOW))["as_of"]) is int


@pytest.mark.parametrize(
    "damage",
    [
        {"tasks": None},
        {"tasks": [None]},
        {"enabled": "yes"},
        {"retention_days": None},
        {"retention_days": 0},
        {"since": "yesterday"},
        {"timezone": "Not/AZone"},
        {"timezone": None},
        {"tasks": [task("a", RANGE_START, state="finished")]},
        {"tasks": [task("a", None)]},
        {"tasks": [task("a", float("nan"))]},
        {"tasks": [task(7, RANGE_START)]},
        {"tasks": [task("a", RANGE_START, attempts=None)]},
        {"tasks": [task("a", RANGE_START, children=-1)]},
        {"tasks": [task("a", RANGE_START, revision="3")]},
        {"tasks": [{**task("a", RANGE_START), "history": None}]},
        {"tasks": [{**task("a", RANGE_START), "history": ["accept"]}]},
        {"tasks": [task("a", RANGE_START, entry("accept", None), state="accepted")]},
        {"tasks": [task("a", RANGE_START, {"action": "accept", "at": RANGE_START}, state="accepted")]},
    ],
)
def test_a_snapshot_that_cannot_be_read_is_unavailable(damage):
    with pytest.raises(OutcomeReportError) as refused:
        build_report(snapshot(**damage), RANGE, now=NOW)

    assert refused.value.code == "unavailable"


@pytest.mark.parametrize("now", [None, "now", float("nan"), float("inf"), True])
def test_now_has_to_be_a_real_clock_reading(now):
    with pytest.raises(OutcomeReportError):
        build_report(snapshot(), RANGE, now=now)


# --- Many records


def large_snapshot(repeats):
    """The acceptance fixture repeated, spread over 300 days ending two weeks ago."""
    pattern = acceptance_fixture()["tasks"]
    newest = NOW - 14 * DAY
    step = 300 * DAY / (repeats * len(pattern))
    tasks = []
    for index in range(repeats * len(pattern)):
        source = pattern[index % len(pattern)]
        shift = newest - index * step - source["completed_at"]
        history = [{**item, "at": item["at"] + shift} for item in source["history"]]
        tasks.append(
            {
                **source,
                "id": f"{index:016x}",
                "alias": f"Synthetic task {index}",
                "completed_at": source["completed_at"] + shift,
                "history": history,
            }
        )
    return snapshot(*tasks, retention_days=366, since=NOW - 366 * DAY)


def test_a_year_of_synthetic_records_keeps_the_fixture_ratios():
    repeats = 5_000
    records = large_snapshot(repeats)

    started = time.perf_counter()
    report = build_report(records, {"days": 366, "rows": True, "limit": 100}, now=NOW)
    totals_seconds = time.perf_counter() - started
    started = time.perf_counter()
    review = build_report(records, {"days": 366, "queue": True, "offset": 14_900}, now=NOW, private=True)
    review_seconds = time.perf_counter() - started

    counts = ("eligible", "reviewed", "accepted", "needs_work", "discarded", "unreviewed", "attempts",
              "first_pass", "reworked", "reopened", "mature", "reopened_7d", "entries", "timed_entries",
              "timed_accepted", "minutes")  # fmt: skip
    assert {name: report["summary"][name] for name in counts} == {
        name: PROTOCOL_SUMMARY[name] * repeats for name in counts
    }
    for rate in ("coverage", "acceptance", "first_pass_rate", "rework_rate", "reopen_rate"):
        assert report["summary"][rate] == pytest.approx(PROTOCOL_SUMMARY[rate])
    assert (report["total"], len(report["rows"]), report["partial"]) == (50_000, 100, False)
    assert report["rows"][0]["id"] == f"{0:016x}"
    assert (review["total"], len(review["rows"])) == (15_000, 100)
    assert "Synthetic task" not in json.dumps(report)
    # Thirty seconds is far above a linear pass over 50,000 tasks, also on a
    # busy machine, and far below a quadratic one.
    assert totals_seconds < 30.0, totals_seconds
    assert review_seconds < 30.0, review_seconds
