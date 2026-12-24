"""Which OS process backs which agent session, and whether it is still alive.

Hooks tell us when an agent starts, works, asks, and stops. They cannot
tell us when the agent is killed: a Ctrl-C, a closed terminal tab, or a
crash fires no hook at all, and the session sat "Working" until a silence
window expired. This module closes that gap.

The hook process records its agent ancestor once per session under the
state dir (``processes/<provider>/<session>.json``). The app sweeps those
records against the live process table and ends any session whose process
is gone. Pid reuse is defeated by remembering the process start time.

Claude Code also publishes ``<claude home>/sessions/<pid>.json`` (``~/.claude``,
or ``CLAUDE_CONFIG_DIR`` when that names a folder); that index is
read as a second source so sessions started before the hooks were
installed still get a pid.
"""

from __future__ import annotations

import errno
import fcntl
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .private_io import atomic_private_write, ensure_private_directory, read_private_text
from .state_paths import default_state_dir

REGISTRY_DIR_NAME = "processes"
MAX_RECORD_BYTES = 8 * 1024
MAX_SESSION_ID_LENGTH = 200
PS_TIMEOUT_SECONDS = 1.5
# The process table is cheap to list but not free; the sweep reads it at
# most this often even when the app refreshes faster.
SWEEP_MIN_INTERVAL_SECONDS = 15.0
# lstart has one-second resolution; allow drift between sources that
# report milliseconds (Claude's session index) and ps.
START_TOLERANCE_SECONDS = 5.0
# Recording a death is not the job; making the session stop looking alive
# is. The sweep marks a record ended before its own synthetic end is
# written, so a failed write (or the app dying in between) would leave the
# session lit for good. An end the sweep wrote and could not deliver is
# therefore said again, once the session is still listed live this long
# after it. Only that end: a provider's own ``SessionEnd`` went through the
# hook pipeline, which spools and retries it, and is never said again.
REEMIT_AFTER_SECONDS = 30.0
# A row can also stay live for a reason no terminal event changes: a T3 Code
# thread whose own agent process exited while a worker it started is still
# running is held up by that worker. Saying a failed end again every 30 s
# then only costs a durable write, a refresh and a log line each time (seen
# on 2026-11-14: one such thread, re-ended for hours). Each repeat that
# changes nothing waits twice as long as the one before, up to this.
REEMIT_MAX_INTERVAL_SECONDS = 15 * 60.0

_SHELL_NAMES = frozenset(
    {"sh", "bash", "zsh", "fish", "env", "python", "python3", "node", "caffeinate"}
)
# Interpreters that host a whole CLI (Pi runs through Node, so ps
# reports "node"): the nearest one above the hook is the agent process when
# no named executable is found.
_INTERPRETER_NAMES = frozenset({"node", "bun", "deno"})
# Executable basenames that identify a provider's agent process. The first
# ancestor with one of these names is the session's process; anything else
# (shells, node wrappers) is skipped.
PROVIDER_PROCESS_NAMES: Mapping[str, frozenset[str]] = {
    "claude": frozenset({"claude"}),
    "codex": frozenset({"codex"}),
    "pi": frozenset({"pi"}),
    "grok": frozenset({"grok"}),
    "opencode": frozenset({"opencode"}),
    "openclaw": frozenset({"openclaw"}),
    "cursor": frozenset({"cursor-agent", "cursor"}),
    "hermes": frozenset({"hermes"}),
    "kiro": frozenset({"kiro", "kiro-cli"}),
    "devin": frozenset({"devin"}),
    "antigravity": frozenset({"agy", "antigravity"}),
}
_PROVIDER_BY_PROCESS = {
    name: provider for provider, names in PROVIDER_PROCESS_NAMES.items() for name in names
}
_HOOK_SHELL_NAMES = frozenset({"sh", "bash", "zsh", "fish", "env"})
# Providers whose hooks fire inside one long-lived shared host rather than
# a per-session process. The ancestor walk finds that host, and its pid
# stays valid after every session on it has ended -- a record makes dead
# sessions vouch themselves alive forever. These providers get no record;
# the silence clock is their only liveness evidence.
SHARED_HOST_PROVIDERS = frozenset({"devin"})

_SESSION_ID_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True, slots=True)
class AgentProcessRecord:
    provider: str
    session_id: str
    pid: int
    started_at_epoch: float | None
    command: str
    cwd: str | None
    recorded_at_epoch: float
    ended_at_epoch: float | None = None
    end_reason: str | None = None
    start_is_exact: bool = False
    end_delivered: bool = False

    def to_payload(self) -> dict[str, Any]:
        return {
            "version": 1,
            "provider": self.provider,
            "session_id": self.session_id,
            "pid": self.pid,
            "started_at_epoch": self.started_at_epoch,
            "command": self.command,
            "cwd": self.cwd,
            "recorded_at_epoch": self.recorded_at_epoch,
            "ended_at_epoch": self.ended_at_epoch,
            "end_reason": self.end_reason,
            "start_is_exact": self.start_is_exact,
            "end_delivered": self.end_delivered,
        }

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> AgentProcessRecord | None:
        try:
            pid = int(payload["pid"])
            provider = str(payload["provider"])
            session_id = str(payload["session_id"])
        except (KeyError, TypeError, ValueError):
            return None
        if pid <= 1 or not provider or not session_id:
            return None
        started = payload.get("started_at_epoch")
        ended = payload.get("ended_at_epoch")
        return cls(
            provider=provider,
            session_id=session_id,
            pid=pid,
            started_at_epoch=float(started) if isinstance(started, (int, float)) else None,
            command=str(payload.get("command") or ""),
            cwd=str(payload["cwd"]) if payload.get("cwd") else None,
            recorded_at_epoch=float(payload.get("recorded_at_epoch") or 0.0),
            ended_at_epoch=float(ended) if isinstance(ended, (int, float)) else None,
            end_reason=str(payload["end_reason"]) if payload.get("end_reason") else None,
            start_is_exact=payload.get("start_is_exact") is True,
            end_delivered=payload.get("end_delivered") is True,
        )


@dataclass(frozen=True, slots=True)
class ProcessEntry:
    pid: int
    ppid: int
    started_at_epoch: float | None
    command: str
    # The controlling terminal (``/dev/ttys003``); None for a process with
    # none. Read in the same ``ps`` as the rest of the row, so a session's
    # tab can be found without a second fork per pid.
    tty: str | None = None
    # Resolved executable identity, separate from the exec-time launch path.
    executable: str | None = None
    start_is_exact: bool = False
    # What the kernel calls the program, and whether it was started by exec.
    # While these and the start time hold, so do the two paths above.
    image: tuple[bytes, bytes, int] | None = field(default=None, compare=False)

    @property
    def basename(self) -> str:
        # ``command`` holds the executable path from ps' comm column, so a
        # path containing spaces is still one token.
        return Path(self.command.strip()).name.lower() if self.command else ""


@dataclass(frozen=True, slots=True)
class DeadAgentProcess:
    record: AgentProcessRecord
    reason: str
    # True when this is an end recorded on an earlier sweep and said again
    # because its first delivery failed (``REEMIT_AFTER_SECONDS``).
    repeat: bool = False


# --------------------------------------------------------------------------
# Paths


def registry_dir(state_dir: Path | None = None) -> Path:
    base = state_dir if state_dir is not None else default_state_dir()
    return Path(base) / REGISTRY_DIR_NAME


def _safe_session_name(session_id: str) -> str:
    trimmed = session_id[:MAX_SESSION_ID_LENGTH]
    return _SESSION_ID_SAFE.sub("_", trimmed) or "_"


def record_path(provider: str, session_id: str, state_dir: Path | None = None) -> Path:
    return registry_dir(state_dir) / _safe_session_name(provider) / (
        _safe_session_name(session_id) + ".json"
    )


# --------------------------------------------------------------------------
# Process table


def _parse_lstart(text: str) -> float | None:
    """Parse ps' lstart column (``Wed Sep  9 18:34:49 2026``) to epoch."""
    text = text.strip()
    if not text:
        return None
    for pattern in ("%a %b %d %H:%M:%S %Y", "%c"):
        try:
            return time.mktime(time.strptime(text, pattern))
        except ValueError:
            continue
    return None


# The whole-table ``ps`` costs ~100 ms of CPU; callers ask for it on
# every state build (a terminal lookup per session), which was the
# daemon's per-second burst on an idle desk (measured 2026-09-16). One
# table serves every caller for ``TABLE_CACHE_SECONDS``; an injected
# runner (tests) bypasses the cache.
TABLE_CACHE_SECONDS = 10.0
_table_cache: tuple[float, dict[int, ProcessEntry]] | None = None
# How soon the table worker may be asked again after a read, and after a
# read that failed. Under load one ``ps`` took seconds; asking for another
# while the last answer is still warm would only queue more of them.
TABLE_RETRY_SECONDS = 2.0
TABLE_FAILURE_BACKOFF_SECONDS = 10.0


def _matches_start(entry: ProcessEntry, started: float | None) -> bool:
    return (
        started is None
        or entry.started_at_epoch is None
        or abs(entry.started_at_epoch - started) <= (0.0 if entry.start_is_exact else START_TOLERANCE_SECONDS)
    )


def list_processes(runner=subprocess.run, *, fresh: bool = False, required_pid: int | None = None,
                   required_started_at: float | None = None) -> dict[int, ProcessEntry]:
    """One ``ps`` fork for the whole table; empty on any failure.

    ``fresh`` reads past the cache, and refreshes it for everyone: a process
    younger than the cached table -- an agent started a second ago -- is
    not in it. A required pid and start stamp must match the cached entry.

    This waits on a child process, so it never runs on the daemon's run
    loop: code there reads ``cached_process_table()`` and asks a
    ``ProcessTableRefresher`` for a newer one."""
    global _table_cache
    cacheable = runner is subprocess.run
    cached = _table_cache
    if cacheable and not fresh and cached is not None:
        at, table = cached
        entry = table.get(required_pid) if required_pid is not None else None
        if time.monotonic() - at < TABLE_CACHE_SECONDS and (
            required_pid is None or (entry is not None and _matches_start(entry, required_started_at))
        ):
            return table
    captured_at = time.monotonic()
    table = _list_processes_uncached(runner)
    if cacheable and table:
        _table_cache = (captured_at, table)
    return table


def cached_process_table() -> tuple[float, dict[int, ProcessEntry]] | None:
    """``(monotonic read time, table)`` of the last whole table any caller
    read, or None before the first. Never forks, whatever its age."""
    return _table_cache


def _tty_path(raw: str) -> str | None:
    if not raw or raw in ("??", "-"):
        return None
    return raw if raw.startswith("/dev/") else f"/dev/{raw}"


def _list_processes_uncached(runner) -> dict[int, ProcessEntry]:
    if runner is subprocess.run and sys.platform == "darwin":
        from .process_table import read_process_table

        try:
            return read_process_table(known=_table_cache[1] if _table_cache is not None else {})
        except OSError:
            return {}
    # comm= is the executable path (no arguments), placed last so that a
    # path with spaces ("Application Support") stays intact. tty= is "??"
    # for a process without a terminal, so the column is never empty.
    try:
        completed = runner(
            ["/bin/ps", "-axo", "pid=,ppid=,tty=,lstart=,comm="],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=PS_TIMEOUT_SECONDS,
        )
    except Exception:
        return {}
    if completed.returncode != 0:
        return {}
    table: dict[int, ProcessEntry] = {}
    for line in completed.stdout.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            continue
        tty = _tty_path(parts[2])
        rest = parts[3]
        # lstart is five whitespace-separated tokens: Wed Sep  9 18:34:49 2026
        tokens = rest.split(None, 5)
        if len(tokens) < 6:
            started, command = None, rest
        else:
            started = _parse_lstart(" ".join(tokens[:5]))
            command = tokens[5]
        table[pid] = ProcessEntry(pid, ppid, started, command, tty)
    return table


def _start_daemon_thread(target) -> None:
    threading.Thread(target=target, name="JRBarProcessTable", daemon=True).start()


class ProcessTableRefresher:
    """Reads the whole process table on a worker thread, one read at a time.

    The daemon's run loop must never wait on ``ps``: under load one fork
    took seconds, and every Settings toggle queued behind it. Code on the
    run loop reads ``cached_process_table()`` and calls ``request()`` when
    that table is missing, stale, or lacks a pid it needs. The read lands
    in the shared cache and ``on_refreshed`` is told. Requests while a read
    runs, or within the retry window after one, are dropped; a failed read
    waits longer before the next.
    """

    def __init__(
        self,
        *,
        loader=None,
        start=_start_daemon_thread,
        clock=time.monotonic,
        retry_seconds: float = TABLE_RETRY_SECONDS,
        failure_backoff_seconds: float = TABLE_FAILURE_BACKOFF_SECONDS,
        on_refreshed=None,
    ) -> None:
        self._loader = loader if loader is not None else (lambda: list_processes(fresh=True))
        self._start = start
        self._clock = clock
        self._retry_seconds = retry_seconds
        self._failure_backoff_seconds = failure_backoff_seconds
        self._on_refreshed = on_refreshed
        self._lock = threading.Lock()
        self._running = False
        self._not_before: float | None = None

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    def request(self) -> bool:
        """Start a read unless one is running or the last was too recent.
        True when a read was started."""
        with self._lock:
            if self._running:
                return False
            now = self._clock()
            if self._not_before is not None and now < self._not_before:
                return False
            self._running = True
            self._not_before = now + self._retry_seconds
        try:
            self._start(self._run)
        except Exception:
            with self._lock:
                self._running = False
            return False
        return True

    def _run(self) -> None:
        table: object = None
        try:
            table = self._loader()
        except Exception:
            table = None
        finally:
            with self._lock:
                self._running = False
                if not table:
                    self._not_before = self._clock() + self._failure_backoff_seconds
        if table and self._on_refreshed is not None:
            try:
                self._on_refreshed()
            except Exception:
                pass


def process_start_epoch(pid: int, runner=subprocess.run) -> float | None:
    if runner is subprocess.run and sys.platform == "darwin":
        from .process_table import identity

        try:
            info = identity(pid)
        except OSError:
            return None
        return info.start_sec + info.start_usec / 1_000_000 if info is not None else None
    try:
        completed = runner(
            ["/bin/ps", "-p", str(pid), "-o", "lstart="],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=PS_TIMEOUT_SECONDS,
        )
    except Exception:
        return None
    if completed.returncode != 0:
        return None
    return _parse_lstart(completed.stdout)


def pid_exists(pid: int) -> bool:
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        # EPERM: exists but not ours.
        return exc.errno == errno.EPERM
    return True


def process_is_live(
    record: AgentProcessRecord,
    table: Mapping[int, ProcessEntry] | None = None,
) -> tuple[bool, str]:
    """Return (alive, reason). A reused pid counts as dead."""
    if table is not None:
        entry = table.get(record.pid)
        if entry is None:
            return False, "process_exited"
        if (
            record.started_at_epoch is not None
            and entry.started_at_epoch is not None
            and abs(entry.started_at_epoch - record.started_at_epoch)
            > (0.0 if record.start_is_exact and entry.start_is_exact else START_TOLERANCE_SECONDS)
        ):
            return False, "pid_reused"
        return True, "alive"
    if not pid_exists(record.pid):
        return False, "process_exited"
    if record.started_at_epoch is not None:
        started = process_start_epoch(record.pid)
        tolerance = 0.0 if sys.platform == "darwin" and record.start_is_exact else START_TOLERANCE_SECONDS
        if started is not None and abs(started - record.started_at_epoch) > tolerance:
            return False, "pid_reused"
    return True, "alive"


def provider_for_executable(command: str) -> str | None:
    return _PROVIDER_BY_PROCESS.get(Path(command).name.lower())


def hook_parent_provider(
    start_pid: int | None = None, started: float | None = None,
) -> str | None:
    """Identify the hook's owner through shell launchers only."""
    pid = os.getppid() if start_pid is None else start_pid
    if sys.platform == "darwin":
        from .process_table import read_process_entry

        lookup = read_process_entry
    else:
        table = list_processes()
        if pid not in table or not _matches_start(table[pid], started):
            table = list_processes(fresh=True)
        lookup = table.get
    try:
        entry = lookup(pid)
        if entry is None or not _matches_start(entry, started):
            return None
        for _ in range(12):
            if entry.basename not in _HOOK_SHELL_NAMES:
                return provider_for_executable(entry.executable or "") or provider_for_executable(entry.command)
            parent = lookup(entry.ppid)
            if parent is None or (
                parent.started_at_epoch is not None and entry.started_at_epoch is not None
                and parent.started_at_epoch > entry.started_at_epoch
            ):
                break
            entry = parent
    except OSError:
        pass
    return None


def discover_agent_process(
    provider: str,
    *,
    start_pid: int | None = None,
    table: Mapping[int, ProcessEntry] | None = None,
    limit: int = 12,
) -> ProcessEntry | None:
    """Walk up from the hook process to the agent that spawned it."""
    if table is None:
        table = list_processes()
    if not table:
        return None
    wanted = PROVIDER_PROCESS_NAMES.get(provider, frozenset())
    current = os.getppid() if start_pid is None else start_pid
    seen: set[int] = set()
    fallback: ProcessEntry | None = None
    interpreter: ProcessEntry | None = None
    while current > 1 and current not in seen and len(seen) < limit:
        seen.add(current)
        entry = table.get(current)
        if entry is None:
            break
        name = entry.basename
        if name in wanted:
            return entry
        if interpreter is None and fallback is None and name in _INTERPRETER_NAMES:
            interpreter = entry
        if fallback is None and name and name not in _SHELL_NAMES:
            fallback = entry
        current = entry.ppid
    return interpreter or fallback


def record_agent_process(
    provider: str,
    session_id: str,
    entry: ProcessEntry,
    *,
    cwd: str | None = None,
    state_dir: Path | None = None,
    now: float | None = None,
) -> AgentProcessRecord:
    record = AgentProcessRecord(
        provider=provider,
        session_id=session_id,
        pid=entry.pid,
        started_at_epoch=entry.started_at_epoch,
        command=entry.command[:512],
        cwd=cwd,
        recorded_at_epoch=time.time() if now is None else now,
        start_is_exact=entry.start_is_exact,
    )
    write_record(record, state_dir=state_dir)
    return record


def write_record(
    record: AgentProcessRecord,
    *,
    state_dir: Path | None = None,
    replacing: AgentProcessRecord | None = None,
) -> bool:
    path = record_path(record.provider, record.session_id, state_dir)
    ensure_private_directory(path.parent)
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        if replacing is not None and load_record(record.provider, record.session_id, state_dir=state_dir) != replacing:
            return False
        atomic_private_write(path, json.dumps(record.to_payload(), separators=(",", ":")))
        return True
    finally:
        os.close(descriptor)


def load_record(
    provider: str, session_id: str, *, state_dir: Path | None = None
) -> AgentProcessRecord | None:
    path = record_path(provider, session_id, state_dir)
    try:
        if path.stat().st_size > MAX_RECORD_BYTES:
            return None
        payload = json.loads(read_private_text(path))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return AgentProcessRecord.from_payload(payload)


def note_hook_payload(
    provider: str,
    payload_text: str,
    *,
    state_dir: Path | None = None,
    table_loader=None,
    start_pid: int | None = None,
    start_pid_started: float | None = None,
    queued_at_epoch: float | None = None,
    now: float | None = None,
) -> None:
    """Register the agent process behind one hook payload.

    Called in the hook process by the Python hook client (the walk starts
    at our own parent), or in the daemon for the compiled shim, which
    reports its parent as ``start_pid`` plus that process' start time so a
    replayed or delayed payload cannot pin a reused pid. Cheap when the
    session is already registered: one stat, no forks."""
    try:
        payload = json.loads(payload_text or "{}")
    except ValueError:
        return
    if not isinstance(payload, dict):
        return
    session_id = payload.get("session_id") or payload.get("sessionId")
    if not isinstance(session_id, str) or not session_id:
        return
    if session_id.endswith("-install-probe"):
        # The installer's self-test is not a session.
        return
    event = str(payload.get("hook_event_name") or "")
    existing = load_record(provider, session_id, state_dir=state_dir)
    occurred = queued_at_epoch if queued_at_epoch is not None else payload.get("occurred_at_epoch")
    if existing is not None and type(occurred) in {float, int} and occurred < existing.recorded_at_epoch:
        return
    if event == "SessionEnd":
        # ``end_reason`` is what tells a provider's own end apart from the
        # liveness sweep's synthetic one, and the app reads it to decide
        # between "Done" and a grey row. A one-shot CLI exits the instant it
        # finishes, so the sweep can close the record first; a real
        # ``SessionEnd`` arriving afterwards still upgrades the reason,
        # because the provider did send it. Only payloads the provider
        # actually delivered reach here -- the sweep writes its synthetic
        # end straight through ``process_hook_payload``. The provider's end
        # is on its way through the hook pipeline, which spools and retries
        # it, so the sweep has nothing left to send: ``end_delivered``.
        if existing is not None and existing.end_reason != "hook":
            write_record(
                replace(
                    existing,
                    ended_at_epoch=existing.ended_at_epoch or (time.time() if now is None else now),
                    end_reason="hook",
                    end_delivered=True,
                ),
                state_dir=state_dir,
                replacing=existing,
            )
        return
    if provider in SHARED_HOST_PROVIDERS:
        # No record: the pid the walk would find is the shared host's, and
        # registering it would pin the session's liveness to a process
        # that outlives the session by design.
        return
    if existing is not None and existing.ended_at_epoch is None and event != "SessionStart":
        return
    if provider == "claude" and existing is not None and existing.ended_at_epoch is not None:
        if event not in {"SessionStart", "UserPromptSubmit"} or payload.get("source") == "compact":
            return
        if type(occurred) in {float, int} and occurred <= existing.ended_at_epoch:
            return
    if table_loader is None or table_loader is list_processes:
        table = list_processes(required_pid=start_pid, required_started_at=start_pid_started)
        if not table and start_pid is not None:
            # An empty table signals a failed read. Retry once before
            # giving up on first-hook registration.
            table = list_processes(fresh=True)
    else:
        table = table_loader()
    if start_pid is not None:
        origin = table.get(start_pid)
        if origin is None or not _matches_start(origin, start_pid_started):
            return
    entry = discover_agent_process(provider, start_pid=start_pid, table=table)
    if entry is None:
        return
    cwd = payload.get("cwd")
    record_agent_process(
        provider,
        session_id,
        entry,
        cwd=str(cwd) if isinstance(cwd, str) else None,
        state_dir=state_dir,
        now=now,
    )


# --------------------------------------------------------------------------
# Claude's own session index


def _claude_sessions_dir() -> Path:
    """Where Claude Code writes ``<pid>.json``: inside ``CLAUDE_CONFIG_DIR``
    when the environment names a folder, else ``~/.claude`` (provider_homes,
    the same home install and detect use)."""
    from .provider_homes import primary_claude_home

    return primary_claude_home() / "sessions"


def claude_session_index(sessions_dir: Path | None = None) -> dict[str, ProcessEntry]:
    """sessionId -> process from Claude's ``sessions/<pid>.json`` files.

    An explicit ``sessions_dir`` wins; otherwise the Claude home the person
    actually uses (``CLAUDE_CONFIG_DIR``, else ``~/.claude``).
    """
    base = sessions_dir if sessions_dir is not None else _claude_sessions_dir()
    result: dict[str, ProcessEntry] = {}
    try:
        candidates = sorted(base.glob("*.json"))
    except OSError:
        return result
    for path in candidates[:512]:
        try:
            if path.stat().st_size > MAX_RECORD_BYTES:
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        session_id = payload.get("sessionId")
        pid = payload.get("pid")
        if not isinstance(session_id, str) or not isinstance(pid, int) or pid <= 1:
            continue
        started_ms = payload.get("startedAt")
        started = (
            float(started_ms) / 1000.0 if isinstance(started_ms, (int, float)) else None
        )
        result[session_id] = ProcessEntry(pid, 0, started, str(payload.get("entrypoint") or "claude"))
    return result


@dataclass(frozen=True, slots=True)
class ClaudeSessionActivity:
    """What Claude's own pid file says the session is doing, and since when."""

    status: str
    changed_at: float


def _epoch_seconds(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    # Claude stamps milliseconds; accept seconds as well.
    return number / 1000.0 if number > 1e11 else number


def claude_session_activity(
    sessions_dir: Path | None = None,
) -> dict[str, ClaudeSessionActivity]:
    """sessionId -> ``status`` and ``statusUpdatedAt`` from Claude's pid files.

    ``status`` is ``busy`` while a turn runs and ``idle`` while Claude waits
    for the next prompt. It is the one signal an Esc interrupt leaves behind,
    because Claude fires no hook for it. A file without both a readable
    status and a readable stamp says nothing.
    """
    base = sessions_dir if sessions_dir is not None else _claude_sessions_dir()
    result: dict[str, ClaudeSessionActivity] = {}
    try:
        candidates = sorted(base.glob("*.json"))
    except OSError:
        return result
    for path in candidates[:512]:
        try:
            if path.stat().st_size > MAX_RECORD_BYTES:
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        session_id = payload.get("sessionId")
        pid = payload.get("pid")
        status = payload.get("status")
        changed_at = _epoch_seconds(payload.get("statusUpdatedAt"))
        if (
            not isinstance(session_id, str)
            or not session_id
            or not isinstance(pid, int)
            or isinstance(pid, bool)
            or pid <= 1
            or not isinstance(status, str)
            or not 0 < len(status.strip()) <= 32
            or changed_at is None
        ):
            continue
        result[session_id] = ClaudeSessionActivity(status.strip().lower(), changed_at)
    return result


def claude_session_details(
    session_id: str,
    pid: int | None = None,
    sessions_dir: Path | None = None,
) -> dict[str, str] | None:
    """``{"name", "cwd"}`` for a Claude session from its own
    ``sessions/<pid>.json`` (the file whose ``sessionId`` matches; ``pid``
    names the file to try first), in the same home as ``claude_session_index``.
    None when unknown."""
    base = sessions_dir if sessions_dir is not None else _claude_sessions_dir()
    candidates: list[Path] = []
    if isinstance(pid, int) and pid > 1:
        candidates.append(base / f"{pid}.json")
    try:
        candidates.extend(sorted(base.glob("*.json"))[:512])
    except OSError:
        pass
    seen: set[Path] = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        try:
            if path.stat().st_size > MAX_RECORD_BYTES:
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict) or payload.get("sessionId") != session_id:
            continue
        details: dict[str, str] = {}
        name = payload.get("name")
        if isinstance(name, str) and name.strip():
            details["name"] = name.strip()[:96]
        cwd = payload.get("cwd")
        if isinstance(cwd, str) and cwd.strip():
            details["cwd"] = cwd
        return details
    return None


# --------------------------------------------------------------------------
# Sweep (runs in the app)


class ProcessSweeper:
    """Find registered sessions whose process is gone."""

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        table_loader=list_processes,
        claude_index_loader=claude_session_index,
        clock=time.time,
        monotonic=time.monotonic,
        watch_processes=None,
    ) -> None:
        self.state_dir = state_dir
        self._table_loader = table_loader
        self._claude_index_loader = claude_index_loader
        self._clock = clock
        self._monotonic = monotonic
        self._watch_processes = watch_processes
        self._watch_identities: dict[int, int] = {}
        self._records_armed_at: dict[AgentProcessRecord, float] = {}
        self._table_captured_at = float("-inf")
        self._table: dict[int, ProcessEntry] = {}
        self._needs_fresh_table = False
        # When a recorded death was last said again, and how many times,
        # with the ``(pid, ended_at_epoch)`` of the record it was said for: a
        # session's next record starts its own count.
        self._reemitted_at: dict[tuple[str, str], tuple[tuple[int, float], float, int]] = {}

    def _refresh_table(self, *, armed_at: float) -> dict[int, ProcessEntry]:
        now = self._monotonic()
        force = self._needs_fresh_table or self._table_captured_at <= armed_at
        self._needs_fresh_table = False
        if force or now - self._table_captured_at >= SWEEP_MIN_INTERVAL_SECONDS or not self._table:
            self._table = dict(
                list_processes(fresh=True) if self._table_loader is list_processes else self._table_loader()
            )
            self._table_captured_at = now
        return self._table

    def _update_watches(self, identities: dict[int, int]) -> None:
        if identities != self._watch_identities:
            if self._watch_processes is not None:
                self._watch_processes(identities)
            self._watch_identities = identities

    def refresh_before_next_sweep(self) -> None:
        self._needs_fresh_table = True

    def sweep(self, sessions: Iterable[tuple[str, str]]) -> list[DeadAgentProcess]:
        return self.classify(sessions)[0]

    def acknowledge_end(self, ended: AgentProcessRecord) -> None:
        write_record(replace(ended, end_delivered=True), state_dir=self.state_dir, replacing=ended)

    def classify(
        self,
        sessions: Iterable[tuple[str, str]],
        *,
        heard: Mapping[tuple[str, str], float] | None = None,
    ) -> tuple[list[DeadAgentProcess], frozenset[tuple[str, str]]]:
        """``(dead sessions, sessions this table just proved alive)``.

        ``heard`` is the newest stamp the caller holds for each session. An
        end said again (``DeadAgentProcess.repeat``) is held back while that
        stamp is newer than the end -- a new turn starting, or a delegate the
        session waits on: the pipeline stamps a line when it arrives, so the
        old end would land as the session's latest word. A held-back repeat
        costs nothing; it goes out on the first sweep after the hold lifts.

        The live set is affirmative only. A session is in it because a
        record named a pid, that pid is in the process table, and its start
        time still matches -- the same three questions that make a session
        dead when any of them fails. A session MISSING from the set is one
        the registry could not vouch for (no record, no readable process
        table, a reused pid), never one it proved alive, so a caller may
        treat membership as "still running" and absence as "no idea".
        """

        wanted = [(p, s) for p, s in dict.fromkeys(sessions) if p and s]
        if not wanted:
            self._records_armed_at.clear()
            self._update_watches({})
            return [], frozenset()
        claude_index: dict[str, ProcessEntry] | None = None
        dead: list[DeadAgentProcess] = []
        live: set[tuple[str, str]] = set()
        wanted_keys = set(wanted)
        for key in list(self._reemitted_at):
            if key not in wanted_keys:
                del self._reemitted_at[key]
        records: list[AgentProcessRecord] = []
        for provider, session_id in wanted:
            if provider in SHARED_HOST_PROVIDERS:
                # The pid on file is the shared host's, alive by design --
                # it says nothing about the session. Not a vouch, and not
                # a death: the silence timer answers for these.
                continue
            record = load_record(provider, session_id, state_dir=self.state_dir)
            if record is None and provider == "claude":
                if claude_index is None:
                    claude_index = self._claude_index_loader()
                entry = claude_index.get(session_id)
                if entry is not None:
                    record = record_agent_process(
                        provider, session_id, entry, state_dir=self.state_dir, now=self._clock()
                    )
            if record is None:
                continue
            records.append(record)

        # Observing the durable record here also works for records written
        # by earlier builds or before reboot. Try to arm every new identity
        # before reading the table, even when kqueue cannot watch that PID.
        active = [record for record in records if record.ended_at_epoch is None]
        previous = self._records_armed_at
        identities = {
            record.pid: (
                self._watch_identities[record.pid]
                if record in previous and record.pid in self._watch_identities
                else round(record.started_at_epoch * 1_000_000)
            )
            for record in active
            if record.started_at_epoch is not None and math.isfinite(record.started_at_epoch)
        }
        self._update_watches(identities)
        armed_at = self._monotonic()
        self._records_armed_at = {record: previous.get(record, armed_at) for record in active}
        table = self._refresh_table(armed_at=max(self._records_armed_at.values(), default=float("-inf")))
        if not table:
            return [], frozenset()

        resolved: dict[int, int] = {}
        for record in records:
            provider, session_id = record.provider, record.session_id
            if record.ended_at_epoch is not None:
                if record.end_delivered or record.end_reason == "hook":
                    # Delivered, or the provider's own end: nothing to say.
                    # ``end_reason`` alone covers records written before
                    # ``end_delivered`` was set for a provider's end.
                    continue
                # An end this sweep wrote, still claimed live past the grace
                # window: its delivery failed. Say it again.
                identity = (record.pid, record.ended_at_epoch)
                said = self._reemitted_at.get((provider, session_id))
                last, repeats = (
                    (said[1], said[2]) if said is not None and said[0] == identity
                    else (record.ended_at_epoch, 0)
                )
                wait = min(REEMIT_AFTER_SECONDS * (2 ** min(repeats, 16)), REEMIT_MAX_INTERVAL_SECONDS)
                newer = None if heard is None else heard.get((provider, session_id))
                if newer is not None and newer > record.ended_at_epoch:
                    continue
                if self._clock() - last >= wait:
                    self._reemitted_at[(provider, session_id)] = (identity, self._clock(), repeats + 1)
                    dead.append(
                        DeadAgentProcess(record, record.end_reason or "process_exited", repeat=True)
                    )
                continue
            alive, reason = process_is_live(record, table)
            if alive:
                live.add((provider, session_id))
                entry = table.get(record.pid)
                started = entry.started_at_epoch if entry is not None else None
                if started is not None:
                    resolved[record.pid] = round(started * 1_000_000)
                elif record.pid in identities:
                    resolved[record.pid] = identities[record.pid]
                continue
            if self._table_captured_at <= self._records_armed_at[record]:
                if record.pid in identities:
                    resolved[record.pid] = identities[record.pid]
                continue
            ended = replace(record, ended_at_epoch=self._clock(), end_reason=reason)
            if write_record(ended, state_dir=self.state_dir, replacing=record):
                dead.append(DeadAgentProcess(ended, reason))
        self._update_watches(resolved)
        armed_at = self._monotonic()
        for record in active:
            if record.pid in resolved and resolved[record.pid] != identities.get(record.pid):
                self._records_armed_at[record] = armed_at
        return dead, frozenset(live)


def _record_file_is_ended(path: Path) -> bool:
    try:
        if path.stat().st_size > MAX_RECORD_BYTES:
            return True
        payload = json.loads(read_private_text(path))
    except (OSError, ValueError):
        # Unreadable is not live.
        return True
    return isinstance(payload, dict) and isinstance(
        payload.get("ended_at_epoch"), (int, float)
    )


def prune_registry(
    *, state_dir: Path | None = None, max_age_seconds: float = 7 * 86400.0, now: float | None = None
) -> int:
    """Delete ended records after ``max_age_seconds`` and any record after twice that.

    A record is written when a session starts and again when it ends, so a
    live agent's file keeps its start time for as long as it runs; only one
    that is marked ended is dropped at the shorter age. Returns the number
    removed."""
    base = registry_dir(state_dir)
    current = time.time() if now is None else now
    removed = 0
    try:
        files = list(base.glob("*/*.json"))
    except OSError:
        return 0
    for path in files[:4096]:
        try:
            age = current - path.stat().st_mtime
        except OSError:
            continue
        if age > max_age_seconds:
            if age <= 2 * max_age_seconds and not _record_file_is_ended(path):
                continue
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


__all__ = [
    "PROVIDER_PROCESS_NAMES",
    "AgentProcessRecord",
    "ClaudeSessionActivity",
    "DeadAgentProcess",
    "ProcessEntry",
    "ProcessSweeper",
    "ProcessTableRefresher",
    "cached_process_table",
    "claude_session_activity",
    "claude_session_details",
    "claude_session_index",
    "discover_agent_process",
    "list_processes",
    "load_record",
    "note_hook_payload",
    "process_is_live",
    "prune_registry",
    "record_agent_process",
    "record_path",
    "registry_dir",
    "write_record",
]
