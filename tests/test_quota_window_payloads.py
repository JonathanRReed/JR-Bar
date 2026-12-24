"""What the Claude and Codex readers make of a quota payload, before any window becomes a lane.

The payloads here are shapes the two services have really sent, with made-up
numbers.
"""

from __future__ import annotations

import pytest

from jrbar import claude_quota, usage_stats
from jrbar.provider_usage_parsers import parse_claude_usage, parse_codex_usage


def test_claude_ignores_a_boolean_utilization_and_accepts_the_reset_alias() -> None:
    windows = claude_quota.windows_from_payload(
        {
            "five_hour": {"utilization": True},
            "seven_day": {
                "utilization": 40,
                "reset_at": 1_777_777_777,
            },
        }
    )

    assert len(windows) == 1
    assert windows[0]["window_minutes"] == 10_080
    assert windows[0]["resets_at"] == 1_777_777_777


def test_a_nonfinite_or_boolean_number_is_skipped_without_crashing() -> None:
    codex = usage_stats.codex_windows_from_limits(
        {
            "primary": {"used_percent": float("nan"), "window_minutes": 300},
            "secondary": {"used_percent": 40, "window_minutes": float("inf")},
        }
    )
    claude = claude_quota.windows_from_payload(
        {
            "five_hour": {"utilization": float("inf")},
            "limits": [{"utilization": 20, "window_minutes": True}],
        }
    )

    assert codex == [
        {
            "label": "secondary",
            "used_percent": 40.0,
            "window_minutes": None,
            "resets_at": None,
            # Every normalized window names the limit FAMILY it came from, so
            # a model-scoped sub-cap's `primary` can never be read as the
            # account's own 5-hour ceiling.
            "limit_id": None,
            "limit_name": None,
            "account_limit": True,
        }
    ]
    assert claude == [
        {
            "label": "limit",
            "utilization": 20.0,
            "window_minutes": None,
            "resets_at": None,
        }
    ]


def test_claude_real_fable_limits_shape_keeps_only_scoped_weekly_extra__and_2_more() -> None:
    # --- scenario: claude_real_fable_limits_shape_keeps_only_scoped_weekly_extra
    payload = {
        "five_hour": {
            "utilization": 11.0,
            "resets_at": "2026-07-03T00:30:00.282668+00:00",
        },
        "seven_day": {
            "utilization": 9.0,
            "resets_at": "2026-07-08T09:00:00.282694+00:00",
        },
        "seven_day_opus": None,
        "seven_day_sonnet": None,
        "limits": [
            {
                "kind": "session",
                "group": "session",
                "percent": 11,
                "resets_at": "2026-07-03T00:30:00.282668+00:00",
                "scope": None,
                "is_active": True,
            },
            {
                "kind": "weekly_all",
                "group": "weekly",
                "percent": 9,
                "resets_at": "2026-07-08T09:00:00.282694+00:00",
                "scope": None,
                "is_active": False,
            },
            {
                "kind": "weekly_scoped",
                "group": "weekly",
                "percent": 5,
                "resets_at": "2026-07-08T09:00:00.283070+00:00",
                "scope": {
                    "model": {"id": None, "display_name": "Fable"},
                    "surface": None,
                },
                "is_active": False,
            },
        ],
    }

    windows = claude_quota.windows_from_payload(payload)

    assert [(window["label"], window["utilization"]) for window in windows] == [
        ("5-hour", 11.0),
        ("weekly", 9.0),
        ("Fable only", 5.0),
    ]
    assert [window["window_minutes"] for window in windows] == [300, 10_080, 10_080]
    assert windows[2]["resets_at"] == "2026-07-08T09:00:00.283070+00:00"

    # --- scenario: claude_scoped_windows_precede_one_routines_alias_without_duplicates
    payload = {
        "five_hour": {
            "utilization": 12.5,
            "resets_at": "2025-12-25T12:00:00.000Z",
        },
        "seven_day": {
            "utilization": 30,
            "resets_at": "2025-12-31T00:00:00.000Z",
        },
        "seven_day_routines": {
            "utilization": 18,
            "resets_at": "2026-01-01T00:00:00.000Z",
        },
        "seven_day_cowork": {
            "utilization": 19,
            "resets_at": "2026-01-02T00:00:00.000Z",
        },
        "limits": [
            {
                "kind": "weekly_scoped",
                "group": "weekly",
                "percent": 29,
                "resets_at": "2025-12-31T00:00:00.000Z",
                "scope": {
                    "model": {"id": None, "display_name": "Fable"},
                    "surface": None,
                },
                "is_active": False,
            },
            {
                "kind": "weekly_scoped",
                "group": "weekly",
                "percent": 31,
                "resets_at": "2025-12-31T00:00:00.000Z",
                "scope": {
                    "model": {"id": "all-models", "display_name": "All models"}
                },
            },
        ],
    }

    windows = claude_quota.windows_from_payload(payload)

    assert [window["label"] for window in windows] == [
        "5-hour",
        "weekly",
        "Fable only",
        "Daily Routines",
    ]
    assert windows[-1]["utilization"] == 18.0
    assert windows[-1]["window_minutes"] == 10_080

    # --- scenario: claude_top_level_model_weekly_aliases_preserve_duration_and_reset
    sonnet = claude_quota.windows_from_payload(
        {
            "five_hour": {"utilization": 10},
            "seven_day_sonnet": {
                "utilization": 41,
                "resets_at": "2026-07-08T09:00:00Z",
            },
        }
    )
    opus = claude_quota.windows_from_payload(
        {
            "five_hour": {"utilization": 10},
            "seven_day_opus": {
                "utilization": 42,
                "resets_at": "2026-07-09T09:00:00Z",
            },
        }
    )

    assert sonnet[1] == {
        "label": "Sonnet only",
        "utilization": 41.0,
        "window_minutes": 10_080,
        "resets_at": "2026-07-08T09:00:00Z",
    }
    assert opus[1] == {
        "label": "Opus only",
        "utilization": 42.0,
        "window_minutes": 10_080,
        "resets_at": "2026-07-09T09:00:00Z",
    }


def test_claude_malformed_routines_alias_falls_through_to_valid_cowork() -> None:
    windows = claude_quota.windows_from_payload(
        {
            "five_hour": {"utilization": 12.5},
            "seven_day_routines": {"utilization": "unknown"},
            "seven_day_cowork": {
                "utilization": 14,
                "resets_at": "2026-01-01T00:00:00.000Z",
            },
        }
    )

    assert windows[-1] == {
        "label": "Daily Routines",
        "utilization": 14.0,
        "window_minutes": 10_080,
        "resets_at": "2026-01-01T00:00:00.000Z",
    }


def test_codex_additional_limits_keep_their_length_and_reset() -> None:
    windows = usage_stats.codex_windows_from_limits(
        {
            "primary": {"used_percent": 22, "window_minutes": 300, "resets_at": "2026-08-12T05:00:00Z"},
            "secondary": {"used_percent": 43, "window_minutes": 10_080, "reset_at": 1_777_777_777},
            "additional_rate_limits": [{"name": "Spark", "used_percent": 68, "window_minutes": 1_440}],
        }
    )

    assert [window["window_minutes"] for window in windows] == [300, 10_080, 1_440]
    assert [window["used_percent"] for window in windows] == [22.0, 43.0, 68.0]
    assert [window["resets_at"] for window in windows] == ["2026-08-12T05:00:00Z", 1_777_777_777, None]


def test_an_extra_codex_allowance_named_primary_never_replaces_the_plans_own_window() -> None:
    windows = usage_stats.codex_windows_from_limits(
        {
            "primary": {"used_percent": 25.0, "window_minutes": 300},
            "additional_rate_limits": [{"name": "primary", "used_percent": 99.0, "window_minutes": 300}],
        }
    )

    lanes = {lane.lane_id: lane.remaining_percent for lane in parse_codex_usage(windows=windows, observed_at=1000).lanes}

    assert lanes["five-hour"] == 75.0


@pytest.mark.parametrize(
    ("parse", "window"),
    [
        (parse_claude_usage, {"label": "weekly", "utilization": 88.0}),
        (parse_codex_usage, {"label": "secondary", "used_percent": 88.0, "window_minutes": 10_080}),
    ],
)
def test_percent_used_is_turned_into_percent_left_exactly_once(parse, window) -> None:
    (lane,) = parse(windows=[{**window, "resets_at": "not a date"}], observed_at=1000).lanes

    assert lane.remaining_percent == 12.0
    # A reset that cannot be read stays unknown; it never becomes a countdown.
    assert lane.reset_at is None


def test_one_out_of_range_claude_window_does_not_cost_the_others() -> None:
    """A bad weekly reading must not hide the Opus limit too."""
    lanes = parse_claude_usage(
        windows=[{"label": "weekly", "utilization": 140.0}, {"label": "Opus only", "utilization": 88.0}],
        observed_at=1000,
    ).lanes

    assert [(lane.label, lane.remaining_percent) for lane in lanes] == [("Weekly", 0.0), ("Opus only", 12.0)]
