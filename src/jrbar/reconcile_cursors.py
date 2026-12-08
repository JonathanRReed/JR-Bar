"""Per-source read cursors for the event-log reconcile path.

Every hook event used to make the collector re-read and re-parse a
bounded TAIL of the provider's events log -- thousands of JSON lines per
event, several events per second under a busy agent, one full core spent
re-deriving state it already had (observed live 2026-08-21, the day the
claude ingest outage was fixed and the hidden cost surfaced). Ingestion
is idempotent, so nothing was wrong -- just wildly wasteful.

This module remembers where each source's last read ended (device,
inode, offset) so a reconcile parses only the bytes appended since.
Rotation, trimming, or first sight fall back to the same bounded tail as
before. Cursors live on the monitor object itself; this module owns the
locking and the fallback rules.
"""

from __future__ import annotations

import threading
from pathlib import Path

from .capacity_types import SourceKey
from .private_io import read_private_log_slice
from .providers import default_log_path

#: Fresh-start bound, matching the collector's historical tail replay.
FRESH_START_MAX_LINES = 5_000

_CURSORS_ATTR = "_reconcile_log_cursors"
_LOCK_ATTR = "_reconcile_log_cursors_lock"


def take_new_lines(
    monitor: object,
    source_key: SourceKey,
    log_path: Path,
    *,
    max_bytes: int,
    through: tuple[int, int, int] | None = None,
) -> list[str] | None:
    """Lines appended to ``log_path`` since this source's last reconcile.

    Returns None when the log cannot be read (caller returns, exactly as
    the old OSError branch did). On a fresh start (no cursor, rotated or
    trimmed file) returns the newest ``max_bytes`` worth of lines bounded
    to FRESH_START_MAX_LINES. The cursor only advances on a successful
    read, and only to a newline boundary.
    """
    lock = getattr(monitor, _LOCK_ATTR, None)
    if lock is None:
        lock = threading.Lock()
        setattr(monitor, _LOCK_ATTR, lock)
    with lock:
        cursors = getattr(monitor, _CURSORS_ATTR, None)
        if cursors is None:
            cursors = {}
            setattr(monitor, _CURSORS_ATTR, cursors)
        cursor = cursors.get(source_key)
        if through is not None and cursor is not None and cursor[:2] == through[:2] and cursor[2] >= through[2]:
            return []
        try:
            path = Path(log_path).expanduser()
            text, next_cursor = read_private_log_slice(
                path,
                cursor=cursor,
                max_bytes=max_bytes,
                tighten_parent=path == default_log_path(source_key.provider_id).expanduser(),
                through=through,
            )
        except OSError:
            return None
        cursors[source_key] = next_cursor
    fresh_start = cursor is None or (cursor[0], cursor[1]) != (
        next_cursor[0],
        next_cursor[1],
    )
    lines = text.splitlines()
    if fresh_start and len(lines) > FRESH_START_MAX_LINES:
        return lines[-FRESH_START_MAX_LINES:]
    return lines


def take_own_append(
    monitor: object,
    source_key: object,
    at: tuple[int, int, int, int],
) -> bool:
    """Move this source's cursor past a line the monitor's own process just
    appended at ``(device, inode, start, end)``, when the cursor stands
    exactly at ``start``: nothing else was appended in between, so the
    line is all a reread would find. False leaves the cursor alone and the
    caller rereads the log."""
    lock = getattr(monitor, _LOCK_ATTR, None)
    if lock is None:
        return False
    device, inode, start, end = at
    with lock:
        cursors = getattr(monitor, _CURSORS_ATTR, None)
        if not cursors or cursors.get(source_key) != (device, inode, start):
            return False
        cursors[source_key] = (device, inode, end)
    return True


def hook_log_covered(monitor: object, source_key: SourceKey, path: Path) -> bool:
    try:
        stat = path.stat()
    except OSError:
        return False
    return hook_log_cursor(monitor, source_key) == (stat.st_dev, stat.st_ino, stat.st_size)


def hook_log_cursor(monitor: object, source_key: SourceKey) -> tuple[int, int, int] | None:
    return getattr(monitor, _CURSORS_ATTR, {}).get(source_key)


__all__ = ["FRESH_START_MAX_LINES", "take_new_lines", "take_own_append"]
