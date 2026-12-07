from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from . import audit
from .grok_children import GROK_CHILD_LINKS, GrokChildLinks, stamp_child_identity
from .hook_dedupe import HookEventDeduplicator
from .ipc import ProviderRefreshHint, send_refresh_hint
from .origin import annotate_payload_with_origin
from .private_io import append_private_text_at, ensure_private_directory, read_private_text
from .provider_adapters import (
    TOOL_CALL_REQUEST_PREFIX,
    InertProviderRecord,
    NormalizedProviderRecord,
    ProviderEventName,
    minimize_hook_event,
    normalized_provider_record_from_payload,
    normalized_provider_record_to_payload,
    provider_facts_for_record,
    tool_call_request_id,
)
from .provider_facts import _TRANSCRIPT_TOOL_RESULT_PROVENANCE, RequestIdentifier
from .providers import (
    NegotiatedProviderSource,
    default_log_path,
    detect_log_path,
    infer_provider_from_payload,
    negotiated_provider_sources,
    parse_log_line,
)


class HookProcessingOutcome(str, Enum):
    WRITTEN = "written"
    DUPLICATE = "duplicate"
    IGNORED = "ignored"


def hook_logged_at(epoch: float | None = None) -> str:
    """The ``logged_at`` stamp for a hook record: now, or ``epoch`` for a
    payload the shim spooled while the daemon was down.

    Microseconds, not whole seconds: a hook burst (SessionStart,
    UserPromptSubmit and PreToolUse from one pi turn; Interrupt and
    SessionEnd from one Ctrl-C) lands inside a second, and the monitor
    orders records by their stamp. Whole seconds tied them and left the
    order to the per-event rank, which dropped the tool start and, for an
    interrupted Codex, the session end.
    """
    moment = datetime.now(timezone.utc) if epoch is None else datetime.fromtimestamp(epoch, timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def format_hook_payload(
    provider: str,
    payload_text: str,
    *,
    logged_at: str | None = None,
    include_origin: bool = True,
) -> dict[str, Any]:
    timestamp = logged_at or hook_logged_at()
    try:
        payload: Any = json.loads(payload_text or "{}")
    except json.JSONDecodeError as exc:
        payload = {
            "hook_event_name": "ParseError",
            "raw": payload_text,
            "parse_error": str(exc),
        }

    if include_origin and isinstance(payload, dict):
        payload = annotate_payload_with_origin(provider, payload)
    if provider == "codex":
        return {"logged_at": timestamp, "event": payload}
    if isinstance(payload, dict):
        line = dict(payload)
        line["logged_at"] = timestamp if logged_at is not None else line.get("logged_at") or timestamp
        return line
    return {"logged_at": timestamp, "event": payload}


def routed_hook_payload(
    provider: str,
    log_path: Path,
    payload_text: str,
    *,
    logged_at: str | None = None,
    child_links: GrokChildLinks = GROK_CHILD_LINKS,
    clock: Callable[[], float] | None = None,
) -> tuple[str, Path, dict[str, Any]]:
    line = format_hook_payload(provider, payload_text, logged_at=logged_at, include_origin=False)
    actual_provider = infer_provider_from_hook_line(provider, line)
    line = annotate_hook_line(actual_provider, line)
    actual_log_path = log_path if actual_provider == provider else detect_log_path(actual_provider)
    if actual_provider == "grok":
        # A Grok sub-agent's session names no parent; its SubagentStart does.
        from .models import parse_datetime
        now = clock() if clock is not None else parse_datetime(line["logged_at"]).timestamp()
        session = line.get("session_id") or line.get("sessionId")
        declared_worker = line.get("subagentType") or line.get("subagent_type")
        if declared_worker and type(session) is str and child_links.parent_of(session) is None:
            child_links.request_recovery(actual_log_path, session, now=now)
        line = stamp_child_identity(line, child_links, now=now)
    return actual_provider, actual_log_path, line


def annotate_hook_line(provider: str, line: dict[str, Any]) -> dict[str, Any]:
    if isinstance(line.get("event"), dict):
        annotated = dict(line)
        annotated["event"] = annotate_payload_with_origin(provider, line["event"])
        return annotated
    return annotate_payload_with_origin(provider, line)


def infer_provider_from_hook_line(provider: str, line: dict[str, Any]) -> str:
    raw = line.get("event") if provider == "codex" else line
    if isinstance(raw, dict):
        return infer_provider_from_payload(provider, raw)
    return provider


def _hook_source(provider: str) -> NegotiatedProviderSource | None:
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


def _normalized_hook_record(
    provider: str,
    line: dict[str, Any],
) -> NormalizedProviderRecord | InertProviderRecord | None:
    source = _hook_source(provider)
    if source is None:
        return None
    parsed = parse_log_line(
        provider,
        json.dumps(line, separators=(",", ":"), ensure_ascii=False),
    )
    if parsed is None:
        return None
    return minimize_hook_event(
        parsed,
        source_key=source.source_key,
        contract=source.contract,
        observation_authority=source.registration.observation_authority,
    )


class AppendedLine:
    """The exact line a hook appended and ``(device, inode, start, end)``:
    enough for the monitor that owns the log to take the line without
    opening the file again."""

    __slots__ = ("at", "line")

    def __init__(self, line: str, at: tuple[int, int, int, int]) -> None:
        self.line = line
        self.at = at


def write_normalized_hook_record(
    log_path: Path,
    record: NormalizedProviderRecord | InertProviderRecord,
) -> AppendedLine | None:
    """Append one record to the provider's log; returns the line and where
    it landed, or None when that cannot be said (a compaction rewrote the
    file, or the write came in pieces)."""
    payload = normalized_provider_record_to_payload(record)
    line = json.dumps(payload, separators=(",", ":"), sort_keys=True) + "\n"
    log_path = log_path.expanduser()
    managed_log = log_path == default_log_path(record.source_key.provider_id).expanduser()
    if not managed_log:
        ensure_private_directory(log_path.parent, tighten_existing=False)
    at = append_private_text_at(log_path, line, tighten_parent=managed_log)
    # The append is already durable, so a compaction error must not
    # propagate: inside ``run_once`` it would skip token recording and a
    # later drain would append the same event again.
    try:
        if audit.compact_jsonl_file(log_path, tighten_parent=managed_log):
            at = None
    except OSError:
        pass
    return None if at is None else AppendedLine(line, at)


def hook_dedupe_path(log_path: Path) -> Path:
    target = Path(log_path).expanduser()
    return target.with_name(f"{target.name}.dedupe.json")


def _refresh_hint_for_record(
    provider: str,
    record: NormalizedProviderRecord | InertProviderRecord,
) -> ProviderRefreshHint | None:
    source = _hook_source(provider)
    if source is None or source.source_key != record.source_key:
        return None
    event_token = (
        record.event_token
        if type(record) is NormalizedProviderRecord
        else provider_facts_for_record(
            record,
            contract=source.contract,
            observation_authority=source.registration.observation_authority,
            observed_at_epoch=record.occurred_at_epoch,
        ).watermark.event_token
    )
    return ProviderRefreshHint(record.source_key, event_token)


def _hook_event_name_from_line(line: dict[str, Any]) -> str | None:
    # Codex lines nest the payload under "event"; every other provider's
    # name sits at the top level. The breaker bypass for lifecycle events
    # depends on this name, so both shapes must resolve.
    name = line.get("hook_event_name")
    if not name and isinstance(line.get("event"), dict):
        name = line["event"].get("hook_event_name")
    return str(name) if name else None


def _bind_permission_call(log_path: Path, ask: NormalizedProviderRecord) -> RequestIdentifier | None:
    from .collector import LATEST_STATE_MAX_BYTES, iter_claude_transcript_file, iter_codex_transcript_file
    from .session_timeline import find_transcript

    provider = ask.source_key.provider_id
    try:
        log = read_private_text(
            log_path, max_bytes=LATEST_STATE_MAX_BYTES, errors="replace",
            tighten=log_path == default_log_path(provider),
        )
    except OSError:
        return None
    started: dict[RequestIdentifier, float] = {}
    finished: dict[RequestIdentifier, float] = {}
    boundary = 0.0
    for line in log.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        record = normalized_provider_record_from_payload(row)
        if (
            type(record) is not NormalizedProviderRecord
            or record.source_key != ask.source_key
            or record.provider_work_id != ask.provider_work_id
            or record.parent_work_id != ask.parent_work_id
            or record.occurred_at_epoch >= ask.occurred_at_epoch
        ):
            continue
        at = record.occurred_at_epoch
        call_id = record.provider_request_id
        if (
            record.event_name is ProviderEventName.PRE_TOOL_USE
            and record.tool_call_signature == ask.tool_call_signature
            and call_id is not None and call_id.value.startswith(TOOL_CALL_REQUEST_PREFIX)
        ):
            started[call_id] = max(at, started.get(call_id, 0.0))
        elif record.tool_result_id is not None:
            call_id = record.tool_result_id
            finished[call_id] = max(at, finished.get(call_id, 0.0))
        elif record.event_name in {
            ProviderEventName.SESSION_START, ProviderEventName.USER_PROMPT_SUBMIT,
            ProviderEventName.STOP, ProviderEventName.STOP_FAILURE, ProviderEventName.SUBAGENT_STOP,
            ProviderEventName.INTERRUPT, ProviderEventName.SESSION_END,
        }:
            boundary = max(at, boundary)
    pending = {
        call_id: at for call_id, at in started.items()
        if at > max(boundary, finished.get(call_id, 0.0))
    }
    if pending and ask.parent_work_id is None and ask.provider_work_id is not None:
        session_id = ask.provider_work_id.value
        path = find_transcript(provider, session_id)
        if path is not None:
            parser = iter_claude_transcript_file if provider == "claude" else iter_codex_transcript_file
            try:
                for result in parser(path):
                    if (
                        result._terminal_provenance is _TRANSCRIPT_TOOL_RESULT_PROVENANCE
                        and result.session_id == session_id
                        and (call_id := tool_call_request_id(result)) in pending
                        and pending[call_id] < result.logged_at.timestamp() < ask.occurred_at_epoch
                    ):
                        del pending[call_id]
            except OSError:
                return None
    return next(iter(pending)) if len(pending) == 1 else None


def process_hook_payload(
    provider: str,
    log_path: Path,
    payload_text: str,
    *,
    refresh_hint_handler: Callable[[ProviderRefreshHint], object] | None = None,
    logged_at: str | None = None,
    refresh: bool = True,
    appended_handler: Callable[[ProviderRefreshHint, AppendedLine | None], object] | None = None,
    deduplicator_for: Callable[[Path], object] | None = None,
    _recent_replay: bool = False,
    _bind_decision: Callable[[str], None] | None = None,
) -> HookProcessingOutcome:
    """Normalize and persist one payload without owning process stdio.

    ``logged_at`` stamps a replay older than the horizon with the time it
    was queued instead of the time it was drained, and ``refresh=False``
    writes it without the refresh hint: it is history for the log, not a
    live turn for the monitor to wake on.

    ``appended_handler`` (the daemon's live ingress) gets the hint with the
    line just appended, so the monitor can take it without rereading the
    log; ``deduplicator_for`` hands out the daemon's resident deduplicator
    for a dedupe file. Both default to the standalone hook's behaviour.
    """
    actual_provider, actual_log_path, line = routed_hook_payload(
        provider,
        log_path,
        payload_text,
        logged_at=logged_at,
    )
    record = _normalized_hook_record(actual_provider, line)
    if record is None:
        return HookProcessingOutcome.IGNORED
    hint = _refresh_hint_for_record(actual_provider, record)
    if hint is not None and _recent_replay:
        import time

        from .ipc import _replay_admission

        source = _hook_source(actual_provider)
        if source is not None:
            observed = time.time()
            watermark = provider_facts_for_record(
                record, contract=source.contract,
                observation_authority=source.registration.observation_authority,
                observed_at_epoch=observed,
            ).watermark
            hint = replace(hint, _replay=_replay_admission(watermark, observed))
    if hint is None:
        write_normalized_hook_record(actual_log_path, record)
        return HookProcessingOutcome.WRITTEN
    dedupe_path = hook_dedupe_path(actual_log_path)
    deduplicator = (
        deduplicator_for(dedupe_path)
        if deduplicator_for is not None
        else HookEventDeduplicator(dedupe_path)
    )
    appended: list[AppendedLine | None] = []
    bound_id = None

    def append() -> None:
        nonlocal bound_id
        persisted = record
        if (
            type(record) is NormalizedProviderRecord
            and record.event_name is ProviderEventName.PERMISSION_REQUEST
            and record.tool_call_signature is not None
        ):
            bound_id = _bind_permission_call(actual_log_path, record)
            if bound_id is not None:
                # Keep the original dedupe token across a spool retry.
                persisted = replace(record, provider_request_id=bound_id)
        appended.append(write_normalized_hook_record(actual_log_path, persisted))

    written = deduplicator.run_once(hint.event_token.value, append)
    if not written:
        return HookProcessingOutcome.DUPLICATE
    if not refresh:
        return HookProcessingOutcome.WRITTEN
    if bound_id is not None:
        from .answer_decisions import default_ask_previews

        default_ask_previews().note(actual_provider, payload_text, request_id=bound_id.value)
        if _bind_decision is not None:
            _bind_decision(bound_id.value)
    if appended_handler is not None:
        appended_handler(hint, appended[0] if appended else None)
    elif refresh_hint_handler is None:
        send_refresh_hint(
            hint,
            event_name=_hook_event_name_from_line(line),
        )
    else:
        # The app-owned ingress already runs inside the process that owns the
        # canonical monitor. Apply its refresh synchronously so a successful
        # queue drain also means the accepted tail reached that monitor. The
        # external hint socket remains the fallback for standalone hooks.
        refresh_hint_handler(hint)
    return HookProcessingOutcome.WRITTEN


def hook_log_main(provider: str, log_path: Path) -> int:
    try:
        payload_text = sys.stdin.read()
        try:
            from .process_registry import note_hook_payload

            note_hook_payload(provider, payload_text)
        except Exception:
            pass
        process_hook_payload(provider, log_path, payload_text)
    except Exception:
        return 0
    finally:
        if provider == "cursor":
            try:
                sys.stdout.write("{}\n")
                sys.stdout.flush()
            except Exception:
                pass
    return 0


__all__ = [
    "AppendedLine",
    "HookProcessingOutcome",
    "annotate_hook_line",
    "format_hook_payload",
    "hook_dedupe_path",
    "hook_log_main",
    "hook_logged_at",
    "infer_provider_from_hook_line",
    "process_hook_payload",
    "routed_hook_payload",
    "write_normalized_hook_record",
]
