"""Pure canonical operator truth reduction for provider facts.

This module owns no clocks, I/O, provider adapters, controller state, or user
interface. Callers inject a validated clock sample and an already validated
provider fact batch. The reducer returns immutable, deterministic, bounded
operator truth and semantic edges.
"""

from __future__ import annotations

import math
import re
import time
from bisect import bisect_left
from collections.abc import Callable, Iterable, Mapping
from dataclasses import InitVar, dataclass, field, replace
from enum import Enum
from functools import total_ordering
from heapq import nsmallest
from itertools import chain
from types import MappingProxyType
from typing import Final

from .ask_lifetime import ASK_EXPIRES_UNANSWERED_SECONDS, ask_dismissal_key
from .capacity_types import SourceKey
from .claude_activity import ClaudeObservations
from .provider_contracts import DiagnosticIdentifier
from .provider_facts import (
    DEVIN_SUBAGENT_WORK_PREFIX,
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
    WorkKey,
    WorkLifecycle,
    _is_finite_nonnegative_number,
    compare_watermarks,
    request_key_from_payload,
    request_key_to_payload,
    safe_label_is_default,
    work_key_from_payload,
    work_key_to_payload,
)

MAX_CLOCK_DELTA_DIVERGENCE_SECONDS: Final = 5.0
TIMING_UNCERTAINTY_LEASE_SECONDS: Final = 3_600.0
# The presence horizon: something heard NOTHING for this long is history,
# not presence. It gates what the snapshot surfaces (menu rows, counts,
# LEDs, Screen Bar), which sources ELECT the globally-reported
# clock-continuity status, and the menu-bar title's counts. The catalog
# itself keeps entries until CANONICAL_WORK_RETENTION_SECONDS.
PRESENCE_HORIZON_SECONDS: Final = 3_600.0
# ACTIVE means HEARD FROM. Hooks die with the agent's process, so a
# killed session's work stays lifecycle-ACTIVE forever -- and every
# surface that read raw lifecycle said "1 working" long after the owner
# watched it finish. Four minutes of total hook+transcript silence is
# the line (transcript heartbeats keep long tool runs alive for
# claude/codex); a WAITING ask is exempt -- waiting on the OWNER is
# silence by design and must never expire into invisibility.
ACTIVE_SILENCE_SECONDS: Final = 240.0

# Providers whose hooks are SPARSE by design get a longer line. Hermes
# fires one pre_llm_call per turn and has no transcript heartbeats, so
# a flat four-minute window flipped it to "silent" mid-thought on any
# long turn -- the exact false-Completed upstream PR #20 fixed with
# per-provider expiry. Keyed by provider_id; absent means the default.
PROVIDER_ACTIVE_SILENCE_SECONDS: Final = {
    "hermes": 900.0,
}

_TERMINAL_WORK_LIFECYCLES: Final = frozenset(
    {WorkLifecycle.COMPLETED, WorkLifecycle.FAILED}
)
# ProviderEventName.SESSION_END.value -- the string, not the enum: the
# enum lives in provider_adapters, which this module must not import
# (adapters are upstream of the reducer).
_SESSION_END_EVENT: Final = "session_end"
# One-shot hooks can leave concurrently. A late Stop only fills in a recent
# teardown for the same turn. The teardown remains the ordering watermark.
TEARDOWN_STOP_GRACE_SECONDS: Final = 1.0
UNKNOWN_PROMPT_SEQUENCE: Final = -1


def active_silence_seconds_for(provider_id: str | None) -> float:
    return PROVIDER_ACTIVE_SILENCE_SECONDS.get(
        provider_id or "", ACTIVE_SILENCE_SECONDS
    )


def projection_now_epoch(state) -> float | None:
    """Wall-clock now, floored at the newest thing actually observed.

    Every age window in this app (silence, completed-recently, and the
    accessibility summaries) used ``state.last_clock.wall_epoch`` -- the
    moment of the LAST OBSERVED EVENT -- as "now". While an agent is
    chattering that reads like the real clock, but the instant
    everything goes quiet it FREEZES: the silence window is measured
    against a clock that stops advancing exactly when silence begins, so
    active_work_went_silent and completed_work_no_longer_recent can
    never come true. Reported live as "you ended, yet it still says
    agents are active and it's showing the claude colors going across"
    -- a finished turn held its completion sweep forever, because the
    only clock that could have retired it was that finished turn's own
    last event.

    This is provider-independent on purpose: the freeze had nothing to
    do with which agent went quiet, and every provider inherits the fix.
    Per-provider tuning stays where it belongs, in
    active_silence_seconds_for.

    The observed floor is kept so a machine whose wall clock sits behind
    the evidence (a restore after sleep, a clock stepped backwards) can
    never make work look YOUNGER than the events proving it happened.
    """
    observed = state.last_clock.wall_epoch if state.last_clock else None
    if observed is None:
        # Never observed a clock at all: no basis to age anything, and
        # the callers already read None as "leave it alone". The freeze
        # this fixes is a clock that EXISTS and stops advancing, not a
        # missing one.
        return None
    now = time.time()
    return observed if observed > now else now


def active_work_went_silent(work, now_epoch: float | None) -> bool:
    """True when an ACTIVE work has been unheard past its provider's line."""
    if work.lifecycle is not WorkLifecycle.ACTIVE or now_epoch is None:
        return False
    provider_id = getattr(
        getattr(work.key, "source_key", None), "provider_id", None
    )
    return (
        now_epoch - getattr(work, "observed_at_epoch", work.watermark.occurred_at_epoch)
        > active_silence_seconds_for(provider_id)
    )


# COMPLETED is a moment, not a state: "recently" has a clock in it.
# Without this line a finished session showed the done green (and the
# COMPLETED aggregate) until the presence horizon dropped the row -- up
# to an HOUR of "it's done!" for something the owner saw finish.
COMPLETED_RECENT_SECONDS: Final = 120.0

# The LIGHTS' own, shorter window: in an interactive session every
# assistant turn ends in a Stop, so a 120s whole-strip done-green after
# each turn read as "the strip is just green all the time." The strip
# gets a brief completion sweep; the menu rows, the title's unseen-done
# check, and the right-tip gauge keep carrying "something finished
# since you looked" for as long as that stays true.
COMPLETED_GLOW_SECONDS: Final = 20.0


def completed_work_no_longer_recent(work, now_epoch: float | None) -> bool:
    """True when a COMPLETED work finished past the recent window."""
    return (
        work.lifecycle is WorkLifecycle.COMPLETED
        and now_epoch is not None
        and now_epoch - getattr(work, "observed_at_epoch", work.watermark.occurred_at_epoch) > COMPLETED_RECENT_SECONDS
    )
TIMING_RECOVERY_CONFIRMATIONS: Final = 2
MAX_CANONICAL_WORKS: Final = 1_000
# A work whose newest event is older than a day is history, not state:
# without an age bound the catalog accumulated every session ever seen,
# and a days-old session with no Stop sat in the Agent Browser labeled
# "active" forever. Skipped while the reduction is clock-quarantined
# (discontinuity or future-dated facts) so a distrusted wall clock can
# never mass-expire live work.
CANONICAL_WORK_RETENTION_SECONDS: Final = 24 * 3_600.0
# There is deliberately no age limit on a live ask here. An ask the person
# has not answered stays LIVE until the agent settles it (its own events),
# its session ends, or the person dismisses it; ``ask_lifetime`` owns the
# two clocks that only mark it "may be stale" and, much later, archive it.
# A request used to be held at one hour (REQUEST_LIVE_GRACE_SECONDS), which
# is how an ask read "Ask" at 59 minutes and idle at 61.
MAX_CANONICAL_REQUESTS: Final = 1_000
ORDER_MARK_RETENTION_SECONDS: Final = 1_800
MAX_EVENTS_PER_REDUCTION: Final = 2_000
MAX_REDUCER_DIAGNOSTICS: Final = 16
MAX_REDUCER_DIAGNOSTIC_COUNT: Final = 2_000
MAX_CANONICAL_SOURCES: Final = 1_000

_STATE_SCHEMA_VERSION: Final = 1
_EVENT_SCHEMA_MAJOR: Final = 1
_EVENT_SCHEMA_MINOR: Final = 0
_OPAQUE_IDENTIFIER: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._~:-]*\Z")
_EVENT_FIELDS: Final = frozenset(
    {
        "version",
        "subject_kind",
        "subject_key",
        "transition_kind",
        "provider_watermark",
    }
)
_VERSION_FIELDS: Final = frozenset({"major", "minor"})
_WATERMARK_FIELDS: Final = frozenset(
    {
        "basis",
        "occurred_at_epoch",
        "event_token",
        "sequence",
        "tie_break_rank",
    }
)
_SOURCE_LOSS_HEALTH: Final = frozenset(
    {
        SourceHealth.UNAVAILABLE,
        SourceHealth.AUTH_REQUIRED,
        SourceHealth.ACCESS_DENIED,
        SourceHealth.RATE_LIMITED,
        SourceHealth.TIMED_OUT,
        SourceHealth.UNSUPPORTED,
    }
)


class OperatorStateValidationError(ValueError):
    """Canonical operator input failed closed at the pure boundary."""


def _source_sort_key(source: SourceKey) -> tuple[str, str, str, str]:
    return (
        source.provider_id,
        source.adapter_id,
        source.source_instance_id,
        source.capability_id,
    )


def _work_sort_key(key: WorkKey) -> tuple[tuple[str, str, str, str], str]:
    return (_source_sort_key(key.source_key), key.work_id.value)


def _request_sort_key(
    key: RequestKey,
) -> tuple[tuple[tuple[str, str, str, str], str], str]:
    return (_work_sort_key(key.work_key), key.request_id.value)


def _watermark_sort_key(
    watermark: ProviderWatermark,
) -> tuple[tuple[str, str, str, str], str, float, int, int, str]:
    return (
        _source_sort_key(watermark.source_key),
        watermark.basis.value,
        watermark.occurred_at_epoch,
        -1 if watermark.sequence is None else watermark.sequence,
        watermark.tie_break_rank,
        watermark.event_token.value,
    )


def _subject_sort_key(
    subject: WorkKey | RequestKey,
) -> tuple[object, ...]:
    if type(subject) is WorkKey:
        return (0, *_work_sort_key(subject))
    return (1, *_request_sort_key(subject))


class RequestPhase(str, Enum):
    LIVE_UNACKNOWLEDGED = "live_unacknowledged"
    LIVE_ACKNOWLEDGED = "live_acknowledged"
    STALE_HOLD = "stale_hold"
    RESOLVED = "resolved"
    UNKNOWN_EXPIRED = "unknown_expired"


class AcknowledgementEligibility(str, Enum):
    ELIGIBLE = "eligible"
    ALREADY_ACKNOWLEDGED = "already_acknowledged"
    STALE_HOLD = "stale_hold"
    RESOLVED = "resolved"
    NOT_ACTIONABLE = "not_actionable"


class InterruptionClass(str, Enum):
    ACTION_REQUIRED = "action_required"
    IMPORTANT_OUTCOME = "important_outcome"
    COURTESY = "courtesy"
    AMBIENT = "ambient"


class TransitionKind(str, Enum):
    BECAME_ACTIVE = "became_active"
    BECAME_IDLE = "became_idle"
    REQUEST_OPENED = "request_opened"
    REQUEST_RESOLVED = "request_resolved"
    COMPLETED = "completed"
    FAILED = "failed"
    SOURCE_DEGRADED = "source_degraded"
    SOURCE_RECOVERED = "source_recovered"


class InvalidationDomain(str, Enum):
    LIFECYCLE = "lifecycle"
    MAILBOX = "mailbox"
    COMPLETION = "completion"
    DELIVERY = "delivery"
    CAPACITY = "capacity"
    SOURCE_HEALTH = "source_health"


@total_ordering
@dataclass(frozen=True, slots=True)
class SemanticEventKey:
    subject_key: WorkKey | RequestKey
    transition_kind: TransitionKind
    provider_watermark: ProviderWatermark

    def __post_init__(self) -> None:
        if type(self.subject_key) not in {WorkKey, RequestKey}:
            raise OperatorStateValidationError("invalid semantic event key")
        source = (
            self.subject_key.source_key
            if type(self.subject_key) is WorkKey
            else self.subject_key.work_key.source_key
        )
        if not (
            type(self.transition_kind) is TransitionKind
            and type(self.provider_watermark) is ProviderWatermark
            and self.provider_watermark.source_key == source
        ):
            raise OperatorStateValidationError("invalid semantic event key")

    def _ordering_key(self) -> tuple[object, ...]:
        return (
            *_subject_sort_key(self.subject_key),
            self.transition_kind.value,
            *_watermark_sort_key(self.provider_watermark),
        )

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, SemanticEventKey):
            return NotImplemented
        return self._ordering_key() < other._ordering_key()


@dataclass(frozen=True, slots=True)
class CanonicalWorkTruth:
    key: WorkKey
    lifecycle: WorkLifecycle
    watermark: ProviderWatermark
    observation_authority: ObservationAuthority
    source_health: SourceHealth
    source_freshness: SourceFreshness
    next_actor: NextActor
    safe_label: str
    parent_key: WorkKey | None
    request_keys: tuple[RequestKey, ...]
    timing_uncertain: bool
    terminal_cause: ProviderTerminalCause = ProviderTerminalCause.NONE
    observed_at_epoch: float | None = None
    teardown_after: ProviderWatermark | None = None
    turn_started_at_epoch: float | None = None
    cursor_worker: bool = False
    # None means no prompt superseded an earlier turn. An unsequenced
    # superseding prompt uses UNKNOWN_PROMPT_SEQUENCE.
    superseding_prompt_sequence: int | None = None
    # The cloud door reported this turn, so it did not run on this Mac.
    cloud_ingested: bool = False

    def __post_init__(self) -> None:
        if type(self.watermark) is not ProviderWatermark:
            raise OperatorStateValidationError("invalid canonical work truth")
        observed = self.watermark.occurred_at_epoch if self.observed_at_epoch is None else self.observed_at_epoch
        if not _is_finite_nonnegative_number(observed):
            raise OperatorStateValidationError("invalid work observation time")
        object.__setattr__(self, "observed_at_epoch", float(observed))
        if not (
            type(self.key) is WorkKey
            and type(self.lifecycle) is WorkLifecycle
            and type(self.watermark) is ProviderWatermark
            and self.watermark.source_key == self.key.source_key
            and type(self.observation_authority) is ObservationAuthority
            and type(self.source_health) is SourceHealth
            and type(self.source_freshness) is SourceFreshness
            and type(self.next_actor) is NextActor
            and type(self.safe_label) is str
            and 1 <= len(self.safe_label) <= 128
            and self.safe_label.isprintable()
            and type(self.terminal_cause) is ProviderTerminalCause
            and type(self.timing_uncertain) is bool
            and type(self.cursor_worker) is bool
            and (not self.cursor_worker or self.key.source_key.provider_id == "cursor")
            and type(self.cloud_ingested) is bool
            and (
                self.superseding_prompt_sequence is None
                or (type(self.superseding_prompt_sequence) is int
                    and self.superseding_prompt_sequence >= UNKNOWN_PROMPT_SEQUENCE
                    and self.key.source_key.adapter_id == "hooks")
            )
            and type(self.request_keys) is tuple
            and all(type(key) is RequestKey and key.work_key == self.key for key in self.request_keys)
        ):
            raise OperatorStateValidationError("invalid canonical work truth")
        if self.parent_key is not None and (
            type(self.parent_key) is not WorkKey
            or self.parent_key.source_key != self.key.source_key
            or self.parent_key == self.key
        ):
            raise OperatorStateValidationError("invalid canonical work truth")
        if self.terminal_cause in {ProviderTerminalCause.CODEX_USAGE_LIMIT, ProviderTerminalCause.CLAUDE_RATE_LIMIT}:
            expected_provider = "codex" if self.terminal_cause is ProviderTerminalCause.CODEX_USAGE_LIMIT else "claude"
            if self.key.source_key.provider_id != expected_provider or self.lifecycle is not WorkLifecycle.FAILED or self.next_actor is not NextActor.NONE:
                raise OperatorStateValidationError("invalid canonical terminal cause")
        if self.terminal_cause is ProviderTerminalCause.CAPACITY_LIMIT and (
            self.lifecycle is not WorkLifecycle.FAILED or self.next_actor is not NextActor.NONE
        ):
            raise OperatorStateValidationError("invalid canonical terminal cause")
        request_keys = tuple(sorted(self.request_keys, key=_request_sort_key))
        if len(request_keys) != len(set(request_keys)):
            raise OperatorStateValidationError("invalid canonical work truth")
        object.__setattr__(self, "request_keys", request_keys)


@dataclass(frozen=True, slots=True)
class CanonicalRequestTruth:
    key: RequestKey
    phase: RequestPhase
    request_kind: RequestKind
    next_actor: NextActor
    watermark: ProviderWatermark
    source_freshness: SourceFreshness
    acknowledgement_eligibility: AcknowledgementEligibility
    semantic_event_key: SemanticEventKey
    opened_at_epoch: float | None
    eligible_elapsed_seconds: float
    _observation_authority: ObservationAuthority = field(
        default=ObservationAuthority.RESTORED_LAST_KNOWN,
        repr=False,
    )
    observed_at_epoch: float | None = None
    restored_episode: bool = False
    permission_transcript: PermissionTranscript | None = None
    quieted: bool = False
    #: Opened quiet because no person was expected to answer it. T3 Code's own
    #: pending request can still make it an alert.
    host_settles: bool = False

    def __post_init__(self) -> None:
        if type(self.watermark) is not ProviderWatermark:
            raise OperatorStateValidationError("invalid canonical request truth")
        observed = self.watermark.occurred_at_epoch if self.observed_at_epoch is None else self.observed_at_epoch
        if not _is_finite_nonnegative_number(observed):
            raise OperatorStateValidationError("invalid request observation time")
        object.__setattr__(self, "observed_at_epoch", float(observed))
        opened_valid = self.opened_at_epoch is None or _is_finite_nonnegative_number(
            self.opened_at_epoch
        )
        if not (
            type(self.key) is RequestKey
            and type(self.phase) is RequestPhase
            and type(self.request_kind) is RequestKind
            and type(self.next_actor) is NextActor
            and type(self.watermark) is ProviderWatermark
            and self.watermark.source_key == self.key.work_key.source_key
            and type(self.source_freshness) is SourceFreshness
            and type(self.acknowledgement_eligibility) is AcknowledgementEligibility
            and type(self.semantic_event_key) is SemanticEventKey
            and self.semantic_event_key.subject_key == self.key
            and opened_valid
            and _is_finite_nonnegative_number(self.eligible_elapsed_seconds)
            and type(self._observation_authority) is ObservationAuthority
            and (self.permission_transcript is None or type(self.permission_transcript) is PermissionTranscript)
            and type(self.quieted) is bool
            and type(self.host_settles) is bool
        ):
            raise OperatorStateValidationError("invalid canonical request truth")
        if self.opened_at_epoch is not None:
            object.__setattr__(self, "opened_at_epoch", float(self.opened_at_epoch))
        object.__setattr__(
            self,
            "eligible_elapsed_seconds",
            float(self.eligible_elapsed_seconds),
        )


@dataclass(frozen=True, slots=True)
class CanonicalOperatorEvent:
    key: SemanticEventKey
    subject_key: WorkKey | RequestKey
    kind: TransitionKind
    interruption_class: InterruptionClass
    occurred_at_epoch: float
    source_freshness: SourceFreshness
    terminal_cause: ProviderTerminalCause = ProviderTerminalCause.NONE
    began_at_epoch: float | None = None
    history_only: bool = False
    # The cloud door reported this turn, so it did not run on this Mac.
    cloud_ingested: bool = False

    def __post_init__(self) -> None:
        if not (
            type(self.key) is SemanticEventKey
            and type(self.subject_key) in {WorkKey, RequestKey}
            and self.key.subject_key == self.subject_key
            and type(self.kind) is TransitionKind
            and self.key.transition_kind is self.kind
            and type(self.interruption_class) is InterruptionClass
            and _is_finite_nonnegative_number(self.occurred_at_epoch)
            and type(self.terminal_cause) is ProviderTerminalCause
            and type(self.source_freshness) is SourceFreshness
        ):
            raise OperatorStateValidationError("invalid canonical operator event")
        if self.terminal_cause is not ProviderTerminalCause.NONE:
            if self.kind is not TransitionKind.FAILED or type(self.subject_key) is not WorkKey:
                raise OperatorStateValidationError("invalid event terminal cause")
            provider = self.subject_key.source_key.provider_id
            if ((self.terminal_cause is ProviderTerminalCause.CODEX_USAGE_LIMIT and provider != "codex")
                    or (self.terminal_cause is ProviderTerminalCause.CLAUDE_RATE_LIMIT and provider != "claude")):
                raise OperatorStateValidationError("invalid event terminal cause")
        object.__setattr__(self, "occurred_at_epoch", float(self.occurred_at_epoch))


@dataclass(frozen=True, order=True, slots=True)
class BootIdentifier:
    value: str

    def __post_init__(self) -> None:
        if not (
            type(self.value) is str
            and 1 <= len(self.value) <= 64
            and _OPAQUE_IDENTIFIER.fullmatch(self.value) is not None
        ):
            raise OperatorStateValidationError("invalid boot identifier")


@dataclass(frozen=True, slots=True)
class ClockSample:
    wall_epoch: float
    monotonic_seconds: float
    boot_id: BootIdentifier

    def __post_init__(self) -> None:
        if not (
            _is_finite_nonnegative_number(self.wall_epoch)
            and _is_finite_nonnegative_number(self.monotonic_seconds)
            and type(self.boot_id) is BootIdentifier
        ):
            raise OperatorStateValidationError("invalid clock sample")
        object.__setattr__(self, "wall_epoch", float(self.wall_epoch))
        object.__setattr__(self, "monotonic_seconds", float(self.monotonic_seconds))


class ClockContinuityStatus(str, Enum):
    STABLE = "stable"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True, slots=True)
class ClockContinuityState:
    status: ClockContinuityStatus
    uncertain_since_monotonic: float | None
    recovery_confirmations: int

    def __post_init__(self) -> None:
        since_valid = self.uncertain_since_monotonic is None or (
            _is_finite_nonnegative_number(self.uncertain_since_monotonic)
        )
        if not (
            type(self.status) is ClockContinuityStatus
            and since_valid
            and type(self.recovery_confirmations) is int
            and 0 <= self.recovery_confirmations <= TIMING_RECOVERY_CONFIRMATIONS
        ):
            raise OperatorStateValidationError("invalid clock continuity")
        if (
            self.status is ClockContinuityStatus.UNCERTAIN
            and self.uncertain_since_monotonic is None
        ) or (
            self.status is ClockContinuityStatus.STABLE
            and self.uncertain_since_monotonic is not None
        ):
            raise OperatorStateValidationError("invalid clock continuity")
        if self.uncertain_since_monotonic is not None:
            object.__setattr__(
                self,
                "uncertain_since_monotonic",
                float(self.uncertain_since_monotonic),
            )


@dataclass(frozen=True, order=True, slots=True)
class _SourceTimingState:
    source_key: SourceKey
    uncertain_since_monotonic: float
    recovery_confirmations: int

    def __post_init__(self) -> None:
        if not (
            type(self.source_key) is SourceKey
            and _is_finite_nonnegative_number(self.uncertain_since_monotonic)
            and type(self.recovery_confirmations) is int
            and 0 <= self.recovery_confirmations < TIMING_RECOVERY_CONFIRMATIONS
        ):
            raise OperatorStateValidationError("invalid source timing state")
        object.__setattr__(
            self,
            "uncertain_since_monotonic",
            float(self.uncertain_since_monotonic),
        )


@dataclass(frozen=True, slots=True)
class RetainedOrderMark:
    watermark: ProviderWatermark
    authority: ObservationAuthority
    observed_at_epoch: float

    def __post_init__(self) -> None:
        if not (type(self.watermark) is ProviderWatermark
                and type(self.authority) is ObservationAuthority
                and _is_finite_nonnegative_number(self.observed_at_epoch)):
            raise OperatorStateValidationError("invalid retained order mark")


@dataclass(frozen=True, slots=True)
class _OrderRows[K]:
    rows: tuple[tuple[K, RetainedOrderMark], ...]
    index: Mapping[K, RetainedOrderMark]
    oldest: float

    @classmethod
    def validated(cls, rows, key_type, limit, source_of, order):
        if type(rows) is not tuple or len(rows) > limit:
            raise OperatorStateValidationError("invalid ordering coverage")
        index = {}
        for row in rows:
            if not (type(row) is tuple and len(row) == 2 and type(row[0]) is key_type
                    and type(row[1]) is RetainedOrderMark
                    and row[1].watermark.source_key == source_of(row[0]) and row[0] not in index):
                raise OperatorStateValidationError("invalid ordering coverage")
            index[row[0]] = row[1]
        ordered = tuple(sorted(rows, key=lambda row: order(row[0])))
        return cls(
            rows if ordered == rows else ordered,
            MappingProxyType(index),
            min((mark.observed_at_epoch for mark in index.values()), default=math.inf),
        )


class _OrderEdits[K]:
    """A reduction borrows the validated table until the first edit."""

    def __init__(self, base: _OrderRows[K]) -> None:
        self.base = base
        self.index: MappingProxyType[K, RetainedOrderMark] | dict[K, RetainedOrderMark] = base.index
        self.changed: set[K] = set()

    def get(self, key: K) -> RetainedOrderMark | None:
        return self.index.get(key)

    def __contains__(self, key: K) -> bool:
        return key in self.index

    def __getitem__(self, key: K) -> RetainedOrderMark:
        return self.index[key]

    def _edit(self, key: K) -> dict[K, RetainedOrderMark]:
        if not self.changed:
            # ``dict(view)`` would hash every key again.
            self.index = self.index.copy()
        self.changed.add(key)
        assert isinstance(self.index, dict)
        return self.index

    def __setitem__(self, key: K, mark: RetainedOrderMark) -> None:
        source = key.work_key.source_key if type(key) is RequestKey else key.source_key if type(key) is WorkKey else key
        if mark.watermark.source_key != source:
            raise OperatorStateValidationError("invalid ordering coverage")
        self._edit(key)[key] = mark

    def __delitem__(self, key: K) -> None:
        del self._edit(key)[key]

    def freeze(self, order: Callable[[K], tuple]) -> _OrderRows[K]:
        if not self.changed:
            return self.base
        # A hook usually inserts one mark and evicts one. Keep the sorted
        # order of the other rows without computing their sort keys again.
        if len(self.changed) <= 8:
            rows = list(self.base.rows)
            for key in self.changed:
                pos = bisect_left(rows, order(key), key=lambda row: order(row[0]))
                mark = self.index.get(key)
                if pos < len(rows) and rows[pos][0] == key:
                    if mark is None:
                        rows.pop(pos)
                    else:
                        rows[pos] = (key, mark)
                elif mark is not None:
                    rows.insert(pos, (key, mark))
        else:
            rows = sorted(self.index.items(), key=lambda row: order(row[0]))
        return _OrderRows(
            tuple(rows),
            MappingProxyType(self.index),
            min((mark.observed_at_epoch for mark in self.index.values()), default=math.inf),
        )


@dataclass(frozen=True, slots=True)
class _RestingWorks:
    """Works an ordinary batch does nothing to, and the limits of that.

    A resting work was last heard more than ORDER_MARK_RETENTION_SECONDS ago,
    has its order kept by its source's floor instead of a mark of its own, and
    has no request and no timing doubt. The reducer's passes over every work
    find nothing to do for it while ``rest_through`` holds. When that does not
    hold the reducer passes over every work, as it always did. A clock that
    steps back quarantines every source, and that passes over them all too.

    A new pass, or a new rule in one, belongs in ``rest_through`` as well."""

    keys: frozenset[WorkKey]
    #: The others: what the short passes look at.
    awake: frozenset[WorkKey]
    oldest: float
    conditions: Mapping[SourceKey, frozenset[tuple[SourceHealth, SourceFreshness]]]
    #: The highest authority of a fresh resting work, for each source.
    authority: Mapping[SourceKey, ObservationAuthority]

    @classmethod
    def of(cls, works: Mapping[WorkKey, CanonicalWorkTruth], keys: frozenset[WorkKey]) -> _RestingWorks:
        conditions: dict[SourceKey, set] = {}
        authority: dict[SourceKey, ObservationAuthority] = {}
        oldest = math.inf
        for key in keys:
            work, source = works[key], key.source_key
            conditions.setdefault(source, set()).add((work.source_health, work.source_freshness))
            oldest = min(oldest, work.observed_at_epoch)
            if work.source_freshness is SourceFreshness.FRESH:
                authority[source] = max(work.observation_authority, authority.get(source, work.observation_authority))
        return cls(keys, frozenset(key for key in works if key not in keys), oldest,
                   {source: frozenset(found) for source, found in conditions.items()}, authority)

    def rest_through(self, batch: ProviderFactBatch, clock: ClockSample) -> bool:
        """Whether this batch, now, leaves every resting work alone."""
        return (
            clock.wall_epoch - self.oldest <= CANONICAL_WORK_RETENTION_SECONDS
            and (batch.source_key not in self.conditions or (
                batch.source_freshness is SourceFreshness.FRESH
                and self.conditions[batch.source_key] == {(batch.source_health, SourceFreshness.FRESH)}
            ))
        )


@dataclass(frozen=True, slots=True)
class _ReducedTables:
    """Private indexes from validated rows keyed by the reducer."""

    works: Mapping[WorkKey, CanonicalWorkTruth]
    requests: Mapping[RequestKey, CanonicalRequestTruth]
    work_marks: _OrderRows[WorkKey]
    request_marks: _OrderRows[RequestKey]
    floors: _OrderRows[SourceKey]
    #: None until a reduction has passed over every work.
    resting: _RestingWorks | None = None


@dataclass(frozen=True, slots=True)
class CanonicalOperatorState:
    schema_version: int
    generation: int
    works: tuple[CanonicalWorkTruth, ...]
    requests: tuple[CanonicalRequestTruth, ...]
    source_watermarks: tuple[tuple[SourceKey, ProviderWatermark], ...]
    timing_uncertain_sources: tuple[SourceKey, ...]
    clock_continuity: ClockContinuityState
    last_clock: ClockSample | None
    _source_timing: tuple[_SourceTimingState, ...] = field(
        default=(),
        repr=False,
    )
    work_order_marks: tuple[tuple[WorkKey, RetainedOrderMark], ...] = ()
    request_order_marks: tuple[tuple[RequestKey, RetainedOrderMark], ...] = ()
    source_order_floors: tuple[tuple[SourceKey, RetainedOrderMark], ...] = ()
    claude_observations: ClaudeObservations = field(default_factory=ClaudeObservations)
    _reduced_tables: InitVar[_ReducedTables | None] = None
    _tables: _ReducedTables = field(init=False, compare=False, repr=False, metadata={"core_state": False})

    @property
    def works_by_key(self) -> Mapping[WorkKey, CanonicalWorkTruth]:
        return self._tables.works

    @property
    def requests_by_key(self) -> Mapping[RequestKey, CanonicalRequestTruth]:
        return self._tables.requests

    def __post_init__(self, _reduced_tables: _ReducedTables | None) -> None:
        if not (
            type(self.schema_version) is int
            and self.schema_version == _STATE_SCHEMA_VERSION
            and type(self.generation) is int
            and self.generation >= 0
            and (
                _reduced_tables is None
                or (
                    type(_reduced_tables) is _ReducedTables
                    and self.work_order_marks is _reduced_tables.work_marks.rows
                    and self.request_order_marks is _reduced_tables.request_marks.rows
                    and self.source_order_floors is _reduced_tables.floors.rows
                )
            )
            and type(self.works) is tuple
            and len(self.works) <= MAX_CANONICAL_WORKS
            and (_reduced_tables is not None or all(type(work) is CanonicalWorkTruth for work in self.works))
            and type(self.requests) is tuple
            and len(self.requests) <= MAX_CANONICAL_REQUESTS
            and (_reduced_tables is not None or all(type(request) is CanonicalRequestTruth for request in self.requests))
            and type(self.source_watermarks) is tuple
            and len(self.source_watermarks) <= MAX_CANONICAL_SOURCES
            and type(self.timing_uncertain_sources) is tuple
            and len(self.timing_uncertain_sources) <= MAX_CANONICAL_SOURCES
            and all(type(source) is SourceKey for source in self.timing_uncertain_sources)
            and type(self.clock_continuity) is ClockContinuityState
            and (self.last_clock is None or type(self.last_clock) is ClockSample)
            and type(self._source_timing) is tuple
            and len(self._source_timing) <= MAX_CANONICAL_SOURCES
            and all(type(item) is _SourceTimingState for item in self._source_timing)
        ):
            raise OperatorStateValidationError("invalid canonical operator state")

        if _reduced_tables is None:
            works = tuple(sorted(self.works, key=lambda item: _work_sort_key(item.key)))
            requests = tuple(sorted(self.requests, key=lambda item: _request_sort_key(item.key)))
            works_index = {work.key: work for work in works}
            requests_index = {request.key: request for request in requests}
            if len(works_index) != len(works) or len(requests_index) != len(requests):
                raise OperatorStateValidationError("invalid canonical operator state")
            _reduced_tables = _ReducedTables(
                MappingProxyType(works_index),
                MappingProxyType(requests_index),
                _OrderRows.validated(self.work_order_marks, WorkKey, MAX_CANONICAL_WORKS,
                                     lambda key: key.source_key, _work_sort_key),
                _OrderRows.validated(self.request_order_marks, RequestKey, MAX_CANONICAL_REQUESTS,
                                     lambda key: key.work_key.source_key, _request_sort_key),
                _OrderRows.validated(self.source_order_floors, SourceKey, MAX_CANONICAL_SOURCES,
                                     lambda key: key, _source_sort_key),
            )
            object.__setattr__(self, "works", works)
            object.__setattr__(self, "requests", requests)
        object.__setattr__(self, "_tables", _reduced_tables)

        source_watermarks: list[tuple[SourceKey, ProviderWatermark]] = []
        for item in self.source_watermarks:
            if not (
                type(item) is tuple
                and len(item) == 2
                and type(item[0]) is SourceKey
                and type(item[1]) is ProviderWatermark
                and item[1].source_key == item[0]
            ):
                raise OperatorStateValidationError("invalid canonical operator state")
            source_watermarks.append(item)
        source_watermarks.sort(key=lambda item: _source_sort_key(item[0]))
        if len({source for source, _ in source_watermarks}) != len(source_watermarks):
            raise OperatorStateValidationError("invalid canonical operator state")

        uncertain_sources = tuple(
            sorted(self.timing_uncertain_sources, key=_source_sort_key)
        )
        if len(set(uncertain_sources)) != len(uncertain_sources):
            raise OperatorStateValidationError("invalid canonical operator state")

        source_timing = tuple(
            sorted(self._source_timing, key=lambda item: _source_sort_key(item.source_key))
        )
        if len({item.source_key for item in source_timing}) != len(source_timing):
            raise OperatorStateValidationError("invalid canonical operator state")
        timing_by_source = {item.source_key: item for item in source_timing}
        if not timing_by_source and uncertain_sources:
            since = self.clock_continuity.uncertain_since_monotonic
            if since is None:
                raise OperatorStateValidationError("invalid canonical operator state")
            timing_by_source = {
                source: _SourceTimingState(
                    source,
                    since,
                    min(
                        self.clock_continuity.recovery_confirmations,
                        TIMING_RECOVERY_CONFIRMATIONS - 1,
                    ),
                )
                for source in uncertain_sources
            }
        if set(timing_by_source) != set(uncertain_sources):
            raise OperatorStateValidationError("invalid canonical operator state")

        object.__setattr__(self, "source_watermarks", tuple(source_watermarks))
        object.__setattr__(self, "timing_uncertain_sources", uncertain_sources)
        object.__setattr__(
            self,
            "_source_timing",
            tuple(timing_by_source[source] for source in uncertain_sources),
        )


@dataclass(frozen=True, slots=True)
class ReducerDiagnostic:
    identifier: DiagnosticIdentifier
    count: int = 1

    def __post_init__(self) -> None:
        if not (
            type(self.identifier) is DiagnosticIdentifier
            and type(self.count) is int
            and 1 <= self.count <= MAX_REDUCER_DIAGNOSTIC_COUNT
        ):
            raise OperatorStateValidationError("invalid reducer diagnostic")


@dataclass(frozen=True, slots=True)
class ReductionResult:
    state: CanonicalOperatorState
    events: tuple[CanonicalOperatorEvent, ...]
    invalidations: frozenset[InvalidationDomain]
    diagnostics: tuple[ReducerDiagnostic, ...]
    changed_works: frozenset[WorkKey] = field(default=frozenset(), compare=False, repr=False)

    def __post_init__(self) -> None:
        if not (
            type(self.state) is CanonicalOperatorState
            and type(self.events) is tuple
            and len(self.events) <= MAX_EVENTS_PER_REDUCTION
            and all(type(event) is CanonicalOperatorEvent for event in self.events)
            and type(self.invalidations) is frozenset
            and all(type(domain) is InvalidationDomain for domain in self.invalidations)
            and type(self.diagnostics) is tuple
            and len(self.diagnostics) <= MAX_REDUCER_DIAGNOSTICS
            and all(type(item) is ReducerDiagnostic for item in self.diagnostics)
        ):
            raise OperatorStateValidationError("invalid reduction result")


def empty_operator_state() -> CanonicalOperatorState:
    """Return the exact empty v1 canonical reducer state."""
    return CanonicalOperatorState(
        schema_version=_STATE_SCHEMA_VERSION,
        generation=0,
        works=(),
        requests=(),
        source_watermarks=(),
        timing_uncertain_sources=(),
        clock_continuity=ClockContinuityState(
            ClockContinuityStatus.STABLE,
            None,
            0,
        ),
        last_clock=None,
    )


def classify_operator_event(kind: TransitionKind) -> InterruptionClass:
    """Classify a semantic edge exactly once for downstream delivery policy."""
    if type(kind) is not TransitionKind:
        raise OperatorStateValidationError("invalid transition kind")
    if kind is TransitionKind.REQUEST_OPENED:
        return InterruptionClass.ACTION_REQUIRED
    if kind is TransitionKind.FAILED:
        return InterruptionClass.IMPORTANT_OUTCOME
    if kind in {TransitionKind.COMPLETED, TransitionKind.SOURCE_RECOVERED}:
        return InterruptionClass.COURTESY
    return InterruptionClass.AMBIENT


def _has_exact_fields(payload: dict[object, object], fields: frozenset[str]) -> bool:
    if len(payload) != len(fields):
        return False
    for key in payload:
        if type(key) is not str or key not in fields:
            return False
    return True


def semantic_event_key_to_payload(key: SemanticEventKey) -> dict[str, object]:
    """Encode one content-free semantic event identity into the exact v1 shape."""
    if type(key) is not SemanticEventKey:
        raise OperatorStateValidationError("invalid semantic event key")
    subject_kind = "work" if type(key.subject_key) is WorkKey else "request"
    subject_payload = (
        work_key_to_payload(key.subject_key)
        if type(key.subject_key) is WorkKey
        else request_key_to_payload(key.subject_key)
    )
    watermark = key.provider_watermark
    return {
        "version": {"major": _EVENT_SCHEMA_MAJOR, "minor": _EVENT_SCHEMA_MINOR},
        "subject_kind": subject_kind,
        "subject_key": subject_payload,
        "transition_kind": key.transition_kind.value,
        "provider_watermark": {
            "basis": watermark.basis.value,
            "occurred_at_epoch": watermark.occurred_at_epoch,
            "event_token": watermark.event_token.value,
            "sequence": watermark.sequence,
            "tie_break_rank": watermark.tie_break_rank,
        },
    }


def semantic_event_key_from_payload(payload: object) -> SemanticEventKey | None:
    """Decode only the exact built-in-dict v1 semantic event key shape."""
    if type(payload) is not dict or not _has_exact_fields(payload, _EVENT_FIELDS):
        return None
    version = payload["version"]
    if type(version) is not dict or not _has_exact_fields(version, _VERSION_FIELDS):
        return None
    if not (
        type(version["major"]) is int
        and type(version["minor"]) is int
        and version["major"] == _EVENT_SCHEMA_MAJOR
        and version["minor"] == _EVENT_SCHEMA_MINOR
    ):
        return None
    subject_kind = payload["subject_kind"]
    if type(subject_kind) is not str or subject_kind not in {"work", "request"}:
        return None
    subject = (
        work_key_from_payload(payload["subject_key"])
        if subject_kind == "work"
        else request_key_from_payload(payload["subject_key"])
    )
    if subject is None:
        return None
    transition_value = payload["transition_kind"]
    watermark_payload = payload["provider_watermark"]
    if not (
        type(transition_value) is str
        and type(watermark_payload) is dict
        and _has_exact_fields(watermark_payload, _WATERMARK_FIELDS)
    ):
        return None
    basis_value = watermark_payload["basis"]
    occurred_at = watermark_payload["occurred_at_epoch"]
    token_value = watermark_payload["event_token"]
    sequence = watermark_payload["sequence"]
    rank = watermark_payload["tie_break_rank"]
    if not (
        type(basis_value) is str
        and type(occurred_at) in {int, float}
        and type(token_value) is str
        and (sequence is None or type(sequence) is int)
        and type(rank) is int
    ):
        return None
    source = subject.source_key if type(subject) is WorkKey else subject.work_key.source_key
    try:
        watermark = ProviderWatermark(
            source,
            WatermarkBasis(basis_value),
            occurred_at,
            EventToken(token_value),
            sequence,
            rank,
        )
        return SemanticEventKey(
            subject,
            TransitionKind(transition_value),
            watermark,
        )
    except (ValueError, OperatorStateValidationError):
        return None


def _clock_discontinuous(previous: ClockSample | None, current: ClockSample) -> bool:
    if previous is None:
        return False
    if current.boot_id != previous.boot_id:
        return True
    monotonic_delta = current.monotonic_seconds - previous.monotonic_seconds
    wall_delta = current.wall_epoch - previous.wall_epoch
    # Wall AHEAD of monotonic is SLEEP, not distrust: macOS monotonic time
    # pauses while the machine sleeps, so every nap over the tolerance used
    # to read as a "discontinuity" and quarantined every source on wake.
    # The wall clock is exactly as trustworthy after a nap as before it.
    # Only backwards motion -- either clock running in reverse, or the wall
    # falling BEHIND monotonic (a wall clock stepped backwards) -- is
    # evidence the wall clock cannot be trusted for ordering.
    return (
        monotonic_delta < 0.0
        or wall_delta < 0.0
        or (monotonic_delta - wall_delta) > MAX_CLOCK_DELTA_DIVERGENCE_SECONDS
    )


def _future_dated(batch: ProviderFactBatch, clock: ClockSample) -> bool:
    latest_allowed = clock.wall_epoch + MAX_CLOCK_DELTA_DIVERGENCE_SECONDS
    if batch.observed_at_epoch > latest_allowed or batch.watermark.occurred_at_epoch > latest_allowed:
        return True
    return any(
        fact.watermark.occurred_at_epoch > latest_allowed
        for fact in (*batch.work_facts, *batch.request_facts)
    )


def _source_loss(batch: ProviderFactBatch) -> bool:
    return (
        batch.source_freshness
        not in {SourceFreshness.FRESH, SourceFreshness.RESTORED}
        or batch.source_health in _SOURCE_LOSS_HEALTH
    )


def _restored(batch: ProviderFactBatch) -> bool:
    return (
        batch.observation_authority is ObservationAuthority.RESTORED_LAST_KNOWN
        or batch.source_freshness is SourceFreshness.RESTORED
    )


def _codex_usage_limit_can_close_direct_work(
    existing: CanonicalWorkTruth | None,
    batch: ProviderFactBatch,
    fact: ProviderWorkFact,
) -> bool:
    """Allow one typed Codex transcript terminal to close older live direct work."""
    return (
        existing is not None
        and batch.source_key
        == SourceKey("codex", "hooks", "global", "live_agent_events")
        and batch.observation_authority is ObservationAuthority.FALLBACK_OBSERVATION
        and batch.request_facts == ()
        and len(batch.work_facts) == 1
        and fact.terminal_cause is ProviderTerminalCause.CODEX_USAGE_LIMIT
        and fact.has_codex_usage_limit_provenance
        and fact.lifecycle is WorkLifecycle.FAILED
        and fact.next_actor is NextActor.NONE
        and existing.observation_authority
        is ObservationAuthority.DIRECT_PROVIDER_OBSERVATION
        and existing.lifecycle in {WorkLifecycle.ACTIVE, WorkLifecycle.WAITING}
        and existing.source_freshness is SourceFreshness.FRESH
        and not existing.timing_uncertain
        and compare_watermarks(fact.watermark, existing.watermark)
        is WatermarkOrder.NEWER
    )


def _activity_can_resume_ended_work(
    existing: CanonicalWorkTruth | None, batch: ProviderFactBatch, fact: ProviderWorkFact,
) -> bool:
    """A newer transcript turn can resume a failed or interrupted session."""
    return (
        existing is not None
        and (
            existing.lifecycle is WorkLifecycle.FAILED
            or (existing.lifecycle is WorkLifecycle.UNKNOWN and existing.next_actor is NextActor.NONE)
        )
        and fact.lifecycle is WorkLifecycle.ACTIVE
        and fact.next_actor is NextActor.PROVIDER
        and batch.observation_authority is ObservationAuthority.FALLBACK_OBSERVATION
        and batch.source_health in {SourceHealth.HEALTHY, SourceHealth.PARTIAL}
        and batch.source_freshness is SourceFreshness.FRESH
        and len(batch.work_facts) == 1
        and all(request.state is ProviderRequestState.RESOLVED and request.key.work_key == fact.key
                for request in batch.request_facts)
        and fact.watermark.occurred_at_epoch > existing.watermark.occurred_at_epoch
        and compare_watermarks(fact.watermark, existing.watermark) is WatermarkOrder.NEWER
    )


def _timing_lease_expired(
    entry: _SourceTimingState,
    clock: ClockSample,
) -> bool:
    """True when the reason for this source's quarantine has expired.

    A timing quarantine is a statement about ONE event: the clock jumped, or a
    fact arrived dated in the future. `uncertain_since_monotonic` is re-stamped
    to now every time either recurs, so an entry that has carried the same
    stamp for a full lease is an entry whose cause has demonstrably not
    recurred for that long on a monotonic clock that never went backwards and
    never changed boot.

    This only ever RELAXES the corroboration a healthy, fresh, direct
    observation has to supply: past the lease one such batch is enough where
    two were required. It cannot release a source that is still losing --
    `_source_loss` is answered before this is asked -- so a source-loss hold
    still expires into "no longer known" rather than into "live".
    """
    return (
        clock.monotonic_seconds - entry.uncertain_since_monotonic
        >= TIMING_UNCERTAINTY_LEASE_SECONDS
    )


def _recovery_eligible(
    batch: ProviderFactBatch,
    retained: ProviderWatermark | None,
) -> bool:
    if not (
        batch.observation_authority
        >= ObservationAuthority.DIRECT_PROVIDER_OBSERVATION
        and batch.source_health is SourceHealth.HEALTHY
        and batch.source_freshness is SourceFreshness.FRESH
    ):
        return False
    return retained is None or compare_watermarks(batch.watermark, retained) in {
        WatermarkOrder.EQUAL,
        WatermarkOrder.NEWER,
    }


def _known_sources(previous: CanonicalOperatorState) -> set[SourceKey]:
    sources = {source for source, _ in previous.source_watermarks}
    sources.update(work.key.source_key for work in previous.works)
    sources.update(request.key.work_key.source_key for request in previous.requests)
    return sources


@dataclass(frozen=True, slots=True)
class _ContinuityDecision:
    continuity: ClockContinuityState
    uncertain_sources: frozenset[SourceKey]
    source_timing: tuple[_SourceTimingState, ...]
    semantic_allowed: bool
    metadata_allowed: bool
    clock_quarantine: bool


def _continuity_from_source_timing(
    source_timing: dict[SourceKey, _SourceTimingState],
    *,
    stable_confirmations: int = 0,
    live_sources: frozenset[SourceKey] | None = None,
) -> ClockContinuityState:
    # The GLOBAL report is elected only by sources that can still speak.
    # A quiescent source's timing entry (a dead session's) keeps its
    # per-source gating but must not pin the whole system "uncertain,
    # 0 confirmations" for the full hour lease after every wake -- live
    # sources recover in two batches and their entries are deleted, so
    # the old max() only ever surfaced the dead sources' zeros.
    driving = (
        source_timing
        if live_sources is None
        else {
            source: entry
            for source, entry in source_timing.items()
            if source in live_sources
        }
    )
    if not driving:
        return ClockContinuityState(
            ClockContinuityStatus.STABLE,
            None,
            stable_confirmations,
        )
    return ClockContinuityState(
        ClockContinuityStatus.UNCERTAIN,
        min(item.uncertain_since_monotonic for item in driving.values()),
        max(item.recovery_confirmations for item in driving.values()),
    )


def _continuity_decision(
    source_timing: dict[SourceKey, _SourceTimingState],
    *,
    semantic_allowed: bool,
    metadata_allowed: bool,
    clock_quarantine: bool,
    stable_confirmations: int = 0,
    live_sources: frozenset[SourceKey] | None = None,
) -> _ContinuityDecision:
    ordered_timing = tuple(
        source_timing[source]
        for source in sorted(source_timing, key=_source_sort_key)
    )
    return _ContinuityDecision(
        continuity=_continuity_from_source_timing(
            source_timing,
            stable_confirmations=stable_confirmations,
            live_sources=live_sources,
        ),
        uncertain_sources=frozenset(source_timing),
        source_timing=ordered_timing,
        semantic_allowed=semantic_allowed,
        metadata_allowed=metadata_allowed,
        clock_quarantine=clock_quarantine,
    )


def _determine_continuity(
    previous: CanonicalOperatorState,
    batch: ProviderFactBatch,
    clock: ClockSample,
    retained_watermark: ProviderWatermark | None,
    diagnostics: dict[str, int],
    *,
    _startup_replay: bool,
) -> _ContinuityDecision:
    source_timing = {item.source_key: item for item in previous._source_timing}
    discontinuous = _clock_discontinuous(previous.last_clock, clock)
    if discontinuous:
        affected = _known_sources(previous) | {batch.source_key}
        source_timing = {
            source: _SourceTimingState(source, clock.monotonic_seconds, 0)
            for source in affected
        }
    # Only quarantined sources can drive the global continuity report.
    # Check retained arrival stamps for those whose provider clock is old.
    live_sources = {batch.source_key}
    stale_sources = set()
    if source_timing:
        for source, watermark in previous.source_watermarks:
            if source not in source_timing or source == batch.source_key:
                continue
            if clock.wall_epoch - watermark.occurred_at_epoch <= PRESENCE_HORIZON_SECONDS:
                live_sources.add(source)
            else:
                stale_sources.add(source)
    if stale_sources:
        for _, mark in chain(
            previous.work_order_marks, previous.request_order_marks, previous.source_order_floors
        ):
            source = mark.watermark.source_key
            if source in stale_sources and clock.wall_epoch - mark.observed_at_epoch <= PRESENCE_HORIZON_SECONDS:
                live_sources.add(source)
                stale_sources.remove(source)
                if not stale_sources:
                    break
    live_sources = frozenset(live_sources)

    if discontinuous:
        diagnostics["clock_discontinuity"] = 1
    if discontinuous or (_startup_replay and batch.source_key in source_timing):
        # The synced log can restore ordered history while the source is
        # quarantined. Only new observations can confirm clock recovery.
        return _continuity_decision(
            source_timing,
            live_sources=live_sources,
            semantic_allowed=_startup_replay,
            metadata_allowed=_startup_replay,
            clock_quarantine=True,
        )

    if _future_dated(batch, clock):
        source_timing[batch.source_key] = _SourceTimingState(
            batch.source_key,
            clock.monotonic_seconds,
            0,
        )
        diagnostics["future_fact_quarantined"] = 1
        return _continuity_decision(
            source_timing,
            live_sources=live_sources,
            semantic_allowed=False,
            metadata_allowed=False,
            clock_quarantine=True,
        )

    # Quiescent sources age out by lease on ANY reduction: the lease used
    # to be checked only when the quarantined source itself sent a batch,
    # so a source that never sends again (a dead session's) held its entry
    # -- and global clock continuity -- hostage forever after a restart.
    expired_quiescent = [
        source
        for source, entry in source_timing.items()
        if source != batch.source_key and _timing_lease_expired(entry, clock)
    ]
    if expired_quiescent:
        for source in expired_quiescent:
            del source_timing[source]
        diagnostics["timing_quarantine_lease_expired_quiescent"] = len(
            expired_quiescent
        )

    source_entry = source_timing.get(batch.source_key)
    if source_entry is None:
        if _restored(batch) or _source_loss(batch):
            source_timing[batch.source_key] = _SourceTimingState(
                batch.source_key,
                clock.monotonic_seconds,
                0,
            )
            return _continuity_decision(
                source_timing,
                semantic_allowed=_restored(batch),
                metadata_allowed=True,
                clock_quarantine=False,
            )
        return _continuity_decision(
            source_timing,
            live_sources=live_sources,
            semantic_allowed=True,
            metadata_allowed=True,
            clock_quarantine=False,
            stable_confirmations=(
                previous.clock_continuity.recovery_confirmations
                if not source_timing
                else 0
            ),
        )

    # None of the branches below clears the confirmations already earned. They
    # used to. That conflated "this batch does not confirm recovery" with "this
    # batch disproves it" -- and a non-confirming batch is routine: any hook
    # record without a request identity arrives `SourceFreshness.PARTIAL`, which
    # `_source_loss` reads as loss. Interleaved with clean ones it reset the
    # counter faster than the counter could climb, so `recovery_confirmations`
    # sat at 0 forever and no source ever left quarantine. Evidence AGAINST
    # continuity -- a clock jump, a future-dated fact -- re-stamps the entry at
    # zero above, which is where that belongs. The bar is still two
    # corroborating direct observations with no contrary evidence in between;
    # it is no longer two in a row with no routine partial in between, which is
    # a different requirement and was never the intended one.
    if _restored(batch):
        return _continuity_decision(
            source_timing,
            live_sources=live_sources,
            semantic_allowed=True,
            metadata_allowed=True,
            clock_quarantine=False,
        )
    if _source_loss(batch):
        # Deliberately ahead of the lease: a source that is still losing is not
        # a source whose quarantine has expired. The lease below only ever
        # releases one on the strength of a healthy, fresh, direct observation.
        # But "losing" by FRESHNESS alone -- an inert or partially-read record
        # -- carries no facts whose ordering could be distrusted and can never
        # satisfy _recovery_eligible (it is never FRESH), so it can neither
        # confirm recovery nor reach the lease below: a source whose whole
        # stream reads this way (antigravity's unknown_event records did)
        # held its quarantine -- and the global "uncertain" report -- for as
        # long as it kept talking. Freshness-only loss does not outlast a full
        # quiet lease; genuine health loss still does.
        if batch.source_health not in _SOURCE_LOSS_HEALTH and _timing_lease_expired(
            source_entry, clock
        ):
            del source_timing[batch.source_key]
            diagnostics["timing_quarantine_lease_expired"] = 1
        return _continuity_decision(
            source_timing,
            live_sources=live_sources,
            semantic_allowed=False,
            metadata_allowed=True,
            clock_quarantine=False,
            stable_confirmations=(
                TIMING_RECOVERY_CONFIRMATIONS if not source_timing else 0
            ),
        )
    if _timing_lease_expired(source_entry, clock):
        del source_timing[batch.source_key]
        diagnostics["timing_quarantine_lease_expired"] = 1
        return _continuity_decision(
            source_timing,
            live_sources=live_sources,
            semantic_allowed=True,
            metadata_allowed=True,
            clock_quarantine=False,
            stable_confirmations=(
                TIMING_RECOVERY_CONFIRMATIONS if not source_timing else 0
            ),
        )
    if not _recovery_eligible(batch, retained_watermark):
        return _continuity_decision(
            source_timing,
            live_sources=live_sources,
            semantic_allowed=False,
            metadata_allowed=False,
            clock_quarantine=False,
        )

    confirmations = source_entry.recovery_confirmations + 1
    allowed = confirmations >= TIMING_RECOVERY_CONFIRMATIONS
    if allowed:
        del source_timing[batch.source_key]
    else:
        source_timing[batch.source_key] = replace(
            source_entry,
            recovery_confirmations=confirmations,
        )
    return _continuity_decision(
        source_timing,
        semantic_allowed=allowed,
        metadata_allowed=allowed,
        clock_quarantine=False,
        stable_confirmations=(
            TIMING_RECOVERY_CONFIRMATIONS if allowed and not source_timing else 0
        ),
    )


def _floor_covers(floor: RetainedOrderMark | None, work: CanonicalWorkTruth) -> bool:
    return (
        floor is not None
        and floor.observed_at_epoch >= work.observed_at_epoch
        and floor.authority >= work.observation_authority
        and compare_watermarks(work.watermark, floor.watermark) is not WatermarkOrder.NEWER
    )


def _source_authority(
    works: Iterable[CanonicalWorkTruth],
    source: SourceKey,
) -> ObservationAuthority | None:
    authorities = [
        work.observation_authority
        for work in works
        if work.key.source_key == source
        and work.source_freshness is SourceFreshness.FRESH
        and not work.timing_uncertain
    ]
    return max(authorities) if authorities else None


def _is_degradation(current: SourceHealth, candidate: SourceHealth) -> bool:
    return current is SourceHealth.HEALTHY and candidate is not SourceHealth.HEALTHY


def stop_completes_recent_teardown(
    fact: ProviderWorkFact, work: CanonicalWorkTruth | None,
) -> bool:
    """Accept only a real Stop from the turn immediately before teardown."""
    return (
        fact.terminal_event == "stop"
        and work is not None
        and work.teardown_after is not None
        and abs(fact.watermark.occurred_at_epoch - work.watermark.occurred_at_epoch)
        <= TEARDOWN_STOP_GRACE_SECONDS
        and compare_watermarks(fact.watermark, work.teardown_after) is WatermarkOrder.NEWER
        # Across a prompt boundary wall stamps can put an old Stop after the
        # new prompt. Only provider sequence order can prove it belongs here.
        and (
            work.superseding_prompt_sequence is None
            or (fact.watermark.sequence is not None
                and 0 <= work.superseding_prompt_sequence < fact.watermark.sequence)
        )
    )


def _work_transition(
    previous: CanonicalWorkTruth | None,
    lifecycle: WorkLifecycle,
) -> TransitionKind | None:
    if previous is not None and previous.lifecycle is lifecycle:
        return None
    if lifecycle in {WorkLifecycle.ACTIVE, WorkLifecycle.WAITING}:
        return TransitionKind.BECAME_ACTIVE
    if lifecycle is WorkLifecycle.IDLE:
        return TransitionKind.BECAME_IDLE if previous is not None else None
    if lifecycle is WorkLifecycle.COMPLETED:
        return TransitionKind.COMPLETED
    if lifecycle is WorkLifecycle.FAILED:
        return TransitionKind.FAILED
    return None


def _event(
    subject: WorkKey | RequestKey,
    kind: TransitionKind,
    watermark: ProviderWatermark,
    freshness: SourceFreshness,
    *,
    terminal_cause: ProviderTerminalCause = ProviderTerminalCause.NONE,
    began_at_epoch: float | None = None,
) -> CanonicalOperatorEvent:
    key = SemanticEventKey(subject, kind, watermark)
    return CanonicalOperatorEvent(
        key,
        subject,
        kind,
        classify_operator_event(kind),
        watermark.occurred_at_epoch,
        freshness,
        terminal_cause,
        began_at_epoch,
    )


def _request_actionable(fact: ProviderRequestFact) -> bool:
    return fact.request_kind is not RequestKind.UNKNOWN and fact.next_actor is NextActor.USER


def select_live_request(requests):
    return min((request for request in requests if request is not None and request.phase.value.startswith("live")),
               key=lambda request: getattr(request, "quieted", False), default=None)


def _retained_request_is_live(request: CanonicalRequestTruth) -> bool:
    return (
        request.request_kind is not RequestKind.UNKNOWN
        and request.semantic_event_key.transition_kind is TransitionKind.REQUEST_OPENED
        and request.phase is not RequestPhase.RESOLVED
    )


def _request_eligibility(
    phase: RequestPhase,
    *,
    actionable: bool,
) -> AcknowledgementEligibility:
    if phase is RequestPhase.LIVE_UNACKNOWLEDGED:
        return (
            AcknowledgementEligibility.ELIGIBLE
            if actionable
            else AcknowledgementEligibility.NOT_ACTIONABLE
        )
    if phase is RequestPhase.LIVE_ACKNOWLEDGED:
        return AcknowledgementEligibility.ALREADY_ACKNOWLEDGED
    if phase is RequestPhase.STALE_HOLD:
        return AcknowledgementEligibility.STALE_HOLD
    if phase is RequestPhase.RESOLVED:
        return AcknowledgementEligibility.RESOLVED
    return AcknowledgementEligibility.NOT_ACTIONABLE


def _new_request_truth(
    fact: ProviderRequestFact,
    *,
    previous: CanonicalRequestTruth | None,
    source_freshness: SourceFreshness,
    restored: bool,
    acknowledged: bool,
    replay_observed_at: float | None = None,
    clock: ClockSample,
    observation_authority: ObservationAuthority,
) -> tuple[CanonicalRequestTruth, TransitionKind | None]:
    transition: TransitionKind | None = None
    if fact.state is ProviderRequestState.RESOLVED:
        phase = RequestPhase.RESOLVED
        transition = (
            TransitionKind.REQUEST_RESOLVED
            if previous is not None and previous.phase is not RequestPhase.RESOLVED
            else None
        )
        semantic_key = SemanticEventKey(
            fact.key,
            TransitionKind.REQUEST_RESOLVED,
            fact.watermark,
        )
        opened_at = previous.opened_at_epoch if previous is not None else None
        eligible = previous.eligible_elapsed_seconds if previous is not None else 0.0
    elif fact.state is ProviderRequestState.UNKNOWN or not _request_actionable(fact):
        phase = RequestPhase.UNKNOWN_EXPIRED
        semantic_key = (
            previous.semantic_event_key
            if previous is not None
            else SemanticEventKey(
                fact.key,
                TransitionKind.REQUEST_OPENED,
                fact.watermark,
            )
        )
        opened_at = previous.opened_at_epoch if previous is not None else None
        eligible = previous.eligible_elapsed_seconds if previous is not None else 0.0
    else:
        # STALE_HOLD is a held ask, not a dead one: a fresh fact about it
        # is the source proving the session is still out there, so the
        # ask reopens with a new clock rather than staying held on the
        # strength of the timestamp it was first seen with.
        reopening = previous is None or previous.quieted or previous.phase in {
            RequestPhase.RESOLVED,
            RequestPhase.UNKNOWN_EXPIRED,
            RequestPhase.STALE_HOLD,
        }
        if previous is not None and previous.restored_episode and previous.phase is RequestPhase.STALE_HOLD:
            reopening = False
        if restored or source_freshness is not SourceFreshness.FRESH:
            phase = RequestPhase.STALE_HOLD
        else:
            phase = (
                RequestPhase.LIVE_ACKNOWLEDGED
                if acknowledged
                else RequestPhase.LIVE_UNACKNOWLEDGED
            )
        if reopening:
            semantic_key = SemanticEventKey(
                fact.key,
                TransitionKind.REQUEST_OPENED,
                fact.watermark,
            )
            opened_at = fact.watermark.occurred_at_epoch if replay_observed_at is None else replay_observed_at
            eligible = (
                max(0.0, clock.wall_epoch - opened_at)
                if phase is RequestPhase.LIVE_UNACKNOWLEDGED
                else 0.0
            )
            if not restored and not fact.host_settles and phase in {
                RequestPhase.LIVE_UNACKNOWLEDGED,
                RequestPhase.LIVE_ACKNOWLEDGED,
            }:
                transition = TransitionKind.REQUEST_OPENED
        else:
            semantic_key = previous.semantic_event_key
            opened_at = previous.opened_at_epoch
            eligible = previous.eligible_elapsed_seconds

    transcript = fact.permission_transcript
    if transcript and previous and _retained_request_is_live(previous) and previous.permission_transcript:
        prompts = (*previous.permission_transcript.prompts, *transcript.prompts)
        transcript = replace(transcript, prompts=tuple(dict.fromkeys(prompts))[:64])
    return (
        CanonicalRequestTruth(
            key=fact.key,
            phase=phase,
            request_kind=fact.request_kind,
            next_actor=fact.next_actor,
            watermark=fact.watermark,
            source_freshness=source_freshness,
            acknowledgement_eligibility=_request_eligibility(
                phase,
                actionable=_request_actionable(fact),
            ),
            semantic_event_key=semantic_key,
            opened_at_epoch=opened_at,
            eligible_elapsed_seconds=eligible,
            _observation_authority=observation_authority,
            observed_at_epoch=replay_observed_at,
            restored_episode=(
                previous is not None and previous.restored_episode
                and semantic_key == previous.semantic_event_key
            ),
            permission_transcript=transcript,
            quieted=fact.host_settles,
            host_settles=fact.host_settles,
        ),
        transition,
    )


def _parent_cycles(works: Mapping[WorkKey, CanonicalWorkTruth], origins: Iterable[WorkKey]) -> set[WorkKey]:
    """The works in a parent loop that can be reached from ``origins``."""
    cycle_members: set[WorkKey] = set()
    walked: set[WorkKey] = set()
    for origin in origins:
        positions: dict[WorkKey, int] = {}
        path: list[WorkKey] = []
        current: WorkKey | None = origin
        while current is not None and current not in walked and current in works:
            if current in positions:
                cycle_members.update(path[positions[current] :])
                break
            positions[current] = len(path)
            path.append(current)
            current = works[current].parent_key
        walked.update(path)
    return cycle_members


def without_parent_cycles(state: CanonicalOperatorState) -> CanonicalOperatorState:
    """Clear loops from a restored state: the reducer expects none in the
    state it is given, and looks only where a parent changed."""
    cycles = _parent_cycles(state.works_by_key, state.works_by_key)
    if not cycles:
        return state
    return replace(state, works=tuple(
        replace(work, parent_key=None) if work.key in cycles else work for work in state.works
    ))


def _diagnostic_tuple(items: dict[str, int]) -> tuple[ReducerDiagnostic, ...]:
    return tuple(
        ReducerDiagnostic(
            DiagnosticIdentifier(identifier),
            min(count, MAX_REDUCER_DIAGNOSTIC_COUNT),
        )
        for identifier, count in sorted(items.items())[:MAX_REDUCER_DIAGNOSTICS]
        if count > 0
    )


def _event_sort_key(event: CanonicalOperatorEvent) -> tuple[object, ...]:
    return event.key._ordering_key()


def _advance_elapsed(
    previous: CanonicalOperatorState,
    clock: ClockSample,
) -> float:
    if previous.last_clock is None:
        return 0.0
    if _clock_discontinuous(previous.last_clock, clock):
        return 0.0
    return max(0.0, clock.monotonic_seconds - previous.last_clock.monotonic_seconds)


def _source_freshness_for_request(
    request: CanonicalRequestTruth,
    works: dict[WorkKey, CanonicalWorkTruth],
    batch: ProviderFactBatch,
    metadata_applies: bool,
) -> SourceFreshness:
    work = works.get(request.key.work_key)
    if work is not None:
        return work.source_freshness
    if metadata_applies and request.key.work_key.source_key == batch.source_key:
        return batch.source_freshness
    return request.source_freshness


def _ordered_works(
    before: tuple[CanonicalWorkTruth, ...], works: Mapping[WorkKey, CanonicalWorkTruth], edited: set[WorkKey],
) -> tuple[CanonicalWorkTruth, ...]:
    """The works in canonical order, moving only what an edit moved."""
    if not edited:
        return before
    if len(edited) > 8:
        return tuple(works[key] for key in sorted(works, key=_work_sort_key))
    rows = list(before)
    for key in edited:
        pos = bisect_left(rows, _work_sort_key(key), key=lambda row: _work_sort_key(row.key))
        work = works.get(key)
        if pos < len(rows) and rows[pos].key == key:
            if work is None:
                rows.pop(pos)
            else:
                rows[pos] = work
        elif work is not None:
            rows.insert(pos, work)
    return tuple(rows)


def _next_resting(
    works: Mapping[WorkKey, CanonicalWorkTruth], resting: _RestingWorks | None, awake, edited: set[WorkKey],
    marks: _OrderEdits[WorkKey], floors: _OrderEdits[SourceKey], clock: ClockSample,
) -> _RestingWorks:
    """Who rests after this reduction. Resting ends when a batch names or
    edits the work. Only a work that was looked at can have come to rest,
    unless a floor moved: then every work is held against it again."""
    if floors.changed:
        resting = None
    keys = frozenset() if resting is None else resting.keys.difference(edited, awake)
    looked_at = works if resting is None else [key for key in awake | edited if key in works]
    now = keys.union(
        key for key in looked_at
        if key not in marks and not (work := works[key]).request_keys and not work.timing_uncertain
        and work.source_freshness in {SourceFreshness.FRESH, SourceFreshness.RESTORED}
        and clock.wall_epoch - work.observed_at_epoch > ORDER_MARK_RETENTION_SECONDS
        and _floor_covers(floors.get(key.source_key), work)
    )
    if resting is not None and now == resting.keys and resting.keys.isdisjoint(edited):
        # Only the set of the others can have moved: a new work, or one gone.
        others = frozenset(key for key in looked_at if key not in now)
        return resting if others == resting.awake else replace(resting, awake=others)
    return _RestingWorks.of(works, now)


def reduce_operator_state(
    previous: CanonicalOperatorState,
    batch: ProviderFactBatch,
    *,
    clock: ClockSample,
    acknowledged_requests: frozenset[RequestKey] = frozenset(),
    _replay: object = None,
    _startup_replay: bool = False,
) -> ReductionResult:
    """Reduce one provider batch into deterministic bounded canonical truth."""
    if type(previous) is not CanonicalOperatorState:
        raise OperatorStateValidationError("invalid operator state")
    if type(batch) is not ProviderFactBatch:
        raise OperatorStateValidationError("invalid provider fact batch")
    if type(clock) is not ClockSample:
        raise OperatorStateValidationError("invalid clock sample")
    if type(acknowledged_requests) is not frozenset or not all(
        type(key) is RequestKey for key in acknowledged_requests
    ):
        raise OperatorStateValidationError("invalid acknowledged requests")
    if len(acknowledged_requests) > MAX_CANONICAL_REQUESTS:
        raise OperatorStateValidationError("invalid acknowledged requests")

    if batch.unusable_hook:
        record_diagnostics = tuple(ReducerDiagnostic(item.identifier, item.count) for item in batch.diagnostics)
        return ReductionResult(previous, (), frozenset(), record_diagnostics)

    diagnostics: dict[str, int] = {}
    previous_works = previous.works_by_key
    works = previous_works
    edited: set[WorkKey] = set()

    def edit_works(key: WorkKey) -> dict[WorkKey, CanonicalWorkTruth]:
        nonlocal works
        if works is previous_works:
            works = previous_works.copy()
        assert isinstance(works, dict)
        edited.add(key)
        return works

    previous_requests = previous._tables.requests
    requests = previous_requests
    source_watermarks = dict(previous.source_watermarks)
    from .ipc import _admits_replay
    minted_replay = _admits_replay(_replay, batch.watermark)
    replay = _admits_replay(_replay, batch.watermark, now_epoch=clock.wall_epoch)
    replay_observed = _replay.observed_at_epoch if replay else None
    work_marks = _OrderEdits(previous._tables.work_marks)
    request_marks = _OrderEdits(previous._tables.request_marks)
    floors = _OrderEdits(previous._tables.floors)
    named_works = {fact.key for fact in batch.work_facts}
    resting = previous._tables.resting
    if resting is not None and not resting.rest_through(batch, clock):
        resting = None
    awake = previous_works.keys() if resting is None else resting.awake | (named_works & resting.keys)

    def works_to_check() -> list[tuple[WorkKey, CanonicalWorkTruth]]:
        """Every work, or while the resting ones rest, only the others."""
        if resting is None:
            return list(works.items())
        return [(key, works[key]) for key in awake | edited if key in works]

    checked_before = previous.works if resting is None else [previous_works[key] for key in awake]
    for work in checked_before:
        # A mark past its retention, already counted in the source's floor,
        # would be retired again below. Only a fact about that work reads it.
        if work.key not in work_marks and (
            work.key in named_works
            or clock.wall_epoch - work.observed_at_epoch <= ORDER_MARK_RETENTION_SECONDS
            or not _floor_covers(floors.get(work.key.source_key), work)
        ):
            work_marks[work.key] = RetainedOrderMark(work.watermark, work.observation_authority, work.observed_at_epoch)
    for request in previous.requests:
        if request.key not in request_marks:
            request_marks[request.key] = RetainedOrderMark(request.watermark, request._observation_authority, request.observed_at_epoch)
    retained_source_watermark = source_watermarks.get(batch.source_key)

    decision = _determine_continuity(
        previous,
        batch,
        clock,
        retained_source_watermark,
        diagnostics,
        _startup_replay=_startup_replay,
    )
    if resting is not None and (decision.clock_quarantine
                                or not resting.conditions.keys().isdisjoint(decision.uncertain_sources)):
        resting = None
    restored_batch = _restored(batch)
    batch_order = (
        WatermarkOrder.NEWER
        if retained_source_watermark is None
        else compare_watermarks(batch.watermark, retained_source_watermark)
    )
    replay_needs_coverage = replay and (
        retained_source_watermark is None or batch_order is WatermarkOrder.OLDER
    )
    work_source_authority = _source_authority(
        previous.works if resting is None else checked_before, batch.source_key)
    if resting is not None and (at_rest := resting.authority.get(batch.source_key)) is not None:
        work_source_authority = max(at_rest, work_source_authority or at_rest)
    request_source_authorities = [
        request._observation_authority
        for request in previous_requests.values()
        if request.key.work_key.source_key == batch.source_key
        and request.source_freshness is SourceFreshness.FRESH
    ]
    current_source_authority = max(
        (
            *(() if work_source_authority is None else (work_source_authority,)),
            *request_source_authorities,
        ),
        default=None,
    )
    if replay_needs_coverage:
        retained_authorities = [mark.authority for mark in chain(work_marks.index.values(), request_marks.index.values())
                                if mark.watermark.source_key == batch.source_key]
        retained_authorities.extend(work.observation_authority for work in previous.works
                                    if work.key not in work_marks and work.key.source_key == batch.source_key)
        if retained_authorities:
            current_source_authority = max(*retained_authorities, current_source_authority or retained_authorities[0])
        floor = floors.get(batch.source_key)
        if floor is not None:
            current_source_authority = max(floor.authority, current_source_authority or floor.authority)
    authority_blocked = (
        current_source_authority is not None
        and batch.observation_authority < current_source_authority
    )
    # The transcript can settle the exact earlier call even if a later hook
    # has already moved this source's watermark. It cannot open a request.
    transcript_resolution = None
    if (
        batch.source_key.provider_id in {"claude", "codex"}
        and batch.observation_authority is ObservationAuthority.FALLBACK_OBSERVATION
        and len(batch.request_facts) == 1
    ):
        (result,) = batch.request_facts
        request = previous_requests.get(result.key)
        request_mark = request_marks.get(result.key)
        if (
            result.state is ProviderRequestState.RESOLVED
            and result.request_kind is RequestKind.PERMISSION
            and request is not None
            and result.key.request_id.value.startswith("tool:")
            and request_mark is not None
            and (
                request_mark.authority is ObservationAuthority.DIRECT_PROVIDER_OBSERVATION
                or (
                    request_mark.authority is ObservationAuthority.RESTORED_LAST_KNOWN
                    and request.opened_at_epoch is not None
                )
            )
            and _retained_request_is_live(request)
            and result._transcript_admission == request.watermark
            and (not minted_replay or replay)
        ):
            transcript_resolution = result
    typed_terminal_exception = any(
        _activity_can_resume_ended_work(previous_works.get(fact.key), batch, fact)
        or _codex_usage_limit_can_close_direct_work(
            previous_works.get(fact.key),
            batch,
            fact,
        )
        for fact in batch.work_facts
    )
    semantic_allowed = decision.semantic_allowed and (
        replay
        or
        batch_order is WatermarkOrder.NEWER
        or (
            batch_order is WatermarkOrder.EQUAL
            and (
                restored_batch
                or decision.continuity.recovery_confirmations
                >= TIMING_RECOVERY_CONFIRMATIONS
            )
        )
    )
    if minted_replay and not replay:
        semantic_allowed = False
        diagnostics["replay_admission_expired"] = 1
    if authority_blocked and not typed_terminal_exception:
        semantic_allowed = False
        diagnostics["lower_authority_fact_ignored"] = 1
    elif batch_order is WatermarkOrder.OLDER:
        diagnostics["older_batch_ignored"] = 1

    metadata_applies = decision.metadata_allowed and batch_order in {
        WatermarkOrder.EQUAL,
        WatermarkOrder.NEWER,
    }
    if authority_blocked:
        metadata_applies = any(
            _is_degradation(work.source_health, batch.source_health)
            for _, work in works_to_check()
            if work.key.source_key == batch.source_key
        )

    health_events: list[CanonicalOperatorEvent] = []
    if metadata_applies:
        for key, work in works_to_check():
            if key.source_key != batch.source_key:
                continue
            old_health = work.source_health
            freshness = (
                work.source_freshness
                if authority_blocked and batch.source_freshness is SourceFreshness.FRESH
                else batch.source_freshness
            )
            # Every batch touches every work of its source; rebuild only the
            # ones whose health or freshness actually moves.
            if old_health is not batch.source_health or work.source_freshness is not freshness:
                edit_works(key)[key] = replace(
                    work,
                    source_health=batch.source_health,
                    source_freshness=freshness,
                )
            if old_health is SourceHealth.HEALTHY and batch.source_health is not SourceHealth.HEALTHY:
                health_events.append(
                    _event(
                        key,
                        TransitionKind.SOURCE_DEGRADED,
                        batch.watermark,
                        freshness,
                    )
                )
            elif old_health is not SourceHealth.HEALTHY and batch.source_health is SourceHealth.HEALTHY:
                health_events.append(
                    _event(
                        key,
                        TransitionKind.SOURCE_RECOVERED,
                        batch.watermark,
                        freshness,
                    )
                )

    work_events: dict[WorkKey, CanonicalOperatorEvent] = {}
    if (
        decision.semantic_allowed and not authority_blocked and not restored_batch
        and not (minted_replay and not replay)
        and batch.observation_authority >= ObservationAuthority.DIRECT_PROVIDER_OBSERVATION
    ):
        for fact in batch.work_facts:
            existing = previous_works.get(fact.key)
            if stop_completes_recent_teardown(fact, existing):
                assert existing is not None
                edit_works(fact.key)[fact.key] = replace(existing, teardown_after=None)
                work_events[fact.key] = _event(
                    fact.key, TransitionKind.COMPLETED, fact.watermark, batch.source_freshness,
                    began_at_epoch=existing.turn_started_at_epoch,
                )

    superseded_requests: list[ProviderRequestFact] = []
    if semantic_allowed:
        for fact in batch.work_facts:
            existing = previous_works.get(fact.key)
            # Only the reconciliation above can accept a Stop after teardown.
            if existing is not None and existing.teardown_after is not None and fact.terminal_event == "stop":
                continue
            mark = work_marks.get(fact.key)
            coverage = mark if mark is not None else floors.get(fact.key.source_key) if replay_needs_coverage else None
            if coverage is not None and (
                compare_watermarks(fact.watermark, coverage.watermark) is not WatermarkOrder.NEWER
                or (batch.observation_authority < coverage.authority
                    and not _codex_usage_limit_can_close_direct_work(existing, batch, fact)
                    and not _activity_can_resume_ended_work(existing, batch, fact))
            ):
                continue
            order = (
                WatermarkOrder.NEWER
                if existing is None
                else compare_watermarks(fact.watermark, existing.watermark)
            )
            if order is WatermarkOrder.EQUAL and existing is not None:
                continue
            if order is not WatermarkOrder.NEWER:
                continue
            if (
                existing is not None
                and existing.source_freshness is SourceFreshness.FRESH
                and not existing.timing_uncertain
                and batch.observation_authority < existing.observation_authority
                and not _activity_can_resume_ended_work(existing, batch, fact)
                and not _codex_usage_limit_can_close_direct_work(
                    existing,
                    batch,
                    fact,
                )
            ):
                diagnostics["lower_authority_fact_ignored"] = (
                    diagnostics.get("lower_authority_fact_ignored", 0) + 1
                )
                continue
            teardown = fact.terminal_event == _SESSION_END_EVENT
            keep_outcome = teardown and existing is not None and (
                existing.lifecycle is WorkLifecycle.FAILED
                or (existing.lifecycle is WorkLifecycle.UNKNOWN and existing.next_actor is NextActor.NONE)
            )
            lifecycle = existing.lifecycle if keep_outcome else fact.lifecycle
            began_at = existing.turn_started_at_epoch if existing is not None else None
            superseding_prompt_sequence = existing.superseding_prompt_sequence if existing is not None else None
            if fact.starts_turn and began_at is not None and fact.key.source_key.adapter_id == "hooks":
                sequence = fact.watermark.sequence
                superseding_prompt_sequence = sequence if sequence is not None else UNKNOWN_PROMPT_SEQUENCE
            if fact.starts_turn or (
                lifecycle in {WorkLifecycle.ACTIVE, WorkLifecycle.WAITING}
                and (existing is None or existing.lifecycle not in {WorkLifecycle.ACTIVE, WorkLifecycle.WAITING})
            ):
                began_at = fact.watermark.occurred_at_epoch
            cursor_worker = fact.cursor_worker or (existing is not None and existing.cursor_worker)
            edit_works(fact.key)[fact.key] = CanonicalWorkTruth(
                key=fact.key,
                lifecycle=lifecycle,
                watermark=fact.watermark,
                observation_authority=batch.observation_authority,
                source_health=batch.source_health,
                source_freshness=batch.source_freshness,
                next_actor=fact.next_actor,
                # A later fact that only carries the fallback label (a
                # Devin subagent stop replayed without its title) must not
                # erase a real one the row already holds. A Devin session's
                # name is its first prompt: later prompts arrive as fresh
                # labels on the same row and must not rename it either.
                safe_label=(
                    existing.safe_label
                    if existing is not None
                    and not safe_label_is_default(fact.key, existing.safe_label)
                    and (
                        safe_label_is_default(fact.key, fact.safe_label)
                        or (
                            fact.key.source_key.provider_id == "devin"
                            and not fact.key.work_id.value.startswith(
                                DEVIN_SUBAGENT_WORK_PREFIX
                            )
                        )
                    )
                    else fact.safe_label
                ),
                parent_key=(
                    existing.parent_key
                    if cursor_worker and fact.parent_key is None and existing is not None
                    else fact.parent_key
                ),
                cursor_worker=cursor_worker,
                # A prompt heard on this Mac starts a turn of its own.
                cloud_ingested=fact.cloud_ingested or (
                    existing is not None and existing.cloud_ingested and not fact.starts_turn
                ),
                request_keys=existing.request_keys if existing is not None else (),
                timing_uncertain=fact.key.source_key in decision.uncertain_sources,
                terminal_cause=existing.terminal_cause if keep_outcome else fact.terminal_cause,
                observed_at_epoch=existing.observed_at_epoch if keep_outcome else replay_observed,
                turn_started_at_epoch=began_at,
                superseding_prompt_sequence=superseding_prompt_sequence,
                teardown_after=(
                    existing.watermark
                    if fact.terminal_event == _SESSION_END_EVENT
                    and fact.key.source_key.adapter_id == "hooks"
                    and existing is not None
                    and existing.lifecycle in {WorkLifecycle.IDLE, WorkLifecycle.ACTIVE, WorkLifecycle.WAITING}
                    else existing.teardown_after
                    if fact.terminal_event == _SESSION_END_EVENT and existing is not None
                    else None
                ),
            )
            work_marks[fact.key] = RetainedOrderMark(fact.watermark, max(batch.observation_authority, mark.authority if mark is not None else batch.observation_authority),
                                                   works[fact.key].observed_at_epoch)
            if (fact.terminal_cause is ProviderTerminalCause.CODEX_USAGE_LIMIT
                    and fact.has_codex_usage_limit_provenance):
                for request_key in tuple(requests):
                    if request_key.work_key == fact.key:
                        if requests is previous_requests:
                            requests = previous_requests.copy()
                        del requests[request_key]
            if fact.starts_turn:
                for request_key, open_request in requests.items():
                    if request_key.work_key == fact.key and _retained_request_is_live(open_request):
                        superseded_requests.append(
                            ProviderRequestFact(
                                request_key,
                                ProviderRequestState.RESOLVED,
                                open_request.request_kind,
                                NextActor.NONE,
                                fact.watermark,
                            )
                        )
            transition = _work_transition(existing, lifecycle)
            if transition is not None and not restored_batch and not teardown:
                work_events[fact.key] = _event(
                    fact.key,
                    transition,
                    fact.watermark,
                    batch.source_freshness,
                    terminal_cause=(fact.terminal_cause if transition is TransitionKind.FAILED
                                    else ProviderTerminalCause.NONE),
                    began_at_epoch=began_at if transition is TransitionKind.COMPLETED else None,
                )
            if (
                fact.lifecycle in _TERMINAL_WORK_LIFECYCLES
                and fact.key.source_key.provider_id == "devin"
                and fact.terminal_event == _SESSION_END_EVENT
            ):
                # Devin CLI reports no subagent lifecycle: a synthetic
                # ``sub-*`` worker's only stop signal is the foreground
                # tool call's PostToolUse, and a backgrounded sub-agent
                # never gets one. Only the parent's SessionEnd retires
                # them -- Devin's Stop fires at the end of a TURN, and a
                # backgrounded helper exists precisely to outlive the
                # turn that launched it.
                for child_key, child in tuple(works.items()):
                    if (
                        child.parent_key == fact.key
                        and child_key.work_id.value.startswith(
                            DEVIN_SUBAGENT_WORK_PREFIX
                        )
                        and child.lifecycle not in _TERMINAL_WORK_LIFECYCLES
                    ):
                        child_watermark = (
                            fact.watermark
                            if compare_watermarks(fact.watermark, child.watermark)
                            is WatermarkOrder.NEWER
                            else child.watermark
                        )
                        edit_works(child_key)[child_key] = replace(
                            child,
                            lifecycle=WorkLifecycle.COMPLETED,
                            watermark=child_watermark,
                            observed_at_epoch=child_watermark.occurred_at_epoch if replay_observed is None else replay_observed,
                            source_health=batch.source_health,
                            source_freshness=batch.source_freshness,
                            next_actor=NextActor.NONE,
                            observation_authority=batch.observation_authority,
                        )
    request_events: dict[RequestKey, CanonicalOperatorEvent] = {}
    if semantic_allowed or transcript_resolution is not None:
        for fact in (*batch.request_facts, *superseded_requests):
            existing = previous_requests.get(fact.key)
            exact_result = fact is transcript_resolution
            if existing is not None and existing.quieted and fact.state is ProviderRequestState.LIVE:
                prior = existing.permission_transcript.prompts if existing.permission_transcript else ()
                incoming = fact.permission_transcript.prompts if fact.permission_transcript else ()
                if batch_order is not WatermarkOrder.NEWER or not incoming or len(prior) >= 64 or any(
                    token in prior for token in incoming
                ):
                    continue
            if not semantic_allowed and not exact_result:
                continue
            if fact._transcript_admission is not None and not exact_result:
                continue
            mark = request_marks.get(fact.key)
            authority = max(mark.authority, batch.observation_authority) if exact_result else batch.observation_authority
            coverage = mark if mark is not None else floors.get(fact.key.work_key.source_key) if replay_needs_coverage else None
            if not exact_result and coverage is not None and (
                compare_watermarks(fact.watermark, coverage.watermark) is not WatermarkOrder.NEWER
                or authority < coverage.authority
            ):
                continue
            if (not exact_result and existing is not None
                    and compare_watermarks(fact.watermark, existing.watermark) is not WatermarkOrder.NEWER):
                continue
            owner = previous_works.get(fact.key.work_key)
            if (
                replay
                and fact.state is ProviderRequestState.LIVE
                and owner is not None
                and (
                    owner.lifecycle in _TERMINAL_WORK_LIFECYCLES
                    or (owner.turn_started_at_epoch is not None
                        and owner.turn_started_at_epoch > fact.watermark.occurred_at_epoch)
                )
                and compare_watermarks(fact.watermark, owner.watermark) is WatermarkOrder.OLDER
            ):
                # This session's turn ended or moved on while its ask was
                # queued on disk, so the older replay cannot reopen a prompt
                # for that earlier turn. A later event that leaves the turn
                # running does not close the ask.
                continue
            if (
                (
                    owner is not None
                    and owner.source_freshness is SourceFreshness.FRESH
                    and not owner.timing_uncertain
                    and not exact_result
                    and authority < owner.observation_authority
                )
                or (
                    existing is not None
                    and existing.source_freshness is SourceFreshness.FRESH
                    and authority < existing._observation_authority
                )
            ):
                diagnostics["lower_authority_fact_ignored"] = (
                    diagnostics.get("lower_authority_fact_ignored", 0) + 1
                )
                continue
            request_marks[fact.key] = RetainedOrderMark(
                fact.watermark, authority,
                fact.watermark.occurred_at_epoch if replay_observed is None else replay_observed,
            )
            if fact.key not in requests and fact.state is ProviderRequestState.RESOLVED:
                continue
            request, transition = _new_request_truth(
                fact,
                previous=existing,
                source_freshness=batch.source_freshness,
                restored=restored_batch,
                acknowledged=fact.key in acknowledged_requests,
                clock=clock,
                observation_authority=authority,
                replay_observed_at=replay_observed,
            )
            if requests is previous_requests:
                requests = previous_requests.copy()
            requests[fact.key] = request
            if transition is not None:
                request_events[fact.key] = _event(
                    fact.key,
                    transition,
                    fact.watermark,
                    batch.source_freshness,
                )
            if exact_result:
                work_key = fact.key.work_key
                work = works.get(work_key)
                if (
                    work is not None and work.lifecycle is WorkLifecycle.WAITING
                    and not any(key.work_key == work_key and _retained_request_is_live(other)
                                for key, other in requests.items())
                ):
                    edit_works(work_key)[work_key] = replace(
                        work, lifecycle=WorkLifecycle.ACTIVE, next_actor=NextActor.PROVIDER,
                    )
                    work_events[work_key] = _event(
                        work_key, TransitionKind.BECAME_ACTIVE, fact.watermark, batch.source_freshness,
                    )

    if (
        decision.metadata_allowed
        and not authority_blocked
        and batch_order is WatermarkOrder.NEWER
    ):
        source_watermarks[batch.source_key] = batch.watermark
    elif retained_source_watermark is None and restored_batch and decision.metadata_allowed:
        source_watermarks[batch.source_key] = batch.watermark

    uncertain_sources = set(decision.uncertain_sources)
    for key, work in works_to_check():
        uncertain = key.source_key in uncertain_sources
        freshness = work.source_freshness
        if uncertain and decision.clock_quarantine:
            freshness = SourceFreshness.TIMING_UNCERTAIN
        elif not uncertain and (
            freshness is SourceFreshness.TIMING_UNCERTAIN
            or (
                freshness is SourceFreshness.RESTORED
                and key.source_key == batch.source_key
                and not restored_batch
            )
        ):
            freshness = SourceFreshness.FRESH
        if freshness is not work.source_freshness or uncertain is not work.timing_uncertain:
            edit_works(key)[key] = replace(
                work,
                source_freshness=freshness,
                timing_uncertain=uncertain,
            )

    elapsed_delta = _advance_elapsed(previous, clock)
    source_timing = {item.source_key: item for item in decision.source_timing}
    new_requests_by_work: dict[WorkKey, ProviderWatermark] = {}
    for key, request in requests.items():
        if (
            request._observation_authority <= ObservationAuthority.RESTORED_LAST_KNOWN
            or request.phase not in {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED}
            or request.watermark == getattr(previous_requests.get(key), "watermark", None)
        ):
            continue
        retained = new_requests_by_work.get(key.work_key)
        if retained is None or compare_watermarks(request.watermark, retained) is WatermarkOrder.NEWER:
            new_requests_by_work[key.work_key] = request.watermark
    for key, request in tuple(requests.items()):
        source = key.work_key.source_key
        provider_live = _retained_request_is_live(request)
        freshness = _source_freshness_for_request(
            request,
            works,
            batch,
            metadata_applies,
        )
        owner = works.get(key.work_key)
        prior_owner = previous_works.get(key.work_key)
        newer_activity = new_requests_by_work.get(key.work_key)
        if (
            owner is not None and owner.observation_authority > ObservationAuthority.RESTORED_LAST_KNOWN
            and (newer_activity is None or compare_watermarks(owner.watermark, newer_activity) is WatermarkOrder.NEWER)
        ):
            newer_activity = owner.watermark
        if (
            provider_live and request._observation_authority is ObservationAuthority.RESTORED_LAST_KNOWN
            and newer_activity is not None
            and compare_watermarks(newer_activity, request.watermark) is WatermarkOrder.NEWER
        ):
            phase = RequestPhase.RESOLVED
            retained = request_marks.get(key)
            if retained is None or compare_watermarks(newer_activity, retained.watermark) is WatermarkOrder.NEWER:
                request_marks[key] = RetainedOrderMark(
                    newer_activity, batch.observation_authority, newer_activity.occurred_at_epoch,
                )
            request_events[key] = _event(key, TransitionKind.REQUEST_RESOLVED, newer_activity, freshness)
        elif (
            provider_live
            and owner is not None
            and owner.lifecycle in {WorkLifecycle.COMPLETED, WorkLifecycle.FAILED}
            and (
                key in previous_requests
                or (
                    prior_owner is not None
                    and prior_owner.lifecycle
                    in {WorkLifecycle.COMPLETED, WorkLifecycle.FAILED}
                )
            )
        ):
            # The session that was asking is over -- ended, killed, or
            # swept -- and nobody is home to answer a prompt on it. An
            # unresolved ask must not keep claiming "needs you" from the
            # grave, so a terminal work closes its open requests. A
            # request that first arrives in the batch that closed the work
            # still opens: the provider did report it live, and its own
            # resolution fact -- or the next batch, which cascades it
            # then -- carries the close.
            phase = RequestPhase.RESOLVED
            retained = request_marks.get(key)
            if retained is None or compare_watermarks(owner.watermark, retained.watermark) is WatermarkOrder.NEWER:
                request_marks[key] = RetainedOrderMark(
                    owner.watermark,
                    max(owner.observation_authority, request._observation_authority,
                        retained.authority if retained is not None else request._observation_authority),
                    owner.observed_at_epoch,
                )
            request_events[key] = _event(
                key,
                TransitionKind.REQUEST_RESOLVED,
                owner.watermark,
                freshness,
            )
        elif source in uncertain_sources:
            timing = source_timing[source]
            lease_expired = (
                clock.monotonic_seconds - timing.uncertain_since_monotonic
                >= TIMING_UNCERTAINTY_LEASE_SECONDS
            )
            if decision.clock_quarantine:
                freshness = SourceFreshness.TIMING_UNCERTAIN
            phase = (
                RequestPhase.UNKNOWN_EXPIRED
                if provider_live and lease_expired
                else RequestPhase.STALE_HOLD
                if provider_live
                else request.phase
            )
        elif (
            provider_live and request.restored_episode and request.phase is RequestPhase.STALE_HOLD
            and request._observation_authority is ObservationAuthority.RESTORED_LAST_KNOWN
        ):
            phase = RequestPhase.STALE_HOLD
        elif provider_live:
            phase = (
                RequestPhase.LIVE_ACKNOWLEDGED
                if key in acknowledged_requests
                else RequestPhase.LIVE_UNACKNOWLEDGED
            )
            if freshness in {
                SourceFreshness.TIMING_UNCERTAIN,
                SourceFreshness.RESTORED,
            }:
                freshness = SourceFreshness.FRESH
        else:
            phase = request.phase

        eligible = request.eligible_elapsed_seconds
        old = previous_requests.get(key)
        if (
            old is not None
            and old.phase is RequestPhase.LIVE_UNACKNOWLEDGED
            and phase is RequestPhase.LIVE_UNACKNOWLEDGED
            and source not in uncertain_sources
        ):
            eligible += elapsed_delta
        actionable = request.request_kind is not RequestKind.UNKNOWN and request.next_actor is NextActor.USER
        eligibility = _request_eligibility(phase, actionable=actionable)
        if (
            phase is not request.phase
            or freshness is not request.source_freshness
            or eligibility is not request.acknowledgement_eligibility
            or eligible != request.eligible_elapsed_seconds
        ):
            if requests is previous_requests:
                requests = previous_requests.copy()
            requests[key] = replace(
                request,
                phase=phase,
                source_freshness=freshness,
                acknowledgement_eligibility=eligibility,
                eligible_elapsed_seconds=eligible,
            )

    # Secondary resolutions and child retirement can update truth outside
    # the fact loops. Retain their accepted order before any truth eviction.
    for _, work in works_to_check():
        mark = work_marks.get(work.key)
        if mark is None and work is previous_works.get(work.key):
            continue
        if mark is None or compare_watermarks(work.watermark, mark.watermark) is WatermarkOrder.NEWER:
            work_marks[work.key] = RetainedOrderMark(work.watermark, work.observation_authority, work.observed_at_epoch)
    for request in requests.values():
        mark = request_marks.get(request.key)
        if mark is None or compare_watermarks(request.watermark, mark.watermark) is WatermarkOrder.NEWER:
            request_marks[request.key] = RetainedOrderMark(request.watermark, request._observation_authority, request.observed_at_epoch)
    # Parents come only from facts, so only a named work can close a loop.
    cycles = _parent_cycles(works, (
        key for key in named_works
        if key in works and works[key].parent_key is not None
        and (key not in previous_works or previous_works[key].parent_key != works[key].parent_key)
    ))
    if cycles:
        diagnostics["parent_cycle_removed"] = len(cycles)
        for key in cycles:
            edit_works(key)[key] = replace(works[key], parent_key=None)

    # Gated on "no clock quarantine" (no discontinuity, no future-dated
    # facts) rather than global STABLE continuity: per-source timing
    # quarantines linger for sources that never send again (a dead grok
    # session's source has nobody left to confirm recovery), and a work
    # that has been silent for a full day is retirable under any
    # per-source lease -- only a distrusted wall clock forbids it.
    removed_works: set[WorkKey] = set()
    if not decision.clock_quarantine:
        horizon = clock.wall_epoch - CANONICAL_WORK_RETENTION_SECONDS
        # A work with an ask still waiting on the person is not history,
        # however long it has been silent: it leaves only when its ask is
        # settled or its session ends (``ask_lifetime``).
        asking_works = frozenset(
            key.work_key
            for key, request in requests.items()
            if request.phase
            in {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED}
            and request.next_actor is NextActor.USER
        )
        expired = [
            key
            for key, work in works_to_check()
            if work.observed_at_epoch < horizon
            and key not in asking_works
        ]
        if expired:
            diagnostics["canonical_work_retired"] = len(expired)
            removed_works.update(expired)
            for key in expired:
                del edit_works(key)[key]
            if requests:
                requests = {key: request for key, request in requests.items() if key.work_key in works}

    if len(works) > MAX_CANONICAL_WORKS:
        diagnostics["canonical_work_limit"] = len(works) - MAX_CANONICAL_WORKS
        # Evict by recency, never by name: the survivors are the most
        # recently heard works (epoch ties broken by the canonical key),
        # then laid out in canonical order so the state stays
        # deterministic. A lexical cut could retire the newest live work
        # while an alphabetically earlier dead one survived.
        survivors = set(
            sorted(
                works,
                key=lambda key: (
                    -works[key].observed_at_epoch,
                    _work_sort_key(key),
                ),
            )[:MAX_CANONICAL_WORKS]
        )
        evicted = works.keys() - survivors
        removed_works.update(evicted)
        for key in evicted:
            del edit_works(key)[key]

    # NOTE: requests are deliberately NOT filtered to surviving works --
    # a request-only truth (no canonical work yet) is a real state the
    # reducer retains; see test_request_only_truth_retains_authority_*.
    sorted_request_keys = () if requests is previous_requests else sorted(requests, key=_request_sort_key)
    if len(sorted_request_keys) > MAX_CANONICAL_REQUESTS:
        diagnostics["canonical_request_limit"] = (
            len(sorted_request_keys) - MAX_CANONICAL_REQUESTS
        )
        surviving_requests = set(
            sorted(
                requests,
                key=lambda key: (
                    -requests[key].observed_at_epoch,
                    _request_sort_key(key),
                ),
            )[:MAX_CANONICAL_REQUESTS]
        )
        sorted_request_keys = [
            key for key in sorted_request_keys if key in surviving_requests
        ]
        requests = {key: requests[key] for key in sorted_request_keys}

    requests_by_work: dict[WorkKey, list[RequestKey]] = {}
    request_order = (request.key for request in previous.requests) if requests is previous_requests else sorted_request_keys
    for request_key in request_order:
        requests_by_work.setdefault(request_key.work_key, []).append(request_key)
    asked = [(key, works[key]) for key in requests_by_work if key in works and key not in awake and key not in edited]
    for key, work in works_to_check() if resting is None else [*works_to_check(), *asked]:
        linked = tuple(requests_by_work.get(key, ()))
        if linked != work.request_keys:
            edit_works(key)[key] = replace(work, request_keys=linked)

    if len(source_watermarks) > MAX_CANONICAL_SOURCES:
        retained_sources = sorted(source_watermarks, key=_source_sort_key)[
            :MAX_CANONICAL_SOURCES
        ]
        diagnostics["canonical_source_limit"] = (
            len(source_watermarks) - MAX_CANONICAL_SOURCES
        )
        source_watermarks = {
            source: source_watermarks[source] for source in retained_sources
        }
    uncertain_sources.intersection_update(
        set(source_watermarks)
        # A source with a resting work is not uncertain, so that work has no say here.
        | {key.source_key for key, _ in works_to_check()}
        | {request.key.work_key.source_key for request in requests.values()}
        | {batch.source_key}
    )
    if len(uncertain_sources) > MAX_CANONICAL_SOURCES:
        uncertain_sources = set(
            sorted(uncertain_sources, key=_source_sort_key)[:MAX_CANONICAL_SOURCES]
        )
    source_timing = {
        source: timing
        for source, timing in source_timing.items()
        if source in uncertain_sources
    }

    events = [
        *health_events,
        *(
            replace(event, cloud_ingested=True) if works[key].cloud_ingested else event
            for key, event in work_events.items() if key in works
        ),
        *(event for key, event in request_events.items() if key in requests),
    ]
    if _startup_replay and decision.clock_quarantine:
        events = [
            replace(event, source_freshness=SourceFreshness.RESTORED, history_only=True)
            for event in events if event.kind is TransitionKind.COMPLETED
        ]
    unique_events = {event.key: event for event in events}
    sorted_events = sorted(unique_events.values(), key=_event_sort_key)
    if len(sorted_events) > MAX_EVENTS_PER_REDUCTION:
        diagnostics["canonical_event_limit"] = (
            len(sorted_events) - MAX_EVENTS_PER_REDUCTION
        )
        sorted_events = sorted_events[:MAX_EVENTS_PER_REDUCTION]

    for marks, limit, key_order in (
        (work_marks, MAX_CANONICAL_WORKS, _work_sort_key),
        (request_marks, MAX_CANONICAL_REQUESTS, _request_sort_key),
    ):
        excess = max(0, len(marks.index) - limit)
        if not excess and (
            decision.clock_quarantine
            or (not marks.changed and clock.wall_epoch - marks.base.oldest <= ORDER_MARK_RETENTION_SECONDS)
        ):
            continue
        # At capacity, find the oldest cutoff before sorting by the full
        # key. Include every tie so compaction picks the same survivors.
        cutoff = (
            nsmallest(excess, (mark.observed_at_epoch for mark in marks.index.values()))[-1]
            if excess else -1
        )
        candidates = (
            key
            for key, mark in marks.index.items()
            if mark.observed_at_epoch <= cutoff
            or (
                not decision.clock_quarantine
                and clock.wall_epoch - mark.observed_at_epoch > ORDER_MARK_RETENTION_SECONDS
            )
        )
        # The validated ASCII identifiers sort in the same order as their
        # old dataclass repr, including when one is a prefix of another.
        ordered = sorted(candidates, key=lambda key: (marks[key].observed_at_epoch, key_order(key)))
        for index, key in enumerate(ordered):
            mark = marks[key]
            expired = (
                not decision.clock_quarantine
                and clock.wall_epoch - mark.observed_at_epoch > ORDER_MARK_RETENTION_SECONDS
            )
            if index >= excess and not expired:
                continue
            source = mark.watermark.source_key
            floor = floors.get(source)
            watermark = (mark.watermark if floor is None or
                         compare_watermarks(mark.watermark, floor.watermark) is WatermarkOrder.NEWER
                         else floor.watermark)
            authority = mark.authority if floor is None else max(mark.authority, floor.authority)
            observed = max(mark.observed_at_epoch, floor.observed_at_epoch if floor is not None else 0)
            if (
                floor is None
                or watermark is not floor.watermark
                or authority != floor.authority
                or observed != floor.observed_at_epoch
            ):
                floors[source] = RetainedOrderMark(watermark, authority, observed)
            del marks[key]
    # Source coverage cannot be silently discarded. Refuse the reduction
    # rather than reopen admission if a malformed/unbounded source set arrives.
    if len(floors.index) > MAX_CANONICAL_SOURCES:
        raise OperatorStateValidationError("ordering source coverage limit")
    claude = previous.claude_observations
    if semantic_allowed and batch.claude_activity is not None:
        session, update = batch.claude_activity
        claude = claude.apply(session.value, update, batch.watermark.occurred_at_epoch, clock.wall_epoch)
    # A moved clock already changes the state. Validate the new generation
    # once instead of constructing a temporary state just to compare it.
    same_clock = clock == previous.last_clock
    tables = _ReducedTables(
        previous_works if works is previous_works else MappingProxyType(works),
        previous_requests if requests is previous_requests else MappingProxyType(requests),
        work_marks.freeze(_work_sort_key),
        request_marks.freeze(_request_sort_key),
        floors.freeze(_source_sort_key),
        _next_resting(works, resting, awake, edited, work_marks, floors, clock),
    )
    state = CanonicalOperatorState(
        schema_version=_STATE_SCHEMA_VERSION,
        generation=previous.generation if same_clock else previous.generation + 1,
        works=_ordered_works(previous.works, works, edited),
        requests=previous.requests if requests is previous_requests else tuple(requests[key] for key in sorted_request_keys),
        source_watermarks=tuple(source_watermarks.items()),
        timing_uncertain_sources=tuple(uncertain_sources),
        clock_continuity=decision.continuity,
        last_clock=clock,
        _source_timing=tuple(source_timing.values()),
        work_order_marks=tables.work_marks.rows,
        request_order_marks=tables.request_marks.rows,
        source_order_floors=tables.floors.rows,
        claude_observations=claude,
        _reduced_tables=tables,
    )
    if same_clock:
        state = previous if state == previous else replace(
            state, generation=previous.generation + 1, _reduced_tables=tables,
        )

    invalidations: set[InvalidationDomain] = set()
    changed_works = {key for key in removed_works if key in previous_works}
    if changed_works:
        invalidations.add(InvalidationDomain.LIFECYCLE)
    if previous.timing_uncertain_sources != state.timing_uncertain_sources:
        invalidations.add(InvalidationDomain.SOURCE_HEALTH)

    if previous_requests != requests:
        invalidations.add(InvalidationDomain.MAILBOX)
    for key in edited:
        old, work = previous_works.get(key), works.get(key)
        if work is None or old is work:
            continue
        changed_works.add(key)
        if old is None or old.lifecycle != work.lifecycle or old.parent_key != work.parent_key:
            invalidations.add(InvalidationDomain.LIFECYCLE)
        if (old is None or old.source_health != work.source_health
                or old.source_freshness != work.source_freshness or old.timing_uncertain != work.timing_uncertain):
            invalidations.add(InvalidationDomain.SOURCE_HEALTH)
        if old is not None and old.request_keys != work.request_keys:
            invalidations.add(InvalidationDomain.MAILBOX)
    if any(
        event.kind in {TransitionKind.COMPLETED, TransitionKind.FAILED}
        for event in sorted_events
    ):
        invalidations.add(InvalidationDomain.COMPLETION)
    if sorted_events:
        invalidations.add(InvalidationDomain.DELIVERY)

    return ReductionResult(
        state=state,
        events=tuple(sorted_events),
        invalidations=frozenset(invalidations),
        diagnostics=_diagnostic_tuple(diagnostics),
        changed_works=frozenset(changed_works),
    )


def apply_acknowledgements(
    state: CanonicalOperatorState,
    acknowledged_requests: frozenset[RequestKey],
) -> CanonicalOperatorState:
    """Re-derive live request phases after the acknowledgement set changed.

    The reducer only runs when a fact batch arrives; an "I'm on It" tap (or
    a "Resume Escalation") must not wait for the session to say something.
    This applies the SAME rule the reduce loop uses -- only the two live
    phases move, and eligibility is re-derived with the request's own
    actionability -- so a snapshot taken between batches tells the truth
    the next batch would have told anyway. Requests hold no other truth
    here: nothing is resolved, expired or reopened, so no semantic events
    are produced and the generation is untouched.
    """
    if type(state) is not CanonicalOperatorState:
        raise OperatorStateValidationError("invalid operator state")
    if type(acknowledged_requests) is not frozenset or not all(
        type(key) is RequestKey for key in acknowledged_requests
    ):
        raise OperatorStateValidationError("invalid acknowledged requests")
    if len(acknowledged_requests) > MAX_CANONICAL_REQUESTS:
        raise OperatorStateValidationError("invalid acknowledged requests")

    live_phases = {
        RequestPhase.LIVE_UNACKNOWLEDGED,
        RequestPhase.LIVE_ACKNOWLEDGED,
    }
    changed = False
    requests: list[CanonicalRequestTruth] = []
    for request in state.requests:
        if request.phase not in live_phases:
            requests.append(request)
            continue
        phase = (
            RequestPhase.LIVE_ACKNOWLEDGED
            if request.key in acknowledged_requests
            else RequestPhase.LIVE_UNACKNOWLEDGED
        )
        if phase is request.phase:
            requests.append(request)
            continue
        actionable = (
            request.request_kind is not RequestKind.UNKNOWN
            and request.next_actor is NextActor.USER
        )
        requests.append(
            replace(
                request,
                phase=phase,
                acknowledgement_eligibility=_request_eligibility(
                    phase,
                    actionable=actionable,
                ),
            )
        )
        changed = True
    if not changed:
        return state
    return replace(state, requests=tuple(requests))


def request_opened_epoch(request: CanonicalRequestTruth) -> float:
    """When the request opened: its own stamp, else its newest fact's."""
    return (
        request.opened_at_epoch
        if request.opened_at_epoch is not None
        else request.observed_at_epoch
    )


def expire_restored_asks(state: CanonicalOperatorState, *, now_epoch: float) -> CanonicalOperatorState:
    """Age out unconfirmed asks without telling the provider they were answered."""
    expired = {
        request.key for request in state.requests
        if request._observation_authority is ObservationAuthority.RESTORED_LAST_KNOWN
        and request.phase is not RequestPhase.RESOLVED
        and now_epoch - request_opened_epoch(request) >= ASK_EXPIRES_UNANSWERED_SECONDS
    }
    expired_work_keys = {key.work_key for key in expired}
    live_work_keys = {
        request.key.work_key for request in state.requests
        if request.key not in expired
        and request.phase in {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED}
    }
    old_waits = {
        work.key for work in state.works
        if work.observation_authority is ObservationAuthority.RESTORED_LAST_KNOWN
        and work.lifecycle is WorkLifecycle.WAITING
        and (
            work.key in expired_work_keys and work.key not in live_work_keys if work.request_keys
            else now_epoch - work.observed_at_epoch >= ASK_EXPIRES_UNANSWERED_SECONDS
        )
    }
    if not expired and not old_waits:
        return state
    return replace(
        state,
        works=tuple(
            replace(work, lifecycle=WorkLifecycle.UNKNOWN, next_actor=NextActor.NONE)
            if work.key in old_waits else work
            for work in state.works
        ),
        requests=tuple(
            replace(
                request, phase=RequestPhase.RESOLVED,
                acknowledgement_eligibility=AcknowledgementEligibility.RESOLVED,
            ) if request.key in expired else request
            for request in state.requests
        ),
    )


def apply_ask_dismissals(
    state: CanonicalOperatorState,
    dismissed: frozenset[tuple[str, int]],
) -> CanonicalOperatorState:
    """Hold the asks the person dismissed locally.

    ``dismissed`` holds ``ask_lifetime.ask_dismissal_key`` identities. A live
    request whose session and opening time match one is moved to STALE_HOLD:
    every reader of canonical state already treats that as "not claiming the
    person", and a fresh fact about a different request is untouched. Nothing
    is resolved and nothing is sent to the agent -- like an acknowledgement
    this is the Mac's own triage over the agent's truth, and it never
    changes what the provider said.
    """
    if type(state) is not CanonicalOperatorState:
        raise OperatorStateValidationError("invalid operator state")
    if not dismissed:
        return state
    works = {work.key: work for work in state.works}
    live_phases = {
        RequestPhase.LIVE_UNACKNOWLEDGED,
        RequestPhase.LIVE_ACKNOWLEDGED,
    }
    changed = False
    requests: list[CanonicalRequestTruth] = []
    for request in state.requests:
        work = works.get(request.key.work_key)
        if request.phase in live_phases and work is not None:
            opened = request_opened_epoch(request)
            agent_id = (
                f"{work.key.source_key.provider_id}:"
                f"{'agent' if work.parent_key is not None else 'session'}:"
                f"{work.key.work_id.value}"
            )
            if ask_dismissal_key(agent_id, opened) in dismissed:
                requests.append(
                    replace(
                        request,
                        phase=RequestPhase.STALE_HOLD,
                        acknowledgement_eligibility=AcknowledgementEligibility.STALE_HOLD,
                    )
                )
                changed = True
                continue
        requests.append(request)
    if not changed:
        return state
    return replace(state, requests=tuple(requests))
