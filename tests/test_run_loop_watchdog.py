"""The watchdog captures real callback stalls with a manually driven clock."""
from __future__ import annotations

from types import SimpleNamespace

from jrbar.daemon_loop import DaemonLoop
from jrbar.run_loop_watchdog import RunLoopWatchdog


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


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
