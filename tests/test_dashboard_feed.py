import json
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest

from jrbar.activity_ledger import ActivityEntry, ActivityKind
from jrbar.core_runtime import settings_from_document
from jrbar.provider_usage_platform import ProviderSourceState, ProviderUsageSnapshot, UsageLane
from jrbar.settings import AgentMonitorSettings
from tests.usage_burn import burned


def _usage_source(now=200.0):
    return ProviderUsageSnapshot(
        provider_id="codex", account_label="FIXTURE_ACCOUNT", observed_at=now,
        state=ProviderSourceState.READY, reason_code=None, action_label=None,
        lanes=(UsageLane("codex", "five_hour", "5h", 50, now + 10_000, "account",
                         None, None, True, "fixture"),),
        input_tokens=0, cached_input_tokens=0, output_tokens=0, model_count=0,
        estimated_cost_usd=None, cache_savings_usd=None, credits_remaining=None, incident=None,
        account_discriminator="fixture-account-discriminator",
    )


def test_dashboard_privacy_setting_round_trips_and_defaults():
    assert AgentMonitorSettings().to_dict()["dashboard_feed_privacy"] == "no_titles"
    document = AgentMonitorSettings().to_dict()
    del document["dashboard_feed_privacy"]
    assert settings_from_document(document).dashboard_feed_privacy == "no_titles"
    for value in ("full", "no_titles", "counts_only"):
        document["dashboard_feed_privacy"] = value
        assert settings_from_document(document).to_dict()["dashboard_feed_privacy"] == value
    document["dashboard_feed_privacy"] = ["full"]
    assert settings_from_document(document).dashboard_feed_privacy == "no_titles"


def test_dashboard_cache_serves_the_last_bundle_and_bounds_refresh_attempts():
    from jrbar.dashboard_feed import DashboardCache, empty_bundle

    jobs = []
    clock = SimpleNamespace(now=100.0)
    privacy = SimpleNamespace(value="full")
    cache = DashboardCache(clock=lambda: clock.now, monotonic=lambda: clock.now)

    def read():
        def enqueue(job):
            jobs.append(job)
            return True

        def build(mode):
            return {**empty_bundle(), "sessions": [{"label": "Fixture project"}] if mode == "full" else []}

        return cache.read(lambda: privacy.value, enqueue, build)

    assert read()["generated_at"] is None and read()["stale"]
    assert len(jobs) == 1
    jobs.pop()()
    assert read()["sessions"] == [{"label": "Fixture project"}]
    clock.now += 14
    assert read()["generated_at"] == 100 and not jobs
    clock.now += 1
    assert read()["generated_at"] == 100 and len(jobs) == 1
    clock.now = 150
    assert read()["stale"] and len(jobs) == 1
    privacy.value = "counts_only"
    assert read()["sessions"] == []
    jobs.pop()()
    assert read()["generated_at"] is None
    assert len(jobs) == 1
    jobs.pop()()
    assert read()["generated_at"] == 150


def test_dashboard_cadence_starts_when_the_scan_lane_picks_up_the_job():
    from jrbar.dashboard_feed import DashboardCache, empty_bundle

    jobs = []
    clock = SimpleNamespace(now=100.0)
    cache = DashboardCache(clock=lambda: clock.now, monotonic=lambda: clock.now)

    def enqueue(job):
        jobs.append(job)
        return True

    def read():
        return cache.read(lambda: "no_titles", enqueue, lambda _mode: empty_bundle())

    assert read()["stale"]
    clock.now = 150
    jobs.pop()()
    assert read()["generated_at"] == 150 and not jobs
    clock.now = 165
    assert read()["generated_at"] == 150 and len(jobs) == 1


@pytest.mark.parametrize("privacy", ["full", "no_titles", "counts_only"])
def test_dashboard_privacy_whitelists_fields(privacy):
    from jrbar.dashboard_feed import build_bundle, empty_bundle, usage_projection

    row = {
        "id": "codex:session:fixture", "provider": "codex", "kind": "main",
        "label": "FIXTURE_PROMPT", "project": "FIXTURE_PROJECT", "cwd": "/fixture/private",
        "ask": {"preview": "FIXTURE_ASK"}, "message": "FIXTURE_TRANSCRIPT",
    }
    entry = ActivityEntry(ActivityKind.COMPLETED, 100, "FIXTURE_PROMPT", "codex", row["id"])
    usage = usage_projection(SimpleNamespace(snapshots=(_usage_source(),)), {}, now=200)
    energy = {"heaviest": row["id"], "sessions": [{"session": row["id"], "cpu_percent": 12}]}
    bundle = build_bundle(privacy, {"sessions": [row]}, energy, {}, usage, (entry,), empty_bundle()["history"])
    wire = json.dumps(bundle)
    for forbidden in ("FIXTURE_PROMPT", "/fixture/private", "FIXTURE_ASK", "FIXTURE_TRANSCRIPT",
                      "FIXTURE_ACCOUNT", "fixture-account-discriminator"):
        assert forbidden not in wire
    if privacy == "counts_only":
        assert not bundle["sessions"] and not bundle["recent"] and bundle["energy"]["heaviest"] is None
    else:
        assert bundle["sessions"][0]["cpu_percent"] == 12
        assert ("label" in bundle["recent"][0]) == (privacy == "full")
        assert ("label" in bundle["sessions"][0]) == (privacy == "full")
        assert ("FIXTURE_PROJECT" in wire) == (privacy == "full")


def test_dashboard_byte_cap_trims_recent_before_sessions():
    from jrbar.dashboard_feed import MAX_BUNDLE_BYTES, cap_bundle, empty_bundle

    large = "🪐" * 120
    bundle = empty_bundle()
    bundle["recent"] = [{"label": large, "at": index} for index in range(50)]
    bundle["sessions"] = [{"label": large, "id": str(index)} for index in range(130)]
    cap_bundle(bundle)
    assert bundle["truncated"]
    assert not bundle["recent"]
    assert 1 < len(bundle["sessions"]) < 130
    assert bundle["sessions"][0]["id"] == "0"
    assert len(json.dumps(bundle, ensure_ascii=True, separators=(",", ":")).encode()) < MAX_BUNDLE_BYTES


def test_dashboard_at_the_byte_limit_drops_a_row():
    from jrbar.dashboard_feed import MAX_BUNDLE_BYTES, cap_bundle, empty_bundle

    bundle = empty_bundle()
    bundle["recent"] = [{"label": ""}]
    envelope_size = len(json.dumps(bundle, separators=(",", ":")))
    bundle["recent"][0]["label"] = "a" * (MAX_BUNDLE_BYTES - envelope_size)
    cap_bundle(bundle)
    assert bundle["truncated"] and bundle["recent"] == []


def _published(usage, buffer, now, working):
    from jrbar.core_projection import usage_document

    return usage_document(usage, usage_samples=buffer, now=now, working=working)


@pytest.mark.parametrize(("rate", "reset", "working", "expected"), [
    (20, 10_000, 1, (20, 9000)),
    (20, 9000, 1, (20, None)),   # the reset comes first
    (20, 10_000, 0, (20, None)), # nothing here is spending it
    (0, None, 1, (None, None)),  # not burning
])
def test_the_feed_shows_the_published_forecast(rate, reset, working, expected):
    from jrbar.dashboard_feed import usage_projection

    now = 99_960.0
    source = _usage_source(now)
    lane = replace(source.lanes[0], remaining_percent=50, reset_at=None if reset is None else now + reset)
    usage = SimpleNamespace(snapshots=(replace(source, lanes=(lane,)),))
    published = _published(usage, burned(*usage.snapshots, at=now, rate=rate), now, {source.provider_id: working})
    row, = usage_projection(usage, published, now=now)["providers"]
    window, = row["windows"]
    empty = None if expected[1] is None else now + expected[1]
    assert (window["burn_per_hour"], window["projected_empty_at"]) == (expected[0], empty)
    # Nothing published yet: the feed has no forecast of its own.
    assert usage_projection(usage, None, now=now)["providers"][0]["windows"][0]["burn_per_hour"] is None


def test_retained_quota_reports_original_success_and_suppresses_the_projection():
    from jrbar.dashboard_feed import usage_projection

    now = 99_960.0
    ready = _usage_source(now)
    ready = replace(ready, lanes=(replace(ready.lanes[0], remaining_percent=50, reset_at=now + 10_000),))
    stale = replace(ready, state=ProviderSourceState.STALE, observed_at=now + 90,
                    read_at=now, reason_code="network_unavailable")
    usage = SimpleNamespace(snapshots=(ready,))
    published = _published(usage, burned(ready, at=now, rate=20), now, {ready.provider_id: 1})
    row, = usage_projection(usage, published, now=now)["providers"]
    assert row["windows"][0]["projected_empty_at"] == now + 9000
    assert row["last_success_at"] == now
    row, = usage_projection(SimpleNamespace(snapshots=(stale,)), published, now=now + 90)["providers"]
    assert row["windows"][0]["used_pct"] == 50
    assert row["windows"][0]["projected_empty_at"] is None
    assert row["last_error_reason"] == "network"
    assert row["last_success_at"] == now


@pytest.mark.parametrize(("state", "reason", "expected"), [
    ("ready", None, None), ("disabled", "usage_off", None), ("unsupported", "no_quota", None),
    ("needs_sign_in", "credentials_missing", "sign_in_expired"),
    ("stale", "authentication_required", "sign_in_expired"), ("rate_limited", None, "rate_limited"),
    ("needs_consent", None, "consent_missing"), ("stale", "usage_consent_required", "consent_missing"),
    ("stale", "network_unavailable", "network"), ("error", "bad_response", "other"),
])
def test_usage_freshness_uses_safe_reason_codes(state, reason, expected):
    from jrbar.dashboard_feed import usage_error_reason

    assert usage_error_reason(state, reason) == expected


def test_history_uses_local_dates_and_retained_completion_evidence():
    from jrbar.dashboard_feed import build_history

    today = datetime(2026, 12, 3, 18).timestamp()
    yesterday = datetime(2026, 12, 2, 9).timestamp()
    day_before = datetime(2026, 12, 1, 9).timestamp()
    entries = (
        ActivityEntry(ActivityKind.ASKED, today, "Fixture", "codex"),
        ActivityEntry(ActivityKind.COMPLETED, yesterday, "Fixture", "codex", "one"),
        ActivityEntry(ActivityKind.COMPLETED, day_before, "Fixture", "codex", "two"),
    )
    history = build_history(entries, {("2026-12-02", "codex"): (123, 0.02)}, [yesterday, day_before], now=today)
    assert history["streak"] == {"current": 2, "best": 2}
    assert len(history["hours"]) == 24 and history["hours"][9] == 2
    assert history["days"][0] == {"date": "2026-12-02", "provider": "codex",
                                  "sessions_completed": 1, "tokens": 123, "cost_usd": 0.02}
