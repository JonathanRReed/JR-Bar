"""The parent stops still waiting to be announced."""

from __future__ import annotations

import json
from dataclasses import dataclass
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
from .provider_facts import SourceFreshness, WorkKey
from .reset_policy import _finite_number

_MAX_BYTES = 2 * 1024 * 1024
_LAST_UTC_SECOND = 253_402_300_799.0


@dataclass(frozen=True)
class CompletionHold:
    stopped_at: float
    started_at: float | None
    event_key: SemanticEventKey | None
    ready_after: float | None = None
    history_only: bool = False

    @property
    def event(self) -> CanonicalOperatorEvent | None:
        key = self.event_key
        if key is None:
            return None
        return CanonicalOperatorEvent(
            key, key.subject_key, key.transition_kind,
            classify_operator_event(key.transition_kind),
            key.provider_watermark.occurred_at_epoch,
            SourceFreshness.RESTORED if self.history_only else SourceFreshness.FRESH,
            began_at_epoch=self.started_at,
            history_only=self.history_only,
        )


def load_completion_holds(path: Path) -> dict[str, CompletionHold]:
    try:
        document = json.loads(read_private_text(path, max_bytes=_MAX_BYTES))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(document, dict) or document.get("version") != 1:
        return {}
    rows = document.get("pending")
    if not isinstance(rows, dict):
        return {}
    result = {}
    for agent_id, row in rows.items():
        if not isinstance(row, dict) or ":session:" not in agent_id or len(agent_id) > 256:
            continue
        stopped = _finite_number(row.get("stopped_at"))
        started = _finite_number(row.get("started_at"))
        if stopped is None or not 0 <= stopped <= _LAST_UTC_SECOND or (started is not None and not 0 <= started <= stopped):
            continue
        event = row.get("event")
        key = None if event is None else semantic_event_key_from_payload(event)
        if event is not None and (
            key is None or key.transition_kind is not TransitionKind.COMPLETED
            or type(key.subject_key) is not WorkKey
        ):
            continue
        result[agent_id] = CompletionHold(
            stopped, started, key, _finite_number(row.get("ready_after")),
            history_only=row.get("history_only") is True,
        )
    return result


def save_completion_holds(path: Path, holds: dict[str, CompletionHold]) -> None:
    pending = {
        agent_id: {
            "stopped_at": hold.stopped_at,
            "started_at": hold.started_at,
            "ready_after": hold.ready_after,
            "event": semantic_event_key_to_payload(hold.event_key) if hold.event_key is not None else None,
            **({"history_only": True} if hold.history_only else {}),
        }
        for agent_id, hold in sorted(holds.items())
    }
    text = json.dumps({"version": 1, "pending": pending}, allow_nan=False, separators=(",", ":"))
    if len(text.encode()) > _MAX_BYTES:
        raise ValueError("completion hold store exceeds its size limit")
    atomic_private_write(path, text, full_sync=True)
