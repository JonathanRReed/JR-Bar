"""Says once that JR-Bar was not running while agents worked.

While the daemon runs it touches ``last-alive`` once a minute. When it starts
and that file is old, and hook events were queued in between, History gets one
line for the gap, plus the turns that finished in it. Those turns sit in the
hook spool: the ordinary drain replays an event younger than half an hour, and
nothing else ever read the older ones or the overflow file
(``hook_pending``). Everything here is history. Nothing it adds may alert.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Final

from .activity_ledger import (
    MAX_ACTIVITY_DETAIL_LENGTH,
    ActivityEntry,
    ActivityKind,
    ActivityLedger,
    safe_activity_text,
)
from .hook_pending import (
    MAX_PENDING_FILE_BYTES,
    OVERFLOW_SUFFIX,
    PENDING_REPLAY_HORIZON_SECONDS,
    orphaned_drain_files,
    pending_hook_files,
    request_from_pending_line,
)
from .private_io import atomic_private_write, ensure_private_file, read_private_text
from .provider_ids import canonical_provider_id

ALIVE_NAME: Final = "last-alive"
GAPS_NAME: Final = "daemon-gaps.json"
ALIVE_EVERY_SECONDS: Final = 60.0
#: A shorter gap is an update or a restart. The stamp can be a minute old when
#: the daemon dies, so a gap this long lasted two minutes or more.
MIN_GAP_SECONDS: Final = 180.0
MAX_GAPS: Final = 20
#: Half of what History holds, so a long gap never pushes out all that came before.
MAX_RECOVERED_TURNS: Final = 100
#: The same turn read twice can carry two clocks this far apart.
_SAME_TURN_SECONDS: Final = 5.0

# Most lines are tool calls. Only one that can end a turn is parsed whole.
_QUEUED_AT = re.compile(rb'"queued_at_ms"\s*:\s*(\d{1,16})')
_MAY_FINISH = re.compile(rb'[Ss]top\\"|on_session_end')


@dataclass(frozen=True, slots=True)
class Gap:
    start: float
    end: float
    finished: int


@dataclass(frozen=True, slots=True)
class FinishedTurn:
    agent_id: str
    provider: str
    at: float
    label: str


@dataclass(frozen=True, slots=True)
class Findings:
    gap: Gap | None
    turns: tuple[FinishedTurn, ...]


class DaemonGap:
    """One daemon's gap: made at launch, before the spool is drained."""

    def __init__(self, state_dir: Path, *, now: float, log: Callable[[str], None] = lambda _line: None) -> None:
        self._alive = state_dir / ALIVE_NAME
        self._store = state_dir / GAPS_NAME
        self._log = log
        self._started = now
        self._touched: float | None = None
        self._recovered_until = 0.0
        self.gaps: tuple[Gap, ...] = ()
        self._load()
        try:
            self._last_alive: float | None = os.lstat(self._alive).st_mtime
        except OSError:
            self._last_alive = None  # the first run that keeps the stamp
        # Held open: the drain renames and removes these files while they are read here.
        self._spool: list[tuple[bool, BinaryIO]] = []
        for path in (*orphaned_drain_files(state_dir), *pending_hook_files(state_dir)):
            self._hold(path, overflow=False)
        for path in sorted(state_dir.glob(f"*{OVERFLOW_SUFFIX}")):
            self._hold(path, overflow=True)

    def _hold(self, path: Path, *, overflow: bool) -> None:
        try:
            self._spool.append((overflow, os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb")))
        except OSError:
            return

    def touch(self, now: float) -> None:
        """Say the daemon is alive, at most once a minute."""
        if self._touched is not None and 0.0 <= now - self._touched < ALIVE_EVERY_SECONDS:
            return
        self._touched = now
        try:
            try:
                os.utime(self._alive, (now, now), follow_symlinks=False)
            except FileNotFoundError:
                ensure_private_file(self._alive)
                os.utime(self._alive, (now, now), follow_symlinks=False)
        except OSError as exc:
            self._log(f"daemon gap: no alive stamp: {exc.__class__.__name__}")

    def stop(self, now: float) -> None:
        """A clean stop: the gap starts here."""
        self._touched = None
        self.touch(now)

    def find(self) -> Findings:
        """Read the spool as it was at launch. Safe off the main thread."""
        turns: dict[tuple[str, float], FinishedTurn] = {}
        in_gap: set[str] = set()
        first_event: float | None = None
        start, end = self._last_alive, self._started
        spool, self._spool = self._spool, []
        for overflow, handle in spool:
            with handle:
                for line, queued_at in _lines(handle):
                    if queued_at > end:
                        continue
                    inside = start is not None and queued_at > start
                    if inside and (first_event is None or queued_at < first_event):
                        first_event = queued_at
                    if not _MAY_FINISH.search(line):
                        continue
                    lost = (queued_at > self._recovered_until if overflow
                            else end - queued_at > PENDING_REPLAY_HORIZON_SECONDS)
                    if not (lost or inside):
                        continue
                    turn = _finished_turn(line)
                    if turn is None:
                        continue
                    if inside:
                        in_gap.add(turn.agent_id)
                    if lost:
                        turns[turn.agent_id, turn.at] = turn
        gap = None
        if (start is not None and first_event is not None
                and end - start >= MIN_GAP_SECONDS and end - first_event >= MIN_GAP_SECONDS):
            gap = Gap(start, end, len(in_gap))
        newest = sorted(turns.values(), key=lambda turn: turn.at)[-MAX_RECOVERED_TURNS:]
        return Findings(gap, tuple(newest))

    def start(self, on_main: Callable[[Callable[[], None]], object], record: Callable[[Findings], bool]) -> None:
        """Read the spool on a thread, then ``record`` what it held on the main one."""

        def settle(found: Findings) -> None:
            if (found.gap or found.turns) and record(found):
                self._remember(found.gap)

        def run() -> None:
            try:
                found = self.find()
            except Exception as exc:  # The note is a courtesy. The daemon goes on without it.
                self._log(f"daemon gap: spool not read: {exc.__class__.__name__}")
                return
            on_main(lambda: settle(found))

        threading.Thread(target=run, name="JRBarDaemonGap", daemon=True).start()

    def _remember(self, gap: Gap | None) -> None:
        if gap is not None:
            self.gaps = (*self.gaps, gap)[-MAX_GAPS:]
        self._recovered_until = self._started
        document = {
            "version": 1, "recovered_until": self._recovered_until,
            "gaps": [{"start": gap.start, "end": gap.end, "finished": gap.finished} for gap in self.gaps],
        }
        try:
            atomic_private_write(self._store, json.dumps(document, separators=(",", ":")) + "\n")
        except (OSError, ValueError) as exc:
            self._log(f"daemon gap: not saved: {exc.__class__.__name__}")

    def _load(self) -> None:
        try:
            document = json.loads(read_private_text(self._store, max_bytes=64 * 1024))
            gaps = tuple(
                Gap(float(row["start"]), float(row["end"]), int(row["finished"])) for row in document["gaps"]
            )
            self._recovered_until = float(document["recovered_until"])
            self.gaps = gaps[-MAX_GAPS:]
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self._log(f"daemon gap: earlier gaps not read: {exc.__class__.__name__}")

    def history_rows(self, *, since: float | None, last_seen: float) -> list[dict[str, object]]:
        return [
            {"at": gap.end, "kind": "not_running", "provider": None, "session": None,
             "label": "JR-Bar was not running", "detail": None, "duration": gap.end - gap.start,
             "finished": gap.finished, "unseen": gap.end > last_seen}
            for gap in reversed(self.gaps) if since is None or gap.end >= since
        ]


def _lines(handle: BinaryIO) -> Iterable[tuple[bytes, float]]:
    size = os.fstat(handle.fileno()).st_size
    if size > MAX_PENDING_FILE_BYTES:
        handle.seek(size - MAX_PENDING_FILE_BYTES)
        handle.readline()
    for line in handle:
        found = _QUEUED_AT.search(line, 0, 512)
        if found is not None:
            yield line, int(found[1]) / 1000.0


def _finished_turn(line: bytes) -> FinishedTurn | None:
    """The main session's finished turn on this spool line, if it is one."""
    from .core_projection import session_label
    from .hook import _normalized_hook_record, format_hook_payload, infer_provider_from_hook_line
    from .provider_adapters import NormalizedProviderRecord, ProviderEventName

    request = request_from_pending_line(line.decode("utf-8", errors="replace"), log_path_for=lambda name: f"/{name}.jsonl")
    if request is None or request.queued_at_epoch is None:
        return None
    payload = format_hook_payload(
        request.provider, request.payload_text, include_origin=False, admitted_at=request.queued_at_epoch,
    )
    provider = infer_provider_from_hook_line(request.provider, payload)
    record = _normalized_hook_record(provider, payload)
    if (type(record) is not NormalizedProviderRecord or record.event_name is not ProviderEventName.STOP
            or record.provider_work_id is None or record.parent_work_id is not None):
        return None
    event = payload.get("event") if isinstance(payload.get("event"), dict) else payload
    if event.get("subagentType") or event.get("subagent_type"):
        return None  # Grok's sub-agents name no parent
    session = record.provider_work_id.value
    agent_id = f"{canonical_provider_id(provider)}:session:{session}"
    cwd = event.get("cwd")
    label = session_label(
        provider=provider, session_id=session, agent_id=agent_id, display_name=None,
        cwd=cwd if isinstance(cwd, str) else None, extras=None,
    )
    return FinishedTurn(agent_id, provider, record.occurred_at_epoch, label)


def history_entries(turns: Iterable[FinishedTurn], ledger: ActivityLedger) -> tuple[ActivityEntry, ...]:
    """``turns`` as History rows, without the ones History already has."""
    known: dict[str | None, list[float]] = {}
    for entry in ledger.entries:
        if entry.kind is ActivityKind.COMPLETED:
            known.setdefault(entry.subject_id, []).append(entry.occurred_at_epoch)
    return tuple(
        ActivityEntry(ActivityKind.COMPLETED, turn.at,
                      safe_activity_text(turn.label, MAX_ACTIVITY_DETAIL_LENGTH), turn.provider, turn.agent_id)
        for turn in turns
        if all(abs(at - turn.at) > _SAME_TURN_SECONDS for at in known.get(turn.agent_id, ()))
    )


__all__ = ["DaemonGap", "Findings", "FinishedTurn", "Gap", "history_entries"]
