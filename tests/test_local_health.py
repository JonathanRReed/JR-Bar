from __future__ import annotations

from jrbar.dnd_policy import (
    DndMode,
    DndSource,
    compose_dnd_contributions,
    contribution_for_mode,
)
from jrbar.local_health import LocalHealthMonitor, format_local_health
from jrbar.performance_metrics import PerformanceRegistry


def test_invalid_or_unobserved_inputs_remain_unavailable__and_2_more() -> None:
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

    # --- scenario: formatter_has_exact_fixed_rows_and_excludes_unowned_metric_content
    performance = PerformanceRegistry()
    performance.record("private/session/path", 1, outcome="https://secret.invalid")
    snapshot = LocalHealthMonitor(monotonic=lambda: 10.0).observe(
        performance=performance.snapshot(),
        workers=(),
        source_ages_seconds=(),
    )

    rendered = format_local_health(snapshot)

    assert rendered.splitlines()[0] == "Local Health (current run, never sent)"
    assert len(rendered.splitlines()) == 7
    for label in (
        "Runtime queue depth",
        "Hardware write latency",
        "Source freshness",
        "Runtime workers",
        "Shutdown latency",
        "Refresh duration",
    ):
        assert rendered.count(f"{label}:") == 1
    assert rendered.count("Unavailable") >= 4
    assert "private" not in rendered
    assert "secret" not in rendered
    assert "https" not in rendered


def test_the_formatter_names_every_quiet_source_at_once() -> None:
    # A call and a meeting over a schedule and both Focus kinds, on an
    # empty desk: every source live together must still format.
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
    rendered = format_local_health(snapshot)
    assert (
        "sources Manual+Scheduled+macOS Focus+Named Focus+Call+Meeting+Away" in rendered
    )
