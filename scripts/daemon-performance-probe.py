#!/usr/bin/env python3
"""Measure the real core with synthetic hook sessions and two LED files.

The child runs a frozen copy of src, a temporary home, and the production
entry point. Hardware discovery is restricted to the fake volumes. Network,
Keychain, power assertions, HID and desktop automation are refused. CPU is
one core's process CPU, excluding startup. Tracing is a separate optional
mode because allocation tracing changes CPU and RSS. No installed app runs.

Use --app-idle for a hook burst and one usage refresh before a quiet window.
It supplies the same workspace report that the app sends, then leaves the
seeded sessions and their transcripts alone.
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import cProfile
import ctypes
import hashlib
import importlib
import json
import os
import resource
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import tracemalloc
from datetime import datetime, timedelta, timezone
from pathlib import Path


def session_identity(index: int) -> str:
    return f"00000000-0000-4000-8000-{index + 1:012d}"


def transcript_row(index: int, turn: int, stamp: datetime, project: Path) -> dict:
    return {"type": "assistant", "timestamp": stamp.isoformat(),
            "sessionId": session_identity(index), "cwd": str(project),
            "message": {"id": f"synthetic-{index}-{turn}", "role": "assistant",
                        "stop_reason": "end_turn",
                        "model": "claude-sonnet-4-5", "content": [{"type": "text", "text": "Synthetic work"}],
                        "usage": {"input_tokens": 100, "output_tokens": 20}}}


def process_resources() -> dict[str, int]:
    """Darwin's process counters, including all threads, without sudo."""
    class Usage(ctypes.Structure):
        _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
            (name, ctypes.c_uint64) for name in (
                "user_ns", "system_ns", "idle_wakeups", "interrupt_wakeups", "pageins",
                "wired_bytes", "rss_bytes", "footprint_bytes", "start", "exit",
                "child_user_ns", "child_system_ns", "child_idle_wakeups", "child_interrupt_wakeups",
                "child_pageins", "child_elapsed", "disk_bytes_read", "disk_bytes_written",
            )
        ]

    usage = Usage()
    library = ctypes.CDLL("/usr/lib/libproc.dylib")
    if library.proc_pid_rusage(os.getpid(), 2, ctypes.byref(usage)) != 0:
        raise OSError("proc_pid_rusage failed")
    return {name: int(getattr(usage, name)) for name, _ in Usage._fields_[1:]}


def child(root: Path, seconds: float, sessions: int, trace: bool, profile: bool = False,
          census: bool = False, mixed: bool = False, idle: bool = False, profile_main: bool = False,
          app_idle: bool = False, no_devices: bool = False, history_rows: int = 0,
          quiet_counters: bool = False, memory_timeline: bool = False, hook_bursts: bool = False) -> None:
    sys.path.insert(0, str(root / "src"))
    if trace:
        tracemalloc.start(1)
    if profile:
        import yappi

        yappi.set_clock_type("cpu")
    original_run = subprocess.Popen
    spawns = collections.Counter()
    blocked_spawns = collections.Counter()
    loop_waits = collections.Counter()
    wait_sources = collections.Counter()
    timer_registrations = collections.Counter()
    thread_starts = collections.Counter()
    startup_at = time.monotonic()
    startup_disk_start = process_resources()["disk_bytes_written"]

    original_thread_start = threading.Thread.start

    def counted_thread_start(thread):
        result = original_thread_start(thread)
        thread_starts[thread.name.split(" ", 1)[-1]] += 1
        return result

    threading.Thread.start = counted_thread_start

    def guarded_popen(args, *rest, **kwargs):
        executable = Path(args[0] if isinstance(args, (list, tuple)) else args).name
        if executable in {"security", "osascript", "caffeinate", "pmset", "ioreg", "hidutil", "sudo"}:
            blocked_spawns[executable] += 1
            raise OSError("hardware and account probes are disabled in the synthetic workload")
        process = original_run(args, *rest, **kwargs)
        spawns[executable] += 1
        return process

    subprocess.Popen = guarded_popen

    def audit(event, args):
        if event == "socket.connect" and args[0].family != socket.AF_UNIX:
            raise OSError("network is disabled in the synthetic workload")

    sys.addaudithook(audit)
    from jrbar import core_runtime
    from jrbar.accessibility_display import AccessibilityDisplayPreferences
    from jrbar.cli_entry import jrbar_main
    from jrbar.core_auth import CoreAuthority, auth_proof

    if history_rows and not memory_timeline:
        # The explicit 30-day request is the only history job in this run.
        core_runtime._usage_history_warm_later = lambda _controller: None

    controller_name = "daemon_controller" if (root / "src/jrbar/daemon_controller.py").exists() else "status_bar_legacy"
    controller_module = importlib.import_module("jrbar." + controller_name)
    from jrbar import _status_bar_production, device_inventory
    from jrbar.battery import BatterySnapshot
    from jrbar.battery_runtime import BatteryObservationService
    from jrbar.device_writer import discover_devices

    battery = BatterySnapshot(percent=60, is_plugged=True)
    _status_bar_production.BatteryObservationService = lambda: BatteryObservationService(reader=lambda **_: battery)
    device_inventory.inventory_mounts = lambda **_: ()

    secret = secrets.token_bytes(32) if app_idle else None
    if app_idle:
        core_runtime.authority_from_process = lambda **_: CoreAuthority(secret)

    if mixed or app_idle:
        from jrbar.settings import default_settings_path

        settings_path = default_settings_path()
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings = {"transcript_monitoring": {"claude": mixed}}
        if app_idle:
            settings["agent_keep_awake_enabled"] = False
        settings_path.write_text(json.dumps(settings))

    volumes = root / "Volumes"
    volumes.mkdir()
    devices = () if no_devices else (("SidePulsePro", 8), ("SidePulseDot", 2))
    for name, count in devices:
        volume = volumes / name
        volume.mkdir(parents=True)
        (volume / "LEDS.LED").write_text("off\n")
        (volume / "STATUS.TXT").write_text(f"led_count={count}\n")
    controller_module.discover_devices = lambda **_: discover_devices(mount_root=volumes)
    controller_module.MOUNT_ROOT = volumes
    controller_module.sleep_helper_installed = lambda: False
    controller_module.refresh_accessibility_display_preferences = lambda *_: AccessibilityDisplayPreferences()
    # The pad is outside this workload. Never enumerate the owner's HID bus.
    from jrbar.application_composition import compose_status_bar_application

    compose_status_bar_application()
    cls = core_runtime.build_headless_controller_class()
    cls._core_deck_probe_now = lambda self: None
    census_seconds = collections.Counter()
    census_calls = collections.Counter()
    live_thread_names = []

    def thread_cpu():
        class Info(ctypes.Structure):
            _fields_ = [("user", ctypes.c_uint64), ("system", ctypes.c_uint64)] + [
                (name, ctypes.c_int32) for name in ("usage", "policy", "state", "flags", "sleep", "curpri", "pri", "maxpri")
            ] + [("name", ctypes.c_char * 64)]

        lib = ctypes.CDLL("/usr/lib/libproc.dylib")
        lib.proc_pidinfo.restype = ctypes.c_int
        lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        ids = (ctypes.c_uint64 * 1024)()
        count = lib.proc_pidinfo(os.getpid(), 6, 0, ids, ctypes.sizeof(ids)) // 8
        names = {thread.native_id: thread.name for thread in threading.enumerate()}
        result = {}
        for identity in ids[:count]:
            info = Info()
            if lib.proc_pidinfo(os.getpid(), 5, identity, ctypes.byref(info), ctypes.sizeof(info)) == ctypes.sizeof(info):
                result[identity] = {"name": names.get(identity) or bytes(info.name).decode(errors="replace"),
                    "seconds": (info.user + info.system) / 1e9}
        return result

    def measure(target, name, label):
        original = getattr(target, name)

        def measured(*args, **kwargs):
            before = time.thread_time()
            try:
                return original(*args, **kwargs)
            finally:
                census_seconds[label] += time.thread_time() - before
                census_calls[label] += 1

        setattr(target, name, measured)

    if census:
        for name, label in (("refresh_", "refresh"), ("_execute_hardware_write_command", "hardware"),
                ("_core_build_state", "state_projection"), ("_core_build_lights", "lights_projection"),
                ("coreHousekeepingTick_", "housekeeping"), ("_observe_refresh_state", "admission"),
                ("coreVisualExpiry_", "visual_expiry"), ("coreLinkedSyncTick_", "linked_tick"),
                ("coreSettingsRecovery_", "settings_recovery"), ("coreDeckProbeTick_", "deck_probe"),
                ("ingest_transcript_fallback", "transcript_request"),
                ("applyTranscriptFallbackBatch_", "transcript_initial_replay"),
                ("applyTranscriptReplayChunk_", "transcript_chunk")):
            if hasattr(cls, name):
                measure(cls, name, label)
        from jrbar import core_server, hook_ingress, ipc, process_registry
        from jrbar.collector import AgentMonitor
        from jrbar.core_server import CoreServer
        from jrbar.daemon_loop import application
        from jrbar.hook_ingress import AppOwnedHookIngressProcessor, HookIngressService
        from jrbar.transcript_runtime import TranscriptFallbackService

        measure(process_registry, "_list_processes_uncached", "process_table")
        measure(CoreServer, "_encode", "server_encoding")
        measure(CoreServer, "_fan_out", "server_delivery")
        measure(HookIngressService, "_handle_connection", "hook_connection")
        measure(AppOwnedHookIngressProcessor, "__call__", "hook_processing")
        measure(AgentMonitor, "_cached_transcript_records", "transcript_cache")
        measure(TranscriptFallbackService, "_scan", "transcript_scan")
        for listener in (core_server, hook_ingress, ipc):
            measure(listener, "_accept_one", "listener_select")
        condition = application().condition
        original_wait = condition.wait
        original_condition_wait = threading.Condition.wait
        add_timer = application().add_timer

        def count_wait(condition, timeout=None):
            notified = original_condition_wait(condition, timeout)
            thread = threading.current_thread().name.split(" ", 1)[-1]
            wait_sources[f"{thread} {'notified' if notified else 'timeout'}"] += 1
            return notified

        def count_timer(timer):
            if timer.valid and not timer.registered:
                feature = getattr(timer.userInfo(), "value", None)
                label = timer.selector if feature is None else f"{timer.selector}{feature}"
                timer_registrations[label] += 1
            return add_timer(timer)

        threading.Condition.wait = count_wait
        application().add_timer = count_timer

        def count_loop_wait(timeout=None):
            notified = original_wait(timeout)
            loop_waits["notified" if notified else "deadline"] += 1
            return notified

        condition.wait = count_loop_wait
    holder = []
    agents = []

    class Allocation:
        def init(self):
            result = cls.alloc().init()
            result._accessibility_display_preferences = AccessibilityDisplayPreferences()
            holder.append(result)
            return result

    class Factory:
        @staticmethod
        def alloc():
            return Allocation()

    core_runtime.build_headless_controller_class = lambda: Factory
    stop = threading.Event()

    def sample():
        from jrbar.hook_ingress_protocol import HookIngressRequest, submit_hook_ingress
        from jrbar.memory_probe import resident_bytes
        from jrbar.process_registry import ProcessEntry, process_start_epoch, record_agent_process
        from jrbar.state_paths import default_state_dir

        sock = root / "core.sock"
        deadline = time.monotonic() + 120
        while not sock.exists():
            if time.monotonic() >= deadline:
                raise RuntimeError("core did not start")
            stop.wait(0.05)
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.connect(str(sock))
        client.settimeout(0.2)

        def seed_sessions():
            for index in range(sessions):
                # EOF also stops the stand-in if the benchmark hits its
                # subprocess deadline before the daemon can clean up.
                agent = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                agents.append(agent)
                record_agent_process("claude", session_identity(index),
                    ProcessEntry(agent.pid, os.getpid(), process_start_epoch(agent.pid), sys.executable),
                    cwd=str(root / "project"))
                if mixed or app_idle:
                    transcript = root / "home/.claude/projects/probe" / f"{session_identity(index)}.jsonl"
                    transcript.parent.mkdir(parents=True, exist_ok=True)
                    stamp = datetime.now(timezone.utc) - timedelta(hours=1)
                    with transcript.open("w") as stream:
                        for turn in range(history_rows or 500):
                            at = stamp - timedelta(minutes=4 * turn) if history_rows else stamp
                            stream.write(json.dumps(transcript_row(index, -turn - 1, at, root / "project")) + "\n")

        def send(name, args):
            body = {"t": "command", "v": 1, "id": "probe-" + name, "name": name, "args": args}
            client.sendall(json.dumps(body).encode() + b"\n")

        def submit(event, index):
            identity = session_identity(index)
            transcript = root / "home/.claude/projects/probe" / f"{identity}.jsonl"
            payload = json.dumps({"hook_event_name": event, "session_id": identity,
                                  "cwd": str(root / "project"), "tool_name": "Read",
                                  **({"transcript_path": str(transcript)} if mixed or app_idle else {})})
            request = HookIngressRequest("claude", str(default_state_dir() / "claude.jsonl"), payload)
            disposition = (
                submit_hook_ingress(request, timeout_seconds=1.0)
                if memory_timeline else submit_hook_ingress(request)
            )
            admissions[str(disposition)] += 1
        if not app_idle:
            seed_sessions()
        messages = collections.Counter()
        sizes = collections.Counter()
        pending = b""
        first_state_seconds = None
        startup_disk_bytes = None
        app_replies = set()
        provider_usage_requested = False
        history_requested = False
        history_records = None
        traffic_started = None
        memory_stages = {}

        def save_vmmap(label):
            path = root / f"forced-history-{label}.vmmap"
            memory_stages[label] = {"monotonic": time.monotonic(), **process_resources(),
                                    "trace_overhead_bytes": tracemalloc.get_tracemalloc_memory() if trace else 0}
            with path.open("w") as output:
                subprocess.run(
                    ["/usr/bin/vmmap", "--summary", str(os.getpid())], stdout=output,
                    stderr=subprocess.STDOUT, timeout=20, check=True,
                )
        rss = []
        latency = []
        heap = []
        peak_allocations = None
        peak_rss = 0
        start = time.monotonic()
        cpu_start = resource.getrusage(resource.RUSAGE_SELF)
        next_hook = start
        next_probe = start
        round_number = 0
        profiling_started = False
        census_started = False
        census_thread_start = {}
        spawn_start = spawns.copy()
        blocked_start = blocked_spawns.copy()
        threads_start = thread_starts.copy()
        admissions = collections.Counter()
        measured_admissions = collections.Counter()
        session_counts = []
        errors = []
        resource_start = process_resources()
        resource_samples = []
        transcript_rows = sessions * (history_rows or 500) if mixed or app_idle else 0
        worker_hooks = 0
        warmup = 30
        end = start + warmup + seconds
        if memory_timeline:
            end += 120.0
        quiet_started = None
        pending_post_tool_at = None
        while time.monotonic() < end:
            now = time.monotonic()
            measured = now >= start + warmup
            if quiet_counters and measured:
                # During the measured minute the sampling client wakes
                # only for a daemon frame or the end of the window.
                if quiet_started is None:
                    quiet_started = now
                    cpu_start = resource.getrusage(resource.RUSAGE_SELF)
                    resource_start = process_resources()
                    rss.append(resident_bytes())
                    resource_samples.append(resource_start)
                    spawn_start = spawns.copy()
                    blocked_start = blocked_spawns.copy()
                    threads_start = thread_starts.copy()
                client.settimeout(max(0.001, end - now))
            if profile and measured and not profiling_started:
                yappi.start(builtins=True, profile_threads=True)
                profiling_started = True
            if census and measured and not census_started:
                census_seconds.clear()
                census_calls.clear()
                loop_waits.clear()
                wait_sources.clear()
                timer_registrations.clear()
                census_started = True
                census_thread_start = thread_cpu()
            if now >= next_hook and (not hook_bursts or (
                first_state_seconds is not None and now < end - 0.4
            )):
                timeline_traffic = (
                    memory_timeline and traffic_started is not None
                    and not history_requested and now - traffic_started < seconds
                )
                for index in range(sessions if hook_bursts or timeline_traffic or not idle else 0):
                    if hook_bursts:
                        before = admissions.copy()
                        submit("PreToolUse", index)
                        if measured:
                            measured_admissions.update(admissions - before)
                        continue
                    event = ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")[round_number % 4]
                    session_id = session_identity(index)
                    transcript = root / "home/.claude/projects/probe" / f"{session_id}.jsonl"
                    if mixed or timeline_traffic:
                        transcript.parent.mkdir(parents=True, exist_ok=True)
                        row = transcript_row(index, round_number, datetime.now(timezone.utc), root / "project")
                        with transcript.open("a") as stream:
                            stream.write(json.dumps(row) + "\n")
                        transcript_rows += 1
                    submit(event, index)
                    if mixed:
                        payload = json.dumps({"hook_event_name": "SubagentStop" if round_number % 4 == 3 else "SubagentStart",
                                              "session_id": session_id, "agent_id": f"worker-{index}",
                                              "cwd": str(root / "project"), "agent_type": "Explore"})
                        disposition = submit_hook_ingress(HookIngressRequest("claude", str(default_state_dir() / "claude.jsonl"), payload))
                        admissions[str(disposition)] += 1
                        worker_hooks += 1
                round_number += 1
                next_hook = now + (1 if hook_bursts else 5)
                if hook_bursts:
                    pending_post_tool_at = time.monotonic() + 0.080
            if pending_post_tool_at is not None and now >= pending_post_tool_at:
                pending_post_tool_at = None
                before = admissions.copy()
                for index in range(sessions):
                    submit("PostToolUse", index)
                if measured:
                    measured_admissions.update(admissions - before)
            if (memory_timeline and not history_requested and traffic_started is not None
                    and now - traffic_started >= seconds):
                service = getattr(holder[0], "_core_usage_history_service", None)
                with service._state_lock if service is not None else contextlib.nullcontext():
                    entry = service._entries.get(("claude", 30)) if service is not None else None
                    if entry is None or entry.inflight is None:
                        if entry is not None:
                            del service._entries[("claude", 30)]
                        history_requested = True
                if history_requested:
                    save_vmmap("working")
                    send("usage_history", {"provider": "claude", "range": "30d"})
            if now >= next_probe and not (quiet_counters and measured):
                if measured:
                    resource_samples.append(process_resources())
                    reading = resident_bytes()
                    rss.append(reading)
                    if trace:
                        heap.append(tracemalloc.get_traced_memory()[0])
                        if not memory_timeline and reading and reading > peak_rss:
                            peak_rss = reading
                            snapshot = tracemalloc.take_snapshot()
                            snapshot.dump(str(root / "peak-tracemalloc.snapshot"))
                            peak_allocations = {
                                "sampled_rss_mb": reading / 1048576,
                                "seconds_into_measurement": now - start - warmup,
                                "tracer_overhead_mb": tracemalloc.get_tracemalloc_memory() / 1048576,
                                "top_lines": [
                                    {"location": str(stat.traceback[0]).replace(str(root), "<probe>"),
                                     "bytes": stat.size, "allocations": stat.count}
                                    for stat in snapshot.statistics("lineno")[:25]
                                ],
                            }
                            del snapshot
                posted = time.monotonic()
                done = threading.Event()

                def pong(_=None, sent=posted, counted=measured, completed=done):
                    if counted:
                        latency.append((time.monotonic() - sent) * 1000)
                    completed.set()

                box = core_runtime.CoreCallableBox(pong)
                holder[0].performSelectorOnMainThread_withObject_waitUntilDone_("runCoreCallable:", box, False)
                next_probe = now + 1
            if not measured:
                resource_start = process_resources()
                cpu_start = resource.getrusage(resource.RUSAGE_SELF)
                spawn_start = spawns.copy()
                blocked_start = blocked_spawns.copy()
                threads_start = thread_starts.copy()
            if pending_post_tool_at is not None:
                client.settimeout(max(0.001, pending_post_tool_at - time.monotonic()))
            elif hook_bursts:
                client.settimeout(0.2)
            try:
                pending += client.recv(1024 * 1024)
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    frame = json.loads(line)
                    if frame.get("t") == "hello" and "state_slices" in frame.get("capabilities", []):
                        send("subscribe", {"state_slices": True})
                        if app_idle:
                            send("auth", {"proof": auth_proof(secret, frame["auth"]["nonce"])})
                            send("environment", {"event": "snapshot", "display_asleep": False,
                                 "session_active": True, "accessibility": {
                                     field: False for field in AccessibilityDisplayPreferences.__dataclass_fields__
                                 }})
                    if frame.get("t") == "state":
                        if first_state_seconds is None:
                            first_state_seconds = time.monotonic() - startup_at
                            startup_disk_bytes = process_resources()["disk_bytes_written"] - startup_disk_start
                            if app_idle:
                                if memory_timeline:
                                    save_vmmap("start")
                                seed_sessions()
                                for event in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"):
                                    for index in range(sessions):
                                        submit(event, index)
                                if memory_timeline:
                                    traffic_started = time.monotonic()
                        session_counts.append(len(frame.get("sessions", [])))
                    elif frame.get("t") == "state_delta" and "sessions" in frame.get("slices", {}):
                        roster = frame["slices"]["sessions"]
                        session_counts.append(len(roster.get("order", roster.get("value") or [])))
                    if frame.get("t") == "reply" and frame.get("ok") is False:
                        errors.append(frame.get("error"))
                    elif frame.get("t") == "reply" and app_idle:
                        app_replies.add(frame.get("id"))
                        if "probe-environment" in app_replies and not provider_usage_requested:
                            provider_usage_requested = True
                            send("refresh_usage", {"providers": ["claude"]})
                        if (history_rows and not memory_timeline and frame.get("id") == "probe-refresh_usage"
                                and not history_requested):
                            history_requested = True
                            save_vmmap("before")
                            send("usage_history", {"provider": "claude", "range": "30d"})
                        if frame.get("id") == "probe-usage_history" and history_records is None:
                            document = frame.get("result") or {}
                            if not document.get("pending") and not document.get("partial") and not document.get("stale"):
                                history_records = document.get("records")
                                save_vmmap("after")
                    if (history_rows and history_records is None and frame.get("t") == "event"
                            and frame.get("kind") == "usage_history_ready"):
                        send("usage_history", {"provider": "claude", "range": "30d", "observe": True})
                    if frame.get("t") == "log" and "failed" in str(frame.get("message", "")).lower():
                        errors.append(str(frame.get("message"))[:200])
                    if measured:
                        kind = frame.get("t", "unknown")
                        messages[kind] += 1
                        sizes[kind] += len(line) + 1
            except TimeoutError:
                pass
            if memory_timeline and history_records is not None:
                break
        cpu_end = resource.getrusage(resource.RUSAGE_SELF)
        resource_end = process_resources()
        if quiet_started is not None:
            rss.append(resident_bytes())
            resource_samples.append(resource_end)
        measured_seconds = seconds if quiet_started is None else time.monotonic() - quiet_started
        if memory_timeline:
            measured_seconds = time.monotonic() - start - warmup
            if trace:
                snapshot = tracemalloc.take_snapshot()
                peak_allocations = {
                    "tracer_overhead_mb": tracemalloc.get_tracemalloc_memory() / 1048576,
                    "top_lines": [
                        {"location": str(stat.traceback[0]).replace(str(root), "<probe>"),
                         "bytes": stat.size, "allocations": stat.count}
                        for stat in snapshot.statistics("lineno")[:30]
                    ],
                }
        transcript_monitor = getattr(holder[0], "transcript_monitor", None)
        transcript_records = sum(len(entry.records) for entry in
            getattr(transcript_monitor, "_transcript_records_cache", {}).values())
        cpu_seconds = cpu_end.ru_utime + cpu_end.ru_stime - cpu_start.ru_utime - cpu_start.ru_stime
        loaded = sorted(name for name in sys.modules if name.split(".")[0] in {"AppKit", "Foundation", "WebKit", "Quartz", "objc"})
        dyld = ctypes.CDLL(None)
        dyld._dyld_image_count.restype = ctypes.c_uint32
        dyld._dyld_get_image_name.argtypes = [ctypes.c_uint32]
        dyld._dyld_get_image_name.restype = ctypes.c_char_p
        framework_images = [dyld._dyld_get_image_name(index).decode() for index in range(dyld._dyld_image_count())
            if any(name in (dyld._dyld_get_image_name(index) or b"") for name in (b"/AppKit.framework/", b"/WebKit.framework/"))]
        maximum_sessions = max(session_counts, default=0)
        if app_idle:
            workload_valid = (
                {"probe-auth", "probe-environment", "probe-refresh_usage"} <= app_replies
                and first_state_seconds is not None and maximum_sessions >= sessions
                and admissions == ({"HookIngressDisposition.ACCEPTED": (
                    sessions * 4 + transcript_rows - sessions * history_rows
                    if memory_timeline else sessions * (4 + round_number * 2 if hook_bursts else 4)
                )} if sessions else {})
            )
        elif idle:
            workload_valid = not admissions
        else:
            workload_valid = (
                maximum_sessions >= sessions * (2 if mixed else 1)
                and set(admissions) == {"HookIngressDisposition.ACCEPTED"}
                and (not mixed or transcript_records > 0)
            )
        if census:
            live_thread_names[:] = sorted(thread.name for thread in threading.enumerate())
        report = {"duration_seconds": seconds, "sessions": sessions, "tracing": trace,
                  "profiling": profile or profile_main or bool(history_rows),
                  "quiet_counters": quiet_counters, "measured_seconds": measured_seconds,
                  "memory_timeline": memory_timeline,
                  "memory_stages": memory_stages,
                  "forced_history_records": history_records,
                  "thread_creations_per_minute": sum((thread_starts - threads_start).values()) * 60 / measured_seconds,
                  "thread_creations": dict(thread_starts - threads_start),
                  "native_threads_at_end": len(thread_cpu()),
                  "cpu_percent": 100 * cpu_seconds / measured_seconds, "cpu_seconds": cpu_seconds,
                  "cpu_seconds_per_minute": cpu_seconds * 60 / measured_seconds,
                  "startup_disk_bytes_written": startup_disk_bytes,
                  "startup_fixture": "empty-synthetic-home",
                  "disk_bytes_written_per_minute": (
                      (resource_end["disk_bytes_written"] - resource_start["disk_bytes_written"])
                      * 60 / measured_seconds
                  ),
                  "wakeups_per_minute": {key: (resource_end[key] - resource_start[key]) * 60 / measured_seconds
                      for key in ("idle_wakeups", "interrupt_wakeups")},
                  "footprint_max_mb": max((row["footprint_bytes"] for row in resource_samples), default=0) / 1048576,
                  "workload": "hook-bursts" if hook_bursts else (
                      "app-idle" if app_idle else ("idle" if idle else ("transcripts-and-workers" if mixed else "hooks"))
                  ),
                  "transcript_rows_written": transcript_rows, "worker_hooks": worker_hooks,
                  "transcript_records_cached": transcript_records,
                  "rss_mean_mb": sum(x for x in rss if x) / len(rss) / 1048576,
                  "rss_max_mb": max(x for x in rss if x) / 1048576,
                  "rss_process_peak_mib": cpu_end.ru_maxrss / 1048576,
                  "heap_max_mb": max(heap) / 1048576 if heap else None,
                  "peak_allocations": peak_allocations,
                  "messages_per_minute": {key: value * 60 / measured_seconds for key, value in messages.items()},
                  "bytes_per_minute": {key: value * 60 / measured_seconds for key, value in sizes.items()},
                  "loop_max_ms": max(latency, default=None), "loop_samples": len(latency),
                  "loop_over_250ms": sum(x > 250 for x in latency), "framework_modules": loaded,
                  "hook_admissions": dict(admissions), "max_visible_sessions": maximum_sessions,
                  "measured_hook_admissions": dict(measured_admissions),
                  "python_threads_at_end": live_thread_names,
                  "errors": errors, "source_sha256": (root / "source-sha256.txt").read_text().strip(),
                  "spawn_counts": dict(spawns - spawn_start), "framework_images": framework_images,
                  "blocked_probe_attempts": dict(blocked_spawns - blocked_start),
                  "startup_ready_seconds": holder[0]._core_ready_at - startup_at,
                  "first_state_seconds": first_state_seconds,
                  "app_replies": sorted(app_replies),
                  "loop_waits": dict(loop_waits) if census else None,
                  "thread_waits": dict(wait_sources) if census else None,
                  "timer_registrations": dict(timer_registrations) if census else None,
                  "performance": holder[0]._core_performance_document(),
                  "cpu_census": {key: {"seconds": value, "calls": census_calls[key]}
                    for key, value in census_seconds.items()} if census else None,
                  "cpu_threads": [{"name": value["name"], "seconds": value["seconds"] - census_thread_start.get(key, {}).get("seconds", 0)}
                    for key, value in thread_cpu().items()] if census else None,
                  "source_commit": (root / "revision.txt").read_text().strip(),
                  "workload_valid": not errors and workload_valid and (
                      history_rows == 0 or history_records == transcript_rows
                  )}
        (root / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        client.close()
        os.kill(os.getpid(), signal.SIGTERM)

    def sampling_thread():
        try:
            sample()
        except BaseException:
            import traceback
            (root / "probe-error.txt").write_text(traceback.format_exc())
            os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=sampling_thread, name="synthetic-workload", daemon=True).start()
    main_profiler = cProfile.Profile() if profile_main else None
    if main_profiler is not None:
        main_profiler.enable()
    try:
        raise SystemExit(jrbar_main(["core", "--socket", str(root / "core.sock")]))
    finally:
        if main_profiler is not None:
            main_profiler.disable()
            main_profiler.dump_stats(str(root / "main-profile.pstats"))
        for agent in agents:
            agent.stdin.close()
        for agent in agents:
            agent.wait(timeout=3)
        if profile:
            yappi.stop()
            yappi.get_func_stats().save(str(root / "profile.pstats"), type="pstat")
            (root / "profile-threads.json").write_text(json.dumps([
                {"name": thread.name, "cpu_seconds": thread.ttot, "schedules": thread.sched_count}
                for thread in yappi.get_thread_stats()
            ], indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seconds", type=float, default=600)
    parser.add_argument("--sessions", type=int, choices=(0, 3, 4, 5, 6), default=3)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--profile", action="store_true", help="separate CPU profile run; not a timing receipt")
    parser.add_argument("--census", action="store_true", help="record thread CPU per controller job")
    parser.add_argument("--profile-main", action="store_true", help="separate main-thread cProfile run")
    parser.add_argument("--mixed", action="store_true", help="append transcripts and run one worker per session")
    workload = parser.add_mutually_exclusive_group()
    workload.add_argument("--idle", action="store_true", help="leave the daemon idle after startup")
    workload.add_argument("--app-idle", action="store_true", help="seed sessions and report workspace facts once, then idle")
    parser.add_argument("--no-devices", action="store_true", help="leave both synthetic LED devices disconnected")
    parser.add_argument("--history-rows", type=int, default=0, help="force a 30-day scan with this many rows per session")
    parser.add_argument("--in-process-history", action="store_true", help="use the daemon's history rollback setting")
    parser.add_argument("--quiet-counters", action="store_true", help="sample counters at the idle window boundaries")
    parser.add_argument("--memory-timeline", action="store_true", help="measure start, working memory, and a final history request")
    parser.add_argument("--hook-bursts", action="store_true", help="send a synthetic tool pair per second and session")
    parser.add_argument("--check-budget", action="store_true", help="check the synthetic CPU, memory, disk, wakeup and stall limits")
    parser.add_argument("--source", type=Path, help="replay a frozen src directory from an earlier run")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.app_idle and args.mixed:
        parser.error("--app-idle and --mixed are separate workloads")
    if args.history_rows < 0 or (args.history_rows and not args.app_idle):
        parser.error("--history-rows requires --app-idle and a positive count")
    if args.quiet_counters and (not args.app_idle or args.history_rows or args.trace or args.check_budget):
        parser.error("--quiet-counters measures app idle alone without a timed ping budget")
    if args.memory_timeline and (not args.app_idle or not args.history_rows or args.check_budget or args.seconds < 30):
        parser.error("--memory-timeline needs app-idle, seeded history rows and at least 30 seconds")
    if args.hook_bursts and (not args.app_idle or not args.sessions or args.quiet_counters or args.memory_timeline):
        parser.error("--hook-bursts needs the app workload with regular counter sampling")
    root = args.output.resolve()
    if args.child:
        child(root, args.seconds, args.sessions, args.trace, args.profile, args.census,
              args.mixed, args.idle or args.app_idle, args.profile_main, args.app_idle,
              args.no_devices, args.history_rows, args.quiet_counters, args.memory_timeline, args.hook_bursts)
        return
    ingress = root / "state/jrbar/hook-ingress.sock"
    if len(os.fsencode(ingress)) >= 104:
        parser.error("output path is too long for Darwin Unix sockets; choose a shorter path")
    root.mkdir(parents=True, exist_ok=False)
    repo = Path(__file__).resolve().parents[1]
    shutil.copytree(args.source or repo / "src", root / "src", ignore=shutil.ignore_patterns("__pycache__"))
    digest = hashlib.sha256()
    for path in sorted((root / "src").rglob("*.py")):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    (root / "source-sha256.txt").write_text(digest.hexdigest() + "\n")
    prior_revision = args.source.parent / "revision.txt" if args.source else None
    revision = prior_revision.read_text() if prior_revision and prior_revision.exists() else subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True)
    (root / "revision.txt").write_text(revision)
    env = os.environ.copy()
    for key in list(env):
        if key.startswith(("JRBAR_", "SIDEPULSE_")) or key in {"CODEX_HOME", "CLAUDE_CONFIG_DIR", "PYTEST_CURRENT_TEST"}:
            env.pop(key)
    for key, directory in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"), ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache")):
        (root / directory).mkdir()
        env[key] = str(root / directory)
    env.update(
        JRBAR_TESTING="1", JRBAR_STATE_DIR=str(root / "state"),
        PYTHONPATH=str(root / "src"), PYTHONDONTWRITEBYTECODE="1",
    )
    if args.in_process_history:
        env["JRBAR_USAGE_INDEX_IN_PROCESS"] = "1"
    shutil.copyfile(__file__, root / "probe.py")
    command = [
        sys.executable, "-B", "-X", "importtime", str(root / "probe.py"), str(root),
        "--child", "--seconds", str(args.seconds), "--sessions", str(args.sessions),
    ]
    if args.trace:
        command.append("--trace")
    if args.profile:
        command.append("--profile")
    if args.census:
        command.append("--census")
    for enabled, flag in ((args.mixed, "--mixed"), (args.idle, "--idle"), (args.app_idle, "--app-idle"),
                          (args.profile_main, "--profile-main"), (args.no_devices, "--no-devices"),
                          (args.quiet_counters, "--quiet-counters"), (args.memory_timeline, "--memory-timeline")):
        if enabled:
            command.append(flag)
    if args.history_rows:
        command.extend(("--history-rows", str(args.history_rows)))
    if args.hook_bursts:
        command.append("--hook-bursts")
    with (root / "stdout.log").open("w") as out, (root / "importtime.log").open("w") as err:
        result = subprocess.run(command, env=env, stdout=out, stderr=err,
                                timeout=args.seconds + (300 if args.memory_timeline else 180), check=False)
    if result.returncode != 0 or not (root / "report.json").exists():
        raise SystemExit(f"probe failed ({result.returncode}); inspect {root}")
    report = (root / "report.json").read_text()
    if not json.loads(report)["workload_valid"]:
        raise SystemExit(f"probe workload failed; inspect {root / 'report.json'}")
    print(report)
    if args.check_budget:
        from verify_performance_budget import validate_daemon_probe

        failures = validate_daemon_probe(json.loads(report))
        if failures:
            raise SystemExit("probe budget failed: " + "; ".join(failures))
        print("Synthetic daemon probe budget passed")


if __name__ == "__main__":
    main()
