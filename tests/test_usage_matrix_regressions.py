"""Usage matrix regressions using synthetic credentials and offline responses."""

import json
import socket
import sqlite3
from dataclasses import replace

import pytest

from jrbar import provider_usage_runtime as runtime
from jrbar.core_projection import usage_document
from jrbar.provider_usage_consent import ConsentGatedCollector
from jrbar.provider_usage_qol import detect_reset_events, threshold_crossings
from jrbar.provider_usage_settings import default_provider_usage_settings
from tests.test_usage_account_identity import NOW, WEEK, _codex_auth, _reading

HOUR = 3600


@pytest.fixture(autouse=True)
def block_sockets(monkeypatch):
    attempts = []

    def deny(_socket, address, *args, **kwargs):
        attempts.append(address)
        raise OSError("Network blocked in review")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket.socket, "connect_ex", deny)
    yield
    assert not attempts


def test_opencode_key_switch_does_not_cross_anonymous_quota(tmp_path):
    from jrbar.provider_usage_collectors import collect_opencode
    settings = default_provider_usage_settings().with_usage_consent("opencode", True, source="settings")
    preference = settings.preference("opencode")

    def collect(secret, percent, at):
        return collect_opencode(
            preference, observed_at=at, home=tmp_path,
            env={"OPENCODE_API_KEY": secret, "XDG_DATA_HOME": str(tmp_path)},
            http_json=lambda *a, **k: {"usage": {"rolling": {"percent": percent, "resetsAt": NOW + HOUR}}},
        )

    first = collect("review-synthetic-a", 20, NOW)
    second = collect("review-synthetic-b", 90, NOW + 60)
    assert first.lanes and second.lanes
    assert not threshold_crossings((first,), (second,), {"opencode": 20})
    same_key = collect("review-synthetic-b", 20, NOW)
    assert threshold_crossings((same_key,), (second,), {"opencode": 20})
    almost_reset = replace(first, lanes=(replace(first.lanes[0], remaining_percent=5, reset_at=NOW + 10),))
    refilled = replace(second, lanes=(replace(second.lanes[0], remaining_percent=100, reset_at=NOW + WEEK),))
    assert not detect_reset_events((almost_reset,), (refilled,), seen_event_ids=frozenset())
    assert "review-synthetic-b" not in json.dumps(usage_document(
        runtime.ProviderUsageState((second,), NOW, NOW + 60, False)
    ))
    assert not threshold_crossings(
        (replace(first, account_discriminator=None),),
        (replace(second, account_discriminator=None),), {"opencode": 20},
    )


@pytest.fixture
def rotated_readings(tmp_path):
    return lambda provider: _rotated_readings(tmp_path, provider)


def _rotated_readings(tmp_path, provider):
    from jrbar.provider_usage_kilo import collect_kilo
    from jrbar.provider_usage_kimi import collect_kimi
    from jrbar.provider_usage_kiro import collect_kiro
    from tests.test_provider_usage_kilo import batch
    from tests.test_provider_usage_kimi import Store, counts, preference
    from tests.test_provider_usage_kiro import payload

    configured = default_provider_usage_settings().with_usage_consent(provider, True, source="settings")
    database = tmp_path / "kiro.sqlite"
    if provider == "kiro":
        with sqlite3.connect(database) as db:
            db.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("INSERT INTO state VALUES (?, ?)", (
                "api.codewhisperer.profile",
                json.dumps({"arn": "arn:aws:codewhisperer:us-east-1:000000000000:profile/review"})))

    def collect(token):
        store = Store(**{"api-key": token})
        if provider == "kimi":
            root = tmp_path / ".kimi-code"
            login = root / "credentials/kimi-code.json"
            login.parent.mkdir(parents=True, exist_ok=True)
            login.write_text(json.dumps({"access_token": token, "expires_at": NOW + HOUR}))
            (root / "device_id").write_text("synthetic-device")
            return collect_kimi(preference(source="cli"), observed_at=NOW, credentials=store,
                                home=tmp_path, http_json=lambda *a, **k: counts())
        if provider == "kilo":
            return collect_kilo(configured.preference(provider), observed_at=NOW, credentials=store,
                                home=tmp_path, http_json=lambda *a, **k: batch())
        with sqlite3.connect(database) as db:
            db.execute("INSERT OR REPLACE INTO auth_kv VALUES (?, ?)",
                       ("kirocli:odic:token", json.dumps({"access_token": token})))
        return collect_kiro(configured.preference(provider), observed_at=NOW, database_path=database,
                            http_json=lambda *a, **k: payload())

    before, after = collect("review-synthetic-old"), collect("review-synthetic-new")
    assert before.lanes and after.lanes
    assert before.account_discriminator and after.account_discriminator
    return before, after


@pytest.mark.parametrize("provider", ["kimi", "kilo", "kiro"])
def test_refresh_does_not_repeat_a_pace_alert_in_the_same_window(rotated_readings, provider):
    from jrbar.usage_pace import critical_pace_transitions, pace_window_key

    first, second = rotated_readings(provider)
    if provider == "kiro":
        assert first.account_discriminator == second.account_discriminator
    else:
        assert first.account_discriminator != second.account_discriminator
        low = replace(second, lanes=(replace(second.lanes[0], remaining_percent=5),))
        assert not threshold_crossings((first,), (low,), {provider: 20})
        exhausted = replace(first, lanes=(replace(first.lanes[0], remaining_percent=5, reset_at=NOW + 10),))
        refilled = replace(second, observed_at=NOW + 60,
                           lanes=(replace(second.lanes[0], remaining_percent=100, reset_at=NOW + WEEK),))
        assert not detect_reset_events((exhausted,), (refilled,), seen_event_ids=frozenset())
    original_lane = replace(first.lanes[0], remaining_percent=0, reset_at=NOW + HOUR)
    first = replace(first, lanes=(original_lane,))
    second = replace(second, lanes=(original_lane,), observed_at=NOW + 60)
    alerts = critical_pace_transitions((first,), (second,), now=NOW + 60,
                                       seen_keys=frozenset({pace_window_key(first, original_lane)}))
    assert alerts == ()
    if provider != "kiro":
        healthy = replace(second, lanes=(replace(original_lane, remaining_percent=100),))
        alerts = critical_pace_transitions((healthy,), (second,), now=NOW + 60, seen_keys=frozenset())
        assert len(alerts) == 1


@pytest.mark.parametrize("provider", ["factory", "kimi", "kilo", "kiro"])
def test_restored_reading_has_a_waiting_row(tmp_path, provider):
    saved = _reading(provider, 37, account="review-synthetic-account", label=None, at=NOW - 60)
    settings = default_provider_usage_settings().with_usage_consent(provider, True, source="settings")
    service = runtime.ProviderUsageService(
        settings_loader=lambda: settings, home=tmp_path, credentials=object(),
        collectors={provider: ConsentGatedCollector(provider, lambda *_: pytest.fail("Unexpected collection"))},
        clock=lambda: NOW, incident_lookup=lambda *_: None,
        state_loader=lambda: runtime.ProviderUsageState((saved,), NOW - 60, NOW, False),
    )
    try:
        row, = usage_document(service.snapshot(), detected_agents={provider: False})["providers"]
        assert row["id"] == provider
        assert not row["windows"]
        assert row["panel_visible"]
        assert row["status_text"] == "Waiting for first reading"
    finally:
        service.close()


def test_codex_shows_only_quota_bound_to_the_signed_in_account(tmp_path, monkeypatch):
    from jrbar.provider_account_identity import codex_account_discriminator
    from jrbar.provider_usage_codex_claude import collect_codex

    account_a, account_b = "synthetic-account-a", "synthetic-account-b"
    _codex_auth(tmp_path, account_a)
    a_identity = codex_account_discriminator(tmp_path, account_a)
    window_a = {"label": "primary", "used_percent": 82, "window_minutes": 300,
                "resets_at": NOW + HOUR, "limit_id": "codex"}
    facts = {"windows": [{**window_a, "account_discriminator": a_identity}],
             "windows_observed_at": NOW - 30}
    monkeypatch.setattr("jrbar.token_history_index.history_enabled", lambda: True)
    monkeypatch.setattr("jrbar.token_history_index.history_state", lambda *_: "ready")
    monkeypatch.setattr("jrbar.token_history_index.cached_card", lambda *_a, **_kw: dict(facts))
    pref = default_provider_usage_settings().with_usage_consent("codex", True, source="settings").preference("codex")

    old = collect_codex(pref, home=tmp_path, observed_at=NOW)
    assert old.lanes[0].remaining_percent == 18
    _codex_auth(tmp_path, account_b)
    waiting = collect_codex(pref, home=tmp_path, observed_at=NOW + 60)
    assert waiting.account_discriminator != old.account_discriminator
    assert not waiting.lanes
    assert waiting.reason_code == "waiting_for_first_reading"

    facts["windows"] = [window_a]
    assert not collect_codex(pref, home=tmp_path, observed_at=NOW + 60).lanes
    window_b = {"label": "primary", "used_percent": 25, "window_minutes": 10080,
                "resets_at": NOW + WEEK, "limit_id": "codex"}
    live = collect_codex(pref, home=tmp_path, observed_at=NOW + 60,
                         live_probe=lambda: {"account_id": account_b, "windows": [window_b]})
    assert [lane.remaining_percent for lane in live.lanes] == [75]
    assert live.account_discriminator == waiting.account_discriminator
    wrong_live = collect_codex(pref, home=tmp_path, observed_at=NOW + 60,
                               live_probe=lambda: {"account_id": account_a, "windows": [window_a]})
    assert not wrong_live.lanes

    def switch_during_probe():
        _codex_auth(tmp_path, account_a)
        return {"windows": [window_b]}

    switched = collect_codex(pref, home=tmp_path, observed_at=NOW + 120, live_probe=switch_during_probe)
    assert not switched.lanes
    assert switched.account_discriminator == a_identity


def test_codex_raw_id_is_removed_on_restore_and_resave(tmp_path):
    from jrbar.provider_usage_codex_claude import collect_codex
    from jrbar.provider_usage_store import load_provider_usage_state, save_provider_usage_state

    account_id = "synthetic-codex-review-id"
    _codex_auth(tmp_path, account_id)
    pref = default_provider_usage_settings().with_usage_consent("codex", True, source="settings").preference("codex")
    reading = collect_codex(pref, home=tmp_path, observed_at=NOW, local_scanner=lambda *_: {},
                            live_probe=lambda: {"account_id": account_id, "used_percent": 20})
    assert reading.account_discriminator
    assert reading.lanes and reading.account_label is None
    state = runtime.ProviderUsageState((reading,), NOW, NOW + 60, False)
    target = save_provider_usage_state(state, tmp_path / "usage.json")
    assert account_id not in target.read_text()
    document = json.loads(target.read_text())
    document["snapshots"][0].update(account_id=account_id, account_label=account_id)
    target.write_text(json.dumps(document))

    restored = load_provider_usage_state(target)
    assert restored.snapshots[0].account_discriminator == reading.account_discriminator
    assert not restored.snapshots[0].lanes
    assert account_id not in json.dumps(usage_document(restored))
    save_provider_usage_state(restored, target)
    assert account_id not in target.read_text()
