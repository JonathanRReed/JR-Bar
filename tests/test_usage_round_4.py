"""Offline quota account regressions."""

import json
import os
import socket
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from jrbar.core_usage_samples import UsageSampleBuffer
from jrbar.provider_usage_codex_claude import collect_codex
from jrbar.provider_usage_collectors import collect_opencode
from jrbar.provider_usage_consent import ConsentGatedCollector, usage_off_snapshot
from jrbar.provider_usage_feedback import critical_pace_transitions
from jrbar.provider_usage_qol import merged_edge_baseline, threshold_crossings
from jrbar.provider_usage_runtime import ProviderUsageService, ProviderUsageState
from jrbar.provider_usage_settings import default_provider_usage_settings
from jrbar.usage_event_hooks import detect_usage_hook_events
from tests.test_codex_usage_lineage import _meta, _tokens, _write
from tests.test_usage_account_identity import NOW, _codex_auth, _reading

HOUR = 3600


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("Unexpected socket connection")

    for method in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, method, deny)
    monkeypatch.setattr(socket, "create_connection", deny)


def go_response(remaining):
    return {"usage": {"rolling": {"percent": 100 - remaining, "resetsAt": NOW + HOUR}}}


def go_auth(root, key):
    auth = root / "opencode/auth.json"
    auth.parent.mkdir(exist_ok=True)
    next_auth = auth.with_suffix(".new")
    next_auth.write_text(json.dumps({"opencode-go": {"type": "api", "key": key}}))
    next_auth.replace(auth)


def go_collect(pref, root, stamp, transport):
    return collect_opencode(
        pref, observed_at=stamp, home=root,
        env={"XDG_DATA_HOME": str(root)}, http_json=transport,
    )


@pytest.mark.parametrize("atomic", [True, False])
def test_go_a_b_a_discards_reply_started_before_switch_back(tmp_path, atomic):
    settings = default_provider_usage_settings().with_usage_consent("opencode", True, source="settings")
    pref = settings.preference("opencode")
    go_auth(tmp_path, "key-a")
    auth = tmp_path / "opencode/auth.json"
    original = auth.read_text()
    revision = auth.stat()
    before = go_collect(pref, tmp_path, NOW, lambda *_a, **_kw: go_response(80))
    requests = []

    def change_keys(*args, headers, **kwargs):
        requests.append(headers["Authorization"])
        if len(requests) == 1:
            response = go_response(5)
            if atomic:
                go_auth(tmp_path, "key-b")
                go_auth(tmp_path, "key-a")
            else:
                auth.write_text(original.replace("key-a", "key-b"))
                auth.write_text(original)
                os.utime(auth, ns=(revision.st_atime_ns, revision.st_mtime_ns))
            return response
        return go_response(75)

    after = go_collect(pref, tmp_path, NOW + 60, change_keys)
    alerts = threshold_crossings((before,), (after,), {"opencode": 20})
    assert (requests, after.lanes[0].remaining_percent, len(alerts)) == (
        ["Bearer key-a", "Bearer key-a"], 75, 0,
    )


def codex_probe(account, remaining):
    return {"account_id": account, "windows": [{
        "label": "primary", "limit_id": "codex",
        "used_percent": 100 - remaining, "window_minutes": 300,
        "resets_at": NOW + 3 * HOUR,
    }]}


def codex_service(root, clock, probe, scanner=None):
    settings = default_provider_usage_settings().with_usage_consent("codex", True, source="settings")

    def collect(pref, home, now, _credentials):
        options = {} if scanner is None else {"local_scanner": scanner}
        return collect_codex(pref, home=home, observed_at=now, live_probe=lambda: probe[0], **options)

    return ProviderUsageService(
        settings_loader=lambda: settings, home=root, credentials=object(),
        collectors={"codex": ConsentGatedCollector("codex", collect)},
        clock=lambda: clock[0], incident_lookup=lambda *_: None,
    )


def pace_alerts(before, after):
    return critical_pace_transitions(
        before.snapshots, after.snapshots, now=after.refreshed_at, seen_keys=frozenset(),
        samples=UsageSampleBuffer(),
    )


@pytest.mark.parametrize("first_back", [0, 80])
def test_codex_account_return_alerts_on_real_crossing(tmp_path, first_back):
    stamp, probe = [NOW], [codex_probe("account-a", 80)]
    service = codex_service(tmp_path, stamp, probe, scanner=lambda *_: {})
    try:
        _codex_auth(tmp_path, "account-a")
        a = service.refresh_now(force=True)
        _codex_auth(tmp_path, "account-b")
        stamp[0] += 60
        probe[0] = codex_probe("account-b", 0)
        b = service.refresh_now(force=True)
        assert b.by_provider("codex").lanes[0].remaining_percent == 0
        assert not pace_alerts(a, b)
        assert not threshold_crossings(a.snapshots, b.snapshots, {"codex": 20})
        assert not detect_usage_hook_events(a.snapshots, b.snapshots, thresholds={"codex": 20})
        baseline = merged_edge_baseline(a, b)

        _codex_auth(tmp_path, "account-a")
        stamp[0] += HOUR
        probe[0] = codex_probe("account-a", first_back)
        back = service.refresh_now(force=True)
        assert back.by_provider("codex").lanes[0].remaining_percent == first_back
        stamp[0] += 60
        probe[0] = codex_probe("account-a", 0)
        next_read = service.refresh_now(force=True)
        crossings = (
            len(pace_alerts(baseline, back)),
            len(pace_alerts(merged_edge_baseline(baseline, back), next_read)),
        )
        assert len(pace_alerts(a, back if first_back == 0 else next_read)) == 1
        assert crossings == ((1, 0) if first_back == 0 else (0, 1))
        prior_back = merged_edge_baseline(baseline, back)
        thresholds = {"codex": 20}
        assert (
            len(threshold_crossings(baseline.snapshots, back.snapshots, thresholds)),
            len(threshold_crossings(prior_back.snapshots, next_read.snapshots, thresholds)),
        ) == crossings
        hook_pairs = ((baseline, back), (prior_back, next_read))
        low_hooks = tuple(sum(event.name == "quota_low" for event in detect_usage_hook_events(
            prior.snapshots, state.snapshots, thresholds=thresholds,
        )) for prior, state in hook_pairs)
        assert low_hooks == crossings
    finally:
        service.close()


@pytest.mark.parametrize("interlude", ["expiry", "usage off"])
def test_codex_drops_archived_baselines_after_expiry_or_consent_withdrawal(interlude):
    account_a = _reading("codex", 80, account="account-a", label=None, reset_at=NOW + HOUR)
    account_b = _reading("codex", 60, account="account-b", label=None, at=NOW + 60, reset_at=NOW + 2 * HOUR)
    before = ProviderUsageState((account_a,), NOW, None, False)
    previous = merged_edge_baseline(before, ProviderUsageState((account_b,), NOW + 60, None, False))
    if interlude == "expiry":
        returning_at = NOW + HOUR
        reset = NOW + 2 * HOUR
    else:
        off = usage_off_snapshot("codex", observed_at=NOW + 120)
        previous = merged_edge_baseline(previous, ProviderUsageState((off,), NOW + 120, None, False))
        returning_at = NOW + 180
        reset = NOW + HOUR
    returning = _reading("codex", 0, account="account-a", label=None, at=returning_at, reset_at=reset)
    current = ProviderUsageState((returning,), returning_at, None, False)
    assert not pace_alerts(previous, current)
    assert not threshold_crossings(previous.snapshots, current.snapshots, {"codex": 20})
    assert not any(event.name.startswith("quota_") for event in detect_usage_hook_events(
        previous.snapshots, current.snapshots, thresholds={"codex": 20},
    ))


def test_an_older_codex_rollout_cannot_replace_the_alert_baseline():
    a = _reading("codex", 10, account="a", label=None)
    b = _reading("codex", 60, account="b", label=None, at=NOW + 60)
    older = _reading("codex", 80, account="a", label=None, at=NOW + 120)
    older = replace(older, read_at=NOW - 60)
    latest = _reading("codex", 5, account="a", label=None, at=NOW + 180)
    previous = merged_edge_baseline(
        ProviderUsageState((a,), NOW, None, False),
        ProviderUsageState((b,), NOW + 60, None, False),
    )
    previous = merged_edge_baseline(previous, ProviderUsageState((older,), NOW + 120, None, False))
    assert not threshold_crossings(previous.snapshots, (latest,), {"codex": 20})


def codex_rollout(root, event_at, *, event_account=None, limit_account=None):
    target = root / ".codex/sessions/rollout-review.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.fromtimestamp(event_at, timezone.utc).isoformat()
    event = _tokens(100, 100, timestamp)
    event["payload"]["rate_limits"] = {
        "limit_id": "codex", "primary": {
            "used_percent": 42, "window_minutes": 300, "resets_at": NOW + HOUR,
        },
    }
    if event_account is not None:
        event["payload"]["account_id"] = event_account
    if limit_account is not None:
        event["payload"]["rate_limits"]["account_id"] = limit_account
    _write(target, [_meta("review-session", timestamp=timestamp), event])


@pytest.mark.parametrize("rollout_age", [HOUR, 7 * HOUR])
def test_codex_probe_failure_keeps_newer_verified_reading(tmp_path, monkeypatch, rollout_age):
    monkeypatch.setattr("jrbar.token_history_index.history_enabled", lambda: False)
    _codex_auth(tmp_path, "account-a")
    stamp, probe = [NOW], [codex_probe("account-a", 80)]
    service = codex_service(tmp_path, stamp, probe)
    try:
        codex_rollout(tmp_path, NOW - rollout_age, event_account="account-a")
        live = service.refresh_now(force=True).by_provider("codex")
        assert (live.state.value, live.lanes[0].remaining_percent) == ("ready", 80)
        stamp[0] += 60
        probe[0] = None
        retained = service.refresh_now(force=True).by_provider("codex")
        assert (retained.state.value, retained.lanes[0].remaining_percent, retained.effective_read_at) == (
            "stale", 80, NOW,
        )
        stamp[0] += 60
        event_at = stamp[0] - 15
        codex_rollout(tmp_path, event_at, event_account="account-a")
        newer = service.refresh_now(force=True).by_provider("codex")
        assert (newer.state.value, newer.lanes[0].remaining_percent, newer.effective_read_at) == (
            "ready", 58, event_at,
        )
    finally:
        service.close()
