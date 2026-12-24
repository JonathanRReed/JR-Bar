from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from jrbar.provider_reset_events import ResetDeliverySettings, ResetDeliveryState, begin_reset_delivery
from jrbar.provider_usage_event_store import (
    load_reset_delivery_state,
    save_reset_delivery_state,
)
from jrbar.provider_usage_qol import ResetEvent
from jrbar.provider_usage_settings import (
    default_provider_usage_settings,
    load_provider_usage_settings,
    save_provider_usage_settings,
)


def test_pending_reset_delivery_round_trips_across_restart__and_2_more(tmp_path: Path) -> None:
    # --- scenario: pending_reset_delivery_round_trips_across_restart
    target = tmp_path / "events.json"
    state = begin_reset_delivery(
        ResetDeliveryState(),
        ResetEvent("codex:weekly:event", "codex", "weekly", "Weekly reset", 1000, "acct", 900),
        ResetDeliverySettings(),
        now=1000,
    )
    save_reset_delivery_state(state, target)
    assert load_reset_delivery_state(target) == state

    # --- scenario: invalid_document_fails_closed
    target = tmp_path / "events.json"
    target.write_text(json.dumps({"schema_version": 99, "seen": ["bad"]}))
    assert load_reset_delivery_state(target) == ResetDeliveryState()

    # --- scenario: reset_channel_preferences_are_durable_and_default_enabled
    target = tmp_path / "settings.json"
    settings = default_provider_usage_settings()
    settings = settings._replace(replace(settings.preference("codex"), reset_hardware=False))
    save_provider_usage_settings(settings, target)
    restored = load_provider_usage_settings(target)
    preference = restored.settings.preference("codex")
    assert preference.reset_overlay is True
    assert preference.reset_hardware is False
    assert preference.reset_notification is True
    assert preference.reset_sound is True



def test_a_reset_store_of_the_wrong_shape_starts_empty_instead_of_stopping_the_daemon(tmp_path: Path) -> None:
    target = tmp_path / "events.json"
    for text in (
        json.dumps({"version": 1, "events": [{"nothing": "useful"}]}),
        json.dumps({"version": 1, "events": [5]}),
        json.dumps({"version": 1, "events": 7}),
        "[" * 60_000,
    ):
        target.write_text(text)
        assert load_reset_delivery_state(target) == ResetDeliveryState(), text[:40]
