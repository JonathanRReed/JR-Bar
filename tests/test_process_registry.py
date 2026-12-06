from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import replace
from itertools import count
from pathlib import Path

import pytest

from jrbar import process_registry as pr
from jrbar.hook_ingress import HookIngressRequest, register_shim_process


def _table(*rows):
    return {pid: pr.ProcessEntry(pid, ppid, started, command) for pid, ppid, started, command in rows}


@pytest.mark.parametrize("warm_miss", [False, True])
def test_a_missing_hook_parent_reads_the_process_table_once(tmp_path, monkeypatch, warm_miss):
    reads = []
    monkeypatch.setattr(pr.subprocess, "run", pr.list_processes.__defaults__[0])
    monkeypatch.setattr(pr.time, "monotonic", lambda: 10.0)
    old_table = _table((400, 1, 1.0, "other"))
    monkeypatch.setattr(pr, "_table_cache", (9.0, old_table) if warm_miss else None)
    monkeypatch.setattr(pr, "_list_processes_uncached", lambda runner: reads.append(runner) or old_table)

    pr.note_hook_payload(
        "claude", '{"session_id":"synthetic","hook_event_name":"SessionStart"}',
        state_dir=tmp_path, start_pid=401, start_pid_started=2.0,
    )

    assert len(reads) == 1
    assert pr.load_record("claude", "synthetic", state_dir=tmp_path) is None


@pytest.mark.parametrize("cold_failure", [False, True])
def test_hook_registration_recovers_from_a_stale_pid_or_a_failed_read(tmp_path, monkeypatch, cold_failure):
    pid = 401
    fresh = _table((pid, 1, 8.0, "claude"))
    warm = _table((pid, 1, 2.0, "other"))
    monkeypatch.setattr(pr.subprocess, "run", pr.list_processes.__defaults__[0])
    monkeypatch.setattr(pr.time, "monotonic", lambda: 10.0)
    monkeypatch.setattr(pr, "_table_cache", None if cold_failure else (9.0, warm))
    tables = iter(({}, fresh) if cold_failure else (fresh,))
    monkeypatch.setattr(pr, "_list_processes_uncached", lambda _: next(tables))
    pr.note_hook_payload(
        "claude", '{"session_id":"synthetic","hook_event_name":"SessionStart"}',
        state_dir=tmp_path, start_pid=pid, start_pid_started=8.0,
    )
    recorded = pr.load_record("claude", "synthetic", state_dir=tmp_path)
    assert recorded is not None and recorded.started_at_epoch == 8.0
    assert next(tables, None) is None


def test_claude_late_hooks_do_not_reopen_an_ended_session(tmp_path):
    key = ("claude", "resumed")
    first = pr.ProcessEntry(100, 1, 5.0, "claude")
    next_process = pr.ProcessEntry(101, 1, 200.0, "claude")
    ended = replace(pr.record_agent_process(*key, first, state_dir=tmp_path),
                    recorded_at_epoch=5.0, ended_at_epoch=100.0, end_reason="hook", end_delivered=True)
    pr.write_record(ended, state_dir=tmp_path)

    def note(event, **extra):
        pr.note_hook_payload(
            "claude", json.dumps({"session_id": "resumed", "hook_event_name": event, **extra}),
            state_dir=tmp_path, start_pid=101, table_loader=lambda: {101: next_process},
        )

    note("PostToolUse")
    note("SessionStart", source="compact")
    note("UserPromptSubmit", occurred_at_epoch=99.0)
    assert pr.load_record(*key, state_dir=tmp_path) == ended
    note("UserPromptSubmit", occurred_at_epoch=201.0)
    reopened = pr.load_record(*key, state_dir=tmp_path)
    assert reopened.pid == 101 and reopened.ended_at_epoch is None and not reopened.end_delivered
    note("UserPromptSubmit", occurred_at_epoch=201.0)
    assert pr.load_record(*key, state_dir=tmp_path) == reopened
    note("SessionEnd", occurred_at_epoch=100.0)
    assert pr.load_record(*key, state_dir=tmp_path) == reopened


def test_new_sessions_share_one_table_read_after_watch_registration(tmp_path):
    processes = _table((100, 1, 900.0, "claude"))
    observed = []

    def read():
        observed.append(("read", set(processes)))
        return dict(processes)

    def watch(identities):
        observed.append(("watch", set(identities)))

    ticks = count(1000)
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path, table_loader=read, claude_index_loader=dict,
        monotonic=lambda: next(ticks) / 100, watch_processes=watch,
    )
    sessions = [("claude", "old-session")]
    pr.record_agent_process(*sessions[0], processes[100], state_dir=tmp_path)
    assert sweeper.classify(sessions) == ([], frozenset(sessions))

    # All the new records were written after the sweeper's private read.
    for pid in range(200, 224):
        key = ("claude", f"session-{pid}")
        processes[pid] = pr.ProcessEntry(pid, 1, 1002.0, "claude")
        pr.record_agent_process(*key, processes[pid], state_dir=tmp_path)
        sessions.append(key)
    assert sweeper.classify(sessions) == ([], frozenset(sessions))
    assert sweeper.classify(sessions) == ([], frozenset(sessions))
    assert observed == [
        ("watch", {100}), ("read", {100}),
        ("watch", set(processes)), ("read", set(processes)),
    ]
    assert all(pr.load_record(*key, state_dir=tmp_path).ended_at_epoch is None for key in sessions)


@pytest.mark.parametrize("refuse_watch", [False, True])
def test_first_negative_read_follows_the_watch_attempt(tmp_path, refuse_watch):
    processes = _table((1, 0, 0.0, "launchd"), (110, 1, 90.0, "claude"))
    ticks = count(1000)
    order = []

    def read():
        order.append("read")
        return dict(processes)

    def watch(identities):
        if 110 in identities:
            order.append("watch refused" if refuse_watch else "watch found process gone")
        if not refuse_watch:
            processes.pop(110, None)

    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path, table_loader=read, claude_index_loader=dict,
        monotonic=lambda: next(ticks) / 100, watch_processes=watch,
    )
    old = ("claude", "old")
    new = ("claude", "new")
    pr.record_agent_process(*old, processes[1], state_dir=tmp_path)
    assert not sweeper.sweep([old])
    pr.record_agent_process(*new, processes[110], state_dir=tmp_path)
    if refuse_watch:
        processes.pop(110)
    dead = sweeper.sweep([old, new])
    assert [(d.record.session_id, d.reason) for d in dead] == [("new", "process_exited")]
    assert order == ["read", "watch refused" if refuse_watch else "watch found process gone", "read"]


def test_sweeper_cannot_end_a_replacement_record_for_a_reused_pid(tmp_path):
    old = pr.ProcessEntry(110, 1, 100.100, "claude", start_is_exact=True)
    replacement = replace(old, started_at_epoch=100.200)
    key = ("claude", "same-session")
    pr.record_agent_process(*key, old, state_dir=tmp_path)
    writes = []

    def read():
        if not writes:
            writes.append(pr.record_agent_process(*key, replacement, state_dir=tmp_path))
        return {110: replacement}

    ticks = count(1000)
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path, table_loader=read, claude_index_loader=dict,
        monotonic=lambda: next(ticks) / 100,
    )
    assert sweeper.classify([key]) == ([], frozenset())
    assert pr.load_record(*key, state_dir=tmp_path) == writes[0]
    assert sweeper.classify([key]) == ([], frozenset({key}))

    # A real reuse a fraction of a second later still proves the old,
    # exact process identity gone when the record has not been replaced.
    pr.record_agent_process(*key, old, state_dir=tmp_path)
    assert [d.reason for d in sweeper.sweep([key])] == ["pid_reused"]


def test_list_processes_parses_lstart_and_comm_with_spaces__and_2_more() -> None:
    # --- scenario: list_processes_parses_lstart_and_comm_with_spaces
    class Completed:
        returncode = 0
        stdout = (
            "  9170  9169 ??       Wed Sep  9 18:34:49 2026 /Users/x/Library/Application Support/Claude/claude.app/Contents/MacOS/claude\n"
            "  1234     1 ttys003  Wed Sep  9 18:00:00 2026 /opt/homebrew/bin/codex\n"
            "garbage line\n"
        )

    commands = []
    table = pr.list_processes(runner=lambda argv, *a, **k: commands.append(argv) or Completed())
    # One fork answers the terminal question too: the tty rides in the
    # same row, so nothing asks ``ps -p`` per session.
    assert commands == [["/bin/ps", "-axo", "pid=,ppid=,tty=,lstart=,comm="]]
    assert table[9170].basename == "claude"
    assert table[9170].ppid == 9169
    assert table[9170].started_at_epoch == time.mktime(time.strptime("Wed Sep  9 18:34:49 2026", "%a %b %d %H:%M:%S %Y"))
    assert table[9170].tty is None
    assert table[1234].basename == "codex"
    assert table[1234].tty == "/dev/ttys003"
    assert len(table) == 2

    # --- scenario: discover_agent_process_walks_past_shells_to_provider_binary
    table = _table(
        (500, 400, 10.0, "/usr/bin/python3"),
        (400, 300, 10.0, "/bin/sh"),
        (300, 200, 5.0, "/opt/homebrew/bin/codex"),
        (200, 1, 1.0, "/Applications/Ghostty.app/Contents/MacOS/ghostty"),
    )
    entry = pr.discover_agent_process("codex", start_pid=500, table=table)
    assert entry is not None and entry.pid == 300

    # --- scenario: discover_agent_process_falls_back_to_first_non_shell_ancestor
    table = _table(
        (500, 400, 10.0, "/bin/zsh"),
        (400, 300, 10.0, "/usr/local/bin/mystery-agent"),
        (300, 1, 5.0, "/Applications/Ghostty.app/Contents/MacOS/ghostty"),
    )
    entry = pr.discover_agent_process("hermes", start_pid=500, table=table)
    assert entry is not None and entry.pid == 400



def test_record_roundtrip_and_liveness__and_2_more(tmp_path: Path) -> None:
    # --- scenario: record_roundtrip_and_liveness
    entry = pr.ProcessEntry(300, 1, 5.0, "/opt/homebrew/bin/codex")
    record = pr.record_agent_process("codex", "thread-1", entry, cwd="/work", state_dir=tmp_path, now=100.0)
    loaded = pr.load_record("codex", "thread-1", state_dir=tmp_path)
    assert loaded == record
    assert loaded.cwd == "/work" and loaded.ended_at_epoch is None

    alive_table = _table((300, 1, 5.0, "/opt/homebrew/bin/codex"))
    assert pr.process_is_live(record, alive_table) == (True, "alive")
    assert pr.process_is_live(record, {}) == (False, "process_exited")
    reused = _table((300, 1, 5000.0, "/bin/ls"))
    assert pr.process_is_live(record, reused) == (False, "pid_reused")

    # --- scenario: note_hook_payload_registers_once_and_marks_session_end
    table = _table(
        (os.getppid(), 41, 10.0, "/bin/sh"),
        (41, 1, 3.0, "/opt/homebrew/bin/codex"),
    )
    calls = []

    def loader():
        calls.append(1)
        return table

    start = json.dumps({"hook_event_name": "SessionStart", "session_id": "s1", "cwd": "/w"})
    pr.note_hook_payload("codex", start, state_dir=tmp_path, table_loader=loader)
    record = pr.load_record("codex", "s1", state_dir=tmp_path)
    assert record is not None and record.pid == 41 and record.cwd == "/w"
    assert len(calls) == 1

    # Already registered: no process table read.
    pr.note_hook_payload("codex", json.dumps({"hook_event_name": "PreToolUse", "session_id": "s1"}), state_dir=tmp_path, table_loader=loader)
    assert len(calls) == 1

    pr.note_hook_payload("codex", json.dumps({"hook_event_name": "SessionEnd", "session_id": "s1"}), state_dir=tmp_path, table_loader=loader)
    ended = pr.load_record("codex", "s1", state_dir=tmp_path)
    assert ended.ended_at_epoch is not None and ended.end_reason == "hook"
    assert len(calls) == 1

    # --- scenario: a_real_session_end_upgrades_a_record_the_sweep_already_closed
    """`end_reason` is what the app reads to tell a provider's own end from
    the liveness sweep's synthetic one. A one-shot CLI exits the instant it
    finishes, so the sweep can close the record first -- a real `SessionEnd`
    arriving afterwards still has to win, or the run never earns Done."""

    table = _table(
        (os.getppid(), 41, 10.0, "/bin/sh"),
        (41, 1, 3.0, "/opt/homebrew/bin/codex"),
    )
    start = json.dumps({"hook_event_name": "SessionStart", "session_id": "s9", "cwd": "/w"})
    pr.note_hook_payload("codex", start, state_dir=tmp_path, table_loader=lambda: table)
    record = pr.load_record("codex", "s9", state_dir=tmp_path)
    swept = replace(record, ended_at_epoch=1000.0, end_reason="process_exited")
    pr.write_record(swept, state_dir=tmp_path)

    pr.note_hook_payload(
        "codex",
        json.dumps({"hook_event_name": "SessionEnd", "session_id": "s9"}),
        state_dir=tmp_path,
        table_loader=lambda: table,
    )
    ended = pr.load_record("codex", "s9", state_dir=tmp_path)
    assert ended.end_reason == "hook"
    # The end time it already had is the truthful one; only the reason moves.
    assert ended.ended_at_epoch == 1000.0



def test_note_hook_payload_ignores_garbage__and_2_more(tmp_path: Path) -> None:
    # --- scenario: note_hook_payload_ignores_garbage
    pr.note_hook_payload("codex", "not json", state_dir=tmp_path, table_loader=lambda: {})
    pr.note_hook_payload("codex", json.dumps({"hook_event_name": "SessionStart"}), state_dir=tmp_path, table_loader=lambda: {})
    assert not list(pr.registry_dir(tmp_path).glob("**/*.json"))

    # --- scenario: claude_session_index_reads_pid_files
    (tmp_path / "9170.json").write_text(json.dumps({"pid": 9170, "sessionId": "abc", "startedAt": 1788978889983, "entrypoint": "claude-desktop"}))
    (tmp_path / "bad.json").write_text("{")
    index = pr.claude_session_index(tmp_path)
    assert index["abc"].pid == 9170
    assert abs(index["abc"].started_at_epoch - 1788978889.983) < 0.01

    # --- scenario: sweeper_ends_dead_and_keeps_alive
    alive = pr.ProcessEntry(300, 1, 5.0, "/opt/homebrew/bin/codex")
    dead = pr.ProcessEntry(301, 1, 6.0, "/opt/homebrew/bin/codex")
    pr.record_agent_process("codex", "alive", alive, state_dir=tmp_path)
    pr.record_agent_process("codex", "dead", dead, state_dir=tmp_path)
    table = _table((300, 1, 5.0, "/opt/homebrew/bin/codex"))
    clock = [1000.0]
    sweeper = pr.ProcessSweeper(state_dir=tmp_path, table_loader=lambda: table, claude_index_loader=dict, clock=lambda: clock[0])

    result = sweeper.sweep([("codex", "alive"), ("codex", "dead"), ("codex", "unknown")])
    assert [d.record.session_id for d in result] == ["dead"]
    assert result[0].reason == "process_exited"
    assert pr.load_record("codex", "dead", state_dir=tmp_path).ended_at_epoch == 1000.0

    # A second sweep does not report the same death twice.
    clock[0] += 10
    assert sweeper.sweep([("codex", "dead")]) == []



def test_sweeper_re_reports_an_end_the_row_never_took__and_2_more(tmp_path: Path) -> None:
    # --- scenario: sweeper_re_reports_an_end_the_row_never_took
    """The record is marked ended before the synthetic event lands, so a
    lost write used to leave the session lit forever. A session still on
    the caller's live list past the grace window is proof the end never
    took -- say it again on a cooldown until the row actually goes away."""

    pr.record_agent_process(
        "codex", "gone", pr.ProcessEntry(301, 1, 6.0, "codex"), state_dir=tmp_path
    )
    table = _table((1, 0, 0.0, "/sbin/launchd"))
    clock = [1000.0]
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path,
        table_loader=lambda: table,
        claude_index_loader=dict,
        clock=lambda: clock[0],
    )

    assert [d.record.session_id for d in sweeper.sweep([("codex", "gone")])] == ["gone"]
    # Inside the grace window the recorded end is trusted to be in flight.
    clock[0] += pr.REEMIT_AFTER_SECONDS - 1
    assert sweeper.sweep([("codex", "gone")]) == []
    # Past it, still claimed live: the end is reported again.
    clock[0] += 2.0
    again = sweeper.sweep([("codex", "gone")])
    assert [d.record.session_id for d in again] == ["gone"]
    assert again[0].reason == "process_exited"
    # A re-report does not open the floodgates: one per cooldown, and each
    # repeat that changed nothing waits twice as long as the last.
    assert sweeper.sweep([("codex", "gone")]) == []
    clock[0] += pr.REEMIT_AFTER_SECONDS + 1
    assert sweeper.sweep([("codex", "gone")]) == []
    clock[0] += pr.REEMIT_AFTER_SECONDS
    assert [d.record.session_id for d in sweeper.sweep([("codex", "gone")])] == ["gone"]
    # A row something else keeps live is re-ended ever more rarely, never
    # faster than the ceiling once it is reached, and never given up on.
    reports = 0
    for _ in range(4 * 60):  # four hours, one sweep a minute
        clock[0] += 60.0
        reports += len(sweeper.sweep([("codex", "gone")]))
    assert 14 <= reports <= 20
    # And once the caller stops listing it -- the row really did end --
    # the death is not reported again.
    assert sweeper.sweep([]) == []

    # --- scenario: classify_names_the_living_as_well_as_the_dead
    """The sweep answers both halves of one question, and the live half is
    the only evidence strong enough to outvote the silence timer. It is
    affirmative only: a session the registry never recorded, or one whose
    pid was recycled, is absent from it rather than presumed alive."""

    alive = pr.ProcessEntry(300, 1, 5.0, "/opt/homebrew/bin/codex")
    dead = pr.ProcessEntry(301, 1, 6.0, "/opt/homebrew/bin/codex")
    reused = pr.ProcessEntry(302, 1, 7.0, "/opt/homebrew/bin/codex")
    pr.record_agent_process("codex", "alive", alive, state_dir=tmp_path)
    pr.record_agent_process("codex", "dead", dead, state_dir=tmp_path)
    pr.record_agent_process("codex", "reused", reused, state_dir=tmp_path)
    table = _table(
        (300, 1, 5.0, "/opt/homebrew/bin/codex"),
        # Same pid, started a minute later: somebody else's process now.
        (302, 1, 67.0, "/bin/zsh"),
    )
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path, table_loader=lambda: table, claude_index_loader=dict, clock=lambda: 1000.0
    )
    gone, live = sweeper.classify(
        [("codex", "alive"), ("codex", "dead"), ("codex", "reused"), ("codex", "unknown")]
    )
    assert live == frozenset({("codex", "alive")})
    assert sorted(d.record.session_id for d in gone) == ["dead", "reused"]

    # --- scenario: classify_vouches_for_nothing_without_a_process_table
    """No table is no evidence in either direction."""

    pr.record_agent_process("codex", "s", pr.ProcessEntry(9, 1, 1.0, "codex"), state_dir=tmp_path)
    sweeper = pr.ProcessSweeper(state_dir=tmp_path, table_loader=dict, claude_index_loader=dict)
    assert sweeper.classify([("codex", "s")]) == ([], frozenset())



def test_sweeper_uses_claude_index_for_unregistered_sessions__and_2_more(tmp_path: Path) -> None:
    # --- scenario: sweeper_uses_claude_index_for_unregistered_sessions
    index = {"claude-sess": pr.ProcessEntry(777, 0, 5.0, "claude")}
    sweeper = pr.ProcessSweeper(state_dir=tmp_path, table_loader=lambda: _table((1, 0, 0.0, "/sbin/launchd")), claude_index_loader=lambda: index, clock=lambda: 50.0)
    result = sweeper.sweep([("claude", "claude-sess")])
    assert len(result) == 1 and result[0].record.pid == 777

    # --- scenario: sweeper_declares_nothing_dead_without_a_process_table
    pr.record_agent_process("codex", "s", pr.ProcessEntry(9, 1, 1.0, "codex"), state_dir=tmp_path)
    sweeper = pr.ProcessSweeper(state_dir=tmp_path, table_loader=dict, claude_index_loader=dict)
    assert sweeper.sweep([("codex", "s")]) == []

    # --- scenario: shared_host_provider_never_registers_or_vouches
    """Devin's hook fires inside one long-lived host that multiplexes
    sessions; its pid outlives every session on it. Registering it made
    dead sessions vouch themselves alive -- the silence clock is the only
    honest evidence these providers have."""

    host = pr.ProcessEntry(700, 1, 10.0, "devin")
    table = _table((700, 1, 10.0, "devin"), (701, 0, 9.0, "zsh"))
    pr.note_hook_payload(
        "devin",
        json.dumps(
            {
                "hook_event_name": "SessionStart",
                "session_id": "sess-1",
                "cwd": "/tmp/work",
            }
        ),
        state_dir=tmp_path,
        table_loader=lambda: table,
        start_pid=701,
        start_pid_started=9.0,
    )
    assert pr.load_record("devin", "sess-1", state_dir=tmp_path) is None

    # A record written by an older build must not keep vouching either:
    # not live evidence, and not a fabricated death.
    pr.record_agent_process("devin", "sess-2", host, state_dir=tmp_path)
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path,
        table_loader=lambda: table,
        claude_index_loader=dict,
        clock=lambda: 1000.0,
    )
    dead, live = sweeper.classify([("devin", "sess-2")])
    assert dead == [] and live == frozenset()



def test_prune_registry_removes_old_records(tmp_path: Path):
    record = pr.record_agent_process("codex", "old", pr.ProcessEntry(9, 1, 1.0, "codex"), state_dir=tmp_path)
    path = pr.record_path("codex", "old", tmp_path)
    old = time.time() - 30 * 86400
    os.utime(path, (old, old))
    assert pr.prune_registry(state_dir=tmp_path) == 1
    assert pr.load_record(record.provider, record.session_id, state_dir=tmp_path) is None


def test_the_table_worker_reads_off_the_callers_thread_once_at_a_time__and_2_more() -> None:
    # --- scenario: the_table_worker_reads_off_the_callers_thread_once_at_a_time
    """The daemon's run loop never waits on ``ps``: it asks the worker,
    and a second ask while a read is pending (or right after one) is
    dropped rather than queueing another fork."""
    clock = [100.0]
    started: list = []
    reads: list = []
    refreshed: list = []
    worker = pr.ProcessTableRefresher(
        loader=lambda: reads.append(clock[0]) or {1: pr.ProcessEntry(1, 0, 0.0, "launchd")},
        start=started.append,
        clock=lambda: clock[0],
        retry_seconds=2.0,
        failure_backoff_seconds=10.0,
        on_refreshed=lambda: refreshed.append(clock[0]),
    )
    assert worker.request() is True
    assert reads == [] and worker.running
    assert worker.request() is False, "a read is already pending"
    started.pop()()
    assert reads == [100.0] and refreshed == [100.0] and not worker.running
    clock[0] = 101.0
    assert worker.request() is False, "inside the retry window"
    clock[0] = 102.5
    assert worker.request() is True
    started.pop()()
    assert reads == [100.0, 102.5]

    # --- scenario: a_failed_read_backs_off_longer_and_tells_nobody
    clock = [0.0]
    started = []
    refreshed = []
    worker = pr.ProcessTableRefresher(
        loader=dict,
        start=started.append,
        clock=lambda: clock[0],
        retry_seconds=2.0,
        failure_backoff_seconds=10.0,
        on_refreshed=lambda: refreshed.append(True),
    )
    assert worker.request() is True
    started.pop()()
    assert refreshed == []
    clock[0] = 5.0
    assert worker.request() is False
    clock[0] = 10.5
    assert worker.request() is True

    # --- scenario: cached_process_table_never_forks
    original_cache, original_read = pr._table_cache, pr._list_processes_uncached

    def forbidden(runner):
        raise AssertionError("cached_process_table forked ps")

    try:
        pr._list_processes_uncached = forbidden
        pr._table_cache = None
        assert pr.cached_process_table() is None
        table = {7: pr.ProcessEntry(7, 1, 3.0, "codex", "/dev/ttys001")}
        # Old or not, the last table is what the run loop gets.
        pr._table_cache = (-1e9, table)
        assert pr.cached_process_table() == (-1e9, table)
    finally:
        pr._table_cache, pr._list_processes_uncached = original_cache, original_read


def _orphaned(payload: dict) -> HookIngressRequest:
    return HookIngressRequest("codex", "/tmp/state/codex.jsonl", json.dumps(payload))


def test_an_orphaned_session_end_still_upgrades_the_end_reason(
    tmp_path: Path, monkeypatch
) -> None:
    """A hook the agent outlived reaches the daemon with no ppid, so it
    registers no process. Its SessionEnd is still the provider saying the
    session ended: without the upgrade the sweep closes the record as
    process_exited and the row shows grey instead of Done."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    state = tmp_path / "jrbar"
    entry = pr.ProcessEntry(300, 1, 5.0, "/opt/homebrew/bin/codex")
    record = pr.record_agent_process("codex", "s1", entry, cwd="/work", state_dir=state, now=100.0)
    pr.write_record(replace(record, ended_at_epoch=1000.0, end_reason="process_exited"), state_dir=state)

    register_shim_process(_orphaned({"hook_event_name": "SessionEnd", "session_id": "s1"}))

    ended = pr.load_record("codex", "s1", state_dir=state)
    assert ended.end_reason == "hook"
    assert ended.ended_at_epoch == 1000.0, "the end time it already had is the truthful one"

    # Idempotent: a second one changes nothing.
    register_shim_process(_orphaned({"hook_event_name": "SessionEnd", "session_id": "s1"}))
    assert pr.load_record("codex", "s1", state_dir=state) == ended


def test_an_orphaned_frame_that_is_not_a_session_end_registers_nothing(
    tmp_path: Path, monkeypatch
) -> None:
    from jrbar import process_registry
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    noted: list[tuple] = []
    monkeypatch.setattr(process_registry, "note_hook_payload", lambda *a, **k: noted.append((a, k)))

    # A walk with no start pid would begin at the daemon's own parent and
    # pin the wrong process, so no other event may reach the registry.
    register_shim_process(_orphaned({"hook_event_name": "SessionStart", "session_id": "s2"}))
    register_shim_process(_orphaned({"hook_event_name": "Stop", "session_id": "s2"}))
    # The token as data is not the event.
    register_shim_process(
        _orphaned({"hook_event_name": "UserPromptSubmit", "session_id": "s2", "note": "SessionEnd"})
    )
    assert noted == []

    # Only the event itself goes through, with no start pid.
    request = _orphaned({"hook_event_name": "SessionEnd", "session_id": "s2"})
    register_shim_process(replace(request, queued_at_epoch=120.0))
    assert len(noted) == 1
    (args, kwargs) = noted[0]
    assert args[0] == "codex" and '"SessionEnd"' in args[1]
    assert kwargs == {"queued_at_epoch": 120.0}
    assert not list(pr.registry_dir(tmp_path / "jrbar").glob("**/*.json"))


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin libproc launch identity")
def test_versioned_symlink_agent_outlives_its_node_child(tmp_path):
    import signal
    import subprocess

    from jrbar.process_table import read_process_table

    source = tmp_path / "fixture.c"
    source.write_text("""
#include <unistd.h>
#include <stdio.h>
#include <signal.h>
#include <sys/wait.h>
int main(int argc, char **argv) {
    if (argc > 1) {
        int child = fork();
        if (child == 0) { execl(argv[1], argv[1], NULL); _exit(1); }
        printf("%d\\n", child); fflush(stdout);
        getchar(); kill(child, SIGTERM); waitpid(child, NULL, 0);
        printf("exited\\n"); fflush(stdout);
    } else { printf("ready\\n"); fflush(stdout); }
    pause(); return 0;
}
""")
    for name in ("1.0.0", "node"):
        subprocess.run(["/usr/bin/cc", str(source), "-o", str(tmp_path / name)],
                       check=True, capture_output=True, timeout=30)
    launcher = tmp_path / "claude"
    launcher.symlink_to(tmp_path / "1.0.0")
    parent = subprocess.Popen([str(launcher), str(tmp_path / "node")],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                              env={**os.environ, "JRBAR_SYNTHETIC_PADDING": "x" * 20_000})
    child = None
    try:
        lines = [parent.stdout.readline().strip(), parent.stdout.readline().strip()]
        child = int(next(line for line in lines if line != "ready"))
        native = read_process_table()
        assert native[parent.pid].basename == "claude"
        assert Path(native[parent.pid].executable).name == "1.0.0"
        legacy = pr._list_processes_uncached(lambda *args, **kwargs: subprocess.run(*args, **kwargs))
        records = []
        for reader, table in (("libproc", native), ("ps", legacy)):
            assert table[parent.pid].basename == "claude"
            assert table[child].basename == "node"
            entry = pr.discover_agent_process("claude", start_pid=child, table=table)
            assert entry.pid == parent.pid
            records.append(pr.record_agent_process("claude", f"synthetic-{reader}", entry, state_dir=tmp_path))
        parent.stdin.write("\n")
        parent.stdin.flush()
        assert parent.stdout.readline().strip() == "exited"
        assert parent.poll() is None
        remaining = read_process_table()
        assert all(pr.process_is_live(record, remaining) == (True, "alive") for record in records)
    finally:
        if child is not None:
            try:
                os.kill(child, signal.SIGTERM)
            except ProcessLookupError:
                pass
        parent.terminate()
        parent.wait(timeout=3)
