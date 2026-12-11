"""Local token history for Pi, Grok and OpenClaw.

Claude, Codex, OpenCode and T3 already had a token history read from their
own files; these three had none, so the usage graph and the Usage Center
showed them empty. Each reader here walks one agent's own session files,
read-only and bounded, and yields the same record tuple the other scans
do: ``(provider, session, model, epoch, input, cache_read, cache_write,
output, dedupe_key)``.

The formats come from ccusage's MIT adapters, read as documentation:

- Pi: ``$PI_CODING_AGENT_DIR`` or ``~/.pi/agent/sessions/**/*.jsonl``,
  assistant ``message`` records with ``usage.{input, output, cacheRead,
  cacheWrite}``. ``subagent-artifacts/`` transcripts repeat calls the main
  session already recorded and are skipped.
- Grok: ``$GROK_HOME`` or ``~/.grok/sessions/**/updates.jsonl``, only
  ``turn_completed`` updates, where ``inputTokens`` includes cached reads.
- OpenClaw: ``$OPENCLAW_DIR`` or ``~/.openclaw``, session JSONL and the
  per-agent ``agents/*/agent/openclaw-agent.sqlite`` ``transcript_events``,
  which win over a migrated JSONL copy of the same event.

Count each source once (CodexBar's rule): Pi and OpenClaw can run on a
Claude or Codex subscription, but their records are always Pi's and
OpenClaw's own. They are never added to the Claude or Codex totals, which
come only from those CLIs' own transcripts, so no token is counted twice.
Every record carries a dedupe key, and a key seen twice is kept once.
"""

from __future__ import annotations

import heapq
import json
import math
import os
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

#: The record shape every reader here emits. It is part of the token index's
#: format (``token_history_index.semantics``), so changing it rebuilds the
#: whole index, Claude and Codex included; it stays put.
PARSER_VERSION = 1
#: What each reader makes of its files. A change to one reader bumps its
#: entry, and the index drops that provider's stored rows and reads its files
#: again, so a fix never leaves old rows beside new ones.
#: 2 (2026-12-06): interpret a timestamp without a zone as UTC.
#: OpenClaw 3 reads the newest appended events first within the byte budget.
PROVIDER_PARSER_VERSIONS = {"pi": 2, "grok": 2, "openclaw": 3}

LOCAL_HISTORY_PROVIDERS = ("pi", "grok", "openclaw")
MAX_FILES = 4000
#: A file larger than this is skipped.
MAX_STREAMED_FILE_BYTES = 8 * 1024 * 1024 * 1024
#: A line past this is skipped as one unparseable record, never held whole.
MAX_LINE_BYTES = 16 * 1024 * 1024
MAX_SQLITE_ROWS = 200_000
MAX_SQLITE_EVENT_BYTES = 512 * 1024
MAX_SQLITE_TOTAL_BYTES = 16 * 1024 * 1024


def _home(home: Path | str | None) -> Path:
    return Path.home() if home is None else Path(home)


def _environment(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _absolute(value: object) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(os.path.expanduser(value.strip()))
    return path if path.is_absolute() else None


def pi_root(*, env=None, home=None) -> Path:
    environment = _environment(env)
    configured = _absolute(environment.get("PI_CODING_AGENT_DIR")) or _absolute(environment.get("PI_AGENT_DIR"))
    if configured is not None:
        return configured if configured.name == "sessions" else configured / "sessions"
    return _home(home) / ".pi" / "agent" / "sessions"


def grok_root(*, env=None, home=None) -> Path:
    return (_absolute(_environment(env).get("GROK_HOME")) or _home(home) / ".grok") / "sessions"


def openclaw_root(*, env=None, home=None) -> Path:
    return _absolute(_environment(env).get("OPENCLAW_DIR")) or _home(home) / ".openclaw"


def roots(*, env=None, home=None) -> dict[str, Path]:
    return {
        "pi": pi_root(env=env, home=home),
        "grok": grok_root(env=env, home=home),
        "openclaw": openclaw_root(env=env, home=home),
    }


def _number(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    return max(0, int(value))


def _epoch(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except OverflowError:
            return None
        if not math.isfinite(number):
            return None
        return number / 1000.0 if number > 1e11 else number
    if isinstance(value, str) and value.strip():
        try:
            stamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            # A stamp without a zone was written in UTC (a tool's utcnow());
            # read as local time it would move every record by the offset.
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return stamp.timestamp()
        except (ValueError, OverflowError, OSError):
            return None
    return None


def _files(
    root: Path, pattern: str, since_epoch: float, max_bytes: int = MAX_STREAMED_FILE_BYTES,
) -> Iterator[Path]:
    """Regular files under ``root`` matching ``pattern`` changed since
    ``since_epoch``, never following a symlink, at most ``MAX_FILES``.

    Past the cap the NEWEST files are kept. Session files are named by date,
    so keeping the first ones by name would drop exactly the current days.
    The kept files come back in name order, so a scan reads them the same way
    every time.
    """
    if not root.is_dir():
        return
    changed: list[tuple[float, Path]] = []
    for path in root.rglob(pattern):
        try:
            info = path.lstat()
        except OSError:
            continue
        if path.is_symlink() or not path.is_file() or info.st_size > max_bytes:
            continue
        if info.st_mtime < since_epoch:
            continue
        changed.append((info.st_mtime, path))
    newest = heapq.nlargest(MAX_FILES, changed, key=lambda item: (item[0], str(item[1])))
    yield from sorted(path for _mtime, path in newest)


def _json_lines(path: Path) -> Iterator[dict]:
    try:
        with path.open("rb") as handle:
            while True:
                raw = handle.readline(MAX_LINE_BYTES + 1)
                if not raw:
                    break
                if len(raw) > MAX_LINE_BYTES:
                    # Too long to be a record: read past the rest of the line
                    # in bounded pieces without keeping any of it.
                    while not raw.endswith(b"\n"):
                        raw = handle.readline(1024 * 1024)
                        if not raw:
                            break
                    continue
                if b"{" not in raw:
                    continue
                try:
                    document = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(document, dict):
                    yield document
    except OSError:
        return


def _message_record(provider: str, session: str, line: dict, since_epoch: float, key: str) -> tuple | None:
    """Pi's and OpenClaw's shared shape: an assistant ``message`` with ``usage``."""
    if line.get("type") not in (None, "message"):
        return None
    message = line.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return None
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return None
    epoch = _epoch(message.get("timestamp")) or _epoch(line.get("timestamp"))
    if epoch is None or epoch < since_epoch:
        return None
    model = message.get("modelId") or message.get("model")
    return (
        provider,
        session,
        str(model).strip()[:128] if isinstance(model, str) and model.strip() else provider,
        epoch,
        _number(usage.get("input")),
        _number(usage.get("cacheRead")),
        _number(usage.get("cacheWrite")),
        _number(usage.get("output")),
        key,
    )


def _one_hour_writes(usage: dict) -> int:
    """The one-hour part of a Pi message's cache writes, by the spellings Pi
    (``cacheWrite1h``) and its OMP fork (``cttl.ephemeral1h``) use. It is a
    subset of ``cacheWrite``; 0 when absent or not a clean count."""
    ttl = usage.get("cttl") if isinstance(usage.get("cttl"), dict) else {}
    for candidate in (
        usage.get("cacheWrite1h"),
        usage.get("cache_write_1h"),
        ttl.get("ephemeral1h"),
        ttl.get("ephemeral_1h"),
    ):
        if candidate is None:
            continue
        if isinstance(candidate, bool) or not isinstance(candidate, (int, float)) or candidate <= 0:
            return 0
        return _number(candidate)
    return 0


def _split_one_hour(record: tuple, line: dict) -> list[tuple]:
    """The record, with its one-hour cache writes moved to a second record the
    price table bills at the one-hour rate (usage_stats.ONE_HOUR_WRITE_SUFFIX)."""
    from .usage_stats import ONE_HOUR_WRITE_SUFFIX

    message = line.get("message")
    usage = message.get("usage") if isinstance(message, dict) else None
    if not isinstance(usage, dict):
        return [record]
    one_hour = min(_one_hour_writes(usage), record[6])
    if one_hour <= 0:
        return [record]
    provider, session, model, epoch, inp, cache_read, cache_write, out, key = record
    return [
        (provider, session, model, epoch, inp, cache_read, cache_write - one_hour, out, key),
        (provider, session, model + ONE_HOUR_WRITE_SUFFIX, epoch, 0, 0, one_hour, 0, key + ONE_HOUR_WRITE_SUFFIX),
    ]


def scan_pi_records(root: Path, since_epoch: float, *, files=None) -> list[tuple]:
    records = []
    for path in (_files(root, "*.jsonl", since_epoch, MAX_STREAMED_FILE_BYTES) if files is None else files):
        if "subagent-artifacts" in path.parts:
            continue
        session = f"pi:{path.stem}"
        for index, line in enumerate(_json_lines(path)):
            key = f"pi:{line.get('id') or f'{path.name}:{index}'}"
            record = _message_record("pi", session, line, since_epoch, key)
            if record is not None:
                records.extend(_split_one_hour(record, line))
    return records


def scan_grok_records(root: Path, since_epoch: float, *, files=None) -> list[tuple]:
    records = []
    for path in (_files(root, "updates.jsonl", since_epoch, MAX_STREAMED_FILE_BYTES) if files is None else files):
        if path.name != "updates.jsonl":
            continue
        session = f"grok:{path.parent.name}"
        for index, line in enumerate(_json_lines(path)):
            params = line.get("params") if isinstance(line.get("params"), dict) else {}
            update = params.get("update") if isinstance(params.get("update"), dict) else {}
            if update.get("sessionUpdate") != "turn_completed":
                continue
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            epoch = _epoch(meta.get("agentTimestampMs")) or _epoch(line.get("timestamp"))
            if epoch is None or epoch < since_epoch:
                continue
            usage = update.get("usage") if isinstance(update.get("usage"), dict) else {}
            by_model = usage.get("modelUsage") if isinstance(usage.get("modelUsage"), dict) else {}
            parts = by_model.items() if by_model else (("grok", usage),)
            event = meta.get("eventId") or f"{path.parent.name}:{index}"
            for model, entry in parts:
                if not isinstance(entry, dict):
                    continue
                total_in = _number(entry.get("inputTokens"))
                cache_read = min(total_in, _number(entry.get("cachedReadTokens")))
                cache_write = min(total_in - cache_read, _number(entry.get("cacheCreationTokens")))
                records.append(
                    (
                        "grok",
                        session,
                        str(model)[:128],
                        epoch,
                        total_in - cache_read - cache_write,
                        cache_read,
                        cache_write,
                        _number(entry.get("outputTokens")),
                        f"grok:{event}:{model}",
                    )
                )
    return records


def _sqlite_events(path: Path) -> Iterator[tuple[str, int, dict]]:
    uri = f"file:{quote(str(path))}?mode=ro"
    connection = None
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=1.0)
        if hasattr(connection, "setlimit") and hasattr(sqlite3, "SQLITE_LIMIT_LENGTH"):
            connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_SQLITE_EVENT_BYTES)
        connection.execute("PRAGMA query_only=ON")
        present = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='transcript_events'"
        ).fetchone()
        if not present:
            return
        columns = connection.execute("PRAGMA table_xinfo('transcript_events')").fetchall()
        # Reject virtual generated columns (hidden == 2) that can expand tiny
        # stored rows into large strings during scans.
        if any(len(col) > 6 and col[1] in {"session_id", "seq", "event_json"} and col[6] == 2 for col in columns):
            return
        # OpenClaw appends across sessions. Walk the table backwards so old
        # conversations cannot consume the budget before today's usage. Avoid
        # sorting the entire transcript, including on layouts without rowids.
        table = connection.execute("PRAGMA table_list('transcript_events')").fetchone()
        has_rowid = table and not table[4] and all(col[1].lower() != "_rowid_" for col in columns)
        # Check the stored size before SQLite materializes the value. Otherwise
        # one large message trips the allocation limit and ends the whole scan.
        query = (
            "SELECT session_id, seq, CASE WHEN octet_length(event_json) <= ? THEN event_json END "
            "FROM transcript_events"
        )
        if has_rowid:
            query += " ORDER BY _rowid_ DESC"
        cursor = connection.execute(query + " LIMIT ?", (MAX_SQLITE_EVENT_BYTES, MAX_SQLITE_ROWS))
        total_bytes = 0
        for session_id, seq, event_json in cursor:
            if not isinstance(event_json, (str, bytes)):
                continue
            size = len(event_json.encode("utf-8", "replace")) if isinstance(event_json, str) else len(event_json)
            if size > MAX_SQLITE_EVENT_BYTES:
                continue
            total_bytes += size
            if total_bytes > MAX_SQLITE_TOTAL_BYTES:
                break
            try:
                event = json.loads(event_json)
            except (TypeError, ValueError, RecursionError):
                continue
            if isinstance(event, dict):
                yield str(session_id), int(seq or 0), event
    except sqlite3.Error:
        return
    finally:
        if connection is not None:
            connection.close()


def scan_openclaw_records(root: Path, since_epoch: float, *, files=None) -> list[tuple]:
    records: list[tuple] = []
    if not root.is_dir():
        return records
    database_keys: set[str] = set()
    agents = root / "agents"
    if agents.is_dir():
        databases = sorted(agents.glob("*/agent/openclaw-agent.sqlite"))[:64] if files is None else [p for p in files if p.name == "openclaw-agent.sqlite"]
        for database in databases:
            for session_id, seq, event in _sqlite_events(database):
                key = f"openclaw:{event.get('id') or f'{session_id}:{seq}'}"
                record = _message_record("openclaw", f"openclaw:{session_id}", event, since_epoch, key)
                if record is not None:
                    database_keys.add(key)
                    records.append(record)
    for path in (_files(root, "*.jsonl", since_epoch, MAX_STREAMED_FILE_BYTES) if files is None else [p for p in files if p.suffix == ".jsonl"]):
        session = f"openclaw:{path.stem}"
        for index, line in enumerate(_json_lines(path)):
            key = f"openclaw:{line.get('id') or f'{path.name}:{index}'}"
            if key in database_keys:
                continue  # the database copy wins over a migrated JSONL copy
            record = _message_record("openclaw", session, line, since_epoch, key)
            if record is not None:
                records.append(record)
    return records


_SCANNERS = {
    "pi": scan_pi_records,
    "grok": scan_grok_records,
    "openclaw": scan_openclaw_records,
}


def scan_local_records(
    provider_ids: Iterable[str],
    since_epoch: float,
    *,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> list[tuple]:
    """Every record for the wanted providers among the four, each dedupe
    key once."""
    places = roots(env=env, home=home)
    seen: set[str] = set()
    records: list[tuple] = []
    for provider in provider_ids:
        scanner = _SCANNERS.get(provider)
        if scanner is None:
            continue
        try:
            found = scanner(places[provider], since_epoch)
        except (OSError, ValueError):
            continue
        for record in found:
            if record[8] in seen:
                continue
            seen.add(record[8])
            records.append(record)
    return records


__all__ = [
    "LOCAL_HISTORY_PROVIDERS",
    "PROVIDER_PARSER_VERSIONS",
    "roots",
    "scan_grok_records",
    "scan_local_records",
    "scan_openclaw_records",
    "scan_pi_records",
]
