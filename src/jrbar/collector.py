"""Live agent sessions: what the hooks and transcripts say, reduced to one monitor.

``LiveAgentMonitor`` owns the canonical operator state and answers
``snapshot()``. Integrations can add bounded, read-only status rows of their
own, which never outrank a fresher row the monitor already holds.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import re
import stat as stat_mode
import sys
import threading
import time
import weakref
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from functools import cached_property, partial
from itertools import islice
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol

from .ask_lifetime import ask_dismissal_key
from .boot_identity import boot_identifier_basis
from .capacity_types import SourceKey
from .codex_internal import is_internal_prompt
from .completion_inbox import CompletionInbox
from .completion_visibility import (
    COMPLETED_VISIBLE_SECONDS as _COMPLETED_VISIBLE_SECONDS,
)
from .delegation import _reconcile_delegating_parents, status_counts_active
from .family_roster import FamilyRoster, RosterInputs, roster_differences
from .freshness import bounded_age_seconds, is_recent
from .latest_state_timing import (
    clock_continuity_from_payload,
    clock_continuity_to_payload,
    clock_from_payload,
    clock_to_payload,
    source_timing_from_payload,
    source_timing_payloads,
)
from .live_captions import captioned_status, current_captions
from .models import (
    _CODEX_TRANSCRIPT_USAGE_LIMIT_PROVENANCE,
    MODE_PRIORITY,
    AgentMode,
    AgentStatus,
    AggregateStatus,
    HookEvent,
    ParentLink,
    parse_datetime,
    provider_label,
)
from .operator_state import (
    ACTIVE_SILENCE_SECONDS,
    ACTIVE_SILENCE_SECONDS_BY_PROVIDER,
    MAX_CANONICAL_REQUESTS,
    MAX_CANONICAL_WORKS,
    PRESENCE_HORIZON_SECONDS,
    UNKNOWN_PROMPT_SEQUENCE,
    AcknowledgementEligibility,
    BootIdentifier,
    CanonicalOperatorEvent,
    CanonicalOperatorState,
    CanonicalRequestTruth,
    CanonicalWorkTruth,
    ClockContinuityState,
    ClockContinuityStatus,
    ClockSample,
    RequestPhase,
    RetainedOrderMark,
    SemanticEventKey,
    TransitionKind,
    _clock_discontinuous,
    active_silence_seconds_for,
    apply_acknowledgements,
    apply_ask_dismissals,
    empty_operator_state,
    expire_restored_asks,
    reduce_operator_state,
    request_opened_epoch,
    select_live_request,
    semantic_event_key_from_payload,
    semantic_event_key_to_payload,
    stop_completes_recent_teardown,
    without_parent_cycles,
)
from .origin import is_cloud_ingested, origin_label_from_payload
from .private_io import (
    atomic_private_write,
    read_private_text,
)
from .project_names import repository_project as project_name
from .provider_adapters import (
    TOOL_CALL_REQUEST_PREFIX,
    NormalizedProviderRecord,
    ProviderEventName,
    hook_stop_failure_outcome,
    hook_watermark_ends_session,
    hook_watermark_is_cursor_worker_stop,
    hook_watermark_working_event,
    is_compaction_boundary,
    minimize_hook_event,
    normalized_provider_record_from_payload,
    provider_facts_for_record,
    running_background_tasks,
)
from .provider_facts import (
    MAX_SAFE_LABEL_LENGTH,
    EventToken,
    NextActor,
    ObservationAuthority,
    PermissionTranscript,
    ProviderFactBatch,
    ProviderRequestFact,
    ProviderRequestState,
    ProviderTerminalCause,
    ProviderWatermark,
    ProviderWorkFact,
    RequestKey,
    RequestKind,
    SourceFreshness,
    SourceHealth,
    WatermarkBasis,
    WatermarkOrder,
    WorkIdentifier,
    WorkKey,
    WorkLifecycle,
    compare_watermarks,
    request_key_from_payload,
    request_key_to_payload,
    safe_label_is_valid,
    work_key_from_payload,
    work_key_to_payload,
)
from .provider_ids import canonical_provider_id, is_retired_provider
from .providers import (
    HOOK_PROVIDERS,
    NegotiatedProviderSource,
    canonical_event_name,
    detect_log_path,
    negotiated_provider_sources,
    parse_log_line,
)
from .quiet_agents import ToolCalls
from .settings import AgentMonitorSettings, load_settings
from .transcript_runtime import TranscriptObservation, TranscriptRecordKey, TranscriptSessionKey
from .transcript_sessions import (
    PI_TRANSCRIPT_MAX_FILES,
    PI_TRANSCRIPT_PROVIDER,
    default_pi_sessions_root,
    iter_pi_transcript_file,
)
from .transcript_tail import TranscriptTail, transcript_rows, transcript_stamp

CODEX_TRANSCRIPT_PROVIDER = "codex-transcripts"
CLAUDE_TRANSCRIPT_PROVIDER = "claude-transcripts"
TRANSCRIPT_PROVIDERS = frozenset(
    {CODEX_TRANSCRIPT_PROVIDER, CLAUDE_TRANSCRIPT_PROVIDER, PI_TRANSCRIPT_PROVIDER}
)
CODEX_TRANSCRIPT_MAX_FILES = 12
CODEX_TRANSCRIPT_MAX_LINES = 500
CLAUDE_TRANSCRIPT_MAX_FILES = 24
CLAUDE_TRANSCRIPT_MAX_LINES = 500
_TRANSCRIPT_FILE_LIMITS = {
    CODEX_TRANSCRIPT_PROVIDER: CODEX_TRANSCRIPT_MAX_FILES,
    CLAUDE_TRANSCRIPT_PROVIDER: CLAUDE_TRANSCRIPT_MAX_FILES,
    PI_TRANSCRIPT_PROVIDER: PI_TRANSCRIPT_MAX_FILES,
}
RECENT_LINES_MAX_BYTES = 8 * 1024 * 1024
# 45s: the rglob walked 2,445 files on the main thread every refresh.
# New FILES appear rarely; new LINES are caught by per-file signatures.
TRANSCRIPT_FILE_LIST_CACHE_SECONDS = 45.0
TRANSCRIPT_RECORDS_CACHE_MAX_ENTRIES = (
    CODEX_TRANSCRIPT_MAX_FILES + CLAUDE_TRANSCRIPT_MAX_FILES
) * 4
TRANSCRIPT_FILE_LIST_CACHE_MAX_ENTRIES = 16
# Room for every transcript the monitor reads: 48 files of 500 plain rows
# count as 40 MB. A file that does not fit is read again in full for each
# line an agent adds, at twenty times the cost.
TRANSCRIPT_RECORDS_CACHE_MAX_BYTES = 48 * 1024 * 1024
TRANSCRIPT_REPLAY_ROW_LIMIT = 4096
# latest.json is the restore snapshot and a slow feed: socket clients get
# every change as it lands, but serve.py's /status.json, doctor and the
# app's offline fallback read the file. At 5 s the daemon still rewrote
# 270 KB up to 12.7 times a minute while agents worked (3.4 MB a minute,
# over macOS's disk-write limit). A change that lands inside the interval
# is written by one trailing flush when the interval ends, so the last
# state of a burst never waits for the next hook event; a lifecycle or
# ask transition (a session starts or ends, an ask opens or resolves) is
# written at once.
LATEST_STATE_WRITE_INTERVAL_SECONDS = 30.0
# A lifecycle edge still lands fast -- just coalesced: a burst of
# transitions writes at most once a second instead of once an event,
# and a quiet transition still writes at once.
LATEST_STATE_TRANSITION_FLUSH_SECONDS = 1.0
# Transcript detail is capped before any UI surface (T3 caps at 160 --
# long tool output in a menu row is noise at best, a leak at worst).
DETAIL_TEXT_CAP = 160
CLAUDE_TRANSCRIPT_MTIME_HEARTBEAT_SKEW_SECONDS = 30.0
CODEX_SESSION_INDEX_MAX_LINES = 5000
# One number, defined in completion_visibility: how long a finished session
# stays a fresh row here and a listed row in ``state.sessions``.
COMPLETED_VISIBLE_SECONDS = _COMPLETED_VISIBLE_SECONDS
IDLE_VISIBLE_SECONDS = 0.0
POST_TOOL_WORKING_VISIBLE_SECONDS = 2 * 60.0
# one clock for "working went silent" -- see operator_state
WORKING_SILENCE_SECONDS = ACTIVE_SILENCE_SECONDS
# How long the liveness sweep's answer is worth trusting. The sweep runs
# every 5 s (LIVENESS_POLL_SECONDS); if it stops -- a wedged thread, a
# process table we cannot read -- its last answer must expire rather than
# keep a session that really did die reading "Working" forever.
LIVE_SESSION_TRUST_SECONDS = 30.0
CODEX_USAGE_LIMIT_TERMINAL_CLASSIFICATIONS = frozenset({"usage_limit_exceeded"})
#: Codex's typed ``codex_error_info`` classes (protocol.rs ``CodexErrorInfo``)
#: that mean a turn ended in failure. Unit classes arrive as a string, the
#: ones with a status code as a one-key object. ``other``, a rollback and
#: "this turn cannot be steered" are not failures of the turn.
CODEX_FAILED_TURN_CLASSIFICATIONS = frozenset(
    {
        "context_window_exceeded",
        "session_budget_exceeded",
        "rate_limit_exceeded",
        "flex_unavailable",
        "server_overloaded",
        "cyber_policy",
        "bio_policy",
        "misalignment_policy_violation",
        "too_many_denials",
        "http_connection_failed",
        "response_stream_connection_failed",
        "internal_server_error",
        "unauthorized",
        "bad_request",
        "invalid_prompt",
        "sandbox_error",
        "response_stream_disconnected",
        "response_too_many_failed_attempts",
    }
)
LATEST_STATE_MAX_BYTES = 4 * 1_024 * 1_024
MAX_PENDING_OPERATOR_EVENTS = 2_000
MAX_EXTERNAL_STATUS_SOURCES = 16
#: How long after a settled ask T3 is read every second, in case it asks a person.
T3_ASK_WATCH_SECONDS = 6.0
# The live roster is recomputed only where something changed. This often, the
# next snapshot also rebuilds all of it and uses that.
ROSTER_CHECK_SECONDS = 15.0
MAX_EXTERNAL_STATUSES_PER_SOURCE = 1_024
MAX_EXTERNAL_STATUSES_TOTAL = 4_096
_EXTERNAL_SOURCE_ID = re.compile(r"[a-z][a-z0-9._-]{0,63}\Z")
_LOCAL_BOOT_IDENTIFIER = BootIdentifier(
    hashlib.sha256(boot_identifier_basis().encode("utf-8")).hexdigest()
)


class RestoreHealth(str, Enum):
    NOT_ATTEMPTED = "not_attempted"
    HEALTHY = "healthy"
    MISSING = "missing"
    DEGRADED = "degraded"
    CORRUPT = "corrupt"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class SourceSpec:
    provider: str
    path: Path


@dataclass
class StatusMetadata:
    started_at: float | None = None
    cwd: str | None = None
    title: str | None = None
    origin: str | None = None


def _transcript_retained_bytes(records: tuple[HookEvent, ...]) -> int:
    return _transcript_cached_bytes(records, {})[0]


def _transcript_metadata(record: HookEvent) -> HookEvent:
    if "tool_response" not in record.raw:
        return record
    return replace(record, raw={key: value for key, value in record.raw.items() if key != "tool_response"})


def _transcript_event_fingerprint(record: HookEvent) -> bytes:
    # A rebuilt tail can inherit different context from surrounding rows.
    # Fingerprint the event without the path or inherited session context.
    raw = {key: value for key, value in record.raw.items()
           if key not in {"transcript_path", "cwd", "turn_id", "session_id", "source"}}
    base = (record.logged_at.astimezone(timezone.utc).isoformat(), record.event_name,
            record.message, record.tool_name, record.agent_id, record._terminal_provenance is not None)
    try:
        encoded = json.dumps((*base, raw), sort_keys=True).encode()
    except RecursionError:
        encoded = json.dumps((*base, sorted(raw)), sort_keys=True).encode()
    return hashlib.blake2b(encoded, digest_size=16).digest()


def _transcript_cached_bytes(
    records: tuple[HookEvent, ...],
    previous: dict[int, tuple[HookEvent, int]],
) -> tuple[int, dict[int, tuple[HookEvent, int]]]:
    sizes = {}
    total = sys.getsizeof(records)
    for record in records:
        identity = id(record)
        entry = previous.get(identity)
        if entry is None or entry[0] is not record:
            entry = (record, _transcript_record_bytes(record))
        sizes[identity] = entry
        total += entry[1]
    return total, sizes


def _transcript_record_bytes(record: HookEvent) -> int:
    # Every event of a file points at the same names, path and session. Charging
    # each event for them filled the cache long before the memory was used.
    # Metadata two events happen to share still counts for both.
    raw = record.raw
    shared = (*vars(record), *raw, record.provider, record.event_name, record.session_id,
              *(raw.get(name) for name in ("hook_event_name", "session_id", "transcript_path", "source")))
    return _transcript_object_bytes(record, {id(value): 0 for value in shared})


def _transcript_context_bytes(value: object) -> int:
    # Cached events are counted in records. Include the parser's surrounding
    # state without charging a second copy of the same event bodies.
    total = 0
    sizes: dict[int, int] = {}
    stack: list[object] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, HookEvent):
            continue
        if isinstance(current, tuple):
            total += sys.getsizeof(current)
            stack.extend(current)
            continue
        total += _transcript_object_bytes(current, sizes)
    return total


def _transcript_object_bytes(value: object, sizes: dict[int, int]) -> int:
    root_id = id(value)
    cached = sizes.get(root_id)
    if cached is not None:
        return cached
    active: set[int] = set()
    stack: list[tuple[object, list[object] | None]] = [(value, None)]
    while stack:
        current, children = stack.pop()
        identity = id(current)
        if children is None:
            if identity in sizes or identity in active:
                continue
            next_children: list[object] = []
            if isinstance(current, dict):
                for key, item in current.items():
                    next_children.append(key)
                    next_children.append(item)
            elif isinstance(current, (tuple, list)):
                next_children.extend(current)
            elif isinstance(current, HookEvent):
                next_children.append(vars(current))
            if not next_children:
                sizes[identity] = sys.getsizeof(current)
                continue
            active.add(identity)
            stack.append((current, next_children))
            for child in next_children:
                child_id = id(child)
                if child_id not in sizes and child_id not in active:
                    stack.append((child, None))
        else:
            active.discard(identity)
            total = sys.getsizeof(current)
            for child in children:
                total += sizes.get(id(child), 0)
            sizes[identity] = total
    return sizes.get(root_id, 0)


@dataclass(frozen=True)
class CachedTranscriptRecords:
    mtime: float
    size: int
    records: tuple[HookEvent, ...]
    retained_bytes: int = 0
    tail: TranscriptTail | None = None
    identity: tuple[int, int] | None = None
    mtime_ns: int = 0
    ctime_ns: int = 0
    record_bytes: dict[int, tuple[HookEvent, int]] | None = None


@dataclass(frozen=True)
class CachedTranscriptFileList:
    expires_at: float
    paths: tuple[Path, ...]
    directories: tuple[tuple[Path, tuple[int, int, int, int, int] | None], ...] = ()
    displaced: tuple[tuple[Path, tuple[int, int, int, int, int] | None], ...] = ()


@dataclass
class TranscriptFileProgress:
    stamp: tuple[int, int, int, int, int] | None = None
    session: TranscriptSessionKey | None = None
    keys: tuple[bytes, ...] = ()
    first_seen: dict[bytes, datetime] = field(default_factory=dict)
    pending: set[bytes] = field(default_factory=set)
    incomplete: bool = False
    window: tuple[int, bytes, bytes | None] | None = None
    rows: dict[tuple[int, ...], tuple[bytes, bool]] = field(default_factory=dict)
    next_occurrence: int = 1


@dataclass(frozen=True)
class CachedCodexSessionIndex:
    path: Path
    mtime: float
    size: int
    titles: dict[str, str]


@dataclass(frozen=True)
class CanonicalStatusOverlay:
    watermark: ProviderWatermark
    status: AgentStatus
    preserve_display_name: bool = False
    preserve_details: bool = False


_codex_session_index_cache: CachedCodexSessionIndex | None = None
_codex_session_index_lock = threading.RLock()


def _default_clock_sample() -> ClockSample:
    now = datetime.now(timezone.utc)
    return ClockSample(
        now.timestamp(),
        time.monotonic(),
        _LOCAL_BOOT_IDENTIFIER,
    )


class _CancellableFlush(Protocol):
    def cancel(self) -> None: ...


def _start_latest_state_flush_timer(
    delay: float, flush: Callable[[], None]
) -> _CancellableFlush:
    """Run ``flush`` once after ``delay`` seconds on a daemon thread."""
    timer = threading.Timer(delay, flush)
    timer.daemon = True
    timer.start()
    return timer


def _registered_hook_source(provider: str) -> NegotiatedProviderSource | None:
    return next(
        (
            source
            for source in negotiated_provider_sources()
            if source.source_key.provider_id == provider
            and source.source_key.adapter_id == "hooks"
            and source.source_key.capability_id == "live_agent_events"
            and source.observation_invocation_allowed
        ),
        None,
    )


def _normalized_hook_record(record: HookEvent, source: NegotiatedProviderSource) -> NormalizedProviderRecord | None:
    """Decode an encoded record without losing its typed terminal cause."""
    payload = dict(record.raw)
    hook_name = payload.pop("hook_event_name", record.event_name)
    logged_at = payload.pop("logged_at", None)
    if hook_name != record.event_name or (
        logged_at is not None and (type(logged_at) is not datetime or logged_at != record.logged_at)
    ):
        return None
    normalized = normalized_provider_record_from_payload(payload)
    if type(normalized) is not NormalizedProviderRecord:
        return None
    if (
        normalized.source_key != source.source_key
        or canonical_event_name(normalized.event_name.value) != record.event_name
        or abs(normalized.occurred_at_epoch - record.logged_at.timestamp()) > 0.000001
    ):
        return None
    return normalized


def _batch_for_hook_record(
    record: HookEvent,
    *,
    clock: ClockSample,
) -> ProviderFactBatch | None:
    source = _registered_hook_source(record.provider)
    if source is None:
        return None
    observation_authority = (
        ObservationAuthority.FALLBACK_OBSERVATION
        if record.raw.get("source")
        in {CODEX_TRANSCRIPT_PROVIDER, CLAUDE_TRANSCRIPT_PROVIDER}
        else source.registration.observation_authority
    )
    if "record_kind" in record.raw:
        normalized = _normalized_hook_record(record, source)
        if normalized is None:
            return None
    else:
        normalized = minimize_hook_event(
            record,
            source_key=source.source_key,
            contract=source.contract,
            observation_authority=observation_authority,
        )
    batch = provider_facts_for_record(
        normalized,
        contract=source.contract,
        observation_authority=observation_authority,
        observed_at_epoch=clock.wall_epoch,
    )
    if not is_cloud_ingested(record.raw):
        return batch
    return replace(batch, work_facts=tuple(replace(fact, cloud_ingested=True) for fact in batch.work_facts))


def _source_sort_key(source: SourceKey) -> tuple[str, str, str, str]:
    return (
        source.provider_id,
        source.adapter_id,
        source.source_instance_id,
        source.capability_id,
    )


def _batch_sort_key(batch: ProviderFactBatch) -> tuple[object, ...]:
    watermark = batch.watermark
    return (
        _source_sort_key(batch.source_key),
        0 if watermark.sequence is not None else 1,
        -1 if watermark.sequence is None else watermark.sequence,
        watermark.occurred_at_epoch,
        watermark.tie_break_rank,
        watermark.event_token.value,
    )


def _canonical_datetime(epoch: float) -> datetime:
    try:
        return datetime.fromtimestamp(epoch, timezone.utc)
    except (OSError, OverflowError, ValueError):
        return datetime.max.replace(tzinfo=timezone.utc)


def _status_request_key(
    work: CanonicalWorkTruth,
    requests: Mapping[RequestKey, CanonicalRequestTruth] | None,
) -> RequestKey | None:
    """Prefer an open ask, then retain the key of a held or closed ask.

    A newer wait without a request identity is a separate observation.
    Keep the old key for gating only if it could still describe this wait.
    """
    if not work.request_keys:
        return None
    if requests is None:
        return work.request_keys[0]
    fallback = None
    live = restored = None
    for key in work.request_keys:
        request = requests.get(key)
        if request is None:
            continue
        if request.phase in {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED}:
            if request._observation_authority is not ObservationAuthority.RESTORED_LAST_KNOWN:
                live = select_live_request((live, request))
            else:
                restored = select_live_request((restored, request))
            continue
        if fallback is None and (
            work.lifecycle is not WorkLifecycle.WAITING
            or compare_watermarks(work.watermark, request.watermark) is WatermarkOrder.OLDER
            or (
                request.phase is not RequestPhase.RESOLVED
                and compare_watermarks(work.watermark, request.watermark) is WatermarkOrder.EQUAL
            )
        ):
            fallback = key
    selected = live or restored
    return fallback if selected is None else selected.key


def _canonical_agent_id(
    work: CanonicalWorkTruth | ProviderWorkFact, *, infer_openclaw_worker: bool = True,
) -> str:
    provider = work.key.source_key.provider_id
    is_worker = (work.parent_key is not None and provider != "hermes" and not work.cursor_worker) or (
        infer_openclaw_worker and provider == "openclaw" and ":subagent:" in work.key.work_id.value
    )
    return f"{canonical_provider_id(provider)}:{'agent' if is_worker else 'session'}:{work.key.work_id.value}"


_WORKING_EVENTS = {
    ProviderEventName.PRE_TOOL_USE: (AgentMode.TOOL_RUNNING, "PreToolUse"),
    ProviderEventName.POST_TOOL_USE: (AgentMode.WORKING, "PostToolUse"),
    ProviderEventName.POST_TOOL_USE_FAILURE: (AgentMode.WORKING, "PostToolUseFailure"),
    ProviderEventName.STOP_BACKGROUND: (AgentMode.LONG_TASK_PROGRESS, "Stop"),
}


def agent_status_from_canonical_work(
    work: CanonicalWorkTruth,
    *,
    overlay: CanonicalStatusOverlay | None = None,
    requests: Mapping[RequestKey, CanonicalRequestTruth] | None = None,
) -> AgentStatus:
    """Project one canonical work row into the temporary AgentStatus facade."""
    if type(work) is not CanonicalWorkTruth:
        raise ValueError("invalid canonical work truth")
    if overlay is not None and type(overlay) is not CanonicalStatusOverlay:
        raise ValueError("invalid canonical status overlay")
    request_key = _status_request_key(work, requests)
    request = requests.get(request_key) if requests is not None and request_key is not None else None
    open_request = bool(work.request_keys) if requests is None else (
        request is not None
        and request.phase in {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED}
        and request.next_actor is NextActor.USER
    )
    quieted = bool(open_request and request is not None and request.quieted)
    awaiting_answer = open_request and not quieted
    mode, event_name = {
        WorkLifecycle.IDLE: (AgentMode.IDLE_READY, "SessionStart"),
        WorkLifecycle.ACTIVE: (AgentMode.WORKING, "UserPromptSubmit"),
        WorkLifecycle.WAITING: (
            AgentMode.WAITING_FOR_INPUT,
            "PermissionRequest" if request_key is not None else "Waiting",
        ),
        WorkLifecycle.COMPLETED: (AgentMode.COMPLETED, "Stop"),
        WorkLifecycle.FAILED: (AgentMode.BLOCKED_ERROR, "StopFailure"),
        WorkLifecycle.UNKNOWN: (
            (AgentMode.ENDED_UNCONFIRMED, "StopUnconfirmed")
            if work.next_actor is NextActor.NONE
            else (AgentMode.UNKNOWN, "Unknown")
        ),
    }[work.lifecycle]
    if work.lifecycle is WorkLifecycle.ACTIVE:
        mode, event_name = _WORKING_EVENTS.get(hook_watermark_working_event(work.watermark), (mode, event_name))
    provider = work.key.source_key.provider_id
    matching_overlay = overlay is not None and (
        overlay.watermark == work.watermark
        or overlay.status.updated_at
        >= _canonical_datetime(work.observed_at_epoch)
    )
    session_ended = hook_watermark_ends_session(work.watermark)
    ended_with_outcome = session_ended and work.lifecycle in {WorkLifecycle.FAILED, WorkLifecycle.UNKNOWN}
    if ended_with_outcome:
        matching_overlay = False
    projected_mode = (
        AgentMode.WAITING_FOR_INPUT
        if awaiting_answer
        else mode
        if work.request_keys
        else overlay.status.mode
        if matching_overlay
        else mode
    )
    projected_event_name = (
        "PermissionRequest"
        if awaiting_answer
        else overlay.status.event_name
        if matching_overlay
        else event_name
    )
    projected_updated_at = (
        max(overlay.status.updated_at, _canonical_datetime(work.observed_at_epoch))
        if matching_overlay
        else _canonical_datetime(work.observed_at_epoch)
    )
    agent_id = _canonical_agent_id(work)
    parent_links = overlay.status.parent_links if overlay is not None else ()
    session_id = work.key.work_id.value
    if not parent_links and (work.cursor_worker or (provider == "hermes" and work.parent_key is not None)):
        parent = None if work.parent_key is None else f"{provider}:session:{work.parent_key.work_id.value}"
        parent_links = (ParentLink(agent_id, parent, provider, work.watermark.occurred_at_epoch),)
    if work.parent_key is not None and provider != "hermes" and not work.cursor_worker:
        session_id = work.parent_key.work_id.value
    return AgentStatus(
        provider=provider,
        agent_id=agent_id,
        display_name=(
            overlay.status.display_name
            if matching_overlay and overlay.preserve_display_name
            else work.safe_label
        ),
        mode=projected_mode,
        updated_at=projected_updated_at,
        event_name=projected_event_name,
        session_id=session_id,
        cwd=None,
        session_title=overlay.status.session_title if matching_overlay else None,
        started_at=overlay.status.started_at if matching_overlay else None,
        project=overlay.status.project if matching_overlay else None,
        tool_name=(
            overlay.status.tool_name if matching_overlay and overlay.preserve_details else None
        ),
        message=overlay.status.message if matching_overlay and overlay.preserve_details else None,
        origin=overlay.status.origin if matching_overlay and overlay.preserve_details else None,
        stale=not (request is not None and request.quieted) and work.source_freshness
        not in {SourceFreshness.FRESH, SourceFreshness.PARTIAL}
        and not (
            work.source_freshness is SourceFreshness.RESTORED
            and (open_request or matching_overlay)
        ),
        work_key=work.key,
        parent_links=parent_links,
        request_key=request_key,
        ask_quieted=quieted,
        terminal_cause=(work.terminal_cause if projected_mode is AgentMode.BLOCKED_ERROR
                        else ProviderTerminalCause.NONE),
        session_ended=session_ended,
        restored_ask=projected_mode is AgentMode.WAITING_FOR_INPUT and (
            request._observation_authority is ObservationAuthority.RESTORED_LAST_KNOWN
            if request is not None
            else request_key is None and work.observation_authority is ObservationAuthority.RESTORED_LAST_KNOWN
        ),
        cloud_ingested=work.cloud_ingested,
    )


#: Their rows can take another ID from a second row's evidence, so all of
#: them stay in the roster.
RENAMED_ROW_PROVIDERS = frozenset({"grok", "hermes", "openclaw"})


class _CanonicalProjection:
    """Presence index and memo for the live monitor's canonical rows."""

    def __init__(self) -> None:
        self.indexed: tuple[CanonicalWorkTruth, ...] = ()
        self.unfiltered: dict[WorkKey, CanonicalWorkTruth] = {}
        self.finished: list[tuple[datetime, CanonicalWorkTruth]] = []
        self.renamed: set[WorkKey] = set()
        self.children: dict[WorkKey, set[WorkKey]] = {}
        self.sources: set[SourceKey] = set()
        self.memo: dict[WorkKey, tuple[CanonicalWorkTruth, CanonicalStatusOverlay | None, AgentStatus]] = {}
        self.memo_lock = threading.Lock()

    def _rebuild(self, works: tuple[CanonicalWorkTruth, ...]) -> None:
        self.unfiltered.clear()
        self.finished.clear()
        self.renamed.clear()
        self.children.clear()
        self.sources.clear()
        for work in works:
            self.sources.add(work.key.source_key)
            if canonical_provider_id(work.key.source_key.provider_id) in RENAMED_ROW_PROVIDERS:
                self.renamed.add(work.key)
            if work.parent_key is not None:
                self.children.setdefault(work.parent_key, set()).add(work.key)
            if work.lifecycle is WorkLifecycle.COMPLETED and not work.request_keys:
                self.finished.append((_canonical_datetime(work.observed_at_epoch), work))
            else:
                self.unfiltered[work.key] = work
        self.finished.sort(key=lambda row: row[0])
        self.indexed = works

    def select(
        self,
        state: CanonicalOperatorState,
        overlays: Mapping[WorkKey, CanonicalStatusOverlay],
        supplemental: tuple[AgentStatus, ...],
        now: datetime,
        horizon: float,
    ) -> tuple[tuple[CanonicalWorkTruth, ...], tuple[AgentStatus, ...]]:
        if state.works is not self.indexed:
            self._rebuild(state.works)
        sources: dict[str, list[SourceKey]] = {}
        for source in self.sources:
            sources.setdefault(canonical_provider_id(source.provider_id), []).append(source)

        def expired_completion(status: AgentStatus) -> bool:
            return (
                status.mode is AgentMode.COMPLETED
                and status.updated_at.utcoffset() is not None
                and bounded_age_seconds(now, status.updated_at) > horizon
            )

        first_recent = bisect_left(
            self.finished, -horizon, key=lambda row: -(now - row[0]).total_seconds(),
        )
        selected = dict(self.unfiltered)
        selected.update((work.key, work) for _, work in self.finished[first_recent:])
        selected.update((key, state.works_by_key[key]) for key in self.renamed)
        parents: dict[str, set[str]] = {}
        children: dict[str, set[str]] = {}

        def relate(child: str, parent: str | None) -> None:
            if parent is not None and parent != child:
                parents.setdefault(child, set()).add(parent)
                children.setdefault(parent, set()).add(child)

        def read_links(status: AgentStatus) -> None:
            for link in status.parent_links:
                relate(link.child, link.parent)
                relate(link.child, status.agent_id)

        # Overlay modes and timestamps can make an old row visible again.
        for key, overlay in overlays.items():
            status = overlay.status
            read_links(status)
            work = state.works_by_key.get(key)
            if work is not None and not expired_completion(status):
                selected[key] = work
        # Keep every observation for a potentially visible ID, including an
        # old canonical completion that blocks an even older working row.
        # When all observations for an independent ID are expired
        # completions, none can add a row or metadata to the live roster.
        kept: set[str] = set()
        for status in supplemental:
            read_links(status)
            relate(status.agent_id, status.parent_agent_id)
            if status.provider in RENAMED_ROW_PROVIDERS or not expired_completion(status):
                kept.add(status.agent_id)

        def find(agent_id: str) -> list[CanonicalWorkTruth]:
            provider, _, identity = agent_id.partition(":")
            try:
                work_id = WorkIdentifier(identity.partition(":")[2])
            except ValueError:
                return []
            keys = (WorkKey(source, work_id) for source in sources.get(provider, ()))
            return [state.works_by_key[key] for key in keys if key in state.works_by_key]

        def keep(agent_id: str) -> Iterable[str]:
            """Take every row of this agent and name what it runs under."""
            yield from parents.get(agent_id, ())
            for work in find(agent_id):
                selected[work.key] = work
                if (parent := work.parent_key) is not None:
                    provider = canonical_provider_id(parent.source_key.provider_id)
                    yield f"{provider}:session:{parent.work_id.value}"
                    yield f"{provider}:agent:{parent.work_id.value}"

        # Walk up from each kept worker and take that whole family: its name
        # counts every worker under the same head, finished ones included.
        kept.update([_canonical_agent_id(work) for work in selected.values()])
        family = [parent for agent_id in kept for parent in keep(agent_id)]
        walked: set[str] = set()
        while family:
            agent_id = family.pop()
            if agent_id in walked:
                continue
            walked.add(agent_id)
            family.extend(keep(agent_id))
            family.extend(children.get(agent_id, ()))
            for work in find(agent_id):
                family.extend(
                    _canonical_agent_id(state.works_by_key[child]) for child in self.children.get(work.key, ())
                )
        kept |= walked
        return tuple(selected.values()), tuple(status for status in supplemental if status.agent_id in kept)

    def project(
        self,
        works: tuple[CanonicalWorkTruth, ...],
        overlays: Mapping[WorkKey, CanonicalStatusOverlay],
        requests: Mapping[RequestKey, CanonicalRequestTruth],
    ) -> tuple[AgentStatus, ...]:
        statuses = []
        with self.memo_lock:
            for work in works:
                overlay = overlays.get(work.key)
                # Live ask phases and pending links can change independently
                # of the work. Keep their projection on the existing path.
                if work.request_keys:
                    statuses.append(agent_status_from_canonical_work(work, overlay=overlay, requests=requests))
                    continue
                cached = self.memo.get(work.key)
                if cached is None or cached[0] is not work or cached[1] is not overlay:
                    cached = (work, overlay, agent_status_from_canonical_work(work, overlay=overlay, requests=requests))
                    self.memo[work.key] = cached
                    if len(self.memo) > MAX_CANONICAL_WORKS:
                        self.memo.pop(next(iter(self.memo)))
                statuses.append(cached[2])
        return tuple(statuses)


def _snapshot_from_operator_state(
    state: CanonicalOperatorState,
    *,
    events: tuple[CanonicalOperatorEvent, ...],
    sources: tuple[SourceSpec, ...],
    collected_at: datetime,
    restore_health: RestoreHealth,
    status_overlays: Mapping[WorkKey, CanonicalStatusOverlay] = MappingProxyType({}),
    supplemental_statuses: tuple[AgentStatus, ...] = (),
    stale_after_seconds: float,
    tool_running_timeout_seconds: float,
    completed_visible_seconds: float,
    idle_visible_seconds: float,
    post_tool_working_visible_seconds: float,
    canonical_projected_uses_age_windows: bool,
    session_is_live: Callable[[AgentStatus], bool] | None = None,
    dismissed_asks: frozenset[tuple[str, int]] = frozenset(),
    retain_liveness_candidates: bool = False,
    project_works: Callable[[Mapping[RequestKey, CanonicalRequestTruth]], tuple[AgentStatus, ...]] | None = None,
) -> MonitorSnapshot:
    # Asks the person dismissed locally are held before anything reads them.
    state = apply_ask_dismissals(state, dismissed_asks)
    requests_by_key = {request.key: request for request in state.requests}
    projected = project_works(requests_by_key) if project_works is not None else tuple(
        agent_status_from_canonical_work(
            work,
            overlay=status_overlays.get(work.key),
            requests=requests_by_key,
        )
        for work in state.works
    )
    rows = _roster_rows(
        projected,
        supplemental_statuses,
        requests_by_key=requests_by_key,
        dismissed_asks=dismissed_asks,
        collected_at=collected_at,
        stale_after_seconds=stale_after_seconds,
        tool_running_timeout_seconds=tool_running_timeout_seconds,
        completed_visible_seconds=completed_visible_seconds,
        idle_visible_seconds=idle_visible_seconds,
        post_tool_working_visible_seconds=post_tool_working_visible_seconds,
        canonical_projected_uses_age_windows=canonical_projected_uses_age_windows,
        session_is_live=session_is_live,
        retain_liveness_candidates=retain_liveness_candidates,
    )
    return _snapshot_from_rows(
        rows, state, events=events, sources=sources, collected_at=collected_at, restore_health=restore_health,
    )


def _roster_rows(
    projected: tuple[AgentStatus, ...],
    supplemental_statuses: tuple[AgentStatus, ...],
    *,
    requests_by_key: Mapping[RequestKey, CanonicalRequestTruth],
    dismissed_asks: frozenset[tuple[str, int]],
    collected_at: datetime,
    stale_after_seconds: float,
    tool_running_timeout_seconds: float,
    completed_visible_seconds: float,
    idle_visible_seconds: float,
    post_tool_working_visible_seconds: float,
    canonical_projected_uses_age_windows: bool = False,
    session_is_live: Callable[[AgentStatus], bool] | None = None,
    retain_liveness_candidates: bool = False,
    name_rows: Callable[..., dict[str, str]] | None = None,
) -> tuple[AgentStatus, ...]:
    """The present rows of any set of sessions no other session can change.

    ``FamilyRoster`` runs this on one family at a time. A rule added here that
    reads the clock needs its limit in ``LiveAgentMonitor._family_roster``."""
    projected_by_agent_id = {status.agent_id: status for status in projected}
    merged = _merged_status_candidates(
        (
            *projected,
            *(
                status
                for status in supplemental_statuses
                if (
                    (existing := projected_by_agent_id.get(status.agent_id)) is None
                    or (
                        # Precedence decides only between observations of the
                        # same moment. A supplemental row is seeded once -- by
                        # the startup replay or a transcript read -- and never
                        # touched by normalized ingest, so without the clock
                        # bound an old PreToolUse outranks every newer
                        # canonical truth for the rest of the process'
                        # lifetime: a session that ended read "Working" until
                        # the presence horizon removed the row outright.
                        status.priority < existing.priority
                        and status.updated_at >= existing.updated_at
                    )
                    or (
                        status.updated_at > existing.updated_at
                        and (
                            status.priority <= existing.priority
                            or existing.mode is AgentMode.BLOCKED_ERROR
                            or status.event_name == "Notification"
                        )
                    )
                )
            ),
            *(replace(status, event_name="LineageObserved") for status in supplemental_statuses if status.parent_links or status.session_title or status.t3_thread_id),
        ),
        now=collected_at.timestamp(), name_rows=name_rows,
    )
    merged = _reconcile_delegating_parents(merged, collected_at)
    if dismissed_asks:
        merged = tuple(
            _status_without_dismissed_ask(status, requests_by_key, dismissed_asks)
            for status in merged
        )
    if not canonical_projected_uses_age_windows and post_tool_working_visible_seconds >= 0:
        # A finished tool is not a sign the turn is over: the model may think for minutes.
        post_tool_working_visible_seconds = max(post_tool_working_visible_seconds, WORKING_SILENCE_SECONDS)
    # Hour-silent rows are history, not presence.
    presence_horizon = max(PRESENCE_HORIZON_SECONDS, float(stale_after_seconds or 0.0))
    rows: list[AgentStatus] = []
    for status in merged:
        # An ask nobody has answered is not history, however long ago it
        # was heard: it stays present until it is settled or its session
        # ends (``ask_lifetime``).
        asking = status_is_unanswered_ask(status) and (
            status.request_key is None
            or ((request := requests_by_key.get(status.request_key)) is not None
                and request.phase in {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED})
        )
        working_shaped = status.mode in {
            AgentMode.WORKING, AgentMode.TOOL_RUNNING, AgentMode.LONG_TASK_PROGRESS,
        }
        process_vouched = (
            working_shaped
            and session_is_live is not None
            and session_is_live(status)
        )
        if (
            not asking
            and not process_vouched
            and not (retain_liveness_candidates and working_shaped)
            and bounded_age_seconds(collected_at, status.updated_at) > presence_horizon
        ):
            continue
        effective = status
        if not (retain_liveness_candidates and working_shaped):
            effective = status_for_snapshot(
                status,
                collected_at,
                post_tool_working_visible_seconds=post_tool_working_visible_seconds,
                session_is_live=lambda _: process_vouched,
            )
        projected_status = projected_by_agent_id.get(status.agent_id)
        is_stale = (
            status_is_stale(
                effective,
                collected_at,
                stale_after_seconds=stale_after_seconds,
                tool_running_timeout_seconds=tool_running_timeout_seconds,
                completed_visible_seconds=completed_visible_seconds,
                idle_visible_seconds=idle_visible_seconds,
            )
            if projected_status is not None and canonical_projected_uses_age_windows
            else projected_status.stale
            if projected_status is not None
            else status_is_stale(
                effective,
                collected_at,
                stale_after_seconds=stale_after_seconds,
                tool_running_timeout_seconds=tool_running_timeout_seconds,
                completed_visible_seconds=completed_visible_seconds,
                idle_visible_seconds=idle_visible_seconds,
            )
        )
        if process_vouched:
            is_stale = False
        rows.append(_replace_stale(effective, is_stale))
    return tuple(rows)


def _snapshot_from_rows(
    rows: tuple[AgentStatus, ...],
    state: CanonicalOperatorState,
    *,
    events: tuple[CanonicalOperatorEvent, ...],
    sources: tuple[SourceSpec, ...],
    collected_at: datetime,
    restore_health: RestoreHealth,
    demote: Callable[[AgentStatus], AgentStatus] | None = None,
) -> MonitorSnapshot:
    """Order the rows and set the quiet ones aside while anything runs."""
    fresh = [status for status in rows if not status.stale]
    stale = [status for status in rows if status.stale]
    if any(status_counts_active(status) for status in fresh):
        inactive = [status for status in fresh if not status_counts_active(status)]
        fresh = [status for status in fresh if status_counts_active(status)]
        stale.extend((demote or partial(_replace_stale, stale=True))(status) for status in inactive)

    fresh.sort(key=lambda status: (status.priority, -status.updated_at.timestamp()))
    stale.sort(key=lambda status: (status.priority, -status.updated_at.timestamp()))
    aggregate = aggregate_status(tuple(fresh), tuple(stale))
    if not fresh and not stale and restore_health in {
        RestoreHealth.DEGRADED,
        RestoreHealth.CORRUPT,
        RestoreHealth.UNSUPPORTED,
        RestoreHealth.UNAVAILABLE,
    }:
        aggregate = AggregateStatus(AgentMode.UNKNOWN, 0, 0, None)
    return MonitorSnapshot(
        aggregate=aggregate,
        statuses=tuple(fresh),
        stale_statuses=tuple(stale),
        sources=sources,
        collected_at=collected_at,
        operator_state=state,
        operator_events=events,
        restore_health=restore_health,
    )


@dataclass(frozen=True)
class MonitorSnapshot:
    aggregate: AggregateStatus
    statuses: tuple[AgentStatus, ...]
    stale_statuses: tuple[AgentStatus, ...]
    sources: tuple[SourceSpec, ...]
    collected_at: datetime
    operator_state: CanonicalOperatorState | None = None
    operator_events: tuple[CanonicalOperatorEvent, ...] = ()
    restore_health: RestoreHealth = RestoreHealth.NOT_ATTEMPTED
    unusable_hooks: tuple[tuple[str, int], ...] = ()
    consume_activity_events: Callable[[], bool] | None = field(default=None, repr=False, compare=False)
    recovered_attention_events: tuple[CanonicalOperatorEvent, ...] = field(default=(), repr=False, compare=False)
    # Seconds of silence that make each agent quiet; None inside a tool call.
    quiet_after: Mapping[str, float | None] = field(default_factory=dict, repr=False, compare=False)

    @cached_property
    def agent_group_resolution(self):
        from .agent_groups import resolve_agent_groups

        return resolve_agent_groups((*self.statuses, *self.stale_statuses), now=self.collected_at.timestamp())

    def to_dict(self) -> dict:
        return {
            "collected_at": self.collected_at.isoformat(),
            "sources": [
                {"provider": source.provider, "path": str(source.path)}
                for source in self.sources
            ],
            "aggregate": self.aggregate.to_dict(self.collected_at),
            "statuses": [
                status.to_dict(self.collected_at) for status in self.statuses
            ],
            "stale_statuses": [
                status.to_dict(self.collected_at) for status in self.stale_statuses
            ],
            "operator_generation": (
                self.operator_state.generation
                if self.operator_state is not None
                else None
            ),
            "operator_event_count": len(self.operator_events),
            "restore_health": self.restore_health.value,
        }


class LiveSessionMemory:
    """What the liveness sweep last proved alive, and when it said so.

    Every monitor that turns silence into ``ENDED_UNCONFIRMED`` needs this,
    because the silence timer is the weaker evidence of the two: it infers
    an ending, while the process table observes one. The sweep already
    forks a ``ps`` for the dead half of the question every five seconds, so
    the live half costs nothing extra.

    The defaults are class attributes so a monitor that never hears from a
    sweep -- a test, a replay, an import -- behaves exactly as it did
    before this existed.
    """

    _live_session_evidence: tuple[float, frozenset[tuple[str, str]]] = (0.0, frozenset())
    #: Counts every change a snapshot could show: an ingested record or
    #: batch, an acknowledgement folded in, a restore, a new live set. The
    #: daemon's refresh admission fingerprints this number instead of the
    #: state, so a hook's change is admitted at once rather than waiting for
    #: the heartbeat.
    revision: int = 0

    #: Optional callable returning the RequestKeys local triage has
    #: acknowledged (``operator-triage.json`` lives on the controller, not
    #: the collector). Pulled at reduce time so an acknowledge or a resume
    #: applies to the very next batch.
    acknowledged_requests_supplier: Callable[[], frozenset[RequestKey]] | None = None

    def _acknowledged_request_keys(self) -> frozenset[RequestKey]:
        """The asks a local acknowledgement currently covers.

        Anything malformed -- no supplier, a throwing supplier, a wrong
        shape -- fails closed to "nothing acknowledged" rather than
        poisoning the reduce.
        """
        supplier = getattr(self, "acknowledged_requests_supplier", None)
        if not callable(supplier):
            return frozenset()
        try:
            keys = supplier()
        except Exception:
            return frozenset()
        if type(keys) is not frozenset:
            try:
                keys = frozenset(keys)
            except TypeError:
                return frozenset()
        if len(keys) > MAX_CANONICAL_REQUESTS or not all(
            type(key) is RequestKey for key in keys
        ):
            return frozenset()
        return keys

    #: Optional callable returning the ``ask_lifetime.ask_dismissal_key``
    #: identities of the asks the person dismissed locally. Pulled on every
    #: snapshot so a dismissal applies to the very next read; a missing or
    #: throwing supplier means nothing is dismissed.
    dismissed_asks_supplier: Callable[[], frozenset[tuple[str, int]]] | None = None

    def _dismissed_ask_keys(self) -> frozenset[tuple[str, int]]:
        supplier = getattr(self, "dismissed_asks_supplier", None)
        if not callable(supplier):
            return frozenset()
        try:
            keys = supplier()
        except Exception:
            return frozenset()
        return keys if type(keys) is frozenset else frozenset()

    def note_live_sessions(
        self, sessions: Iterable[tuple[str, str]], *, now: float | None = None
    ) -> bool:
        """Publish process proof and report a pair or trust-validity change."""

        pairs = frozenset(
            (str(provider), str(session_id))
            for provider, session_id in sessions
            if provider and session_id
        )
        clock_now = time.time()
        stamp = clock_now if now is None else now
        previous_stamp, previous_pairs = self._live_session_evidence
        previous_valid = bool(previous_pairs) and 0 <= clock_now - previous_stamp <= LIVE_SESSION_TRUST_SECONDS
        valid = bool(pairs) and 0 <= clock_now - stamp <= LIVE_SESSION_TRUST_SECONDS
        changed = pairs != previous_pairs or valid != previous_valid
        if changed:
            self.revision += 1
        # Publish the clock and its witnesses together, so a reader cannot
        # pair a new stamp with the previous sweep's processes.
        self._live_session_evidence = (stamp, pairs)
        return changed

    def session_is_live(self, status: AgentStatus) -> bool:
        """Whether the sweep vouched for this session's process, recently.

        Affirmative only: every "no" here -- no session id, no sweep, a
        sweep too old to trust -- leaves the silence rule exactly in
        charge, so this can never keep a killed session looking alive.
        """

        session_id = getattr(status, "session_id", None)
        if not session_id:
            return False
        stamp, live = self._live_session_evidence
        if not live:
            return False
        if not 0 <= time.time() - stamp <= LIVE_SESSION_TRUST_SECONDS:
            return False
        return (str(getattr(status, "provider", "")), str(session_id)) in live


@dataclass(frozen=True, slots=True)
class _TranscriptSettlement:
    key: RequestKey
    admission: ProviderWatermark
    remaining: frozenset[str]

    def batch(self, observed_at: float) -> ProviderFactBatch:
        source = self.key.work_key.source_key
        event = f"transcript-result:{self.admission.event_token.value}"
        watermark = replace(
            self.admission, event_token=EventToken(hashlib.sha256(event.encode()).hexdigest()),
        )
        return ProviderFactBatch(
            source, ObservationAuthority.FALLBACK_OBSERVATION, SourceHealth.HEALTHY,
            SourceFreshness.FRESH, observed_at, watermark, (),
            (ProviderRequestFact(self.key, ProviderRequestState.RESOLVED, RequestKind.PERMISSION,
                                 NextActor.NONE, watermark, _transcript_admission=self.admission),), (),
        )


@dataclass(slots=True)
class _PermissionAdmission:
    owner: tuple[WorkKey, str]
    tool: str | None
    calls: set[str | None]


_SETTLED_CALL = object()


class AgentMonitor(LiveSessionMemory):
    def __init__(
        self,
        sources: Iterable[SourceSpec] | None = None,
        stale_after_seconds: float = 3600.0,
        tool_running_timeout_seconds: float = 0.0,
        completed_visible_seconds: float = COMPLETED_VISIBLE_SECONDS,
        idle_visible_seconds: float = IDLE_VISIBLE_SECONDS,
        post_tool_working_visible_seconds: float = POST_TOOL_WORKING_VISIBLE_SECONDS,
        max_lines_per_source: int = 5000,
        transcript_records_cache_max_entries: int = TRANSCRIPT_RECORDS_CACHE_MAX_ENTRIES,
        transcript_file_list_cache_max_entries: int = TRANSCRIPT_FILE_LIST_CACHE_MAX_ENTRIES,
        transcript_records_cache_max_bytes: int = TRANSCRIPT_RECORDS_CACHE_MAX_BYTES,
        clock_sampler: Callable[[], ClockSample] = _default_clock_sample,
        acknowledged_requests_supplier: Callable[[], frozenset[RequestKey]] | None = None,
        transcript_requests_supplier: Callable[[], tuple[tuple[CanonicalRequestTruth, frozenset[str]], ...]] | None = None,
        transcript_extra_homes: Mapping[str, list[str]] | None = None,
    ) -> None:
        self.transcript_records_cache_max_bytes = max(0, transcript_records_cache_max_bytes)
        self.sources = tuple(sources) if sources is not None else default_sources()
        self._transcript_requests_supplier = transcript_requests_supplier
        self._transcript_extra_homes = transcript_extra_homes or {}
        self._settlement_reads = {}
        self.stale_after_seconds = stale_after_seconds
        self.tool_running_timeout_seconds = tool_running_timeout_seconds
        self.completed_visible_seconds = completed_visible_seconds
        self.idle_visible_seconds = idle_visible_seconds
        self.post_tool_working_visible_seconds = post_tool_working_visible_seconds
        self.max_lines_per_source = max_lines_per_source
        self.transcript_records_cache_max_entries = max(
            0, transcript_records_cache_max_entries
        )
        self.transcript_file_list_cache_max_entries = max(
            0, transcript_file_list_cache_max_entries
        )
        self._log_records_cache: dict[tuple[str, str, int], CachedTranscriptRecords] = {}
        self._transcript_records_cache: dict[tuple[str, str], CachedTranscriptRecords] = {}
        self._transcript_replay_files: dict[tuple[str, str], TranscriptFileProgress] = {}
        self._transcript_replay_delivered: dict[TranscriptSessionKey, dict[bytes, None]] = {}
        self._transcript_replay_selected: set[tuple[str, str]] = set()
        self._transcript_progress_lock = threading.Lock()
        self._transcript_file_list_cache: dict[
            tuple[str, str, int], CachedTranscriptFileList
        ] = {}
        self._latest_status_signature: tuple[Any, ...] | None = None
        self._latest_statuses_by_key: dict[str, AgentStatus] | None = None
        self._clock_sampler = clock_sampler
        self.acknowledged_requests_supplier = acknowledged_requests_supplier
        self.operator_state = empty_operator_state()
        self._canonical_signature: tuple[Any, ...] | None = None
        self._initial_replay_failures: set[tuple[WorkKey, ProviderWatermark]] | None = None
        self._pending_operator_events: tuple[CanonicalOperatorEvent, ...] = ()
        self._canonical_records_seen = False
        self._canonical_status_overlays_by_work_key: dict[WorkKey, CanonicalStatusOverlay] = {}
        self._canonical_statuses_by_agent_id: dict[str, AgentStatus] = {}

    def snapshot(self) -> MonitorSnapshot:
        now = _canonical_datetime(self._clock_sampler().wall_epoch)
        if self._refresh_canonical_state():
            events = self._pending_operator_events
            self._pending_operator_events = ()
            return _snapshot_from_operator_state(
                self.operator_state,
                events=events,
                sources=self.sources,
                collected_at=now,
                restore_health=RestoreHealth.NOT_ATTEMPTED,
                status_overlays=MappingProxyType(
                    dict(self._canonical_status_overlays_by_work_key)
                ),
                supplemental_statuses=tuple(self._canonical_statuses_by_agent_id.values()),
                stale_after_seconds=self.stale_after_seconds,
                tool_running_timeout_seconds=self.tool_running_timeout_seconds,
                completed_visible_seconds=self.completed_visible_seconds,
                idle_visible_seconds=self.idle_visible_seconds,
                post_tool_working_visible_seconds=self.post_tool_working_visible_seconds,
                canonical_projected_uses_age_windows=True,
                session_is_live=self.session_is_live,
                dismissed_asks=self._dismissed_ask_keys(),
            )
        statuses_by_key = self._latest_statuses()

        fresh: list[AgentStatus] = []
        stale: list[AgentStatus] = []
        for status in statuses_by_key.values():
            effective = status_for_snapshot(
                status,
                now,
                post_tool_working_visible_seconds=self.post_tool_working_visible_seconds,
                session_is_live=self.session_is_live,
            )
            is_stale = self.is_stale_status(effective, now)
            current = _replace_stale(effective, is_stale)
            if is_stale:
                stale.append(current)
            else:
                fresh.append(current)

        if any(status_counts_active(status) for status in fresh):
            inactive = [status for status in fresh if not status_counts_active(status)]
            fresh = [status for status in fresh if status_counts_active(status)]
            stale.extend(_replace_stale(status, True) for status in inactive)

        fresh.sort(key=lambda status: (status.priority, -status.updated_at.timestamp()))
        stale.sort(key=lambda status: (status.priority, -status.updated_at.timestamp()))

        visible = tuple(fresh)
        # The snapshot ALWAYS carries stale statuses; consumers decide
        # visibility (dropdown idle fallback, CLI --all).
        stale_visible = tuple(stale)
        aggregate = aggregate_status(visible, stale_visible)

        return MonitorSnapshot(
            aggregate=aggregate,
            statuses=visible,
            stale_statuses=stale_visible,
            sources=self.sources,
            collected_at=now,
        )

    def _refresh_canonical_state(self) -> bool:
        # The acknowledgement set is reduce INPUT: an "I'm on It" tap that
        # never reached the signature would leave requests claiming
        # LIVE_UNACKNOWLEDGED until the next file write re-derived them.
        signature = (self._input_signature(), self._acknowledged_request_keys())
        if signature == self._canonical_signature:
            return self._canonical_records_seen
        clock = self._clock_sampler()
        metadata_by_session: dict[str, StatusMetadata] = {}
        metadata_by_status: dict[str, StatusMetadata] = {}
        pending_permissions_by_key: dict[str, set[str]] = {}
        status_overlays: dict[WorkKey, CanonicalStatusOverlay] = {}
        compatibility_statuses_by_agent_id: dict[str, AgentStatus] = {}
        suppressed_work_keys: set[WorkKey] = set()
        batches: list[ProviderFactBatch] = []
        for record in sorted(self._iter_records(), key=lambda candidate: candidate.logged_at):
            metadata = metadata_for_record(
                record,
                metadata_by_session,
                metadata_by_status,
            )
            ignored = mode_for_event(record) is not None and should_ignore_record(record, metadata)
            status = None if ignored else status_from_event(record, metadata)
            keep_status = False
            if status is not None:
                track_pending_permissions(record, pending_permissions_by_key)
                previous = compatibility_statuses_by_agent_id.get(status.agent_id)
                keep_status = not should_ignore_status_transition(
                    previous,
                    status,
                    pending_permissions_by_key.get(status.agent_id, set()),
                    requests_input=notification_requests_input(record),
                    maintenance=is_compaction_record(record),
                )
                if keep_status:
                    compatibility_statuses_by_agent_id[status.agent_id] = status
            batch = _batch_for_hook_record(record, clock=clock)
            if batch is None:
                continue
            if ignored:
                suppressed_work_keys.update(fact.key for fact in batch.work_facts)
                continue
            if status is not None and keep_status:
                transcript_source = record.raw.get("source") in TRANSCRIPT_PROVIDERS
                for fact in batch.work_facts:
                    # Same rule as ingest_record: a compat status only
                    # overlays the work fact it actually names.
                    fact_agent_id = _canonical_agent_id(fact, infer_openclaw_worker=False)
                    if status.agent_id != fact_agent_id:
                        continue
                    status_overlays[fact.key] = CanonicalStatusOverlay(
                        watermark=fact.watermark,
                        status=status,
                        preserve_display_name=True,
                        preserve_details=transcript_source,
                    )
                if not batch.work_facts and is_compaction_record(record):
                    _restate_overlay(status_overlays, status)
            batches.append(batch)
        batches = sorted(batches, key=_batch_sort_key)
        if self._initial_replay_failures is None:
            # Journal history predates this monitor. Keep its outcome without
            # treating an old unclassified failure as a newly observed alarm.
            self._initial_replay_failures = {
                (fact.key, fact.watermark)
                for batch in batches
                for fact in batch.work_facts
                if fact.lifecycle is WorkLifecycle.FAILED
                and fact.terminal_cause is ProviderTerminalCause.NONE
            }
        self._canonical_signature = signature
        self._canonical_records_seen = bool(batches)
        self._canonical_status_overlays_by_work_key = status_overlays
        self._canonical_statuses_by_agent_id = compatibility_statuses_by_agent_id
        if not batches:
            self.operator_state = empty_operator_state()
            self._pending_operator_events = ()
            return False
        previous_watermarks = dict(self.operator_state.source_watermarks)
        state = empty_operator_state()
        events: dict[SemanticEventKey, CanonicalOperatorEvent] = {}
        acknowledged = self._acknowledged_request_keys()
        for batch in batches:
            reduced = reduce_operator_state(
                state,
                batch,
                clock=clock,
                acknowledged_requests=acknowledged,
            )
            state = reduced.state
            events.update((event.key, event) for event in reduced.events)
        if suppressed_work_keys:
            remaining_works = tuple(
                work for work in state.works if work.key not in suppressed_work_keys
            )
            remaining_requests = tuple(
                request
                for request in state.requests
                if request.key.work_key not in suppressed_work_keys
            )
            remaining_sources = {work.key.source_key for work in remaining_works}
            state = replace(
                state,
                works=remaining_works,
                requests=remaining_requests,
                source_watermarks=tuple(
                    item for item in state.source_watermarks if item[0] in remaining_sources
                ),
            )
        open_ask_work_keys = {
            request.key.work_key
            for request in state.requests
            if request.phase in {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED}
            and request.next_actor is NextActor.USER
        }
        state = replace(state, works=tuple(
            replace(work, source_freshness=SourceFreshness.STALE)
            if work.lifecycle is WorkLifecycle.FAILED
            and (work.key, work.watermark) in self._initial_replay_failures
            and work.key not in open_ask_work_keys
            else work
            for work in state.works
        ))
        self.operator_state = state
        self._pending_operator_events = tuple(
            event
            for key, event in sorted(events.items())
            if (event.subject_key, key.provider_watermark) not in self._initial_replay_failures
            and (
                (retained := previous_watermarks.get(key.provider_watermark.source_key))
                is None
                or compare_watermarks(key.provider_watermark, retained)
                is WatermarkOrder.NEWER
            )
        )[:MAX_PENDING_OPERATOR_EVENTS]
        return True

    def _latest_statuses(self) -> dict[str, AgentStatus]:
        signature = self._input_signature()
        if (
            self._latest_status_signature == signature
            and self._latest_statuses_by_key is not None
        ):
            return dict(self._latest_statuses_by_key)

        statuses_by_key: dict[str, AgentStatus] = {}
        metadata_by_session: dict[str, StatusMetadata] = {}
        metadata_by_status: dict[str, StatusMetadata] = {}
        pending_permissions_by_key: dict[str, set[str]] = {}

        records = sorted(
            self._iter_records(),
            key=lambda record: record.logged_at,
        )

        for record in records:
            metadata = metadata_for_record(
                record,
                metadata_by_session,
                metadata_by_status,
            )
            status = status_from_event(record, metadata)
            if status is not None:
                track_pending_permissions(record, pending_permissions_by_key)
                previous = statuses_by_key.get(status.agent_id)
                if should_ignore_status_transition(
                    previous,
                    status,
                    pending_permissions_by_key.get(status.agent_id, set()),
                    requests_input=notification_requests_input(record),
                    maintenance=is_compaction_record(record),
                ):
                    continue
                statuses_by_key[status.agent_id] = status

        self._latest_status_signature = signature
        self._latest_statuses_by_key = dict(statuses_by_key)
        return statuses_by_key

    def input_signature(self) -> tuple[Any, ...]:
        """Cheap change-detection handle for callers that feed this
        monitor's records elsewhere (the status bar's transcript
        fallback): if this hasn't changed, iter_records() won't yield
        anything new."""
        return self._input_signature()

    def _input_signature(self) -> tuple[Any, ...]:
        parts: list[Any] = []
        selected = {}
        duplicates = False
        for source in self.sources:
            limit = _TRANSCRIPT_FILE_LIMITS.get(source.provider)
            if limit is None:
                parts.append((source.provider, str(source.path), file_signature(source.path)))
                continue
            files = self._transcript_source_signature(source.path, limit=limit, provider=source.provider)
            parts.append((source.provider, str(source.path), files))
            for path, stamp in files:
                if stamp is None:
                    continue
                key = (source.provider, *stamp[:2])
                known = selected.get(key)
                if known is None:
                    selected[key] = path
                else:
                    duplicates = True
                    preferred = {Path(item) for item in (path, known)
                                 if (source.provider, item) in self._transcript_replay_files}
                    if _transcript_path_rank(Path(path), preferred) < _transcript_path_rank(Path(known), preferred):
                        selected[key] = path

        if duplicates:
            seen = set()
            for index, (provider, root, files) in enumerate(parts):
                if provider not in _TRANSCRIPT_FILE_LIMITS:
                    continue
                paths = []
                for path, stamp in files:
                    key = (provider, *stamp[:2]) if stamp is not None else None
                    if key is None or (selected[key] == path and key not in seen):
                        paths.append((path, stamp))
                        seen.add(key)
                parts[index] = provider, root, tuple(paths)
        return tuple(parts)

    def _transcript_source_signature(
        self,
        root: Path,
        *,
        limit: int,
        provider: str,
    ) -> tuple[tuple[str, tuple[int, int, int, int, int] | None], ...]:
        return tuple(
            (str(path), file_signature(path))
            for path in self._recent_transcript_files(
                root,
                limit=limit,
                provider=provider,
            )
        )

    def iter_records(self) -> Iterable[HookEvent]:
        return self._iter_records()

    def transcript_replay_pending(self) -> bool:
        with self._transcript_progress_lock:
            return any(
                self._has_pending_transcript_rows(progress)
                for key, progress in self._transcript_replay_files.items()
                if key in self._transcript_replay_selected
            )

    def _has_pending_transcript_rows(self, progress: TranscriptFileProgress) -> bool:
        delivered = self._transcript_replay_delivered.get(progress.session, ())
        return progress.incomplete or any(row not in delivered for row in progress.pending)

    def transcript_record_delivered(self, key: TranscriptRecordKey) -> bool:
        _, session, row = key
        with self._transcript_progress_lock:
            return row in self._transcript_replay_delivered.get(session, ())

    def acknowledge_transcript_record(self, key: TranscriptRecordKey) -> None:
        file, session, row = key
        with self._transcript_progress_lock:
            progress = self._transcript_replay_files.get(file)
            if progress is None:
                return
            delivered = self._transcript_replay_delivered.setdefault(session, {})
            delivered[row] = None
            if progress.session == session:
                progress.pending.discard(row)
            if len(delivered) > TRANSCRIPT_REPLAY_ROW_LIMIT:
                del delivered[next(iter(delivered))]

    def iter_transcript_replay_records(self, signature, maximum_scanned) -> Iterable[TranscriptObservation]:
        """Read each file independently and replay rows the controller has not applied."""
        selected = {
            (source.provider, path)
            for source, (_, _, files) in zip(self.sources, signature, strict=True)
            if source.provider in _TRANSCRIPT_FILE_LIMITS
            for path, _ in files
        }
        with self._transcript_progress_lock:
            self._transcript_replay_selected = selected
            for key in tuple(self._transcript_replay_files):
                if len(self._transcript_replay_files) <= 2 * TRANSCRIPT_RECORDS_CACHE_MAX_ENTRIES:
                    break
                if key not in selected:
                    del self._transcript_replay_files[key]
            retained_sessions = {progress.session for progress in self._transcript_replay_files.values()}
            for session in self._transcript_replay_delivered.keys() - retained_sessions:
                del self._transcript_replay_delivered[session]
        scanned = 0
        scheduled = set()
        for source, (_, _, observed) in zip(self.sources, signature, strict=True):
            parser = _transcript_parser(source.provider)
            if parser is not None:
                for path, _ in observed:
                    key = source.provider, path
                    file = Path(path)
                    # Recheck at the same point where a full replay would
                    # read. Another writer may have moved since discovery.
                    stamp = file_signature(file)
                    with self._transcript_progress_lock:
                        progress = self._transcript_replay_files.setdefault(key, TranscriptFileProgress())
                        skip = stamp == progress.stamp and not self._has_pending_transcript_rows(progress)
                    if skip:
                        scanned += len(progress.keys)
                        if scanned > maximum_scanned:
                            raise OverflowError
                        continue
                    try:
                        records = self._cached_transcript_records(source.provider, file, parser)
                    except OSError:
                        with self._transcript_progress_lock:
                            progress.incomplete = True
                        continue
                    with self._transcript_progress_lock:
                        keys = progress.keys
                        if records:
                            progress.session = source.provider, records[0].session_id
                        session = progress.session
                        progress.pending = set(keys).difference(self._transcript_replay_delivered.get(session, ()))
                        pending = progress.pending.copy()
                    scanned += len(keys)
                    if scanned > maximum_scanned:
                        raise OverflowError
                    for row, token in zip(records, keys, strict=True):
                        # A linked transcript can be discovered under two paths.
                        identity = session, token
                        if token in pending and identity not in scheduled:
                            scheduled.add(identity)
                            yield TranscriptObservation(row, (key, session, token))
            else:
                for row in self._cached_log_records(source):
                    scanned += 1
                    if scanned > maximum_scanned:
                        raise OverflowError
                    yield TranscriptObservation(row, None)

    def iter_targeted_settlements(self) -> Iterable[_TranscriptSettlement]:
        from .session_timeline import permission_transcript_path, permission_transcript_results

        targets = {}
        paths = {}
        for request, remaining in self._transcript_requests_supplier() if self._transcript_requests_supplier else ():
            work = request.key.work_key
            provider, owner = work.source_key.provider_id, work.work_id.value
            hint = request.permission_transcript or PermissionTranscript(owner, None, None)
            # One directory walk per owner and path hint, even with parallel calls.
            identity = provider, owner, hint.session_id, hint.path_digest
            if remaining and identity not in paths:
                paths[identity] = permission_transcript_path(
                    provider, owner, hint, extras=tuple(self._transcript_extra_homes.get(provider, ())),
                )
            path = paths.get(identity) if remaining else None
            if path is not None or not remaining:
                targets.setdefault((provider, hint.session_id, owner, path), []).append((request, remaining))
        self._settlement_reads = {key: value for key, value in self._settlement_reads.items() if key in targets}
        for key, requests in targets.items():
            provider, session, owner, path = key
            results = frozenset()
            if path is not None and (signature := file_signature(path)) is not None:
                cached_signature, results = self._settlement_reads.get(key, (None, frozenset()))
                if cached_signature != signature:
                    results = permission_transcript_results(path, provider, session, owner)
                    if file_signature(path) != signature:
                        continue
                    self._settlement_reads[key] = signature, results
            for request, remaining in requests:
                if remaining <= results:
                    yield _TranscriptSettlement(request.key, request.watermark, remaining)

    def _iter_records(self) -> Iterable[HookEvent]:
        for source, (_, _, files) in zip(self.sources, self._input_signature(), strict=True):
            parser = _transcript_parser(source.provider)
            if parser is None:
                yield from self._cached_log_records(source)
            else:
                for path, _ in files:
                    yield from self._cached_transcript_records(source.provider, Path(path), parser)

    def _cached_log_records(self, source: SourceSpec) -> tuple[HookEvent, ...]:
        try:
            stat = source.path.stat()
        except OSError:
            return ()

        key = (source.provider, str(source.path), self.max_lines_per_source)
        cached = self._log_records_cache.get(key)
        if cached is not None and cached.mtime == stat.st_mtime and cached.size == stat.st_size:
            return cached.records

        records: list[HookEvent] = []
        for line in read_recent_lines(source.path, self.max_lines_per_source):
            record = parse_log_line(source.provider, line)
            if record is not None:
                if "record_kind" in record.raw:
                    registered = _registered_hook_source(record.provider)
                    if registered is None or _normalized_hook_record(record, registered) is None:
                        continue
                records.append(record)

        cached_records = tuple(records)
        self._log_records_cache[key] = CachedTranscriptRecords(
            mtime=stat.st_mtime,
            size=stat.st_size,
            records=cached_records,
            retained_bytes=_transcript_retained_bytes(cached_records),
        )
        self._bound_record_caches()
        return cached_records

    def _recent_transcript_files(
        self,
        root: Path,
        *,
        limit: int,
        provider: str,
    ) -> tuple[Path, ...]:
        key = (provider, str(root), limit)
        now = time.monotonic()
        cached = self._transcript_file_list_cache.get(key)
        if cached is not None and now < cached.expires_at and all(
            file_signature(path) == stamp
            for group in (cached.directories, cached.displaced)
            for path, stamp in group
        ):
            return cached.paths

        paths = tuple(recent_transcript_files(root, limit=limit, preferred=cached.paths if cached else ()))
        root_prefix = str(root)
        eligible_keys = {(provider, str(path)) for path in paths}
        for record_key in list(self._transcript_records_cache):
            cached_provider, cached_path = record_key
            if cached_provider != provider:
                continue
            try:
                Path(cached_path).relative_to(root_prefix)
            except ValueError:
                continue
            if record_key not in eligible_keys:
                del self._transcript_records_cache[record_key]
        previous = dict.fromkeys((*cached.paths, *(path for path, _ in cached.displaced))) if cached else {}
        departed = islice((path for path in previous if path not in paths), limit)
        self._transcript_file_list_cache[key] = CachedTranscriptFileList(
            # A membership change must not postpone the periodic full relist.
            expires_at=(cached.expires_at if cached is not None and now < cached.expires_at
                        else now + TRANSCRIPT_FILE_LIST_CACHE_SECONDS),
            paths=paths,
            directories=tuple((directory, file_signature(directory))
                              for directory in dict.fromkeys((root, *(path.parent for path in paths)))),
            displaced=tuple((path, file_signature(path)) for path in departed),
        )
        while (
            len(self._transcript_file_list_cache)
            > self.transcript_file_list_cache_max_entries
        ):
            oldest_key = next(iter(self._transcript_file_list_cache))
            del self._transcript_file_list_cache[oldest_key]
        return paths

    def _cached_transcript_records(
        self,
        provider: str,
        path: Path,
        parser: Callable[[Path], Iterable[HookEvent]],
    ) -> tuple[HookEvent, ...]:
        key = (provider, str(path))
        progress = self._transcript_replay_files.get(key)
        try:
            stat = path.stat()
        except OSError:
            if progress is not None:
                with self._transcript_progress_lock:
                    progress.stamp = None
                    progress.keys = ()
                    progress.incomplete = False
            return ()

        cached = self._transcript_records_cache.get(key)
        identity = (stat.st_dev, stat.st_ino)
        if (cached is not None and cached.identity == identity
                and cached.mtime_ns == stat.st_mtime_ns and cached.ctime_ns == stat.st_ctime_ns
                and cached.size == stat.st_size
                and (progress is None or (progress.stamp == transcript_stamp(stat) and not progress.incomplete))):
            return cached.records

        incremental = parser in {
            iter_claude_transcript_file, iter_codex_transcript_file,
            iter_pi_transcript_file,
        }
        tail = None
        legacy = parser is iter_pi_transcript_file
        if incremental:
            tail = cached.tail if cached is not None else None
            if tail is None:
                tail = TranscriptTail(256 * 1024 * 8 + 64 * 1024 if legacy else RECENT_LINES_MAX_BYTES)
            tail.update(path, previous_stamp=progress.stamp if progress else None,
                        previous_window=progress.window if progress else None,
                        header_bytes=256 * 1024 if legacy else 0)
        # Tool results have already determined the event's success/failure.
        # Status reduction needs their metadata, not their message bodies.
        if progress is not None and tail is not None:
            if not tail.stable:
                self._transcript_records_cache.pop(key, None)
                with self._transcript_progress_lock:
                    progress.stamp = None
                    progress.keys = ()
                    progress.incomplete = True
                return ()
            extended = self._extend_replay_tail(path, parser, tail, progress)
            records = self._read_replay_tail(path, parser, tail, progress) if extended is None else extended
        else:
            parsed = parser(path, tail=tail) if incremental else parser(path)
            records = tuple(_transcript_metadata(record) for record in parsed)
        if tail is not None:
            tail.release()
        previous_record_bytes = cached.record_bytes if cached is not None else None
        retained_bytes, record_bytes = _transcript_cached_bytes(records, previous_record_bytes or {})
        # An identity, a pair and a size for each record.
        retained_bytes += sys.getsizeof(record_bytes) + 128 * len(record_bytes)
        if tail is not None:
            retained_bytes += _transcript_object_bytes({**vars(tail), "rows": None}, {}) + sys.getsizeof(tail.rows)
            for position, row in tail.rows.items():
                if row.retained_bytes is None:
                    row.retained_bytes = (
                        sys.getsizeof(vars(row)) + _transcript_object_bytes(position, {})
                        + _transcript_object_bytes((row.decoded, row.context), {})
                        + _transcript_context_bytes(row.result)
                    )
                retained_bytes += row.retained_bytes
        self._transcript_records_cache[key] = CachedTranscriptRecords(
            mtime=stat.st_mtime,
            size=stat.st_size,
            records=records,
            retained_bytes=retained_bytes,
            tail=tail,
            identity=identity,
            mtime_ns=stat.st_mtime_ns,
            ctime_ns=stat.st_ctime_ns,
            record_bytes=record_bytes,
        )
        self._bound_record_caches()
        while len(self._transcript_records_cache) > self.transcript_records_cache_max_entries:
            oldest_key = next(iter(self._transcript_records_cache))
            del self._transcript_records_cache[oldest_key]
        return records

    def _transcript_first_seen(self, progress):
        now = _canonical_datetime(self._clock_sampler().wall_epoch)

        def first_seen(digest, matched):
            stamps = progress.first_seen
            if matched is None:
                matched = digest + bytes(8)
                if matched in stamps:
                    matched = digest + progress.next_occurrence.to_bytes(8, "big")
                    progress.next_occurrence += 1
            stamp = stamps.setdefault(matched, now)
            if len(stamps) > TRANSCRIPT_REPLAY_ROW_LIMIT:
                del stamps[next(iter(stamps))]
            return matched, stamp

        return first_seen

    def _extend_replay_tail(self, path, parser, tail, progress) -> tuple[HookEvent, ...] | None:
        """Take only the lines appended since the last read, or None when the
        whole tail has to be read."""
        if parser is iter_claude_transcript_file:
            step, identify = _claude_transcript_step(path, tail), _claude_transcript_row_identity
            context, max_lines = _transcript_mtime_fallback(path), CLAUDE_TRANSCRIPT_MAX_LINES
        elif parser is iter_codex_transcript_file:
            step, identify = _codex_transcript_step(path, tail), _codex_transcript_row_identity
            context, max_lines = (_transcript_mtime_fallback(path), None, None), CODEX_TRANSCRIPT_MAX_LINES
        else:
            return None
        if step is None or progress.incomplete or progress.rows.keys() != tail.rows.keys():
            return None
        tail.replay_rows = progress.rows
        tail.first_seen = self._transcript_first_seen(progress)
        try:
            extended = tail.extend(max_lines, identify, step, context)
        finally:
            tail.first_seen = None
        if not extended:
            tail.replay_rows = None
            return None
        for item, (key, _) in zip(tail.rows.values(), tail.replay_rows.values(), strict=True):
            if item.token is None:
                event = item.result[1]
                item.token = key + (_transcript_event_fingerprint(event) if event and item.has_id else b"") + bytes(4)
        records = [item.result[1] for item in tail.rows.values() if item.result[1] is not None]
        keys = [item.token for item in tail.rows.values() if item.result[1] is not None]
        if parser is iter_claude_transcript_file:
            cwd = next((item.result[2] for item in reversed(tail.rows.values()) if item.result[2]), None)
            heartbeat = _claude_file_heartbeat(path, records[-1] if records else None, cwd, tail.stamp[2] / 1e9)
            if heartbeat is not None:
                records.append(heartbeat)
                keys.append(hashlib.blake2b(tail.data, digest_size=16).digest() + bytes(4))
        self._note_replay_tail(path, tail, progress, keys)
        return tuple(records)

    def _read_replay_tail(self, path, parser, tail, progress) -> tuple[HookEvent, ...]:
        tail.replay_rows = progress.rows
        tail.first_seen = self._transcript_first_seen(progress)
        keys = []
        records = []
        previous = None
        ordinal = 0
        try:
            for record in parser(path, tail=tail):
                record = _transcript_metadata(record)
                if tail.current_row is None:
                    # A synthetic file heartbeat is tied to the captured
                    # content. A metadata-only touch must not start one.
                    if (progress.stamp is not None and tail.stamp[3] == progress.stamp[3]
                            and all(key in progress.keys for key in keys)):
                        continue
                    row = hashlib.blake2b(tail.data, digest_size=16).digest()
                else:
                    row, has_id = tail.current_row
                    if has_id:
                        row += _transcript_event_fingerprint(record)
                ordinal = ordinal + 1 if row == previous else 0
                previous = row
                keys.append(row + ordinal.to_bytes(4, "big"))
                records.append(record)
        finally:
            tail.first_seen = None
            tail.header_data = None
        self._note_replay_tail(path, tail, progress, keys)
        return tuple(records)

    def _note_replay_tail(self, path, tail, progress, keys) -> None:
        captured = tail.stamp
        changed = file_signature(path) != captured
        with self._transcript_progress_lock:
            progress.stamp = captured
            progress.keys = tuple(keys)
            progress.incomplete = changed
            progress.rows = tail.replay_rows
            progress.window = tail.window()
            tail.replay_rows = None

    def _bound_record_caches(self) -> None:
        retained = sum(entry.retained_bytes for cache in (self._log_records_cache, self._transcript_records_cache)
                       for entry in cache.values())
        while self._log_records_cache and retained > self.transcript_records_cache_max_bytes:
            retained -= self._log_records_cache.pop(next(iter(self._log_records_cache))).retained_bytes
        if retained > self.transcript_records_cache_max_bytes:
            # The discovery pass visits newest files first. Evicting in
            # that order made the busy files lose their append context.
            coldest = sorted(self._transcript_records_cache.items(), key=lambda pair: pair[1].mtime_ns)
            for key, entry in coldest:
                del self._transcript_records_cache[key]
                retained -= entry.retained_bytes
                if retained <= self.transcript_records_cache_max_bytes:
                    break

    def is_stale_status(self, status: AgentStatus, now: datetime) -> bool:
        if status.stale:  # facade rule: self-marked stays stale
            return True
        if status_is_unanswered_ask(status):
            return False
        age = bounded_age_seconds(now, status.updated_at)
        if status.mode == AgentMode.COMPLETED and self.completed_visible_seconds >= 0:
            return age > self.completed_visible_seconds
        if status.mode == AgentMode.IDLE_READY and self.idle_visible_seconds >= 0:
            return age > self.idle_visible_seconds
        return (
            age > self.stale_after_seconds
            or self.is_expired_tool_running(status, now)
        )

    def is_expired_tool_running(self, status: AgentStatus, now: datetime) -> bool:
        return (
            status.mode == AgentMode.TOOL_RUNNING
            and self.tool_running_timeout_seconds > 0
            and not is_recent(
                now,
                status.updated_at,
                self.tool_running_timeout_seconds,
            )
        )


def _durable_activity_edge(event: CanonicalOperatorEvent, state: CanonicalOperatorState) -> bool:
    if event.kind is TransitionKind.REQUEST_OPENED and type(event.subject_key) is RequestKey:
        key = event.subject_key.work_key
    elif type(event.subject_key) is WorkKey and (
        event.kind is TransitionKind.FAILED
        or (event.kind is TransitionKind.COMPLETED and event.began_at_epoch is not None)
    ):
        key = event.subject_key
    else:
        return False
    work = state.works_by_key.get(key)
    return (
        work is not None and work.parent_key is None and not work.cursor_worker
        and not (key.source_key.provider_id == "openclaw" and ":subagent:" in key.work_id.value)
    )


class LiveAgentMonitor(LiveSessionMemory):
    """Own the sole mutable canonical reducer state for live production flow."""

    def __init__(
        self,
        *,
        sources: Iterable[SourceSpec] = (),
        stale_after_seconds: float = 3600.0,
        tool_running_timeout_seconds: float = 0.0,
        completed_visible_seconds: float = COMPLETED_VISIBLE_SECONDS,
        idle_visible_seconds: float = IDLE_VISIBLE_SECONDS,
        post_tool_working_visible_seconds: float = POST_TOOL_WORKING_VISIBLE_SECONDS,
        latest_state_path: Path | None = None,
        restore_work_keys: tuple[WorkKey, ...] = (),
        clock_sampler: Callable[[], ClockSample] = _default_clock_sample,
        acknowledged_requests_supplier: Callable[[], frozenset[RequestKey]] | None = None,
        schedule_latest_state_flush: Callable[
            [float, Callable[[], None]], _CancellableFlush
        ]
        | None = None,
    ) -> None:
        self.sources = tuple(sources)
        self.stale_after_seconds = stale_after_seconds
        self.tool_running_timeout_seconds = tool_running_timeout_seconds
        self.completed_visible_seconds = completed_visible_seconds
        self.idle_visible_seconds = idle_visible_seconds
        self.post_tool_working_visible_seconds = post_tool_working_visible_seconds
        self.latest_state_path = latest_state_path
        self._completion_inbox = CompletionInbox(latest_state_path) if latest_state_path is not None else None
        self.restore_work_keys = restore_work_keys
        self._clock_sampler = clock_sampler
        self.lock = threading.RLock()
        self._hook_reads_lock = threading.RLock()
        self._permission_logs: dict[SourceKey, Path] = {}
        self._permission_tail: dict[SourceKey, str] = {}
        self._permission_gaps: set[SourceKey] = set()
        self._permission_calls: dict[tuple[WorkKey, str], dict[str | None, object]] = {}
        self._permission_admissions: dict[tuple[WorkKey, EventToken], _PermissionAdmission] = {}
        self.operator_state = empty_operator_state()
        self._canonical_projection = _CanonicalProjection()
        self._rosters: dict[bool, FamilyRoster] = {}
        self._roster_lock = threading.Lock()
        self._roster_checked_at: float | None = None
        #: Whether rows were shown since the last full rebuild.
        self.roster_unchecked = False
        #: Full rebuilds compared with the roster, those that differed, and in
        #: which fields: names and counts, no content.
        self.roster_checks: Counter[str] = Counter()
        self._pending_operator_events: tuple[CanonicalOperatorEvent, ...] = ()
        self._startup_events: dict[SemanticEventKey, CanonicalOperatorEvent] | None = None
        self._unusable_hooks: dict[str, int] = {}
        self._status_metadata_by_session: dict[str, StatusMetadata] = {}
        self._status_metadata_by_status: dict[str, StatusMetadata] = {}
        self._status_overlays_by_work_key: dict[WorkKey, CanonicalStatusOverlay] = {}
        #: Overlays for this second's captions. Unlike the ones above, never saved.
        self._caption_overlays: dict[WorkKey, CanonicalStatusOverlay] = {}
        self._compatibility_statuses_by_agent_id: dict[str, AgentStatus] = {}
        self._compatibility_status_authority_by_agent_id: dict[
            str, ObservationAuthority
        ] = {}
        self._compatibility_status_watermark_by_agent_id: dict[
            str, ProviderWatermark
        ] = {}
        self._pending_permissions_by_key: dict[str, set[str]] = {}
        self._tool_calls = ToolCalls()
        self.restore_health = RestoreHealth.NOT_ATTEMPTED
        self._latest_state_dirty = False
        # Set by a batch that moved a lifecycle or an ask; cleared by the
        # write that takes it.
        self._latest_state_transition = False
        self._latest_state_written_at = 0.0
        self._latest_state_digest: bytes | None = None
        self._latest_state_write_lock = threading.Lock()
        self._schedule_latest_state_flush = (
            schedule_latest_state_flush or _start_latest_state_flush_timer
        )
        self._latest_state_flush_timer: _CancellableFlush | None = None
        self._latest_state_flush_at: float | None = None
        self.acknowledged_requests_supplier = acknowledged_requests_supplier
        # A deferred write the daemon timer never reached is still owed at
        # exit -- the trailing snapshot is the one a crash-restore reads.
        # Weak so a torn-down monitor in a shared test process is freed.
        monitor_ref = weakref.ref(self)

        def _exit_flush() -> None:
            monitor = monitor_ref()
            if monitor is not None:
                monitor._flush_latest_state_at_exit()

        atexit.register(_exit_flush)
        self.load_latest_state()
        # Rows kept only for their links, each beside the row it was made from.
        self._lineage_copies: dict[int, tuple[AgentStatus, AgentStatus]] = {}
        self._external_statuses_by_source: dict[str, tuple[AgentStatus, ...]] = {}

    def transcript_requests(self) -> tuple[tuple[CanonicalRequestTruth, frozenset[str]], ...]:
        with self._hook_reads_lock, self.lock:
            workers = {work.key for work in self.operator_state.works if work.parent_key is not None}
            return tuple(
                (request, remaining) for request in self.operator_state.requests
                if request.phase in {
                    RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED, RequestPhase.STALE_HOLD,
                }
                and request.key.work_key.source_key.provider_id in {"claude", "codex"}
                and request.request_kind is RequestKind.PERMISSION
                and not request.quieted
                and (request.permission_transcript is not None or request.key.work_key not in workers)
                and (remaining := self._unsettled_transcript_calls(request)) is not None
            )

    def _unsettled_transcript_calls(self, request: CanonicalRequestTruth) -> frozenset[str] | None:
        from .hook_pending import is_provider_pending_name
        from .reconcile_cursors import hook_log_covered

        identity = request.key.request_id.value
        if identity.startswith(TOOL_CALL_REQUEST_PREFIX):
            return frozenset({identity.removeprefix(TOOL_CALL_REQUEST_PREFIX)})
        admission = self._permission_admissions.get((request.key.work_key, request.watermark.event_token))
        if admission is None or not admission.calls:
            return None
        source = request.key.work_key.source_key
        path = self._permission_logs.get(source)
        if path is None or source in self._permission_gaps:
            return None
        # Include in-flight drains and check the cursor after the spool.
        try:
            files = set(path.parent.iterdir())
            if any(is_provider_pending_name(file.name, source.provider_id)
                   or file.name == f"{source.provider_id}.overflow.jsonl" for file in files):
                return None
            if files != set(path.parent.iterdir()) or not hook_log_covered(self, source, path):
                return None
        except OSError:
            return None
        calls = self._permission_calls.get(admission.owner, {})
        if None in admission.calls or None in calls:
            return None
        return frozenset(call for call in admission.calls if calls.get(call) is not _SETTLED_CALL)

    def _note_permission_hook(self, record: NormalizedProviderRecord, *, historical: bool) -> str | None:
        hint, work_id = record.permission_transcript, record.provider_work_id
        if hint is None or work_id is None:
            return
        owner = WorkKey(record.source_key, work_id), hint.session_id
        event = record.event_name
        if event is ProviderEventName.NOTIFICATION:
            return
        if event in {ProviderEventName.SESSION_END, ProviderEventName.SUBAGENT_STOP}:
            if not hint.spooled:
                self._permission_calls.pop(owner, None)
            return
        calls = self._permission_calls.setdefault(owner, {})
        if len(calls) > MAX_CANONICAL_REQUESTS:
            calls.clear()
            calls[None] = (None, False)
        call = record.tool_result_id.value.removeprefix(TOOL_CALL_REQUEST_PREFIX) if record.tool_result_id else None
        if event is ProviderEventName.PRE_TOOL_USE:
            calls.setdefault(call, (hint.tool_digest, not historical))
            if hint.spooled:
                for admission in self._permission_admissions.values():
                    if admission.owner == owner and hint.tool_digest in {admission.tool, None}:
                        admission.calls.add(call)
        elif call is not None:
            if call not in calls or any(ask.owner == owner and call in ask.calls
                                        for ask in self._permission_admissions.values()):
                calls[call] = _SETTLED_CALL
            else:
                del calls[call]
        elif (
            event is ProviderEventName.PERMISSION_REQUEST
            and record.provider_request_id and record.provider_request_id.value.startswith("derived:")
        ):
            candidates = {call for call, evidence in calls.items()
                          if evidence is not _SETTLED_CALL and evidence[0] in {hint.tool_digest, None}}
            self._permission_admissions.setdefault((owner[0], record.event_token),
                                                   _PermissionAdmission(owner, hint.tool_digest, candidates))
            prior = self.operator_state.requests_by_key.get(RequestKey(owner[0], record.provider_request_id))
            if prior and prior.quieted and prior.permission_transcript and not historical and hint.prompts:
                admission = self._permission_admissions.get((owner[0], prior.watermark.event_token))
                if admission is not None and hint.prompts[0] in prior.permission_transcript.prompts:
                    # Scope a repeated delivery to a new call without changing the request ID.
                    call = next((call for call in calls if call is not None and call not in admission.calls
                                 and calls[call] == (hint.tool_digest, True)), None)
                    if call is not None:
                        return PermissionTranscript.digest(hint.prompts[0], call)
        return None

    def _note_tool_call(self, batch: ProviderFactBatch, event: ProviderEventName, call: str | None, at: float) -> None:
        for fact in batch.work_facts:
            self._tool_calls.note(_canonical_agent_id(fact), event, call, at)

    def replay_startup_records(self, records: Iterable[HookEvent]) -> None:
        """Reduce the retained suffix before opening ingress and save it once."""
        with self.lock:
            events = {event.key: event for event in self._pending_operator_events}
            self._startup_events = events
            try:
                for record in records:
                    self.ingest_record(record)
            finally:
                self._startup_events = None
                self._pending_operator_events = tuple(
                    events[key] for key in sorted(events)[:MAX_PENDING_OPERATOR_EVENTS]
                )
        if self._latest_state_dirty:
            self.write_latest_state()

    def ingest_record(self, record: HookEvent | _TranscriptSettlement) -> None:
        clock = self._clock_sampler()
        if type(record) is _TranscriptSettlement:
            with self._hook_reads_lock:
                if any(request.key == record.key and request.watermark == record.admission and remaining == record.remaining
                       for request, remaining in self.transcript_requests()):
                    admission = self._permission_admissions.get((record.key.work_key, record.admission.event_token))
                    if admission is not None:
                        calls = self._permission_calls[admission.owner]
                        calls.update(dict.fromkeys(record.remaining, _SETTLED_CALL))
                        admission.calls.update(calls)
                    if record.key.request_id.value.startswith(TOOL_CALL_REQUEST_PREFIX):
                        self.ingest_batch(record.batch(clock.wall_epoch), clock=clock)
                    else:
                        with self.lock:
                            self._save_permission_presentation(tuple(
                                replace(request, quieted=True)
                                if request.key == record.key and request.watermark == record.admission
                                and request.phase is not RequestPhase.RESOLVED else request
                                for request in self.operator_state.requests
                            ))
                        self.maybe_write_latest_state()
            return
        batch = _batch_for_hook_record(record, clock=clock)
        # A fresh process can reread thousands of rows that latest.json already
        # reduced. Filter them before the reducer rebuilds and hashes full state.
        with self.lock:
            normalized = record.raw.get("record_kind") == "normalized"
            if normalized and batch is not None:
                self._note_tool_call(batch, ProviderEventName(record.raw["event_name"]),
                                     record.raw.get("tool_result_id"), record.raw["occurred_at_epoch"])
            startup_replay = self._startup_events is not None and normalized
            transcript = record.raw.get("transcript_path")
            if isinstance(transcript, str) and Path(transcript).is_absolute() and record.session_id:
                paths = getattr(self, "lineage_paths_by_session", {})
                paths[f"{record.provider}:session:{record.session_id}"] = transcript
                while len(paths) > 512:
                    paths.pop(next(iter(paths)))
                self.lineage_paths_by_session = paths
            metadata = metadata_for_record(
                record,
                self._status_metadata_by_session,
                self._status_metadata_by_status,
            )
            ignored = mode_for_event(record) is not None and should_ignore_record(record, metadata)
            status = None if ignored else status_from_event(record, metadata)
            keep_status = False
            if status is not None:
                track_pending_permissions(record, self._pending_permissions_by_key)
                previous = self._compatibility_statuses_by_agent_id.get(status.agent_id)
                keep_status = not should_ignore_status_transition(
                    previous,
                    status,
                    self._pending_permissions_by_key.get(status.agent_id, set()),
                    requests_input=notification_requests_input(record),
                    maintenance=is_compaction_record(record),
                )
                transcript_source = record.raw.get("source") in {
                    CODEX_TRANSCRIPT_PROVIDER,
                    CLAUDE_TRANSCRIPT_PROVIDER,
                }
                previous_authority = (
                    self._compatibility_status_authority_by_agent_id.get(status.agent_id)
                )
                previous_watermark = self._compatibility_status_watermark_by_agent_id.get(
                    status.agent_id
                )
                if (
                    transcript_source
                    and previous is not None
                    and batch is not None
                    and previous_authority is not None
                    and (
                        status.event_name in {"Stop", "StopFailure", "SessionEnd"}
                    )
                    and (
                        previous_authority > batch.observation_authority
                        or (
                            previous_authority == batch.observation_authority
                            and previous_watermark is not None
                            and compare_watermarks(batch.watermark, previous_watermark)
                            is not WatermarkOrder.NEWER
                        )
                    )
                ):
                    keep_status = False
                if keep_status:
                    self._compatibility_statuses_by_agent_id[status.agent_id] = status
                    if batch is not None:
                        self._compatibility_status_authority_by_agent_id[status.agent_id] = (
                            batch.observation_authority
                        )
                        self._compatibility_status_watermark_by_agent_id[status.agent_id] = (
                            batch.watermark
                        )
                if batch is not None and keep_status:
                    for fact in batch.work_facts:
                        # The overlay must describe the work it lands on.
                        # A Devin run_subagent/sidekick record carries a
                        # worker fact while its compat status is the
                        # parent's (the raw payload names no agent), so a
                        # mismatched key would paint the parent's mode
                        # over the worker's own truth.
                        fact_agent_id = _canonical_agent_id(fact, infer_openclaw_worker=False)
                        if status.agent_id != fact_agent_id:
                            continue
                        self._status_overlays_by_work_key[fact.key] = CanonicalStatusOverlay(
                            watermark=fact.watermark,
                            status=status,
                            preserve_display_name=transcript_source,
                            preserve_details=True,
                        )
                    if not batch.work_facts and is_compaction_record(record):
                        _restate_overlay(self._status_overlays_by_work_key, status)
            elif record.event_name in {"Stop", "SessionEnd", "UserPromptSubmit"}:
                self._pending_permissions_by_key.pop(record.status_key, None)
            self.revision += 1
        if batch is not None and not ignored:
            self.ingest_batch(batch, clock=clock, _startup_replay=startup_replay)

    def ingest_batch(
        self,
        batch: ProviderFactBatch,
        *,
        clock: ClockSample | None = None,
        _replay: object = None,
        _startup_replay: bool = False,
    ) -> None:
        sampled_clock = self._clock_sampler() if clock is None else clock
        with self.lock:
            acknowledged = self._acknowledged_request_keys()
            reduced = reduce_operator_state(
                self.operator_state,
                batch,
                clock=sampled_clock,
                acknowledged_requests=acknowledged,
                _replay=_replay,
                _startup_replay=_startup_replay,
            )
            self.operator_state = reduced.state
            self._acknowledged_applied = acknowledged
            startup_events = self._startup_events
            if self._completion_inbox is not None:
                activity = tuple(
                    event for event in reduced.events
                    if _durable_activity_edge(event, reduced.state)
                )
                try:
                    self._completion_inbox.remember(activity, flush=startup_events is None)
                except (OSError, ValueError):
                    # The event stays queued in memory. A later snapshot
                    # can consume it once the private store is writable.
                    pass
            if startup_events is None:
                events = {
                    event.key: event
                    for event in (*self._pending_operator_events, *reduced.events)
                }
                self._pending_operator_events = tuple(
                    event for _key, event in sorted(events.items())
                )[:MAX_PENDING_OPERATOR_EVENTS]
            else:
                startup_events.update((event.key, event) for event in reduced.events)
            # Only a work that left, or one this batch named and the reducer
            # refused, can leave an overlay behind.
            for key in (*reduced.changed_works, *(fact.key for fact in batch.work_facts)):
                if key not in reduced.state.works_by_key:
                    self._status_overlays_by_work_key.pop(key, None)
            self._latest_state_dirty = True
            if reduced.events:
                # A session started or ended, an ask opened or resolved:
                # the restore snapshot takes it now, not at the interval.
                self._latest_state_transition = True
            self.revision += 1
        if startup_events is None:
            self.maybe_write_latest_state()

    def _save_permission_presentation(self, requests: tuple[CanonicalRequestTruth, ...]) -> None:
        state = self.operator_state
        if requests != state.requests:
            self.operator_state = replace(state, requests=requests, generation=state.generation + 1)
            self._latest_state_dirty = self._latest_state_transition = True
            self.revision += 1

    def reconcile_refresh_hint(
        self,
        hint: object,
        *,
        log_path: Path,
    ) -> None:
        """Reconcile a hint only by rereading the registered normalized log."""
        from .ipc import ProviderRefreshHint

        if type(hint) is not ProviderRefreshHint:
            return
        source = self._hint_source(hint)
        if source is None:
            return
        # Only newly appended bytes (see reconcile_cursors).
        from .reconcile_cursors import hook_log_cursor, take_new_lines

        with self._hook_reads_lock:
            path = Path(log_path)
            key = hint.source_key
            self._permission_logs[key] = path
            before = hook_log_cursor(self, key)
            lines = take_new_lines(self, key, path, max_bytes=LATEST_STATE_MAX_BYTES)
            if lines is not None:
                overlap = 0
                after = hook_log_cursor(self, key)
                if before and after and (before[:2] != after[:2] or before[2] > after[2]):
                    anchor = self._permission_tail.get(key)
                    if anchor in lines:
                        overlap = lines.index(anchor) + 1
                    else:
                        self._permission_gaps.add(key)
                self._ingest_hint_lines(hint, source, lines, permission_overlap=overlap)
                self._caption_row(hint._caption)

    def reconcile_appended_line(
        self,
        hint: object,
        appended: object,
        *,
        log_path: Path,
    ) -> None:
        """Take the line this process just appended for ``hint`` without
        reopening the log, when the read cursor stands exactly where the
        line began; otherwise reread the log as ``reconcile_refresh_hint``
        does. Either way the lines go through the same parse, ordering and
        watermark rules."""
        from .ipc import ProviderRefreshHint
        from .reconcile_cursors import take_new_lines, take_own_append

        if type(hint) is not ProviderRefreshHint:
            return
        at = getattr(appended, "at", None)
        line = getattr(appended, "line", None)
        source = self._hint_source(hint)
        if source is None:
            return
        with self._hook_reads_lock:
            if (
                type(at) is tuple
                and len(at) == 4
                and type(line) is str
                and line.endswith("\n")
            ):
                if take_own_append(self, hint.source_key, at):
                    lines = line.splitlines()
                else:
                    lines = take_new_lines(
                        self, hint.source_key, log_path, max_bytes=LATEST_STATE_MAX_BYTES,
                        through=(at[0], at[1], at[3]),
                    )
                    if lines is None:
                        # The append was synced, even if another writer rotated
                        # its inode between persistence and publication.
                        lines = line.splitlines()
                self._ingest_hint_lines(hint, source, lines)
                self._caption_row(hint._caption)
                return
            self.reconcile_refresh_hint(hint, log_path=log_path)

    def _caption_row(self, caption) -> None:
        if caption is None:
            return
        with self.lock:
            works = self.operator_state.works_by_key
            work = works.get(caption.key)
            if work is None:
                return
            captions = current_captions(self._caption_overlays, works)
            captions.pop(caption.key, None)
            plain = agent_status_from_canonical_work(work, overlay=self._status_overlays_by_work_key.get(caption.key))
            status = captioned_status(caption, work, plain)
            if status is not None:
                captions[caption.key] = CanonicalStatusOverlay(work.watermark, status, preserve_details=True)
            self._caption_overlays = captions
            self.revision += 1

    def _hint_source(self, hint):
        return next(
            (
                registered
                for registered in negotiated_provider_sources()
                if registered.source_key == hint.source_key
                and registered.observation_invocation_allowed
            ),
            None,
        )

    def _ingest_hint_lines(self, hint, source, lines, *, permission_overlap=0) -> None:
        clock = self._clock_sampler()
        batches: list[ProviderFactBatch] = []
        lineage = []
        with self.lock:
            retained_watermark = dict(self.operator_state.source_watermarks).get(hint.source_key)
        if lines:
            self._permission_tail[hint.source_key] = lines[-1]
        for index, line in enumerate(lines):
            normalized = None
            try:
                payload = _decode_strict_json_document(line)
            except (RecursionError, TypeError, UnicodeError, ValueError):
                payload = None
            if payload is not None:
                normalized = normalized_provider_record_from_payload(payload)
                if (
                    normalized is None
                    and type(payload) is dict
                    and "record_kind" in payload
                ):
                    continue
            if normalized is not None:
                if normalized.source_key != hint.source_key:
                    continue
            else:
                try:
                    legacy = parse_log_line(hint.source_key.provider_id, line)
                except (RecursionError, TypeError, UnicodeError, ValueError):
                    legacy = None
                if legacy is None:
                    continue
                normalized = minimize_hook_event(
                    legacy,
                    source_key=source.source_key,
                    contract=source.contract,
                    observation_authority=source.registration.observation_authority,
                )
            batch = provider_facts_for_record(
                normalized,
                contract=source.contract,
                observation_authority=source.registration.observation_authority,
                observed_at_epoch=clock.wall_epoch,
            )
            if batch.unusable_hook:
                provider = batch.source_key.provider_id
                with self.lock:
                    self._unusable_hooks[provider] = min(self._unusable_hooks.get(provider, 0) + 1, 2**31 - 1)
                continue
            if type(normalized) is NormalizedProviderRecord:
                call = normalized.tool_result_id
                with self.lock:
                    self._note_tool_call(batch, normalized.event_name, call.value if call else None,
                                         normalized.occurred_at_epoch)
                if index >= permission_overlap and normalized.permission_transcript is not None:
                    historical = retained_watermark is not None and compare_watermarks(
                        batch.watermark, retained_watermark,
                    ) is not WatermarkOrder.NEWER
                    token = self._note_permission_hook(normalized, historical=historical)
                    if token is not None:
                        batch = replace(batch, request_facts=tuple(
                            replace(fact, permission_transcript=replace(fact.permission_transcript, prompts=(token,)))
                            for fact in batch.request_facts
                        ))
                lineage.extend(normalized.parent_links)
            batches.append(batch)
        if lineage:
            from .lineage_adapters import hook_lineage_statuses
            source_id = f"hook-lineage-{hint.source_key.provider_id}"
            with self.lock:
                previous = self._external_statuses_by_source.get(source_id, ())
                self.replace_external_statuses(source_id, hook_lineage_statuses(lineage, previous, now=clock.wall_epoch))
        equal_watermark_confirmed = False
        for batch in sorted(batches, key=_batch_sort_key):
            from .ipc import _claim_admission
            replay = _claim_admission(hint._replay, batch.watermark)
            if retained_watermark is not None:
                order = compare_watermarks(batch.watermark, retained_watermark)
                if order is WatermarkOrder.OLDER and replay is None and not any(
                    stop_completes_recent_teardown(fact, self.operator_state.works_by_key.get(fact.key))
                    for fact in batch.work_facts
                ):
                    continue
                if order is WatermarkOrder.EQUAL:
                    if equal_watermark_confirmed:
                        continue
                    equal_watermark_confirmed = True
            self.ingest_batch(batch, clock=clock, _replay=replay)
            if (
                retained_watermark is None
                or compare_watermarks(batch.watermark, retained_watermark)
                is WatermarkOrder.NEWER
            ):
                retained_watermark = batch.watermark
                equal_watermark_confirmed = True
        if self._permission_admissions:
            with self.lock:
                current = {(request.key.work_key, request.watermark.event_token) for request in self.operator_state.requests
                           if request.phase is not RequestPhase.RESOLVED}
            self._permission_admissions = {token: ask for token, ask in self._permission_admissions.items()
                                           if token in current}

    def _reapply_acknowledgements_locked(self) -> None:
        """Fold the current acknowledgement set into stored state.

        ``ingest_batch`` already re-derives every live request's phase, but
        only when a batch arrives; a triage tap between batches would
        otherwise leave the reduced truth a batch behind the file.
        """
        keys = self._acknowledged_request_keys()
        if keys == getattr(self, "_acknowledged_applied", None):
            return
        updated = apply_acknowledgements(self.operator_state, keys)
        self._acknowledged_applied = keys
        if updated is self.operator_state:
            return
        self.operator_state = updated
        self._latest_state_dirty = True
        self.revision += 1

    def _quiet_resumed_codex_locked(self, statuses: tuple[AgentStatus, ...]) -> None:
        """Codex exec hooks and transcript calls can use unrelated IDs."""
        from .answer_decisions import parked_decision_for_request

        running = {
            row.agent_id: row.updated_at.timestamp() for row in statuses
            if row.provider == "codex" and row.t3_thread_id and row.t3_running_unattended
            and not row.stale and row.mode is AgentMode.WORKING
        }
        if not running:
            return
        state = self.operator_state
        quiet = set()
        for request in state.requests:
            key = request.key
            if (request.quieted or request.request_kind is not RequestKind.PERMISSION
                    or request.phase not in {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED}
                    or not key.request_id.value.startswith("derived:")
                    or key.work_key.source_key.provider_id != "codex"):
                continue
            work = state.works_by_key.get(key.work_key)
            if (work is None or work.lifecycle is not WorkLifecycle.ACTIVE or work.timing_uncertain
                    or work.source_freshness is not SourceFreshness.FRESH or work.parent_key is not None):
                continue
            # Both sources must have advanced since this prompt. A permission
            # still held for a click takes precedence over parallel work.
            after = request.observed_at_epoch
            if (work.watermark.occurred_at_epoch > after
                    and running.get(_canonical_agent_id(work), 0) > after
                    and parked_decision_for_request(request) is None):
                quiet.add(key)
        if quiet:
            self._save_permission_presentation(tuple(
                replace(request, quieted=True) if request.key in quiet else request for request in state.requests
            ))

    def follow_t3_asks(self, read_pending: Callable[[], frozenset[str] | None]) -> bool:
        """Alert for a settled ask only while T3 has an approval pending for its session.

        ``read_pending`` names those sessions, or is None when T3 cannot be
        read, which changes nothing. It is called only when a settled ask is
        open. True asks the caller to look again soon."""
        with self.lock:
            if not self._settled_asks_locked():
                return False
        pending = read_pending()
        now = self._clock_sampler().wall_epoch
        with self.lock:
            settled = self._settled_asks_locked()
            quiet: dict[RequestKey, bool] = {}
            for session, requests in settled.items() if pending is not None else ():
                # T3 names no call the hook knows. Keep the ask already alerting,
                # else take the newest, so one pending approval is one alert.
                asked = max(requests, key=lambda request: (not request.quieted, request.watermark.occurred_at_epoch))
                quiet.update((request.key, not (session in pending and request is asked)) for request in requests)
            self._save_permission_presentation(tuple(
                replace(request, quieted=quiet[request.key]) if request.key in quiet else request
                for request in self.operator_state.requests
            ))
            return any(now - request.watermark.occurred_at_epoch < T3_ASK_WATCH_SECONDS
                       for requests in settled.values() for request in requests)

    def _settled_asks_locked(self) -> dict[str, list[CanonicalRequestTruth]]:
        """Open asks their host was expected to settle, by the session T3 would name."""
        state = self.operator_state
        settled: dict[str, list[CanonicalRequestTruth]] = {}
        for request in state.requests:
            if request.host_settles and request.phase in {
                RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED,
            }:
                work = state.works_by_key.get(request.key.work_key)
                owner = request.key.work_key if work is None or work.parent_key is None else work.parent_key
                settled.setdefault(owner.work_id.value, []).append(request)
        return settled

    def replace_external_statuses(
        self,
        source_id: str,
        statuses,
    ) -> None:
        """Atomically replace one integration's bounded supplemental projection."""
        if (
            type(source_id) is not str
            or _EXTERNAL_SOURCE_ID.fullmatch(source_id) is None
        ):
            raise ValueError("invalid external status source")
        try:
            normalized = tuple(
                islice(iter(statuses), MAX_EXTERNAL_STATUSES_PER_SOURCE + 1)
            )
        except TypeError as exc:
            raise ValueError("invalid external status projection") from exc
        if (
            len(normalized) > MAX_EXTERNAL_STATUSES_PER_SOURCE
            or not all(type(status) is AgentStatus for status in normalized)
            or len({status.agent_id for status in normalized}) != len(normalized)
        ):
            raise ValueError("invalid external status projection")
        with self.lock:
            if source_id not in self._external_statuses_by_source and (
                len(self._external_statuses_by_source) >= MAX_EXTERNAL_STATUS_SOURCES
            ):
                raise ValueError("too many external status sources")
            previous = self._external_statuses_by_source.get(source_id, ())
            if source_id == "t3code" and not normalized:
                normalized = tuple(replace(status, event_name="LineageObserved", stale=True)
                                   for status in previous if status.t3_thread_id)
            # The roster knows a changed row by its identity.
            known = {status.agent_id: status for status in previous}
            normalized = tuple(kept if (kept := known.get(status.agent_id)) == status else status
                               for status in normalized)
            previous_count = len(previous)
            current_total = sum(
                len(rows) for rows in self._external_statuses_by_source.values()
            )
            if (
                current_total - previous_count + len(normalized)
                > MAX_EXTERNAL_STATUSES_TOTAL
            ):
                raise ValueError("too many external statuses")
            if normalized:
                self._external_statuses_by_source[source_id] = normalized
                if source_id == "t3code":
                    self._quiet_resumed_codex_locked(normalized)
            else:
                self._external_statuses_by_source.pop(source_id, None)
            if normalized != previous:
                self.revision += 1

    def cached_open_status(self, agent_id: str) -> AgentStatus | None:
        """A known T3 binding can open its app after the host stops."""
        with self.lock:
            return next((status for status in self._external_statuses_by_source.get("t3code", ())
                         if status.agent_id == agent_id and status.t3_thread_id), None)

    def t3_statuses(self) -> dict[str, AgentStatus]:
        """T3's last reading of its own threads, by agent id."""
        with self.lock:
            return {status.agent_id: status for status in self._external_statuses_by_source.get("t3code", ())}

    def _external_statuses_locked(self) -> tuple[AgentStatus, ...]:
        return tuple(
            status
            for source_id in sorted(self._external_statuses_by_source)
            for status in self._external_statuses_by_source[source_id]
        )

    def _supplemental_statuses_locked(self, state) -> tuple[AgentStatus, ...]:
        """Retain stale integration rows only when no fresher authority owns the ID."""
        compatibility = tuple(self._compatibility_statuses_by_agent_id.values())
        external = self._external_statuses_locked()
        if not any(status.stale for status in external):
            return (*compatibility, *external)
        protected_agent_ids = {status.agent_id for status in compatibility}
        protected_agent_ids.update(
            status.agent_id for status in external if not status.stale
        )
        protected_agent_ids.update(_canonical_agent_id(work) for work in state.works)
        copies, self._lineage_copies = self._lineage_copies, {}

        def lineage_only(status: AgentStatus) -> AgentStatus:
            kept = copies.get(id(status))
            if kept is None or kept[0] is not status:
                kept = status, replace(status, event_name="LineageObserved")
            self._lineage_copies[id(status)] = kept
            return kept[1]

        return (
            *compatibility,
            *(
                lineage_only(status)
                if status.stale and status.t3_thread_id and status.agent_id in protected_agent_ids else status
                for status in external
                if status.parent_links or status.t3_thread_id or not (status.stale and status.agent_id in protected_agent_ids)
            ),
        )

    def _expire_restored_asks_locked(self, now: datetime) -> None:
        previous = self.operator_state
        state = expire_restored_asks(previous, now_epoch=now.timestamp())
        if state is not previous:
            self.operator_state = state
            self._latest_state_dirty = True
            self.revision += 1

    def _row_overlays_locked(self, state: CanonicalOperatorState) -> dict[WorkKey, CanonicalStatusOverlay]:
        """What each row wears besides its work: the saved overlays, and over them this second's captions."""
        return {**self._status_overlays_by_work_key, **current_captions(self._caption_overlays, state.works_by_key)}

    def _family_roster(self, retain_liveness_candidates: bool) -> FamilyRoster:
        roster = self._rosters.get(retain_liveness_candidates)
        if roster is not None:
            return roster
        horizon = max(PRESENCE_HORIZON_SECONDS, float(self.stale_after_seconds or 0.0))
        windows = {
            "stale_after_seconds": self.stale_after_seconds,
            "tool_running_timeout_seconds": self.tool_running_timeout_seconds,
            "completed_visible_seconds": self.completed_visible_seconds,
            "idle_visible_seconds": self.idle_visible_seconds,
            "post_tool_working_visible_seconds": self.post_tool_working_visible_seconds,
        }

        def compute(projected, supplemental, inputs, *, session_is_live, name_rows):
            return _roster_rows(
                projected, supplemental, requests_by_key=inputs.requests, dismissed_asks=inputs.dismissed,
                collected_at=inputs.now, session_is_live=session_is_live, name_rows=name_rows,
                retain_liveness_candidates=retain_liveness_candidates, **windows,
            )

        roster = self._rosters[retain_liveness_candidates] = FamilyRoster(
            select=lambda *family: _CanonicalProjection().select(*family, horizon),
            project=self._canonical_projection.project,
            compute=compute,
            windows=(horizon, WORKING_SILENCE_SECONDS, *ACTIVE_SILENCE_SECONDS_BY_PROVIDER.values(), *windows.values()),
            session_is_live=lambda status: self.session_is_live(status),
        )
        return roster

    def _roster_check_due(self, monotonic: float) -> bool:
        last = self._roster_checked_at
        return last is None or not 0 <= monotonic - last < ROSTER_CHECK_SECONDS

    def _roster_snapshot(
        self, state: CanonicalOperatorState, overlays: Mapping, supplemental: tuple[AgentStatus, ...],
        now: datetime, *, events: tuple[CanonicalOperatorEvent, ...] = (), health: RestoreHealth,
        retain_liveness_candidates: bool = False, check: bool = False,
    ) -> MonitorSnapshot:
        """Recompute the families something touched. ``check`` also rebuilds
        every row the long way, counts what differs, and uses the rebuild."""
        dismissed = self._dismissed_ask_keys()
        held = apply_ask_dismissals(state, dismissed)
        with self._roster_lock:
            roster = self._family_roster(retain_liveness_candidates)
            inputs = RosterInputs(held.works_by_key, held.requests_by_key, overlays, supplemental, dismissed, now)
            rows = roster.rows(inputs)
            if check:
                reference = self._full_rows(inputs, held, retain_liveness_candidates)
                differences = roster_differences(reference, rows)
                self.roster_checks.update(differences)
                self.roster_checks["checks"] += 1
                self.roster_checks["checks_that_differed"] += bool(differences)
                for other in self._rosters.values():
                    other.clear()
                roster.clear(adopt=reference)
                rows = reference
                if not retain_liveness_candidates:
                    self._roster_checked_at = self._clock_sampler().monotonic_seconds
            if not retain_liveness_candidates:
                self.roster_unchecked = not check
            return _snapshot_from_rows(
                rows, held, events=events, sources=self.sources, collected_at=now, restore_health=health,
                demote=roster.demoted,
            )

    def roster_check_counts(self) -> dict[str, object]:
        """For ``jrbar doctor``: field names and counts, never a row's content."""
        with self._roster_lock:
            counts = dict(self.roster_checks)
        return {"checks": counts.pop("checks", 0), "differed": counts.pop("checks_that_differed", 0),
                "fields": counts}

    def _full_rows(self, inputs: RosterInputs, state: CanonicalOperatorState,
                   retain_liveness_candidates: bool) -> tuple[AgentStatus, ...]:
        """The reference: every row from every session."""
        horizon = max(PRESENCE_HORIZON_SECONDS, float(self.stale_after_seconds or 0.0))
        works, supplemental = _CanonicalProjection().select(state, inputs.overlays, inputs.supplemental, inputs.now, horizon)
        return _roster_rows(
            self._canonical_projection.project(works, inputs.overlays, inputs.requests), supplemental,
            requests_by_key=inputs.requests, dismissed_asks=inputs.dismissed, collected_at=inputs.now,
            stale_after_seconds=self.stale_after_seconds,
            tool_running_timeout_seconds=self.tool_running_timeout_seconds,
            completed_visible_seconds=self.completed_visible_seconds,
            idle_visible_seconds=self.idle_visible_seconds,
            post_tool_working_visible_seconds=self.post_tool_working_visible_seconds,
            session_is_live=self.session_is_live,
            retain_liveness_candidates=retain_liveness_candidates,
        )

    def snapshot(self, *, check: bool | None = None) -> MonitorSnapshot:
        clock = self._clock_sampler()
        now = _canonical_datetime(clock.wall_epoch)
        with self.lock:
            self._expire_restored_asks_locked(now)
            self._reapply_acknowledgements_locked()
            state = self.operator_state
            events = self._pending_operator_events
            self._pending_operator_events = ()
            inbox = self._completion_inbox
            ready = ()
            recovered_attention = []
            if inbox is not None:
                events = tuple(event for event in events if not _durable_activity_edge(event, state))
                ready = inbox.ready(now.timestamp())
                live_events = []
                for event in ready:
                    # Older inboxes could queue a Cursor SubagentStop before
                    # the canonical work recorded that it belonged to a worker.
                    if hook_watermark_is_cursor_worker_stop(event.key.provider_watermark):
                        continue
                    # A recovered attention receipt can still reach History.
                    # Restoring it does not create a fresh transition.
                    if event.kind is not TransitionKind.COMPLETED and event.source_freshness is SourceFreshness.RESTORED:
                        recovered_attention.append(event)
                    else:
                        live_events.append(event)
                events += tuple(live_events)
            unusable_hooks = tuple(sorted(self._unusable_hooks.items()))
            quiet_after = self._tool_calls.thresholds()
            health = self.restore_health
            overlays = self._row_overlays_locked(state)
            supplemental = self._supplemental_statuses_locked(state)
        snapshot = self._roster_snapshot(
            state, overlays, supplemental, now, events=events, health=health,
            check=self._roster_check_due(clock.monotonic_seconds) if check is None else check,
        )
        import logging

        resolution = snapshot.agent_group_resolution
        failures = set(resolution.rejected)
        previous = getattr(self, "_lineage_failures", set())
        for _child, harness, reason in sorted(failures - previous):
            logging.getLogger(__name__).info("unlinked worker: harness=%s reason=%s", harness, reason)
        self._lineage_failures = failures

        def consume() -> bool:
            assert inbox is not None
            with self.lock:
                try:
                    inbox.consume(ready, now_epoch=now.timestamp())
                except (OSError, ValueError):
                    return False
            return True

        return replace(
            snapshot, unusable_hooks=unusable_hooks, quiet_after=quiet_after, consume_activity_events=consume if ready else None,
            recovered_attention_events=tuple(recovered_attention),
        )

    def load_latest_state(self) -> None:
        if self.latest_state_path is None:
            return
        try:
            raw = read_private_text(
                self.latest_state_path,
                max_bytes=LATEST_STATE_MAX_BYTES,
            )
            document = _decode_strict_json_document(raw)
            state, health = _operator_state_from_document(
                document,
                restore_work_keys=self.restore_work_keys,
                restore_clock=self._clock_sampler(),
            )
        except FileNotFoundError:
            self.restore_health = RestoreHealth.MISSING
            return
        except _UnsupportedLatestState:
            self.restore_health = RestoreHealth.UNSUPPORTED
            return
        except OSError:
            self.restore_health = RestoreHealth.UNAVAILABLE
            return
        except (RecursionError, TypeError, UnicodeError, ValueError):
            self.restore_health = RestoreHealth.CORRUPT
            return
        state = _drop_verify_sandbox_works(
            state,
            state_dir=self.latest_state_path.parent,
        )
        self.operator_state = state
        self.revision += 1
        self._status_overlays_by_work_key = {
            key: overlay for key, overlay in _presentation_overlays_from_document(document).items()
            if key in state.works_by_key
        } if type(document) is dict and document.get("version") in {2, 3} else {}
        if (
            type(document) is dict
            and "statuses" in document
            and not state.works
        ):
            statuses = tuple(
                status
                for row in document.get("statuses", ())
                if (status := agent_status_from_dict(row)) is not None
                and not is_retired_provider(status.provider)
            )
            self._compatibility_statuses_by_agent_id = {
                status.agent_id: status for status in statuses
            }
        else:
            self._compatibility_statuses_by_agent_id = {}
        self._pending_permissions_by_key = {}
        self.restore_health = health
        self._pending_operator_events = ()

    def current_statuses_by_key(self) -> dict[str, AgentStatus]:
        return self._current_statuses_by_key()

    def liveness_statuses_by_key(self) -> dict[str, AgentStatus]:
        """Internal sweep candidates, including quiet work awaiting process proof."""
        return self._current_statuses_by_key(retain_liveness_candidates=True)

    def _current_statuses_by_key(
        self, *, retain_liveness_candidates: bool = False
    ) -> dict[str, AgentStatus]:
        now = _canonical_datetime(self._clock_sampler().wall_epoch)
        with self.lock:
            self._expire_restored_asks_locked(now)
            self._reapply_acknowledgements_locked()
            state = self.operator_state
            health = self.restore_health
            overlays = self._row_overlays_locked(state)
            supplemental = self._supplemental_statuses_locked(state)
        snapshot = self._roster_snapshot(
            state, overlays, supplemental, now, health=health,
            retain_liveness_candidates=retain_liveness_candidates,
        )
        return {
            status.agent_id: status
            for status in (*snapshot.statuses, *snapshot.stale_statuses)
        }

    def write_latest_state(self) -> None:
        """Unconditionally flush one exact metadata-only v2 snapshot."""
        self._write_latest_state(force=True)

    def maybe_write_latest_state(self) -> None:
        """Debounce private persistence without holding the reducer lock."""
        self._write_latest_state(force=False)

    def _flush_deferred_latest_state(self) -> None:
        """The trailing write a change deferred by the interval armed."""
        self._write_latest_state(force=False, trailing=True)

    def _flush_latest_state_at_exit(self) -> None:
        """Interpreter exit: the daemon flush timer dies unheard, so a
        change still owed -- or already mid-schedule -- writes now instead
        of landing late or not at all. A path already gone is not news."""
        try:
            self._write_latest_state(force=True)
        except Exception:
            pass

    def _write_latest_state(self, *, force: bool, trailing: bool = False) -> None:
        if self.latest_state_path is None:
            return
        with self._latest_state_write_lock:
            if trailing:
                self._latest_state_flush_timer = None
                self._latest_state_flush_at = None
            now_monotonic = time.monotonic()
            if force:
                pending = self._latest_state_flush_timer
                self._latest_state_flush_timer = None
                self._latest_state_flush_at = None
                if pending is not None:
                    pending.cancel()
            else:
                if not self._latest_state_dirty:
                    return
                elapsed = now_monotonic - self._latest_state_written_at
                floor = (
                    LATEST_STATE_TRANSITION_FLUSH_SECONDS
                    if self._latest_state_transition
                    else LATEST_STATE_WRITE_INTERVAL_SECONDS
                )
                if elapsed < floor:
                    # Without this the last change of a burst -- often an
                    # agent's Stop -- sat unwritten until the next hook
                    # event, which can be hours away.
                    delay = max(0.0, floor - elapsed)
                    flush_at = self._latest_state_flush_at
                    if self._latest_state_flush_timer is None or (
                        flush_at is not None and flush_at > now_monotonic + delay + 0.05
                    ):
                        pending = self._latest_state_flush_timer
                        self._latest_state_flush_timer = None
                        self._latest_state_flush_at = None
                        if pending is not None:
                            pending.cancel()
                        try:
                            self._latest_state_flush_timer = (
                                self._schedule_latest_state_flush(
                                    delay, self._flush_deferred_latest_state
                                )
                            )
                            self._latest_state_flush_at = now_monotonic + delay
                        except RuntimeError:
                            # No thread to spare: the next event retries.
                            self._latest_state_flush_timer = None
                            self._latest_state_flush_at = None
                    return
            try:
                with self.lock:
                    # The saved watermarks are the startup replay checkpoints.
                    # Keep them behind any activity that still needs a receipt.
                    if self._completion_inbox is not None:
                        self._completion_inbox.flush()
                    state = self.operator_state
                    overlays = dict(self._status_overlays_by_work_key)
                serialized = _serialize_latest_state(
                    state,
                    overlays=MappingProxyType(overlays),
                )
                digest = hashlib.blake2b(serialized.encode("utf-8"), digest_size=16).digest()
                # A debounced write of the bytes already on disk is skipped.
                # The shutdown flush also verifies the file. The directory is not
                # fsynced: after a crash the restore replays the logs past
                # whichever version the rename left.
                if force or digest != self._latest_state_digest:
                    atomic_private_write(
                        self.latest_state_path,
                        serialized,
                        durable_directory=False,
                        reuse_snapshot_blocks=True,
                    )
                    self._latest_state_digest = digest
            except (OSError, ValueError):
                # The transition flag stands: a failed write retried at
                # once, not after the interval, or the edge is lost.
                return
            with self.lock:
                if self.operator_state == state:
                    self._latest_state_dirty = False
                    self._latest_state_transition = False
            self._latest_state_written_at = now_monotonic


class _UnsupportedLatestState(ValueError):
    pass


_LATEST_DOCUMENT_FIELDS = frozenset(
    {
        "version",
        "generation",
        "works",
        "requests",
        "source_watermarks",
        "timing_uncertain_sources",
        "source_timing",
        "clock_continuity",
        "last_clock",
        "presentation_hints",
    }
)
_SOURCE_KEY_FIELDS = frozenset(
    {"provider_id", "adapter_id", "source_instance_id", "capability_id"}
)
_WATERMARK_FIELDS = frozenset(
    {
        "source_key",
        "basis",
        "occurred_at_epoch",
        "event_token",
        "sequence",
        "tie_break_rank",
    }
)
_WORK_FIELDS = frozenset(
    {
        "key",
        "lifecycle",
        "watermark",
        "observation_authority",
        "source_health",
        "source_freshness",
        "next_actor",
        "safe_label",
        "parent_key",
        "request_keys",
        "timing_uncertain",
    }
)
_REQUEST_FIELDS = frozenset(
    {
        "key",
        "phase",
        "request_kind",
        "next_actor",
        "watermark",
        "source_freshness",
        "acknowledgement_eligibility",
        "semantic_event_key",
        "opened_at_epoch",
        "eligible_elapsed_seconds",
        "observation_authority",
    }
)
_PRESENTATION_HINT_FIELDS = frozenset(
    {"key", "mode", "event_name", "updated_at", "source_label"}
)
_PRODUCT_PROVIDER_LABELS = {
    "codex": "Codex",
    "claude": "Claude",
    "devin": "Devin",
    "grok": "Grok",
    "cursor": "Cursor",
    "hermes": "Hermes",
    "openclaw": "OpenClaw",
    "opencode": "OpenCode",
    "kiro": "Kiro",
    "pi": "Pi",
}


def _has_exact_fields(value: object, fields: frozenset[str]) -> bool:
    return type(value) is dict and frozenset(value) == fields


def _strict_json_object(
    pairs: list[tuple[object, object]],
) -> dict[object, object]:
    result: dict[object, object] = {}
    for key, value in pairs:
        if type(key) is not str or key in result:
            raise ValueError("invalid latest-state document")
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> None:
    raise ValueError("invalid latest-state number")


def _decode_strict_json_document(raw: str) -> object:
    return json.loads(
        raw,
        object_pairs_hook=_strict_json_object,
        parse_constant=_reject_json_constant,
    )


def _source_key_to_payload(source: SourceKey) -> dict[str, object]:
    return {
        "provider_id": source.provider_id,
        "adapter_id": source.adapter_id,
        "source_instance_id": source.source_instance_id,
        "capability_id": source.capability_id,
    }


def _source_key_from_payload(payload: object) -> SourceKey | None:
    if not _has_exact_fields(payload, _SOURCE_KEY_FIELDS):
        return None
    if not all(type(payload[field]) is str for field in _SOURCE_KEY_FIELDS):
        return None
    try:
        return SourceKey(
            payload["provider_id"],
            payload["adapter_id"],
            payload["source_instance_id"],
            payload["capability_id"],
        )
    except ValueError:
        return None


def _watermark_to_payload(watermark: ProviderWatermark) -> dict[str, object]:
    return {
        "source_key": _source_key_to_payload(watermark.source_key),
        "basis": watermark.basis.value,
        "occurred_at_epoch": watermark.occurred_at_epoch,
        "event_token": watermark.event_token.value,
        "sequence": watermark.sequence,
        "tie_break_rank": watermark.tie_break_rank,
    }


def _watermark_from_payload(payload: object) -> ProviderWatermark | None:
    if not _has_exact_fields(payload, _WATERMARK_FIELDS):
        return None
    source = _source_key_from_payload(payload["source_key"])
    if source is None:
        return None
    if not (
        type(payload["basis"]) is str
        and type(payload["event_token"]) is str
        and type(payload["occurred_at_epoch"]) in {int, float}
        and (
            payload["sequence"] is None
            or type(payload["sequence"]) is int
        )
        and type(payload["tie_break_rank"]) is int
    ):
        return None
    try:
        return ProviderWatermark(
            source,
            WatermarkBasis(payload["basis"]),
            payload["occurred_at_epoch"],
            EventToken(payload["event_token"]),
            payload["sequence"],
            payload["tie_break_rank"],
        )
    except ValueError:
        return None


def _work_to_payload(work: CanonicalWorkTruth) -> dict[str, object]:
    return {
        "key": work_key_to_payload(work.key),
        "lifecycle": work.lifecycle.value,
        "watermark": _watermark_to_payload(work.watermark),
        "observed_at_epoch": work.observed_at_epoch,
        "observation_authority": int(work.observation_authority),
        "source_health": work.source_health.value,
        "source_freshness": work.source_freshness.value,
        "next_actor": work.next_actor.value,
        "safe_label": work.safe_label,
        "parent_key": (
            None if work.parent_key is None else work_key_to_payload(work.parent_key)
        ),
        "request_keys": [request_key_to_payload(key) for key in work.request_keys],
        "timing_uncertain": work.timing_uncertain,
        **({"turn_started_at_epoch": work.turn_started_at_epoch} if work.turn_started_at_epoch is not None else {}),
        **({"superseding_prompt_sequence": work.superseding_prompt_sequence}
           if work.turn_started_at_epoch is not None and work.key.source_key.adapter_id == "hooks" else {}),
        **({"cursor_worker": True} if work.cursor_worker else {}),
        **({"cloud_ingested": True} if work.cloud_ingested else {}),
        **({"terminal_cause": work.terminal_cause.value}
           if work.terminal_cause is not ProviderTerminalCause.NONE else {}),
    }


def _request_to_payload(request: CanonicalRequestTruth) -> dict[str, object]:
    return {
        "key": request_key_to_payload(request.key),
        "phase": request.phase.value,
        "request_kind": request.request_kind.value,
        "next_actor": request.next_actor.value,
        "watermark": _watermark_to_payload(request.watermark),
        "observed_at_epoch": request.observed_at_epoch,
        "source_freshness": request.source_freshness.value,
        "acknowledgement_eligibility": request.acknowledgement_eligibility.value,
        "semantic_event_key": semantic_event_key_to_payload(
            request.semantic_event_key
        ),
        "opened_at_epoch": request.opened_at_epoch,
        # Nothing reads this. Builds before 0.16 refuse a row without it.
        "eligible_elapsed_seconds": 0.0,
        "observation_authority": int(request._observation_authority),
        **({"quieted": True} if request.quieted else {}),
        **({"host_settles": True} if request.host_settles else {}),
        **({"permission_transcript": request.permission_transcript.payload()}
           if request.permission_transcript else {}),
    }


def _presentation_hint_payloads(
    overlays: Mapping[WorkKey, CanonicalStatusOverlay],
) -> list[dict[str, object]]:
    return [
        {
            "key": work_key_to_payload(key),
            "mode": overlay.status.mode.value,
            "event_name": overlay.status.event_name,
            "updated_at": overlay.status.updated_at.isoformat(),
            "source_label": overlay.status.origin,
        }
        for key, overlay in sorted(
            overlays.items(),
            key=lambda item: (
                item[0].source_key.provider_id,
                item[0].source_key.adapter_id,
                item[0].source_key.source_instance_id,
                item[0].source_key.capability_id,
                item[0].work_id.value,
            ),
        )
    ]


def _order_mark_payload(key, mark: RetainedOrderMark, encode_key) -> dict[str, object]:
    return {"key": encode_key(key), "watermark": _watermark_to_payload(mark.watermark),
            "authority": int(mark.authority), "observed_at_epoch": mark.observed_at_epoch}


def _order_marks_from_payload(payload, decode_key):
    if type(payload) is not list or len(payload) > 1000:
        raise ValueError("invalid ordering coverage")
    marks = []
    for row in payload:
        if not _has_exact_fields(row, {"key", "watermark", "authority", "observed_at_epoch"}):
            raise ValueError("invalid ordering coverage")
        if _retired_state_key(row["key"]):
            continue
        key, watermark = decode_key(row["key"]), _watermark_from_payload(row["watermark"])
        if key is None or watermark is None or type(row["authority"]) is not int:
            raise ValueError("invalid ordering coverage")
        marks.append((key, RetainedOrderMark(watermark, ObservationAuthority(row["authority"]), row["observed_at_epoch"])))
    return tuple(marks)


def _legacy_order_coverage(state: CanonicalOperatorState) -> CanonicalOperatorState:
    # Earlier snapshots omitted resolved identities and eviction history.
    # Unknown earlier identities must retain the old source-wide refusal.
    return replace(state, source_order_floors=tuple(
        (source, RetainedOrderMark(watermark, ObservationAuthority.AUTHORITATIVE_PROVIDER,
                                   watermark.occurred_at_epoch))
        for source, watermark in state.source_watermarks
    ))


def _v3_state_from_document(
    document: dict, *, restore_clock: ClockSample | None = None
) -> CanonicalOperatorState:
    additions = {"work_order_marks", "request_order_marks", "source_order_floors"}
    if not _has_exact_fields(document, _LATEST_DOCUMENT_FIELDS | additions):
        raise ValueError("invalid latest-state document")
    base = {key: value for key, value in document.items() if key not in additions}
    base["version"] = 2
    state = _v2_state_from_document(base, restore_clock=restore_clock)
    return replace(state,
        work_order_marks=_order_marks_from_payload(document["work_order_marks"], work_key_from_payload),
        request_order_marks=_order_marks_from_payload(document["request_order_marks"], request_key_from_payload),
        source_order_floors=_order_marks_from_payload(document["source_order_floors"], _source_key_from_payload),
    )


def _state_to_document(
    state: CanonicalOperatorState,
    *,
    overlays: Mapping[WorkKey, CanonicalStatusOverlay] = MappingProxyType({}),
) -> dict[str, object]:
    return {
        "version": 3,
        "generation": state.generation,
        "works": [_work_to_payload(work) for work in state.works],
        "requests": [
            _request_to_payload(request)
            for request in state.requests
            if not _resolved_tombstone(request)
        ],
        "source_watermarks": [
            _watermark_to_payload(watermark)
            for _source, watermark in state.source_watermarks
        ],
        "work_order_marks": [_order_mark_payload(key, mark, work_key_to_payload) for key, mark in state.work_order_marks],
        "request_order_marks": [_order_mark_payload(key, mark, request_key_to_payload) for key, mark in state.request_order_marks],
        "source_order_floors": [_order_mark_payload(key, mark, _source_key_to_payload) for key, mark in state.source_order_floors],
        "timing_uncertain_sources": [
            _source_key_to_payload(source)
            for source in state.timing_uncertain_sources
        ],
        "source_timing": source_timing_payloads(state, _source_key_to_payload),
        "clock_continuity": clock_continuity_to_payload(state.clock_continuity),
        "last_clock": (
            None if state.last_clock is None else clock_to_payload(state.last_clock)
        ),
        "presentation_hints": _presentation_hint_payloads(overlays),
    }


def _serialize_latest_state(
    state: CanonicalOperatorState,
    *,
    overlays: Mapping[WorkKey, CanonicalStatusOverlay] = MappingProxyType({}),
) -> str:
    serialized = json.dumps(
        _state_to_document(state, overlays=overlays),
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    encoded = f"{serialized}\n"
    if len(encoded.encode("utf-8")) > LATEST_STATE_MAX_BYTES:
        raise ValueError("latest state exceeds maximum size")
    return encoded


def _safe_label_for_key(key: WorkKey) -> str:
    label = _PRODUCT_PROVIDER_LABELS.get(key.source_key.provider_id, "Provider")
    return f"{label} {key.work_id.value}"


def _read_turn_time(value: object) -> float | None:
    from .reset_policy import _finite_number

    number = _finite_number(value)
    return number if number is not None and number >= 0.0 else None


def _work_from_payload(payload: object) -> CanonicalWorkTruth:
    expected_fields = _WORK_FIELDS | {"terminal_cause"} if type(payload) is dict and "terminal_cause" in payload else _WORK_FIELDS
    if type(payload) is dict and "observed_at_epoch" in payload:
        expected_fields = expected_fields | {"observed_at_epoch"}
    if type(payload) is dict and "turn_started_at_epoch" in payload:
        expected_fields = expected_fields | {"turn_started_at_epoch"}
        if _read_turn_time(payload["turn_started_at_epoch"]) is None:
            raise ValueError("invalid work turn time")
    if type(payload) is dict and "cursor_worker" in payload:
        expected_fields = expected_fields | {"cursor_worker"}
        if payload["cursor_worker"] is not True:
            raise ValueError("invalid Cursor worker marker")
    if type(payload) is dict and "cloud_ingested" in payload:
        expected_fields = expected_fields | {"cloud_ingested"}
        if payload["cloud_ingested"] is not True:
            raise ValueError("invalid cloud marker")
    if type(payload) is dict and "superseding_prompt_sequence" in payload:
        expected_fields = expected_fields | {"superseding_prompt_sequence"}
    if not _has_exact_fields(payload, expected_fields):
        raise ValueError("invalid work restore row")
    key = work_key_from_payload(payload["key"])
    watermark = _watermark_from_payload(payload["watermark"])
    parent_payload = payload["parent_key"]
    parent = None if parent_payload is None else work_key_from_payload(parent_payload)
    request_payloads = payload["request_keys"]
    if (
        key is None
        or watermark is None
        or watermark.source_key != key.source_key
        or (parent_payload is not None and parent is None)
        or type(request_payloads) is not list
        or len(request_payloads) > 1_000
        or type(payload["lifecycle"]) is not str
        or type(payload["observation_authority"]) is not int
        or type(payload["source_health"]) is not str
        or type(payload["source_freshness"]) is not str
        or type(payload["next_actor"]) is not str
        or not safe_label_is_valid(key.source_key, key.work_id, payload["safe_label"])
        or type(payload["timing_uncertain"]) is not bool
    ):
        raise ValueError("invalid work restore row")
    request_keys = tuple(request_key_from_payload(item) for item in request_payloads)
    if any(item is None for item in request_keys):
        raise ValueError("invalid work restore row")
    ObservationAuthority(payload["observation_authority"])
    SourceFreshness(payload["source_freshness"])
    # Older rows kept the start time without the prompt order.
    prompt_sequence_default = (
        UNKNOWN_PROMPT_SEQUENCE if key.source_key.adapter_id == "hooks" and "turn_started_at_epoch" in payload else None
    )
    return CanonicalWorkTruth(
        key=key,
        lifecycle=WorkLifecycle(payload["lifecycle"]),
        watermark=watermark,
        observation_authority=ObservationAuthority.RESTORED_LAST_KNOWN,
        source_health=SourceHealth(payload["source_health"]),
        source_freshness=SourceFreshness.RESTORED,
        next_actor=NextActor(payload["next_actor"]),
        safe_label=payload["safe_label"],
        parent_key=parent,
        request_keys=request_keys,
        timing_uncertain=payload["timing_uncertain"],
        terminal_cause=ProviderTerminalCause(payload.get("terminal_cause", "none")),
        observed_at_epoch=payload.get("observed_at_epoch"),
        turn_started_at_epoch=payload.get("turn_started_at_epoch"),
        superseding_prompt_sequence=payload.get("superseding_prompt_sequence", prompt_sequence_default),
        cursor_worker=payload.get("cursor_worker", False),
        cloud_ingested=payload.get("cloud_ingested", False),
    )


def _restored_request_eligibility(phase: RequestPhase) -> AcknowledgementEligibility:
    if phase is RequestPhase.LIVE_ACKNOWLEDGED:
        return AcknowledgementEligibility.ALREADY_ACKNOWLEDGED
    if phase is RequestPhase.RESOLVED:
        return AcknowledgementEligibility.RESOLVED
    if phase is RequestPhase.STALE_HOLD:
        return AcknowledgementEligibility.STALE_HOLD
    return AcknowledgementEligibility.NOT_ACTIONABLE


def _resolved_tombstone(request: CanonicalRequestTruth) -> bool:
    """A request that resolved without ever opening is a derived-id
    tombstone, not history: nothing was ever asked, so nothing is worth
    carrying in memory or on disk."""
    return (
        request.phase is RequestPhase.RESOLVED and request.opened_at_epoch is None
    )


def _request_from_payload(
    payload: object, *, resume_work_keys: frozenset[WorkKey]
) -> CanonicalRequestTruth:
    expected_fields = _REQUEST_FIELDS | {"observed_at_epoch"} if type(payload) is dict and "observed_at_epoch" in payload else _REQUEST_FIELDS
    if type(payload) is dict and "permission_transcript" in payload:
        expected_fields = expected_fields | {"permission_transcript"}
    if type(payload) is dict and "quieted" in payload:
        expected_fields = expected_fields | {"quieted"}
    if type(payload) is dict and "host_settles" in payload:
        expected_fields = expected_fields | {"host_settles"}
    if not _has_exact_fields(payload, expected_fields):
        raise ValueError("invalid request restore row")
    key = request_key_from_payload(payload["key"])
    watermark = _watermark_from_payload(payload["watermark"])
    event_key = semantic_event_key_from_payload(payload["semantic_event_key"])
    opened = payload["opened_at_epoch"]
    if (
        key is None
        or watermark is None
        or watermark.source_key != key.work_key.source_key
        or event_key is None
        or event_key.subject_key != key
        or type(payload["phase"]) is not str
        or type(payload["request_kind"]) is not str
        or type(payload["next_actor"]) is not str
        or type(payload["source_freshness"]) is not str
        or type(payload["acknowledgement_eligibility"]) is not str
        or type(payload["observation_authority"]) is not int
        or (opened is not None and type(opened) not in {int, float})
    ):
        raise ValueError("invalid request restore row")
    persisted_phase = RequestPhase(payload["phase"])
    AcknowledgementEligibility(payload["acknowledgement_eligibility"])
    ObservationAuthority(payload["observation_authority"])
    SourceFreshness(payload["source_freshness"])
    phase = (
        RequestPhase.STALE_HOLD
        if key.work_key not in resume_work_keys
        and not payload.get("quieted")
        and persisted_phase in {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED}
        else persisted_phase
    )
    return CanonicalRequestTruth(
        key=key,
        phase=phase,
        request_kind=RequestKind(payload["request_kind"]),
        next_actor=NextActor(payload["next_actor"]),
        watermark=watermark,
        source_freshness=SourceFreshness.RESTORED,
        acknowledgement_eligibility=_restored_request_eligibility(phase),
        semantic_event_key=event_key,
        opened_at_epoch=opened,
        _observation_authority=ObservationAuthority.RESTORED_LAST_KNOWN,
        observed_at_epoch=payload.get("observed_at_epoch"),
        restored_episode=persisted_phase in {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED},
        permission_transcript=(PermissionTranscript.from_payload(payload["permission_transcript"])
                               if "permission_transcript" in payload else None),
        quieted=payload.get("quieted", False),
        host_settles=payload.get("host_settles", False),
    )


def _presentation_overlays_from_document(
    document: object,
) -> dict[WorkKey, CanonicalStatusOverlay]:
    if type(document) is not dict:
        raise ValueError("invalid latest-state document")
    payloads = document.get("presentation_hints")
    if type(payloads) is not list or len(payloads) > 1_000:
        raise ValueError("invalid latest-state document")
    overlays: dict[WorkKey, CanonicalStatusOverlay] = {}
    for payload in payloads:
        if not _has_exact_fields(payload, _PRESENTATION_HINT_FIELDS):
            raise ValueError("invalid latest-state document")
        if _retired_state_key(payload["key"]):
            continue
        key = work_key_from_payload(payload["key"])
        if (
            key is None
            or type(payload["mode"]) is not str
            or type(payload["event_name"]) is not str
            or (payload["source_label"] is not None and type(payload["source_label"]) is not str)
        ):
            raise ValueError("invalid latest-state document")
        status = AgentStatus(
            provider=key.source_key.provider_id,
            agent_id=f"{key.source_key.provider_id}:session:{key.work_id.value}",
            display_name=_safe_label_for_key(key),
            mode=AgentMode(payload["mode"]),
            updated_at=parse_datetime(payload["updated_at"]),
            event_name=payload["event_name"],
            session_id=key.work_id.value,
            origin=payload["source_label"],
            work_key=key,
        )
        overlays[key] = CanonicalStatusOverlay(
            watermark=ProviderWatermark(
                key.source_key,
                WatermarkBasis.PROVIDER_EVENT_ID,
                status.updated_at.timestamp(),
                EventToken(hashlib.sha256(json.dumps(work_key_to_payload(key), sort_keys=True).encode()).hexdigest()),
                None,
                0,
            ),
            status=status,
            preserve_details=True,
        )
    return overlays


def _retired_state_key(payload: object) -> bool:
    return type(payload) is dict and is_retired_provider(payload.get("provider_id"))


def _retired_state_row(payload: object, key: str) -> bool:
    return type(payload) is dict and _retired_state_key(payload.get(key))


def _v2_state_from_document(
    document: object, *, restore_clock: ClockSample | None = None
) -> CanonicalOperatorState:
    # source_timing is OPTIONAL (older documents must restore)
    if not (
        _has_exact_fields(document, _LATEST_DOCUMENT_FIELDS)
        or _has_exact_fields(document, _LATEST_DOCUMENT_FIELDS - {"source_timing"})
    ):
        raise ValueError("invalid latest-state document")
    if type(document["version"]) is not int or document["version"] != 2:
        raise _UnsupportedLatestState
    works_payload = document["works"]
    requests_payload = document["requests"]
    watermarks_payload = document["source_watermarks"]
    uncertain_payload = document["timing_uncertain_sources"]
    if not (
        type(document["generation"]) is int
        and document["generation"] >= 0
        and type(works_payload) is list
        and len(works_payload) <= 1_000
        and type(requests_payload) is list
        and len(requests_payload) <= 1_000
        and type(watermarks_payload) is list
        and len(watermarks_payload) <= 1_000
        and type(uncertain_payload) is list
        and len(uncertain_payload) <= 1_000
        and type(document["presentation_hints"]) is list
        and len(document["presentation_hints"]) <= 1_000
    ):
        raise ValueError("invalid latest-state document")
    works = tuple(_work_from_payload(item) for item in works_payload if not _retired_state_row(item, "key"))
    last_clock = clock_from_payload(document["last_clock"])
    uncertain = tuple(_source_key_from_payload(item) for item in uncertain_payload if not _retired_state_key(item))
    continuous = (
        last_clock is not None
        and restore_clock is not None
        and not _clock_discontinuous(last_clock, restore_clock)
    )
    resume_work_keys = frozenset(
        work.key for work in works
        if continuous
        and not work.timing_uncertain
        and work.key.source_key not in uncertain
        and work.source_health is SourceHealth.HEALTHY
        and work.lifecycle in {WorkLifecycle.WAITING, WorkLifecycle.ACTIVE}
    )
    parsed_requests = [
        _request_from_payload(item, resume_work_keys=resume_work_keys)
        for item in requests_payload if not _retired_state_row(item, "key")
    ]
    requests = tuple(
        request for request in parsed_requests if not _resolved_tombstone(request)
    )
    # Dropped tombstones leave dangling keys on their works; those references
    # name entries that were never real asks, so strip exactly them -- a work
    # pointing at a request the document never contained is still corrupt.
    tombstone_keys = {
        request.key for request in parsed_requests if _resolved_tombstone(request)
    }
    works = tuple(
        replace(
            work,
            request_keys=tuple(
                key for key in work.request_keys if key not in tombstone_keys
            ),
        )
        for work in works
    )
    # A waiting notification has no request row to bring back. Keep its
    # wait visible on the same clock, with the original observation time.
    if resume_work_keys:
        requests_by_key = {request.key: request for request in requests}
        works = tuple(
            replace(work, source_freshness=SourceFreshness.FRESH)
            if work.key in resume_work_keys
            and work.lifecycle is WorkLifecycle.WAITING
            and work.next_actor is NextActor.USER
            and _status_request_key(work, requests_by_key) is None
            else work
            for work in works
        )
    watermarks = tuple(
        _watermark_from_payload(item) for item in watermarks_payload if not _retired_state_row(item, "source_key")
    )
    if any(item is None for item in watermarks) or any(item is None for item in uncertain):
        raise ValueError("invalid latest-state document")
    continuity = clock_continuity_from_payload(document["clock_continuity"])
    source_timing = source_timing_from_payload(
        document.get("source_timing"), _source_key_from_payload
    )
    source_timing = tuple(item for item in source_timing if not is_retired_provider(item.source_key.provider_id))
    if (
        not source_timing
        and uncertain
        and continuity.uncertain_since_monotonic is None
    ):
        # heal the broken-window shape: see latest_state_timing
        uncertain = ()
    state = CanonicalOperatorState(
        schema_version=1,
        generation=document["generation"],
        works=works,
        requests=requests,
        source_watermarks=tuple(
            (watermark.source_key, watermark) for watermark in watermarks
        ),
        timing_uncertain_sources=uncertain,
        _source_timing=source_timing,
        clock_continuity=continuity,
        last_clock=last_clock,
    )
    request_keys_by_work: dict[WorkKey, list[RequestKey]] = {}
    for request in state.requests:
        request_keys_by_work.setdefault(request.key.work_key, []).append(request.key)
    if any(
        work.request_keys != tuple(request_keys_by_work.get(work.key, ()))
        for work in state.works
    ):
        raise ValueError("invalid latest-state request linkage")
    return without_parent_cycles(state)


def _legacy_lifecycle(value: object) -> WorkLifecycle | None:
    if type(value) is not str:
        return None
    return {
        AgentMode.IDLE_READY.value: WorkLifecycle.IDLE,
        AgentMode.WORKING.value: WorkLifecycle.ACTIVE,
        AgentMode.TOOL_RUNNING.value: WorkLifecycle.ACTIVE,
        AgentMode.LONG_TASK_PROGRESS.value: WorkLifecycle.ACTIVE,
        AgentMode.WAITING_FOR_INPUT.value: WorkLifecycle.WAITING,
        AgentMode.BLOCKED_ERROR.value: WorkLifecycle.FAILED,
        AgentMode.COMPLETED.value: WorkLifecycle.COMPLETED,
        AgentMode.UNKNOWN.value: WorkLifecycle.UNKNOWN,
    }.get(value)


def _legacy_timestamp(value: object) -> float | None:
    if type(value) is not str or not value:
        return None
    text = f"{value[:-1]}+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    epoch = parsed.timestamp()
    return epoch if epoch >= 0.0 else None


def _legacy_matches(
    provider: str,
    agent_id: str,
    keys: tuple[WorkKey, ...],
) -> tuple[WorkKey, ...]:
    return tuple(
        key
        for key in keys
        if key.source_key.provider_id == provider
        and agent_id
        in {
            key.work_id.value,
            f"{provider}:session:{key.work_id.value}",
            f"{provider}:agent:{key.work_id.value}",
        }
    )


def _v1_state_from_document(
    document: object,
    *,
    restore_work_keys: tuple[WorkKey, ...],
) -> tuple[CanonicalOperatorState, RestoreHealth]:
    if type(document) is not dict or frozenset(document) != {
        "updated_at",
        "statuses",
    }:
        raise ValueError("invalid legacy latest-state document")
    if _legacy_timestamp(document["updated_at"]) is None:
        raise ValueError("invalid legacy latest-state document")
    rows = document["statuses"]
    if type(rows) is not list or len(rows) > 1_000:
        raise ValueError("invalid legacy latest-state document")
    works: list[CanonicalWorkTruth] = []
    degraded = False
    for row in rows:
        if type(row) is not dict:
            raise ValueError("invalid legacy latest-state row")
        provider = row.get("provider")
        if is_retired_provider(provider):
            continue
        agent_id = row.get("agent_id")
        lifecycle = _legacy_lifecycle(row.get("mode"))
        epoch = _legacy_timestamp(row.get("updated_at"))
        if not (
            type(provider) is str
            and type(agent_id) is str
            and lifecycle is not None
            and epoch is not None
        ):
            raise ValueError("invalid legacy latest-state row")
        matches = _legacy_matches(provider, agent_id, restore_work_keys)
        if len(matches) != 1:
            degraded = True
            continue
        key = matches[0]
        token_payload = json.dumps(
            work_key_to_payload(key),
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        watermark = ProviderWatermark(
            key.source_key,
            WatermarkBasis.PROVIDER_EVENT_ID,
            epoch,
            EventToken(hashlib.sha256(token_payload).hexdigest()),
            None,
            0,
        )
        next_actor = (
            NextActor.USER
            if lifecycle is WorkLifecycle.WAITING
            else NextActor.PROVIDER
            if lifecycle is WorkLifecycle.ACTIVE
            else NextActor.UNKNOWN
            if lifecycle is WorkLifecycle.UNKNOWN
            else NextActor.NONE
        )
        works.append(
            CanonicalWorkTruth(
                key,
                lifecycle,
                watermark,
                ObservationAuthority.RESTORED_LAST_KNOWN,
                SourceHealth.PARTIAL,
                SourceFreshness.RESTORED,
                next_actor,
                _safe_label_for_key(key),
                None,
                (),
                False,
            )
        )
    work_by_key = {work.key: work for work in works}
    source_watermarks: dict[SourceKey, ProviderWatermark] = {}
    for work in work_by_key.values():
        previous = source_watermarks.get(work.key.source_key)
        if previous is None or (
            work.watermark.occurred_at_epoch,
            work.watermark.event_token.value,
        ) > (previous.occurred_at_epoch, previous.event_token.value):
            source_watermarks[work.key.source_key] = work.watermark
    state = CanonicalOperatorState(
        schema_version=1,
        generation=1 if work_by_key else 0,
        works=tuple(work_by_key.values()),
        requests=(),
        source_watermarks=tuple(source_watermarks.items()),
        timing_uncertain_sources=(),
        clock_continuity=ClockContinuityState(
            ClockContinuityStatus.STABLE,
            None,
            0,
        ),
        last_clock=None,
    )
    return state, RestoreHealth.DEGRADED if degraded else RestoreHealth.HEALTHY


def _cwd_is_verify_sandbox(cwd: str | None) -> bool:
    """True when the session ran inside a ``jrbar-verify-*`` work dir.

    The live provider drills drive real CLIs out of a throwaway
    ``mkdtemp(prefix="jrbar-verify-")`` sandbox, so the hooks, the
    daemon, and the lights all see a real session -- that end-to-end
    honesty is the point of the drill. What it must not do is come back
    as user work after a restart: a restored drill corpse was the purple
    blink that outlived its own process.
    """
    if not cwd:
        return False
    return any(
        part.startswith("jrbar-verify-")
        for part in str(cwd).split("/")
    )


def _drop_verify_sandbox_works(
    state: CanonicalOperatorState,
    *,
    state_dir: Path | None,
) -> CanonicalOperatorState:
    """Remove restored works whose process registry record names a verify
    sandbox cwd, plus the requests those works owned.

    Detection goes through the registry (``processes/<provider>/<session>
    .json``), not the work payload: the canonical truth deliberately
    carries no cwd, and the drill's own record is the ground it ran on.
    Sessions the registry never heard of keep the benefit of the doubt.
    """
    from .process_registry import load_record

    dropped: set[WorkKey] = set()
    works = []
    for work in state.works:
        try:
            record = load_record(
                work.key.source_key.provider_id,
                work.key.work_id.value,
                state_dir=state_dir,
            )
        except Exception:
            record = None
        if record is not None and _cwd_is_verify_sandbox(record.cwd):
            dropped.add(work.key)
            continue
        works.append(work)
    if not dropped:
        return state
    requests = tuple(
        request for request in state.requests if request.key.work_key not in dropped
    )
    return replace(state, works=tuple(works), requests=requests)


def _operator_state_from_document(
    document: object,
    *,
    restore_work_keys: tuple[WorkKey, ...],
    restore_clock: ClockSample | None = None,
) -> tuple[CanonicalOperatorState, RestoreHealth]:
    if type(document) is not dict:
        raise ValueError("invalid latest-state document")
    if frozenset(document) == {"updated_at", "statuses"}:
        state, health = _v1_state_from_document(
            document,
            restore_work_keys=restore_work_keys,
        )
        return _legacy_order_coverage(state), health
    version = document.get("version")
    if type(version) is not int:
        raise ValueError("invalid latest-state version")
    if version == 2:
        return _legacy_order_coverage(_v2_state_from_document(document, restore_clock=restore_clock)), RestoreHealth.HEALTHY
    if version == 3:
        return _v3_state_from_document(document, restore_clock=restore_clock), RestoreHealth.HEALTHY
    if version == 1:
        state, health = _v1_state_from_document(
            document,
            restore_work_keys=restore_work_keys,
        )
        return _legacy_order_coverage(state), health
    raise _UnsupportedLatestState


def default_sources(settings: AgentMonitorSettings | None = None) -> tuple[SourceSpec, ...]:
    active_settings = load_settings(track=False) if settings is None else settings
    sources: list[SourceSpec] = []
    for provider in HOOK_PROVIDERS:
        sources.append(SourceSpec(provider, detect_log_path(provider)))
        if provider == "codex" and active_settings.codex_transcripts_enabled:
            sources.append(SourceSpec(CODEX_TRANSCRIPT_PROVIDER, Path.home() / ".codex" / "sessions"))
        if provider == "claude" and active_settings.claude_transcripts_enabled:
            sources.append(SourceSpec(CLAUDE_TRANSCRIPT_PROVIDER, Path.home() / ".claude" / "projects"))
        if provider == "pi" and active_settings.transcript_enabled("pi"):
            sources.append(SourceSpec(PI_TRANSCRIPT_PROVIDER, default_pi_sessions_root()))
    return unique_sources(sources)


def unique_sources(sources: Iterable[SourceSpec]) -> tuple[SourceSpec, ...]:
    seen: set[tuple[str, str]] = set()
    result: list[SourceSpec] = []
    for source in sources:
        key = (source.provider, str(source.path.expanduser()))
        if key in seen:
            continue
        seen.add(key)
        result.append(SourceSpec(source.provider, source.path.expanduser()))
    return tuple(result)


def recent_transcript_files(
    root: Path,
    *,
    limit: int = CODEX_TRANSCRIPT_MAX_FILES,
    preferred: Iterable[Path] = (),
) -> list[Path]:
    preferred = set(preferred)
    files = {}
    try:
        for path in root.rglob("*.jsonl"):
            try:
                stat = path.stat()
            except OSError:
                continue
            if not stat_mode.S_ISREG(stat.st_mode):
                continue
            identity = stat.st_dev, stat.st_ino
            previous = files.get(identity)
            if previous is None or _transcript_path_rank(path, preferred) < _transcript_path_rank(previous[0], preferred):
                files[identity] = path, stat.st_mtime
    except OSError:
        return []

    return [path for path, _ in sorted(files.values(), key=lambda entry: entry[1], reverse=True)[:limit]]


def _transcript_path_rank(path: Path, preferred: set[Path]):
    return path.is_symlink(), path not in preferred, path.name, str(path)


def safe_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _transcript_parser(provider: str):
    return {
        CODEX_TRANSCRIPT_PROVIDER: iter_codex_transcript_file,
        CLAUDE_TRANSCRIPT_PROVIDER: iter_claude_transcript_file,
        PI_TRANSCRIPT_PROVIDER: iter_pi_transcript_file,
    }.get(provider)


def file_signature(path: Path) -> tuple[int, int, int, int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return transcript_stamp(stat)


def _codex_transcript_step(path: Path, tail: TranscriptTail | None):
    """Parse one row under ``(stamp, cwd, turn)`` into the next context and an event."""
    session_id = codex_session_id_from_path(path)
    if session_id is None:
        return None

    def step(item, context):
        def parse(row):
            stamp, cwd, turn_id = context
            if not isinstance(row, dict):
                return context, None
            stamp = parse_transcript_timestamp(row, fallback=item.first_seen or stamp)
            payload = row.get("payload")
            event = None
            if isinstance(payload, dict):
                if row.get("type") == "turn_context":
                    cwd = _string_or_none(payload.get("cwd")) or cwd
                    turn_id = _string_or_none(payload.get("turn_id")) or turn_id
                else:
                    event = codex_transcript_event(payload, session_id=session_id, turn_id=turn_id,
                                                   cwd=cwd, timestamp=stamp, path=path)
            if event is not None and tail is not None:
                event = _transcript_metadata(event)
            return (stamp, cwd, turn_id), event

        return item.memo(context, parse)

    return step


def iter_codex_transcript_file(path: Path, *, tail: TranscriptTail | None = None) -> Iterable[HookEvent]:
    step = _codex_transcript_step(path, tail)
    if step is None:
        return
    context = (_transcript_mtime_fallback(path), None, None)
    lines = tail.lines(CODEX_TRANSCRIPT_MAX_LINES) if tail else read_recent_lines(path, CODEX_TRANSCRIPT_MAX_LINES)
    for item in transcript_rows(lines, tail, _codex_transcript_row_identity):
        context, event = step(item, context)
        if event is not None:
            yield event


def _codex_transcript_row_identity(row):
    payload = row.get("payload")
    if not isinstance(payload, dict):
        return None, False
    starts_turn = row.get("type") == "turn_context" or (
        payload.get("type") == "message" and payload.get("role") == "user"
    )
    return _string_or_none(payload.get("id")), starts_turn


def codex_session_id_from_path(path: Path) -> str | None:
    match = re.search(
        r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
        path.name,
        flags=re.IGNORECASE,
    )
    return match.group(1) if match else None


def parse_transcript_timestamp(
    row: dict[str, Any],
    *,
    fallback: datetime | None = None,
) -> datetime:
    """A row's own stamp, else the caller's fallback -- NEVER "now".

    Replay re-stamped unparseable rows with rebuild time on every
    rebuild, so the CLI's stale accounting could never age them out
    (audit fix-next #1). Callers thread the previous row's stamp (seeded
    from the file's mtime) so a bad row inherits its neighborhood's
    time instead of the present.
    """
    from .models import parse_datetime

    return parse_datetime(row.get("timestamp"), fallback)


def _transcript_mtime_fallback(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    except OSError:
        return None


def codex_transcript_event(
    payload: dict[str, Any],
    *,
    session_id: str,
    turn_id: str | None,
    cwd: str | None,
    timestamp: datetime,
    path: Path,
) -> HookEvent | None:
    payload_type = payload.get("type")

    assistant_message = payload_type == "message" and payload.get("role") == "assistant"
    phase = _string_or_none(payload.get("phase"))
    channel = _string_or_none(payload.get("channel"))
    progress_message = assistant_message and (
        phase in {"commentary", "analysis"} or channel in {"commentary", "analysis"}
    )
    if payload_type == "reasoning" or progress_message:
        # A resumed turn may have no prompt left in the bounded tail. These
        # provider records are affirmative progress, without a new turn or text.
        return HookEvent(
            provider="codex",
            logged_at=timestamp,
            event_name="ActivityProgress",
            raw={
                "hook_event_name": "ActivityProgress",
                "session_id": session_id,
                "turn_id": turn_id,
                "cwd": cwd,
                "transcript_path": str(path),
                "source": CODEX_TRANSCRIPT_PROVIDER,
            },
            session_id=session_id,
            turn_id=turn_id,
            cwd=cwd,
        )

    if payload_type == "message":
        role = payload.get("role")
        if role == "user":
            prompt = message_text_from_content(payload.get("content"))
            return HookEvent(
                provider="codex",
                logged_at=timestamp,
                event_name="UserPromptSubmit",
                raw={
                    "hook_event_name": "UserPromptSubmit",
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "cwd": cwd,
                    "prompt": prompt,
                    "transcript_path": str(path),
                    "source": CODEX_TRANSCRIPT_PROVIDER,
                },
                session_id=session_id,
                turn_id=turn_id,
                cwd=cwd,
                message=prompt,
            )
        if role == "assistant":
            if ("phase" in payload or "channel" in payload) and not (
                phase in {"final", "final_answer"} or channel == "final"
            ):
                return None
            message = message_text_from_content(payload.get("content"))
            return HookEvent(
                provider="codex",
                logged_at=timestamp,
                event_name="Stop",
                raw={
                    "hook_event_name": "Stop",
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "cwd": cwd,
                    "last_assistant_message": message,
                    "transcript_path": str(path),
                    "source": CODEX_TRANSCRIPT_PROVIDER,
                },
                session_id=session_id,
                turn_id=turn_id,
                cwd=cwd,
                message=message,
            )

    if payload_type in {"function_call", "custom_tool_call"}:
        tool_name = _string_or_none(payload.get("name"))
        return HookEvent(
            provider="codex",
            logged_at=timestamp,
            event_name="PreToolUse",
            raw={
                "hook_event_name": "PreToolUse",
                "session_id": session_id,
                "turn_id": turn_id,
                "cwd": cwd,
                "tool_name": tool_name,
                "tool_input": (
                    payload.get("arguments")
                    if payload_type == "function_call"
                    else payload.get("input")
                ),
                "tool_use_id": payload.get("call_id"),
                "transcript_path": str(path),
                "source": CODEX_TRANSCRIPT_PROVIDER,
            },
            session_id=session_id,
            turn_id=turn_id,
            cwd=cwd,
            tool_name=tool_name,
        )

    if payload_type in {"function_call_output", "custom_tool_call_output"}:
        return HookEvent(
            provider="codex",
            logged_at=timestamp,
            event_name="PostToolUse",
            raw={
                "hook_event_name": "PostToolUse",
                "session_id": session_id,
                "turn_id": turn_id,
                "cwd": cwd,
                "tool_response": payload.get("output"),
                "tool_use_id": payload.get("call_id"),
                "transcript_path": str(path),
                "source": CODEX_TRANSCRIPT_PROVIDER,
            },
            session_id=session_id,
            turn_id=turn_id,
            cwd=cwd,
        )

    if payload_type == "turn_aborted":
        # The turn was stopped (an interrupt, a replacement turn, the end of
        # a review, a spent budget). Codex fires no Stop for it; without this
        # the session reads as working until the silence window runs out.
        return HookEvent(
            provider="codex",
            logged_at=timestamp,
            event_name="Interrupt",
            raw={
                "hook_event_name": "Interrupt",
                "session_id": session_id,
                "turn_id": turn_id,
                "cwd": cwd,
                "transcript_path": str(path),
                "source": CODEX_TRANSCRIPT_PROVIDER,
            },
            session_id=session_id,
            turn_id=turn_id,
            cwd=cwd,
        )

    if payload_type == "task_complete":
        usage_limit = codex_usage_limit_terminal(payload)
        error_class = codex_failed_turn_terminal(payload)
        event_name = "StopFailure" if usage_limit or error_class else "Stop"
        message = (
            None
            if event_name == "StopFailure"
            else _string_or_none(payload.get("last_agent_message")) or ""
        )
        raw = {
            "hook_event_name": event_name,
            "session_id": session_id,
            "turn_id": turn_id,
            "cwd": cwd,
            "transcript_path": str(path),
            "source": CODEX_TRANSCRIPT_PROVIDER,
        }
        if error_class is not None:
            raw["error_code"] = error_class
        if message:
            raw["last_assistant_message"] = message
        return HookEvent(
            provider="codex",
            logged_at=timestamp,
            event_name=event_name,
            raw=raw,
            session_id=session_id,
            turn_id=turn_id,
            cwd=cwd,
            message=message,
            _terminal_provenance=(
                _CODEX_TRANSCRIPT_USAGE_LIMIT_PROVENANCE if usage_limit else None
            ),
        )

    return None


def codex_failed_turn_terminal(payload: Mapping[str, Any]) -> str | None:
    """Read only the allowlisted Codex error class, without its details."""
    error = payload.get("error")
    if type(error) is not dict:
        return None
    info = error.get("codex_error_info")
    if type(info) is dict and len(info) == 1:
        info = next(iter(info))
    return info if type(info) is str and info in CODEX_FAILED_TURN_CLASSIFICATIONS else None


def codex_usage_limit_terminal(payload: Mapping[str, Any]) -> bool:
    """Recognize only the exact structured Codex usage-limit terminal forms."""
    error = payload.get("error")
    if type(error) is not dict:
        return False
    return any(
        _string_or_none(error.get(field)) in CODEX_USAGE_LIMIT_TERMINAL_CLASSIFICATIONS
        for field in ("code", "message", "codex_error_info")
    )


def _claude_transcript_step(path: Path, tail: TranscriptTail | None):
    """Parse one row under the stamp before it into its stamp, event and cwd."""
    session_id = claude_session_id_from_path(path)
    if session_id is None:
        return None

    def step(item, context):
        def parse(row):
            if not isinstance(row, dict):
                return context, None, None
            stamp = parse_transcript_timestamp(row, fallback=item.first_seen or context)
            event = claude_transcript_event(row, session_id=session_id, timestamp=stamp, path=path)
            if event is not None and tail is not None:
                event = _transcript_metadata(event)
            return stamp, event, _string_or_none(row.get("cwd"))

        return item.memo(context, parse)

    return step


def iter_claude_transcript_file(path: Path, *, tail: TranscriptTail | None = None) -> Iterable[HookEvent]:
    step = _claude_transcript_step(path, tail)
    if step is None:
        return
    stamp = _transcript_mtime_fallback(path)
    last_event = last_cwd = None
    lines = tail.lines(CLAUDE_TRANSCRIPT_MAX_LINES) if tail else read_recent_lines(path, CLAUDE_TRANSCRIPT_MAX_LINES)
    for item in transcript_rows(lines, tail, _claude_transcript_row_identity):
        stamp, event, cwd = step(item, stamp)
        last_cwd = cwd or last_cwd
        if event is not None:
            last_event = event
            yield event

    if tail is not None and tail.first_seen is not None and tail.stamp is not None:
        mtime = tail.stamp[2] / 1e9
    else:
        mtime = safe_mtime(path)
    heartbeat = _claude_file_heartbeat(path, last_event, last_cwd, mtime)
    if heartbeat is not None:
        yield heartbeat


def _claude_file_heartbeat(path: Path, last_event: HookEvent | None, cwd: str | None,
                           mtime_epoch: float) -> HookEvent | None:
    """Activity from a file that changed after its last embedded event."""
    if last_event is None or not claude_mtime_can_extend_event(last_event.event_name):
        return None
    mtime = datetime.fromtimestamp(mtime_epoch, timezone.utc)
    if (mtime - last_event.logged_at).total_seconds() <= CLAUDE_TRANSCRIPT_MTIME_HEARTBEAT_SKEW_SECONDS:
        return None
    return HookEvent(
        provider="claude",
        logged_at=mtime,
        event_name="Notification",
        raw={
            "hook_event_name": "Notification",
            "session_id": last_event.session_id,
            "cwd": cwd,
            "notification_type": "transcript_mtime",
            "message": "Claude transcript file changed after the last embedded event.",
            "transcript_path": str(path),
            "source": CLAUDE_TRANSCRIPT_PROVIDER,
        },
        session_id=last_event.session_id,
        cwd=cwd,
        message="Claude transcript file changed after the last embedded event.",
    )


def _claude_transcript_row_identity(row):
    row_id = _string_or_none(row.get("uuid"))
    if row.get("type") != "user" or row.get("isMeta") is True or row.get("toolUseResult") is not None:
        return row_id, False
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if claude_content_has_tool_result(content):
        return row_id, False
    prompt = message_text_from_content(content)
    return row_id, bool(prompt) and not prompt.strip().startswith("<task-notification>")


def claude_mtime_can_extend_event(event_name: str | None) -> bool:
    return event_name in {
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "PreCompact",
        "PostCompact",
        "SubagentStart",
    }


def claude_session_id_from_path(path: Path) -> str | None:
    match = re.search(
        r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
        path.name,
        flags=re.IGNORECASE,
    )
    return match.group(1) if match else None


def claude_transcript_event(
    row: dict[str, Any],
    *,
    session_id: str,
    timestamp: datetime,
    path: Path,
) -> HookEvent | None:
    row_type = row.get("type")
    cwd = _string_or_none(row.get("cwd"))

    if row_type == "user":
        if row.get("isMeta") is True:
            return None

        message = row.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if claude_content_has_tool_result(content) or row.get("toolUseResult") is not None:
            failed = claude_tool_result_failed(content, row.get("toolUseResult"))
            event_name = "PostToolUseFailure" if failed else "PostToolUse"
            return HookEvent(
                provider="claude",
                logged_at=timestamp,
                event_name=event_name,
                raw={
                    "hook_event_name": event_name,
                    "session_id": session_id,
                    "cwd": cwd,
                    "tool_response": row.get("toolUseResult") or content,
                    "tool_use_id": row.get("sourceToolAssistantUUID"),
                    "transcript_path": str(path),
                    "source": CLAUDE_TRANSCRIPT_PROVIDER,
                },
                session_id=session_id,
                cwd=cwd,
            )

        prompt = message_text_from_content(content)
        if not prompt:
            return None
        if prompt.strip().startswith("<task-notification>"):
            return None
        return HookEvent(
            provider="claude",
            logged_at=timestamp,
            event_name="UserPromptSubmit",
            raw={
                "hook_event_name": "UserPromptSubmit",
                "session_id": session_id,
                "cwd": cwd,
                "prompt": prompt,
                "transcript_path": str(path),
                "source": CLAUDE_TRANSCRIPT_PROVIDER,
            },
            session_id=session_id,
            cwd=cwd,
            message=prompt,
        )

    if row_type == "assistant":
        message = row.get("message")
        if not isinstance(message, dict):
            return None

        content = message.get("content")
        tool_use = first_claude_tool_use(content)
        if tool_use is not None:
            tool_name = _string_or_none(tool_use.get("name"))
            return HookEvent(
                provider="claude",
                logged_at=timestamp,
                event_name="PreToolUse",
                raw={
                    "hook_event_name": "PreToolUse",
                    "session_id": session_id,
                    "cwd": cwd,
                    "tool_name": tool_name,
                    "tool_input": tool_use.get("input"),
                    "tool_use_id": tool_use.get("id"),
                    "transcript_path": str(path),
                    "source": CLAUDE_TRANSCRIPT_PROVIDER,
                },
                session_id=session_id,
                cwd=cwd,
                tool_name=tool_name,
            )

        if message.get("stop_reason") == "end_turn":
            text = message_text_from_content(content)
            return HookEvent(
                provider="claude",
                logged_at=timestamp,
                event_name="Stop",
                raw={
                    "hook_event_name": "Stop",
                    "session_id": session_id,
                    "cwd": cwd,
                    "last_assistant_message": text,
                    "transcript_path": str(path),
                    "source": CLAUDE_TRANSCRIPT_PROVIDER,
                },
                session_id=session_id,
                cwd=cwd,
                message=text,
            )

    return None


def claude_content_has_tool_result(content: object) -> bool:
    if not isinstance(content, list):
        return False
    return any(
        isinstance(item, dict) and item.get("type") == "tool_result"
        for item in content
    )


def claude_tool_result_failed(content: object, tool_use_result: object) -> bool:
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "tool_result":
                if item.get("is_error") is True:
                    return True
                if _tool_response_looks_failed(item.get("content")):
                    return True
    return _tool_response_looks_failed(tool_use_result)


def first_claude_tool_use(content: object) -> dict[str, Any] | None:
    if not isinstance(content, list):
        return None
    for item in content:
        if isinstance(item, dict) and item.get("type") == "tool_use":
            return item
    return None


def message_text_from_content(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""

    parts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if isinstance(text, str):
            parts.append(text)
    return "\n".join(parts)


def _string_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def metadata_for_record(
    record: HookEvent,
    metadata_by_session: dict[str, StatusMetadata],
    metadata_by_status: dict[str, StatusMetadata],
) -> StatusMetadata:
    session_metadata = None
    if record.session_id:
        session_metadata = metadata_by_session.setdefault(
            f"{record.provider}:session:{record.session_id}",
            StatusMetadata(),
        )
        if not record.agent_id:
            update_metadata(session_metadata, record)

    status_metadata = metadata_by_status.setdefault(record.status_key, StatusMetadata())
    update_metadata(status_metadata, record)

    if session_metadata is None:
        return status_metadata
    return StatusMetadata(
        started_at=status_metadata.started_at or session_metadata.started_at,
        cwd=status_metadata.cwd or session_metadata.cwd,
        title=status_metadata.title or (session_metadata.title if not record.agent_id else None),
        origin=status_metadata.origin or session_metadata.origin,
    )


def update_metadata(metadata: StatusMetadata, record: HookEvent) -> None:
    if record.event_name == "SessionStart" and metadata.started_at is None:
        metadata.started_at = record.logged_at.timestamp()
    if record.cwd:
        metadata.cwd = record.cwd

    title = title_from_event(record)
    if title:
        metadata.title = title

    origin = record.origin or origin_label_from_payload(record.provider, record.raw)
    if origin:
        metadata.origin = origin


def _capped_detail(text: str | None) -> str | None:
    if not isinstance(text, str):
        return text
    stripped = text.strip()
    if len(stripped) <= DETAIL_TEXT_CAP:
        return stripped
    return stripped[: DETAIL_TEXT_CAP - 1] + "\u2026"


def _devin_persisted_label(record: HookEvent, work_id: str | None) -> str | None:
    """A replayed normalized Devin record has no ``tool_input`` or
    ``prompt`` left; the label it was persisted with is the name the row
    earned -- a sub-agent's title, a session's first prompt."""
    if record.provider != "devin" or not work_id:
        return None
    raw = record.raw
    if type(raw) is not dict or raw.get("provider_work_id") != work_id:
        return None
    label = raw.get("safe_label")
    if (
        type(label) is str
        and label
        and label != f"{provider_label('devin')} {work_id}"
        and label.isprintable()
        and len(label) <= MAX_SAFE_LABEL_LENGTH
    ):
        return label
    return None


def status_from_event(record: HookEvent, metadata: StatusMetadata | None = None) -> AgentStatus | None:
    from .lineage_adapters import hook_parent_links
    mode = mode_for_event(record)
    terminal_cause = ProviderTerminalCause.NONE
    if record.event_name == "StopFailure" and mode is AgentMode.BLOCKED_ERROR:
        terminal_cause = hook_stop_failure_outcome(record)[1]
    if mode is None:
        return None

    metadata = metadata or StatusMetadata(cwd=record.cwd)
    if should_ignore_record(record, metadata):
        return None

    if record.agent_id:
        short_id = record.agent_id[:8]
        fallback = f"{provider_label(record.provider)} agent {short_id}"
        display_name = _devin_persisted_label(record, record.agent_id) or display_name_for_record(
            record, metadata, f"agent {short_id}", fallback
        )
    elif record.session_id:
        short_id = record.session_id[:8]
        fallback = f"{provider_label(record.provider)} session {short_id}"
        display_name = display_name_for_record(record, metadata, short_id, fallback)
        if display_name == fallback:
            display_name = _devin_persisted_label(record, record.session_id) or fallback
    else:
        display_name = provider_label(record.provider)

    return AgentStatus(
        provider=record.provider,
        agent_id=record.status_key,
        display_name=display_name,
        mode=mode,
        updated_at=record.logged_at,
        event_name=record.event_name,
        session_id=record.session_id,
        cwd=metadata.cwd or record.cwd,
        started_at=metadata.started_at,
        session_title=metadata.title or _devin_persisted_label(record, record.agent_id or record.session_id),
        project=project_name(metadata.cwd or record.cwd),
        tool_name=record.tool_name,
        message=_capped_detail(record.message),
        origin=record.origin or metadata.origin or origin_label_from_payload(record.provider, record.raw),
        parent_links=hook_parent_links(record),
        terminal_cause=terminal_cause,
    )


def mode_for_event(record: HookEvent) -> AgentMode | None:
    event = record.event_name
    raw = record.raw
    explicit_mode = explicit_mode_for_record(record)
    if explicit_mode is not None:
        return explicit_mode

    if raw.get("host_settles") is True:
        return AgentMode.WORKING
    if event == "StopFailure":
        lifecycle, _cause = hook_stop_failure_outcome(record)
        return AgentMode.BLOCKED_ERROR if lifecycle is WorkLifecycle.FAILED else AgentMode.ENDED_UNCONFIRMED
    if event in {"PermissionDenied", "PostToolUseFailure"}:
        # A tool failure the agent moved past.
        return AgentMode.WORKING
    if event == "PermissionRequest":
        return AgentMode.WAITING_FOR_INPUT
    if event == "Elicitation":
        # An MCP server's form or link, drawn by Claude mid tool call.
        return AgentMode.WAITING_FOR_INPUT
    if event == "ElicitationResult":
        return AgentMode.WORKING
    if notification_requests_input(record):
        # Asks by name, whatever their words ("…your message is waiting").
        return AgentMode.WAITING_FOR_INPUT
    if event == "Notification":
        if record.provider == "claude":
            from .claude_activity import activity_update

            update = activity_update(record)
            if update is not None and update.kind == "quota":
                return None
        notification_type = str(raw.get("notification_type", "")).strip().lower()
        message = str(raw.get("message", "")).strip().lower()
        text = " ".join(
            str(raw.get(key, ""))
            for key in ("notification_type", "message")
        ).lower()
        if notification_text_indicates_completion(notification_type, message):
            return AgentMode.COMPLETED
        if notification_text_indicates_input_needed(text):
            return AgentMode.WAITING_FOR_INPUT
        return AgentMode.WORKING
    if event == "PreToolUse":
        return AgentMode.TOOL_RUNNING
    if event == "PostToolUse":
        return AgentMode.WORKING
    if event in {"UserPromptSubmit", "ActivityProgress", "PreCompact", "PostCompact", "SubagentStart"}:
        return AgentMode.WORKING
    if event == "SubagentStop":
        # A finished sub-agent can't be answered -- mapping its often
        # question-shaped report to an ask left a phantom "Needs You".
        return AgentMode.COMPLETED
    if event == "Stop":
        if _assistant_message_asks_question(raw.get("last_assistant_message")):
            return AgentMode.WAITING_FOR_INPUT
        if record.provider == "claude" and running_background_tasks(raw):
            # The turn ended with a shell job, a monitor or a background
            # subagent still in flight: the session is paused until that
            # work wakes it, not done. A later Stop with nothing in flight
            # completes it (provider_adapters._STOP_BACKGROUND).
            return AgentMode.LONG_TASK_PROGRESS
        return AgentMode.COMPLETED
    if event == "SessionEnd":
        return AgentMode.COMPLETED
    if event == "Interrupt":
        # The operator aborted the turn; the session is alive and waiting
        # for the next prompt, exactly like a fresh SessionStart.
        return AgentMode.IDLE_READY
    if event == "SessionStart":
        return AgentMode.IDLE_READY
    return None


def explicit_mode_for_record(record: HookEvent) -> AgentMode | None:
    raw = record.raw
    for key in ("sidepulse_status", "sidepulse_mode"):
        mode = explicit_mode_from_value(raw.get(key))
        if mode is not None:
            return mode

    return explicit_mode_from_message(
        raw.get("last_assistant_message") or raw.get("message")
    )


#: Notification types that mean "waiting on the owner" by name, whatever
#: their words: an MCP server's form or link dialog (Claude Code's
#: ``elicitation_dialog`` / ``elicitation_url_dialog``) and a dialog of
#: Claude's own -- a background agent or teammate blocked on the owner, a
#: computer-use action to allow, a notice to acknowledge
#: (``agent_needs_input``).
INPUT_NOTIFICATION_TYPES = frozenset(
    {"elicitation_dialog", "elicitation_url_dialog", "agent_needs_input"}
)


def notification_requests_input(record: HookEvent) -> bool:
    """A Notification whose type alone says the agent waits on the owner."""
    if record.event_name != "Notification":
        return False
    raw = record.raw
    kind = raw.get("notification_type") or raw.get("notificationType") or ""
    return isinstance(kind, str) and kind.strip().lower() in INPUT_NOTIFICATION_TYPES


def notification_text_indicates_completion(notification_type: str, message: str) -> bool:
    text = f"{notification_type} {message}".strip()
    completion_phrases = (
        "turn complete",
        "turn completed",
        "task complete",
        "task completed",
        "completed successfully",
        "work complete",
        "work completed",
    )
    if any(phrase in text for phrase in completion_phrases):
        return True
    return notification_type == "idle_prompt" and message in {"done", "complete", "completed"}


def notification_text_indicates_input_needed(text: str) -> bool:
    return any(
        phrase in text
        for phrase in (
            "waiting for your input",
            "waiting for input",
            "needs your input",
            "needs input",
            "permission",
            "approval",
            "confirm",
        )
    )


def explicit_mode_from_value(value: object) -> AgentMode | None:
    if not isinstance(value, str):
        return None

    normalized = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
    return {
        "ask": AgentMode.WAITING_FOR_INPUT,
        "question": AgentMode.WAITING_FOR_INPUT,
        "waiting": AgentMode.WAITING_FOR_INPUT,
        "waiting_for_input": AgentMode.WAITING_FOR_INPUT,
        "input": AgentMode.WAITING_FOR_INPUT,
        "blocked": AgentMode.BLOCKED_ERROR,
        "error": AgentMode.BLOCKED_ERROR,
        "blocked_error": AgentMode.BLOCKED_ERROR,
        "working": AgentMode.WORKING,
        "tool_running": AgentMode.TOOL_RUNNING,
        "progress": AgentMode.LONG_TASK_PROGRESS,
        "long_task_progress": AgentMode.LONG_TASK_PROGRESS,
        "done": AgentMode.COMPLETED,
        "complete": AgentMode.COMPLETED,
        "completed": AgentMode.COMPLETED,
        "idle": AgentMode.IDLE_READY,
        "ready": AgentMode.IDLE_READY,
        "idle_ready": AgentMode.IDLE_READY,
    }.get(normalized)


def explicit_mode_from_message(message: object) -> AgentMode | None:
    if not isinstance(message, str):
        return None

    text = strip_markdown_code_blocks(message)
    patterns = (
        r"(?im)^\s*<!--\s*(?:sidepulse|agent[-_ ]monitor)\s*:\s*([a-z0-9_ -]+)\s*-->\s*$",
        r"(?im)^\s*<!--\s*(?:sidepulse|agent[-_ ]monitor)\s+(?:status|mode)\s*:\s*([a-z0-9_ -]+)\s*-->\s*$",
        r"(?im)^\s*\[(?:sidepulse|agent[-_ ]monitor)\s+(?:status|mode)\s*:\s*([a-z0-9_ -]+)\]\s*$",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            mode = explicit_mode_from_value(match.group(1))
            if mode is not None:
                return mode

    return None


def strip_markdown_code_blocks(text: str) -> str:
    return re.sub(r"```.*?```", "", text, flags=re.DOTALL)


def strip_markdown_inline_code(text: str) -> str:
    return re.sub(r"`[^`\n]*`", "", text)


def aggregate_status(
    statuses: tuple[AgentStatus, ...],
    stale_statuses: tuple[AgentStatus, ...] = (),
    *,
    quiet_subagents: bool = False,
) -> AggregateStatus:
    """The one mode and reason that stand for every status.

    The representative is the most urgent status of all of them, workers
    included, so a waiting sub-agent under a working main reads as Ask.
    ``quiet_subagents`` picks it among the main agents instead, and falls
    back to every status only when there is no main agent at all (the rule
    ``attention`` uses for the light), for a reader that must not call a
    quiet worker's wait the state of the whole fleet.
    """
    if not statuses:
        return AggregateStatus(
            mode=AgentMode.IDLE_READY,
            active_count=0,
            stale_count=len(stale_statuses),
            representative=None,
        )

    candidates = statuses
    if quiet_subagents:
        candidates = tuple(status for status in statuses if not status.is_subagent) or statuses
    representative = min(
        candidates,
        key=lambda status: (
            MODE_PRIORITY.get(status.mode, MODE_PRIORITY[AgentMode.UNKNOWN]),
            -status.updated_at.timestamp(),
        ),
    )

    return AggregateStatus(
        mode=representative.mode,
        # Main agents only: every Task worker once counted here
        # (38 reported against 3 real ones).
        active_count=sum(
            1
            for status in statuses
            if not status.is_subagent and status_counts_active(status)
        ),
        stale_count=len(stale_statuses),
        representative=representative,
    )


def with_quiet_subagents(snapshot: MonitorSnapshot) -> MonitorSnapshot:
    """The same snapshot with its aggregate led by the main agents.

    Every row stays; only ``aggregate`` is recomputed, so a legacy reader
    (``jrbar leds``, ``jrbar status``) can show a worker's wait only when
    sub-agent asks are on.
    """
    return replace(
        snapshot,
        aggregate=aggregate_status(
            snapshot.statuses, snapshot.stale_statuses, quiet_subagents=True
        ),
    )


def _status_merge_key(status: AgentStatus) -> tuple[int, datetime, bool, bool, str]:
    return (
        -status.priority,
        status.updated_at,
        status.mode != AgentMode.COMPLETED,
        status.event_name == "SessionEnd",
        status.event_name,
    )


def _merged_status_candidates(
    statuses: Iterable[AgentStatus],
    *,
    now: float | None = None,
    name_rows: Callable[..., dict[str, str]] | None = None,
) -> tuple[AgentStatus, ...]:
    merged: dict[str, AgentStatus] = {}
    links_by_id: dict[str, set] = {}
    titles_by_id = {}
    t3_bindings_by_id = {}
    from .lineage_adapters import resolve_hermes_key, resolve_openclaw_key

    statuses = tuple(statuses)
    grok_children = {link.child for status in statuses for link in status.parent_links
                     if link.child.startswith("grok:agent:") and link.parent}
    for status in statuses:
        grok_agent = status.agent_id.replace("grok:session:", "grok:agent:", 1)
        if status.provider == "grok" and grok_agent in grok_children:
            status = replace(status, agent_id=grok_agent,
                             parent_links=tuple(replace(link, child=grok_agent) for link in status.parent_links if link.parent))
        resolver = {"openclaw": resolve_openclaw_key, "hermes": resolve_hermes_key}.get(status.provider)
        if resolver:
            status = replace(status, agent_id=resolver(status.agent_id) or status.agent_id,
                             parent_links=tuple(replace(link, child=resolver(link.child) or link.child,
                                                        parent=resolver(link.parent)) for link in status.parent_links))
        links_by_id.setdefault(status.agent_id, set()).update(status.parent_links)
        if status.t3_thread_id:
            t3_bindings_by_id.setdefault(status.agent_id, set()).add((status.t3_thread_id, status.t3_open_url))
        if status.session_title:
            previous_title = titles_by_id.get(status.agent_id)
            if previous_title is None or (status.origin or "").startswith("T3 Code"):
                titles_by_id[status.agent_id] = status
        if status.event_name == "LineageObserved":
            continue
        existing = merged.get(status.agent_id)
        failure_pair = existing is not None and AgentMode.BLOCKED_ERROR in {status.mode, existing.mode}
        newer_failure_state = failure_pair and status.updated_at > existing.updated_at
        same_failure_time = not failure_pair or status.updated_at == existing.updated_at
        if existing is None or newer_failure_state or (same_failure_time and _status_merge_key(status) > _status_merge_key(existing)):
            merged[status.agent_id] = status
    for agent_id, links in links_by_id.items():
        newest = {}
        for link in links:
            pair = (link.child, link.parent, link.harness)
            if pair not in newest or newest[pair].observed_at < link.observed_at:
                newest[pair] = link
        links = set(newest.values())
        links_by_id[agent_id] = links
        if agent_id.startswith("hermes:") and any(link.parent and ":session:" in link.parent for link in links):
            links_by_id[agent_id] = {link for link in links if link.parent and ":session:" in link.parent}
    result = []
    for agent_id in sorted(merged):
        status = merged[agent_id]
        titled = titles_by_id.get(agent_id, status)
        bindings = t3_bindings_by_id.get(agent_id, set())
        t3_thread, t3_url = next(iter(bindings)) if len(bindings) == 1 else (None, None)
        result.append(replace(status, session_title=titled.session_title, started_at=titled.started_at or status.started_at,
                              project=titled.project or status.project,
                              cwd=status.cwd or titled.cwd,
                              t3_thread_id=t3_thread, t3_open_url=t3_url,
                              parent_links=tuple(sorted(links_by_id[agent_id],
                                  key=lambda link: (link.harness, link.parent or "", link.observed_at)))))
    # Facts retain their provider title separately so future refreshes never
    # mistake a generated worker label for a task.
    from .core_projection import session_names
    names = (name_rows or session_names)(result, now=now)
    return tuple(replace(status, display_name=names[status.agent_id]) for status in result)


def _status_without_dismissed_ask(
    status: AgentStatus,
    requests_by_key: Mapping[RequestKey, CanonicalRequestTruth],
    dismissed: frozenset[tuple[str, int]],
) -> AgentStatus:
    """The row the person dismissed the ask of reads as quiet, not asking."""
    if not status.is_hard_ask:
        return status
    request = (
        requests_by_key.get(status.request_key) if status.request_key is not None else None
    )
    opened = (
        request_opened_epoch(request)
        if request is not None
        else status.updated_at.timestamp()
    )
    if ask_dismissal_key(status.agent_id, opened) in dismissed:
        return _replace_mode(status, AgentMode.IDLE_READY)
    return status


def status_is_unanswered_ask(status: AgentStatus) -> bool:
    """Whether this row is an ask that is still waiting on the person.

    Such a row is exempt from the silence and presence clocks that retire
    other work: only its own resolution, its session ending, or the person
    dismissing it takes it off the surfaces (``ask_lifetime``).
    """
    return not status.stale and status.is_hard_ask


def status_is_stale(
    status: AgentStatus,
    now: datetime,
    *,
    stale_after_seconds: float,
    tool_running_timeout_seconds: float,
    completed_visible_seconds: float,
    idle_visible_seconds: float,
) -> bool:
    # An integration that marks its own row stale (a last-known-good
    # projection) stays stale no matter how fresh the timestamp is.
    if status.stale:
        return True
    if status_is_unanswered_ask(status):
        return False
    age = bounded_age_seconds(now, status.updated_at)
    if status.mode == AgentMode.COMPLETED and completed_visible_seconds >= 0:
        return age > completed_visible_seconds
    if status.mode == AgentMode.IDLE_READY and idle_visible_seconds >= 0:
        return age > idle_visible_seconds
    return (
        age > stale_after_seconds
        or (
            status.mode == AgentMode.TOOL_RUNNING
            and tool_running_timeout_seconds > 0
            and age > tool_running_timeout_seconds
        )
    )


def status_for_snapshot(
    status: AgentStatus,
    now: datetime,
    *,
    post_tool_working_visible_seconds: float,
    session_is_live: Callable[[AgentStatus], bool] | None = None,
) -> AgentStatus:
    """The mode the snapshot should show, once silence is taken into account.

    ``session_is_live`` is the process registry's answer, and **it beats the
    silence timer**. The timer was the only evidence we had when this rule
    was written: hooks cannot report a kill, so a working session that went
    quiet past its window was probably a Ctrl-C nobody reported, and
    ``ENDED_UNCONFIRMED`` is the honest word for "probably over, nobody said
    so". But a long tool run legitimately says nothing for many minutes, and
    the registry now knows the difference: it can see the agent's process in
    the table. When it does, the session is not over -- it is working
    quietly -- and demoting it would call a live agent dead.

    The predicate is affirmative-only by contract (see
    ``ProcessSweeper.classify``): ``True`` means "this process was seen
    alive", and anything else means "nobody could vouch for it", which
    leaves the silence rule exactly as it was. That asymmetry is what keeps
    the fix this rule was protecting: a session whose process is gone, and
    which never sent a terminal event, still reads ended.
    """

    # LONG_TASK_PROGRESS included: else a hang there burned 1h awake.
    working_shaped = status.mode in (
        AgentMode.WORKING,
        AgentMode.TOOL_RUNNING,
        AgentMode.LONG_TASK_PROGRESS,
    )
    if working_shaped and post_tool_working_visible_seconds >= 0:
        if (
            status.event_name in ("PostToolUse", "PostToolUseFailure")
            and status.provider not in ACTIVE_SILENCE_SECONDS_BY_PROVIDER
        ):
            window = post_tool_working_visible_seconds
        else:
            window = active_silence_seconds_for(status.provider)
        if not is_recent(now, status.updated_at, window):
            if session_is_live is not None and session_is_live(status):
                # Liveness beats silence: still working, just quiet.
                return status
            # the provider never confirmed an ending
            return _replace_mode(status, AgentMode.ENDED_UNCONFIRMED)
    return status


def agent_status_from_dict(data: object) -> AgentStatus | None:
    if not isinstance(data, dict):
        return None
    try:
        provider = str(data["provider"])
        agent_id = str(data["agent_id"])
        session_id = _string_or_none(data.get("session_id"))
        cwd = _string_or_none(data.get("cwd"))
        display_name = str(data["display_name"])
        if provider == "codex" and session_id:
            title = codex_session_title(session_id)
            if title:
                display_name = display_name_from_parts(
                    project_name(cwd),
                    title,
                    session_id[:8],
                    display_name,
                )

        mode = AgentMode(str(data["mode"]))
        updated_at = parse_datetime(data["updated_at"])
        return AgentStatus(
            provider=provider,
            agent_id=agent_id,
            display_name=display_name,
            mode=mode,
            updated_at=updated_at,
            event_name=str(data["event_name"]),
            session_id=session_id,
            cwd=cwd,
            session_title=_string_or_none(data.get("session_title")),
            started_at=data.get("started_at") if type(data.get("started_at")) in (int, float) else None,
            project=_string_or_none(data.get("project")) or project_name(cwd),
            tool_name=_string_or_none(data.get("tool_name")),
            message=_string_or_none(data.get("message")),
            origin=_string_or_none(data.get("origin")),
            stale=bool(data.get("stale", False)),
            quota_working=False if data.get("quota_working") is False else None,
        )
    except Exception:
        return None


def track_pending_permissions(
    record: HookEvent,
    pending_permissions_by_key: dict[str, set[str]],
) -> None:
    signature = permission_signature(record)
    if record.event_name == "PermissionRequest" and signature:
        pending_permissions_by_key.setdefault(record.status_key, set()).add(signature)
        return

    if record.event_name == "PostToolUse" and signature:
        pending = pending_permissions_by_key.get(record.status_key)
        if pending is not None:
            pending.discard(signature)
            if not pending:
                pending_permissions_by_key.pop(record.status_key, None)
        return

    if record.event_name in {"Stop", "SessionEnd", "UserPromptSubmit"}:
        pending_permissions_by_key.pop(record.status_key, None)


def permission_signature(record: HookEvent) -> str | None:
    raw = record.raw
    tool_name = _string_or_none(raw.get("tool_name")) or record.tool_name
    tool_input = raw.get("tool_input")
    if not isinstance(tool_input, dict):
        return None

    command = _string_or_none(tool_input.get("command"))
    if command:
        return f"{tool_name or ''}\0{command}"

    return None


def _restate_overlay(overlays: dict, status: AgentStatus) -> None:
    """Give the overlay a session already has its newest word. A compaction
    in the middle of a turn carries no work fact to land an overlay on (it
    changes no lifecycle), but it is still what the agent is doing, so the
    row says "compacting" until the turn's next event."""
    for key, overlay in overlays.items():
        if overlay.status.agent_id == status.agent_id:
            overlays[key] = replace(overlay, status=status)
            return


_WORKING_SHAPED_MODES = frozenset({AgentMode.WORKING, AgentMode.TOOL_RUNNING, AgentMode.LONG_TASK_PROGRESS})


def is_compaction_record(record: HookEvent) -> bool:
    """Compaction hooks and the Claude session restart after compaction."""
    return record.event_name in {"PreCompact", "PostCompact"} or (
        record.provider == "claude" and is_compaction_boundary(record)
    )


def is_background_wait(status: AgentStatus | None) -> bool:
    """A Claude session whose last turn ended with background work still in
    flight (``mode_for_event``): paused, waiting for that work to wake it."""
    return (
        status is not None
        and status.provider == "claude"
        and status.mode == AgentMode.LONG_TASK_PROGRESS
        and status.event_name == "Stop"
    )


def should_ignore_status_transition(
    previous: AgentStatus | None,
    current: AgentStatus,
    pending_permission_signatures: set[str],
    *,
    requests_input: bool = False,
    maintenance: bool = False,
) -> bool:
    # Compaction never starts a turn. In the middle of one it is the row's
    # current fact ("compacting"); on a session that was finished, idle or
    # waiting on the owner it changes nothing, and neither does the session
    # Claude restarts after compacting, whatever came before.
    if maintenance and (
        previous is None
        or previous.mode not in _WORKING_SHAPED_MODES
        or current.event_name == "SessionStart"
    ):
        return True

    # The idle nudge after a Stop is not news -- but a dialog that waits on
    # the owner (``requests_input``: a background agent blocked after the
    # turn ended) is, finished turn or not.
    if (
        previous is not None
        and (previous.mode == AgentMode.COMPLETED or is_background_wait(previous))
        and current.event_name == "Notification"
        and not requests_input
    ):
        return True

    return (
        previous is not None
        and previous.mode == AgentMode.WAITING_FOR_INPUT
        and previous.event_name == "PermissionRequest"
        and current.event_name != "PermissionRequest"
        and bool(pending_permission_signatures)
    )


def should_ignore_record(record: HookEvent, metadata: StatusMetadata) -> bool:
    if record.provider != "codex":
        return False

    raw = record.raw
    text = " ".join(
        part
        for part in (
            metadata.title,
            _string_or_none(raw.get("prompt")),
            _string_or_none(raw.get("message")),
            _string_or_none(raw.get("last_assistant_message")),
        )
        if part
    )
    return is_internal_prompt(text)


def read_recent_lines(path: Path, max_lines: int, *, max_bytes: int = RECENT_LINES_MAX_BYTES) -> list[str]:
    if max_lines <= 0 or max_bytes <= 1:
        return []

    chunk_size = 8192
    chunks: list[bytes] = []
    newline_count = 0
    # Reserve one byte to establish whether the tail begins at a line boundary.
    remaining = max_bytes - 1
    partial_first = False

    with path.open("rb") as handle:
        handle.seek(0, 2)
        position = handle.tell()
        while position > 0 and remaining > 0 and newline_count <= max_lines:
            read_size = min(chunk_size, position, remaining)
            position -= read_size
            handle.seek(position)
            chunk = handle.read(read_size)
            chunks.append(chunk)
            remaining -= read_size
            newline_count += chunk.count(b"\n")
        if position > 0:
            handle.seek(position - 1)
            partial_first = handle.read(1) != b"\n"

    data = b"".join(reversed(chunks))
    if partial_first:
        boundary = data.find(b"\n")
        data = data[boundary + 1:] if boundary >= 0 else b""
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[-max_lines:]


def _replace_stale(status: AgentStatus, stale: bool) -> AgentStatus:
    return status if status.stale == stale else replace(status, stale=stale)


def _replace_mode(status: AgentStatus, mode: AgentMode) -> AgentStatus:
    return status if status.mode == mode else replace(status, mode=mode)


def title_from_event(record: HookEvent) -> str | None:
    if record.provider == "codex" and not record.agent_id:
        title = codex_session_title(record.session_id)
        if title:
            return title

    if record.event_name != "UserPromptSubmit":
        return None
    return summarize_prompt(record.raw.get("prompt"))


def codex_session_title(session_id: str | None) -> str | None:
    if not session_id:
        return None
    return codex_session_titles().get(session_id)


def codex_session_titles(path: Path | None = None) -> dict[str, str]:
    index_path = path or codex_session_index_path()
    try:
        stat = index_path.stat()
    except OSError:
        return {}

    with _codex_session_index_lock:
        global _codex_session_index_cache
        cached = _codex_session_index_cache
        if (
            cached is not None
            and cached.path == index_path
            and cached.mtime == stat.st_mtime
            and cached.size == stat.st_size
        ):
            return cached.titles

        titles: dict[str, str] = {}
        for line in read_recent_lines(index_path, CODEX_SESSION_INDEX_MAX_LINES):
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue

            session_id = _string_or_none(row.get("id"))
            title = _string_or_none(row.get("thread_name"))
            if session_id and title:
                titles[session_id] = truncate_text(title.strip(), 72)

        _codex_session_index_cache = CachedCodexSessionIndex(
            path=index_path,
            mtime=stat.st_mtime,
            size=stat.st_size,
            titles=titles,
        )
        return titles


def codex_session_index_path() -> Path:
    return Path.home() / ".codex" / "session_index.jsonl"


def summarize_prompt(value: object, max_len: int = 72) -> str | None:
    if not isinstance(value, str):
        return None

    text = value.strip()
    if not text or text.startswith("<task-notification>"):
        return None

    marker = re.search(
        r"##\s+My request for [^:\n]+:\s*(.*)",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if marker:
        text = marker.group(1)

    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(
        r"(['\"])(?:~|/Users|/var|/private|/tmp)[^'\"]+\1",
        r"\1...\1",
        text,
    )
    text = re.sub(r"(?:~|/Users|/var|/private|/tmp)/[^\s,;)'\"`]+", "...", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"#+\s*", " ", text)
    # A pasted terminal transcript brings its tree lines and output marks.
    text = _TRANSCRIPT_GLYPHS.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    # ... and its speaker label, which names nobody's task.
    text = _SPEAKER_LABEL.sub("", text.lstrip(" -:")).strip(" -:\n\t")

    if not text:
        return None
    return truncate_text(text, max_len)


#: Box-drawing characters, and the marks Claude Code and Codex print in
#: front of a tool call and its output.
_TRANSCRIPT_GLYPHS = re.compile("[\u2500-\u257f\u23bf\u23fa\u25cf\u2022]+")
#: "User:" at the very start of a summary, in any case. One further into
#: the sentence is the person's own words and stays.
_SPEAKER_LABEL = re.compile(r"^user\s*:\s*", re.IGNORECASE)


def display_name_for_record(
    record: HookEvent,
    metadata: StatusMetadata,
    short_id: str,
    fallback: str,
) -> str:
    project = project_name(metadata.cwd or record.cwd)
    title = metadata.title

    return display_name_from_parts(project, title, short_id, fallback)


def display_name_from_parts(
    project: str | None,
    title: str | None,
    short_id: str,
    fallback: str,
) -> str:
    if project and title:
        if normalized_name_part(project) == normalized_name_part(title):
            return truncate_text(f"{title} ({short_id})", 96)
        return truncate_text(f"{project}: {title} ({short_id})", 96)
    if title:
        return truncate_text(f"{title} ({short_id})", 96)
    if project:
        return truncate_text(f"{project} ({short_id})", 96)
    return fallback


def normalized_name_part(text: str) -> str:
    return " ".join(text.replace("_", " ").replace("-", " ").split()).casefold()



def truncate_text(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    trimmed = text[: max_len - 1].rstrip()
    boundary = max(trimmed.rfind(" "), trimmed.rfind(","), trimmed.rfind(";"))
    if boundary >= max_len // 2:
        trimmed = trimmed[:boundary].rstrip()
    return f"{trimmed}..."


def _tool_response_looks_failed(response: object) -> bool:
    if isinstance(response, dict):
        if response.get("interrupted") is True:
            return True
        if response.get("success") is False:
            return True
        if response.get("exit_code") not in (None, 0):
            return True
        return False

    # A plain string is what a command printed, not a verdict on it: a test
    # run that logs a traceback and passes, or a log tailed for one, is not a
    # failed tool. Real failures arrive structured (``is_error``, ``success``,
    # ``exit_code``, ``interrupted``) or as the PostToolUseFailure event.
    return False


def _assistant_message_asks_question(message: object) -> bool:
    if not isinstance(message, str):
        return False

    text = strip_markdown_inline_code(strip_markdown_code_blocks(message))
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return False

    # Only the CLOSING lines: scanning deeper flagged summaries whose
    # bullets merely started with "how"/"what" -- the phantom ask.
    for line in reversed(lines[-3:]):
        if _assistant_status_line(line):
            continue
        if _assistant_line_asks_question(line):
            return True

    return False


def _assistant_status_line(line: str) -> bool:
    text = line.strip().lower()
    return text.startswith(
        (
            "* cogitated ",
            "* recap:",
            "※ recap:",
            "recap:",
        )
    )


def _assistant_line_asks_question(line: str) -> bool:
    text = line.strip()
    if not text:
        return False

    lowered = text.lower()
    if text.endswith(":"):
        return False
    if _assistant_line_is_casual_closing_question(lowered):
        return False
    if re.search(
        r"(?:^|[.!?]\s+)(?:want me to|need me to|should i|should we|do you want me to)\b",
        lowered,
    ):
        return True

    required_question_prefixes = (
        "which ",
        "what ",
        "where ",
        "when ",
        "who ",
        "why ",
        "how ",
        "can you ",
        "could you ",
        "please confirm",
        "please choose",
        "choose ",
        "need me to ",
        "want me to ",
        "should i ",
        "should we ",
        "do you want me to ",
    )
    if text.endswith("?"):
        return lowered.startswith(required_question_prefixes)

    return lowered.startswith(
        (
            "please confirm",
            "please choose",
            "choose ",
            "need me to ",
            "want me to ",
            "should i ",
            "should we ",
            "do you want me to ",
        )
    )


def _assistant_line_is_casual_closing_question(lowered: str) -> bool:
    return lowered.startswith(
        (
            "anything else",
            "any other",
            "all good",
            "need anything else",
            "want anything else",
            "anything you want",
            "anything you'd like",
            "anything else you want",
            "anything else you'd like",
        )
    )
