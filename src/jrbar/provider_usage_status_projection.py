"""Which providers are working now, read from the last snapshot."""

from __future__ import annotations


def active_usage_providers(controller, legacy) -> frozenset[str]:
    snapshot = getattr(controller, "last_snapshot", None)
    if snapshot is None:
        return frozenset()
    busy = {
        legacy.AgentMode.WORKING,
        legacy.AgentMode.TOOL_RUNNING,
        legacy.AgentMode.LONG_TASK_PROGRESS,
    }
    return frozenset(status.provider for status in snapshot.statuses if not status.is_subagent and status.mode in busy)


__all__ = ["active_usage_providers"]
