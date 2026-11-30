"""Quota wording shared by the service's visible messages.

Keep this policy in step with UsageNumber.used in JRBarCore/Wording.swift.
Stored values and protocol fields keep their original units.
"""

from __future__ import annotations

import math


def quota_used(value: float | None) -> str:
    """A whole used percentage. Only an exhausted reading says 100%."""
    if value is None or not math.isfinite(value):
        return "No reading"
    value = min(100.0, max(0.0, value))
    whole = 100 if value >= 99.95 else min(99, math.floor(value + 0.5))
    return f"{whole}% used"


def quota_used_from_remaining(value: float | None) -> str:
    return quota_used(None if value is None else 100.0 - value)
