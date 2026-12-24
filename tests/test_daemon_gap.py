"""The daemon was not running: say so once, recover the turns that finished, alert nobody."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from jrbar.activity_ledger import MAX_ACTIVITY_ENTRIES, ActivityEntry, ActivityKind, ActivityLedger
from jrbar.daemon_gap import ALIVE_NAME, MAX_RECOVERED_TURNS, DaemonGap, history_entries
from jrbar.hook_pending import drain_pending_hooks
from tests.test_core_runtime import headless  # noqa: F401  (the headless daemon fixture)

LEFT = 1_796_600_000.0
MINUTE = 60.0
HOUR = 60 * MINUTE


def spool(root: Path, rows, *, name: str = "claude.pending.jsonl", provider: str = "claude") -> None:
    root.mkdir(exist_ok=True)
    with (root / name).open("a") as stream:
        for at, event, session, *extra in rows:
            payload = {"hook_event_name": event, "session_id": session, "cwd": "/tmp-example/orchard", **dict(*extra)}
            stream.write(json.dumps({
                "provider": provider, "ppid": 1, "ppid_start": -1, "queued_at_ms": int(at * 1000),
                "payload": json.dumps(payload),
            }) + "\n")


def alive(root: Path, at: float) -> None:
    root.mkdir(exist_ok=True)
    (root / ALIVE_NAME).touch()
    os.utime(root / ALIVE_NAME, (at, at))


def settle(watch: DaemonGap):
    """Read on the real thread, record inline, and hand back what was found."""
    done, seen = threading.Event(), []

    def on_main(call):
        call()
        done.set()

    watch.start(on_main, lambda found: seen.append(found) is None)
    assert done.wait(10)
    return seen[0] if seen else None


def test_a_gap_with_working_agents_is_one_history_line(tmp_path):
    alive(tmp_path, LEFT)
    spool(tmp_path, [
        (LEFT + 5 * MINUTE, "UserPromptSubmit", "a"), (LEFT + 9 * MINUTE, "Stop", "a"),
        (LEFT + 12 * MINUTE, "Stop", "a"), (LEFT + 20 * MINUTE, "Stop", "b"),
        (LEFT + 110 * MINUTE, "Stop", "c"),
    ])
    back = LEFT + 112 * MINUTE
    watch = DaemonGap(tmp_path, now=back)
    found = settle(watch)

    assert [(turn.agent_id, turn.at) for turn in found.turns] == [
        ("claude:session:a", LEFT + 9 * MINUTE), ("claude:session:a", LEFT + 12 * MINUTE),
        ("claude:session:b", LEFT + 20 * MINUTE),
    ], "the drain itself replays the turn that ended two minutes ago"
    assert found.turns[0].label == "Claude session in orchard"
    (row,) = watch.history_rows(since=None, last_seen=LEFT)
    assert row == {
        "at": back, "kind": "not_running", "provider": None, "session": None, "label": "JR-Bar was not running",
        "detail": None, "duration": 112 * MINUTE, "finished": 3, "unseen": True,
    }
    # The next start keeps the line and adds no second one.
    again = DaemonGap(tmp_path, now=back + HOUR)
    assert len(again.history_rows(since=None, last_seen=0)) == 1
    assert again.history_rows(since=back + 1, last_seen=0) == []


@pytest.mark.parametrize("case", ["update", "nobody_working", "work_began_just_now", "first_run", "clock_stepped_back"])
def test_nothing_is_said(tmp_path, case):
    back = LEFT + (100.0 if case == "update" else 5 * HOUR)
    if case != "first_run":
        alive(tmp_path, back + HOUR if case == "clock_stepped_back" else LEFT)
    if case != "nobody_working":
        at = back - 20 if case in {"update", "work_began_just_now"} else LEFT + HOUR
        spool(tmp_path, [(at, "UserPromptSubmit", "a"), (at + 1, "PreToolUse", "a")])
    watch = DaemonGap(tmp_path, now=back)
    assert watch.find().gap is None
    assert settle(DaemonGap(tmp_path, now=back)) is None
    assert not (tmp_path / "daemon-gaps.json").exists()


def test_agents_that_worked_and_did_not_finish_are_counted_as_none(tmp_path):
    alive(tmp_path, LEFT)
    spool(tmp_path, [(LEFT + HOUR, "UserPromptSubmit", "a"), (LEFT + HOUR + 5, "PreToolUse", "a")])
    gap = DaemonGap(tmp_path, now=LEFT + 2 * HOUR).find().gap
    assert (gap.start, gap.end, gap.finished) == (LEFT, LEFT + 2 * HOUR, 0)


def test_the_overflow_file_is_recovered_once(tmp_path):
    alive(tmp_path, LEFT)
    spool(tmp_path, [(LEFT + MINUTE * n, "Stop", f"s{n}") for n in range(1, 4)], name="claude.overflow.jsonl")
    spool(tmp_path, [(LEFT + MINUTE * 9, "stop", "x")], name="cursor.overflow.jsonl", provider="cursor")
    back = LEFT + 20 * MINUTE  # Too recent for the drain to call old, and still nobody else reads this file.
    found = settle(DaemonGap(tmp_path, now=back))
    assert [turn.agent_id for turn in found.turns if turn.provider == "claude"] == [
        f"claude:session:s{n}" for n in range(1, 4)]
    alive(tmp_path, back)
    assert DaemonGap(tmp_path, now=back + HOUR).find().turns == ()


def test_only_a_main_session_that_really_finished_counts(tmp_path):
    alive(tmp_path, LEFT)
    at = LEFT + MINUTE
    spool(tmp_path, [
        (at, "SubagentStop", "a", {"agent_id": "w1"}),
        (at + 1, "Stop", "b", {"background_tasks": [{"id": "t1", "type": "shell", "status": "running"}]}),
        (at + 2, "StopFailure", "c", {"error": "authentication_error"}),
        (at + 3, "SessionEnd", "d"),
        (at + 4, "UserPromptSubmit", "e", {"prompt": 'say "Stop"'}),
        (at + 5, "Stop", "f"),
    ])
    with (tmp_path / "claude.pending.jsonl").open("a") as stream:
        stream.write(f'{{"provider":"claude","queued_at_ms":{at * 1000:.0f},"payload":"{{\\"Stop\\" cut\n')
    found = DaemonGap(tmp_path, now=LEFT + 2 * HOUR).find()
    assert [turn.agent_id for turn in found.turns] == ["claude:session:f"]
    assert found.gap.finished == 1


def test_the_drain_cannot_take_the_files_away_first(tmp_path):
    alive(tmp_path, LEFT)
    spool(tmp_path, [(LEFT + MINUTE, "Stop", "a")])
    watch = DaemonGap(tmp_path, now=LEFT + 2 * HOUR)
    assert drain_pending_hooks(lambda _request: None, state_dir=tmp_path) == 1
    assert not (tmp_path / "claude.pending.jsonl").exists()
    assert len(watch.find().turns) == 1


def test_a_long_gap_leaves_half_of_history_alone(tmp_path):
    alive(tmp_path, LEFT)
    spool(tmp_path, [(LEFT + n, "Stop", f"s{n}") for n in range(1, 2 * MAX_RECOVERED_TURNS)])
    found = DaemonGap(tmp_path, now=LEFT + 2 * HOUR).find()
    assert len(found.turns) == MAX_RECOVERED_TURNS <= MAX_ACTIVITY_ENTRIES // 2
    assert found.turns[-1].at == LEFT + 2 * MAX_RECOVERED_TURNS - 1
    assert found.gap.finished == 2 * MAX_RECOVERED_TURNS - 1


def test_a_turn_history_already_has_is_not_added_twice(tmp_path):
    alive(tmp_path, LEFT)
    spool(tmp_path, [(LEFT + MINUTE, "Stop", "a"), (LEFT + 3 * MINUTE, "Stop", "a")])
    turns = DaemonGap(tmp_path, now=LEFT + 2 * HOUR).find().turns
    known = ActivityEntry(ActivityKind.COMPLETED, LEFT + MINUTE + 0.4, "Orchard", "claude", "claude:session:a")
    assert [entry.occurred_at_epoch for entry in history_entries(turns, ActivityLedger((known,)))] == [LEFT + 3 * MINUTE]


def test_the_alive_stamp_is_one_touch_a_minute(tmp_path, monkeypatch):
    touches = []
    real = os.utime
    monkeypatch.setattr(os, "utime", lambda path, times, **kw: touches.append(times[0]) or real(path, times, **kw))
    watch = DaemonGap(tmp_path, now=LEFT)
    for second in range(0, 121, 15):
        watch.touch(LEFT + second)
    assert [at - LEFT for at in touches if at] and (tmp_path / ALIVE_NAME).stat().st_mtime == LEFT + 120
    assert sorted(set(touches)) == [LEFT, LEFT + 60, LEFT + 120]
    watch.stop(LEFT + 130)
    assert (tmp_path / ALIVE_NAME).stat().st_mtime == LEFT + 130
    assert (tmp_path / ALIVE_NAME).stat().st_size == 0


def test_the_daemon_writes_history_and_alerts_nobody(headless, tmp_path, monkeypatch):  # noqa: F811
    from unittest.mock import MagicMock

    from jrbar import core_runtime

    class Inline:
        def __init__(self, target=None, **_kwargs):
            self.target = target

        def start(self):
            self.target()

    state = tmp_path / "state"
    alive(state, LEFT)
    spool(state, [(LEFT + MINUTE, "Stop", "a"), (LEFT + 2 * MINUTE, "Stop", "b")])
    controller = headless
    alerts = {name: MagicMock(name=name) for name in ("post_webhook", "post_phone_alert", "post_completion_notification")}
    for name, alert in alerts.items():
        setattr(controller, name, alert)
    controller.webhook_event_enabled = lambda _key: True
    published = []
    monkeypatch.setattr(core_runtime.time, "time", lambda: LEFT + 2 * HOUR)
    controller.applicationDidFinishLaunching_(None)
    controller._core_publish_event = lambda kind, **_fields: published.append(kind)
    controller._core_on_main_later = lambda call: call()
    monkeypatch.setattr(core_runtime.threading, "Thread", Inline)
    controller._core_gap.start(controller._core_on_main_later, controller._core_record_gap)

    rows = controller._core_dispatch("list_history", {})["rows"]
    assert [(row["kind"], row["at"] - LEFT, row["session"]) for row in rows] == [
        ("not_running", 2 * HOUR, None),
        ("completed", 2 * MINUTE, "claude:session:b"), ("completed", MINUTE, "claude:session:a"),
    ]
    assert rows[0]["finished"] == 2 and all(row["unseen"] for row in rows)
    assert published == []
    for alert in alerts.values():
        alert.assert_not_called()
