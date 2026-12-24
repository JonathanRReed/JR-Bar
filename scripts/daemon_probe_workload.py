"""Private, synthetic active-agent workload for daemon-performance-probe.py."""
from __future__ import annotations

import collections
import json
import os
import socket
import sqlite3
import statistics
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

# The archive drives directory inventory. Recent files drive transcript parsing.
# Keep the archive sparse and outside index retention so setup stays bounded.
DEFAULT_SHAPE = {
    "claude_files": 8317, "codex_files": 66, "grok_files": 76,
    "recent_claude": 24, "recent_codex": 12, "recent_bytes": 600_000,
    "active": 10, "registry_claude": 899, "registry_codex": 416,
    "append_bytes_per_second": 48_000, "appends_per_hook": 4, "hooks_per_second": 1,
    "t3_threads": 512, "t3_visible_threads": 64, "t3_runs_per_thread": 12, "clients": 2,
    "poll_seconds": 15, "finished_sessions": 1,
}

_TRANSCRIPTS = {
    "claude": ("home/.claude/projects", "claude_files", "recent_claude"),
    "codex": ("home/.codex/sessions", "codex_files", "recent_codex"),
    "grok": ("home/.grok/sessions", "grok_files", None),
}


class ReplayProgress:
    """Wait for records the daemon has applied to its transcript watermark."""

    def __init__(self):
        self._condition = threading.Condition()
        self._watermark = float("-inf")
        self._advances = 0

    @property
    def advances(self):
        with self._condition:
            return self._advances

    def observe(self, stamp):
        with self._condition:
            if stamp > self._watermark:
                self._watermark = stamp
                self._advances += 1
                self._condition.notify_all()

    def wait_through(self, stamp, *, timeout):
        with self._condition:
            return self._condition.wait_for(lambda: self._watermark >= stamp, timeout)


def transcript_path(root, provider, index):
    folder, _, _ = _TRANSCRIPTS[provider]
    filename = "updates.jsonl" if provider == "grok" else f"{identity(index)}.jsonl"
    return root / folder / f"project-{index // (1 if provider == 'grok' else 20):04d}" / filename


def identity(index):
    return f"00000000-0000-4000-8000-{index + 1:012d}"


def _line(row):
    return json.dumps(row, separators=(",", ":")).encode() + b"\n"


def _transcript_rows(provider, index, ordinal, stamp, text, project):
    if provider == "claude":
        if ordinal % 6 != 0:
            return _line({"type": "user", "timestamp": stamp, "sessionId": identity(index),
                          "cwd": str(project), "sourceToolAssistantUUID": f"synthetic-{index}-{ordinal}",
                          "message": {"role": "user", "content": [
                              {"type": "tool_result", "tool_use_id": f"tool-{ordinal}", "content": text},
                          ]}})
        return _line({"type": "assistant", "timestamp": stamp, "sessionId": identity(index),
                      "cwd": str(project), "message": {"id": f"synthetic-{index}-{ordinal}",
                      "role": "assistant", "stop_reason": "end_turn", "model": "claude-sonnet-4-5",
                      "content": [{"type": "text", "text": "Synthetic work"}],
                      "usage": {"input_tokens": 100, "output_tokens": 20}}})
    return _line({"timestamp": stamp, "type": "response_item", "payload": {
        "type": "function_call_output", "call_id": f"call-{ordinal}", "output": text}})


def prepare(root, shape):
    recent = datetime.now(timezone.utc) - timedelta(minutes=2)
    old = (recent - timedelta(days=460)).timestamp()
    project = root / "project"
    project.mkdir()
    for provider, (_, total_key, recent_key) in _TRANSCRIPTS.items():
        for index in range(shape[total_key]):
            path = transcript_path(root, provider, index)
            path.parent.mkdir(parents=True, exist_ok=True)
            if recent_key and index < shape[recent_key]:
                finished = recent - timedelta(seconds=index)
                stamp = finished.isoformat()
                with path.open("wb") as stream:
                    if provider == "codex":
                        stream.write(_line({"timestamp": stamp, "type": "session_meta", "payload": {
                            "id": identity(index), "cwd": str(project), "timestamp": stamp,
                            "originator": "codex_cli_rs", "source": "cli"}}))
                    for row in range(500):
                        at = (finished - timedelta(seconds=(499 - row) / 5)).isoformat()
                        stream.write(_transcript_rows(provider, index, row, at,
                                                     "x" * (shape["recent_bytes"] // 500), project))
                os.utime(path, (recent.timestamp() - index,) * 2)
            else:
                with path.open("wb") as stream:
                    stream.truncate(600_000)
                os.utime(path, (old, old))
    config = root / "config/jrbar"
    config.mkdir()
    (config / "settings.json").write_bytes(_line({
        "agent_keep_awake_enabled": False,
        "transcript_monitoring": {"claude": True, "codex": True},
    }))
    (config / "integrations.json").write_bytes(_line({"t3code_enabled": True}))
    _prepare_t3(root, shape, recent)


def seed_finished(path, count):
    """Leave the restore file of a daemon that ran all day: sessions and
    workers that ended one to twenty hours ago, still inside retention."""
    from jrbar.collector import LiveAgentMonitor, _default_clock_sample
    from jrbar.models import HookEvent

    now = _default_clock_sample()
    clock = [now]
    monitor = LiveAgentMonitor(clock_sampler=lambda: clock[0], latest_state_path=None)
    for index in range(count):
        age = 3_900 + (count - index) * 68_000 / count
        clock[0] = replace(now, wall_epoch=now.wall_epoch - age,
                           monotonic_seconds=max(0.0, now.monotonic_seconds - age))
        head = identity(500_000 + index // 5)
        raw = {"hook_event_name": "Stop", "session_id": head, "cwd": "/synthetic/project"}
        if index % 5:
            raw.update(hook_event_name="SubagentStop", agent_id=f"worker-{index}", agent_type="Explore")
        monitor.ingest_record(HookEvent(
            "claude", datetime.fromtimestamp(clock[0].wall_epoch, timezone.utc), raw["hook_event_name"], raw,
            session_id=head, agent_id=raw.get("agent_id"), cwd=raw["cwd"]))
    clock[0] = now
    monitor.latest_state_path = path
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    monitor.write_latest_state()
    return len(monitor.operator_state.works)


def _prepare_t3(root, shape, recent):
    path = root / "home/.t3/userdata/statev2.sqlite"
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE projection_projects (
                project_id TEXT PRIMARY KEY, title TEXT, workspace_root TEXT, created_at TEXT,
                updated_at TEXT, deleted_at TEXT);
            CREATE TABLE orchestration_v2_projection_threads (
                thread_id TEXT PRIMARY KEY, project_id TEXT, title TEXT, default_provider TEXT,
                runtime_mode TEXT, interaction_mode TEXT, active_provider_thread_id TEXT,
                created_at TEXT, updated_at TEXT, archived_at TEXT, deleted_at TEXT,
                payload_json TEXT, provider_instance_id TEXT);
            CREATE TABLE orchestration_v2_projection_runs (
                run_id TEXT PRIMARY KEY, thread_id TEXT, ordinal INTEGER, provider TEXT,
                provider_thread_id TEXT, status TEXT, requested_at TEXT, completed_at TEXT,
                payload_json TEXT, provider_instance_id TEXT);
            CREATE TABLE orchestration_v2_projection_runtime_requests (
                runtime_request_id TEXT PRIMARY KEY, thread_id TEXT, node_id TEXT, provider_turn_id TEXT,
                kind TEXT, status TEXT, created_at TEXT, resolved_at TEXT, payload_json TEXT);
            CREATE TABLE orchestration_v2_projection_plans (
                plan_id TEXT PRIMARY KEY, thread_id TEXT, run_id TEXT, node_id TEXT,
                kind TEXT, status TEXT, payload_json TEXT);
            CREATE TABLE orchestration_v2_projection_provider_sessions (
                provider_session_id TEXT PRIMARY KEY, thread_id TEXT, provider TEXT, status TEXT,
                model TEXT, updated_at TEXT, payload_json TEXT, driver TEXT, provider_instance_id TEXT);
            CREATE INDEX probe_updated ON orchestration_v2_projection_threads(updated_at);
            CREATE INDEX probe_runs ON orchestration_v2_projection_runs(thread_id, ordinal DESC);
            CREATE INDEX probe_requests ON orchestration_v2_projection_runtime_requests(thread_id, status);
            CREATE INDEX probe_plans ON orchestration_v2_projection_plans(thread_id);
        """)
        db.execute("INSERT INTO projection_projects VALUES ('project', 'Synthetic', ?, ?, ?, NULL)",
                   (str(root / "project"), recent.isoformat(), recent.isoformat()))
        for index in range(shape["t3_threads"]):
            stamp = (recent - timedelta(seconds=index)).isoformat()
            thread = f"synthetic-thread-{index:05d}"
            provider = "claudeAgent" if index % 2 == 0 else "codex"
            db.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (thread, "project", "Synthetic task", provider, "full-access", "default", None,
                        stamp, stamp, stamp if index >= shape["t3_visible_threads"] else None,
                        None, "{}", provider))
            for ordinal in range(shape["t3_runs_per_thread"]):
                active = index < shape["active"] and ordinal == shape["t3_runs_per_thread"] - 1
                db.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (f"{thread}-{ordinal}", thread, ordinal, provider, None,
                            "running" if active else "completed", stamp, None if active else stamp,
                            "{}", provider))


def drive(root, seconds, warmup, secret):
    from jrbar.accessibility_display import AccessibilityDisplayPreferences
    from jrbar.core_auth import auth_proof
    from jrbar.hook_ingress_protocol import HookIngressRequest, submit_hook_ingress
    from jrbar.process_registry import ProcessEntry, process_start_epoch, record_agent_process
    from jrbar.state_paths import default_state_dir

    shape = json.loads((root / "shape.json").read_bytes())
    counts = collections.Counter()
    measured_counts = collections.Counter()
    pending = {}
    published = {}
    latencies = []
    sizes = []
    readers = []
    with sqlite3.connect(root / "home/.t3/userdata/statev2.sqlite") as db:
        pairs = [("claude" if index % 2 == 0 else "codex", index // 2)
                 for index in range(shape["active"])]
        start_epoch = process_start_epoch(os.getpid())
        for provider, index in pairs:
            record_agent_process(provider, identity(index),
                                 ProcessEntry(os.getpid(), os.getppid(), start_epoch, sys.executable),
                                 cwd=str(root / "project"))
        for provider in ("claude", "codex"):
            folder = default_state_dir() / "processes" / provider
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            for index in range(shape[f"registry_{provider}"]):
                path = folder / f"{identity(index + 10000)}.json"
                path.write_bytes(_line({"provider": provider, "session_id": identity(index + 10000),
                                        "pid": 2_000_000 + index, "started_at_epoch": 1,
                                        "recorded_at_epoch": 1, "command": "synthetic-agent"}))
                path.chmod(0o600)

        def read_client(client, number, ready):
            with client, client.makefile("rb") as stream:
                for raw in stream:
                    frame = json.loads(raw)
                    kind = frame["t"]
                    counts[f"client_{number}_{kind}"] += 1
                    if kind == "hello" and number == 0:
                        for name, args in (
                            ("subscribe", {"state_slices": True}),
                            ("auth", {"proof": auth_proof(secret, frame["auth"]["nonce"])}),
                            ("environment", {"event": "snapshot", "display_asleep": False,
                                             "session_active": True, "accessibility": {
                                                 field: False for field in
                                                 AccessibilityDisplayPreferences.__dataclass_fields__
                                             }}),
                        ):
                            client.sendall(_line({"t": "command", "v": 1, "id": name,
                                                   "name": name, "args": args}))
                    if kind == "reply":
                        counts["accepted_commands" if frame.get("ok") else "refused_commands"] += 1
                    if kind == "state":
                        ready.set()
                    if number == 1 and kind == "state":
                        sizes.append(len(raw))
                        at = time.monotonic()
                        for marker in tuple(pending):
                            if marker in raw:
                                published.setdefault(marker, at)
                    if kind in ("state", "state_delta") and number == 0:
                        if kind == "state":
                            rows = frame.get("sessions", [])
                        else:
                            rows = frame.get("slices", {}).get("sessions", {}).get("order", [])
                        counts["max_sessions"] = max(counts["max_sessions"], len(rows))

        for index in range(shape["clients"]):
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            client.connect(str(root / "core.sock"))
            ready = threading.Event()
            reader = threading.Thread(target=read_client, args=(client, index, ready), daemon=True)
            reader.start()
            readers.append((client, reader))
            if not ready.wait(10):
                raise RuntimeError("synthetic client did not receive its initial state")

        def submit(provider, index, ordinal):
            new_session = provider == "claude" and ordinal % (shape["hooks_per_second"] * 5) == 0
            session = identity(ordinal + 100_000) if new_session else identity(index)
            body = {"hook_event_name": "SessionStart" if new_session else "PreToolUse",
                    "session_id": session, "cwd": str(root / "project"),
                    "tool_name": "Read"}
            if not new_session:
                body["transcript_path"] = str(transcript_path(root, provider, index))
            request = HookIngressRequest(provider, str(default_state_dir() / f"{provider}.jsonl"),
                                         json.dumps(body))
            marker = session.encode()
            if new_session:
                pending[marker] = time.monotonic()
            result = submit_hook_ingress(request, timeout_seconds=1.0)
            if new_session:
                pending[marker] = time.monotonic()
            return str(result)

        def run_for(duration, ordinal, measured):
            started = time.monotonic()
            period = 1 / shape["hooks_per_second"]
            steps = int(duration * shape["hooks_per_second"])
            appends = min(shape["appends_per_hook"], len(pairs))
            byte_target = int(shape["append_bytes_per_second"] * period / appends)
            for step in range(steps):
                now = time.monotonic()
                time.sleep(max(0, started + step * period - now))
                for slot in range(appends):
                    provider, index = pairs[(ordinal + slot) % len(pairs)]
                    written = datetime.now(timezone.utc)
                    stamp = written.isoformat()
                    path = transcript_path(root, provider, index)
                    appended = _transcript_rows(provider, index, ordinal * appends + slot + 500,
                                                stamp, "x" * byte_target, root / "project")
                    with path.open("ab") as stream:
                        stream.write(appended)
                    if measured:
                        measured_counts["bytes_appended"] += len(appended)
                        measured_counts["transcript_appends"] += 1
                provider, index = pairs[ordinal % len(pairs)]
                disposition = submit(provider, index, ordinal)
                if measured:
                    measured_counts[disposition] += 1
                if step % shape["hooks_per_second"] == 0:
                    db.execute("UPDATE orchestration_v2_projection_threads SET updated_at=? WHERE thread_id=?",
                               (stamp, f"synthetic-thread-{index:05d}"))
                    db.commit()
                if step % (shape["poll_seconds"] * shape["hooks_per_second"]) == 0:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as poller:
                        poller.settimeout(5)
                        poller.connect(str(root / "core.sock"))
                        with poller.makefile("rb") as stream:
                            for line in stream:
                                if line.startswith(b'{"t":"state",'):
                                    if measured:
                                        measured_counts["polls"] += 1
                                    break
                ordinal += 1
            time.sleep(max(0, started + duration - time.monotonic()))
            return ordinal, written.timestamp()

        ordinal, warm_stamp = run_for(warmup, 0, False)
        pending.clear()
        published.clear()
        sizes.clear()
        print("ready", warm_stamp, flush=True)
        if sys.stdin.readline() != "start\n":
            raise RuntimeError("probe did not signal the measurement start")
        before = counts.copy()
        _, last_stamp = run_for(seconds, ordinal, True)
        print("end", last_stamp, flush=True)
        if sys.stdin.readline() != "finish\n":
            raise RuntimeError("probe did not close the measurement window")
        latencies = [(at - pending[marker]) * 1000 for marker, at in published.items() if marker in pending]
        (root / "traffic.json").write_bytes(_line({
            "measurements": dict(measured_counts), "frames": dict(counts - before),
            "max_visible_sessions": counts["max_sessions"], "refused_commands": counts["refused_commands"],
            "accepted_commands": counts["accepted_commands"],
            "state_bytes_median": statistics.median(sizes) if sizes else None,
            "received": {key.decode(): value for key, value in published.items()},
            "hook_latency_ms": {"median": statistics.median(latencies), "min": min(latencies),
                                "max": max(latencies), "n": len(latencies)} if latencies else None,
        }))
        for client, reader in readers:
            client.shutdown(socket.SHUT_RDWR)
            reader.join(timeout=5)


if __name__ == "__main__":
    drive(Path(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3]), bytes.fromhex(sys.stdin.readline().strip()))
