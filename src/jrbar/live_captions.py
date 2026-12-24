"""What a working agent is doing this second: "running Bash", "compacting".

The caption belongs to one event and goes when the next one arrives. It lives
in memory only. A tool's name can carry a private server's name, so it is
never written to the hook log or to the saved state.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from .models import AgentMode, AgentStatus
from .provider_adapters import NormalizedProviderRecord, ProviderEventName
from .provider_facts import EventToken, WorkKey, WorkLifecycle

if TYPE_CHECKING:
    from .operator_state import CanonicalWorkTruth

_TOOL_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/-]{0,95}")
_CAPTIONED = frozenset({
    ProviderEventName.PRE_TOOL_USE, ProviderEventName.POST_TOOL_USE, ProviderEventName.POST_TOOL_USE_FAILURE,
    ProviderEventName.PRE_COMPACT, ProviderEventName.POST_COMPACT,
})


@dataclass(frozen=True, slots=True)
class LiveCaption:
    key: WorkKey
    event: ProviderEventName
    event_token: EventToken
    at: float
    tool_name: str | None


def caption_for_record(record: object, tool_name: object) -> LiveCaption | None:
    """The caption of a tool call or a compaction, None for any other event."""
    if (type(record) is not NormalizedProviderRecord or record.event_name not in _CAPTIONED
            or record.provider_work_id is None):
        return None
    tool = tool_name if type(tool_name) is str and _TOOL_NAME.fullmatch(tool_name) else None
    return LiveCaption(
        WorkKey(record.source_key, record.provider_work_id), record.event_name, record.event_token,
        record.occurred_at_epoch, tool,
    )


def captioned_status(caption: LiveCaption, work: CanonicalWorkTruth, status: AgentStatus) -> AgentStatus | None:
    """``status`` wearing the caption, or None when it no longer holds.

    ``status`` is the row without a caption. A caption never changes whether
    the agent is working, so a row that is not working gets none.
    """
    if work.lifecycle is not WorkLifecycle.ACTIVE or status.mode is AgentMode.LONG_TASK_PROGRESS:
        return None
    if caption.event is ProviderEventName.PRE_COMPACT:
        # Compaction moves no lifecycle, so the row still carries the event before it.
        if caption.at < work.watermark.occurred_at_epoch:
            return None
        at = datetime.fromtimestamp(caption.at, timezone.utc)
        return replace(status, mode=AgentMode.WORKING, event_name="PreCompact", tool_name=None,
                       updated_at=max(status.updated_at, at))
    if caption.tool_name is None or caption.event_token != work.watermark.event_token:
        return None
    return replace(status, tool_name=caption.tool_name)


def current_captions(captions: Mapping, works: Mapping[WorkKey, CanonicalWorkTruth]) -> dict:
    """The captions whose event is still the last thing the work heard."""
    return {
        key: overlay for key, overlay in captions.items()
        if (work := works.get(key)) is not None and work.watermark == overlay.watermark
    }


__all__ = ["LiveCaption", "caption_for_record", "captioned_status", "current_captions"]
