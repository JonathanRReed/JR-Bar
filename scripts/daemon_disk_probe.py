#!/usr/bin/env python3
"""Count macOS writes in an isolated daemon hook or history fixture."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_HOOKS = 300
_WARM_HOOKS = 40
_HISTORY_ROWS = 120_000


def _kernel_bytes() -> int:
    from measure_idle import _rusage

    return _rusage(os.getpid()).ri_diskio_byteswritten


def _socket_hooks(root: Path) -> dict:
    from jrbar.hook_dedupe import ResidentDeduplicators
    from jrbar.hook_ingress import AppOwnedHookIngressProcessor, HookIngressService
    from jrbar.hook_ingress_protocol import HookIngressRequest, submit_hook_ingress
    from jrbar.state_paths import default_state_dir

    state = default_state_dir()
    state.mkdir(mode=0o700, parents=True)
    log = state / "claude.jsonl"
    resident = ResidentDeduplicators()
    condition = threading.Condition()
    receipts = []
    delays = []
    started = 0
    write, sync, replace = os.write, os.fsync, os.replace
    counts = {"file_write_calls": 0, "file_write_bytes": 0, "fsyncs": 0, "checkpoint_replacements": 0}

    def count_write(fd, data):
        n = write(fd, data)
        if fd > 2:
            counts["file_write_calls"] += 1
            counts["file_write_bytes"] += n
        return n

    def count_sync(fd):
        sync(fd)
        counts["fsyncs"] += 1

    def count_replace(source, name, *args, **kwargs):
        replace(source, name, *args, **kwargs)
        if str(name).endswith(".dedupe.json"):
            counts["checkpoint_replacements"] += 1

    def applied(_hint, _line):
        delays.append(time.perf_counter_ns() - started)

    def finished(receipt):
        with condition:
            receipts.append(receipt)
            condition.notify_all()

    service = HookIngressService(
        process=AppOwnedHookIngressProcessor(lambda _: None, applied, resident, state),
        socket_path=root / "h.sock", receipt_handler=finished,
    )
    service.start()

    def submit(index):
        nonlocal started
        request = HookIngressRequest("claude", str(log), json.dumps({
            "hook_event_name": "PreToolUse" if index % 2 else "PostToolUse",
            "session_id": f"fixture-session-{index % 3}",
            "event_id": f"fixture-event-{index:07d}", "tool_use_id": f"fixture-tool-{index:07d}",
            "tool_name": "Read",
        }))
        started = time.perf_counter_ns()
        disposition = submit_hook_ingress(request, socket_path=service.socket_path, timeout_seconds=1.0)
        if disposition.value != "accepted":
            raise RuntimeError(f"socket declined fixture hook {index}: {disposition.value}")
        expected = index + _WARM_HOOKS + 1
        with condition:
            if not condition.wait_for(lambda: len(receipts) == expected, timeout=10):
                raise RuntimeError(f"missing processing receipt for fixture hook {index}")
            if receipts[-1].outcome.value != "succeeded":
                raise RuntimeError(f"hook processing failed for fixture hook {index}")
        if len(delays) != expected:
            raise RuntimeError(f"hook {index} never reached the app callback")

    try:
        for index in range(-_WARM_HOOKS, 0):
            submit(index)
        before = _kernel_bytes()
        os.write, os.fsync, os.replace = count_write, count_sync, count_replace
        for index in range(_HOOKS):
            submit(index)
    finally:
        try:
            if not service.close(timeout_seconds=10):
                raise RuntimeError("hook ingress failed to drain")
            resident.close()
        finally:
            os.write, os.fsync, os.replace = write, sync, replace
    written = _kernel_bytes() - before
    if len(log.read_bytes().splitlines()) != _WARM_HOOKS + _HOOKS:
        raise RuntimeError("fixture log lost or duplicated a hook")
    measured = delays[-_HOOKS:]
    return {
        "disk_fixture": "single-hook-socket", "workload_valid": True, "hooks": _HOOKS,
        "kernel_bytes": written, **counts,
        "median_hook_to_app_ms": statistics.median(measured) / 1_000_000,
        "worst_hook_to_app_ms": max(measured) / 1_000_000,
    }


def _history(root: Path, operation: str) -> dict:
    from jrbar.token_history_index import TokenHistoryIndex

    path = root / "state" / "token-history.sqlite3"
    index = TokenHistoryIndex(path, background_build=False)
    if operation == "seed":
        try:
            db = index._connect()
            db.execute("CREATE INDEX raw_file ON raw(file,seq)")
            db.executemany("INSERT INTO files VALUES (?,?,?,?,?,NULL)",
                           [(1, "first", "claude", "fixture", "a"), (2, "copy", "claude", "fixture", "b")])
            db.executemany("INSERT INTO strings(value) VALUES (?)", [("claude",), ("fixture",), ("model",)])
            bucket = int(time.time()) // 900
            db.execute("""WITH RECURSIVE keys(n) AS (
                VALUES(1) UNION ALL SELECT n+1 FROM keys WHERE n<?)
                INSERT INTO raw SELECT CAST(printf('%032x',n) AS BLOB),1,n,1,2,3,?+n/400,0,
                    1,0,0,0,0,1 FROM keys""", (_HISTORY_ROWS, bucket))
            db.execute("""INSERT INTO copies SELECT dedupe,2,seq,provider,session,model,
                bucket,offset,inp,cached,created,out,long_context,0 FROM raw""")
            db.execute("""INSERT INTO hours SELECT provider,session,model,bucket,long_context,
                SUM(inp),SUM(cached),SUM(created),SUM(out),COUNT(*),COUNT(*)
                FROM raw GROUP BY provider,session,model,bucket,long_context""")
            db.execute("INSERT INTO dirty SELECT dedupe FROM raw")
            db.commit()
        finally:
            index.close()
        return {}

    before = _kernel_bytes()
    try:
        db = index._connect()
        pending = db.execute("SELECT COUNT(*) FROM dirty").fetchone()[0]
        if pending != _HISTORY_ROWS:
            raise RuntimeError(f"expected {_HISTORY_ROWS} dirty facts, found {pending}")
        index.scan({})
        if index.error or db.execute("SELECT 1 FROM dirty LIMIT 1").fetchone():
            raise RuntimeError("history recovery left unfinished facts")
        if db.execute("SELECT sum(active) FROM raw").fetchone() != (_HISTORY_ROWS,):
            raise RuntimeError("history recovery changed a fixture winner")
    finally:
        index.close()
    return {"disk_fixture": "dirty-history-startup", "workload_valid": True,
            "recovered_rows": pending, "kernel_bytes": _kernel_bytes() - before}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", choices=("single-hook-socket", "dirty-history-startup"))
    parser.add_argument("--source", type=Path, default=_ROOT / "src", help="use this source tree for a matched comparison")
    parser.add_argument("--check-budget", action="store_true")
    parser.add_argument("--child", choices=("seed", "measure"), help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.child:
        root = Path(os.environ["HOME"])
        report = _socket_hooks(root) if args.fixture == "single-hook-socket" else _history(root, args.child)
        print(json.dumps(report))
        return 0
    if sys.platform != "darwin":
        parser.error("macOS process disk counters are required")

    with tempfile.TemporaryDirectory(prefix="jrbd-disk-", dir="/tmp") as temp:
        root = Path(temp).resolve()
        state = root / "state"
        state.mkdir(mode=0o700)
        env = {"PATH": "/usr/bin:/bin", "HOME": str(root), "TMPDIR": str(root),
               "XDG_STATE_HOME": str(state), "XDG_CONFIG_HOME": str(root / "config"),
               "XDG_CACHE_HOME": str(root / "cache"), "JRBAR_STATE_DIR": str(state),
               "JRBAR_TESTING": "1", "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONPATH": str(args.source.resolve())}
        command = [sys.executable, "-B", __file__, args.fixture, "--child"]
        if args.fixture == "dirty-history-startup":
            subprocess.run([*command, "seed"], env=env, check=True, timeout=600, stdout=subprocess.DEVNULL)
        result = subprocess.check_output([*command, "measure"], env=env, text=True, timeout=600)
    print(result.strip())
    if args.check_budget:
        from verify_performance_budget import validate_daemon_probe

        failures = validate_daemon_probe(json.loads(result))
        for failure in failures:
            print(failure, file=sys.stderr)
        return int(bool(failures))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
