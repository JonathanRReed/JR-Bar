"""The watchdog captures real callback stalls with a manually driven clock."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from jrbar.daemon_loop import DaemonLoop
from jrbar.run_loop_watchdog import RunLoopWatchdog, python_stack_of


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def test_idle_arms_no_deadline_and_quick_callbacks_leave_no_timer():
    clock = Clock()
    logs = []
    watchdog = RunLoopWatchdog(log=logs.append, clock=clock)
    for second in range(60):
        clock.now = second
        assert watchdog.next_wait_seconds() is None
        watchdog.tick()
    for _ in range(30):
        watchdog.arm()
        assert watchdog.next_wait_seconds() == pytest.approx(0.75)
        clock.now += 0.05
        watchdog.finish()
        assert watchdog.next_wait_seconds() is None
    assert watchdog.stalls == 0
    assert logs == []


def test_live_stack_is_taken_at_threshold_and_final_length_is_recorded():
    clock = Clock()
    logs, samples, stacks = [], [], []
    watchdog = RunLoopWatchdog(
        log=logs.append, clock=clock, record=samples.append,
        stack=lambda: stacks.append(clock.now) or "daemon_controller.py:120 resolve",
        in_flight=lambda: "set_setting",
    )
    watchdog.arm()
    clock.now = 0.5
    watchdog.tick()
    assert stacks == []
    clock.now = 0.75
    watchdog.tick()
    assert stacks == [0.75]
    assert watchdog.next_wait_seconds() == pytest.approx(4.25)
    clock.now = 2.1
    watchdog.finish()
    watchdog.tick()
    assert samples == [2100.0]
    assert logs == ["core: run loop stalled 2.10s in set_setting: daemon_controller.py:120 resolve"]
    assert watchdog.next_wait_seconds() is None


def test_ongoing_report_keeps_one_capture_and_rate_limits_later_lines():
    clock = Clock()
    logs, stats = [], []
    watchdog = RunLoopWatchdog(log=logs.append, clock=clock, record=stats.append, stack=lambda: "fixture:1 busy")
    watchdog.arm()
    clock.now = 5.0
    watchdog.tick()
    assert watchdog.next_wait_seconds() is None
    assert "and counting" in logs[0]
    clock.now = 7.0
    watchdog.finish()
    watchdog.tick()
    clock.now = 11.0
    watchdog.arm()
    clock.now = 12.0
    watchdog.finish()
    watchdog.tick()
    assert len(logs) == 1
    assert stats == [7000.0, 1000.0]
    clock.now = 38.0
    watchdog.arm()
    clock.now = 39.0
    watchdog.finish()
    watchdog.tick()
    assert "(+2 stalls not logged)" in logs[-1]


def test_daemon_loop_arms_during_callbacks_and_finishes_after_failure():
    clock = Clock()
    logs = []
    loop = DaemonLoop()
    watchdog = RunLoopWatchdog(log=logs.append, clock=clock)
    loop.watchdog = watchdog
    calls = []

    def fail():
        calls.append(watchdog.next_wait_seconds())
        clock.now += 1.0
        raise ValueError("synthetic callback error")

    def end():
        calls.append(watchdog.next_wait_seconds())
        loop.terminate_(None)

    loop.delegate = SimpleNamespace(
        applicationDidFinishLaunching_=lambda _: (loop.post(fail), loop.post(end)),
        applicationWillTerminate_=lambda _: None,
    )
    loop.run()
    watchdog.tick()
    assert calls == [0.75, 0.0]  # The failure receipt is ready during the second callback.
    assert watchdog.stalls == 1
    assert watchdog.next_wait_seconds() is None


def test_stack_names_the_current_python_frames():
    stack = python_stack_of(threading.get_ident()).split(" < ")
    assert stack[0].startswith("run_loop_watchdog.py:")
    assert stack[1].endswith(" test_stack_names_the_current_python_frames")
    assert python_stack_of(None) == ""
