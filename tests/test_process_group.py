"""Stopping a child stops everything it started, also what it is just starting."""

from __future__ import annotations

import os
import select
import signal
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from jrbar import claude_cli_usage, process_group, provider_cli, usage_event_hooks
from jrbar.deck_automation import DeckAutomationRunner


class _Script:
    """A shell that starts ``/bin/cat``, which never ends, and says ready.

    Everything it starts holds ``alive`` open, so the end of that pipe says
    that nobody is left. No process number is needed for it.
    """

    def __init__(self, folder):
        folder.mkdir()
        self.alive, self.blocked = str(folder / "alive"), str(folder / "blocked")
        os.mkfifo(self.alive)
        os.mkfifo(self.blocked)
        self._read = os.open(self.alive, os.O_RDONLY | os.O_NONBLOCK)
        self._hold = os.open(self.blocked, os.O_RDWR)
        self.argv = ["/bin/sh", "-c", f"trap '' TERM HUP; exec 3>'{self.alive}'; /bin/cat '{self.blocked}' & echo ready >&3; wait"]

    def wait_until_ready(self):
        assert self._next(10) == b"ready\n"

    def all_ended(self):
        return self._next(2) == b""

    def _next(self, timeout):
        return os.read(self._read, 64) if select.select([self._read], [], [], timeout)[0] else None

    def close(self):
        os.unlink(self.blocked)  # A cat that was missed ends here, by itself.
        os.close(self._hold)
        os.close(self._read)


class _TimesOutOnce(subprocess.Popen):
    """Its first wait runs out of time at once."""

    timed_out = False

    def wait(self, timeout=None):
        if not self.timed_out:
            self.timed_out = True
            raise subprocess.TimeoutExpired(self.args, timeout)
        return super().wait(timeout)


def _start(script, popen=subprocess.Popen, **options):
    """The script, with its program started."""
    process = popen(script.argv, **{"stdin": subprocess.DEVNULL, "start_new_session": True, **options})
    script.wait_until_ready()
    return process


def _provider_command_times_out(script, monkeypatch):
    result = provider_cli.run_bounded(
        script.argv, cwd=None, env={}, timeout_seconds=5,
        popen=lambda _command, **options: _start(script, _TimesOutOnce, **options),
    )
    assert result.timed_out


def _usage_hooks_are_turned_off(script, monkeypatch):
    jobs = usage_event_hooks.UsageHookJobs()
    process = _start(script)
    # The thread that runs the hook waits for it all the time, and collects it.
    runner = threading.Thread(target=process.wait, args=(10,))
    assert jobs.register(process, jobs.generation)
    runner.start()
    jobs.cancel()
    runner.join(timeout=10)


def _shortcut_times_out(script, monkeypatch):
    DeckAutomationRunner._stop(_start(script, _TimesOutOnce))


def _claude_shows_no_usage(script, monkeypatch):
    monkeypatch.setattr(claude_cli_usage, "resolve_cli", lambda _name: "/bin/sh")
    monkeypatch.setattr(claude_cli_usage, "installed_version", lambda *_args, **_options: "2.1.309")
    popen = subprocess.Popen
    monkeypatch.setattr(claude_cli_usage.subprocess, "Popen",
                        lambda _command, **options: _start(script, popen, **options))
    with pytest.raises(ValueError, match="claude_cli_usage_unavailable"):
        claude_cli_usage._probe_usage("synthetic-access", timeout=0.1, allowed_versions=frozenset({"2.1.309"}),
                                      settings_path=Path(script.blocked).with_name("provider-usage.json"))


@pytest.mark.parametrize("stop", [
    _provider_command_times_out, _usage_hooks_are_turned_off, _shortcut_times_out, _claude_shows_no_usage,
])
def test_a_program_that_the_first_kill_misses_is_stopped_too(tmp_path, monkeypatch, stop):
    """macOS misses a program that a shell is just starting. When that happens
    is luck, so here the first KILL always reaches the shell alone."""
    killpg, missed = os.killpg, []

    def miss_once(pid, sig):
        if sig == signal.SIGKILL and not missed:
            missed.append(pid)
            os.kill(pid, sig)
        else:
            killpg(pid, sig)

    monkeypatch.setattr(os, "killpg", miss_once)
    script = _Script(tmp_path / "script")
    try:
        stop(script, monkeypatch)
        assert missed
        assert script.all_ended(), "a program was left running"
    finally:
        script.close()


def test_nobody_collects_the_child_while_its_group_is_signalled(monkeypatch):
    process = subprocess.Popen(["/usr/bin/true"], stdout=subprocess.PIPE, start_new_session=True)
    assert process.stdout.read() == b""  # It has ended, or is about to.
    collected = []

    def killpg(pid, _signal):
        assert pid == process.pid
        collected.append(process.poll())
        if len(collected) == 3:
            raise PermissionError

    monkeypatch.setattr(process_group.os, "killpg", killpg)
    process_group.kill_group(process)
    assert collected == [None, None, None]
    assert process.wait(timeout=10) == 0
    process.stdout.close()

    process_group.kill_group(process)  # Collected: the number may be a stranger's now.
    assert len(collected) == 3


def test_a_group_that_never_ends_holds_the_caller_only_for_the_limit(monkeypatch):
    clock, sent = [0.0], []
    monkeypatch.setattr(process_group, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    monkeypatch.setattr(process_group.os, "killpg", lambda pid, sig: sent.append((pid, sig)))
    process_group.kill_group(SimpleNamespace(pid=123, returncode=None, _waitpid_lock=threading.Lock()))
    assert 90 <= len(sent) <= 110 and set(sent) == {(123, signal.SIGKILL)}


def test_a_shortcut_that_has_just_ended_is_no_error(monkeypatch):
    def killpg(_pid, _signal):
        raise PermissionError  # macOS's answer when only ended programs are in the group.

    monkeypatch.setattr(os, "killpg", killpg)
    DeckAutomationRunner._stop(SimpleNamespace(pid=123, poll=lambda: None))
