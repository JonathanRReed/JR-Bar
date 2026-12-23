"""JR-Bar opens again after a crash, and only after a crash."""

from __future__ import annotations

import fcntl
import json

import pytest

from jrbar import app_reopen, core_runtime

CRASHED = "running 4242 reopen\n"


@pytest.fixture
def rig(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    app = tmp_path / "JR-Bar.app"
    app.mkdir()
    opened, told = [], []

    def died(words, now=1000.0):
        if words is not None:
            (state / "app.lock").write_text(words)
        return app_reopen.reopen_after_crash(
            state, now, app=app, opener=opened.append, tell=lambda: told.append(now))

    return state, app, opened, told, died


def test_a_crash_opens_the_app_again(rig):
    _state, app, opened, told, died = rig
    assert "opening it again (1 of 3)" in died(CRASHED)
    assert opened == [app] and told == []


@pytest.mark.parametrize("words", [
    "quitting 4242 reopen\n",  # Quit, an update, an install, SIGTERM
    "running 4242\n",  # the person did not ask for it
    "",
    None,
])
def test_a_quit_or_a_no_leaves_it_closed(rig, words):
    state, _app, opened, told, died = rig
    assert died(words) is None
    assert opened == told == []
    assert not (state / app_reopen.HISTORY_NAME).exists()


def test_a_copy_that_is_already_open_is_left_alone(rig):
    state, _app, opened, _told, died = rig
    (state / "app.lock").write_text(CRASHED)
    with open(state / "app.lock") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        assert died(None) is None
    assert opened == []


def test_a_crash_loop_stops_and_is_told_once(rig):
    _state, _app, opened, told, died = rig
    for second in range(3):
        died(CRASHED, 1000.0 + second)
    assert len(opened) == 3 and told == []
    assert "leaving it closed" in died(CRASHED, 1003.0)
    assert len(opened) == 3 and told == [1003.0]
    # The person opens it by hand: a new try, not a second alert.
    died(CRASHED, 1004.0)
    assert len(opened) == 4 and told == [1003.0]


def test_crashes_far_apart_are_not_a_loop(rig):
    _state, _app, opened, told, died = rig
    for hour in range(6):
        died(CRASHED, 3600.0 * hour)
    assert len(opened) == 6 and told == []


def test_a_damaged_history_starts_a_new_count(rig):
    state, _app, opened, _told, died = rig
    (state / app_reopen.HISTORY_NAME).write_text('{"not": "a list"')
    died(CRASHED)
    assert len(opened) == 1
    assert json.loads((state / app_reopen.HISTORY_NAME).read_text()) == [1000.0]


def test_a_reopen_that_cannot_be_counted_does_not_happen(rig, monkeypatch):
    _state, _app, opened, _told, died = rig

    def refuse(*_args, **_kwargs):
        raise OSError("read-only")

    monkeypatch.setattr(app_reopen, "atomic_private_write", refuse)
    with pytest.raises(OSError):
        died(CRASHED)
    assert opened == []


def test_the_app_is_the_bundle_the_daemon_ships_in(tmp_path):
    app = tmp_path / "JR-Bar.app"
    core = app / "Contents/Helpers/jrbar-core.app/Contents/MacOS/jrbar-core"
    core.parent.mkdir(parents=True)
    assert app_reopen.enclosing_app(str(core)) == app
    assert app_reopen.enclosing_app(str(tmp_path / ".venv/bin/python")) is None


def test_the_app_starts_without_the_daemons_environment(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(app_reopen.subprocess, "Popen", lambda args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setenv("JRBAR_SUPERVISED", "1")
    app_reopen.open_app(tmp_path)
    args, options = calls[0]
    assert args == ["/usr/bin/open", "-g", str(tmp_path)]
    assert set(options["env"]) <= {"HOME", "USER", "LOGNAME", "TMPDIR", "PATH"}


@pytest.mark.parametrize("failure", [None, OSError("no")])
def test_the_daemon_asks_for_a_reopen_then_quits_either_way(monkeypatch, failure):
    controller = core_runtime.build_headless_controller_class()()
    events = []

    def reopen(_state_dir, _now):
        events.append("reopen")
        if failure:
            raise failure

    monkeypatch.setattr(app_reopen, "reopen_after_crash", reopen)
    controller.quit_ = lambda _: events.append("quit")
    controller.coreSupervisorExited_(None)
    assert events == ["reopen", "quit"]
