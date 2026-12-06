from __future__ import annotations

import select
import subprocess
import sys
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from jrbar import core_runtime
from jrbar.models import AgentMode, AgentStatus
from jrbar.process_watch import ProcessExitSet, read_identity


@pytest.mark.skipif(not hasattr(select, "kqueue"), reason="Darwin process events")
def test_multiple_process_exit_notes_share_a_worker():
    children = [
        subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read()"], stdin=subprocess.PIPE)
        for _ in range(2)
    ]
    calls = []
    heard = threading.Event()

    def on_exit():
        calls.append(threading.current_thread())
        heard.set()

    watch = ProcessExitSet(on_exit)
    try:
        identities = {child.pid: read_identity(child.pid).started for child in children}
        watch.update(identities)
        for child in children:
            heard.clear()
            child.stdin.close()
            child.wait(timeout=3)
            assert heard.wait(5)
        assert len(calls) == 2 and calls[0] is calls[1]
    finally:
        watch.close()
        watch._thread.join(timeout=3)
        for child in children:
            child.stdin.close()
            child.wait(timeout=3)


@pytest.mark.skipif(not hasattr(select, "kqueue"), reason="Darwin process events")
def test_exit_note_for_reused_pid_cannot_end_the_new_session():
    watch = ProcessExitSet.__new__(ProcessExitSet)
    watch._lock = threading.Lock()
    watch._closed = False
    watch._watches = {500: 2000}
    stale = SimpleNamespace(filter=select.KQ_FILTER_PROC, ident=500, udata=1000)
    assert not watch._consume([stale])
    assert watch._watches == {500: 2000}
    current = SimpleNamespace(filter=select.KQ_FILTER_PROC, ident=500, udata=2000)
    assert watch._consume([current])
    assert not watch._watches


@pytest.mark.skipif(not hasattr(select, "kqueue"), reason="Darwin filesystem events")
def test_mount_notes_share_the_kernel_watch_and_filter_unrelated_events():
    watch = ProcessExitSet(lambda: None)
    mounts = []
    try:
        assert watch.watch_mounts(lambda: mounts.append(True))
        assert watch.watching_mounts
        assert watch._mount_callback([SimpleNamespace(filter=-9, fflags=0x20)]) is None
        for flag in (0x08, 0x10):
            callback = watch._mount_callback([SimpleNamespace(filter=-9, fflags=flag)])
            assert callback is not None
            callback()
        assert mounts == [True, True]
        watch.watch_mounts(None)
        assert not watch.watching_mounts
        assert watch._mount_callback([SimpleNamespace(filter=-9, fflags=0x08)]) is None
    finally:
        watch.close()
        watch._thread.join(timeout=3)


def test_quiet_liveness_uses_slow_discovery_and_time_bound_facts_keep_their_deadline(monkeypatch):
    controller = core_runtime.build_headless_controller_class()()
    controller._runtime_worker_monotonic = lambda: 100.0
    controller._core_liveness_due = None
    timers = []

    def schedule(delay, target, selector, repeats):
        timer = SimpleNamespace(invalidated=False, delay=delay, selector=selector, repeats=repeats)
        timer.invalidate = lambda: setattr(timer, "invalidated", True)
        timers.append(timer)
        return timer

    monkeypatch.setattr(core_runtime, "_schedule_timer", schedule)
    controller._core_reconcile_liveness_deadline()
    assert [timer.delay for timer in timers] == [15.0]
    assert not timers[0].repeats
    claude = AgentStatus(provider="claude", agent_id="claude:session:synthetic", session_id="synthetic",
                         display_name="synthetic", mode=AgentMode.WORKING, updated_at=datetime.now(timezone.utc),
                         event_name="UserPromptSubmit")
    controller.last_snapshot = SimpleNamespace(statuses=(claude,))
    controller._core_reconcile_liveness_deadline()
    assert [timer.delay for timer in timers] == [15.0, 5.0]
    assert timers[0].invalidated


def test_explicit_exit_asks_worker_for_a_fresh_table():
    controller = core_runtime.build_headless_controller_class()()
    controller._core = object()
    requested = []
    controller._core_submit_liveness = lambda *, fresh: requested.append(fresh)
    controller.coreLivenessExited_(None)
    assert requested == [True]


def test_mount_edge_requests_an_inventory_read_and_keeps_a_slow_recovery():
    controller = core_runtime.build_headless_controller_class()()
    controller._core_liveness_watch = SimpleNamespace(watching_mounts=True)
    controller._device_inventory_active = True
    controller._runtime_termination_started = False
    controller._device_inventory_stable_polls = 20
    controller._presentation_monotonic = lambda: 100.0
    reads = []
    controller.reconcile_lid_observation = lambda: None
    controller._device_inventory_timer_fired = lambda: reads.append(True)
    assert controller._device_inventory_interval() == 30.0
    controller.coreMountChanged_(None)
    assert reads == [True] and controller._device_inventory_interval() == 2.0
    assert controller._device_inventory_fire_at == 102.0
    controller._core_liveness_watch.watching_mounts = False
    controller._device_inventory_stable_polls = 20
    assert controller._device_inventory_interval() == 10.0


def test_a_dead_shared_watch_is_restarted_on_the_next_unchanged_sweep(monkeypatch):
    controller = core_runtime.build_headless_controller_class()()
    controller._device_inventory_active = True
    controller._core_liveness_watch_lock = threading.Lock()
    controller._core_liveness_watch = None
    controller._core_liveness_watch_closed = False
    controller._runtime_worker_monotonic = lambda: 100.0
    ident = {500: 2000}
    seen = []

    class Watch:
        def __init__(self, _on_exit):
            self.alive = True
            self.mount = None
            seen.append(self)

        def update(self, identities):
            self.identities = dict(identities)

        def watch_mounts(self, callback):
            self.mount = callback

    monkeypatch.setattr("jrbar.process_watch.ProcessExitSet", Watch)
    controller._core_update_liveness_watches(ident)
    seen[0].alive = False
    controller.reap_dead_agent_processes = lambda: False
    controller._core_run_liveness(None)
    assert len(seen) == 2
    assert seen[1].identities == ident
    assert seen[1].mount == controller._core_mount_changed
