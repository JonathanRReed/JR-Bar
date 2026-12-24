"""Bounded FIFO hook processing with guarded local admission and drain receipts."""

from __future__ import annotations

import json
import math
import os
import select
import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Final

from . import audit
from .hook_dedupe import ResidentDeduplicators
from .hook_ingress_protocol import (
    HOOK_INGRESS_KIND_STATUSLINE,
    MAX_HOOK_INGRESS_WIRE_BYTES,
    OVERSIZE_UNREADABLE_RECORDS,
    HookIngressDisposition,
    HookIngressRequest,
    decode_hook_ingress_request,
    default_hook_ingress_socket_path,
    encode_hook_ingress_response,
    explain_hook_ingress_refusal,
)
from .hook_pending import PENDING_REPLAY_HORIZON_SECONDS, nudge_pending_drains, spool_failed_hook
from .ipc import (
    ProviderRefreshHint,
    _accept_one,
    _AcceptWakeup,
    _bind_socket_in_guard,
    _existing_socket_refuses_connections,
    _identity,
    _same_uid_peer,
    _SocketPathGuard,
)
from .private_io import ensure_private_directory
from .state_paths import default_state_dir

# Outstanding hooks (running plus queued). 32 filled in ten seconds of
# parallel agents on 2026-09-22 and every refusal past it was lost; the
# shim now spools a refusal, and this bound is sized so it rarely has to.
MAX_HOOK_INGRESS_ACCEPTED: Final = 128
# The count alone would let 128 one-megabyte payloads sit in memory; the
# queue also refuses once the payloads it holds pass this many bytes.
MAX_HOOK_INGRESS_OUTSTANDING_BYTES: Final = 16 * 1024 * 1024
MAX_HOOK_INGRESS_METRIC_COUNT: Final = 10_000
HOOK_INGRESS_READ_TIMEOUT_SECONDS: Final = 0.25
# Whole-connection budget, not per-recv: a trickling client that keeps
# the byte stream just barely alive still dies at this deadline instead
# of holding a worker slot for hours.
HOOK_INGRESS_CONNECTION_DEADLINE_SECONDS: Final = 5.0
# Bound on simultaneous inbound readers. A trickling peer cannot serialize
# every hook behind it. Readers are reused and the surplus retire when idle.
MAX_HOOK_INGRESS_CONNECTIONS: Final = 8
HOOK_INGRESS_READER_IDLE_SECONDS: Final = 15.0
HOOK_INGRESS_LISTEN_BACKLOG: Final = 32
# A parked ``--decide`` connection hands its worker slot back before it
# waits (answer_decisions.py bounds how many wait at once), so a burst of
# PermissionRequests held for a click never starves ordinary hooks of the
# eight slots above.
HOOK_DECISION_SEND_TIMEOUT_SECONDS: Final = 1.0
# While the daemon's launch finishes draining the shim's spool (hook_pending),
# live hooks are accepted but processed after it, so a spooled prompt never
# lands on top of the Stop that followed it. A drain that is somehow still
# going this long after the hold began ends the hold (for every hook, not one
# at a time) rather than starve live state.
HOOK_BACKLOG_HOLD_LIMIT_SECONDS: Final = 300.0
# How often a held worker looks up from the hold to see whether the service
# is closing.
HOOK_BACKLOG_HOLD_POLL_SECONDS: Final = 0.25
_CHECKPOINT_IDLE_SECONDS = 2.0
MAX_HOOKS_PER_LOG_SYNC: Final = 16


class HookIngressOutcome(str, Enum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REFUSED_FULL = "refused_full"
    REFUSED_CLOSED = "refused_closed"
    REFUSED_INVALID = "refused_invalid"
    REJECTED_SHUTDOWN_TIMEOUT = "rejected_shutdown_timeout"


@dataclass(frozen=True, slots=True)
class HookIngressReceipt:
    sequence: int
    outcome: HookIngressOutcome
    request: HookIngressRequest | None = field(default=None, repr=False, compare=False)
    error_code: str | None = None
    result: object = field(default=None, repr=False, compare=False)
    #: For a refused frame: why (a ``HOOK_FRAME_REFUSALS`` code), the
    #: provider its header named when that is a known id, and its length.
    #: Content free, so the rejection log can say which agent lost what.
    refusal: str | None = None
    refused_provider: str | None = None
    frame_bytes: int | None = None

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence <= 0:
            raise ValueError("invalid hook ingress receipt sequence")
        if type(self.outcome) is not HookIngressOutcome:
            raise ValueError("invalid hook ingress receipt outcome")
        expected_error = {
            HookIngressOutcome.SUCCEEDED: None,
            HookIngressOutcome.FAILED: "processing_failed",
            HookIngressOutcome.REFUSED_FULL: "refused_full",
            HookIngressOutcome.REFUSED_CLOSED: "refused_closed",
            HookIngressOutcome.REFUSED_INVALID: "refused_invalid",
            HookIngressOutcome.REJECTED_SHUTDOWN_TIMEOUT: "shutdown_timeout",
        }[self.outcome]
        if self.error_code != expected_error:
            raise ValueError("invalid hook ingress receipt error code")
        if self.request is not None and type(self.request) is not HookIngressRequest:
            raise ValueError("invalid hook ingress receipt request")

    @property
    def provider(self) -> str | None:
        return self.refused_provider if self.request is None else self.request.provider


@dataclass(frozen=True, slots=True)
class HookIngressSnapshot:
    accepting: bool
    running: bool
    pending_count: int
    accepted_outstanding: int
    thread_alive: bool
    socket_running: bool
    submitted: int
    accepted: int
    refused_full: int
    refused_closed: int
    refused_invalid: int
    succeeded: int
    failed: int
    shutdown_timeout: int


@dataclass(frozen=True, slots=True)
class _AcceptedHook:
    sequence: int
    request: HookIngressRequest = field(repr=False)
    size: int = 0
    admitted_at: float | None = None


@dataclass(frozen=True, slots=True)
class AppOwnedHookIngressProcessor:
    """Canonical hook processing with a synchronous app monitor refresh."""

    refresh_hint_handler: Callable[[ProviderRefreshHint], object] = field(repr=False)
    # The live ingress's handler for the line it just appended (the monitor
    # takes it without rereading the log), and its resident deduplicators.
    appended_handler: Callable[[ProviderRefreshHint, object], object] | None = field(default=None, repr=False)
    deduplicator_for: Callable[[Path], object] | None = field(default=None, repr=False)
    # The state directory the daemon owns. The log path arrives on the wire
    # from whoever connected, so with this set only a ``.jsonl`` directly in
    # it is used; any other path means the provider's own log.
    confine_to: Path | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not callable(self.refresh_hint_handler):
            raise ValueError("invalid hook ingress refresh handler")

    def __call__(self, request: HookIngressRequest, *, admitted_at: float | None = None) -> object:
        from .hook import HookProcessingOutcome, process_hook_payload

        owned_request, infer_provider = _route_shim_hook(request, state_dir=self.confine_to)
        if owned_request is None:
            return HookProcessingOutcome.IGNORED
        request = owned_request
        register_shim_process(request)
        replay = _replay_arguments(request)
        if admitted_at is not None and request.queued_at_epoch is None:
            replay["admitted_at"] = admitted_at
        return process_hook_payload(
            request.provider,
            confined_log_path(request.provider, request.log_path, self.confine_to),
            request.payload_text,
            refresh_hint_handler=self.refresh_hint_handler,
            appended_handler=self.appended_handler,
            deduplicator_for=self.deduplicator_for,
            **({} if infer_provider else {"infer_provider": False}),
            **replay,
        )

    def batch_key(self, request: HookIngressRequest) -> tuple[str, str] | None:
        if (
            self.deduplicator_for is None
            or request.queued_at_epoch is not None
            or request.decide_ms is not None
            or request.kind is not None
            or request.observation_only
            or request.payload_text in OVERSIZE_UNREADABLE_RECORDS
        ):
            return None
        return request.provider, request.log_path

    def process_batch(
        self, requests: tuple[HookIngressRequest, ...], *, admitted_times: tuple[float, ...] | None = None,
    ) -> tuple[object, ...]:
        from .hook import process_live_hook_batch

        first = requests[0]
        owned_requests = list(requests)
        times = admitted_times if admitted_times is not None else (None,) * len(requests)
        received_times = tuple(
            request.received_at_epoch if request.received_at_epoch is not None else admitted
            for request, admitted in zip(requests, times, strict=True)
        )

        def route(position: int) -> tuple[str, Path, bool] | None:
            request, infer_provider = _route_shim_hook(requests[position], state_dir=self.confine_to)
            if request is None:
                return None
            owned_requests[position] = request
            return request.provider, confined_log_path(request.provider, request.log_path, self.confine_to), infer_provider

        return process_live_hook_batch(
            first.provider,
            confined_log_path(first.provider, first.log_path, self.confine_to),
            tuple(request.payload_text for request in requests),
            deduplicator_for=self.deduplicator_for,
            publish=self.appended_handler or self._publish_batch_hint,
            before_apply=lambda position: register_shim_process(owned_requests[position]),
            admitted_times=received_times,
            route=route,
        )

    def _publish_batch_hint(self, hint: ProviderRefreshHint, _appended: object) -> None:
        self.refresh_hint_handler(hint)


def confined_log_path(provider: str, requested: str, state_dir: Path | None) -> Path:
    """The log a hook line may be appended to: ``requested`` when it is a
    ``.jsonl`` directly inside ``state_dir`` (compared by name, never by
    following links), else the provider's managed log there. ``None`` keeps
    the requested path, for a caller that owns it."""
    path = Path(requested)
    if state_dir is None:
        return path
    root = os.path.normpath(state_dir)
    candidate = os.path.normpath(path)
    if os.path.dirname(candidate) == root and candidate.endswith(".jsonl"):
        return Path(candidate)
    return Path(root) / f"{provider}.jsonl"


class DeferredRefreshHints:
    """Refresh hints held while a drain replays the spool, then applied once
    per provider source when the pass ends.

    A hint only wakes the monitor, which rereads the provider's log for
    whatever was appended (``LiveAgentMonitor.reconcile_refresh_hint``), so
    the last hint of a source covers every line the drain wrote before it.
    Each line's right to count late is held by its own watermark (``ipc``).
    Applied per hook, a 12-hook backlog opened, read and reconciled the same
    log twelve times in front of the first client (84 ms a hook measured)."""

    def __init__(self, apply: Callable[[ProviderRefreshHint], object]) -> None:
        if not callable(apply):
            raise ValueError("invalid refresh hint handler")
        self._apply = apply
        self._lock = threading.Lock()
        self._held: dict[object, ProviderRefreshHint] = {}

    def note(self, hint: ProviderRefreshHint) -> None:
        with self._lock:
            self._held[hint.source_key] = hint

    def flush(self) -> int:
        """Apply the newest hint of every source held, in first-seen order."""
        with self._lock:
            hints = tuple(self._held.values())
            self._held.clear()
        for hint in hints:
            try:
                self._apply(hint)
            except Exception:
                continue
        return len(hints)


def _replay_arguments(request: HookIngressRequest) -> dict[str, object]:
    """Keep queued event order; recent replays carry an in-process admission
    capability and retain arrival-based activity age. Older replays are
    history only and never refresh live state."""
    queued_at = request.queued_at_epoch
    received_at = request.received_at_epoch
    flags = {"observation_only": True} if request.observation_only else {}
    if queued_at is None and received_at is None:
        return flags
    from .hook import hook_logged_at
    if queued_at is None:
        # A decision frame can wait for admission while a later resolution
        # reaches the monitor. Let the reducer compare their request keys.
        live_decision = request.decide_ms is not None
        return {**flags, "logged_at": hook_logged_at(received_at), "_recent_replay": live_decision,
                **({"_live_decision": True} if live_decision else {})}
    recent = time.time() - queued_at <= PENDING_REPLAY_HORIZON_SECONDS
    if request.failed_live_write:
        return {**flags, "admitted_at": queued_at, "_recent_replay": recent, "_failed_live_write": True, "refresh": recent}
    if recent:
        return {**flags, "logged_at": hook_logged_at(queued_at), "_recent_replay": True}
    return {**flags, "logged_at": hook_logged_at(queued_at), "refresh": False}


def _answer_unread(connection: socket.socket, disposition: HookIngressDisposition) -> None:
    """One answer line to a connection whose frame is never read. Never
    blocks: a fresh socket's send buffer takes one short line, and a peer
    already gone costs nothing."""
    try:
        connection.setblocking(False)
        connection.send(encode_hook_ingress_response(disposition))
    except OSError:
        pass


def register_shim_process(request: HookIngressRequest) -> None:
    """The compiled shim cannot walk the process table itself; it sends its
    parent pid and the daemon registers the agent process here. Requests
    from the Python hook client carry no ``ppid`` and registered themselves
    before submitting. A hook the agent outlived carries none either (see
    ``decode_hook_ingress_request``): it registers no process, but its
    ``SessionEnd`` still counts."""
    if request.ppid is None:
        _note_session_end_without_process(request)
        return
    try:
        from .process_registry import note_hook_payload

        note_hook_payload(
            request.provider,
            request.payload_text,
            start_pid=request.ppid,
            start_pid_started=request.ppid_start,
            queued_at_epoch=request.queued_at_epoch,
        )
    except Exception:
        pass


def _shim_hook_owner(request: HookIngressRequest) -> str | None:
    if request.ppid is None:
        return None
    from .process_registry import hook_parent_provider

    return hook_parent_provider(request.ppid, request.ppid_start)


def _native_hook_covers(provider: str, payload_text: str) -> bool:
    from .providers import canonical_event_name, provider_spec

    try:
        payload = json.loads(payload_text)
        if not isinstance(payload, dict):
            return False
        event = canonical_event_name(
            payload.get("hook_event_name") or payload.get("hookEventName")
            or payload.get("event_name") or payload.get("eventName")
        )
        if event is None:
            return False
        config = provider_spec(provider).detector(None)
        active_events = getattr(config, "active_hook_events", None)
        return config.hooks_enabled and any(
            canonical_event_name(installed) == event
            for installed in (config.hook_events if active_events is None else active_events)
            if installed not in {"beforeShellExecution", "afterShellExecution", "beforeMCPExecution", "afterMCPExecution"}
        )
    except (OSError, ValueError, RecursionError):
        return False


def _route_shim_hook(
    request: HookIngressRequest, *, state_dir: Path | None = None,
) -> tuple[HookIngressRequest | None, bool]:
    owner = _shim_hook_owner(request)
    if owner is None or owner == request.provider:
        return request, owner is None
    if _native_hook_covers(owner, request.payload_text):
        return None, False
    # Some agents only load a compatible hook config. Keep that delivery,
    # using its real provider and that provider's own managed ledger.
    log_path = (state_dir or default_state_dir()) / f"{owner}.jsonl"
    return replace(request, provider=owner, log_path=str(log_path)), False


def _note_session_end_without_process(request: HookIngressRequest) -> None:
    """Let a ``SessionEnd`` that arrived with no ppid mark its record ended
    by the provider, which is what the app reads to show Done instead of a
    grey row once the liveness sweep has closed it as ``process_exited``.
    That branch needs no pid. Every other event is left alone: with no
    start pid the registry would walk from the daemon's own parent and pin
    the wrong process."""
    if '"SessionEnd"' not in request.payload_text:
        return
    try:
        payload = json.loads(request.payload_text)
        if not isinstance(payload, dict) or payload.get("hook_event_name") != "SessionEnd":
            return
        from .process_registry import note_hook_payload

        note_hook_payload(request.provider, request.payload_text, queued_at_epoch=request.queued_at_epoch)
    except Exception:
        pass


_SOL_LOCAL: Final = 0
_LOCAL_PEERPID: Final = 0x002


def _peer_pid(connection: socket.socket) -> int | None:
    """The hook process on the other end (macOS ``LOCAL_PEERPID``). A
    parked decision watches it: the shim shuts its write side at once, so
    the socket itself reads as hung up long before the process is gone."""
    try:
        raw = connection.getsockopt(_SOL_LOCAL, _LOCAL_PEERPID, 4)
        pid = int.from_bytes(raw[:4], "little", signed=True)
    except (OSError, ValueError, TypeError):
        return None
    return pid if pid > 1 else None


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _decision_peer_open(connection: socket.socket) -> bool:
    # The shim half-closes its write end to finish the frame. POLLHUP
    # distinguishes a peer that has also closed its read end.
    try:
        poll = select.poll()
        poll.register(connection, select.POLLOUT)
        closed = select.POLLHUP | select.POLLERR | select.POLLNVAL
        return all(not (flags & closed) for _, flags in poll.poll(0))
    except (OSError, ValueError):
        return False

def _bounded_increment(value: int, amount: int = 1) -> int:
    return min(MAX_HOOK_INGRESS_METRIC_COUNT, value + max(0, amount))


def _valid_timeout(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) >= 0.0
    )


def default_hook_ingress_rejection_path() -> Path:
    return default_state_dir() / "hook-ingress-rejections.jsonl"


def _process_request(request: HookIngressRequest) -> object:
    from .hook import HookProcessingOutcome, process_hook_payload

    owned_request, infer_provider = _route_shim_hook(request)
    if owned_request is None:
        return HookProcessingOutcome.IGNORED
    request = owned_request
    register_shim_process(request)
    return process_hook_payload(
        request.provider,
        Path(request.log_path),
        request.payload_text,
        **({} if infer_provider else {"infer_provider": False}),
        **_replay_arguments(request),
    )


class HookIngressService:
    """One guarded socket, one bounded admission FIFO, and one worker."""

    def __init__(
        self,
        *,
        process: Callable[[HookIngressRequest], object] = _process_request,
        maximum_accepted: int = MAX_HOOK_INGRESS_ACCEPTED,
        maximum_outstanding_bytes: int = MAX_HOOK_INGRESS_OUTSTANDING_BYTES,
        receipt_handler: Callable[[HookIngressReceipt], None] | None = None,
        rejection_recorder: Callable[[HookIngressReceipt], None] | None = None,
        rejection_path: Path | None = None,
        socket_path: Path | None = None,
        peer_uid_reader: Callable[[socket.socket], int] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        decision_broker: object | None = None,
        surface_recorder: object | None = None,
        backlog_cleared: Callable[[], object] | None = None,
        statusline_enabled: Callable[[], bool] | None = None,
        subagent_asks_alert: Callable[[], bool] | None = None,
        epoch: Callable[[], float] = time.time,
        hold_until: threading.Event | None = None,
    ) -> None:
        if not callable(process):
            raise ValueError("invalid hook ingress processor")
        if hold_until is not None and not (
            callable(getattr(hold_until, "is_set", None)) and callable(getattr(hold_until, "wait", None))
        ):
            raise ValueError("invalid hook ingress hold")
        if (
            type(maximum_accepted) is not int
            or maximum_accepted <= 0
            or maximum_accepted > MAX_HOOK_INGRESS_ACCEPTED
        ):
            raise ValueError("invalid hook ingress bound")
        if (
            type(maximum_outstanding_bytes) is not int
            or maximum_outstanding_bytes <= 0
            or maximum_outstanding_bytes > MAX_HOOK_INGRESS_OUTSTANDING_BYTES
        ):
            raise ValueError("invalid hook ingress byte bound")
        if backlog_cleared is not None and not callable(backlog_cleared):
            raise ValueError("invalid hook ingress backlog handler")
        if statusline_enabled is not None and not callable(statusline_enabled):
            raise ValueError("invalid hook ingress statusline reader")
        if subagent_asks_alert is not None and not callable(subagent_asks_alert):
            raise ValueError("invalid hook ingress sub-agent ask reader")
        if not callable(epoch):
            raise ValueError("invalid hook ingress epoch clock")
        if receipt_handler is not None and not callable(receipt_handler):
            raise ValueError("invalid hook ingress receipt handler")
        if rejection_recorder is not None and not callable(rejection_recorder):
            raise ValueError("invalid hook ingress rejection recorder")
        if peer_uid_reader is not None and not callable(peer_uid_reader):
            raise ValueError("invalid hook ingress peer reader")
        if not callable(monotonic):
            raise ValueError("invalid hook ingress clock")
        self._process = process
        self._maximum_accepted = maximum_accepted
        self._maximum_outstanding_bytes = maximum_outstanding_bytes
        # A shim told refused_full spools its payload (hook_pending), and so
        # does one whose send was cut short; once the queue is empty again
        # the spool is drained at once, not at the next 30 s pass, so those
        # events land before the next human-paced one instead of after it.
        self._backlog_cleared = backlog_cleared or nudge_pending_drains
        self._refused_since_idle = False
        self._receipt_handler = receipt_handler
        self._rejection_path = Path(
            rejection_path or default_hook_ingress_rejection_path()
        ).expanduser()
        self._rejection_recorder = rejection_recorder or self._record_rejection
        self.socket_path = Path(
            socket_path or default_hook_ingress_socket_path()
        ).expanduser()
        self._peer_uid_reader = peer_uid_reader
        self._monotonic = monotonic
        # ``None`` resolves to the daemon's one broker on first use, so
        # constructing a service stays free of the decide lane's imports.
        self._decision_broker = decision_broker
        self._parked: set[object] = set()
        # Records which Ghostty terminal each session started in
        # (answer_surfaces.py), so opening it later lands on that pane.
        self._surface_recorder = surface_recorder
        # The daemon hands its live settings flag so each statusline frame
        # does not stat and parse the settings document behind a 5 s cache.
        self._statusline_enabled = statusline_enabled
        # The daemon's live "sub-agent asks alert" flag. ``None`` reads as
        # "not told", and every request the lane can decide is then held.
        self._subagent_asks_alert = subagent_asks_alert
        # Wall clock for the statusline lane: ``monotonic`` times the queue
        # but cannot be compared with a window's epoch ``resets_at``.
        self._epoch = epoch
        # The launch's hold on live processing: while it is clear, the spool
        # the daemon is still draining goes first (hook_pending). ``None`` is
        # no hold.
        self._hold_until = hold_until
        # When the current hold was first waited on, and whether it has
        # outlived ``HOOK_BACKLOG_HOLD_LIMIT_SECONDS``: the limit belongs to
        # the hold, not to each hook that meets it. Both reset when the hold
        # is released.
        self._hold_started: float | None = None
        self._hold_expired = False

        self._condition = threading.Condition()
        self._pending: deque[_AcceptedHook] = deque()
        self._running: tuple[_AcceptedHook, ...] = ()
        self._worker: threading.Thread | None = None
        self._accepting = True
        self._sequence = 0
        self._timed_out_sequences: set[int] = set()
        self._metrics = {
            "submitted": 0,
            "accepted": 0,
            "refused_full": 0,
            "refused_closed": 0,
            "refused_invalid": 0,
            "succeeded": 0,
            "failed": 0,
            "shutdown_timeout": 0,
        }

        self._server_lock = threading.RLock()
        self._server_socket: socket.socket | None = None
        self._server_thread: threading.Thread | None = None
        self._server_running = False
        self._accept_wakeup: _AcceptWakeup | None = None
        self._readers_ready = threading.Condition(self._server_lock)
        self._pending_connections: deque[socket.socket] = deque()
        self._busy_readers = 0
        self._connections: set[socket.socket] = set()
        self._connection_workers: set[threading.Thread] = set()
        self._decision_workers: set[threading.Thread] = set()
        self._path_guard: _SocketPathGuard | None = None
        self._bound_identity: tuple[int, int] | None = None

    def start(self) -> Path:
        with self._condition:
            if not self._accepting:
                raise OSError("hook ingress is closed")
        with self._server_lock:
            if (
                self._server_running
                or self._server_socket is not None
                or self._path_guard is not None
                or (
                    self._server_thread is not None
                    and self._server_thread.is_alive()
                )
            ):
                raise OSError("hook ingress server is already running")
            ensure_private_directory(self.socket_path.parent)
            guard = _SocketPathGuard(self.socket_path)
            server: socket.socket | None = None
            bound_identity: tuple[int, int] | None = None
            try:
                existing = guard.leaf()
                if existing is not None:
                    expected = _identity(guard.socket_leaf())
                    if not _existing_socket_refuses_connections(guard, expected):
                        raise OSError(
                            f"refusing to replace live or unproven socket: {self.socket_path}"
                        )
                    guard.unlink_socket(expected)
                guard.assert_absent()
                server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                bound_identity = _bind_socket_in_guard(server, guard)
                guard.assert_parent()
                guard.chmod_socket(bound_identity, 0o600)
                server.listen(HOOK_INGRESS_LISTEN_BACKLOG)
                guard.assert_socket_identity(bound_identity)
                self._connections.clear()
                self._connection_workers.clear()
                self._accept_wakeup = _AcceptWakeup()
                self._path_guard = guard
                self._bound_identity = bound_identity
                self._server_socket = server
                self._server_running = True
                thread = threading.Thread(
                    target=self._serve,
                    name="JRBarHookIngressAccept",
                    daemon=True,
                )
                self._server_thread = thread
                thread.start()
                return self.socket_path
            except Exception:
                if server is not None:
                    server.close()
                if self._accept_wakeup is not None:
                    self._accept_wakeup.close()
                    self._accept_wakeup = None
                if bound_identity is not None:
                    try:
                        guard.unlink_owned_socket(bound_identity)
                    except OSError:
                        pass
                guard.close()
                self._path_guard = None
                self._bound_identity = None
                self._server_socket = None
                self._server_running = False
                raise

    def submit(
        self, request: HookIngressRequest, *, acknowledge: Callable[[], bool] | None = None,
    ) -> HookIngressDisposition:
        if type(request) is not HookIngressRequest:
            self.refuse_invalid()
            return HookIngressDisposition.REFUSED_INVALID
        receipt: HookIngressReceipt | None = None
        size = len(request.payload_text.encode("utf-8", errors="replace"))
        with self._condition:
            self._sequence += 1
            sequence = self._sequence
            self._increment("submitted")
            if not self._accepting:
                self._increment("refused_closed")
                receipt = HookIngressReceipt(
                    sequence,
                    HookIngressOutcome.REFUSED_CLOSED,
                    request=request,
                    error_code="refused_closed",
                )
                disposition = HookIngressDisposition.REFUSED_CLOSED
            elif (
                self._outstanding_locked() >= self._maximum_accepted
                or self._outstanding_bytes_locked() + size
                > self._maximum_outstanding_bytes
            ):
                self._increment("refused_full")
                self._refused_since_idle = True
                receipt = HookIngressReceipt(
                    sequence,
                    HookIngressOutcome.REFUSED_FULL,
                    request=request,
                    error_code="refused_full",
                )
                disposition = HookIngressDisposition.REFUSED_FULL
            else:
                admitted_at = request.received_at_epoch
                if admitted_at is None and type(self._process) is AppOwnedHookIngressProcessor:
                    admitted_at = self._epoch()
                command = _AcceptedHook(sequence, request, size, admitted_at)
                self._pending.append(command)
                self._increment("accepted")
                disposition = HookIngressDisposition.ACCEPTED
                if self._worker is None or not self._worker.is_alive():
                    thread = threading.Thread(
                        target=self._run,
                        name="JRBarHookIngressWorker",
                        daemon=True,
                    )
                    self._worker = thread
                    try:
                        thread.start()
                    except Exception:
                        self._worker = None
                        self._pending.remove(command)
                        self._accepting = False
                        self._increment("refused_closed")
                        receipt = HookIngressReceipt(
                            sequence,
                            HookIngressOutcome.REFUSED_CLOSED,
                            request=request,
                            error_code="refused_closed",
                        )
                        disposition = HookIngressDisposition.REFUSED_CLOSED
                if disposition is HookIngressDisposition.ACCEPTED and acknowledge is not None:
                    # The frame owns its queue slot, but the worker cannot
                    # publish it until the decision acknowledgement is sent.
                    if not acknowledge():
                        self._pending[-1] = replace(command, request=replace(request, observation_only=True))
                self._condition.notify_all()
        if receipt is not None:
            self._publish(receipt)
        return disposition

    def refuse_invalid(
        self, refusal: str = "bad_request", *, provider: str | None = None, frame_bytes: int | None = None,
    ) -> HookIngressReceipt:
        with self._condition:
            self._sequence += 1
            sequence = self._sequence
            self._increment("submitted")
            self._increment("refused_invalid")
        receipt = HookIngressReceipt(
            sequence,
            HookIngressOutcome.REFUSED_INVALID,
            error_code="refused_invalid",
            refusal=refusal,
            refused_provider=provider,
            frame_bytes=frame_bytes,
        )
        self._publish(receipt)
        return receipt

    def _expect_spooled_event(self) -> None:
        """A hook whose send was cut short has queued its event on disk.
        Drain the spool as soon as the queue is empty, which is now when
        nothing is running, instead of at the next 30 s pass: the lights
        and the panel should not trail a large tool call by half a minute."""
        with self._condition:
            idle = not self._running and not self._pending
            if not idle:
                self._refused_since_idle = True
        if idle:
            try:
                self._backlog_cleared()
            except Exception:
                pass

    def wait_idle(self, *, timeout_seconds: float) -> bool:
        deadline = self._deadline(timeout_seconds)
        with self._condition:
            while self._running or self._pending:
                remaining = deadline - self._now()
                if remaining <= 0.0:
                    return False
                self._condition.wait(remaining)
            return True

    def wait_stopped(self, *, timeout_seconds: float) -> bool:
        deadline = self._deadline(timeout_seconds)
        with self._condition:
            while self._worker is not None and self._worker.is_alive():
                remaining = deadline - self._now()
                if remaining <= 0.0:
                    return False
                self._condition.wait(remaining)
        with self._server_lock:
            thread = self._server_thread
        if thread is not None and thread.is_alive():
            remaining = deadline - self._now()
            if remaining <= 0.0:
                return False
            thread.join(remaining)
        return not (thread is not None and thread.is_alive())

    def close(self, *, timeout_seconds: float) -> bool:
        deadline = self._deadline(timeout_seconds)
        with self._condition:
            self._accepting = False
            self._condition.notify_all()
            worker = self._worker
        current = threading.current_thread()
        if worker is current:
            drained = False
        else:
            if worker is not None:
                worker.join(max(0.0, deadline - self._now()))
            drained = worker is None or not worker.is_alive()

        timeout_receipts: list[HookIngressReceipt] = []
        unstarted_requests: tuple[HookIngressRequest, ...] = ()
        if not drained:
            with self._condition:
                unstarted_requests = tuple(
                    command.request
                    for command in self._pending
                    if command.sequence not in self._timed_out_sequences
                )
                unfinished = tuple(
                    command
                    for command in (
                        *self._running,
                        *self._pending,
                    )
                    if command.sequence not in self._timed_out_sequences
                )
                self._pending.clear()
                for command in unfinished:
                    self._timed_out_sequences.add(command.sequence)
                    self._increment("shutdown_timeout")
                    timeout_receipts.append(
                        HookIngressReceipt(
                            command.sequence,
                            HookIngressOutcome.REJECTED_SHUTDOWN_TIMEOUT,
                            request=command.request,
                            error_code="shutdown_timeout",
                        )
                    )
                self._condition.notify_all()
        if unstarted_requests:
            from .hook_pending import spool_failed_hook

            spool_dir = self.socket_path.parent if self.socket_path is not None else default_state_dir()
            now_epoch = time.time()
            for req in unstarted_requests:
                try:
                    spool_failed_hook(req, spool_dir, now=now_epoch)
                except Exception:
                    pass
        for receipt in timeout_receipts:
            self._publish(receipt)

        socket_stopped = self._stop_server(deadline)
        return drained and socket_stopped

    def snapshot(self) -> HookIngressSnapshot:
        with self._condition:
            worker = self._worker
            outstanding = self._outstanding_locked()
            snapshot_values = {
                name: self._metrics[name]
                for name in (
                    "submitted",
                    "accepted",
                    "refused_full",
                    "refused_closed",
                    "refused_invalid",
                    "succeeded",
                    "failed",
                    "shutdown_timeout",
                )
            }
            accepting = self._accepting
            running = bool(self._running)
            pending_count = len(self._pending)
            thread_alive = bool(worker is not None and worker.is_alive())
        with self._server_lock:
            socket_running = self._server_running
        return HookIngressSnapshot(
            accepting=accepting,
            running=running,
            pending_count=pending_count,
            accepted_outstanding=outstanding,
            thread_alive=thread_alive,
            socket_running=socket_running,
            **snapshot_values,
        )

    def _run(self) -> None:
        process = self._process
        dedupe = process.deduplicator_for if type(process) is AppOwnedHookIngressProcessor else None
        checkpoints = dedupe if isinstance(dedupe, ResidentDeduplicators) else None
        checkpoint_pending = False
        while True:
            command = result = receipt = row = None
            batch = results = receipts = ()
            with self._condition:
                idle = False
                while not self._pending and self._accepting:
                    if not self._condition.wait(_CHECKPOINT_IDLE_SECONDS if checkpoint_pending else None):
                        idle = True
                        break
                closing = not self._pending and not self._accepting
                command = None if idle or closing else self._pending.popleft()
                if command is not None:
                    self._running = (command,)
            if command is None:
                if checkpoint_pending:
                    checkpoints.flush()
                    checkpoint_pending = False
                if closing:
                    with self._condition:
                        self._worker = None
                        self._condition.notify_all()
                    return
                continue
            checkpoint_pending = checkpoints is not None
            self._wait_for_backlog()
            batch = [command]
            if type(process) is AppOwnedHookIngressProcessor:
                key = process.batch_key(command.request)
                if key is not None:
                    with self._condition:
                        while (
                            len(batch) < MAX_HOOKS_PER_LOG_SYNC and self._pending
                            and process.batch_key(self._pending[0].request) == key
                        ):
                            batch.append(self._pending.popleft())
                        self._running = tuple(batch)
            try:
                if len(batch) == 1:
                    result = (process(command.request, admitted_at=command.admitted_at)
                              if type(process) is AppOwnedHookIngressProcessor else process(command.request))
                    results = (result,)
                else:
                    results = process.process_batch(
                        tuple(row.request for row in batch),
                        admitted_times=tuple(row.admitted_at for row in batch),
                    )
            except Exception as error:
                results = (error,) * len(batch)
            spooled = False
            if type(process) is AppOwnedHookIngressProcessor and process.confine_to is not None:
                for row, result in zip(batch, results, strict=True):
                    if isinstance(result, Exception) and row.request.queued_at_epoch is None:
                        try:
                            spool_failed_hook(row.request, process.confine_to, now=row.admitted_at)
                            spooled = True
                        except (OSError, ValueError):
                            # The failure receipt still reaches both the
                            # daemon log and the configured rejection writer.
                            pass
            receipts = []
            with self._condition:
                self._running = ()
                for row, result in zip(batch, results, strict=True):
                    if row.sequence in self._timed_out_sequences:
                        continue
                    failed = isinstance(result, Exception)
                    self._increment("failed" if failed else "succeeded")
                    receipts.append(HookIngressReceipt(
                        row.sequence,
                        HookIngressOutcome.FAILED if failed else HookIngressOutcome.SUCCEEDED,
                        request=row.request,
                        error_code="processing_failed" if failed else None,
                        result=None if failed else result,
                    ))
                backlog_cleared = self._refused_since_idle and not self._pending
                if backlog_cleared:
                    self._refused_since_idle = False
                self._condition.notify_all()
            for receipt in receipts:
                self._publish(receipt)
            if backlog_cleared or spooled:
                try:
                    self._backlog_cleared()
                except Exception:
                    pass

    def _backlog_held(self) -> bool:
        hold = self._hold_until
        return hold is not None and not hold.is_set() and not self._hold_expired

    def _wait_for_backlog(self) -> None:
        """Let the backlog the daemon is draining go first. Returns when the
        hold is released, when the service is closing (the hooks still queued
        are processed, not abandoned), or once the hold has lasted
        ``HOOK_BACKLOG_HOLD_LIMIT_SECONDS`` since the first hook waited on
        it: after that no hook waits, until the hold is released."""
        hold = self._hold_until
        if hold is None:
            return
        if hold.is_set():
            self._hold_started = None
            self._hold_expired = False
            return
        if self._hold_expired:
            return
        if self._hold_started is None:
            self._hold_started = self._now()
        deadline = self._hold_started + HOOK_BACKLOG_HOLD_LIMIT_SECONDS
        while not hold.is_set():
            with self._condition:
                if not self._accepting:
                    return
            remaining = deadline - self._now()
            if remaining <= 0.0:
                self._hold_expired = True
                return
            hold.wait(min(remaining, HOOK_BACKLOG_HOLD_POLL_SECONDS))
        # Released while this hook waited: the next hold starts afresh.
        self._hold_started = None
        self._hold_expired = False

    def _serve(self) -> None:
        while True:
            with self._server_lock:
                server = self._server_socket
                wakeup = self._accept_wakeup
                if not self._server_running or server is None or wakeup is None:
                    return
            try:
                connection = _accept_one(server, wakeup)
            except OSError:
                return
            if connection is None:
                continue
            with self._server_lock:
                if not self._server_running or self._server_socket is not server:
                    connection.close()
                    return
                admitted = self._queue_connection_locked(connection)
            if not admitted:
                # Outside the server lock: the refusal takes the queue's.
                self._refuse_without_a_slot(connection)
                continue

    def _queue_connection_locked(self, connection: socket.socket) -> bool:
        load = len(self._pending_connections) + self._busy_readers
        if load >= MAX_HOOK_INGRESS_CONNECTIONS:
            return False
        if load >= len(self._connection_workers):
            worker = threading.Thread(target=self._read_connections, name="JRBarHookIngressReader", daemon=True)
            self._connection_workers.add(worker)
            try:
                worker.start()
            except RuntimeError:
                self._connection_workers.discard(worker)
                return False
        self._connections.add(connection)
        self._pending_connections.append(connection)
        self._readers_ready.notify()
        return True

    def _read_connections(self) -> None:
        current = threading.current_thread()
        while True:
            with self._readers_ready:
                idle_until = time.monotonic() + HOOK_INGRESS_READER_IDLE_SECONDS
                while self._server_running and not self._pending_connections:
                    remaining = idle_until - time.monotonic()
                    if len(self._connection_workers) == 1:
                        self._readers_ready.wait()
                    elif remaining <= 0.0:
                        self._connection_workers.discard(current)
                        return
                    else:
                        self._readers_ready.wait(remaining)
                if not self._server_running:
                    self._connection_workers.discard(current)
                    return
                connection = self._pending_connections.popleft()
                self._busy_readers += 1
            handed_off = False
            try:
                parked = self._handle_connection(connection)
                if parked is not None:
                    handed_off = self._hand_off_decision(connection, parked)
                    if not handed_off:
                        self._unpark(parked)
            except Exception:
                self._send_response(connection, HookIngressDisposition.REFUSED_FULL)
                self._expect_spooled_event()
            finally:
                if not handed_off:
                    self._close_connection(connection)
                with self._readers_ready:
                    self._busy_readers -= 1

    def _refuse_without_a_slot(self, connection: socket.socket) -> None:
        """Every worker slot is held: answer refused_full, then close.

        A bare close read as delivered to the C shim -- its small frame was
        already in the socket buffer, it read EOF and spooled nothing -- so
        a burst of parallel hooks lost the ones past the slots. With the
        answer it spools them for the drain, and so does the Python client
        when the answer reaches it before its send fails. The frame is
        never read. Nothing is written to the rejection log on the accept thread
        a burst is already crowding; the counter still says it happened.
        """
        with self._condition:
            self._sequence += 1
            self._increment("submitted")
            self._increment("refused_full")
            self._refused_since_idle = True
        try:
            _answer_unread(connection, HookIngressDisposition.REFUSED_FULL)
        finally:
            connection.close()

    def _hand_off_decision(self, connection: socket.socket, parked) -> bool:
        with self._server_lock:
            if not self._server_running:
                return False
            worker = threading.Thread(target=self._serve_decision, args=(connection, parked),
                                      name="JRBarHookDecision", daemon=True)
            self._decision_workers.add(worker)
            try:
                worker.start()
            except RuntimeError:
                self._decision_workers.discard(worker)
                return False
        return True

    def _serve_decision(self, connection: socket.socket, parked) -> None:
        try:
            self._await_decision(connection, parked)
        finally:
            self._close_connection(connection)
            with self._server_lock:
                self._decision_workers.discard(threading.current_thread())

    def _close_connection(self, connection: socket.socket) -> None:
        try:
            connection.close()
        except OSError:
            pass
        with self._server_lock:
            self._connections.discard(connection)

    def _broker(self):
        if self._decision_broker is None:
            from .answer_decisions import default_decision_broker

            self._decision_broker = default_decision_broker()
        return self._decision_broker

    def _observe_for_decisions(self, request: HookIngressRequest) -> None:
        # A decide frame may have lost its peer while waiting for admission.
        # It supplies only a timestamped observation until acknowledged.
        if request.decide_ms is None:
            self._observe_prompt(request)

    def _observe_prompt(self, request: HookIngressRequest, peer_open: Callable[[], bool] | None = None) -> None:
        try:
            self._broker().observe(request.provider, request.payload_text)
        except Exception:
            pass
        if '"PermissionRequest"' not in request.payload_text:
            return
        try:
            from .answer_decisions import default_ask_previews

            default_ask_previews().note(request.provider, request.payload_text, peer_open=peer_open)
        except Exception:
            pass

    def _note_surface(self, request: HookIngressRequest) -> None:
        """A SessionStart from the compiled shim carries the agent's pid:
        the moment to note which terminal surface the session lives in.
        Returns at once; the probe runs on the recorder's own thread."""
        if request.ppid is None or '"SessionStart"' not in request.payload_text:
            return
        try:
            if self._surface_recorder is None:
                from .answer_surfaces import default_surface_recorder

                self._surface_recorder = default_surface_recorder()
            self._surface_recorder.note_session_start(
                request.provider, request.payload_text, request.ppid
            )
        except Exception:
            pass

    def _worker_asks_are_quiet(self) -> bool:
        """True only when the daemon says sub-agent asks are off. Not told,
        or a reader that fails, keeps the lane holding every request."""
        reader = self._subagent_asks_alert
        if reader is None:
            return False
        try:
            return not bool(reader())
        except Exception:
            return False


    def _park_decision(self, request: HookIngressRequest, peer_open: Callable[[], bool] | None = None):
        """Hold an acknowledged request before the monitor sees its payload."""
        if request.decide_ms is None:
            return None
        if self._backlog_held():
            # The ask would sit behind the backlog, unseen and unanswerable,
            # until its hold lapsed: the ordinary reply lets the agent's own
            # prompt appear at once instead.
            return None
        try:
            from .answer_decisions import permission_facts

            owner = _shim_hook_owner(request)
            if owner is not None and owner != request.provider:
                return None
            facts = permission_facts(request.provider, request.payload_text)
            if facts is None:
                return None
            if facts.is_worker and self._worker_asks_are_quiet():
                # Nobody is asked about a sub-agent's request while sub-agent
                # asks are off, so a hold could never be answered. The shim
                # gets the ordinary reply and the agent's own prompt shows at
                # once, which for Codex is not delayed behind the hook.
                return None
            from .ask_authority import host_settles_ask

            if host_settles_ask(facts.provider, request.payload_text):
                # Nobody is asked, so a hold would only stall the agent.
                return None
            slot = self._broker().park(
                facts,
                wait_limit_seconds=request.decide_ms / 1000.0,
                host_pid=request.ppid,
                peer_open=peer_open,
            )
        except Exception:
            return None
        if slot is not None:
            with self._server_lock:
                self._parked.add(slot)
        return slot

    def _unpark(self, slot) -> None:
        with self._server_lock:
            self._parked.discard(slot)
        try:
            self._broker().release_slot(slot)
        except Exception:
            pass

    def _await_decision(self, connection: socket.socket, slot) -> None:
        broker = self._broker()
        delivered = False
        peer = _peer_pid(connection)
        try:
            if not _decision_peer_open(connection):
                broker.release_slot(slot)
                return
            verdict = broker.wait(
                slot,
                alive=lambda: _decision_peer_open(connection) and (peer is None or _pid_alive(peer)),
                check_seconds=0.2,
            )
            if verdict is not None:
                from .hook_ingress_protocol import encode_hook_decision

                connection.settimeout(HOOK_DECISION_SEND_TIMEOUT_SECONDS)
                connection.sendall(encode_hook_decision(verdict))
                delivered = True
        except (OSError, ValueError):
            delivered = False
        finally:
            with self._server_lock:
                self._parked.discard(slot)
            broker.delivered(slot, delivered)

    def _handle_connection(self, connection: socket.socket):
        if not _same_uid_peer(connection, self._peer_uid_reader):
            return None
        deadline = self._now() + HOOK_INGRESS_CONNECTION_DEADLINE_SECONDS
        chunks: list[bytes] = []
        total = 0
        while True:
            remaining = deadline - self._now()
            if remaining <= 0.0:
                return None
            try:
                connection.settimeout(
                    min(HOOK_INGRESS_READ_TIMEOUT_SECONDS, remaining)
                )
                chunk = connection.recv(65536)
            except (TimeoutError, OSError):
                return None
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_HOOK_INGRESS_WIRE_BYTES:
                self.refuse_invalid("too_large", frame_bytes=total)
                self._send_response(
                    connection,
                    HookIngressDisposition.REFUSED_INVALID,
                )
                return None
            chunks.append(chunk)
        if total == 0:
            # A connection that closes before sending a byte is a liveness
            # probe (`jrbar hooks doctor` and the daemon's own hooks_doctor
            # command connect and close), not a refused frame. Timeouts
            # above are silent too. Answer as before, so a bare EOF is
            # never read as delivered, but neither count it nor write the
            # rejection log.
            self._send_response(connection, HookIngressDisposition.REFUSED_INVALID)
            return None
        frame = b"".join(chunks)
        request = decode_hook_ingress_request(frame)
        parked = None
        if request is None:
            refusal, provider = explain_hook_ingress_refusal(frame)
            self.refuse_invalid(refusal, provider=provider, frame_bytes=len(frame))
            disposition = HookIngressDisposition.REFUSED_INVALID
            if refusal == "cut_short":
                self._expect_spooled_event()
        elif request.kind == HOOK_INGRESS_KIND_STATUSLINE:
            # Claude Code's statusLine (jrbar-hook --statusline): rate
            # limits for the quota source, and never a hook event, so it
            # can never keep a session alive (claude_statusline_source).
            disposition = self._accept_statusline(request)
        else:
            if request.provider in {"claude", "codex"}:
                request = replace(request, received_at_epoch=self._epoch())
            self._observe_for_decisions(request)
            if request.decide_ms is not None:
                def peer_open() -> bool:
                    return _decision_peer_open(connection)

                def acknowledge_decision() -> bool:
                    nonlocal parked
                    if self._send_response(connection, HookIngressDisposition.ACCEPTED) and peer_open():
                        self._observe_prompt(request, peer_open)
                        parked = self._park_decision(request, peer_open)
                        if peer_open():
                            return True
                        if parked is not None:
                            self._unpark(parked)
                            parked = None
                    return False

                disposition = self.submit(request, acknowledge=acknowledge_decision)
                if disposition is HookIngressDisposition.ACCEPTED:
                    self._note_surface(request)
                    return parked
            else:
                disposition = self.submit(request)
            if disposition is HookIngressDisposition.ACCEPTED:
                self._note_surface(request)
        self._send_response(connection, disposition)
        return None

    def _accept_statusline(self, request: HookIngressRequest) -> HookIngressDisposition:
        try:
            from .claude_statusline_source import ingest

            reader = self._statusline_enabled
            ingest(
                request.payload_text,
                now=self._epoch(),
                enabled=reader() if reader is not None else None,
            )
        except Exception:
            pass
        return HookIngressDisposition.ACCEPTED

    @staticmethod
    def _send_response(
        connection: socket.socket,
        disposition: HookIngressDisposition,
    ) -> bool:
        try:
            connection.sendall(encode_hook_ingress_response(disposition))
        except OSError:
            return False
        return True

    def _stop_server(self, deadline: float) -> bool:
        with self._server_lock:
            self._server_running = False
            self._readers_ready.notify_all()
            parked = tuple(self._parked)
            self._parked.clear()
        # Parked hooks fall through to the agents' own prompts before their
        # connections close under them.
        for slot in parked:
            try:
                self._broker().release_slot(slot)
            except Exception:
                pass
        with self._server_lock:
            server = self._server_socket
            self._server_socket = None
            connections = tuple(self._connections)
            self._connections.clear()
            workers = (*self._connection_workers, *self._decision_workers)
            # Accepted but never read. A bare close reads as delivered to the
            # C shim, so each is answered refused_closed first and spooled.
            unread = frozenset(self._pending_connections)
            self._pending_connections.clear()
            thread = self._server_thread
            wakeup = self._accept_wakeup
            if wakeup is not None:
                # Interrupt the accept thread's select BEFORE touching the
                # listening socket so it sees `_server_running` False on a
                # live descriptor rather than a possibly-recycled fd.
                wakeup.wake()
            for connection in connections:
                if connection in unread:
                    _answer_unread(connection, HookIngressDisposition.REFUSED_CLOSED)
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    connection.close()
                except OSError:
                    pass
        if unread:
            with self._condition:
                for _connection in unread:
                    self._sequence += 1
                    self._increment("submitted")
                    self._increment("refused_closed")
        current = threading.current_thread()
        if thread is not None and thread is not current:
            thread.join(max(0.0, deadline - self._now()))
        if server is not None:
            try:
                server.close()
            except OSError:
                pass
        for worker in workers:
            if worker is current:
                continue
            remaining = deadline - self._now()
            if remaining <= 0.0:
                break
            worker.join(remaining)
        if wakeup is not None:
            with self._server_lock:
                if self._accept_wakeup is wakeup:
                    self._accept_wakeup = None
            wakeup.close()
        stopped = thread is None or not thread.is_alive()
        with self._server_lock:
            guard = self._path_guard
            expected = self._bound_identity
            self._path_guard = None
            self._bound_identity = None
            if stopped:
                self._server_thread = None
            if guard is not None:
                if expected is not None:
                    try:
                        guard.unlink_owned_socket(expected)
                    except OSError:
                        pass
                guard.close()
        return stopped

    def _publish(self, receipt: HookIngressReceipt) -> None:
        handlers: tuple[Callable[[HookIngressReceipt], None] | None, ...]
        if receipt.outcome is HookIngressOutcome.SUCCEEDED:
            handlers = (self._receipt_handler,)
        else:
            handlers = (self._receipt_handler, self._rejection_recorder)
        delivered: list[Callable[[HookIngressReceipt], None]] = []
        for handler in handlers:
            if handler is None or handler in delivered:
                continue
            delivered.append(handler)
            try:
                handler(receipt)
            except Exception:
                continue

    def _record_rejection(self, receipt: HookIngressReceipt) -> None:
        document = {
            "sequence": receipt.sequence,
            "provider": receipt.provider,
            "reason": receipt.outcome.value,
        }
        if receipt.refusal is not None:
            document["detail"] = receipt.refusal
        if receipt.frame_bytes is not None:
            document["bytes"] = receipt.frame_bytes
        audit.append_hook_rejection(self._rejection_path, **document)

    def _outstanding_locked(self) -> int:
        return sum(
            command.sequence not in self._timed_out_sequences
            for command in (*self._running, *self._pending)
        )

    def _outstanding_bytes_locked(self) -> int:
        return sum(
            command.size
            for command in (*self._running, *self._pending)
            if command.sequence not in self._timed_out_sequences
        )

    def _increment(self, name: str, amount: int = 1) -> None:
        self._metrics[name] = _bounded_increment(self._metrics[name], amount)

    def _now(self) -> float:
        value = self._monotonic()
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(float(value))
        ):
            raise RuntimeError("hook ingress clock returned an invalid value")
        return float(value)

    def _deadline(self, timeout_seconds: float) -> float:
        if not _valid_timeout(timeout_seconds):
            raise ValueError("invalid hook ingress timeout")
        return self._now() + float(timeout_seconds)


__all__ = [
    "HOOK_INGRESS_READ_TIMEOUT_SECONDS",
    "MAX_HOOK_INGRESS_ACCEPTED",
    "MAX_HOOK_INGRESS_OUTSTANDING_BYTES",
    "DeferredRefreshHints",
    "HookIngressOutcome",
    "HookIngressReceipt",
    "HookIngressService",
    "HookIngressSnapshot",
    "default_hook_ingress_rejection_path",
    "register_shim_process",
]
