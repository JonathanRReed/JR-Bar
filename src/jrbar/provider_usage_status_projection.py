"""Cached provider-usage projections for compact status surfaces."""

from __future__ import annotations

import time


def screen_bar_quota_ember_level(controller, *, wall_clock=time.time) -> float:
    """How far the tightest live lane has sunk below its provider's threshold.

    A lane whose window has already reset is skipped: it describes a window
    that is over. An exhausted lane also has no standing glow: its
    capacity notice is finite, while Usage keeps the remaining amount.
    """
    try:
        from .provider_usage_platform import ProviderSourceState, most_constrained_lane

        settings = controller._usage_menu_settings()
        if settings is None:
            return 0.0
        now = float(wall_clock())
        hidden = settings.hidden_menu_providers()
        hidden_instances = settings.hidden_menu_instances()
        thresholds = {preference.identity: preference.threshold_remaining for preference in settings.providers}
        worst = 0.0
        for snapshot in controller.provider_usage_state.snapshots:
            if snapshot.identity in getattr(controller, "_capacity_limit_seen", {}):
                continue
            if snapshot.provider_id in hidden or snapshot.identity in hidden_instances:
                continue
            if snapshot.state not in {ProviderSourceState.READY, ProviderSourceState.STALE}:
                continue
            lane = most_constrained_lane(snapshot, now=now)
            if lane is None or lane.remaining_percent is None or lane.remaining_percent <= 0:
                continue
            threshold = thresholds.get(snapshot.identity, 20.0)
            if threshold > 0.0 and lane.remaining_percent <= threshold:
                worst = max(worst, 1.0 - lane.remaining_percent / threshold)
        return max(0.0, min(1.0, worst))
    except Exception:
        return 0.0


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


__all__ = [
    "active_usage_providers",
    "screen_bar_quota_ember_level",
]
