from __future__ import annotations

import os
import sys
import threading

import pytest

from jrbar.file_tree_watch import FileTreeWatch
from jrbar.history_warm_schedule import HistoryWarmSchedule


class Watch:
    def __init__(self, paths, callback):
        self.paths = paths
        self.callback = callback
        self.closed = False

    def close(self):
        self.closed = True


class AncestorWatch:
    def __init__(self, paths, *, clock):
        self.paths = paths
        self.closed = False

    def changed(self, *, now):
        return True

    def close(self):
        self.closed = True


class Clocked:
    """A schedule over real folders, a hand-cranked clock and a fake watcher."""

    def __init__(self, tmp_path, *providers):
        self.now, self.watches, self.accept, self.settled = 0.0, [], True, set()
        self.roots = {}
        for provider in providers:
            self.add(tmp_path / provider)
        self.schedule = HistoryWarmSchedule(clock=lambda: self.now, watch_factory=self._watch)

    def add(self, root):
        root.mkdir()
        self.roots[root.name] = (root.resolve(),)

    def _watch(self, paths, callback):
        self.watches.append(Watch(paths, callback))
        return self.watches[-1]

    def tick(self, now):
        """The scans this tick started, each finished before the next tick."""
        self.now, started = now, []

        def warm(providers, *, force):
            assert force
            if not self.accept:
                return frozenset()
            started.extend(providers)
            return frozenset(providers)

        self.quiet = self.schedule.tick(self.roots, warm=warm, settled=frozenset(self.settled))
        self.settled.update(started)
        return started

    def write(self, provider):
        self.watches[-1].callback((self.roots[provider][0] / "busy.jsonl",))


def test_a_busy_agent_is_indexed_every_fifteen_minutes_and_an_idle_one_is_not(tmp_path):
    clocked = Clocked(tmp_path, "claude", "codex")
    assert clocked.tick(0) == ["claude", "codex"]
    for minute in range(1, 15):
        clocked.write("claude")
        assert clocked.tick(minute * 60) == []
        assert clocked.quiet == ("codex",)
    assert clocked.tick(900) == ["claude"]
    clocked.tick(960)
    assert clocked.quiet == ("claude", "codex")


def test_unchanged_transcripts_start_no_scan_until_the_rare_recheck(tmp_path):
    clocked = Clocked(tmp_path, "claude", "codex")
    clocked.tick(0)
    for minute in range(1, 360):
        assert clocked.tick(minute * 60) == []
        assert clocked.quiet == ("claude", "codex")
    assert clocked.tick(6 * 3600) == ["claude", "codex"]
    assert clocked.watches[0].closed
    clocked.schedule.close()
    assert clocked.watches[-1].closed


def test_the_first_change_after_a_quiet_spell_does_not_wait(tmp_path):
    clocked = Clocked(tmp_path, "claude")
    clocked.tick(0)
    clocked.tick(3600)
    clocked.write("claude")
    assert clocked.tick(3660) == ["claude"]


def test_a_failed_scan_is_tried_again_and_never_called_current(tmp_path):
    clocked = Clocked(tmp_path, "claude")
    clocked.tick(0)
    clocked.settled.clear()
    assert clocked.tick(60) == []
    assert clocked.quiet == ()
    assert clocked.tick(900) == ["claude"]


def test_a_scan_that_could_not_start_is_offered_again_on_the_next_tick(tmp_path):
    clocked = Clocked(tmp_path, "claude")
    clocked.tick(0)
    clocked.write("claude")
    clocked.accept = False
    assert clocked.tick(900) == []
    clocked.accept = True
    assert clocked.tick(960) == ["claude"]


def test_a_new_provider_does_not_wait_for_the_next_pass(tmp_path):
    clocked = Clocked(tmp_path, "claude")
    clocked.tick(0)
    clocked.add(tmp_path / "codex")
    assert clocked.tick(60) == ["codex"]


def test_lost_events_rearm_the_watch_and_scan_again(tmp_path):
    clocked = Clocked(tmp_path, "claude")
    clocked.tick(0)
    clocked.watches[-1].callback(None)
    clocked.tick(60)
    assert clocked.watches[0].closed
    assert clocked.quiet == ()
    assert clocked.tick(900) == ["claude"]


def test_missing_transcript_root_does_not_watch_or_scan_other_children(tmp_path):
    parent = tmp_path / "home"
    parent.mkdir()
    sessions = parent / "codex" / "sessions"
    roots = {"codex": (sessions,)}
    recursive, ancestors, warmed = [], [], []

    def watch(paths, callback):
        instance = Watch(paths, callback)
        recursive.append(instance)
        return instance

    def ancestor(paths, *, clock):
        instance = AncestorWatch(paths, clock=clock)
        ancestors.append(instance)
        return instance

    def warm(providers, *, force):
        warmed.append(providers)
        return providers

    now = [0.0]
    schedule = HistoryWarmSchedule(clock=lambda: now[0], watch_factory=watch, ancestor_factory=ancestor)
    try:
        schedule.tick(roots, warm=warm)
        assert recursive == []
        assert ancestors[0].paths == (sessions.resolve(),)
        (parent / "unrelated").mkdir()
        schedule.tick(roots, warm=warm)
        assert warmed == [("codex",)]
        sessions.mkdir(parents=True)
        now[0] = 900
        schedule.tick(roots, warm=warm)
        assert ancestors[0].closed
        assert recursive[0].paths == [sessions.resolve()]
        assert warmed == [("codex",), ("codex",)]
    finally:
        schedule.close()


def test_codex_config_update_warms_its_provider_without_recursive_parent_watch(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('model = "fixture"\n')
    calls = []
    now = [0.0]
    schedule = HistoryWarmSchedule(
        clock=lambda: now[0],
        watch_factory=lambda *_: pytest.fail("config widened into the whole parent directory"),
        ancestor_factory=AncestorWatch,
    )
    try:
        def warm(providers, *, force):
            calls.extend(providers)
            return providers

        roots = {"codex": (config,)}
        schedule.tick(roots, warm=warm)
        config.write_text('model = "longer-fixture"\n')
        now[0] = 900
        schedule.tick(roots, warm=warm)
        assert calls == ["codex", "codex"]
    finally:
        schedule.close()


def test_close_does_not_wait_for_a_slow_extra_home_or_reopen_its_watch(tmp_path, monkeypatch):
    from jrbar import history_warm_schedule

    entered, release, closed = threading.Event(), threading.Event(), threading.Event()
    watches = []

    def slow_stat(_):
        entered.set()
        assert release.wait(2)
        return True

    monkeypatch.setattr(history_warm_schedule, "_leaf_stamp", slow_stat)
    schedule = HistoryWarmSchedule(watch_factory=lambda *args: watches.append(args))

    def update():
        schedule.tick({"codex": (tmp_path,)}, warm=lambda *_, **__: None)

    def close():
        schedule.close()
        closed.set()

    runner = threading.Thread(target=update)
    closer = threading.Thread(target=close)
    runner.start()
    try:
        assert entered.wait(2)
        closer.start()
        assert closed.wait(1)
    finally:
        release.set()
        runner.join(2)
        if closer.ident is not None:
            closer.join(2)
    assert not runner.is_alive()
    assert watches == []


@pytest.mark.skipif(sys.platform != "darwin", reason="FSEvents is a macOS service")
def test_native_watch_delivers_an_append_to_an_existing_file(tmp_path):
    root = tmp_path.resolve()
    old = root / "old.jsonl"
    old.write_text("seed\n")
    os.utime(old, (1_000_000, 1_000_000))
    changed = threading.Event()
    seen = []

    def receive(paths):
        seen.extend(paths or ())
        if old in seen:
            changed.set()

    watch = FileTreeWatch([root], receive)
    try:
        with old.open("a") as stream:
            stream.write("append\n")
        assert changed.wait(10), seen
    finally:
        watch.close()
