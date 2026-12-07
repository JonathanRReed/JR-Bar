#!/usr/bin/env python3
"""Count active daemon work on fixed transcript edits and urgent hook bursts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from daemon_probe_workload import _transcript_rows, transcript_path
from verify_performance_budget import validate_daemon_probe


def measure_transcripts(root, cache_bytes):
    from jrbar import collector
    from jrbar.collector import AgentMonitor, SourceSpec
    from jrbar.transcript_runtime import TranscriptFallbackService

    project = root / "project"
    project.mkdir()
    base = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
    sources = []
    for provider, count in (("claude", 24), ("codex", 12)):
        for index in range(count):
            path = transcript_path(root, provider, index)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("wb") as output:
                for line in range(500):
                    stamp = base - timedelta(seconds=index, milliseconds=(500 - line) * 200)
                    output.write(_transcript_rows(provider, index, line, stamp.isoformat(), "x" * 1200, project))
            mtime = base.timestamp() - index
            os.utime(path, (mtime, mtime))
        sources.append(SourceSpec(provider + "-transcripts", path.parent.parent))

    monitor = AgentMonitor(sources=sources, transcript_records_cache_max_bytes=cache_bytes)
    service = TranscriptFallbackService()
    clock = [0]
    request = SimpleNamespace(monitor=monitor, generation=1, force=False, cutoff=None, known_signature=None)
    opened = read = 0
    open_path = Path.open

    class CountedFile:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            nonlocal opened
            self.handle.__enter__()
            opened += 1
            return self

        def __exit__(self, *exc):
            return self.handle.__exit__(*exc)

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def read(self, size=-1):
            nonlocal read
            data = self.handle.read(size)
            read += len(data)
            return data

    def counted_open(path, mode="r", *args, **kwargs):
        handle = open_path(path, mode, *args, **kwargs)
        return CountedFile(handle) if mode == "rb" and path.suffix == ".jsonl" else handle

    def held():
        return sum(entry.retained_bytes for entry in monitor._transcript_records_cache.values())

    observed = []

    def applied(batch):
        for key in getattr(batch, "progress", None) or ():
            if key is not None:
                monitor.acknowledge_transcript_record(key)

    with patch.object(collector, "time", SimpleNamespace(monotonic=lambda: clock[0])):
        cold = service._scan(request)
        if not cold.accepted or not cold.records:
            raise RuntimeError(f"transcript warmup failed: {cold.reason}")
        applied(cold)
        request.cutoff = cold.records[-1].logged_at
        request.known_signature = cold.signature
        peak_held = held()
        with patch.object(Path, "open", counted_open):
            for step in range(1, 13):
                clock[0] = step
                provider = "claude" if step % 2 else "codex"
                index = (step - 1) // 2 % 5
                path = transcript_path(root, provider, index)
                stamp = base + timedelta(seconds=step)
                with path.open("ab") as output:
                    output.write(_transcript_rows(provider, index, 500 + step, stamp.isoformat(), "x" * 48_000, project))
                os.utime(path, (stamp.timestamp(),) * 2)
                request.generation += 1
                batch = service._scan(request)
                if not batch.accepted:
                    raise RuntimeError(f"transcript replay failed: {batch.reason}")
                if getattr(batch, "progress", None) is not None:
                    fresh = batch.records
                else:
                    fresh = tuple(row for row in batch.records if row.logged_at > request.cutoff)
                if len(fresh) != 1 or fresh[0].logged_at != stamp:
                    raise RuntimeError(f"transcript edit {step} did not reach replay")
                applied(batch)
                row = fresh[0]
                observed.append((row.provider, row.session_id, row.event_name, row.logged_at.isoformat()))
                request.cutoff = row.logged_at
                request.known_signature = batch.signature
                peak_held = max(peak_held, held())
    return {"transcript_updates": len(observed), "transcript_opens": opened, "transcript_bytes_read": read,
            "transcript_bytes_held": held(), "transcript_peak_bytes_held": peak_held,
            "record_digest": hashlib.sha256(json.dumps(observed).encode()).hexdigest()}


def measure_hook_bursts():
    from jrbar import _status_bar_production, claude_statusline_source, core_runtime
    from jrbar.application_composition import compose_status_bar_application
    from jrbar.core_server import CoreServer

    compose_status_bar_application()
    clock = [0.0]
    posted = deque()
    timers = []
    counts = dict(refreshes=0, state_builds=0, full_encodes=0)
    observed_hooks = 0

    class Controller(core_runtime.build_headless_controller_class()):
        def refresh_(self, _sender):
            counts["refreshes"] += 1
            self.event_refresh_pending = False
            self._core_publish_state()

        def _core_build_state(self):
            counts["state_builds"] += 1
            return {"t": "state", "generation": counts["state_builds"], "now": clock[0],
                    "sessions": [{"id": "synthetic-session", "observed_hooks": observed_hooks}]}

    controller = Controller()
    controller._core_lock = threading.Lock()
    controller._core_documents = {}
    controller._core_state_frame_times = deque()
    controller._event_refresh_urgent = False
    controller.event_refresh_pending = False
    controller._core_event_refresh_timer = None
    controller._trailing_refresh_timer = None
    controller.performSelectorOnMainThread_withObject_waitUntilDone_ = (
        lambda selector, payload, _wait: posted.append((selector, payload))
    )
    server = CoreServer(dispatch=lambda *_: {}, initial_documents=lambda: [], clock=lambda: clock[0])
    controller._core = server
    encode = server._encode

    def count_encode(document, kind):
        counts["full_encodes"] += int(kind == "state")
        return encode(document, kind)

    server._encode = count_encode
    server._fan_out = lambda _frame: setattr(server, "_running", False)

    def arm(delay, owner, selector, _repeat):
        timer = SimpleNamespace(when=clock[0] + delay, cancelled=False, selector=selector, owner=owner)
        timer.invalidate = lambda: setattr(timer, "cancelled", True)
        timers.append(timer)
        return timer

    def through(deadline):
        while posted:
            selector, payload = posted.popleft()
            getattr(controller, selector.replace(":", "_"))(payload)
        while due := [timer for timer in timers if not timer.cancelled and timer.when <= deadline]:
            timer = min(due, key=lambda item: item.when)
            timers.remove(timer)
            clock[0] = timer.when
            getattr(timer.owner, timer.selector.replace(":", "_"))(timer)
            if server._pending:
                server._running = True
                server._flush_loop()
        clock[0] = deadline

    timers_api = SimpleNamespace(scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_=
                                lambda delay, owner, selector, _info, repeat: arm(delay, owner, selector, repeat))
    fake_time = SimpleNamespace(monotonic=lambda: clock[0])
    with (
        patch.object(core_runtime, "time", fake_time),
        patch.object(_status_bar_production, "time", fake_time),
        patch.object(_status_bar_production._legacy, "NSTimer", timers_api),
        patch.object(core_runtime, "_schedule_timer", arm),
        patch.object(claude_statusline_source, "publish_statusline_text", lambda *_: None),
    ):
        for burst in range(1, 7):
            clock[0] = float(burst)
            observed_hooks += 1
            controller.schedule_event_refresh(urgent=True)
            clock[0] += 0.2  # The main loop could not run the first arm.
            through(burst + 0.23)
            observed_hooks += 1
            controller.schedule_event_refresh(urgent=True)
            through(burst + 0.5)
    return counts


def measure_process_reads(root):
    from jrbar import process_registry

    reads = []

    def read(_runner):
        reads.append(None)
        return {2: process_registry.ProcessEntry(2, 1, 1.0, "synthetic-other")}

    with (
        patch.object(process_registry, "_table_cache", None),
        patch.object(process_registry, "_list_processes_uncached", read),
    ):
        process_registry.note_hook_payload(
            "claude", '{"session_id":"synthetic","hook_event_name":"SessionStart"}',
            state_dir=root / "registry", start_pid=100_000, start_pid_started=10.0,
        )
    return {"process_table_reads": len(reads)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cap-mib", type=int, choices=(8, 16, 32))
    parser.add_argument("--check-budget", action="store_true")
    parser.add_argument("--burst-only", action="store_true")
    args = parser.parse_args()
    if args.burst_only:
        print(json.dumps(measure_hook_bursts(), indent=2))
        return
    if args.cap_mib is not None and args.check_budget:
        parser.error("budget checks use the daemon's configured cache cap")

    if args.cap_mib is None:
        from jrbar import collector
        cap_bytes = collector.TRANSCRIPT_RECORDS_CACHE_MAX_BYTES
    else:
        cap_bytes = args.cap_mib * 1024 * 1024

    with tempfile.TemporaryDirectory(prefix="jrbar-count-") as directory:
        root = Path(directory)
        work = {**measure_transcripts(root, cap_bytes), **measure_hook_bursts(), **measure_process_reads(root)}
    receipt = {"workload": "real-shaped-counted", "workload_valid": True, "cache_cap_bytes": cap_bytes, "work": work}
    print(json.dumps(receipt, indent=2))
    if args.check_budget and (failures := validate_daemon_probe(receipt)):
        raise SystemExit("\n".join(failures))


if __name__ == "__main__":
    main()
