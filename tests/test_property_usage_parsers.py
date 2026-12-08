import json
import math
import random

import pytest

from jrbar import provider_usage_parsers as usage
from jrbar.claude_cli_usage import parse_usage_screen
from jrbar.claude_quota import windows_from_payload
from jrbar.provider_usage_store import _snapshot_document

NOW = 1_796_601_600.0
VALUES = (
    None, True, False, -1, 0, 1, 50, 100, 101, 1e308, 10**400, float("nan"), float("inf"),
    "", "50%", "100", "x", [], {}, [None], "0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00",
)
WINDOW_FIELDS = ("label", "utilization", "remainingFraction", "remainingPercent", "resets_at", "resetsAt", "reset_at")


def generated_row(randomizer, fields):
    return {field: randomizer.choice(VALUES) for field in fields if randomizer.random() < 0.7}


def parse_claude_windows(payload, *, observed_at):
    return usage.parse_claude_usage(windows=windows_from_payload(payload), observed_at=observed_at)


def snapshot_is_safe(snapshot):
    for lane in snapshot.lanes:
        remaining = lane.remaining_percent
        assert remaining is None or 0 <= remaining <= 100
        reset = lane.reset_at
        assert reset is None or (math.isfinite(reset) and reset >= 0)
    for field in ("input_tokens", "cached_input_tokens", "output_tokens", "model_count"):
        count = getattr(snapshot, field)
        assert count >= 0
    json.dumps(_snapshot_document(snapshot), allow_nan=False)


@pytest.mark.parametrize("seed", (1, 53, 97))
def test_usage_parsers_keep_generated_values_in_range(seed):
    randomizer = random.Random(seed)
    for case in range(32):
        row = generated_row(randomizer, WINDOW_FIELDS)
        windows = [row, randomizer.choice(VALUES)]
        payload = generated_row(
            randomizer, ("data", "usage", "limits", "subscriptions", "account", "resetAt", "credits", "modelUsage"),
        )
        parsers = (
            (usage.parse_codex_usage, (), {"windows": windows}),
            (parse_claude_windows, ({"five_hour": row, "limits": windows},), {}),
            (usage.parse_cursor_usage, (payload,), {}),
            (usage.parse_devin_usage, (payload,), {}),
            (usage.parse_grok_usage, (payload,), {}),
            (usage.parse_antigravity_usage, ({"groups": windows},), {}),
            (usage.parse_gemini_usage, ({"buckets": windows},), {}),
            (usage.parse_opencode_go_usage, ({"usage": {"rolling": row}},), {}),
            (usage.parse_openai_api_usage, ({"data": windows},), {}),
        )
        for parse, args, kwargs in parsers:
            try:
                try:
                    snapshot = parse(*args, observed_at=NOW, **kwargs)
                except ValueError as error:
                    assert parse in {usage.parse_gemini_usage, usage.parse_openai_api_usage}
                    assert str(error).startswith(("invalid OpenAI API", "incomplete OpenAI API", "Gemini payload"))
                    continue
                snapshot_is_safe(snapshot)
            except Exception as error:
                pytest.fail(f"{parse.__name__}, seed {seed}, case {case}: {error}\ninput: {(args, kwargs)!r}")

        percent = randomizer.choice(("99.5", "100", "101", "?", "2e4"))
        screen = f"Current session\n{percent}% used\nCurrent week (all models)\n20% used"
        try:
            parsed = parse_usage_screen(screen)
        except ValueError as error:
            assert str(error) == "claude_cli_usage_unavailable", (seed, case, screen)
        else:
            assert 0 <= parsed[0]["utilization"] <= 100, (seed, case, screen)
