"""One sentence's worth of totals and one table by project."""

from __future__ import annotations

from jrbar.outcome_report import QUEUE_DAYS, build_report, waiting

DAY = 86_400.0
NOW = 1_800_000_000.0


def row(name, days_ago, state="unreviewed"):
    return {"id": name, "session": name, "provider": "codex", "state": state, "turns": 2, "latest_at": NOW - days_ago * DAY}


def record(*sessions, since=NOW - 400 * DAY, retention_days=365):
    return {"enabled": True, "retention_days": retention_days, "since": since, "sessions": list(sessions)}


def test_sessions_are_counted_by_project_with_the_unknown_one_last():
    sessions = [
        row("a", 0, "kept"), row("b", 1, "not_kept"), row("c", 2, "skipped"), row("d", 3), row("e", 8, "kept"),
        row("f", 4, "kept"), row("g", 5, "kept"), row("h", 6),
    ]
    projects = {"a": "zebra", "b": "zebra", "c": "apple", "d": "mango"}
    report = build_report(record(*sessions), projects, days=7, now=NOW, rows=True)
    assert (report["sessions"], report["kept"], report["not_kept"], report["skipped"], report["unreviewed"]) == (
        7, 3, 1, 1, 2)
    assert [(line["project"], line["sessions"]) for line in report["projects"]] == [
        ("zebra", 2), ("apple", 1), ("mango", 1), (None, 3)]
    for state in ("sessions", "kept", "not_kept", "skipped", "unreviewed"):
        assert sum(line[state] for line in report["projects"]) == report[state]
    assert [line["id"] for line in report["rows"]] == ["a", "b", "c", "d", "f", "g", "h"]
    assert build_report(record(*sessions), projects, days=7, now=NOW)["rows"] == []


def test_a_report_says_from_when_it_is_complete():
    def complete_from(days, **fields):
        return build_report(record(**fields), {}, days=days, now=NOW)["complete_from"]

    assert complete_from(30) is None
    assert complete_from(30, since=NOW - 3 * DAY) == NOW - 3 * DAY
    assert complete_from(30, retention_days=7) == NOW - 7 * DAY
    assert complete_from(7, retention_days=7) is None
    assert complete_from(7, since=None) is None


def test_only_an_unanswered_session_from_the_last_week_waits():
    assert waiting(row("a", QUEUE_DAYS - 0.01), NOW)
    assert not waiting(row("a", QUEUE_DAYS), NOW)
    assert not waiting(row("a", 0, "skipped"), NOW)
