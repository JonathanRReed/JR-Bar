"""Threshold defaults and input coercion.

Edge detection itself already existed in `signals.quota_crossings` (upward
transitions only, silent on first sight). This
covers only what was actually missing: the owner's 90/95 defaults, coercion
of user input, and the burst budget.
"""

from __future__ import annotations

from jrbar.signals import (
    DEFAULT_QUOTA_THRESHOLDS,
    normalize_alert_burst,
    normalize_quota_thresholds,
)


def test_defaults_are_the_owners_numbers__and_2_more() -> None:
    # --- scenario: threshold_normalization
    for raw, expected in [
        (None, DEFAULT_QUOTA_THRESHOLDS),
        ((), DEFAULT_QUOTA_THRESHOLDS),
        ("90,95", DEFAULT_QUOTA_THRESHOLDS),
        ((95, 90), (90.0, 95.0)),
        ((90, 90, 95), (90.0, 95.0)),
        ((0, -1, 101, 50), (50.0,)),
        ((10, 20, 30, 40, 50, 60), (10.0, 20.0, 30.0, 40.0)),
        ((float("nan"), 90), (90.0,)),
        ((True, 90), (90.0,)),
    ]:
        assert normalize_quota_thresholds(raw) == expected

    # --- scenario: burst_normalization
    for raw, expected in [(None, 3), (0, 3), (-4, 3), (1, 1), (5, 5), (999, 10), (True, 3)]:
        assert normalize_alert_burst(raw) == expected
