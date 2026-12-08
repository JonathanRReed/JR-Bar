"""Every provider recovers from a sign-in error without a relaunch.

A sign-in failure closes a provider's gate until something changes. Only
Claude, Grok, Codex and Gemini had a sign-in file the gate could watch, and
only Claude and Grok were checked between refreshes. Every other provider
(Antigravity, Cursor, OpenCode, Kimi, Kilo, Kiro, Factory, Devin, the OpenAI
API, any named profile) stayed signed out until the app was relaunched or
the person clicked Refresh.

Now a provider whose own tool writes a sign-in file is watched through it,
and one with nothing to watch asks again once an hour. These tests run over
the provider registry. Homes are temporary, clocks are passed in, and the
collectors are fakes that count calls; nothing is sent anywhere.
"""

from __future__ import annotations

import pytest

from jrbar.provider_reconnect import (
    CREDENTIAL_SOURCES,
    TRANSIENT_BACKOFF_SECONDS,
    credential_source_paths,
    watches_credentials,
)
from jrbar.provider_usage_platform import (
    ProviderSourceState,
    ProviderUsageSnapshot,
    provider_descriptors,
)
from jrbar.provider_usage_runtime import ProviderUsageService
from jrbar.provider_usage_settings import default_provider_usage_settings

START = 1_780_000_000.0
HOUR = TRANSIENT_BACKOFF_SECONDS[-1]
PROVIDERS = [descriptor.provider_id for descriptor in provider_descriptors()]
#: Variables that move a provider's sign-in folder. Cleared so every path
#: lands inside the temporary home.
_HOME_VARIABLES = ("GROK_HOME", "GEMINI_CLI_HOME", "KIMI_CODE_HOME", "XDG_DATA_HOME",
                   "KIRO_DATA_DIR", "CODEX_HOME", "CLAUDE_CONFIG_DIR")


@pytest.fixture(autouse=True)
def _home_variables(monkeypatch):
    for name in _HOME_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("jrbar.provider_reconnect.keychain_fingerprint", lambda *_a, **_kw: ())


def _signed_out(provider_id: str, observed_at: float) -> ProviderUsageSnapshot:
    return ProviderUsageSnapshot(
        provider_id=provider_id, account_label=None, observed_at=observed_at,
        state=ProviderSourceState.NEEDS_SIGN_IN, reason_code="authentication_required",
        action_label="Sign in", lanes=(), input_tokens=0, cached_input_tokens=0,
        output_tokens=0, model_count=0, estimated_cost_usd=None, cache_savings_usd=None,
        credits_remaining=None, incident=None,
    )


def _service(home, provider_id: str, clock: list[float], calls: list[float], *,
             consented: bool = True, requires_consent: bool = False) -> ProviderUsageService:
    settings = default_provider_usage_settings().with_enabled(provider_id, True)
    settings = settings.with_usage_consent(provider_id, consented, source="settings")

    def collector(_preference, _home, observed, _credentials):
        calls.append(observed)
        return _signed_out(provider_id, observed)

    collector.requires_usage_consent = requires_consent
    return ProviderUsageService(
        settings_loader=lambda: settings, collectors={provider_id: collector},
        credentials=object(), home=home, clock=lambda: clock[0],
        incident_lookup=lambda *_args: None,
    )


def _sign_in(paths) -> None:
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"synthetic": "signed in"}', encoding="utf-8")


def test_every_watched_source_belongs_to_a_registered_provider() -> None:
    assert set(CREDENTIAL_SOURCES) <= set(PROVIDERS)


def test_antigravity_waits_on_the_clock_not_on_the_gemini_sign_in(tmp_path) -> None:
    """Antigravity reads the Gemini CLI's file only to name the account. Its
    sign-in lives in the Antigravity app, so watching that file would leave a
    signed-out Antigravity waiting on a file that never changes."""
    assert credential_source_paths(tmp_path, "antigravity") == ()
    assert not watches_credentials("antigravity")


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_a_signed_out_provider_recovers_without_a_relaunch(tmp_path, provider_id: str) -> None:
    clock, calls = [START], []
    paths = credential_source_paths(tmp_path, provider_id)
    assert all(tmp_path in path.parents for path in paths)
    service = _service(tmp_path, provider_id, clock, calls)
    try:
        service.refresh_now(providers=(provider_id,))
        assert len(calls) == 1
        clock[0] = START + 600.0
        service.refresh_now(providers=(provider_id,))
        assert len(calls) == 1, "a sign-in failure is not asked again ten minutes later"
        if paths:
            # The person signs in with the provider's own tool.
            assert watches_credentials(provider_id)
            assert service._watched_auth_providers_locked() == ((provider_id, "default"),)
            _sign_in(paths)
            clock[0] = START + 660.0
            service.refresh_now(providers=(provider_id,))
            assert len(calls) == 2, "a new sign-in file is noticed on the next refresh"
        else:
            clock[0] = START + HOUR + 1.0
            service.refresh_now(providers=(provider_id,))
            assert len(calls) == 2, "with nothing to watch, it asks again after an hour"
    finally:
        service.close()


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_a_signed_out_provider_is_never_asked_in_a_loop(tmp_path, provider_id: str) -> None:
    clock, calls = [START], []
    service = _service(tmp_path, provider_id, clock, calls)
    try:
        # Three hours of refreshes every minute, nothing changing.
        for minute in range(180):
            clock[0] = START + minute * 60.0
            service.refresh_now(providers=(provider_id,))
        assert len(calls) <= 4, f"{provider_id} asked {len(calls)} times in three hours"
    finally:
        service.close()


@pytest.mark.parametrize("provider_id", PROVIDERS)
def test_no_request_is_made_before_consent(tmp_path, provider_id: str) -> None:
    clock, calls = [START], []
    service = _service(tmp_path, provider_id, clock, calls, consented=False, requires_consent=True)
    try:
        for step in range(4):
            clock[0] = START + step * HOUR
            _sign_in(credential_source_paths(tmp_path, provider_id))
            service.refresh_now(providers=(provider_id,))
            assert service._watched_auth_providers_locked() == ()
        assert calls == []
    finally:
        service.close()


def test_a_named_profile_with_a_stored_key_retries_on_the_slow_schedule() -> None:
    from jrbar.provider_reconnect import FailureGate, note_failure, should_collect

    gate = note_failure(FailureGate(), now=START, terminal=True, fingerprint=None)
    assert not should_collect(gate, now=START + HOUR - 1.0, fingerprint=None, forced=False)
    assert should_collect(gate, now=START + HOUR, fingerprint=None, forced=False)
    watched = note_failure(FailureGate(), now=START, terminal=True, fingerprint=(("auth.json", 1, 2, 3),))
    assert not should_collect(watched, now=START + 10 * HOUR, fingerprint=(("auth.json", 1, 2, 3),),
                              forced=False), "an unchanged sign-in file is never re-asked"
