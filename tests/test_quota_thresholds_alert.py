"""The two percentages under "Alert at" really raise an alert.

The Alerts page offers "alert at 90% and warn at 95%". The daemon turns a
crossing into a History row and a ``quota_crossed`` event, which the app
shows as a banner while quota alerts are on.
"""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import MagicMock

import pytest

from jrbar.provider_usage_feedback import record_quota_thresholds
from jrbar.provider_usage_platform import ProviderSourceState, UsageLane, failure_snapshot
from jrbar.provider_usage_qol import merged_edge_baseline
from jrbar.provider_usage_runtime import ProviderUsageState
from tests.test_core_runtime import headless  # noqa: F401

T0 = 1_790_000_000.0


def usage(at, *used, state=ProviderSourceState.READY, reset_at=T0 + 9000):
    lanes = tuple(
        UsageLane(
            provider_id="claude", lane_id=lane_id, label=label, remaining_percent=None if value is None else 100.0 - value,
            reset_at=reset_at, scope="account", model=None, feature=None, bindable=True, source_id="claude-oauth",
        )
        for (lane_id, label), value in zip((("five-hour", "5-hour"), ("weekly", "Weekly")), used, strict=False)
    )
    blank = failure_snapshot("claude", observed_at=at, state=ProviderSourceState.ERROR, reason="x", action="Retry")
    ready = {"reason_code": None, "action_label": None} if state is ProviderSourceState.READY else {}
    return replace(blank, state=state, lanes=lanes, account_discriminator="claude-account-fixture", **ready)


@pytest.fixture
def alerts(headless, monkeypatch):  # noqa: F811
    events = []
    monkeypatch.setattr(
        type(headless), "_core_publish_event",
        lambda _self, kind, **fields: events.append((kind, fields)), raising=False,
    )

    monkeypatch.setattr(headless, "_core", MagicMock())  # a connected app
    baseline = ProviderUsageState((), None, None, False)

    def read(snapshot):
        nonlocal baseline
        events.clear()
        state = ProviderUsageState((snapshot,), snapshot.observed_at, None, False)
        record_quota_thresholds(headless, baseline, state, log=pytest.fail)
        baseline = merged_edge_baseline(baseline, state)
        return [
            (fields["label"], fields["detail"], fields["instance"])
            for kind, fields in events if kind == "quota_crossed"
        ]

    read.controller = headless
    return read


def test_each_percentage_alerts_once_when_usage_passes_it(alerts) -> None:
    assert alerts(usage(T0, 80, 10)) == []
    assert alerts(usage(T0 + 60, 91, 11)) == [("Claude five-hour", "90%", "default")]
    assert alerts(usage(T0 + 120, 92, 12)) == []
    assert alerts(usage(T0 + 180, 96, 13)) == [("Claude five-hour", "95%", "default")]
    rows = alerts.controller.ensure_activity_ledger().entries
    assert [row.detail for row in rows if row.kind.value == "threshold_crossed"] == ["95%", "90%"]


def test_passing_both_at_once_says_the_higher_one(alerts) -> None:
    alerts(usage(T0, 40, 89))
    assert alerts(usage(T0 + 60, 41, 99)) == [("Claude weekly", "95%", "default")]


def test_the_percentages_come_from_settings(alerts) -> None:
    alerts.controller.settings = replace(alerts.controller.settings, quota_alert_thresholds=(60.0, 70.0))
    alerts(usage(T0, 50))
    assert alerts(usage(T0 + 60, 65)) == [("Claude five-hour", "60%", "default")]


def test_a_first_a_stale_or_an_unknown_reading_never_alerts(alerts) -> None:
    assert alerts(usage(T0, 97)) == []
    alerts(usage(T0 + 60, 20))
    assert alerts(usage(T0 + 120, 97, state=ProviderSourceState.STALE)) == []
    alerts(usage(T0 + 180, None))
    assert alerts(usage(T0 + 240, 97)) == []
