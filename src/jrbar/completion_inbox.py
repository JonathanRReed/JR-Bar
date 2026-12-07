"""Persist activity edges between hook ingestion and delivery."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .operator_state import (
    CanonicalOperatorEvent,
    SemanticEventKey,
    TransitionKind,
    classify_operator_event,
    semantic_event_key_from_payload,
    semantic_event_key_to_payload,
)
from .private_io import atomic_private_write, read_private_text
from .provider_facts import ProviderTerminalCause, RequestKey, SourceFreshness, WorkKey
from .reset_policy import _finite_number

_INBOX_NAME = "completion-events.json"
_MAX_ENTRIES = 2_000
_MAX_BYTES = 4 * 1024 * 1024
_REPLAY_WINDOW = 1800.0


def completion_identity(key: SemanticEventKey) -> str:
    encoded = json.dumps(semantic_event_key_to_payload(key), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()


class CompletionInbox:
    """A single monitor's pending activity and recent delivery receipts."""

    def __init__(self, state_path: Path):
        self.path = state_path.with_name(_INBOX_NAME)
        self.pending: dict[str, CanonicalOperatorEvent] = {}
        self.consumed: dict[str, float] = {}
        self._dirty = False
        try:
            document = json.loads(read_private_text(self.path, max_bytes=_MAX_BYTES))
        except (OSError, ValueError, RecursionError):
            return
        if not isinstance(document, dict) or document.get("version") != 1:
            return
        consumed = document.get("consumed")
        if isinstance(consumed, dict) and len(consumed) <= _MAX_ENTRIES:
            self.consumed = {
                key: stamp for key, value in consumed.items()
                if len(key) == 64 and (stamp := _finite_number(value)) is not None
            }
        pending = document.get("pending")
        if not isinstance(pending, list) or len(pending) > _MAX_ENTRIES:
            return
        for row in pending:
            if not isinstance(row, dict):
                continue
            key = semantic_event_key_from_payload(row.get("event"))
            if key is None or not (
                (type(key.subject_key) is WorkKey and key.transition_kind in {TransitionKind.COMPLETED, TransitionKind.FAILED})
                or (type(key.subject_key) is RequestKey and key.transition_kind is TransitionKind.REQUEST_OPENED)
            ):
                continue
            try:
                event = CanonicalOperatorEvent(
                    key, key.subject_key, key.transition_kind, classify_operator_event(key.transition_kind),
                    key.provider_watermark.occurred_at_epoch, SourceFreshness.RESTORED,
                    terminal_cause=ProviderTerminalCause(row.get("terminal_cause", "none")),
                    began_at_epoch=_finite_number(row.get("began_at_epoch")),
                    history_only=row.get("history_only") is True,
                )
            except ValueError:
                continue
            identity = completion_identity(event.key)
            if identity not in self.consumed:
                self.pending[identity] = event

    def _save(self, pending: dict[str, CanonicalOperatorEvent], consumed: dict[str, float]) -> None:
        document = {
            "version": 1,
            "pending": [
                {
                    "event": semantic_event_key_to_payload(event.key),
                    "began_at_epoch": event.began_at_epoch,
                    **({"history_only": True} if event.history_only else {}),
                    **({"terminal_cause": event.terminal_cause.value}
                       if event.terminal_cause is not ProviderTerminalCause.NONE else {}),
                }
                for event in pending.values()
            ],
            "consumed": consumed,
        }
        encoded = json.dumps(document, separators=(",", ":"), allow_nan=False).encode()
        if len(encoded) > _MAX_BYTES or len(pending) > _MAX_ENTRIES:
            raise ValueError("completion inbox exceeds its size limit")
        atomic_private_write(self.path, encoded, full_sync=True)

    def remember(self, events: tuple[CanonicalOperatorEvent, ...], *, flush: bool = True) -> None:
        added = {
            identity: event for event in events
            if (identity := completion_identity(event.key)) not in self.consumed and identity not in self.pending
        }
        if added:
            self.pending.update(added)
            self._dirty = True
        if flush:
            self.flush()

    def flush(self) -> None:
        if self._dirty:
            self._save(self.pending, self.consumed)
            self._dirty = False

    def ready(self, now_epoch: float) -> tuple[CanonicalOperatorEvent, ...]:
        # A rollback may leave a valid saved event ahead of the clock.
        return tuple(event for event in self.pending.values() if event.occurred_at_epoch <= now_epoch)

    def consume(self, events: tuple[CanonicalOperatorEvent, ...], *, now_epoch: float) -> None:
        keys = {completion_identity(event.key) for event in events if event.occurred_at_epoch <= now_epoch}
        keys.intersection_update(self.pending)
        if not keys:
            return
        pending = {key: event for key, event in self.pending.items() if key not in keys}
        consumed = {key: at for key, at in self.consumed.items() if now_epoch - at <= _REPLAY_WINDOW}
        consumed.update(dict.fromkeys(keys, now_epoch))
        consumed = dict(sorted(consumed.items(), key=lambda item: item[1])[-_MAX_ENTRIES:])
        self._save(pending, consumed)
        self.pending = pending
        self.consumed = consumed
        self._dirty = False
