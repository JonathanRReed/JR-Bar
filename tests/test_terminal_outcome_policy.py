from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from jrbar.collector import LiveAgentMonitor
from jrbar.failure_policy import failure_signal_until, signals_failure
from jrbar.hook import hook_logged_at, process_hook_payload
from jrbar.models import AgentMode
from jrbar.operator_state import BootIdentifier, ClockSample

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


def _turn(tmp_path, provider, terminal, *, interrupted=False):
    monitor = LiveAgentMonitor(
        clock_sampler=lambda: ClockSample(NOW.timestamp(), 100.0, BootIdentifier("fixture")),
    )
    path = tmp_path / f"{provider}.jsonl"
    events = [{"hook_event_name": "UserPromptSubmit"}]
    if interrupted:
        events.append({"hook_event_name": "Interrupt"})
    events.append(terminal)
    for offset, fields in enumerate(events, start=1 - len(events)):
        payload = {"session_id": "ses_fixture", **fields}
        if provider == "cursor":
            payload["conversation_id"] = "ses_fixture"
        if provider == "antigravity":
            payload["antigravity"] = {"conversationId": "ses_fixture"}
        process_hook_payload(
            provider, path, json.dumps(payload),
            logged_at=hook_logged_at(NOW.timestamp() + offset),
            refresh_hint_handler=lambda hint: monitor.reconcile_refresh_hint(hint, log_path=path),
        )
    snapshot = monitor.snapshot()
    return (*snapshot.statuses, *snapshot.stale_statuses)[0]


@pytest.mark.parametrize("interrupted", [False, True])
def test_opencode_bare_session_error_does_not_flash_failure(tmp_path, interrupted):
    status = _turn(tmp_path, "opencode", {"hook_event_name": "StopFailure"}, interrupted=interrupted)
    assert status.mode is AgentMode.ENDED_UNCONFIRMED
    assert failure_signal_until(status) is None


@pytest.mark.parametrize("provider", ["claude", "codex", "grok", "opencode", "cursor", "gemini", "hermes", "antigravity", "kiro"])
@pytest.mark.parametrize(("cause", "expected"), [
    ("MessageAbortedError", "ended"),
    ("rate_limit", "capacity"),
    (429, "capacity"),
    ("billing_error", "capacity"),
    ("overloaded", "capacity"),
    ("service_error", "failed"),
])
def test_terminal_outcomes_across_providers(tmp_path, provider, cause, expected):
    status = _turn(tmp_path, provider, {
        "hook_event_name": "stop_failure" if provider == "kiro" else "StopFailure", "error": cause,
        "antigravity": {"conversationId": "ses_fixture"},
    })
    if expected == "ended":
        assert status.mode is AgentMode.ENDED_UNCONFIRMED
    elif expected == "capacity":
        assert status.is_capacity_limited
    else:
        assert status.mode is AgentMode.BLOCKED_ERROR
    assert signals_failure(status, now=NOW) == (expected == "failed")
    assert not signals_failure(status, now=NOW + timedelta(seconds=5))


def test_named_opencode_error_immediately_after_interrupt_stays_failed(tmp_path):
    status = _turn(tmp_path, "opencode", {
        "hook_event_name": "StopFailure", "error": "UnknownError",
    }, interrupted=True)
    assert status.mode is AgentMode.BLOCKED_ERROR
    assert signals_failure(status, now=NOW)


@pytest.mark.parametrize("provider", ["claude", "opencode", "grok", "codex", "gemini", "kiro"])
@pytest.mark.parametrize("error", ["AuthenticationError", "Connection reset by peer"])
def test_distinct_failures_after_interrupt_are_visible(tmp_path, provider, error):
    status = _turn(
        tmp_path, provider, {"hook_event_name": "StopFailure", "error": error}, interrupted=True,
    )
    assert status.mode is AgentMode.BLOCKED_ERROR
    assert status.event_name == "StopFailure"
    assert signals_failure(status, now=NOW)
    assert not signals_failure(status, now=NOW + timedelta(seconds=5))


def test_nested_status_code_is_capacity_without_a_failure_signal(tmp_path):
    status = _turn(tmp_path, "opencode", {"hook_event_name": "StopFailure", "error": {"data": {"statusCode": 429}}})
    assert status.is_capacity_limited
    assert not signals_failure(status, now=NOW)


def test_explicit_abort_wins_over_a_capacity_code(tmp_path):
    status = _turn(tmp_path, "opencode", {
        "hook_event_name": "StopFailure",
        "error": {"name": "MessageAbortedError", "statusCode": 429},
    })
    assert status.mode is AgentMode.ENDED_UNCONFIRMED
    assert not status.is_capacity_limited


def test_typed_cancellation_replay_is_quiet_at_three_seconds(tmp_path):
    monitor = LiveAgentMonitor(
        clock_sampler=lambda: ClockSample(NOW.timestamp(), 100.0, BootIdentifier("fixture")),
    )
    path = tmp_path / "opencode.jsonl"
    for offset, event in (
        (-4, {"hook_event_name": "UserPromptSubmit"}),
        (-3, {"hook_event_name": "Interrupt"}),
        (0, {"hook_event_name": "StopFailure", "error": "MessageAbortedError"}),
    ):
        process_hook_payload(
            "opencode", path, json.dumps({"session_id": "ses_fixture", **event}),
            logged_at=hook_logged_at(NOW.timestamp() + offset),
            refresh_hint_handler=lambda hint: monitor.reconcile_refresh_hint(hint, log_path=path),
        )
    snapshot = monitor.snapshot()
    (status,) = snapshot.statuses
    assert status.mode is AgentMode.ENDED_UNCONFIRMED
    assert not signals_failure(status, now=NOW)
