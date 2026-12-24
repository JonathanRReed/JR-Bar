"""One forecast: every surface shows the daemon's date for a window.

The state half of the fixture is checked here and by the app's own test
(``OneForecastTests``), so the terminal, the feed, the alert, the panel, the
Usage Center and the notch are all held to the same reading.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from jrbar.core_projection import usage_document
from jrbar.core_usage_samples import UsageSampleBuffer
from jrbar.dashboard_feed import usage_projection
from jrbar.provider_usage_feedback import alert_new_critical_pace
from jrbar.provider_usage_platform import ProviderSourceState, ProviderUsageSnapshot, UsageLane
from jrbar.usage_cli import render_brief, render_lines
from tests.usage_burn import burned

FIXTURE = Path(__file__).parents[1] / "app/Tests/JRBarCoreTests/Fixtures/one-forecast.json"
NOW = 1_800_000_000.0
HOUR = 3600.0
#: case -> (used %, percent an hour, hours to the reset, agents working, what the terminal says)
CASES = {
    "runs_out": (70.0, 15.0, 4.0, 2, "runs out in about 2h"),
    "resets_first": (70.0, 5.0, 4.0, 1, "resets first"),
    "holding": (70.0, 15.0, 4.0, 0, "holding: no agent is working on it here"),
    "not_burning": (70.0, 0.0, 4.0, 1, "not burning"),
    "used_up": (100.0, 15.0, 4.0, 1, "used up"),
    "too_new": (70.0, None, 4.0, 1, "pace needs more readings"),
}


def _case(name: str) -> tuple[ProviderUsageSnapshot, UsageSampleBuffer, dict]:
    used, rate, reset, working, _words = CASES[name]
    lane = UsageLane("claude", "five-hour", "5-hour", 100.0 - used, NOW + reset * HOUR, "all",
                     None, None, True, "fixture")
    snapshot = ProviderUsageSnapshot(
        provider_id="claude", account_label=None, observed_at=NOW, state=ProviderSourceState.READY,
        reason_code=None, action_label=None, lanes=(lane,), input_tokens=0, cached_input_tokens=0,
        output_tokens=0, model_count=0, estimated_cost_usd=None, cache_savings_usd=None,
        credits_remaining=None, incident=None,
    )
    buffer = UsageSampleBuffer() if rate is None else burned(snapshot, at=NOW, rate=rate)
    return snapshot, buffer, {"claude": working}


def _published(name: str) -> dict:
    snapshot, buffer, working = _case(name)
    usage = SimpleNamespace(snapshots=(snapshot,), refreshed_at=NOW, next_refresh_at=None, refreshing=False)
    return usage_document(usage, usage_samples=buffer, now=NOW, working=working)


def test_the_app_is_tested_on_what_the_daemon_sends() -> None:
    encoded = json.dumps(
        {"now": NOW, "cases": {name: _published(name) for name in CASES}}, indent=1, sort_keys=True,
    ) + "\n"
    if os.environ.get("JRBAR_UPDATE_FIXTURES") == "1":
        FIXTURE.write_text(encoded, encoding="utf-8")
    assert FIXTURE.read_text(encoding="utf-8") == encoded, "run with JRBAR_UPDATE_FIXTURES=1"


@pytest.mark.parametrize("name", CASES)
def test_the_terminal_the_feed_and_the_alert_say_the_same(name: str) -> None:
    snapshot, buffer, working = _case(name)
    published = _published(name)
    window = published["providers"][0]["windows"][0]
    exhausts_at = window["forecast"]["exhausts_at"]
    assert exhausts_at == {"runs_out": NOW + 2 * HOUR, "used_up": NOW}.get(name)

    words = CASES[name][4]
    line, = render_lines(published, now=NOW)
    assert line.endswith(f" · {words}")
    assert render_brief(published, now=NOW).splitlines()[1].endswith(words)

    row, = usage_projection(SimpleNamespace(snapshots=(snapshot,)), published, now=NOW)["providers"]
    assert row["windows"][0]["projected_empty_at"] == (exhausts_at if name == "runs_out" else None)

    events: list[dict] = []
    controller = SimpleNamespace(
        settings=SimpleNamespace(quota_alerts_enabled=True), _core_usage_samples=buffer,
        _core_working_by_provider=lambda: working,
        _notification_client_for_use=lambda: SimpleNamespace(deliver=lambda *_args: False),
        _core_publish_event=lambda _kind, **fields: events.append(fields),
    )
    earlier = replace(snapshot, observed_at=NOW - HOUR,
                      lanes=(replace(snapshot.lanes[0], remaining_percent=90.0),))
    before, after = (SimpleNamespace(snapshots=(item,)) for item in (earlier, snapshot))
    alert_new_critical_pace(controller, before, after, log=pytest.fail, signal_kind=None, now=NOW)
    if name == "runs_out":
        assert [event["runs_out_at"] for event in events] == [exhausts_at]
    elif name == "used_up":
        assert events[0]["detail"].startswith("used up")
    else:
        assert events == []


def test_the_first_agent_to_start_makes_a_held_window_news() -> None:
    snapshot, buffer, working = _case("holding")
    events: list[dict] = []
    controller = SimpleNamespace(
        settings=SimpleNamespace(quota_alerts_enabled=True), _core_usage_samples=buffer,
        _core_working_by_provider=lambda: working,
        _notification_client_for_use=lambda: SimpleNamespace(deliver=lambda *_args: False),
        _core_publish_event=lambda _kind, **fields: events.append(fields),
    )
    state = SimpleNamespace(snapshots=(snapshot,))

    def refresh() -> int:
        alert_new_critical_pace(controller, state, state, log=pytest.fail, signal_kind=None, now=NOW)
        return len(events)

    assert refresh() == 0
    working["claude"] = 1
    assert refresh() == 1
    assert refresh() == 1
