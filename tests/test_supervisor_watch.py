from __future__ import annotations

import select
from types import SimpleNamespace

import pytest

from jrbar import core_runtime, process_watch
from jrbar.process_watch import ProcessExitWatch, ProcessIdentity


def rig(monkeypatch, parents):
    controller = core_runtime.build_headless_controller_class()()
    controller._core_supervision_timer = None
    controller._core_supervisor_watch = None
    reads = iter(parents)
    monkeypatch.setattr(core_runtime.os, "getppid", lambda: next(reads))
    monkeypatch.setattr(process_watch, "read_identity", lambda pid: ProcessIdentity(pid, 7, "supervisor"))
    posted = []
    controller.performSelectorOnMainThread_withObject_waitUntilDone_ = lambda selector, *_: posted.append(selector)
    timers = []
    monkeypatch.setattr(core_runtime, "_schedule_timer", lambda *args: timers.append(args) or object())
    exits = []
    controller.quit_ = lambda _: exits.append("quit")
    watches = []

    def watch(pid, callback, **kwargs):
        watches.append((pid, callback, kwargs))
        return SimpleNamespace(cancel=lambda: None)

    monkeypatch.setattr(process_watch, "ProcessExitWatch", watch)
    return controller, posted, timers, exits, watches


def test_the_supervisor_uses_one_exit_watch_and_arms_no_steady_timer(monkeypatch):
    controller, posted, timers, exits, watches = rig(monkeypatch, [444, 444])
    controller._core_watch_supervisor()
    assert timers == []
    pid, exit_callback, options = watches[0]
    assert pid == 444 and options["expected_started"] == 7
    exit_callback()
    assert posted == ["coreSupervisorExited:"]
    controller.coreSupervisorExited_(None)
    assert exits == ["quit"]


def test_reparenting_during_registration_quits_without_watching_the_replacement(monkeypatch):
    controller, posted, timers, exits, watches = rig(monkeypatch, [444, 1])
    controller._core_watch_supervisor()
    assert watches == timers == []
    assert posted == ["coreSupervisorExited:"]
    controller.coreSupervisorExited_(None)
    assert exits == ["quit"]


def test_a_refused_watch_uses_the_reparenting_fallback(monkeypatch):
    controller, posted, timers, exits, watches = rig(monkeypatch, [444, 444, 444, 1])
    controller._core_watch_supervisor()
    watches[0][2]["on_unavailable"]()
    assert posted == ["coreSupervisionFallback:"]
    controller.coreSupervisionFallback_(None)
    assert [(seconds, selector, repeats) for seconds, _, selector, repeats in timers] == [
        (2.0, "coreSupervisionTick:", True),
    ]
    controller.coreSupervisionTick_(None)
    assert exits == ["quit"]


@pytest.mark.skipif(not hasattr(select, "kqueue"), reason="Darwin process events")
def test_registration_rejects_a_reused_pid_before_it_waits(monkeypatch):
    class Queue:
        def control(self, changes, count, timeout):
            assert changes and count == 0 and timeout == 0

        def close(self):
            pass

    monkeypatch.setattr(select, "kqueue", Queue)
    heard = []
    watch = ProcessExitWatch(
        444, lambda: heard.append("original exited"), start=False, expected_started=7,
        identity_reader=lambda pid: ProcessIdentity(pid, 8, "replacement"),
    )
    try:
        watch._run()
        assert heard == ["original exited"]
    finally:
        watch.cancel()
