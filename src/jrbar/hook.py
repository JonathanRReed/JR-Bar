from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from . import audit
from .codex_internal import is_internal_hook
from .grok_children import GROK_CHILD_LINKS, GrokChildLinks, stamp_child_identity
from .hook_dedupe import CHECKPOINT_MAX_PENDING_BYTES, HookEventDeduplicator, ResidentHookDeduplicator
from .hook_ingress_protocol import OVERSIZE_UNREADABLE_RECORDS
from .ipc import ProviderRefreshHint, send_refresh_hint
from .live_captions import caption_for_record
from .models import parse_utc_datetime
from .origin import annotate_payload_with_origin
from .private_io import append_private_text_at, ensure_private_directory
from .provider_adapters import (
    InertProviderRecord,
    NormalizedProviderRecord,
    NotificationKind,
    ProviderEventName,
    minimize_hook_event,
    normalized_provider_record_to_payload,
    provider_facts_for_record,
)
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
    UNREADABLE = "unreadable"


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
    admitted_at: float | None = None,
) -> dict[str, Any]:
    timestamp = logged_at or (hook_logged_at() if admitted_at is None else hook_logged_at(admitted_at))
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
        supplied = line.get("logged_at")
        if logged_at is None and admitted_at is None and parse_utc_datetime(supplied) is not None:
            timestamp = supplied
        line["logged_at"] = timestamp
        return line
    return {"logged_at": timestamp, "event": payload}


def routed_hook_payload(
    provider: str,
    log_path: Path,
    payload_text: str,
    *,
    logged_at: str | None = None,
    admitted_at: float | None = None,
    child_links: GrokChildLinks = GROK_CHILD_LINKS,
    clock: Callable[[], float] | None = None,
    infer_provider: bool = True,
) -> tuple[str, Path, dict[str, Any]]:
    line = format_hook_payload(
        provider, payload_text, logged_at=logged_at, include_origin=False, admitted_at=admitted_at,
    )
    actual_provider = infer_provider_from_hook_line(provider, line) if infer_provider else provider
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
    if source is None or (provider == "codex" and is_internal_hook(line.get("event"))):
        return None
    parsed = parse_log_line(
        provider,
        json.dumps(line, separators=(",", ":"), ensure_ascii=False),
        infer_provider=False,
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
    return _append_hook_lines(
        log_path, record.source_key.provider_id, (_encode_hook_record(record),),
    )[0]


def _encode_hook_record(record: NormalizedProviderRecord | InertProviderRecord) -> str:
    return json.dumps(normalized_provider_record_to_payload(record), separators=(",", ":"), sort_keys=True) + "\n"


def _compact_hook_log(log_path: Path, *, managed: bool) -> bool:
    try:
        return audit.compact_jsonl_file(
            log_path,
            tighten_parent=managed,
            require_safe_parent=not managed,
        )
    except OSError:
        # The append already passed its sync. Compaction can retry later.
        return False


def _append_hook_lines(
    log_path: Path, provider: str, lines: Sequence[str], *, compact: bool = True,
) -> tuple[AppendedLine | None, ...]:
    log_path = log_path.expanduser()
    managed = log_path == default_log_path(provider).expanduser()
    if not managed:
        ensure_private_directory(
            log_path.parent,
            tighten_existing=False,
            require_safe_existing=True,
        )
    at = append_private_text_at(
        log_path,
        "".join(lines),
        tighten_parent=managed,
        require_safe_parent=not managed,
        repair_line_end=True,
    )
    if compact and _compact_hook_log(log_path, managed=managed):
        at = None
    if at is None:
        return (None,) * len(lines)
    device, inode, start, _ = at
    appended = []
    for line in lines:
        end = start + len(line.encode("utf-8"))
        appended.append(AppendedLine(line, (device, inode, start, end)))
        start = end
    return tuple(appended)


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
    return ProviderRefreshHint(
        record.source_key, event_token, _caption=caption_for_record(record, getattr(record, "_tool_name", None)),
    )


def _hook_event_name_from_line(line: dict[str, Any]) -> str | None:
    # Codex lines nest the payload under "event"; every other provider's
    # name sits at the top level. The breaker bypass for lifecycle events
    # depends on this name, so both shapes must resolve.
    name = line.get("hook_event_name")
    if not name and isinstance(line.get("event"), dict):
        name = line["event"].get("hook_event_name")
    return str(name) if name else None


def process_live_hook_batch(
    provider: str,
    log_path: Path,
    payloads: Sequence[str],
    *,
    deduplicator_for: Callable[[Path], object],
    publish: Callable[[ProviderRefreshHint, AppendedLine | None], object],
    before_apply: Callable[[int], None] = lambda _position: None,
    admitted_times: Sequence[float | None] | None = None,
    route: Callable[[int], tuple[str, Path, bool] | None] | None = None,
) -> tuple[HookProcessingOutcome | Exception, ...]:
    """Persist a ready group, then apply the effects of each event in order."""
    outcomes: list[HookProcessingOutcome | Exception] = []
    pending = []
    pending_bytes = 0
    deduplicator = deduplicator_for(hook_dedupe_path(log_path))

    def individual(position, path, line, record, hint):
        try:
            before_apply(position)
            return _persist_hook_record(
                path, line, record, hint,
                refresh=True, refresh_hint_handler=None, appended_handler=publish,
                deduplicator_for=deduplicator_for,
            )
        except Exception as error:
            return error

    def flush() -> None:
        nonlocal pending_bytes
        if not pending:
            return
        lines = {}

        def append(indices: tuple[int, ...]) -> None:
            written = _append_hook_lines(
                log_path, provider, [pending[i][4] for i in indices], compact=False,
            )
            lines.update(zip(indices, written, strict=True))

        try:
            deduplicator.run_batch(tuple(row[3].event_token.value for row in pending), append)
        except Exception:
            outcomes.extend(
                individual(position, log_path, line, record, hint)
                for position, line, record, hint, _ in pending
            )
        else:
            for index, (position, _, _, hint, _) in enumerate(pending):
                try:
                    before_apply(position)
                    if index in lines:
                        publish(hint, lines[index])
                        outcomes.append(HookProcessingOutcome.WRITTEN)
                    else:
                        outcomes.append(HookProcessingOutcome.DUPLICATE)
                except Exception as error:
                    outcomes.append(error)
            # The monitor may need to read through a specific offset in
            # this inode. Finish applying the group before rotating it.
            if lines:
                target = log_path.expanduser()
                try:
                    if target.lstat().st_size > audit.TRIM_THRESHOLD_BYTES:
                        managed = target == default_log_path(provider).expanduser()
                        deduplicator.compact(lambda: _compact_hook_log(target, managed=managed))
                except OSError:
                    pass
        pending.clear()
        pending_bytes = 0

    for position, payload in enumerate(payloads):
        try:
            target = (provider, log_path, True) if route is None else route(position)
            if target is None:
                flush()
                outcomes.append(HookProcessingOutcome.IGNORED)
                continue
            target_provider, target_path, infer_provider = target
            admitted_at = None if admitted_times is None else admitted_times[position]
            actual_provider, actual_path, line = routed_hook_payload(
                target_provider, target_path, payload, admitted_at=admitted_at, infer_provider=infer_provider,
            )
            record = _shape_permission_record(_normalized_hook_record(actual_provider, line), payload)
            hint = _refresh_hint_for_record(actual_provider, record) if record is not None else None
            if hint is not None and actual_path == log_path and isinstance(deduplicator, ResidentHookDeduplicator):
                encoded = _encode_hook_record(record)
                size = len(encoded)
                if pending_bytes + size > CHECKPOINT_MAX_PENDING_BYTES:
                    flush()
                pending.append((position, line, record, hint, encoded))
                pending_bytes += size
                continue
        except Exception as error:
            flush()
            before_apply(position)
            outcomes.append(error)
            continue
        flush()
        outcomes.append(individual(position, actual_path, line, record, hint))
    flush()
    return tuple(outcomes)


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
    infer_provider: bool = True,
    _recent_replay: bool = False,
    observation_only: bool = False,
    admitted_at: float | None = None,
    _failed_live_write: bool = False,
    _live_decision: bool = False,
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
    if payload_text in OVERSIZE_UNREADABLE_RECORDS:
        audit.append_hook_rejection(
            log_path.parent / "hook-ingress-rejections.jsonl",
            provider=provider,
            reason=HookProcessingOutcome.UNREADABLE.value,
            detail=json.loads(payload_text)["payload_unreadable"],
        )
        return HookProcessingOutcome.UNREADABLE

    admission = {} if admitted_at is None else {"admitted_at": admitted_at}
    actual_provider, actual_log_path, line = routed_hook_payload(
        provider,
        log_path,
        payload_text,
        logged_at=logged_at,
        **({} if infer_provider else {"infer_provider": False}),
        **admission,
    )
    record = _normalized_hook_record(actual_provider, line)
    if record is None:
        return HookProcessingOutcome.IGNORED
    record = _shape_permission_record(
        record, payload_text,
        spooled=(_recent_replay and not _live_decision) or not refresh,
        observation_only=observation_only,
    )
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
            hint = replace(hint, _replay=_replay_admission(watermark, observed, failed_live_write=_failed_live_write))
    return _persist_hook_record(
        actual_log_path, line, record, hint, refresh=refresh,
        refresh_hint_handler=refresh_hint_handler, appended_handler=appended_handler,
        deduplicator_for=deduplicator_for,
    )


def _shape_permission_record(record, payload_text, *, spooled=False, observation_only=False):
    if type(record) is not NormalizedProviderRecord:
        return record
    if observation_only and record.event_name is ProviderEventName.PERMISSION_REQUEST:
        record = replace(record, observation_only=True)
    if (record.event_name is ProviderEventName.PERMISSION_REQUEST
            or record.notification_kind is NotificationKind.PERMISSION_REQUEST):
        from .ask_authority import host_settles_ask

        if host_settles_ask(record.source_key.provider_id, payload_text):
            record = replace(record, host_settles=True)
    transcript = record.permission_transcript
    if transcript is None:
        return record
    if spooled:
        transcript = replace(transcript, spooled=True)
    if record.provider_request_id and record.event_name in {ProviderEventName.PERMISSION_REQUEST, ProviderEventName.NOTIFICATION}:
        token = hashlib.sha256(payload_text.encode("utf-8", errors="surrogatepass")).hexdigest()
        transcript = replace(transcript, prompts=(token,))
    return record if transcript is record.permission_transcript else replace(record, permission_transcript=transcript)


def _persist_hook_record(
    actual_log_path, line, record, hint, *,
    refresh, refresh_hint_handler, appended_handler, deduplicator_for,
):
    if record is None:
        return HookProcessingOutcome.IGNORED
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
    written = deduplicator.run_once(
        hint.event_token.value,
        lambda: appended.append(write_normalized_hook_record(actual_log_path, record)),
    )
    if not written:
        return HookProcessingOutcome.DUPLICATE
    if not refresh:
        return HookProcessingOutcome.WRITTEN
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
