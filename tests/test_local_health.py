from __future__ import annotations

from jrbar.dnd_policy import (
    DndMode,
    DndSource,
    compose_dnd_contributions,
    contribution_for_mode,
)
from jrbar.local_health import LocalHealthMonitor
from jrbar.performance_metrics import PerformanceRegistry


def test_invalid_or_unobserved_inputs_remain_unavailable() -> None:
    # --- scenario: invalid_or_unobserved_inputs_remain_unavailable
    monitor = LocalHealthMonitor(monotonic=lambda: 10.0)
    snapshot = monitor.observe(
        performance=PerformanceRegistry().snapshot(),
        workers=(),
        source_ages_seconds=(-1.0, float("nan"), float("inf")),
    )

    assert snapshot.queue_depth == 0
    assert snapshot.hardware_write_latency is None
    assert snapshot.source_freshness_seconds is None
    assert snapshot.worker_count == 0
    assert snapshot.active_worker_count == 0
    assert snapshot.shutdown_latency is None
    assert snapshot.refresh_duration is None


def test_every_quiet_source_is_reported_at_once() -> None:
    # A call and a meeting over a schedule and both Focus kinds, on an
    # empty desk: every source live together must still be reported.
    modes = tuple(DndMode)
    snapshot = LocalHealthMonitor(monotonic=lambda: 10.0).observe(
        performance=PerformanceRegistry().snapshot(),
        workers=(),
        source_ages_seconds=(),
        dnd_projection=compose_dnd_contributions(
            tuple(
                contribution_for_mode(source, modes[index % len(modes)])
                for index, source in enumerate(DndSource)
            ),
        ),
    )

    assert snapshot.dnd_status.sources == tuple(DndSource)
    assert len(snapshot.dnd_status.modes) == len(DndMode)
