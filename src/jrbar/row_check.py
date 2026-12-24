"""Checks each live row against what the agent itself wrote down. LOG ONLY.

A row changes when a hook arrives, so a hook that never came leaves it wrong.
This asks the agent's own record instead: Claude's session file and the end of
the transcript, the end of Codex's session file, T3's last reading. When two
checks in a row disagree with the row, one line goes to ``row-checks.log``
saying what would have changed and why. No row changes here.

Each row is looked at once a minute at most. A file is read only when it
changed, and only its last 64 KB. Nothing here starts a process. The log holds
no prompt, title, path or account id, and a row is named by a hash.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

from .models import AgentMode, AgentStatus, parse_utc_datetime
from .private_io import append_private_text, atomic_private_write
from .process_registry import ClaudeSessionActivity, claude_session_activity

LOG_NAME: Final = "row-checks.log"
MAX_LOG_BYTES: Final = 256 * 1024
CHECK_EVERY_SECONDS: Final = 60.0
PASS_EVERY_SECONDS: Final = 30.0
#: A row or a file heard from this recently is still moving.
QUIET_SECONDS: Final = 30.0
MAX_ROWS_PER_PASS: Final = 32
TAIL_BYTES: Final = 64 * 1024
#: A file not found is looked for again after this long.
_LOOK_AGAIN_SECONDS: Final = 3600.0
#: Finding a file asks every project folder, so a pass finds only a few.
MAX_SEARCHES_PER_PASS: Final = 4
#: A hook and the transcript line for the same moment can be this far apart.
_SAME_MOMENT_SECONDS: Final = 3.0

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_UUID7 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}")
_WORKING: Final = frozenset({AgentMode.WORKING, AgentMode.TOOL_RUNNING})
_RESTING: Final = frozenset({AgentMode.COMPLETED, AgentMode.IDLE_READY})
#: Called ended because it was silent, which the agent's own record can settle.
_GUESSED: Final = frozenset({AgentMode.ENDED_UNCONFIRMED})


@dataclass(frozen=True, slots=True)
class Evidence:
    """What one source says: ``working``, ``finished`` or ``interrupted``."""

    state: str
    why: str
    at: float


@dataclass(slots=True)
class _Row:
    checked_at: float = 0.0
    path: Path | None = None
    looked_at: float = float("-inf")
    signature: tuple[int, int, int] | None = None
    evidence: Evidence | None = None
    #: The disagreement seen last time, and whether it is already in the log.
    pending: tuple[str, float] | None = None
    logged: tuple[str, float] | None = None


@dataclass(slots=True)
class RowChecker:
    log_path: Path
    claude_roots: Callable[[], Iterable[Path]]
    codex_roots: Callable[[], Iterable[Path]]
    claude_activity: Callable[[], Mapping[str, ClaudeSessionActivity]] = claude_session_activity
    log: Callable[[str], None] = lambda _line: None
    checked: int = 0
    cpu_seconds: float = 0.0
    _rows: dict[str, _Row] = field(default_factory=dict)
    _last_pass: float = float("-inf")
    _searches: int = 0

    def run(self, rows: Iterable[AgentStatus], *, t3: Mapping[str, AgentStatus], now: float) -> None:
        """One pass, when one is due. ``t3`` is T3's last reading by agent id."""
        if 0.0 <= now - self._last_pass < PASS_EVERY_SECONDS:
            return
        self._last_pass = now
        self._searches = 0
        began = time.thread_time()
        live = {row.agent_id: row for row in rows if not row.stale}
        for agent_id in [*self._rows]:
            if agent_id not in live:
                self._follow_up(agent_id, self._rows.pop(agent_id), None, now)
        due = sorted(
            (row for row in live.values()
             if (row.mode in _WORKING | _RESTING | _GUESSED or row.is_hard_ask)
             and now - row.updated_at.timestamp() >= QUIET_SECONDS
             and now - self._rows.setdefault(row.agent_id, _Row()).checked_at >= CHECK_EVERY_SECONDS),
            key=lambda row: self._rows[row.agent_id].checked_at,
        )[:MAX_ROWS_PER_PASS]
        activity: Mapping[str, ClaudeSessionActivity] = {}
        if any(row.provider == "claude" and not row.is_subagent for row in due):
            activity = self.claude_activity()
        for row in due:
            state = self._rows[row.agent_id]
            state.checked_at = now
            self.checked += 1
            self._follow_up(row.agent_id, state, row, now)
            self._judge(row, state, self._gather(row, state, activity, t3.get(row.agent_id), now), now)
        self.cpu_seconds += time.thread_time() - began

    def _gather(self, row: AgentStatus, state: _Row, activity: Mapping[str, ClaudeSessionActivity],
                t3: AgentStatus | None, now: float) -> list[Evidence]:
        found = [self._transcript(row, state, now)]
        if row.provider == "claude" and not row.is_subagent and (own := activity.get(row.session_id or "")):
            if own.status in {"busy", "idle"}:
                found.append(Evidence("working" if own.status == "busy" else "finished",
                                      f"claude_session_{own.status}", own.changed_at))
        if t3 is not None and not t3.stale and t3.t3_thread_id:
            t3_state = "working" if t3.mode in _WORKING else "finished" if t3.mode in _RESTING else None
            if t3_state is not None:
                found.append(Evidence(t3_state, f"t3_{t3.mode.value}", t3.updated_at.timestamp()))
        return [evidence for evidence in found if evidence is not None]

    def _judge(self, row: AgentStatus, state: _Row, found: list[Evidence], now: float) -> None:
        heard = row.updated_at.timestamp()
        # Older than the row's own last event: it says nothing about now.
        found = [evidence for evidence in found if evidence.at >= heard - _SAME_MOMENT_SECONDS]
        change = None
        if found and len({evidence.state == "working" for evidence in found}) == 1:
            change = _change(row, found[0], heard, now)
        if change is None:
            state.pending = None
            return
        claim = (change, heard)
        if state.pending != claim:
            state.pending = claim  # wait for a second look
            return
        if state.logged == claim:
            return
        state.logged = claim
        self._write({
            "at": round(now), "row": _name(row.agent_id), "provider": row.provider,
            "kind": "sub-agent" if row.is_subagent else "agent", "shows": row.mode.value,
            "would": change, "why": sorted({evidence.why for evidence in found}),
            "row_quiet": round(now - heard), "evidence_age": round(now - max(evidence.at for evidence in found)),
        })

    def _follow_up(self, agent_id: str, state: _Row, row: AgentStatus | None, now: float) -> None:
        """What the row did after a logged claim, so the claim can be graded."""
        if state.logged is None or (row is not None and row.updated_at.timestamp() == state.logged[1]):
            return
        later = "left" if row is None else row.mode.value
        self._write({"at": round(now), "row": _name(agent_id), "would": state.logged[0], "later": later,
                     "after": round(now - state.logged[1]) if row is None
                     else round(row.updated_at.timestamp() - state.logged[1])})
        state.logged = None

    def _transcript(self, row: AgentStatus, state: _Row, now: float) -> Evidence | None:
        reader = {"claude": _claude_end, "codex": _codex_end}.get(row.provider)
        if reader is None:
            return None
        if state.path is None:
            if now - state.looked_at < _LOOK_AGAIN_SECONDS or self._searches >= MAX_SEARCHES_PER_PASS:
                return None
            self._searches += 1
            state.looked_at = now
            try:
                state.path = self._find(row)
            except OSError:
                return None
            if state.path is None:
                return None
        try:
            info = os.stat(state.path)
            signature = (info.st_ino, info.st_size, info.st_mtime_ns)
            if signature != state.signature:
                state.evidence = reader(_tail(state.path), row.is_subagent)
                state.signature = signature
        except OSError:
            state.path = state.signature = state.evidence = None
        return state.evidence

    def _find(self, row: AgentStatus) -> Path | None:
        owner, session = row.agent_id.split(":", 2)[-1], row.session_id or ""
        if not _ID.fullmatch(owner):
            return None
        if row.provider == "claude":
            if not _ID.fullmatch(session):
                return None
            leaf = f"{session}/subagents/agent-{owner}.jsonl" if row.is_subagent else f"{session}.jsonl"
            return _in_a_project(self.claude_roots(), leaf)
        if not _UUID7.fullmatch(owner):
            return None
        # The id carries the moment it was made, and Codex files by that local day.
        made = datetime.fromtimestamp(int(owner[:8] + owner[9:13], 16) / 1000.0)
        days = {(made + timedelta(minutes=shift)).strftime("%Y/%m/%d") for shift in (-5, 0, 5)}
        return next((path for root in self.codex_roots() for day in sorted(days)
                     for path in (root / day).glob(f"*-{owner}.jsonl")), None)

    def _write(self, entry: dict[str, object]) -> None:
        try:
            append_private_text(self.log_path, json.dumps(entry, separators=(",", ":")) + "\n")
            if self.log_path.stat().st_size > MAX_LOG_BYTES:
                newest = self.log_path.read_bytes()[-MAX_LOG_BYTES // 2:].partition(b"\n")[2]
                atomic_private_write(self.log_path, newest.decode("utf-8"))
        except (OSError, ValueError) as exc:
            self.log(f"row check: not logged: {exc.__class__.__name__}")

    def report(self) -> dict[str, object]:
        """Counts for ``jrbar doctor``. The totals come from the log, so they outlive a restart."""
        would: Counter[str] = Counter()
        later: Counter[str] = Counter()
        try:
            lines = self.log_path.read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError):
            lines = []
        for line in lines:
            try:
                entry = json.loads(line)
                if "later" in entry:
                    later[str(entry["later"])] += 1
                else:
                    would[str(entry["would"])] += 1
            except (ValueError, TypeError, KeyError):
                continue
        return {"log_only": True, "checked": self.checked, "cpu_ms": round(self.cpu_seconds * 1000, 1),
                "would": dict(would), "later": dict(later)}


def _change(row: AgentStatus, evidence: Evidence, heard: float, now: float) -> str | None:
    """What the row would become, or None when it already fits."""
    if row.is_hard_ask:
        # A record that moved on after the ask is a guess that it was answered.
        # A guess may quiet an ask. Only its own call's result closes one.
        moved_on = evidence.at > heard + _SAME_MOMENT_SECONDS and evidence.why != "transcript_tool_open"
        return "quiet_ask" if moved_on else None
    if evidence.state == "working":
        return "working" if row.mode in _RESTING | _GUESSED and evidence.at > heard + _SAME_MOMENT_SECONDS else None
    if row.mode in _WORKING | _GUESSED and now - evidence.at >= QUIET_SECONDS:
        return evidence.state
    return None


def _name(agent_id: str) -> str:
    return hashlib.sha256(agent_id.encode()).hexdigest()[:12]


def _in_a_project(roots: Iterable[Path], leaf: str) -> Path | None:
    """``leaf`` in whichever project folder has it. Many times cheaper than ``glob``."""
    for root in roots:
        for folder in os.listdir(root):
            path = f"{root}/{folder}/{leaf}"
            if os.path.isfile(path):
                return Path(path)
    return None


def _tail(path: Path) -> list[bytes]:
    """The file's last whole lines, newest first."""
    descriptor = os.open(path, os.O_RDONLY)
    with os.fdopen(descriptor, "rb") as handle:
        start = max(0, os.fstat(descriptor).st_size - TAIL_BYTES)
        handle.seek(start)
        data = handle.read(TAIL_BYTES)
    if start:
        data = data.partition(b"\n")[2]
    return data[: data.rfind(b"\n") + 1].splitlines()[::-1]


def _entries(lines: list[bytes]) -> Iterable[tuple[dict, float]]:
    for line in lines:
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict) and (at := parse_utc_datetime(entry.get("timestamp"))) is not None:
            yield entry, at.timestamp()


def _claude_end(lines: list[bytes], worker: bool) -> Evidence | None:
    for entry, at in _entries(lines):
        if entry.get("type") not in {"user", "assistant"} or entry.get("isMeta") or (
                not worker and entry.get("isSidechain")):
            continue
        message = entry.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        blocks = [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []
        if entry["type"] == "assistant":
            if entry.get("isApiErrorMessage"):
                return Evidence("finished", "transcript_api_error", at)
            if any(block.get("type") == "tool_use" for block in blocks):
                return Evidence("working", "transcript_tool_open", at)
            if message and message.get("stop_reason") in {"end_turn", "stop_sequence", "max_tokens", "refusal"}:
                return Evidence("finished", "transcript_turn_ended", at)
            return None  # a part of a message still being written
        text = content if isinstance(content, str) else next(
            (block.get("text") for block in blocks if block.get("type") == "text"), None)
        if isinstance(text, str) and text.startswith("[Request interrupted by user"):
            return Evidence("interrupted", "transcript_interrupted", at)
        return Evidence("working", "transcript_input_taken", at)
    return None


def _codex_end(lines: list[bytes], _worker: bool) -> Evidence | None:
    newest: float | None = None
    for entry, at in _entries(lines):
        payload = entry.get("payload")
        kind = payload.get("type") if isinstance(payload, dict) else None
        if entry.get("type") == "event_msg" and kind in {"task_complete", "turn_aborted"}:
            if newest is not None:
                return None  # rows after the end of a turn, and no new turn seen
            return Evidence("finished" if kind == "task_complete" else "interrupted", f"transcript_{kind}", at)
        if entry.get("type") == "event_msg" and kind == "task_started":
            return Evidence("working", "transcript_turn_open", newest or at)
        if entry.get("type") == "response_item":
            newest = newest or at
    return Evidence("working", "transcript_turn_open", newest) if newest is not None else None


__all__ = ["LOG_NAME", "Evidence", "RowChecker"]
