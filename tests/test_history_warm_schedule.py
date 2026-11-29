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


def test_unchanged_minute_launches_no_scans_and_only_the_dirty_provider_warms(tmp_path):
    now = [0.0]
    scans = []
    watches = []
    codex = tmp_path / "codex"
    extra = tmp_path / "extra"
    claude = tmp_path / "claude"
    for directory in (codex, extra, claude):
        directory.mkdir()
    roots = {"claude": (claude,), "codex": (codex, extra)}

    def watch(paths, callback):
        instance = Watch(paths, callback)
        watches.append(instance)
        return instance

    def warm(providers, *, force):
        assert force
        scans.append(providers)
        return frozenset(providers)

    schedule = HistoryWarmSchedule(clock=lambda: now[0], watch_factory=watch)
    schedule.tick(roots, hour="current hour", warm=warm)
    assert scans == [("claude", "codex")]
    now[0] = 60
    schedule.tick(roots, hour="current hour", warm=warm)
    assert len(scans) == 1

    watches[-1].callback((extra.resolve() / "older transcript.jsonl",))
    now[0] = 120
    schedule.tick(roots, hour="current hour", warm=warm)
    assert scans[-1] == ("codex",)

    # A rename in a watched directory counts as a changed provider.
    watches[-1].callback((claude.resolve() / "rotated.jsonl", claude.resolve()))
    now[0] = 180
    schedule.tick(roots, hour="current hour", warm=warm)
    assert scans[-1] == ("claude",)

    # Quiet recovery still runs even when a change generated no hint.
    now[0] = 900
    schedule.tick(roots, hour="current hour", warm=warm)
    assert watches[0].closed
    assert scans[-1] == ("claude", "codex")
    schedule.close()
    assert watches[-1].closed


def test_lost_events_new_timezone_and_inflight_scan_each_preserve_the_dirty_work(tmp_path):
    calls = []
    watches = []
    rejected = [False]
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    roots = {"codex": (sessions,)}

    def watch(paths, callback):
        instance = Watch(paths, callback)
        watches.append(instance)
        return instance

    def warm(providers, *, force):
        calls.extend(providers)
        return () if rejected[0] else providers

    schedule = HistoryWarmSchedule(clock=lambda: 60, watch_factory=watch)
    schedule.tick(roots, hour=(12, "UTC"), warm=warm)
    assert watches[-1].paths == [sessions.resolve()]
    assert calls == ["codex"]
    rejected[0] = True
    schedule.tick(roots, hour=(7, "EST"), warm=warm)
    rejected[0] = False
    schedule.tick(roots, hour=(7, "EST"), warm=warm)
    assert calls == ["codex"] * 3
    watches[-1].callback(None)
    schedule.tick(roots, hour=(7, "EST"), warm=warm)
    assert watches[0].closed
    assert calls == ["codex"] * 4
    schedule.close()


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

    schedule = HistoryWarmSchedule(watch_factory=watch, ancestor_factory=ancestor)
    try:
        schedule.tick(roots, hour=1, warm=warm)
        assert recursive == []
        assert ancestors[0].paths == (sessions.resolve(),)
        (parent / "unrelated").mkdir()
        schedule.tick(roots, hour=1, warm=warm)
        assert warmed == [("codex",)]
        sessions.mkdir(parents=True)
        schedule.tick(roots, hour=1, warm=warm)
        assert ancestors[0].closed
        assert recursive[0].paths == [sessions.resolve()]
        assert warmed == [("codex",), ("codex",)]
    finally:
        schedule.close()


def test_codex_config_update_warms_its_provider_without_recursive_parent_watch(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('model = "fixture"\n')
    calls = []
    schedule = HistoryWarmSchedule(
        watch_factory=lambda *_: pytest.fail("config widened into the whole parent directory"),
        ancestor_factory=AncestorWatch,
    )
    try:
        def warm(providers, *, force):
            calls.extend(providers)
            return providers

        roots = {"codex": (config,)}
        schedule.tick(roots, hour=1, warm=warm)
        config.write_text('model = "longer-fixture"\n')
        schedule.tick(roots, hour=1, warm=warm)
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
        schedule.tick({"codex": (tmp_path,)}, hour=1, warm=lambda *_, **__: None)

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
