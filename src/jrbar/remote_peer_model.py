"""Typed remote-peer settings and ledger facts without a transport."""

from __future__ import annotations

import math
import re
import socket
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Final

from .freshness import bounded_age_seconds
from .models import MODE_PRIORITY, AgentMode, AgentStatus
from .peer_ssh import FAILURE_PQ_KEX_MISMATCH, FAILURE_PQ_KEX_UNAVAILABLE
from .state_paths import default_state_dir

MAX_PEERS: Final = 8

MAX_ROWS_PER_PEER: Final = 64

MAX_MERGED_REMOTE_ROWS: Final = 64

DEFAULT_FETCH_TIMEOUT_SECONDS: Final = 4.0

DEFAULT_REFRESH_DEADLINE_SECONDS: Final = 8.0

REMOTE_STALE_AFTER_SECONDS: Final = 120.0

REMOTE_LEDGER_FILE_NAME: Final = "remote-ledger.json"

DEFAULT_REMOTE_LEDGER_PATH: Final = (
    "~/.local/state/jrbar/remote-ledger.json"
)

LEGACY_REMOTE_LEDGER_PATH: Final = (
    "~/.local/state/sidepulse/agent-monitor/remote-ledger.json"
)

MAX_MACHINE_CHARS: Final = 64

FAILURE_UNSAFE_HOST: Final = "unsafe_host"

FAILURE_NO_TRANSPORT: Final = "no_transport"

FAILURE_BREAKER_OPEN: Final = "breaker_open"

FAILURE_DEADLINE_EXCEEDED: Final = "deadline_exceeded"

FAILURE_UNREACHABLE: Final = "unreachable"

FAILURE_TIMED_OUT: Final = "timed_out"

FAILURE_TOO_LARGE: Final = "too_large"

FAILURE_MALFORMED: Final = "malformed"

FAILURE_UNSUPPORTED_VERSION: Final = "unsupported_version"

PEER_FAILURES: Final = frozenset(
    {
        FAILURE_UNSAFE_HOST,
        FAILURE_NO_TRANSPORT,
        FAILURE_PQ_KEX_UNAVAILABLE,
        FAILURE_PQ_KEX_MISMATCH,
        FAILURE_BREAKER_OPEN,
        FAILURE_DEADLINE_EXCEEDED,
        FAILURE_UNREACHABLE,
        FAILURE_TIMED_OUT,
        FAILURE_TOO_LARGE,
        FAILURE_MALFORMED,
        FAILURE_UNSUPPORTED_VERSION,
    }
)

_MACHINE_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}\Z")

MAX_REMOTE_PATH_CHARS: Final = 512

_REMOTE_PATH_FORBIDDEN: Final = frozenset(':*?[]"\'\\ \t')

def machine_name_is_safe(machine: object) -> bool:
    """Whether a display machine name is safe to store and render."""
    if type(machine) is not str or not machine:
        return False
    if len(machine) > MAX_MACHINE_CHARS:
        return False
    return _MACHINE_RE.fullmatch(machine) is not None

def remote_path_is_safe(remote_path: object) -> bool:
    """Whether a remote path may be requested from a peer.

    Absolute or `~`-anchored only, no whitespace, no glob metacharacters
    (one read must stay one read), no `:` (sftp splits `host:path` on it),
    and no `..` traversal segment.
    """
    if type(remote_path) is not str or not remote_path:
        return False
    if len(remote_path) > MAX_REMOTE_PATH_CHARS:
        return False
    if not (remote_path.startswith("/") or remote_path.startswith("~/")):
        return False
    if any(character in _REMOTE_PATH_FORBIDDEN for character in remote_path):
        return False
    if any(_is_control(character) for character in remote_path):
        return False
    return ".." not in remote_path.split("/")

def _is_control(character: str) -> bool:
    return unicodedata.category(character) in {"Cc", "Cf", "Cs", "Co", "Cn"}

def _sanitize_text(value: object, *, limit: int) -> str:
    """Collapse a peer-supplied string to printable, bounded text."""
    if type(value) is not str:
        return ""
    cleaned = "".join(" " if _is_control(character) else character for character in value)
    return " ".join(cleaned.split())[:limit]

@dataclass(frozen=True, slots=True)
class LedgerRow:
    """One row of the merged ledger, local or remote.

    Remote rows carry their machine, are marked remote, and are not
    locally actionable -- clicking through to a session on another Mac is
    not something this viewer can do, and pretending otherwise would put
    the same fact on two rungs.
    """

    status: AgentStatus
    machine: str
    is_remote: bool = False
    source_agent_id: str = ""

    def __post_init__(self) -> None:
        if type(self.status) is not AgentStatus or not machine_name_is_safe(self.machine):
            raise ValueError("invalid ledger row")
        if not self.source_agent_id:
            object.__setattr__(self, "source_agent_id", self.status.agent_id)

    @property
    def key(self) -> str:
        return self.status.agent_id

    @property
    def ledger_label(self) -> str:
        """What the ledger shows. Remote rows always name their machine."""
        if not self.is_remote:
            return self.status.display_name
        return f"{self.status.display_name} ({self.machine})"

    @property
    def priority(self) -> int:
        return self.status.priority

@dataclass(frozen=True, slots=True)
class RemoteLedger:
    """One peer's published ledger, already validated."""

    machine: str
    generated_at: datetime
    rows: tuple[LedgerRow, ...] = ()
    truncated_rows: int = 0
    dropped_rows: int = 0
    #: What the document called itself. Advisory only -- `machine` is the
    #: peer we actually connected to, and that is what labels the rows.
    claimed_machine: str = ""

    def __post_init__(self) -> None:
        if not machine_name_is_safe(self.machine):
            raise ValueError("invalid remote ledger")
        if not self.claimed_machine:
            object.__setattr__(self, "claimed_machine", self.machine)
        if type(self.generated_at) is not datetime or self.generated_at.tzinfo is None:
            raise ValueError("invalid remote ledger")
        if len(self.rows) > MAX_ROWS_PER_PEER:
            raise ValueError("invalid remote ledger")

    def is_stale(
        self,
        now: datetime,
        *,
        stale_after_seconds: float = REMOTE_STALE_AFTER_SECONDS,
    ) -> bool:
        return bounded_age_seconds(now, self.generated_at) > stale_after_seconds

def default_remote_ledger_path(home: Path | None = None) -> Path:
    """Where this machine publishes its ledger for peers to read."""
    return default_state_dir(home) / REMOTE_LEDGER_FILE_NAME

DEFAULT_MACHINE_NAME: Final = "this-mac"

def local_machine_name(fallback: str = DEFAULT_MACHINE_NAME) -> str:
    """This machine's short name, sanitized for the wire and for argv.

    A Mac's ComputerName is free text ("Jonathan's MacBook Pro"), so the
    short hostname label is used and then held to the same rules a peer's
    name is held to. A name we would refuse from a peer is a name we do
    not publish about ourselves.
    """
    try:
        raw = socket.gethostname()
    except OSError:
        raw = ""
    label = _sanitize_text(raw, limit=MAX_MACHINE_CHARS).rstrip(".").split(".")[0]
    return label if machine_name_is_safe(label) else fallback

def publication_settings(
    settings: RemotePeerSettings,
    settings_supplier: Callable[[], RemotePeerSettings] | None = None,
) -> RemotePeerSettings | None:
    """Keep a publication within both its original and current privacy settings."""
    if type(settings) is not RemotePeerSettings:
        return None
    active = settings.normalized()
    if not active.publish_enabled:
        return None
    if settings_supplier is None:
        return active
    try:
        current = settings_supplier()
        if type(current) is not RemotePeerSettings:
            return None
        current = current.normalized()
    except Exception:
        return None
    if not current.publish_enabled:
        return None
    return replace(active, include_messages=active.include_messages and current.include_messages)

@dataclass(frozen=True, slots=True)
class PeerBreaker:
    """Pure breaker state for one host. Open means "do not even try"."""

    host: str
    consecutive_failures: int = 0
    open_until_monotonic: float = 0.0

    def allows(self, now: float) -> bool:
        return float(now) >= self.open_until_monotonic

    def is_open(self, now: float) -> bool:
        return not self.allows(now)

@dataclass(frozen=True, slots=True)
class PeerHealth:
    """What the ledger may honestly say about one peer."""

    machine: str
    host: str
    reachable: bool
    failure: str | None = None
    breaker_open: bool = False
    row_count: int = 0

    def __post_init__(self) -> None:
        if self.failure is not None and self.failure not in PEER_FAILURES:
            raise ValueError("invalid peer failure")

@dataclass(frozen=True, slots=True)
class PeerRefreshResult:
    ledgers: tuple[RemoteLedger, ...] = ()
    health: tuple[PeerHealth, ...] = ()
    breakers: tuple[PeerBreaker, ...] = ()
    attempted: int = 0
    request_settings: RemotePeerSettings | None = None

QUIET_ROUNDS_BEFORE_BACKOFF = 5

QUIET_ROUNDS_BEFORE_LONG_BACKOFF = 15

QUIET_TICKS_TO_SKIP = 2

LONG_QUIET_TICKS_TO_SKIP = 4

def quiet_ticks_to_skip(quiet_rounds: int) -> int:
    """Minute-timer ticks to let pass before the next peer round, given how
    many rounds in a row found no machine to talk to (0 = ask every minute)."""
    if quiet_rounds >= QUIET_ROUNDS_BEFORE_LONG_BACKOFF:
        return LONG_QUIET_TICKS_TO_SKIP
    if quiet_rounds >= QUIET_ROUNDS_BEFORE_BACKOFF:
        return QUIET_TICKS_TO_SKIP
    return 0

@dataclass(frozen=True, slots=True)
class MergedLedger:
    """The one ledger: this desk's agents and every peer's, marked."""

    local_machine: str
    rows: tuple[LedgerRow, ...] = ()
    health: tuple[PeerHealth, ...] = ()
    dropped_remote_rows: int = 0

    @property
    def local_rows(self) -> tuple[LedgerRow, ...]:
        return tuple(row for row in self.rows if not row.is_remote)

    @property
    def remote_rows(self) -> tuple[LedgerRow, ...]:
        return tuple(row for row in self.rows if row.is_remote)

    @property
    def machines(self) -> tuple[str, ...]:
        seen: list[str] = []
        for row in self.rows:
            if row.machine not in seen:
                seen.append(row.machine)
        return tuple(seen)

def merge_ledger(
    *,
    local_statuses: Iterable[AgentStatus],
    local_machine: str,
    peer_ledgers: Iterable[RemoteLedger] = (),
    health: Iterable[PeerHealth] = (),
    now: datetime | None = None,
    stale_after_seconds: float = REMOTE_STALE_AFTER_SECONDS,
    max_remote_rows: int = MAX_MERGED_REMOTE_ROWS,
) -> MergedLedger:
    """Merge local statuses with every peer's rows into one ordered ledger.

    Ordering is urgency first, then LOCAL BEFORE REMOTE at equal urgency:
    at the same priority, the thing on this desk is the thing the owner
    can act on. Rows from a stale peer document are marked stale, which is
    also what keeps them out of the interrupt path.
    """
    if not machine_name_is_safe(local_machine):
        raise ValueError("invalid local machine name")
    moment = now or datetime.now(timezone.utc)
    remote_cap = max(0, min(int(max_remote_rows), MAX_MERGED_REMOTE_ROWS))

    rows: list[LedgerRow] = [
        LedgerRow(status=status, machine=local_machine, is_remote=False)
        for status in local_statuses
        if type(status) is AgentStatus
    ]

    remote: list[LedgerRow] = []
    for ledger in peer_ledgers:
        if type(ledger) is not RemoteLedger:
            continue
        document_stale = ledger.is_stale(moment, stale_after_seconds=stale_after_seconds)
        for row in ledger.rows:
            marked = (
                row
                if not document_stale
                else replace(row, status=replace(row.status, stale=True))
            )
            remote.append(marked)

    remote.sort(key=_row_sort_key)
    dropped = max(0, len(remote) - remote_cap)
    rows.extend(remote[:remote_cap])
    rows.sort(key=_row_sort_key)

    return MergedLedger(
        local_machine=local_machine,
        rows=tuple(rows),
        health=tuple(item for item in health if type(item) is PeerHealth),
        dropped_remote_rows=dropped,
    )

def _row_sort_key(row: LedgerRow) -> tuple[int, int, int, str, str]:
    return (
        MODE_PRIORITY.get(row.status.mode, MODE_PRIORITY[AgentMode.UNKNOWN]),
        1 if row.status.stale else 0,
        1 if row.is_remote else 0,
        row.machine,
        row.status.display_name,
    )

@dataclass(frozen=True, slots=True)
class RemoteInterruptPolicy:
    """Which machines may take a light on THIS desk.

    Muted by default, per machine settable in both directions. This is the
    only place remote rows are allowed to reach the interrupt budget, and
    it is deliberately not the ledger: the ledger shows everything, the
    LEDs are peripheral attention for the machine you are sitting at.
    """

    default_muted: bool = True
    unmuted_machines: frozenset[str] = field(default_factory=frozenset)
    muted_machines: frozenset[str] = field(default_factory=frozenset)

    def allows_machine(self, machine: object) -> bool:
        if type(machine) is not str:
            return False
        if machine in self.muted_machines:
            return False
        if machine in self.unmuted_machines:
            return True
        return not self.default_muted

    def with_machine_muted(self, machine: str, muted: bool) -> RemoteInterruptPolicy:
        return replace(
            self,
            unmuted_machines=(
                frozenset(self.unmuted_machines - {machine})
                if muted
                else frozenset(self.unmuted_machines | {machine})
            ),
            muted_machines=(
                frozenset(self.muted_machines | {machine})
                if muted
                else frozenset(self.muted_machines - {machine})
            ),
        )

def interrupt_eligible_rows(
    merged: MergedLedger,
    policy: RemoteInterruptPolicy | None = None,
) -> tuple[LedgerRow, ...]:
    """The rows permitted to reach the interrupt budget.

    Local rows always. Remote rows only when the owner has unmuted that
    machine, and never while stale -- a stale remote row is not proof that
    anything is still waiting.
    """
    active = policy if type(policy) is RemoteInterruptPolicy else RemoteInterruptPolicy()
    eligible: list[LedgerRow] = []
    for row in merged.rows:
        if not row.is_remote:
            eligible.append(row)
            continue
        if row.status.stale:
            continue
        if active.allows_machine(row.machine):
            eligible.append(row)
    return tuple(eligible)

def interrupt_eligible_statuses(
    merged: MergedLedger,
    policy: RemoteInterruptPolicy | None = None,
) -> tuple[AgentStatus, ...]:
    """The same selection, shaped for consumers that take statuses."""
    return tuple(row.status for row in interrupt_eligible_rows(merged, policy))

@dataclass(frozen=True, slots=True)
class RemotePeerSettings:
    """Everything the owner can turn on, off, or dial. Off by default."""

    enabled: bool = False
    publish_enabled: bool = False
    include_messages: bool = False
    remote_interrupts_muted: bool = True
    unmuted_machines: tuple[str, ...] = ()
    muted_machines: tuple[str, ...] = ()
    max_peers: int = MAX_PEERS
    per_peer_timeout_seconds: float = DEFAULT_FETCH_TIMEOUT_SECONDS
    refresh_deadline_seconds: float = DEFAULT_REFRESH_DEADLINE_SECONDS
    remote_ledger_path: str = DEFAULT_REMOTE_LEDGER_PATH
    require_pq_kex: bool = False

    def normalized(self) -> RemotePeerSettings:
        return RemotePeerSettings(
            enabled=self.enabled is True,
            require_pq_kex=self.require_pq_kex is True,
            publish_enabled=self.publish_enabled is True,
            include_messages=self.include_messages is True,
            remote_interrupts_muted=self.remote_interrupts_muted is not False,
            unmuted_machines=_machine_tuple(self.unmuted_machines),
            muted_machines=_machine_tuple(self.muted_machines),
            max_peers=_peer_limit(self.max_peers),
            per_peer_timeout_seconds=_clamp(
                self.per_peer_timeout_seconds, 0.5, DEFAULT_FETCH_TIMEOUT_SECONDS * 4
            ),
            refresh_deadline_seconds=_clamp(
                self.refresh_deadline_seconds, 1.0, DEFAULT_REFRESH_DEADLINE_SECONDS * 4
            ),
            remote_ledger_path=(
                self.remote_ledger_path
                if remote_path_is_safe(self.remote_ledger_path)
                and self.remote_ledger_path != LEGACY_REMOTE_LEDGER_PATH
                else DEFAULT_REMOTE_LEDGER_PATH
            ),
        )

    def interrupt_policy(self) -> RemoteInterruptPolicy:
        normalized = self.normalized()
        return RemoteInterruptPolicy(
            default_muted=normalized.remote_interrupts_muted,
            unmuted_machines=frozenset(normalized.unmuted_machines),
            muted_machines=frozenset(normalized.muted_machines),
        )

    def to_dict(self) -> dict[str, object]:
        normalized = self.normalized()
        return {
            "enabled": normalized.enabled,
            "require_pq_kex": normalized.require_pq_kex,
            "publish_enabled": normalized.publish_enabled,
            "include_messages": normalized.include_messages,
            "remote_interrupts_muted": normalized.remote_interrupts_muted,
            "unmuted_machines": list(normalized.unmuted_machines),
            "muted_machines": list(normalized.muted_machines),
            "max_peers": normalized.max_peers,
            "per_peer_timeout_seconds": normalized.per_peer_timeout_seconds,
            "refresh_deadline_seconds": normalized.refresh_deadline_seconds,
            "remote_ledger_path": normalized.remote_ledger_path,
        }

    @classmethod
    def from_dict(cls, raw: object) -> RemotePeerSettings:
        if not isinstance(raw, Mapping):
            return cls()
        defaults = cls(require_pq_kex=raw.get("require_pq_kex") is True)
        try:
            return cls(
                enabled=raw.get("enabled", defaults.enabled) is True,
                require_pq_kex=defaults.require_pq_kex,
                publish_enabled=raw.get("publish_enabled", defaults.publish_enabled) is True,
                include_messages=raw.get("include_messages", defaults.include_messages) is True,
                remote_interrupts_muted=(
                    raw.get("remote_interrupts_muted", defaults.remote_interrupts_muted) is not False
                ),
                unmuted_machines=_machine_tuple(raw.get("unmuted_machines", ())),
                muted_machines=_machine_tuple(raw.get("muted_machines", ())),
                max_peers=int(raw.get("max_peers", defaults.max_peers)),
                per_peer_timeout_seconds=float(
                    raw.get("per_peer_timeout_seconds", defaults.per_peer_timeout_seconds)
                ),
                refresh_deadline_seconds=float(
                    raw.get("refresh_deadline_seconds", defaults.refresh_deadline_seconds)
                ),
                remote_ledger_path=str(
                    raw.get("remote_ledger_path", defaults.remote_ledger_path)
                ),
            ).normalized()
        except (OverflowError, TypeError, ValueError):
            return defaults

def _peer_limit(value: object) -> int:
    try:
        return max(0, min(int(value), MAX_PEERS))
    except (OverflowError, TypeError, ValueError):
        return MAX_PEERS

def _machine_tuple(values: object) -> tuple[str, ...]:
    if isinstance(values, str) or not isinstance(values, Iterable):
        return ()
    ordered: list[str] = []
    for value in values:
        if machine_name_is_safe(value) and value not in ordered:
            ordered.append(value)
        if len(ordered) >= MAX_PEERS:
            break
    return tuple(ordered)

def _clamp(value: object, low: float, high: float) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return low
    if not math.isfinite(number):
        return low
    return max(low, min(high, number))
