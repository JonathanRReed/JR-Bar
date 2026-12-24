"""Content-free ingress minimization and static provider fact adapters.

This module accepts the legacy ``HookEvent`` only at its outer boundary. It
copies a small allowlist of typed identity and ordering fields into immutable
records, then maps provider-declared event names through static first-party
tables. It performs no discovery, I/O, plugin loading, persistence, provider
invocation, state reduction, or text classification.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import datetime
from enum import Enum
from typing import Final

from .capacity_types import CapacityValidationError, SourceKey
from .claude_activity import ClaudeActivityUpdate, activity_update
from .hook_ingress_protocol import PAYLOAD_FINGERPRINT_FIELD, PAYLOAD_TRUNCATED_FIELD
from .lineage_adapters import (
    hermes_identity_aliases,
    hook_parent_links,
    persisted_identity_aliases,
    persisted_parent_links,
    resolve_hermes_key,
)
from .models import _CODEX_TRANSCRIPT_USAGE_LIMIT_PROVENANCE, HookEvent, ParentLink
from .provider_contracts import (
    AdapterIdentifier,
    CapabilityIdentifier,
    ContractStatus,
    ContractValidationError,
    DiagnosticIdentifier,
    NegotiatedProviderContract,
    ProviderIdentifier,
    SchemaVersion,
    SourceInstanceIdentifier,
)
from .provider_facts import (
    DEVIN_SUBAGENT_WORK_PREFIX,
    MAX_SAFE_LABEL_LENGTH,
    UNUSABLE_HOOK_DIAGNOSTICS,
    EventToken,
    NextActor,
    ObservationAuthority,
    PermissionTranscript,
    ProviderFactBatch,
    ProviderFactDiagnostic,
    ProviderFactValidationError,
    ProviderRequestFact,
    ProviderRequestState,
    ProviderTerminalCause,
    ProviderWatermark,
    ProviderWorkFact,
    RequestIdentifier,
    RequestKey,
    RequestKind,
    SourceFreshness,
    SourceHealth,
    WatermarkBasis,
    WorkIdentifier,
    WorkKey,
    WorkLifecycle,
    safe_label_is_valid,
)
from .provider_facts import (
    _is_finite_nonnegative_number as _finite_nonnegative,
)

MAX_PROVIDER_SEQUENCE: Final = (1 << 63) - 1
_LIVE_EVENTS_CAPABILITY: Final = "live_agent_events"
_ACTIONABLE_REQUESTS_CAPABILITY: Final = "actionable_requests"
_RECORD_SCHEMA_VERSION: Final = SchemaVersion(1, 0)
_VERSION_FIELDS: Final = frozenset({"major", "minor"})
_SOURCE_FIELDS: Final = frozenset(
    {"provider_id", "adapter_id", "source_instance_id", "capability_id"}
)
_NORMALIZED_FIELDS: Final = frozenset(
    {
        "version",
        "record_kind",
        *_SOURCE_FIELDS,
        "event_name",
        "occurred_at_epoch",
        "event_token",
        "provider_work_id",
        "provider_request_id",
        "parent_work_id",
        "safe_label",
        "notification_kind",
        "sequence",
    }
)
_INERT_FIELDS: Final = frozenset(
    {
        "version",
        "record_kind",
        *_SOURCE_FIELDS,
        "occurred_at_epoch",
        "diagnostic_id",
        "diagnostic_count",
    }
)
_PRODUCT_PROVIDER_LABELS: Final = {
    "codex": "Codex",
    "claude": "Claude",
    "devin": "Devin",
    "grok": "Grok",
    "cursor": "Cursor",
    "hermes": "Hermes",
    "openclaw": "OpenClaw",
    "opencode": "OpenCode",
    "antigravity": "Antigravity",
    "kiro": "Kiro",
    "pi": "Pi",
}
_INERT_DIAGNOSTIC_IDS: Final = frozenset(
    {
        "invalid_hook_event",
        "invalid_event_time",
        "contract_not_observable",
        "source_identity_mismatch",
        "unknown_notification_kind",
        "unknown_provider_event",
        "invalid_provider_identity",
        "invalid_provider_outcome",
    }
)
_OPAQUE_PROVIDER_IDENTITY: Final = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._~:-]*\Z",
    re.ASCII,
)
_CREDENTIAL_SHAPED_IDENTITY: Final = re.compile(
    r"(?:^|[._~:-])(?:api[_-]?key|bearer|password|passwd|secret|sk|token)"
    r"(?:$|[._~:-])",
    re.ASCII | re.IGNORECASE,
)
# Persisted hash domain: kept at the pre-rename value so Cursor work ids in
# existing ledgers stay continuous across the JR-Bar migration.
_CURSOR_CONVERSATION_HASH_DOMAIN: Final = b"sidepulse.cursor.conversation.v1\0"
_ANTIGRAVITY_ENVELOPE_KEY: Final = "antigravity"
# Devin CLI sub-agents only appear as `run_subagent`/`sidekick` tool calls on
# the parent session -- there is no SubagentStart/SubagentStop hook. The
# synthetic work id is stateless by construction: the same tool call's
# PostToolUse must hash to the same worker without any shared ledger.
_DEVIN_SIDEKICK_ID_PREFIX: Final = "sub-sidekick-"
_DEVIN_SUBAGENT_DIGEST_LENGTH: Final = 12
_DEVIN_WORKER_LABEL_CAP: Final = 96


class ProviderAdapterValidationError(ValueError):
    """A normalized provider record failed closed."""


class ProviderEventName(str, Enum):
    SESSION_START = "session_start"
    USER_PROMPT_SUBMIT = "user_prompt_submit"
    ACTIVITY_PROGRESS = "activity_progress"
    PRE_TOOL_USE = "pre_tool_use"
    POST_TOOL_USE = "post_tool_use"
    POST_TOOL_USE_FAILURE = "post_tool_use_failure"
    PERMISSION_REQUEST = "permission_request"
    PERMISSION_DENIED = "permission_denied"
    NOTIFICATION = "notification"
    PRE_COMPACT = "pre_compact"
    POST_COMPACT = "post_compact"
    SUBAGENT_START = "subagent_start"
    SUBAGENT_STOP = "subagent_stop"
    STOP = "stop"
    STOP_FAILURE = "stop_failure"
    STOP_INTERRUPTED = "stop_interrupted"
    STOP_INCOMPLETE = "stop_incomplete"
    #: A turn that ended with background work still in flight: the session
    #: is paused, waiting for that work to wake it, not done.
    STOP_BACKGROUND = "stop_background"
    SESSION_END = "session_end"
    SESSION_FINALIZE = "session_finalize"
    API_REQUEST_ERROR = "api_request_error"
    INTERRUPT = "interrupt"
    ELICITATION = "elicitation"
    ELICITATION_RESULT = "elicitation_result"
    CLAUDE_ACTIVITY = "claude_activity"


class NotificationKind(str, Enum):
    PERMISSION_REQUEST = "permission_request"
    INPUT_REQUIRED = "input_required"
    WORK_COMPLETED = "work_completed"
    WORK_FAILED = "work_failed"


@dataclass(frozen=True, slots=True)
class NormalizedProviderRecord:
    source_key: SourceKey
    event_name: ProviderEventName
    occurred_at_epoch: float
    event_token: EventToken
    provider_work_id: WorkIdentifier | None
    provider_request_id: RequestIdentifier | None
    parent_work_id: WorkIdentifier | None
    safe_label: str
    notification_kind: NotificationKind | None
    sequence: int | None
    terminal_cause: ProviderTerminalCause = ProviderTerminalCause.NONE
    parent_links: tuple[ParentLink, ...] = ()
    identity_aliases: tuple[tuple[str, str], ...] = ()
    _terminal_provenance: object | None = dataclass_field(default=None, compare=False, repr=False)
    claude_activity: ClaudeActivityUpdate | None = None
    observation_only: bool = False
    tool_result_id: RequestIdentifier | None = None
    permission_transcript: PermissionTranscript | None = None
    #: No person will be asked about this permission (ask_authority.py).
    host_settles: bool = False
    #: For the live caption only (live_captions.py). Never saved or logged.
    _tool_name: str | None = dataclass_field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if type(self.host_settles) is not bool or (
            self.host_settles and self.event_name is not ProviderEventName.PERMISSION_REQUEST
            and self.notification_kind is not NotificationKind.PERMISSION_REQUEST
        ):
            raise ProviderAdapterValidationError("invalid settled permission")
        if type(self.observation_only) is not bool or (
            self.observation_only and self.event_name is not ProviderEventName.PERMISSION_REQUEST
        ):
            raise ProviderAdapterValidationError("invalid permission observation")
        if type(self.parent_links) is not tuple or any(type(link) is not ParentLink for link in self.parent_links):
            raise ProviderAdapterValidationError("invalid parent links")
        if self.parent_links and persisted_parent_links(
                [link.to_dict() for link in self.parent_links], self.source_key.provider_id) != self.parent_links:
            raise ProviderAdapterValidationError("invalid parent links")
        if type(self.identity_aliases) is not tuple:
            raise ProviderAdapterValidationError("invalid identity aliases")
        if self.identity_aliases and persisted_identity_aliases(
                [list(pair) for pair in self.identity_aliases], self.source_key.provider_id) != self.identity_aliases:
            raise ProviderAdapterValidationError("invalid identity aliases")
        sequence_valid = self.sequence is None or (
            type(self.sequence) is int and 0 <= self.sequence <= MAX_PROVIDER_SEQUENCE
        )
        if not (
            _valid_source_key(self.source_key)
            and type(self.event_name) is ProviderEventName
            and _finite_nonnegative(self.occurred_at_epoch)
            and type(self.event_token) is EventToken
            and _optional_exact(self.provider_work_id, WorkIdentifier)
            and _optional_exact(self.provider_request_id, RequestIdentifier)
            and _optional_exact(self.tool_result_id, RequestIdentifier)
            and _optional_exact(self.parent_work_id, WorkIdentifier)
            and safe_label_is_valid(
                self.source_key,
                self.provider_work_id,
                self.safe_label,
            )
            and _optional_exact(self.notification_kind, NotificationKind)
            and sequence_valid
            and type(self.terminal_cause) is ProviderTerminalCause
            and _record_matches_provider_table(self)
        ):
            raise ProviderAdapterValidationError("invalid normalized provider record")
        if self.parent_work_id is not None and self.parent_work_id == self.provider_work_id:
            raise ProviderAdapterValidationError("invalid normalized provider parent")
        if self.tool_result_id is not None and (
            self.source_key.provider_id not in _TOOL_ID_PROVIDERS
            or self.event_name not in _TOOL_CALL_EVENTS
        ):
            raise ProviderAdapterValidationError("invalid tool result identity")
        if self.permission_transcript is not None and not (
            type(self.permission_transcript) is PermissionTranscript
            and self.source_key.provider_id in {"claude", "codex"}
            and (self.event_name in _PERMISSION_STREAM_EVENTS
                 or self.notification_kind is NotificationKind.PERMISSION_REQUEST)
        ):
            raise ProviderAdapterValidationError("invalid permission transcript metadata")
        if self.claude_activity is not None:
            activity = self.claude_activity
            valid_event = {
                ProviderEventName.CLAUDE_ACTIVITY: {"task_created", "task_completed", "model", "teammate_idle", "quota"},
                ProviderEventName.SESSION_START: {"model"},
                ProviderEventName.POST_COMPACT: {"model"},
                ProviderEventName.STOP_FAILURE: {"server_error"},
                ProviderEventName.USER_PROMPT_SUBMIT: {"turn_boundary"},
                ProviderEventName.SESSION_END: {"turn_boundary"},
                ProviderEventName.INTERRUPT: {"turn_boundary"},
            }
            if not (
                self.source_key.provider_id == "claude"
                and type(activity) is ClaudeActivityUpdate
                and ClaudeActivityUpdate.parse(activity.kind, activity.value) is not None
                and activity.kind in valid_event.get(self.event_name, ())
            ):
                raise ProviderAdapterValidationError("invalid Claude activity")
        if self.terminal_cause is ProviderTerminalCause.CODEX_USAGE_LIMIT and not (
            self.source_key.provider_id == "codex"
            and self.event_name is ProviderEventName.STOP_FAILURE
        ):
            raise ProviderAdapterValidationError("invalid normalized terminal cause")
        if self.terminal_cause is ProviderTerminalCause.CLAUDE_RATE_LIMIT and not (
            self.source_key.provider_id == "claude"
            and self.event_name is ProviderEventName.STOP_FAILURE
        ):
            raise ProviderAdapterValidationError("invalid normalized terminal cause")
        if self.terminal_cause is ProviderTerminalCause.INTERRUPTED and self.event_name not in {
            ProviderEventName.INTERRUPT, ProviderEventName.STOP_INTERRUPTED,
        }:
            raise ProviderAdapterValidationError("invalid normalized terminal cause")
        if self.terminal_cause is ProviderTerminalCause.CAPACITY_LIMIT and self.event_name is not ProviderEventName.STOP_FAILURE:
            raise ProviderAdapterValidationError("invalid normalized terminal cause")
        object.__setattr__(self, "occurred_at_epoch", float(self.occurred_at_epoch))


@dataclass(frozen=True, slots=True)
class InertProviderRecord:
    source_key: SourceKey
    occurred_at_epoch: float
    diagnostic: ProviderFactDiagnostic

    def __post_init__(self) -> None:
        if not (
            _valid_source_key(self.source_key)
            and _finite_nonnegative(self.occurred_at_epoch)
            and type(self.diagnostic) is ProviderFactDiagnostic
            and self.diagnostic.identifier.value in _INERT_DIAGNOSTIC_IDS
        ):
            raise ProviderAdapterValidationError("invalid inert provider record")
        object.__setattr__(self, "occurred_at_epoch", float(self.occurred_at_epoch))


@dataclass(frozen=True, slots=True)
class _EventRule:
    event_name: ProviderEventName
    lifecycle: WorkLifecycle | None
    next_actor: NextActor
    tie_break_rank: int
    request_state: ProviderRequestState | None = None
    request_kind: RequestKind = RequestKind.UNKNOWN


def _rule(
    event_name: ProviderEventName,
    lifecycle: WorkLifecycle | None,
    next_actor: NextActor,
    tie_break_rank: int,
    *,
    request_state: ProviderRequestState | None = None,
    request_kind: RequestKind = RequestKind.UNKNOWN,
) -> _EventRule:
    return _EventRule(
        event_name,
        lifecycle,
        next_actor,
        tie_break_rank,
        request_state,
        request_kind,
    )


_SESSION_START = _rule(
    ProviderEventName.SESSION_START,
    WorkLifecycle.IDLE,
    NextActor.NONE,
    10,
)
_USER_PROMPT = _rule(
    ProviderEventName.USER_PROMPT_SUBMIT,
    WorkLifecycle.ACTIVE,
    NextActor.PROVIDER,
    20,
)
_ACTIVITY_PROGRESS = _rule(
    ProviderEventName.ACTIVITY_PROGRESS,
    WorkLifecycle.ACTIVE,
    NextActor.PROVIDER,
    21,
)
_PRE_TOOL = _rule(
    ProviderEventName.PRE_TOOL_USE,
    WorkLifecycle.ACTIVE,
    NextActor.PROVIDER,
    30,
)
_POST_TOOL = _rule(
    ProviderEventName.POST_TOOL_USE,
    WorkLifecycle.ACTIVE,
    NextActor.PROVIDER,
    40,
    request_state=ProviderRequestState.RESOLVED,
    request_kind=RequestKind.PERMISSION,
)
# Ratified 2026-08-20 (audit D12): a failed TOOL call is non-terminal.
# The agent sees the failure and keeps going -- the mode map
# (collector.py) and the attention layer already treated it as
# Working, while this rule said FAILED and routed a live session to
# "ready for review". One truth now: the WORK stays active.
_FAILURE = _rule(
    ProviderEventName.POST_TOOL_USE_FAILURE,
    WorkLifecycle.ACTIVE,
    NextActor.PROVIDER,
    90,
    request_state=ProviderRequestState.RESOLVED,
    request_kind=RequestKind.PERMISSION,
)
_PERMISSION_REQUEST = _rule(
    ProviderEventName.PERMISSION_REQUEST,
    WorkLifecycle.WAITING,
    NextActor.USER,
    70,
    request_state=ProviderRequestState.LIVE,
    request_kind=RequestKind.PERMISSION,
)
_PERMISSION_DENIED = _rule(
    ProviderEventName.PERMISSION_DENIED,
    None,
    NextActor.UNKNOWN,
    91,
    request_state=ProviderRequestState.RESOLVED,
    request_kind=RequestKind.PERMISSION,
)
_NOTIFICATION = _rule(
    ProviderEventName.NOTIFICATION,
    None,
    NextActor.UNKNOWN,
    50,
)
# Compaction can run during a turn or after it ends. Keep the lifecycle
# the work already had, including any open ask.
_PRE_COMPACT = _rule(
    ProviderEventName.PRE_COMPACT,
    None,
    NextActor.UNKNOWN,
    25,
)
_POST_COMPACT = _rule(
    ProviderEventName.POST_COMPACT,
    None,
    NextActor.UNKNOWN,
    26,
)
_SUBAGENT_START = _rule(
    ProviderEventName.SUBAGENT_START,
    WorkLifecycle.ACTIVE,
    NextActor.PROVIDER,
    27,
)
_SUBAGENT_STOP = _rule(
    ProviderEventName.SUBAGENT_STOP,
    WorkLifecycle.COMPLETED,
    NextActor.NONE,
    80,
)
_STOP = _rule(
    ProviderEventName.STOP,
    WorkLifecycle.COMPLETED,
    NextActor.NONE,
    81,
    request_state=ProviderRequestState.RESOLVED,
    request_kind=RequestKind.UNKNOWN,
)
# Claude Code's Stop hook lists the tasks still in flight when a turn ends
# (``background_tasks``: a shell job, a monitor, a background subagent). The
# session is then paused until that work wakes it, so the work stays active:
# calling it completed put the lights on Done and let the Mac sleep in the
# middle of a long job. A later Stop with nothing in flight completes it.
_STOP_BACKGROUND = _rule(
    ProviderEventName.STOP_BACKGROUND,
    WorkLifecycle.ACTIVE,
    NextActor.PROVIDER,
    82,
    request_state=ProviderRequestState.RESOLVED,
    request_kind=RequestKind.UNKNOWN,
)
_STOP_FAILURE = _rule(
    ProviderEventName.STOP_FAILURE,
    WorkLifecycle.FAILED,
    NextActor.NONE,
    92,
    request_state=ProviderRequestState.RESOLVED,
    request_kind=RequestKind.UNKNOWN,
)
_STOP_INTERRUPTED = _rule(
    ProviderEventName.STOP_INTERRUPTED,
    WorkLifecycle.UNKNOWN,
    NextActor.NONE,
    85,
    request_state=ProviderRequestState.RESOLVED,
    request_kind=RequestKind.UNKNOWN,
)
_STOP_INCOMPLETE = _rule(
    ProviderEventName.STOP_INCOMPLETE,
    WorkLifecycle.UNKNOWN,
    NextActor.NONE,
    84,
    request_state=ProviderRequestState.RESOLVED,
    request_kind=RequestKind.UNKNOWN,
)
# 95: the highest rank of the family. Ranks only break exact-stamp ties, but
# whole-second legacy stamps tie a whole burst, and SessionEnd at 82 lost to
# Interrupt at 83: a Ctrl-C'd Codex stayed "idle" after its process was gone.
_SESSION_END = _rule(
    ProviderEventName.SESSION_END,
    WorkLifecycle.COMPLETED,
    NextActor.NONE,
    95,
    request_state=ProviderRequestState.RESOLVED,
    request_kind=RequestKind.UNKNOWN,
)
# An interrupted turn ended without a result. The next prompt can start
# new work even while the provider process stays open.
_INTERRUPT = _rule(
    ProviderEventName.INTERRUPT,
    WorkLifecycle.UNKNOWN,
    NextActor.NONE,
    83,
    request_state=ProviderRequestState.RESOLVED,
    request_kind=RequestKind.UNKNOWN,
)
_SESSION_FINALIZE = _rule(
    ProviderEventName.SESSION_FINALIZE,
    WorkLifecycle.UNKNOWN,
    NextActor.NONE,
    86,
    request_state=ProviderRequestState.RESOLVED,
    request_kind=RequestKind.UNKNOWN,
)
_API_REQUEST_ERROR = _rule(
    ProviderEventName.API_REQUEST_ERROR,
    WorkLifecycle.ACTIVE,
    NextActor.PROVIDER,
    45,
)
# Claude Code's MCP elicitation: a server asks the owner for input through a
# dialog Claude draws, mid tool call, keyed by its ``elicitation_id``. The
# work waits on the user and the request is a live ask for the light,
# escalation and the panel -- a DIALOG, so it is never offered an in-place
# answer (JR-Bar cannot fill an MCP form), only the session to open.
_ELICITATION = _rule(
    ProviderEventName.ELICITATION,
    WorkLifecycle.WAITING,
    NextActor.USER,
    73,
    request_state=ProviderRequestState.LIVE,
    request_kind=RequestKind.DIALOG,
)
# The owner accepted, declined or cancelled it: the same id resolves, and
# the tool call carries on.
_ELICITATION_RESULT = _rule(
    ProviderEventName.ELICITATION_RESULT,
    WorkLifecycle.ACTIVE,
    NextActor.PROVIDER,
    42,
    request_state=ProviderRequestState.RESOLVED,
    request_kind=RequestKind.DIALOG,
)


# These are complete static ingress tables. Native aliases are listed only for
# providers whose installed hook schemas use them. Canonical aliases are also
# admitted for those providers because the existing parser normalizes before it
# creates HookEvent.
_CLAUDE_ACTIVITY = _rule(ProviderEventName.CLAUDE_ACTIVITY, None, NextActor.NONE, 1)

_PROVIDER_EVENT_RULES: Final[dict[str, dict[str, _EventRule]]] = {
    "codex": {
        "SessionStart": _SESSION_START,
        "UserPromptSubmit": _USER_PROMPT,
        "ActivityProgress": _ACTIVITY_PROGRESS,
        "PreToolUse": _PRE_TOOL,
        "PostToolUse": _POST_TOOL,
        "PostToolUseFailure": _FAILURE,
        "PermissionRequest": _PERMISSION_REQUEST,
        "PreCompact": _PRE_COMPACT,
        "PostCompact": _POST_COMPACT,
        "SubagentStart": _SUBAGENT_START,
        "SubagentStop": _SUBAGENT_STOP,
        "Stop": _STOP,
        "StopFailure": _STOP_FAILURE,
        "Interrupt": _INTERRUPT,
        "SessionEnd": _SESSION_END,
        # Codex sends neither: its question tool's calls are read as these
        # (_codex_question_rule).
        "Elicitation": _ELICITATION,
        "ElicitationResult": _ELICITATION_RESULT,
    },
    "claude": {
        "ClaudeActivity": _CLAUDE_ACTIVITY,
        "TaskCreated": _CLAUDE_ACTIVITY,
        "TaskCompleted": _CLAUDE_ACTIVITY,
        "PostModelSwitch": _CLAUDE_ACTIVITY,
        "TeammateIdle": _CLAUDE_ACTIVITY,
        "SessionStart": _SESSION_START,
        "UserPromptSubmit": _USER_PROMPT,
        "PreToolUse": _PRE_TOOL,
        "PostToolUse": _POST_TOOL,
        "PostToolUseFailure": _FAILURE,
        "PermissionRequest": _PERMISSION_REQUEST,
        "PermissionDenied": _PERMISSION_DENIED,
        "Notification": _NOTIFICATION,
        "PreCompact": _PRE_COMPACT,
        "PostCompact": _POST_COMPACT,
        "SubagentStart": _SUBAGENT_START,
        "SubagentStop": _SUBAGENT_STOP,
        "Stop": _STOP,
        # Never a hook name: `_provider_event_rule` picks it for a Stop
        # whose `background_tasks` lists work still in flight.
        "StopBackground": _STOP_BACKGROUND,
        "StopFailure": _STOP_FAILURE,
        # Claude fires no hook when the person stops a turn with Esc. The
        # liveness sweep ends it from the session's own pid file and sends
        # this event, the way Codex's real Interrupt reduces.
        "Interrupt": _INTERRUPT,
        "SessionEnd": _SESSION_END,
        "Elicitation": _ELICITATION,
        "ElicitationResult": _ELICITATION_RESULT,
    },
    "devin": {
        "SessionStart": _SESSION_START,
        "UserPromptSubmit": _USER_PROMPT,
        "PreToolUse": _PRE_TOOL,
        "PostToolUse": _POST_TOOL,
        "PermissionRequest": _PERMISSION_REQUEST,
        "PostCompaction": _POST_COMPACT,
        "PostCompact": _POST_COMPACT,
        # Devin CLI emits no subagent events of its own -- the canonical
        # names are what a replayed normalized record arrives as, so the
        # table must still name them for it to reduce again.
        "SubagentStart": _SUBAGENT_START,
        "SubagentStop": _SUBAGENT_STOP,
        "Stop": _STOP,
        "SessionEnd": _SESSION_END,
    },
    "grok": {
        "SessionStart": _SESSION_START,
        "UserPromptSubmit": _USER_PROMPT,
        "PreToolUse": _PRE_TOOL,
        "PostToolUse": _POST_TOOL,
        "PostToolUseFailure": _FAILURE,
        "PermissionDenied": _PERMISSION_DENIED,
        "Notification": _NOTIFICATION,
        "PreCompact": _PRE_COMPACT,
        "PostCompact": _POST_COMPACT,
        "SubagentStart": _SUBAGENT_START,
        "SubagentStop": _SUBAGENT_STOP,
        "Stop": _STOP,
        "StopFailure": _STOP_FAILURE,
        # A turn that ended unfinished (Ctrl+C, a declined prompt, the turn
        # limit): the session stays open and idle, as after a Codex
        # Interrupt. The report can arrive after the next prompt's
        # UserPromptSubmit; a brief false idle then corrects itself at the
        # next hook, so no per-turn id is tracked for it.
        "StopCancelled": _INTERRUPT,
        # The persisted normalized record's canonical spelling: a replay
        # re-reads a StopCancelled as "Interrupt" and must still reduce it.
        "Interrupt": _INTERRUPT,
        "SessionEnd": _SESSION_END,
    },
    "cursor": {
        "sessionStart": _SESSION_START,
        "beforeSubmitPrompt": _USER_PROMPT,
        "preToolUse": _PRE_TOOL,
        "postToolUse": _POST_TOOL,
        "postToolUseFailure": _FAILURE,
        "beforeShellExecution": _PRE_TOOL,
        "afterShellExecution": _POST_TOOL,
        "beforeMCPExecution": _PRE_TOOL,
        "afterMCPExecution": _POST_TOOL,
        "subagentStart": _SUBAGENT_START,
        "subagentStop": _SUBAGENT_STOP,
        "preCompact": _PRE_COMPACT,
        "stop": _STOP,
        "stop:error": _STOP_FAILURE,
        "stop:aborted": _STOP_INTERRUPTED,
        "sessionEnd": _SESSION_END,
        "SessionStart": _SESSION_START,
        "UserPromptSubmit": _USER_PROMPT,
        "PreToolUse": _PRE_TOOL,
        "PostToolUse": _POST_TOOL,
        "PostToolUseFailure": _FAILURE,
        "SubagentStart": _SUBAGENT_START,
        "SubagentStop": _SUBAGENT_STOP,
        "PreCompact": _PRE_COMPACT,
        "Stop": _STOP,
        "StopFailure": _STOP_FAILURE,
        "StopInterrupted": _STOP_INTERRUPTED,
        "SessionEnd": _SESSION_END,
    },
    "hermes": {
        "on_session_start": _SESSION_START,
        "pre_llm_call": _USER_PROMPT,
        "pre_tool_call": _PRE_TOOL,
        "post_tool_call": _POST_TOOL,
        "subagent_start": _SUBAGENT_START,
        "subagent_stop": _SUBAGENT_STOP,
        "on_session_end": _SESSION_END,
        "on_session_end:completed": _STOP,
        "on_session_end:failed": _STOP_FAILURE,
        "on_session_end:interrupted": _STOP_INTERRUPTED,
        "on_session_end:incomplete": _STOP_INCOMPLETE,
        "on_session_finalize": _SESSION_FINALIZE,
        "api_request_error": _API_REQUEST_ERROR,
        "SessionStart": _SESSION_START,
        "UserPromptSubmit": _USER_PROMPT,
        "PreToolUse": _PRE_TOOL,
        "PostToolUse": _POST_TOOL,
        "SubagentStart": _SUBAGENT_START,
        "SubagentStop": _SUBAGENT_STOP,
        "SessionEnd": _SESSION_END,
        "HermesTurnEnd": _SESSION_END,
        "Stop": _STOP,
        "StopFailure": _STOP_FAILURE,
        "StopInterrupted": _STOP_INTERRUPTED,
        "StopIncomplete": _STOP_INCOMPLETE,
        "SessionFinalize": _SESSION_FINALIZE,
        "ApiRequestError": _API_REQUEST_ERROR,
    },
    "openclaw": {
        "SessionStart": _SESSION_START,
        "UserPromptSubmit": _USER_PROMPT,
        "Stop": _STOP,
        "SessionEnd": _SESSION_END,
    },
    "opencode": {
        "SessionStart": _SESSION_START,
        "UserPromptSubmit": _USER_PROMPT,
        "PreToolUse": _PRE_TOOL,
        "PostToolUse": _POST_TOOL,
        "PostToolUseFailure": _FAILURE,
        "PermissionRequest": _PERMISSION_REQUEST,
        "Notification": _NOTIFICATION,
        "PreCompact": _PRE_COMPACT,
        "PostCompact": _POST_COMPACT,
        "Stop": _STOP,
        "StopFailure": _STOP_FAILURE,
        "Interrupt": _INTERRUPT,
        "SessionEnd": _SESSION_END,
    },
    # Only the three names the installed Antigravity envelope emits, plus the
    # two outcome variants _antigravity_event_rule refines Stop into.
    # Antigravity's native PreInvocation/PostInvocation/PreToolUse names are
    # absent on purpose: two of them are never registered, and the third is a
    # config key that the envelope always replaces before ingest.
    #
    # There is deliberately no PostToolUseFailure row. Antigravity's PostToolUse
    # carries an `error` field that is just the tool's own exit status ("exit
    # status 1"), and its loop keeps running afterwards -- an agent whose test
    # command exits non-zero has NOT failed. Mapping that to a FAILED lifecycle
    # would blink the blocked light, which blinks until dealt with, for a
    # routine failing test. Antigravity establishes failure at Stop, via
    # terminationReason, and that is the only place this provider reads it.
    "antigravity": {
        "UserPromptSubmit": _USER_PROMPT,
        "PostToolUse": _POST_TOOL,
        "Stop": _STOP,
        "StopFailure": _STOP_FAILURE,
        "StopIncomplete": _STOP_INCOMPLETE,
    },
    # Kiro installs exactly the five lifecycle hooks its agent files
    # support; there is no ask- or failure-shaped event to map.
    "kiro": {
        "SessionStart": _SESSION_START,
        "UserPromptSubmit": _USER_PROMPT,
        "PreToolUse": _PRE_TOOL,
        "PostToolUse": _POST_TOOL,
        "Stop": _STOP,
        "StopFailure": _STOP_FAILURE,
    },
    # The pi extension translates pi's own events to these canonical names;
    # pi has no human tool-permission event (its `tool_call` gate asks an
    # extension, not a person), so a PermissionRequest here would be a
    # future pi's, not 0.73.1's.
    "pi": {
        "SessionStart": _SESSION_START,
        "UserPromptSubmit": _USER_PROMPT,
        "PreToolUse": _PRE_TOOL,
        "PostToolUse": _POST_TOOL,
        "PermissionRequest": _PERMISSION_REQUEST,
        "Stop": _STOP,
        "SessionEnd": _SESSION_END,
    },

}

# A failure callback can also report a cancellation or omit the outcome.
for _rules in _PROVIDER_EVENT_RULES.values():
    if "StopFailure" in _rules:
        _rules.setdefault("StopInterrupted", _STOP_INTERRUPTED)
        _rules.setdefault("StopIncomplete", _STOP_INCOMPLETE)

# An unmapped notification type is safe by default: it stays inert and never
# degrades the source (provider_facts_for_record). Map a type only when it
# waits on the owner, with dated evidence for that.
_NOTIFICATION_KINDS: Final[dict[str, dict[str, NotificationKind]]] = {
    "claude": {
        "permission_prompt": NotificationKind.PERMISSION_REQUEST,
        "input_required": NotificationKind.INPUT_REQUIRED,
        "completed": NotificationKind.WORK_COMPLETED,
        "failed": NotificationKind.WORK_FAILED,
        # An MCP server's form or link dialog, and a dialog of Claude's own
        # (a teammate's setup, a computer-use action, a notice to accept):
        # each waits on the owner, and none names a request to answer.
        "elicitation_dialog": NotificationKind.INPUT_REQUIRED,
        "elicitation_url_dialog": NotificationKind.INPUT_REQUIRED,
        "agent_needs_input": NotificationKind.INPUT_REQUIRED,
    },
    "grok": {
        "permission_prompt": NotificationKind.PERMISSION_REQUEST,
        "input_required": NotificationKind.INPUT_REQUIRED,
        "completed": NotificationKind.WORK_COMPLETED,
        "failed": NotificationKind.WORK_FAILED,
    },
    "opencode": {
        "permission_prompt": NotificationKind.PERMISSION_REQUEST,
        "input_required": NotificationKind.INPUT_REQUIRED,
        "completed": NotificationKind.WORK_COMPLETED,
        "failed": NotificationKind.WORK_FAILED,
    },
}


def _record_matches_provider_table(record: NormalizedProviderRecord) -> bool:
    if (
        record.source_key.adapter_id != "hooks"
        or record.source_key.capability_id != _LIVE_EVENTS_CAPABILITY
    ):
        return False
    rules = _PROVIDER_EVENT_RULES.get(record.source_key.provider_id)
    if rules is None or not any(
        rule.event_name is record.event_name for rule in rules.values()
    ):
        return False
    if record.event_name is not ProviderEventName.NOTIFICATION:
        return record.notification_kind is None
    if record.notification_kind is None:
        return True
    return record.notification_kind in _NOTIFICATION_KINDS.get(
        record.source_key.provider_id,
        {},
    ).values()

_EVENT_ID_FIELDS: Final = ("event_id", "eventId", "hook_event_id", "hookEventId")
# These records carry diagnostics without evidence of a source outage.
_SOURCE_NEUTRAL_INERT_DIAGNOSTICS: Final = UNUSABLE_HOOK_DIAGNOSTICS | {"unknown_notification_kind"}
#: Diagnostics that describe one record's limits, not the source's health.
_RECORD_LEVEL_DIAGNOSTICS: Final = frozenset(
    {
        "missing_request_identity",
        "request_capability_unavailable",
        "insufficient_request_authority",
    }
)
_REQUEST_ID_FIELDS: Final = (
    "request_id",
    "requestId",
    "permission_request_id",
    "permissionRequestId",
    # Claude Code's MCP Elicitation / ElicitationResult pair.
    "elicitation_id",
)
_SEQUENCE_FIELDS: Final = ("sequence", "event_sequence", "eventSequence")
_NOTIFICATION_KIND_FIELDS: Final = ("notification_type", "notificationType")
_TOOL_RESULT_EVENTS: Final = {
    ProviderEventName.POST_TOOL_USE, ProviderEventName.POST_TOOL_USE_FAILURE, ProviderEventName.PERMISSION_DENIED,
}
_TOOL_CALL_EVENTS: Final = _TOOL_RESULT_EVENTS | {ProviderEventName.PRE_TOOL_USE}
_PERMISSION_STREAM_EVENTS: Final = _TOOL_CALL_EVENTS | {
    ProviderEventName.PERMISSION_REQUEST, ProviderEventName.SESSION_END, ProviderEventName.SUBAGENT_STOP,
}
_TOOL_ID_PROVIDERS: Final = {"claude", "codex", "devin", "grok"}
TOOL_CALL_REQUEST_PREFIX: Final = "tool:"


def _optional_exact(value: object, expected: type[object]) -> bool:
    return value is None or type(value) is expected


def _valid_source_key(value: object) -> bool:
    if type(value) is not SourceKey:
        return False
    components = (
        value.provider_id,
        value.adapter_id,
        value.source_instance_id,
        value.capability_id,
    )
    if not all(type(component) is str for component in components):
        return False
    try:
        ProviderIdentifier(value.provider_id)
        AdapterIdentifier(value.adapter_id)
        SourceInstanceIdentifier(value.source_instance_id)
        CapabilityIdentifier(value.capability_id)
    except ContractValidationError:
        return False
    return True


def _safe_label(source_key: SourceKey, work_id: WorkIdentifier | None) -> str:
    provider_label = _PRODUCT_PROVIDER_LABELS.get(source_key.provider_id, "Provider")
    if work_id is None:
        return provider_label
    return f"{provider_label} {work_id.value}"


def _devin_clean_label(text: str) -> str | None:
    """Collapse a free-text name to the bound the canonical work applies:
    printable, whitespace-folded, capped."""
    clean = "".join(char for char in " ".join(text.split()) if char.isprintable())
    clean = clean[:_DEVIN_WORKER_LABEL_CAP].rstrip()
    return clean or None


def _devin_worker_label(record: HookEvent) -> str | None:
    """The bounded piece of content a Devin worker row carries.

    ``sidekick`` has no title of its own; ``run_subagent``'s title is the
    name the user gave the sub-agent, and a resumed call's ``resume``
    handle is the name of the agent it resumes. An empty or missing
    handle falls back to the opaque ``Devin <work id>`` label.
    """
    tool = _devin_tool_name(record)
    if tool == "sidekick":
        return "Sidekick"
    if tool != "run_subagent":
        return None
    tool_input = _devin_tool_input(record)
    if tool_input is None:
        return None
    # ``resume`` first: when it names an agent, that handle is the
    # worker's identity (the id is keyed on it); a fresh call's ``title``
    # names the task it was given.
    for field in ("resume", "title"):
        value = tool_input.get(field)
        if type(value) is str and value.strip():
            # A field that cleans to nothing must not hide the next one.
            clean = _devin_clean_label(value)
            if clean:
                return clean
    return None


def _devin_session_label(record: HookEvent) -> str | None:
    """The one name a Devin session earns: its own title field when the
    payload carries one, else the prompt it was opened with -- the work
    id is a generated slug ("cubic-class"), which is nobody's label."""
    if type(record.raw) is not dict:
        return None
    # Only the session's own start event carries a trustworthy title:
    # a stray ``title`` on a Notification or tool payload would pin the
    # name for good -- the first real label wins and never unwins.
    if record.event_name == "SessionStart":
        for field in ("title", "session_title", "sessionTitle"):
            value = record.raw.get(field)
            if type(value) is str and value.strip():
                clean = _devin_clean_label(value)
                if clean:
                    return clean
    if record.event_name == "UserPromptSubmit":
        prompt = record.raw.get("prompt")
        if type(prompt) is str and prompt.strip():
            return _devin_clean_label(prompt)
    return None


def _devin_persisted_label(record: HookEvent, fallback: str) -> str | None:
    """A replayed normalized record no longer carries ``tool_input``; the
    safe label it was persisted with is the title the start event chose."""
    if type(record.raw) is not dict:
        return None
    stored = record.raw.get("safe_label")
    if type(stored) is not str or not stored or stored == fallback:
        return None
    if not stored.isprintable() or len(stored) > MAX_SAFE_LABEL_LENGTH:
        return None
    return stored


def _diagnostic(identifier: str) -> ProviderFactDiagnostic:
    return ProviderFactDiagnostic(DiagnosticIdentifier(identifier), 1)


def _inert(source_key: SourceKey, occurred_at_epoch: float, identifier: str) -> InertProviderRecord:
    return InertProviderRecord(source_key, occurred_at_epoch, _diagnostic(identifier))


def _event_epoch(record: HookEvent) -> float | None:
    if type(record.logged_at) is not datetime:
        return None
    try:
        if record.logged_at.tzinfo is None or record.logged_at.utcoffset() is None:
            return None
        epoch = record.logged_at.timestamp()
    except (OverflowError, OSError, ValueError):
        return None
    return float(epoch) if _finite_nonnegative(epoch) else None


def _first_raw_value(raw: object, fields: tuple[str, ...]) -> object | None:
    if type(raw) is not dict:
        return None
    for field in fields:
        if field in raw:
            return raw[field]
    return None


def _work_identifier(value: object) -> WorkIdentifier | None:
    if type(value) is not str:
        return None
    try:
        return WorkIdentifier(value)
    except ProviderFactValidationError:
        return None


def _opaque_provider_identity(value: object, *, max_bytes: int) -> bool:
    if type(value) is not str:
        return False
    try:
        encoded = value.encode("ascii")
    except UnicodeEncodeError:
        return False
    return bool(
        encoded
        and len(encoded) <= max_bytes
        and _OPAQUE_PROVIDER_IDENTITY.fullmatch(value)
        and not _CREDENTIAL_SHAPED_IDENTITY.search(value)
    )


def _cursor_work_identity(record: HookEvent) -> tuple[bool, WorkIdentifier | None]:
    raw = record.raw
    if type(raw) is dict and "conversation_id" not in raw and raw.get("payload_truncated") is True:
        raw = dict(raw, conversation_id=raw.get("session_id") or raw.get("sessionId"))
    if type(raw) is not dict or "conversation_id" not in raw:
        return True, _work_identifier(
            record.agent_id if record.agent_id is not None else record.session_id
        )
    conversation_id = raw["conversation_id"]
    if not _opaque_provider_identity(conversation_id, max_bytes=128):
        return False, None
    for alias in ("session_id", "sessionId"):
        if alias in raw and (
            type(raw[alias]) is not str or raw[alias] != conversation_id
        ):
            return False, None
    if record.session_id is not None and (
        type(record.session_id) is not str or record.session_id != conversation_id
    ):
        return False, None
    if record.agent_id is not None:
        return False, None
    digest = hashlib.sha256()
    digest.update(_CURSOR_CONVERSATION_HASH_DOMAIN)
    digest.update(conversation_id.encode("ascii"))
    return True, WorkIdentifier(digest.hexdigest())


def _hermes_work_identity(record: HookEvent) -> tuple[bool, WorkIdentifier | None]:
    raw = record.raw
    raw_session = raw.get("session_id") if type(raw) is dict else None
    if type(raw) is dict and "session_id" in raw:
        if (
            not _opaque_provider_identity(raw_session, max_bytes=64)
            or record.session_id != raw_session
        ):
            return False, None
    work_value = record.agent_id if record.agent_id is not None else record.session_id
    if work_value is not None and not _opaque_provider_identity(work_value, max_bytes=64):
        return False, None
    if type(raw) is dict:
        hermes_identity_aliases(raw)
    if work_value is not None:
        canonical = resolve_hermes_key("hermes:session:" + work_value)
        if canonical is None:
            return False, None
        work_value = canonical.split(":", 2)[2]
    work_id = _work_identifier(work_value)
    return (work_value is None or work_id is not None), work_id


def _antigravity_work_identity(record: HookEvent) -> tuple[bool, WorkIdentifier | None]:
    """conversationId is the ONLY name Antigravity gives a unit of work.

    Its payload has no session_id, no turn id and no agent id, so this is the
    single field the whole provider hangs on. It is read straight out of the
    installed bridge's envelope and held to the same opaque-identifier rule as
    every other provider's identity: a value that is not a plain bounded token
    -- or that looks like a credential -- fails the event closed rather than
    becoming a row label the ledger would then display.
    """
    envelope = _antigravity_envelope(record)
    if envelope is None or "conversationId" not in envelope:
        return True, None
    if not _opaque_provider_identity(envelope["conversationId"], max_bytes=64):
        return False, None
    return True, _work_identifier(envelope["conversationId"])


def _devin_effective_agent_id(record: HookEvent) -> str | None:
    return (
        record.agent_id
        if record.agent_id is not None
        else _devin_subagent_agent_id(record)
    )


def _devin_work_identity(record: HookEvent) -> tuple[bool, WorkIdentifier | None]:
    work_value = _devin_effective_agent_id(record)
    if work_value is None:
        work_value = record.session_id
    return True, _work_identifier(work_value)


def _provider_work_identity(
    provider: str,
    record: HookEvent,
) -> tuple[bool, WorkIdentifier | None]:
    if provider == "cursor":
        return _cursor_work_identity(record)
    if provider == "hermes":
        return _hermes_work_identity(record)
    if provider == "antigravity":
        return _antigravity_work_identity(record)
    if provider == "devin":
        return _devin_work_identity(record)
    work_value = record.agent_id if record.agent_id is not None else record.session_id
    return True, _work_identifier(work_value)


def _request_identifier(value: object) -> RequestIdentifier | None:
    if type(value) is not str:
        return None
    try:
        return RequestIdentifier(value)
    except ProviderFactValidationError:
        return None


# Fields a hook payload carries for the question itself but not for the
# tool call: Codex puts its escalation justification in tool_input as
# ``description``, so PermissionRequest and PostToolUse would disagree.
_REQUEST_SIGNATURE_IGNORED_INPUT: Final = frozenset({"description", "justification"})
# The shim's fingerprint of an input it could not keep: 16 lowercase hex digits.
_PAYLOAD_FINGERPRINT: Final = re.compile(r"[0-9a-f]{16}")
# Claude's AskUserQuestion is asked without ``answers`` and runs with them
# (the owner's picks, from its own prompt or through the decide lane's
# updatedInput): the question is the same request either way.
_REQUEST_SIGNATURE_IGNORED_ANSWERS: Final = {"AskUserQuestion": frozenset({"answers"})}


def _derived_request_identifier(record: HookEvent) -> RequestIdentifier | None:
    """Name an unkeyed ask from its turn, working directory and input, even if the shim truncated it."""
    raw = record.raw if type(record.raw) is dict else {}
    tool_name = raw.get("tool_name")
    if type(tool_name) is not str or not tool_name:
        tool_name = record.tool_name
    tool_input = raw.get("tool_input")
    unfingerprinted_truncated = False
    if type(tool_input) is not dict and raw.get(PAYLOAD_TRUNCATED_FIELD) is True:
        tool_input = {PAYLOAD_TRUNCATED_FIELD: True}
        fingerprint = raw.get(PAYLOAD_FINGERPRINT_FIELD)
        if type(fingerprint) is str and _PAYLOAD_FINGERPRINT.fullmatch(fingerprint):
            tool_input[PAYLOAD_FINGERPRINT_FIELD] = fingerprint
        else:
            unfingerprinted_truncated = True
    if type(tool_name) is not str or not tool_name or type(tool_input) is not dict:
        return None
    scope = raw.get("turn_id")
    if type(scope) is not str or not scope:
        scope = record.turn_id
    if type(scope) is not str or not scope:
        scope = record.session_id if type(record.session_id) is str else ""
    cwd = raw.get("cwd")
    if type(cwd) is not str or not cwd:
        cwd = record.cwd if type(record.cwd) is str and record.cwd else None
    ignored_answers = _REQUEST_SIGNATURE_IGNORED_ANSWERS.get(tool_name, frozenset())
    signature = {
        key: value
        for key, value in tool_input.items()
        if type(key) is str
        and key not in _REQUEST_SIGNATURE_IGNORED_INPUT
        and key not in ignored_answers
    }
    components: list[object] = [scope, tool_name, signature]
    if cwd is not None:
        components.append(cwd)
    try:
        encoded = json.dumps(
            components, sort_keys=True, separators=(",", ":"), default=str
        )
    except (TypeError, ValueError):
        return None
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]
    prefix = "derived:truncated:" if unfingerprinted_truncated else "derived:"
    return _request_identifier(f"{prefix}{digest}")


def _record_request_identifier(record: HookEvent) -> RequestIdentifier | None:
    """The payload's own request id, else the derived turn-and-call one."""
    request_id = _request_identifier(_first_raw_value(record.raw, _REQUEST_ID_FIELDS))
    if request_id is None and (
        record.event_name in {"PermissionRequest", "PermissionDenied"} or _codex_question_rule(record) is not None
    ):
        request_id = tool_call_request_id(record)
    if record.provider in {"claude", "codex"} and record.event_name in {"PostToolUse", "PostToolUseFailure"}:
        return request_id
    if request_id is None and record.event_name != "PermissionDenied":
        request_id = _derived_request_identifier(record)
    return request_id


def tool_call_request_id(record: HookEvent) -> RequestIdentifier | None:
    if record.provider not in _TOOL_ID_PROVIDERS:
        return None
    value = _first_raw_value(record.raw, ("tool_use_id", "toolUseId"))
    return _request_identifier(f"{TOOL_CALL_REQUEST_PREFIX}{value}") if type(value) is str and value else None


def hook_request_identity(record: object) -> str | None:
    """The request id a request-shaped hook record is keyed on in canonical
    state -- the same one ``minimize_hook_event`` writes. The decide lane
    parks a PermissionRequest under it, so an answer reaches exactly the
    request the card shows, and the matching PostToolUse releases it."""
    if type(record) is not HookEvent:
        return None
    request_id = _record_request_identifier(record)
    return None if request_id is None else request_id.value


def _event_token(value: object) -> EventToken | None:
    if type(value) is not str:
        return None
    try:
        return EventToken(value)
    except ProviderFactValidationError:
        return None


def _sequence(raw: object) -> int | None:
    value = _first_raw_value(raw, _SEQUENCE_FIELDS)
    if type(value) is int and 0 <= value <= MAX_PROVIDER_SEQUENCE:
        return value
    return None


def _derived_event_token(
    source_key: SourceKey,
    event_name: ProviderEventName,
    occurred_at_epoch: float,
    work_id: WorkIdentifier | None,
    request_id: RequestIdentifier | None,
    sequence: int | None,
    activity: ClaudeActivityUpdate | None = None,
) -> EventToken:
    digest = hashlib.sha256()
    # Repeated unkeyed asks share an ID. Keep each admission's time so the
    # second ask can include calls that started after the first one.
    distinct_admission = (
        source_key.provider_id in {"claude", "codex"} and event_name is ProviderEventName.PERMISSION_REQUEST
        and request_id is not None and request_id.value.startswith("derived:")
    )
    values = (
        source_key.provider_id,
        source_key.adapter_id,
        source_key.source_instance_id,
        source_key.capability_id,
        event_name.value,
        # The whole second only: the token is the dedupe key for one event
        # delivered twice (a hook registered at two config levels), and
        # those copies arrive milliseconds apart with different stamps.
        format(occurred_at_epoch if distinct_admission else math.floor(occurred_at_epoch), ".6f"),
        "" if work_id is None else work_id.value,
        "" if request_id is None else request_id.value,
        "" if sequence is None else str(sequence),
    )
    if activity is not None and activity.kind != "turn_boundary":
        values += (activity.kind, activity.value)
    for value in values:
        encoded = value.encode("utf-8")
        digest.update(len(encoded).to_bytes(4, "big"))
        digest.update(encoded)
    return EventToken(digest.hexdigest())


def _contract_matches_source(
    source_key: SourceKey,
    contract: NegotiatedProviderContract,
) -> bool:
    if type(contract) is not NegotiatedProviderContract:
        return False
    if contract.status not in {ContractStatus.SUPPORTED, ContractStatus.PARTIAL}:
        return False
    if (
        contract.provider_id.value != source_key.provider_id
        or contract.adapter_id.value != source_key.adapter_id
        or contract.source_instance_id.value != source_key.source_instance_id
    ):
        return False
    return any(
        capability.identifier.value == source_key.capability_id
        for capability in contract.observation_capabilities
    )


def _has_observation_capability(
    contract: NegotiatedProviderContract,
    capability_id: str,
) -> bool:
    return any(
        capability.identifier.value == capability_id
        for capability in contract.observation_capabilities
    )


def _notification_kind(
    provider: str,
    raw: object,
) -> tuple[bool, NotificationKind | None]:
    present = type(raw) is dict and any(
        field in raw for field in _NOTIFICATION_KIND_FIELDS
    )
    value = _first_raw_value(raw, _NOTIFICATION_KIND_FIELDS)
    if type(value) is not str:
        return present, None
    return present, _NOTIFICATION_KINDS.get(provider, {}).get(value)


def _native_event_name(raw: object) -> str | None:
    if type(raw) is not dict:
        return None
    value = raw.get("hook_event_name")
    return value if type(value) is str else None


def _cursor_event_rule(record: HookEvent) -> tuple[_EventRule | None, str | None]:
    rules = _PROVIDER_EVENT_RULES["cursor"]
    rule = rules.get(record.event_name)
    native = _native_event_name(record.raw)
    if native != "stop" and record.event_name != "stop":
        return rule, None
    raw = record.raw
    if type(raw) is not dict or "status" not in raw:
        return rule, None
    status = raw["status"]
    if type(status) is not str:
        return None, "invalid_provider_outcome"
    status_rule = {
        "completed": _STOP,
        "error": _STOP_FAILURE,
        "aborted": _STOP_INTERRUPTED,
    }.get(status)
    if status_rule is None:
        return None, "invalid_provider_outcome"
    return status_rule, None


def _hermes_outcome_value(
    raw: dict[object, object],
    field: str,
) -> tuple[bool, bool, object]:
    extra = raw.get("extra")
    top_present = field in raw
    extra_present = type(extra) is dict and field in extra
    if top_present and extra_present:
        top_value = raw[field]
        extra_value = extra[field]
        valid = (
            type(top_value) is bool
            and type(extra_value) is bool
            and top_value is extra_value
        )
        return True, valid, top_value if valid else None
    if top_present:
        value = raw[field]
        return True, type(value) is bool, value
    if extra_present:
        value = extra[field]
        return True, type(value) is bool, value
    return False, False, None


def _hermes_event_rule(record: HookEvent) -> tuple[_EventRule | None, str | None]:
    rules = _PROVIDER_EVENT_RULES["hermes"]
    rule = rules.get(record.event_name)
    native = _native_event_name(record.raw)
    if native != "on_session_end" and record.event_name != "HermesTurnEnd":
        return rule, None
    raw = record.raw
    if type(raw) is not dict:
        return rule, None
    values = tuple(
        _hermes_outcome_value(raw, field)
        for field in ("completed", "failed", "interrupted")
    )
    if not any(present for present, _valid, _value in values):
        return (_STOP_INCOMPLETE if native == "on_session_end" else rule), None
    if not all(present and valid for present, valid, _value in values):
        return None, "invalid_provider_outcome"
    completed, failed, interrupted = (
        value for _present, _valid, value in values
    )
    if sum((completed, failed, interrupted)) > 1:
        return None, "invalid_provider_outcome"
    if completed:
        return _STOP, None
    if failed:
        return _STOP_FAILURE, None
    if interrupted:
        return _STOP_INTERRUPTED, None
    return _STOP_INCOMPLETE, None


def _antigravity_envelope(record: HookEvent) -> dict[object, object] | None:
    raw = record.raw
    if type(raw) is not dict:
        return None
    envelope = raw.get(_ANTIGRAVITY_ENVELOPE_KEY)
    return envelope if type(envelope) is dict else None


def _antigravity_event_rule(record: HookEvent) -> tuple[_EventRule | None, str | None]:
    """Refine Antigravity's single Stop event into its real outcome.

    Antigravity fires one `Stop` when the execution loop terminates and says
    why in `terminationReason`. Its own documentation lists the values with an
    "e.g.", so the set is explicitly OPEN -- an unlisted reason is a reason
    this build has not seen, not a malformed payload, and it still means the
    loop ended. That is why an unrecognized string lands on STOP_INCOMPLETE
    (lifecycle UNKNOWN, no next actor) rather than being dropped: dropping a
    Stop would leave the work ACTIVE in the ledger forever. A non-string, by
    contrast, really is malformed and fails closed.

    `fullyIdle` is honoured for the reason this project already learned once:
    a parent is not finished while work it started is still running. When
    Antigravity says background tasks remain, COMPLETED would be a lie.
    """
    rules = _PROVIDER_EVENT_RULES["antigravity"]
    rule = rules.get(record.event_name)
    if record.event_name != "Stop":
        return rule, None
    envelope = _antigravity_envelope(record)
    if envelope is None:
        return rule, None

    fully_idle = envelope.get("fullyIdle")
    if "fullyIdle" in envelope and type(fully_idle) is not bool:
        return None, "invalid_provider_outcome"

    reason = envelope.get("terminationReason")
    if reason is not None and type(reason) is not str:
        return None, "invalid_provider_outcome"
    error = envelope.get("error")
    if error is not None and type(error) is not str:
        return None, "invalid_provider_outcome"

    # The documentation writes the reasons in lower case; T3 Code's sessions
    # report them in upper case (upstream SidePulse #111).
    reason = reason.strip().lower() if reason else reason
    if reason == "error" or (not reason and error):
        return _STOP_FAILURE, None
    if reason in {"user_canceled", "user_cancelled"}:
        return _STOP_INTERRUPTED, None
    if fully_idle is False:
        return _STOP_INCOMPLETE, None
    if not reason or reason == "model_stop":
        return _STOP, None
    return _STOP_INCOMPLETE, None


def _devin_tool_name(record: HookEvent) -> str | None:
    name = record.tool_name
    if type(name) is str:
        return name
    if type(record.raw) is dict:
        raw_name = record.raw.get("tool_name")
        return raw_name if type(raw_name) is str else None
    return None


def _devin_tool_input(record: HookEvent) -> dict[object, object] | None:
    if type(record.raw) is not dict:
        return None
    value = record.raw.get("tool_input")
    return value if type(value) is dict else None


def _devin_subagent_agent_id(record: HookEvent) -> str | None:
    """The synthetic work id a Devin sub-agent tool call stands for.

    A foreground ``run_subagent`` call is the worker's whole lifespan:
    PreToolUse opens it, the matching PostToolUse closes it. A backgrounded
    call's PostToolUse is only the PARENT finishing its launch -- the
    worker runs on until the session ends -- so that record keeps the
    parent identity. ``resume`` names an existing agent by its own handle,
    so a resumed call is tracked as its own worker (keyed on that handle);
    the original title-keyed row lives on until the session ends or goes
    stale.

    Known limitation, verified against the live hook stream: Devin's
    payload carries only ``tool_name``/``tool_input``/``tool_response`` --
    no per-call id -- so two CONCURRENT ``run_subagent`` calls sharing a
    title alias onto one worker: the second PreToolUse is a no-op start
    and the first PostToolUse completes the shared row. With no stable
    per-call key available, that is the best a stateless id can do.
    """
    if record.provider != "devin":
        return None
    if record.event_name not in {"PreToolUse", "PostToolUse"}:
        return None
    if type(record.session_id) is not str or not record.session_id:
        return None
    tool = _devin_tool_name(record)
    if tool == "sidekick":
        # Scoped to the session: sidekick calls in two sessions must not
        # share a WorkKey -- one session's PostToolUse would complete the
        # other's worker.
        digest = hashlib.sha256(record.session_id.encode()).hexdigest()
        return f"{_DEVIN_SIDEKICK_ID_PREFIX}{digest[:_DEVIN_SUBAGENT_DIGEST_LENGTH]}"
    if tool != "run_subagent":
        return None
    tool_input = _devin_tool_input(record)
    if (
        record.event_name == "PostToolUse"
        and tool_input is not None
        and tool_input.get("is_background")
    ):
        return None
    handle = None
    if tool_input is not None:
        resume = tool_input.get("resume")
        if type(resume) is str and resume:
            handle = resume
        else:
            title = tool_input.get("title")
            if type(title) is str and title:
                handle = title
    if handle is None:
        return None
    digest = hashlib.sha256(f"{record.session_id}:{handle}".encode()).hexdigest()
    return f"{DEVIN_SUBAGENT_WORK_PREFIX}{digest[:_DEVIN_SUBAGENT_DIGEST_LENGTH]}"


def _devin_event_rule(record: HookEvent) -> tuple[_EventRule | None, str | None]:
    rules = _PROVIDER_EVENT_RULES["devin"]
    rule = rules.get(record.event_name)
    if _devin_subagent_agent_id(record) is None:
        return rule, None
    if record.event_name == "PreToolUse":
        return _SUBAGENT_START, None
    return _SUBAGENT_STOP, None


def _codex_question_rule(record: HookEvent) -> _EventRule | None:
    """A Codex question tool's call is an ask; its result is the answer.

    Codex raises no other hook for a question. ``request_user_input`` blocks
    until the person answers. ``request_user_input_async`` returns at once
    with ``{"accepted": true}``, which only says the question is on screen:
    it stays open until the next prompt or the end of the turn.
    """
    if record.provider != "codex" or type(record.tool_name) is not str:
        return None
    tool = record.tool_name.rsplit(".", 1)[-1]
    if tool not in {"request_user_input", "request_user_input_async"}:
        return None
    if record.event_name == "PreToolUse":
        return _ELICITATION
    if record.event_name not in {"PostToolUse", "PostToolUseFailure"}:
        return None
    if tool == "request_user_input_async" and record.event_name == "PostToolUse":
        response = record.raw.get("tool_response") if type(record.raw) is dict else None
        if type(response) is str:
            try:
                response = json.loads(response)
            except ValueError:
                response = None
        if type(response) is dict and response.get("accepted") is True:
            return _ELICITATION
    return _ELICITATION_RESULT


def _provider_event_rule(record: HookEvent) -> tuple[_EventRule | None, str | None]:
    if record.provider == "cursor":
        return _cursor_event_rule(record)
    if record.provider == "hermes":
        return _hermes_event_rule(record)
    if record.provider == "antigravity":
        return _antigravity_event_rule(record)
    if record.provider == "devin":
        return _devin_event_rule(record)
    if record.provider == "claude" and record.event_name == "Stop" and running_background_tasks(record.raw):
        return _STOP_BACKGROUND, None
    question = _codex_question_rule(record)
    if question is not None:
        return question, None
    if is_compaction_boundary(record):
        # The session Claude restarts after compacting is the same turn, or
        # the same finished one: not a new idle session.
        return _POST_COMPACT, None
    return _PROVIDER_EVENT_RULES.get(record.provider, {}).get(record.event_name), None


def is_compaction_boundary(record: HookEvent) -> bool:
    """Claude Code's SessionStart after a compaction (``source: "compact"``)."""
    return (
        record.provider == "claude"
        and record.event_name == "SessionStart"
        and isinstance(record.raw, Mapping)
        and record.raw.get("source") == "compact"
    )


#: A background task's status that says it is over. Claude Code lists only
#: tasks in flight, so these are a guard, not the expected case.
_FINISHED_TASK_STATUSES: Final = frozenset({
    "completed", "complete", "done", "finished", "failed", "error", "errored",
    "killed", "cancelled", "canceled", "stopped", "timed_out", "timeout",
})
#: No Stop is read past this many task entries.
MAX_BACKGROUND_TASKS_READ: Final = 64


def running_background_tasks(raw: object) -> int:
    """How many tasks a Claude Code Stop hook says are still in flight.

    The hook's ``background_tasks`` array holds one entry per task (a shell
    job, a monitor, a background subagent, a workflow), each with a
    ``status``. Only the count is read: never a task's description or its
    command line, which can hold anything the person typed. A payload with
    no array, or a malformed one, counts none, so the turn completes as it
    always did.
    """
    tasks = raw.get("background_tasks") if isinstance(raw, Mapping) else None
    if not isinstance(tasks, list):
        return 0
    running = 0
    for task in tasks[:MAX_BACKGROUND_TASKS_READ]:
        if not isinstance(task, Mapping):
            continue
        status = task.get("status")
        if isinstance(status, str) and status.strip() and status.strip().lower() not in _FINISHED_TASK_STATUSES:
            running += 1
    return running


_CAPACITY_ERRORS = frozenset({
    "429", "ratelimit", "ratelimiterror", "ratelimitexceeded", "toomanyrequests", "resourceexhausted",
    "usagelimitexceeded", "quotaexceeded", "quotaexhausted", "insufficientquota",
    "billingerror", "spendcap", "spendcapexceeded", "insufficientcredits",
    "overloaded", "overloadederror", "serveroverloaded", "sessionbudgetexceeded",
})
_CANCEL_ERRORS = frozenset({
    "aborterror", "messageabortederror", "aborted", "cancelled", "canceled",
    "cancellederror", "cancelederror", "interrupted", "usercancelled", "usercanceled",
})
_ERROR_IDENTIFIER = re.compile(r"[A-Za-z0-9._:-]{1,64}")


def _stop_failure_outcome(record: HookEvent) -> tuple[_EventRule, ProviderTerminalCause]:
    if record._terminal_provenance is _CODEX_TRANSCRIPT_USAGE_LIMIT_PROVENANCE:
        return _STOP_FAILURE, ProviderTerminalCause.CODEX_USAGE_LIMIT
    raw = record.raw
    error = raw.get("error")
    envelope = _antigravity_envelope(record) if record.provider == "antigravity" else None
    if envelope is not None and error is None:
        error = envelope.get("error")
    values = [raw.get("error_name"), raw.get("error_code"), raw.get("status_code"), raw.get("statusCode")]
    if isinstance(error, dict):
        values.extend(error.get(field) for field in ("name", "code", "type", "status", "statusCode"))
        data = error.get("data")
        if isinstance(data, dict):
            values.extend(data.get(field) for field in ("code", "status", "statusCode"))
    else:
        values.append(error)
    identifiers = {
        re.sub(r"[^a-z0-9]", "", str(value).lower())
        for value in values
        if type(value) in {str, int} and _ERROR_IDENTIFIER.fullmatch(str(value))
    }
    if identifiers & _CANCEL_ERRORS:
        return _STOP_INTERRUPTED, ProviderTerminalCause.NONE
    # Codex's raw hook can report a generic rate limit, but its private
    # usage-limit marker needs the trusted transcript outcome above.
    capacity_identifiers = _CAPACITY_ERRORS
    if record.provider == "codex":
        capacity_identifiers = capacity_identifiers - {"usagelimitexceeded"}
    if identifiers & capacity_identifiers:
        cause = (
            ProviderTerminalCause.CLAUDE_RATE_LIMIT
            if record.provider == "claude" and error == "rate_limit"
            else ProviderTerminalCause.CAPACITY_LIMIT
        )
        return _STOP_FAILURE, cause
    # An older OpenCode bridge forwarded both aborts and errors as an
    # empty StopFailure. Keep that ambiguous outcome quiet.
    if record.provider == "opencode" and not any(
        type(value) is int or (type(value) is str and value.strip())
        for value in values
    ) and not (isinstance(error, dict) and error):
        return _STOP_INCOMPLETE, ProviderTerminalCause.NONE
    return _STOP_FAILURE, ProviderTerminalCause.NONE


def hook_stop_failure_outcome(record: HookEvent) -> tuple[WorkLifecycle, ProviderTerminalCause]:
    """Project StopFailure in a raw transcript or a normalized hook log."""
    if record.raw.get("record_kind") == "normalized":
        cause = record.raw.get("terminal_cause")
        if cause in (
            ProviderTerminalCause.CODEX_USAGE_LIMIT.value, ProviderTerminalCause.CLAUDE_RATE_LIMIT.value,
            ProviderTerminalCause.CAPACITY_LIMIT.value,
        ):
            return WorkLifecycle.FAILED, ProviderTerminalCause(cause)
        return WorkLifecycle.FAILED, ProviderTerminalCause.NONE
    rule, cause = _stop_failure_outcome(record)
    return WorkLifecycle.FAILED if rule is _STOP_FAILURE else WorkLifecycle.UNKNOWN, cause


def minimize_hook_event(
    record: HookEvent,
    *,
    source_key: SourceKey,
    contract: NegotiatedProviderContract,
    observation_authority: ObservationAuthority,
) -> NormalizedProviderRecord | InertProviderRecord:
    """Copy only allowlisted typed scalars from one legacy hook event."""
    if not _valid_source_key(source_key):
        raise ProviderAdapterValidationError("invalid source key")
    if type(observation_authority) is not ObservationAuthority:
        raise ProviderAdapterValidationError("invalid observation authority")
    if type(record) is not HookEvent:
        return _inert(source_key, 0.0, "invalid_hook_event")

    occurred_at = _event_epoch(record)
    if occurred_at is None:
        return _inert(source_key, 0.0, "invalid_event_time")
    if not _contract_matches_source(source_key, contract) or (
        source_key.capability_id != _LIVE_EVENTS_CAPABILITY
    ):
        return _inert(source_key, occurred_at, "contract_not_observable")
    if type(record.provider) is not str or record.provider != source_key.provider_id:
        return _inert(source_key, occurred_at, "source_identity_mismatch")
    if type(record.event_name) is not str:
        return _inert(source_key, occurred_at, "unknown_provider_event")

    activity = activity_update(record)
    rule, outcome_diagnostic = (
        (_CLAUDE_ACTIVITY, None)
        if activity is not None and activity.kind == "quota"
        else _provider_event_rule(record)
    )
    if outcome_diagnostic is not None:
        return _inert(source_key, occurred_at, outcome_diagnostic)
    if rule is None:
        return _inert(source_key, occurred_at, "unknown_provider_event")

    terminal_cause = ProviderTerminalCause.NONE
    if rule.event_name is ProviderEventName.STOP_FAILURE:
        rule, terminal_cause = _stop_failure_outcome(record)
    if rule.event_name in {ProviderEventName.INTERRUPT, ProviderEventName.STOP_INTERRUPTED}:
        terminal_cause = ProviderTerminalCause.INTERRUPTED

    identity_valid, work_id = _provider_work_identity(source_key.provider_id, record)
    if not identity_valid:
        return _inert(source_key, occurred_at, "invalid_provider_identity")
    parent_id = None
    agent_id = record.agent_id
    if agent_id is None and source_key.provider_id == "devin":
        # The synthetic worker id doubles as the signal that this record
        # belongs under the session that spawned it.
        agent_id = _devin_subagent_agent_id(record)
    if agent_id is not None:
        candidate_parent = _work_identifier(
            record.raw.get("parentAgentId") or record.raw.get("parent_agent_id") or record.session_id
        )
        if candidate_parent != work_id:
            parent_id = candidate_parent
    request_id = _request_identifier(_first_raw_value(record.raw, _REQUEST_ID_FIELDS))
    if request_id is None and rule.request_state is not None:
        request_id = _record_request_identifier(record)
    event = rule.event_name
    tool_result_id = tool_call_request_id(record) if event in _TOOL_CALL_EVENTS else None
    notification_kind = None
    if rule.event_name is ProviderEventName.NOTIFICATION:
        notification_present, notification_kind = _notification_kind(
            source_key.provider_id,
            record.raw,
        )
        if notification_present and notification_kind is None:
            return _inert(source_key, occurred_at, "unknown_notification_kind")
        if notification_kind is NotificationKind.PERMISSION_REQUEST and request_id is None:
            request_id = tool_call_request_id(record)
    permission_transcript = None
    if (
        record.provider in {"claude", "codex"}
        and _work_identifier(record.session_id) is not None
        and (event in _PERMISSION_STREAM_EVENTS or notification_kind is NotificationKind.PERMISSION_REQUEST)
    ):
        path = record.raw.get("agent_transcript_path") if record.agent_id else None
        path = (path or record.raw.get("transcript_path")) if event is ProviderEventName.PERMISSION_REQUEST else None
        tool = record.tool_name
        tool_digest = PermissionTranscript.digest(record.session_id, tool) if type(tool) is str and 0 < len(tool) <= 256 else None
        path_digest = (PermissionTranscript.digest(record.session_id, path)
                       if type(path) is str and path.startswith("/") and len(path) <= 4096 else None)
        if tool_digest or path_digest or record.agent_id or event is not ProviderEventName.PERMISSION_REQUEST:
            permission_transcript = PermissionTranscript(record.session_id, tool_digest, path_digest)
    sequence = _sequence(record.raw)
    token = _event_token(_first_raw_value(record.raw, _EVENT_ID_FIELDS))
    if token is None:
        event_id = tool_result_id or request_id
        if event_id is None and rule.event_name in _TOOL_RESULT_EVENTS:
            event_id = _derived_request_identifier(record)
        token = _derived_event_token(
            source_key,
            rule.event_name,
            occurred_at,
            work_id,
            event_id,
            sequence,
            activity,
        )
    safe_label = _safe_label(source_key, work_id)
    if source_key.provider_id == "devin" and work_id is not None:
        if work_id.value.startswith(DEVIN_SUBAGENT_WORK_PREFIX):
            safe_label = (
                _devin_worker_label(record)
                or _devin_persisted_label(record, safe_label)
                or safe_label
            )
        elif agent_id is None:
            # The session's own row: a slug like "cubic-class" is a
            # fallback, not a name -- its title or first prompt is.
            safe_label = (
                _devin_session_label(record)
                or _devin_persisted_label(record, safe_label)
                or safe_label
            )
    return NormalizedProviderRecord(
        source_key=source_key,
        event_name=rule.event_name,
        occurred_at_epoch=occurred_at,
        event_token=token,
        provider_work_id=work_id,
        provider_request_id=request_id,
        parent_work_id=parent_id,
        safe_label=safe_label,
        notification_kind=notification_kind,
        sequence=sequence,
        claude_activity=activity,
        tool_result_id=tool_result_id,
        permission_transcript=permission_transcript,
        _terminal_provenance=record._terminal_provenance,
        _tool_name=record.tool_name,
        parent_links=hook_parent_links(record),
        identity_aliases=hermes_identity_aliases(record.raw) if record.provider == "hermes" else (),
        terminal_cause=terminal_cause,
    )


def _rule_for_record(record: NormalizedProviderRecord) -> _EventRule:
    rules = _PROVIDER_EVENT_RULES[record.source_key.provider_id]
    return next(rule for rule in rules.values() if rule.event_name is record.event_name)


def _notification_rule(kind: NotificationKind) -> _EventRule:
    if kind is NotificationKind.PERMISSION_REQUEST:
        return _rule(
            ProviderEventName.NOTIFICATION,
            WorkLifecycle.WAITING,
            NextActor.USER,
            71,
            request_state=ProviderRequestState.LIVE,
            request_kind=RequestKind.PERMISSION,
        )
    if kind is NotificationKind.INPUT_REQUIRED:
        return _rule(
            ProviderEventName.NOTIFICATION,
            WorkLifecycle.WAITING,
            NextActor.USER,
            72,
            request_state=ProviderRequestState.LIVE,
            request_kind=RequestKind.INPUT,
        )
    if kind is NotificationKind.WORK_COMPLETED:
        return _rule(
            ProviderEventName.NOTIFICATION,
            WorkLifecycle.COMPLETED,
            NextActor.NONE,
            83,
        )
    return _rule(
        ProviderEventName.NOTIFICATION,
        WorkLifecycle.FAILED,
        NextActor.NONE,
        93,
    )


def hook_watermark_ends_session(watermark: ProviderWatermark) -> bool:
    """Recover the session end marker from the saved hook watermark."""
    return watermark.source_key.adapter_id == "hooks" and watermark.tie_break_rank == _SESSION_END.tie_break_rank


_WORKING_EVENT_BY_RANK: Final = {
    rule.tie_break_rank: rule.event_name for rule in (_PRE_TOOL, _POST_TOOL, _FAILURE, _STOP_BACKGROUND)
}


def hook_watermark_working_event(watermark: ProviderWatermark) -> ProviderEventName | None:
    """What a working row last heard, from the saved hook watermark: a tool
    call, its result, or a Stop with a job still running."""
    if watermark.source_key.adapter_id != "hooks":
        return None
    return _WORKING_EVENT_BY_RANK.get(watermark.tie_break_rank)


def hook_watermark_is_cursor_worker_stop(watermark: ProviderWatermark) -> bool:
    return (
        watermark.source_key.provider_id == "cursor"
        and watermark.source_key.adapter_id == "hooks"
        and watermark.tie_break_rank == _SUBAGENT_STOP.tie_break_rank
    )


def _watermark(
    record: NormalizedProviderRecord | InertProviderRecord,
) -> ProviderWatermark:
    if type(record) is NormalizedProviderRecord:
        sequence = record.sequence
        token = record.event_token
        rank = _rule_for_record(record).tie_break_rank
        if record.notification_kind is not None:
            rank = _notification_rule(record.notification_kind).tie_break_rank
    else:
        sequence = None
        rank = 0
        digest = hashlib.sha256(
            (
                f"{record.source_key.provider_id}\0{record.source_key.adapter_id}\0"
                f"{record.source_key.source_instance_id}\0{record.source_key.capability_id}\0"
                f"{record.occurred_at_epoch:.6f}\0{record.diagnostic.identifier.value}"
            ).encode()
        ).hexdigest()
        token = EventToken(digest)
    return ProviderWatermark(
        source_key=record.source_key,
        basis=(
            WatermarkBasis.PROVIDER_SEQUENCE
            if sequence is not None
            else WatermarkBasis.PROVIDER_EVENT_ID
        ),
        occurred_at_epoch=record.occurred_at_epoch,
        event_token=token,
        sequence=sequence,
        tie_break_rank=rank,
    )


def provider_facts_for_record(
    record: NormalizedProviderRecord | InertProviderRecord,
    *,
    contract: NegotiatedProviderContract,
    observation_authority: ObservationAuthority,
    observed_at_epoch: float,
) -> ProviderFactBatch:
    """Map one minimized record to source-scoped canonical facts."""
    if type(record) not in {NormalizedProviderRecord, InertProviderRecord}:
        raise ProviderAdapterValidationError("invalid provider record")
    if type(observation_authority) is not ObservationAuthority:
        raise ProviderAdapterValidationError("invalid observation authority")
    if not _finite_nonnegative(observed_at_epoch):
        raise ProviderAdapterValidationError("invalid observation time")
    if not _contract_matches_source(record.source_key, contract):
        raise ProviderAdapterValidationError("record and contract source mismatch")

    watermark = _watermark(record)
    if type(record) is InertProviderRecord:
        source_neutral = (
            record.diagnostic.identifier.value in _SOURCE_NEUTRAL_INERT_DIAGNOSTICS
        )
        return ProviderFactBatch(
            source_key=record.source_key,
            observation_authority=observation_authority,
            source_health=(
                SourceHealth.HEALTHY if source_neutral else SourceHealth.PARTIAL
            ),
            source_freshness=(
                SourceFreshness.FRESH if source_neutral else SourceFreshness.PARTIAL
            ),
            observed_at_epoch=observed_at_epoch,
            watermark=watermark,
            work_facts=(),
            request_facts=(),
            diagnostics=(record.diagnostic,),
        )

    rule = _rule_for_record(record)
    if record.notification_kind is not None:
        rule = _notification_rule(record.notification_kind)
    if record.host_settles:
        # The agent is still at work. The request opens quiet beside it.
        rule = replace(rule, lifecycle=WorkLifecycle.ACTIVE, next_actor=NextActor.PROVIDER)
    work_key = (
        None
        if record.provider_work_id is None
        else WorkKey(record.source_key, record.provider_work_id)
    )
    diagnostics: list[ProviderFactDiagnostic] = []
    work_facts: tuple[ProviderWorkFact, ...] = ()
    request_facts: tuple[ProviderRequestFact, ...] = ()

    if rule.lifecycle is not None:
        if work_key is None:
            diagnostics.append(_diagnostic("missing_work_identity"))
        else:
            parent_id = record.parent_work_id
            provider = record.source_key.provider_id
            cursor_worker = False
            if provider in {"cursor", "hermes"}:
                # Keep session IDs for lineage matching and persist the parent.
                child = f"{provider}:session:{work_key.work_id.value}"
                for link in record.parent_links:
                    if link.child != child:
                        continue
                    cursor_worker = provider == "cursor"
                    if parent_id is None and link.parent is not None:
                        candidate = _work_identifier(link.parent.split(":", 2)[-1])
                        if candidate != work_key.work_id:
                            parent_id = candidate
            parent_key = WorkKey(record.source_key, parent_id) if parent_id is not None else None
            work_facts = (
                ProviderWorkFact(
                    key=work_key,
                    lifecycle=rule.lifecycle,
                    watermark=watermark,
                    safe_label=record.safe_label,
                    parent_key=parent_key,
                    next_actor=rule.next_actor,
                    terminal_cause=record.terminal_cause,
                    _terminal_provenance=record._terminal_provenance,
                    # "stop" ends a turn, "session_end" ends the session --
                    # the reducer needs the name, not just the lifecycle.
                    terminal_event=(
                        record.event_name.value
                        if rule.lifecycle
                        in {WorkLifecycle.COMPLETED, WorkLifecycle.FAILED}
                        else None
                    ),
                    starts_turn=rule.event_name is ProviderEventName.USER_PROMPT_SUBMIT,
                    cursor_worker=cursor_worker,
                ),
            )

    if rule.request_state is not None:
        request_ids = tuple(dict.fromkeys(
            request_id for request_id in (record.provider_request_id, record.tool_result_id)
            if request_id is not None
            and not (record.source_key.provider_id in {"claude", "codex"}
                     and record.event_name in _TOOL_RESULT_EVENTS and request_id.value.startswith("derived:"))
        ))
        if not request_ids:
            if rule.request_state is ProviderRequestState.LIVE:
                diagnostics.append(_diagnostic("missing_request_identity"))
        elif work_key is None:
            if not diagnostics:
                diagnostics.append(_diagnostic("missing_work_identity"))
        elif not _has_observation_capability(contract, _ACTIONABLE_REQUESTS_CAPABILITY):
            diagnostics.append(_diagnostic("request_capability_unavailable"))
        elif observation_authority < ObservationAuthority.DIRECT_PROVIDER_OBSERVATION:
            diagnostics.append(_diagnostic("insufficient_request_authority"))
        else:
            request_facts = tuple(
                ProviderRequestFact(
                    key=RequestKey(work_key, request_id),
                    state=ProviderRequestState.UNKNOWN if record.observation_only else rule.request_state,
                    request_kind=RequestKind.UNKNOWN if record.observation_only else rule.request_kind,
                    next_actor=(
                        NextActor.USER
                        if rule.request_state is ProviderRequestState.LIVE and not record.observation_only
                        else NextActor.NONE
                    ),
                    watermark=watermark,
                    permission_transcript=record.permission_transcript,
                    host_settles=record.host_settles,
                )
                for request_id in request_ids
            )

    if observation_authority is ObservationAuthority.UNTRUSTED_HINT:
        work_facts = ()
        request_facts = ()
        diagnostics = [_diagnostic("insufficient_observation_authority")]

    claude_session = record.parent_work_id or record.provider_work_id
    # A record can lack the identity or authority to open a request
    # while still carrying a fresh observation of the work.
    partial = any(
        item.identifier.value not in _RECORD_LEVEL_DIAGNOSTICS | {"missing_work_identity"}
        for item in diagnostics
    )
    return ProviderFactBatch(
        source_key=record.source_key,
        observation_authority=observation_authority,
        source_health=SourceHealth.PARTIAL if partial else SourceHealth.HEALTHY,
        source_freshness=SourceFreshness.PARTIAL if partial else SourceFreshness.FRESH,
        observed_at_epoch=observed_at_epoch,
        watermark=watermark,
        work_facts=work_facts,
        request_facts=request_facts,
        diagnostics=tuple(diagnostics),
        claude_activity=(
            (claude_session, record.claude_activity)
            if claude_session is not None and record.claude_activity is not None
            and observation_authority >= ObservationAuthority.DIRECT_PROVIDER_OBSERVATION
            else None
        ),
    )


def _version_payload() -> dict[str, object]:
    return {
        "major": _RECORD_SCHEMA_VERSION.major,
        "minor": _RECORD_SCHEMA_VERSION.minor,
    }


def _source_payload(source_key: SourceKey) -> dict[str, object]:
    return {
        "provider_id": source_key.provider_id,
        "adapter_id": source_key.adapter_id,
        "source_instance_id": source_key.source_instance_id,
        "capability_id": source_key.capability_id,
    }


def normalized_provider_record_to_payload(
    record: NormalizedProviderRecord | InertProviderRecord,
) -> dict[str, object]:
    """Encode exactly one content-free normalized record schema."""
    if type(record) is NormalizedProviderRecord:
        return {
            "version": _version_payload(),
            "record_kind": "normalized",
            **_source_payload(record.source_key),
            "event_name": record.event_name.value,
            "occurred_at_epoch": record.occurred_at_epoch,
            "event_token": record.event_token.value,
            "provider_work_id": (
                None if record.provider_work_id is None else record.provider_work_id.value
            ),
            "provider_request_id": (
                None
                if record.provider_request_id is None
                else record.provider_request_id.value
            ),
            "parent_work_id": (
                None if record.parent_work_id is None else record.parent_work_id.value
            ),
            "safe_label": record.safe_label,
            "notification_kind": (
                None if record.notification_kind is None else record.notification_kind.value
            ),
            "sequence": record.sequence,
            **({"observation_only": True} if record.observation_only else {}),
            **({"host_settles": True} if record.host_settles else {}),
            **({"tool_result_id": record.tool_result_id.value} if record.tool_result_id is not None else {}),
            **({"permission_transcript": record.permission_transcript.payload()} if record.permission_transcript else {}),
            **({"claude_activity": [record.claude_activity.kind, record.claude_activity.value]}
               if record.claude_activity is not None else {}),
            **({"parent_links": [link.to_dict() for link in record.parent_links]} if record.parent_links else {}),
            **({"identity_aliases": [list(pair) for pair in record.identity_aliases]} if record.identity_aliases else {}),
            **({"terminal_cause": record.terminal_cause.value}
               if record.terminal_cause is not ProviderTerminalCause.NONE else {}),
        }
    if type(record) is InertProviderRecord:
        return {
            "version": _version_payload(),
            "record_kind": "inert",
            **_source_payload(record.source_key),
            "occurred_at_epoch": record.occurred_at_epoch,
            "diagnostic_id": record.diagnostic.identifier.value,
            "diagnostic_count": record.diagnostic.count,
        }
    raise ProviderAdapterValidationError("invalid provider record")


def _has_exact_fields(payload: dict[object, object], fields: frozenset[str]) -> bool:
    if len(payload) != len(fields):
        return False
    return all(type(key) is str and key in fields for key in payload)


def _valid_version(payload: object) -> bool:
    return (
        type(payload) is dict
        and _has_exact_fields(payload, _VERSION_FIELDS)
        and type(payload["major"]) is int
        and type(payload["minor"]) is int
        and payload["major"] == _RECORD_SCHEMA_VERSION.major
        and payload["minor"] == _RECORD_SCHEMA_VERSION.minor
    )


def _source_from_payload(payload: dict[object, object]) -> SourceKey | None:
    if not all(type(payload[field]) is str for field in _SOURCE_FIELDS):
        return None
    try:
        provider = ProviderIdentifier(payload["provider_id"])
        adapter = AdapterIdentifier(payload["adapter_id"])
        instance = SourceInstanceIdentifier(payload["source_instance_id"])
        capability = CapabilityIdentifier(payload["capability_id"])
        return SourceKey(provider.value, adapter.value, instance.value, capability.value)
    except (CapacityValidationError, ContractValidationError):
        return None


def _optional_work_identifier(value: object) -> WorkIdentifier | bool | None:
    if value is None:
        return None
    if type(value) is not str:
        return False
    try:
        return WorkIdentifier(value)
    except ProviderFactValidationError:
        return False


def _optional_request_identifier(value: object) -> RequestIdentifier | bool | None:
    if value is None:
        return None
    if type(value) is not str:
        return False
    try:
        return RequestIdentifier(value)
    except ProviderFactValidationError:
        return False


def normalized_provider_record_from_payload(
    payload: object,
) -> NormalizedProviderRecord | InertProviderRecord | None:
    """Decode only exact built-in-dict content-free v1 record shapes."""
    if type(payload) is not dict:
        return None
    kind = payload.get("record_kind")
    if type(kind) is not str:
        return None
    expected_fields = (
        _NORMALIZED_FIELDS
        if kind == "normalized"
        else _INERT_FIELDS
        if kind == "inert"
        else None
    )
    if kind == "normalized" and "terminal_cause" in payload:
        expected_fields = _NORMALIZED_FIELDS | {"terminal_cause"}
    if kind == "normalized" and "parent_links" in payload:
        expected_fields = expected_fields | {"parent_links"}
    if kind == "normalized" and "identity_aliases" in payload:
        expected_fields = expected_fields | {"identity_aliases"}
    if kind == "normalized" and "observation_only" in payload:
        expected_fields = expected_fields | {"observation_only"}
    if kind == "normalized" and "host_settles" in payload:
        expected_fields = expected_fields | {"host_settles"}
    if kind == "normalized" and "permission_transcript" in payload:
        expected_fields = expected_fields | {"permission_transcript"}
    if kind == "normalized" and "tool_result_id" in payload:
        if type(payload["tool_result_id"]) is not str:
            return None
        expected_fields = expected_fields | {"tool_result_id"}
    activity = None
    if kind == "normalized" and "claude_activity" in payload:
        expected_fields = expected_fields | {"claude_activity"}
        fields = payload["claude_activity"]
        if type(fields) is not list or len(fields) != 2:
            return None
        activity = ClaudeActivityUpdate.parse(*fields)
        if activity is None:
            return None
    if expected_fields is None or not _has_exact_fields(payload, expected_fields):
        return None
    if not _valid_version(payload["version"]):
        return None
    source_key = _source_from_payload(payload)
    occurred_at = payload["occurred_at_epoch"]
    if source_key is None or not _finite_nonnegative(occurred_at):
        return None

    try:
        if kind == "inert":
            diagnostic_id = payload["diagnostic_id"]
            diagnostic_count = payload["diagnostic_count"]
            if type(diagnostic_id) is not str or type(diagnostic_count) is not int:
                return None
            return InertProviderRecord(
                source_key,
                occurred_at,
                ProviderFactDiagnostic(
                    DiagnosticIdentifier(diagnostic_id),
                    diagnostic_count,
                ),
            )

        event_name = payload["event_name"]
        event_token = payload["event_token"]
        safe_label = payload["safe_label"]
        notification_kind = payload["notification_kind"]
        sequence = payload["sequence"]
        if not (
            type(event_name) is str
            and type(event_token) is str
            and type(safe_label) is str
            and (notification_kind is None or type(notification_kind) is str)
            and (sequence is None or type(sequence) is int)
        ):
            return None
        work_id = _optional_work_identifier(payload["provider_work_id"])
        request_id = _optional_request_identifier(payload["provider_request_id"])
        parent_id = _optional_work_identifier(payload["parent_work_id"])
        tool_result_id = _optional_request_identifier(payload.get("tool_result_id"))
        if work_id is False or request_id is False or parent_id is False or tool_result_id is False:
            return None
        return NormalizedProviderRecord(
            source_key=source_key,
            event_name=ProviderEventName(event_name),
            occurred_at_epoch=occurred_at,
            event_token=EventToken(event_token),
            provider_work_id=work_id,
            provider_request_id=request_id,
            tool_result_id=tool_result_id,
            permission_transcript=(PermissionTranscript.from_payload(payload["permission_transcript"])
                                   if "permission_transcript" in payload else None),
            parent_work_id=parent_id,
            safe_label=safe_label,
            notification_kind=(
                None if notification_kind is None else NotificationKind(notification_kind)
            ),
            sequence=sequence,
            observation_only=payload.get("observation_only", False),
            host_settles=payload.get("host_settles", False),
            claude_activity=activity,
            terminal_cause=ProviderTerminalCause(payload.get("terminal_cause", "none")),
            parent_links=persisted_parent_links(payload["parent_links"], source_key.provider_id) if "parent_links" in payload else (),
            identity_aliases=persisted_identity_aliases(payload["identity_aliases"], source_key.provider_id) if "identity_aliases" in payload else (),
        )
    except (
        ContractValidationError,
        ProviderAdapterValidationError,
        ProviderFactValidationError,
        ValueError,
    ):
        return None
