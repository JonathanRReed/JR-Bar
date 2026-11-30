from __future__ import annotations

import threading

from jrbar import core_runtime
from jrbar.runtime_scheduler import RuntimeWorkerDomain, RuntimeWorkerRegistry


def test_liveness_reuses_one_bounded_worker_for_all_twelve_polls():
    controller = core_runtime.build_headless_controller_class()()
    controller._runtime_worker_monotonic = lambda: 100.0
    controller._runtime_worker_registry = RuntimeWorkerRegistry()
    swept = threading.Event()
    workers = []
    refreshes = []

    def sweep():
        workers.append(threading.current_thread())
        swept.set()
        return len(workers) == 1

    controller.reap_dead_agent_processes = sweep
    controller.schedule_event_refresh = lambda *, urgent: refreshes.append(urgent)
    try:
        for _ in range(12):
            swept.clear()
            controller._core_submit_liveness(fresh=False)
            assert swept.wait(2)
        assert len(workers) == 12 and len(set(workers)) == 1
        assert refreshes == [True]
        assert controller._runtime_worker_registry.snapshot()[0].domain is RuntimeWorkerDomain.LIVENESS
    finally:
        assert controller._runtime_worker_registry.close_all(timeout_seconds=2)
