#!/usr/bin/env python3
"""Validate measured JR-Bar performance evidence against release budgets."""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class PerformanceBudget:
    warm_launch_ms: float = 500.0
    menu_open_p95_ms: float = 50.0
    pane_switch_p95_ms: float = 100.0
    longest_main_thread_task_ms: float = 16.0
    idle_cpu_hidden_percent: float = 1.0
    idle_cpu_static_bar_percent: float = 1.5
    idle_cpu_motion_percent: float = 3.0


_REQUIRED_FIELDS = tuple(PerformanceBudget.__dataclass_fields__)

# Ceilings for the twelve transcript edits and six hook bursts in the
# counted probe. Transcript reads include append guards and cache misses.
COUNTED_DAEMON_LIMITS = {
    "transcript_opens": 12,
    "transcript_bytes_read": 10 * 1024 * 1024,
    "state_builds": 6,
    "full_encodes": 6,
    "refreshes": 6,
    "process_table_reads": 1,
}
COUNTED_DAEMON_EXPECTED = {"state_builds": 6, "full_encodes": 6, "refreshes": 6, "process_table_reads": 1}
COUNTED_TRANSCRIPT_DIGEST = "d75c66e6bc0a3d33f0521a5f71b265f341b48b0e92014e9df1a0775071e1b077"


def _validate_disk_fixture(document: Mapping[str, object], fixture: str) -> tuple[str, ...]:
    failures = []
    if document.get("workload_valid") is not True:
        failures.append("the counted disk fixture did not complete")
    if fixture == "single-hook-socket":
        hooks = _number(document, "hooks")
        written = _number(document, "file_write_bytes")
        if hooks != 300:
            failures.append("measure 300 single hooks over the socket")
        if written > hooks * 2048:
            failures.append("single-hook writes exceed 2048 file-write bytes per hook")
        # The merged fixture used 304 writes and 300 fsyncs for 300 hooks.
        call_limit = hooks + 15
        for field, operation in (("file_write_calls", "write"), ("fsyncs", "fsync")):
            if _number(document, field) > call_limit:
                failures.append(f"single-hook traffic exceeds {call_limit:g} {operation} calls")
        if _number(document, "checkpoint_replacements") > 4:
            failures.append("single-hook traffic published more than four checkpoints")
    elif fixture == "dirty-history-startup":
        if _number(document, "recovered_rows") != 120_000:
            failures.append("recover all 120000 dirty history rows")
        if _number(document, "kernel_bytes") > 16 * 1024 * 1024:
            failures.append("dirty history startup exceeds 16 MiB of kernel-accounted writes")
    else:
        failures.append("unknown counted disk fixture")
    return tuple(failures)


def validate_daemon_probe(document: Mapping[str, object]) -> tuple[str, ...]:
    """Catch large synthetic-workload regressions, separate from release proof."""
    fixture = document.get("disk_fixture")
    if isinstance(fixture, str):
        return _validate_disk_fixture(document, fixture)
    failures = []
    if document.get("workload_valid") is not True:
        failures.append("the synthetic workload was not accepted")
    if document.get("tracing") or document.get("profiling"):
        failures.append("traced or profiled runs are not budget evidence")
    if document.get("workload") == "real-shaped":
        return (*failures, "use the counted daemon probe to check the active workload budget")
    if document.get("workload") == "real-shaped-counted":
        work = document.get("work")
        if not isinstance(work, Mapping):
            raise ValueError("missing counted daemon work")
        if _number(work, "transcript_updates") != 12:
            failures.append("the counted workload must replay all 12 transcript updates")
        if work.get("record_digest") != COUNTED_TRANSCRIPT_DIGEST:
            failures.append("the counted workload must replay the expected transcript records")
        if _number(work, "transcript_opens") < 1 or _number(work, "transcript_bytes_read") < 1:
            failures.append("the counted workload must read transcript bytes")
        for key, limit in COUNTED_DAEMON_LIMITS.items():
            measured = _number(work, key)
            minimum = COUNTED_DAEMON_EXPECTED.get(key, 0)
            if measured < minimum:
                failures.append(f"{key}: counted {measured:g}, minimum {minimum:g}")
            elif measured > limit:
                failures.append(f"{key}: counted {measured:g}, limit {limit:g}")
        return tuple(failures)
    if _number(document, "duration_seconds") < 60:
        failures.append("measure for at least 60 seconds")
    if document.get("startup_fixture") != "empty-synthetic-home":
        failures.append("the startup disk budget requires an empty synthetic home")
    disk_mib_per_minute = 2
    if document.get("workload") == "hook-bursts":
        # A three-session source probe used about 5 MB/min. Allow 6 MiB
        # there and one more MiB for each extra session.
        disk_mib_per_minute = 3 + min(6, _number(document, "sessions"))
    for key, limit in (
        ("cpu_percent", 5.0), ("rss_max_mb", 200.0), ("loop_over_250ms", 0),
        ("startup_disk_bytes_written", 256 * 1024),
        ("disk_bytes_written_per_minute", disk_mib_per_minute * 1024 * 1024),
    ):
        measured = _number(document, key)
        if measured > limit:
            failures.append(f"{key}: measured {measured:g}, probe limit {limit:g}")
    wakeups = document.get("wakeups_per_minute")
    if not isinstance(wakeups, Mapping):
        raise ValueError("missing wakeups_per_minute")
    if _number(wakeups, "interrupt_wakeups") > 10_000:
        failures.append("interrupt wakeups exceed 10000 per minute")
    if document.get("workload") in {"idle", "app-idle"}:
        messages = document.get("messages_per_minute")
        if not isinstance(messages, Mapping):
            raise ValueError("missing messages_per_minute")
        state_rate = sum(_number(messages, key) for key in ("state", "state_delta") if key in messages)
        if state_rate > 8:
            failures.append("idle state publishes exceed 8 per minute")
    return tuple(failures)


def validate_app_feed(document: Mapping[str, object]) -> tuple[str, ...]:
    """A CPU/allocation guard for 10000 offscreen state messages."""
    failures = []
    if _number(document, "messages") != 10_000:
        failures.append("the app feed must apply 10000 messages")
    for key, limit in (("cpu_seconds", 30.0), ("blocks_delta", 1000), ("bytes_delta", 2_000_000)):
        value = document.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"invalid app feed field: {key}")
        if value > limit:
            failures.append(f"{key}: measured {value:g}, probe limit {limit:g}")
    return tuple(failures)


def _number(document: Mapping[str, object], key: str) -> float:
    value = document.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"missing numeric performance field: {key}")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"invalid performance field: {key}")
    return number


def validate_performance_evidence(
    document: Mapping[str, object],
    budget: PerformanceBudget = PerformanceBudget(),
) -> tuple[str, ...]:
    failures = []
    for key in _REQUIRED_FIELDS:
        measured = _number(document, key)
        limit = float(getattr(budget, key))
        if measured > limit:
            failures.append(f"{key}: measured {measured:g}, budget {limit:g}")
    duration = _number(document, "measurement_duration_seconds")
    if duration < 300.0:
        failures.append(
            "measurement_duration_seconds: at least 300 seconds is required"
        )
    if document.get("instruments_trace_reviewed") is not True:
        failures.append("instruments_trace_reviewed must be true")
    if document.get("menu_tracking_io_observed") is not False:
        failures.append("menu_tracking_io_observed must be false")
    return tuple(failures)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--daemon-probe", action="store_true", help="validate a synthetic daemon probe report")
    args = parser.parse_args()
    try:
        document = json.loads(args.evidence.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ValueError("performance evidence must be a JSON object")
        validate = validate_daemon_probe if args.daemon_probe else validate_performance_evidence
        failures = validate(document)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        print(f"performance evidence rejected: {exc}")
        return 2
    if failures:
        print("performance budget failed:")
        for failure in failures:
            print(f"- {failure}")
        return 1
    print("performance budget passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
