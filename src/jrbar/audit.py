"""State-directory janitors: bound every log, remove dead residue.

This module used to also hold the status-audit event log (writer, CSV and
HTML exporters). That plane was deleted 2026-08-26: the writer had been a
compatibility no-op since the canonical-history migration, so the exports
were permanently empty and the Settings pane had already stopped exposing
them. Its on-disk residue (event-status.jsonl) is now cleaned up by
remove_orphaned_state_files like every other removed feature's file.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import time
from pathlib import Path

from .private_io import (
    _private_parent,
    _require_leaf_identity,
    _require_opened_leaf,
    _require_private_leaf,
    append_private_text,
    atomic_private_write,
)

# Must stay BELOW the collector's LATEST_STATE_MAX_BYTES (4 MiB): with the
# trim threshold above the read cap, a log between the two was writable but
# unreadable and its provider went silent (the 2026-08-21 claude outage).
TRIM_THRESHOLD_BYTES = 3 * 1024 * 1024
TRIM_KEEP_LINES = 4000
# A line COUNT alone cannot bound a file: records vary from ~500 bytes
# (claude) to ~5,800 (codex), so 4,000 lines is anywhere from 1 MB to 22 MB.
# Measured live, three logs sat at exactly 4,000 lines and 23.1 / 10.7 /
# 7.8 MB -- pinned at the line cap and permanently above the byte threshold,
# so compaction re-ran on EVERY hook write: read the whole file, rebuild it,
# atomically replace it, fsync. 46 MB of I/O per event, forever.
#
# So the post-trim size is also bounded, strictly below the threshold that
# triggers a trim. One compaction now actually ends the need to compact.
TRIM_TARGET_BYTES = 2 * 1024 * 1024


def append_hook_rejection(path: Path, **receipt: object) -> None:
    row = {
        "version": 1,
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        **receipt,
    }
    append_private_text(path, json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n")
    compact_jsonl_file(path)


# State files left behind by features that no longer exist. Nothing in the
# tree reads or writes these; they are pure residue from a removed debug
# path, and one of them was 17.7 MB on the owner's machine. Matched by exact
# stem so a rename can never turn this into a wildcard delete.
ORPHANED_STATE_STEMS = ("usage-debug-cache.json", "event-status.jsonl")


def remove_orphaned_state_files(state_dir: Path) -> int:
    """Delete state files whose owning feature was removed. Never raises.

    Deliberately narrow: exact names only, only directly inside the state
    directory, and only regular files. A cache with no reader is dead weight,
    but a janitor that guesses is worse than the weight.
    """
    removed = 0
    base = Path(state_dir)
    for stem in ORPHANED_STATE_STEMS:
        for path in (base / stem, *base.glob(f"{stem}.*")):
            try:
                info = path.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            try:
                path.unlink()
            except OSError:
                continue
            removed += 1
    return removed


# Logs of launch agents and a window process that no longer exist. Each is
# removed only when nothing has written to it for RETIRED_LOG_IDLE_SECONDS,
# so a development layout that still produces one is left alone.
RETIRED_LOG_NAMES = (
    "status-bar.out.log",
    "status-bar.err.log",
    "sd-eject-guard.out.log",
    "sd-eject-guard.err.log",
    "ui.out.log",
    "ui.err.log",
    "core.out.log",
    "core.err.log",
)
RETIRED_LOG_IDLE_SECONDS = 14 * 86400.0

#: ``atomic_private_write`` names its scratch file
#: ``<name>.<pid>.<thread id>.<32 hex>.tmp``; one that outlived its writer
#: (a kill between the write and the rename) is stranded for good.
_SCRATCH_NAME = re.compile(r"^.+\.\d+\.\d+\.[0-9a-f]{32}\.tmp$")
SCRATCH_IDLE_SECONDS = 600.0
_SCRATCH_SCAN_LIMIT = 50_000


def remove_retired_logs(state_dir: Path, *, now: float | None = None) -> int:
    """Delete the logs of retired processes that have gone quiet. Never raises."""
    current = time.time() if now is None else now
    removed = 0
    for name in RETIRED_LOG_NAMES:
        path = Path(state_dir) / name
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            if current - info.st_mtime < RETIRED_LOG_IDLE_SECONDS:
                continue
            path.unlink()
        except OSError:
            continue
        removed += 1
    return removed


def sweep_orphan_scratch_files(state_dir: Path, *, now: float | None = None) -> int:
    """Delete atomic-write scratch files whose writer is long gone. Never raises.

    Only a regular file whose whole name has the scratch shape and that
    nothing has touched for ten minutes: a write in flight is never in
    that state."""
    current = time.time() if now is None else now
    removed = 0
    try:
        for index, path in enumerate(Path(state_dir).rglob("*.tmp")):
            if index >= _SCRATCH_SCAN_LIMIT:
                break
            if not _SCRATCH_NAME.match(path.name):
                continue
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    continue
                if current - info.st_mtime < SCRATCH_IDLE_SECONDS:
                    continue
                path.unlink()
            except OSError:
                continue
            removed += 1
    except OSError:
        pass
    return removed


def run_state_housekeeping(state_dir: Path, *, now: float | None = None) -> dict[str, int]:
    """The launch-time janitor: old process records, stranded scratch files
    and the logs of retired processes. Never raises."""
    from .process_registry import prune_registry

    counts = {"registry": 0, "scratch": 0, "logs": 0}
    steps = (
        ("registry", lambda: prune_registry(state_dir=Path(state_dir), now=now)),
        ("scratch", lambda: sweep_orphan_scratch_files(state_dir, now=now)),
        ("logs", lambda: remove_retired_logs(state_dir, now=now)),
    )
    for key, step in steps:
        try:
            counts[key] = int(step())
        except Exception:
            continue
    return counts


def trim_process_log(
    path: Path,
    *,
    max_bytes: int = TRIM_THRESHOLD_BYTES,
    target_bytes: int = TRIM_TARGET_BYTES,
) -> bool:
    """Bound a log that a live process holds open, keeping the same inode.

    stdout/stderr are redirected by launchd, which opens these paths once and
    holds an O_APPEND descriptor for the life of the process. Replacing the
    file atomically -- the way every other trim here works -- would leave the
    app writing into an unlinked inode: the log on disk would freeze, the
    output would go nowhere, and nothing would report it.

    So this truncates in place instead. Racing an append can cost a few bytes
    of a single line; a silently dead log costs every line after it.
    """
    target = Path(path)
    try:
        info = target.lstat()
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_size <= max_bytes:
        return False
    try:
        descriptor = os.open(target, os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        size = os.lseek(descriptor, 0, os.SEEK_END)
        start = max(0, size - target_bytes)
        os.lseek(descriptor, start, os.SEEK_SET)
        tail = os.read(descriptor, target_bytes)
        if start > 0:
            # Drop the partial first line left by seeking into the middle.
            newline = tail.find(b"\n")
            tail = tail[newline + 1 :] if newline >= 0 else b""
        os.lseek(descriptor, 0, os.SEEK_SET)
        os.write(descriptor, tail)
        os.ftruncate(descriptor, len(tail))
    except OSError:
        return False
    finally:
        os.close(descriptor)
    return True


def trim_oversized_process_logs(state_dir: Path) -> int:
    """Bound the app's own stdout/stderr logs. Never raises.

    Measured here: 8.6 MB of stderr (one hour of a since-fixed hook crash
    loop) and 7.1 MB of stdout, neither of which anything ever bounded.
    """
    trimmed = 0
    try:
        candidates = sorted(Path(state_dir).glob("*.log"))
    except OSError:
        return 0
    for path in candidates:
        try:
            if trim_process_log(path):
                trimmed += 1
        except OSError:
            continue
    return trimmed


def trim_oversized_logs(state_dir: Path) -> int:
    """Rotates every .jsonl under the state dir that has grown past
    TRIM_THRESHOLD_BYTES down to its last TRIM_KEEP_LINES lines
    (atomic replace). Hook logs and the event ledger appended forever
    with no cap -- a long-lived install accumulated unbounded disk and
    made every export read the whole history into memory. Returns how
    many files were trimmed; never raises."""
    trimmed = 0
    try:
        candidates = list(Path(state_dir).rglob("*.jsonl"))
    except OSError:
        return 0
    for path in candidates:
        try:
            if _is_hook_queue_or_quarantine(path.name):
                continue
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            if compact_jsonl_file(path):
                trimmed += 1
        except OSError:
            continue
    return trimmed


# Hook-queue families are not audit logs. ``*.pending.jsonl`` holds
# undelivered hook payloads -- compacting it silently destroys queued
# events. ``*.rejected.jsonl`` / ``*.overflow.jsonl`` are the drainer's
# quarantine evidence; a mid-flight ``*.draining-<pid>-<ms>`` rename and
# its ``*.dedupe.json`` ledger belong to the same pipeline.
def _is_hook_queue_or_quarantine(name: str) -> bool:
    return (
        name.endswith((".pending.jsonl", ".rejected.jsonl", ".overflow.jsonl", ".dedupe.json"))
        or ".draining-" in name
    )


def compact_jsonl_file(
    path: Path,
    *,
    tighten_parent: bool = True,
    require_safe_parent: bool = False,
) -> bool:
    """Atomically bound one active JSONL file to its newest useful tail."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size <= TRIM_THRESHOLD_BYTES:
        return False
    with _private_parent(
        path,
        tighten=tighten_parent,
        require_safe_parent=require_safe_parent,
    ) as (target, parent, name):
        expected = _require_private_leaf(target, parent, name)
        if expected is None:
            return False
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
        try:
            opened = os.fstat(fd)
            _require_opened_leaf(target, expected, opened)
            fcntl.flock(fd, fcntl.LOCK_EX)
            _require_leaf_identity(target, parent, name, opened)
            size = os.fstat(fd).st_size
            if size <= TRIM_THRESHOLD_BYTES:
                return False
            start = max(0, size - TRIM_TARGET_BYTES - 1)
            payload = os.pread(fd, size - start, start)
            if len(payload) != size - start:
                raise OSError("log changed during compaction")
            if start:
                first = payload.find(b"\n")
                if first < 0 or first == len(payload) - 1:
                    # The newest record can exceed the budget on an
                    # external log. Keep that record intact.
                    return False
                payload = payload[first + 1:]
            lines = payload.decode("utf-8", errors="replace").splitlines(keepends=True)
            _require_leaf_identity(target, parent, name, opened)
            atomic_private_write(
                target,
                "".join(_bounded_tail(lines)),
                tighten_parent=tighten_parent,
                require_safe_parent=require_safe_parent,
            )
            return True
        finally:
            os.close(fd)


def _bounded_tail(lines: list[str]) -> list[str]:
    """Newest lines within BOTH the line cap and the byte budget.

    Always keeps at least one line: an empty log would read as "no history"
    to the collector rather than "history was trimmed".
    """
    kept = lines[-TRIM_KEEP_LINES:]
    if not kept:
        return kept
    total = 0
    first = len(kept) - 1
    for index in range(len(kept) - 1, -1, -1):
        total += len(kept[index].encode("utf-8", errors="replace"))
        if total > TRIM_TARGET_BYTES and index < len(kept) - 1:
            break
        first = index
    return kept[first:]
