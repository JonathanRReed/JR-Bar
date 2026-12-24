"""Keep Awake lets go when the agents that hold it have no quota left.

Run through the daemon's own path: ``sync_keep_awake`` with the live usage
state it already holds. Only two fresh official readings of the working
provider's one account, after its agents went quiet, may let the Mac sleep.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from jrbar import daemon_controller
from jrbar.capacity_types import SourceKey
from jrbar.claude_quota import windows_from_payload
from jrbar.models import AgentMode, AgentStatus
from jrbar.provider_facts import WorkIdentifier, WorkKey
from jrbar.provider_reconnect import codex_app_server_probe
from jrbar.provider_usage_codex_claude import collect_claude, collect_codex
from jrbar.provider_usage_platform import ProviderSourceState, UsageLane, failure_snapshot
from jrbar.quota_power_hold import QuotaPowerHoldCoordinator
from jrbar.settings import AgentMonitorSettings
from tests.test_provider_usage_codex_claude import FixtureCredentials, preference, write_claude_account

T0 = 1_790_000_000.0
SOURCES = {"claude": "claude-oauth", "codex": "codex-app-server"}


def lane(provider, remaining, *, lane_id="five-hour", reset_at=T0 + 9000, **changes):
    return UsageLane(
        provider_id=provider, lane_id=lane_id, label="5-hour", remaining_percent=remaining,
        reset_at=reset_at, scope="account", model=None, feature=None, bindable=True,
        source_id=SOURCES.get(provider, f"{provider}-api"), window_minutes=300.0,
        **changes,
    )


def usage(read_at, provider, *lanes, **changes):
    blank = failure_snapshot(
        provider, observed_at=read_at, state=ProviderSourceState.ERROR, reason="x", action="Retry",
    )
    if changes.get("state") is ProviderSourceState.ERROR:
        return blank
    ready = {
        "state": ProviderSourceState.READY, "reason_code": None, "action_label": None,
        "account_discriminator": f"{provider}-account-fixture", "paid_usage_open": False,
    }
    return replace(blank, lanes=lanes, **(ready | changes))


def agent(provider="claude", mode=AgentMode.WORKING, at=T0, name="one"):
    source = SourceKey(provider, "hooks", "global", "live_agent_events")
    return AgentStatus(
        provider, f"{provider}:session:{name}", "Agent", mode,
        datetime.fromtimestamp(at, timezone.utc), "UserPromptSubmit",
        work_key=WorkKey(source, WorkIdentifier(f"session:{name}")),
    )


class Daemon:
    def __init__(self, monkeypatch, *statuses):
        self.modes = []
        self.now = T0
        monkeypatch.setattr(daemon_controller.time, "time", lambda: self.now)
        hold = SimpleNamespace(
            last_error=None, last_status_error=None, holding_requested=False,
            process_running=lambda: False, set_enabled=lambda _on: None,
            set_keep_display_awake=lambda _on: None, set_grace_seconds=lambda _s: None,
            update=lambda mode, **_facts: self.modes.append(mode) or False,
        )
        self.controller = SimpleNamespace(
            keep_awake=hold,
            closed_lid_awake=SimpleNamespace(set_keep_display_awake=lambda _on: None),
            settings=AgentMonitorSettings(),
            _quota_power_holds=QuotaPowerHoldCoordinator(),
            _production_battery_observation=None,
            last_keep_awake_error=None,
            sync_closed_lid_awake=lambda: None,
            leds_enabled=False,
            last_snapshot=SimpleNamespace(statuses=statuses),
            provider_usage_state=None,
        )

    def sync(self, now, *snapshots):
        self.now = now
        self.controller.provider_usage_state = SimpleNamespace(snapshots=snapshots)
        daemon_controller.StatusBarController.sync_keep_awake(self.controller, AgentMode.WORKING)
        return self.modes[-1]

    def after_two_readings(self, build):
        """The last word after two readings built by ``build(read_at)``."""
        self.sync(T0 + 60, *build(T0 + 60))
        self.sync(T0 + 180, *build(T0 + 180))
        return self.sync(T0 + 300, *build(T0 + 180))


HELD, RELEASED = AgentMode.WORKING, AgentMode.IDLE_READY


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_the_hold_ends_once_the_working_provider_has_no_quota_left(monkeypatch, provider) -> None:
    daemon = Daemon(monkeypatch, agent(provider))
    # A longer window with room left does not help: the short one is empty.
    def empty(at):
        return (usage(at, provider, lane(provider, 0.0), lane(provider, 60.0, lane_id="weekly")),)

    assert daemon.sync(T0 + 60, *empty(T0 + 60)) is HELD, "one reading is not enough"
    assert daemon.sync(T0 + 180, *empty(T0 + 180)) is HELD, "the agent only just went quiet"
    assert daemon.sync(T0 + 300, *empty(T0 + 180)) is RELEASED

    # The agent says something, so it can still work: paid credit, or a reset.
    daemon.controller.last_snapshot.statuses = (agent(provider, at=T0 + 310),)
    assert daemon.sync(T0 + 320, *empty(T0 + 180)) is HELD


@pytest.mark.parametrize(
    "case",
    [
        "quota left", "no reading", "stale", "old", "window over", "no reset time", "local copy",
        "one model only", "other provider", "no account", "second account", "read failed", "nothing",
    ],
)
def test_anything_less_than_that_keeps_the_mac_awake(monkeypatch, case) -> None:
    def build(at):
        empty = usage(at, "claude", lane("claude", 0.0))
        return {
            "quota left": (usage(at, "claude", lane("claude", 0.4)),),
            "no reading": (usage(at, "claude", lane("claude", None)),),
            "stale": (replace(empty, state=ProviderSourceState.STALE, reason_code="x", action_label="Retry"),),
            "old": (replace(empty, observed_at=at, read_at=at - 1000),),
            "window over": (usage(at, "claude", lane("claude", 0.0, reset_at=at - 1)),),
            "no reset time": (usage(at, "claude", lane("claude", 0.0, reset_at=None)),),
            "local copy": (replace(empty, lanes=(replace(empty.lanes[0], source_id="claude-statusline"),)),),
            "one model only": (replace(empty, lanes=(replace(empty.lanes[0], model="opus"),)),),
            "other provider": (usage(at, "codex", lane("codex", 0.0)),),
            "no account": (replace(empty, account_discriminator=None),),
            "second account": (empty, usage(at, "claude", lane("claude", 80.0), source_instance_id="work")),
            "read failed": (usage(at, "claude", state=ProviderSourceState.ERROR),),
            "nothing": (),
        }[case]

    assert Daemon(monkeypatch, agent()).after_two_readings(build) is HELD


@pytest.mark.parametrize(
    "others",
    [
        (agent(mode=AgentMode.TOOL_RUNNING, name="two"),),
        (agent(mode=AgentMode.LONG_TASK_PROGRESS, name="two"),),
        (agent("codex", name="two"),),
        (agent("grok", name="two"),),
    ],
)
def test_work_that_still_needs_the_mac_keeps_it_awake(monkeypatch, others) -> None:
    daemon = Daemon(monkeypatch, agent(), *others)
    assert daemon.after_two_readings(
        lambda at: (usage(at, "claude", lane("claude", 0.0)), usage(at, "grok", lane("grok", 0.0)))
    ) is HELD


def _iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


@pytest.mark.parametrize(
    ("paid", "expected"),
    [
        ({"extra_usage": {"is_enabled": False}}, RELEASED),
        ({"extra_usage": {"is_enabled": True, "monthly_limit": 5000, "used_credits": 5000}}, RELEASED),
        ({"extra_usage": {"is_enabled": True, "monthly_limit": 5000, "used_credits": 500}}, HELD),
        ({"extra_usage": {"is_enabled": True, "monthly_limit": None, "used_credits": 500}}, HELD),
        ({"extra_usage": {"is_enabled": False}, "spend": {"enabled": True}}, HELD),
        ({}, HELD),
    ],
    ids=["off", "used up", "room left", "no limit", "on in one place", "not stated"],
)
def test_claude_paid_usage_keeps_the_mac_awake_past_an_empty_window(monkeypatch, tmp_path, paid, expected) -> None:
    payload = {"five_hour": {"utilization": 100, "resets_at": _iso(T0 + 9000)}, **paid}

    write_claude_account(tmp_path, "one@example.invalid")

    def build(at):
        return (collect_claude(
            preference("claude"), home=tmp_path, observed_at=at,
            credentials=FixtureCredentials({("claude", "oauth-token"): "fixture-claude-session"}),
            quota_fetcher=lambda _token: windows_from_payload(payload),
            local_scanner=lambda *_args: None, statusline_reader=lambda _at: None,
        ),)

    assert Daemon(monkeypatch, agent()).after_two_readings(build) is expected


@pytest.mark.parametrize(
    ("banked", "expected"),
    [
        ({"hasCredits": False, "unlimited": False, "balance": "0"}, RELEASED),
        ({"hasCredits": True, "unlimited": False, "balance": "12.5"}, HELD),
        ({"hasCredits": False, "unlimited": True, "balance": None}, HELD),
        (None, HELD),
    ],
    ids=["none", "banked", "unlimited", "not stated"],
)
def test_codex_credits_keep_the_mac_awake_past_an_empty_window(monkeypatch, tmp_path, banked, expected) -> None:
    limits = {"limitId": "codex", "credits": banked,
              "primary": {"usedPercent": 100, "windowDurationMins": 300, "resetsAt": T0 + 9000}}
    replies = [{"id": 1, "result": {}},
               {"id": 2, "result": {"rateLimits": limits, "accountId": "account-fixture"}}]
    answer = "\n".join(map(json.dumps, replies))

    def build(at):
        return (collect_codex(
            preference("codex"), home=tmp_path, observed_at=at, local_scanner=lambda *_args: None,
            live_probe=lambda: codex_app_server_probe(runner=lambda: answer),
        ),)

    assert Daemon(monkeypatch, agent("codex")).after_two_readings(build) is expected
