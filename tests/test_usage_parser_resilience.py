"""One odd group or repeated window never takes down a provider's card.

A snapshot refuses two lanes with one id, and Antigravity's parser built
its lanes without the shared de-duplication, so two groups that both read
as "Gemini" raised ``duplicate usage lane`` and the whole card showed an
error. Groups the parser did not recognise were dropped without a word.
Every parser now builds its reading through one constructor that keeps
what parses and marks a clashing window as its own, non-binding lane.

The Antigravity payloads are shaped from the parser's own field names
(``groups[].displayName``, ``buckets[].window``/``remainingFraction``/
``resetTime``) with synthetic numbers; the recorded fixture has only the
two groups the parser already knew.
"""

from __future__ import annotations

import pytest

from jrbar.provider_usage_parsers import _snapshot, parse_antigravity_usage
from jrbar.provider_usage_platform import (
    ProviderSourceState,
    UsageLane,
    most_constrained_lane,
    provider_descriptors,
)

NOW = 1_780_000_000.0


def _bucket(bucket_id: str, window: str, fraction: float) -> dict:
    return {"bucketId": bucket_id, "window": window, "remainingFraction": fraction,
            "resetTime": "2026-05-29T03:00:00Z"}


def test_two_gemini_groups_keep_both_readings() -> None:
    payload = {"response": {"groups": [
        {"displayName": "Gemini Pro", "buckets": [_bucket("g-pro-5h", "five-hour", 0.8)]},
        {"displayName": "Gemini Flash", "buckets": [_bucket("g-flash-5h", "five-hour", 0.4)]},
    ]}}
    snapshot = parse_antigravity_usage(payload, observed_at=NOW)
    assert snapshot.state is ProviderSourceState.READY
    by_label = {lane.label: lane for lane in snapshot.lanes}
    assert set(by_label) == {"Gemini 5-Hour", "Gemini Flash 5-Hour"}
    assert by_label["Gemini 5-Hour"].remaining_percent == pytest.approx(80.0)
    assert by_label["Gemini 5-Hour"].bindable is True
    flash = by_label["Gemini Flash 5-Hour"]
    assert flash.remaining_percent == pytest.approx(40.0)
    assert flash.bindable is False, "a second pool is shown, never the account's ceiling"
    assert flash.window_minutes == 300


def test_an_unknown_group_is_shown_not_dropped() -> None:
    payload = {"response": {"groups": [
        {"displayName": "Gemini models", "buckets": [_bucket("g-5h", "five-hour", 0.6)]},
        {"displayName": "Image Models", "buckets": [_bucket("img-weekly", "weekly", 0.0)]},
        {"displayName": "Modèles spéciaux ✨", "buckets": [_bucket("x", "five-hour", 0.5)]},
    ]}}
    snapshot = parse_antigravity_usage(payload, observed_at=NOW)
    by_label = {lane.label: lane for lane in snapshot.lanes}
    image = by_label["Image Models Weekly"]
    assert image.remaining_percent == 0.0 and image.bindable is False
    assert image.window_minutes == 7 * 24 * 60
    assert "Modèles spéciaux ✨ 5-Hour" in by_label
    constrained = most_constrained_lane(snapshot)
    assert constrained is not None and constrained.label == "Gemini 5-Hour", (
        "an unknown pool never drives the lights"
    )


@pytest.mark.parametrize("provider_id", [d.provider_id for d in provider_descriptors()])
def test_no_provider_reading_is_refused_over_a_repeated_window(provider_id: str) -> None:
    def lane(remaining: float) -> UsageLane:
        return UsageLane(provider_id, "five-hour", "5-hour", remaining, NOW + 3600.0, "all",
                         None, None, True, "synthetic-source")

    snapshot = _snapshot(provider_id, observed_at=NOW, lanes=(lane(70.0), lane(70.0), lane(20.0)))
    assert [item.remaining_percent for item in snapshot.lanes] == [70.0, 20.0]
    assert [item.bindable for item in snapshot.lanes] == [True, False]
