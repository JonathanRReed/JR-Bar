"""Credential reads are the one place this app can embarrass its user.

Two properties are non-negotiable: it never raises a Keychain dialog on a
background timer, and a secret never reaches a log, a repr, or a traceback.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from jrbar.credentials import (
    CLAUDE_CODE_KEYCHAIN,
    CodexTokens,
    CredentialOutcome,
    CredentialResult,
    KeychainConsentLedger,
    KeychainItem,
    read_codex_tokens,
    read_keychain_secret,
)


def _completed(returncode: int, stdout: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["security"], returncode=returncode, stdout=stdout, stderr="")


def test_a_lost_background_grant_is_not_a_sign_out_or_a_new_prompt(tmp_path):
    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    ledger.record_success(CLAUDE_CODE_KEYCHAIN.service, 1000)
    result = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN, allow_prompt=False, ledger=ledger,
        runner=lambda _: _completed(3), now=1001,
    )
    assert result.outcome.value == "access_lost"
    assert not ledger.standing_grant(CLAUDE_CODE_KEYCHAIN.service)
    again = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN, allow_prompt=False, ledger=ledger,
        runner=lambda _: pytest.fail("Lost permission must not trigger repeated reads"), now=1002,
    )
    assert again.outcome.value == "access_lost"
    assert read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN, allow_prompt=True, ledger=ledger,
        runner=lambda _: _completed(0, "synthetic-token"), now=1003,
    ).ok
    assert ledger.standing_grant(CLAUDE_CODE_KEYCHAIN.service)


def test_claude_foreground_and_background_prefer_bounded_system_tool(tmp_path, monkeypatch):
    monkeypatch.setattr("jrbar.credentials._keychain_is_unlocked", lambda: True)
    from jrbar import credentials as module

    calls = []

    def run(arguments, **kwargs):
        calls.append((arguments, kwargs))
        return _completed(0, "synthetic-secret")

    monkeypatch.setattr(module.subprocess, "run", run)
    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    assert read_keychain_secret(CLAUDE_CODE_KEYCHAIN, allow_prompt=True, ledger=ledger).ok
    assert read_keychain_secret(CLAUDE_CODE_KEYCHAIN, allow_prompt=False, ledger=ledger).ok
    foreground, background = calls
    assert foreground[0][:3] == background[0][:3]
    assert foreground[0] == ["/usr/bin/security", "find-generic-password", "-s", "Claude Code-credentials", "-w"]
    assert "--allow-prompt" not in foreground[0]
    assert "--allow-prompt" not in background[0]
    assert background[1]["timeout"] <= 5


def test_direct_reader_still_works_when_system_tool_is_unavailable(tmp_path, monkeypatch):
    from jrbar import credentials as module

    calls = []
    def run(arguments, **kwargs):
        calls.append(arguments)
        assert kwargs["timeout"] <= 2
        assert "--allow-prompt" not in arguments
        return _completed(44) if arguments[0] == "/usr/bin/security" else _completed(0, "synthetic-direct-secret")

    monkeypatch.setattr(module.subprocess, "run", run)
    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    ledger.record_success(CLAUDE_CODE_KEYCHAIN.service, 1000)
    result = read_keychain_secret(CLAUDE_CODE_KEYCHAIN, allow_prompt=False, ledger=ledger)
    assert result.ok
    assert result.secret == "synthetic-direct-secret"
    assert calls[0][1:3] == ["-m", "jrbar.keychain_read"]


@pytest.mark.parametrize("code, outcome", [(3, CredentialOutcome.ACCESS_LOST), (2, CredentialOutcome.UNAVAILABLE)])
def test_background_reader_refusal_has_no_prompt_fallback(tmp_path, monkeypatch, code, outcome):
    from jrbar import credentials as module

    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    ledger.record_success(CLAUDE_CODE_KEYCHAIN.service, 1_000)
    calls = []

    def run(arguments, **kwargs):
        calls.append(arguments)
        return _completed(code)

    monkeypatch.setattr(module.subprocess, "run", run)
    result = read_keychain_secret(CLAUDE_CODE_KEYCHAIN, allow_prompt=False, ledger=ledger)
    assert result.outcome is outcome
    assert result.secret is None
    assert len(calls) == 1
    assert all("--allow-prompt" not in call for call in calls)
    assert ledger.standing_grant(CLAUDE_CODE_KEYCHAIN.service) == (code != 3)
    assert (ledger.retry_at(CLAUDE_CODE_KEYCHAIN.service, 1_001) is not None) == (code == 3)


def test_background_reads_never_reach_the_keychain__and_2_more(tmp_path: Path) -> None:
    # --- scenario: background_reads_never_reach_the_keychain
    """The property that keeps this app off the 'why is it asking' list."""
    calls: list[KeychainItem] = []

    def runner(item):
        calls.append(item)
        return _completed(0, "secret-value")

    result = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN,
        allow_prompt=False,
        ledger=KeychainConsentLedger(tmp_path / "consent.json"),
        runner=runner,
    )

    assert result.outcome is CredentialOutcome.PROMPT_NOT_ALLOWED
    assert calls == [], "a background read reached the Keychain"
    assert result.secret is None

    # --- scenario: explicit_read_returns_the_secret
    result = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN,
        allow_prompt=True,
        ledger=KeychainConsentLedger(tmp_path / "consent.json"),
        runner=lambda item: _completed(0, "secret-value\n"),
    )
    assert result.ok
    assert result.secret == "secret-value"

    # --- scenario: a_denial_is_not_retried_on_the_next_tick
    """"Deny" is an answer. Asking again in 30 seconds is harassment."""
    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    attempts = 0

    def runner(item):
        nonlocal attempts
        attempts += 1
        return _completed(128)  # user dismissed the dialog

    first = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN, allow_prompt=True, ledger=ledger, runner=runner, now=1_000.0
    )
    assert first.outcome is CredentialOutcome.DENIED
    assert first.retry_at is not None and first.retry_at > 1_000.0

    second = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN, allow_prompt=True, ledger=ledger, runner=runner, now=1_060.0
    )
    assert second.outcome is CredentialOutcome.COOLING_DOWN
    assert attempts == 1, "prompted again while cooling down"



def test_the_cooldown_survives_a_restart__and_2_more(tmp_path: Path) -> None:
    # --- scenario: the_cooldown_survives_a_restart
    """A fresh ledger object reads the same file -- relaunching is not consent."""
    path = tmp_path / "consent.json"
    KeychainConsentLedger(path).record_denial(CLAUDE_CODE_KEYCHAIN.service, 1_000.0)

    result = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN,
        allow_prompt=True,
        ledger=KeychainConsentLedger(path),
        runner=lambda item: pytest.fail("prompted after a restart"),
        now=1_500.0,
    )
    assert result.outcome is CredentialOutcome.COOLING_DOWN

    # --- scenario: repeated_denials_escalate_the_cooldown
    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    first = ledger.record_denial("svc", 0.0)
    second = ledger.record_denial("svc", 0.0)
    assert second > first, "a second denial must back off harder"

    # --- scenario: success_clears_the_cooldown
    path = tmp_path / "consent.json"
    ledger = KeychainConsentLedger(path)
    ledger.record_denial(CLAUDE_CODE_KEYCHAIN.service, 1_000.0)

    read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN,
        allow_prompt=True,
        ledger=ledger,
        runner=lambda item: _completed(0, "ok"),
        now=999_999.0,
    )
    assert ledger.retry_at(CLAUDE_CODE_KEYCHAIN.service, 1_000_000.0) is None



def test_a_secret_never_appears_in_a_repr() -> None:
    """reprs end up in tracebacks, logs and pytest output."""
    result = CredentialResult(CredentialOutcome.OK, secret="hunter2")
    assert "hunter2" not in repr(result)
    assert "redacted" in repr(result)

    tokens = CodexTokens(
        access_token="tok-secret",
        account_id="acct-1",
        refresh_token="refresh-secret",
        last_refresh=None,
    )
    rendered = repr(tokens)
    assert "tok-secret" not in rendered and "refresh-secret" not in rendered
    assert "acct-1" not in rendered


def test_codex_tokens_read_from_disk__and_2_more(tmp_path: Path) -> None:
    # --- scenario: codex_tokens_read_from_disk
    path = tmp_path / "auth.json"
    path.write_text(
        json.dumps(
            {
                "auth_mode": "oauth",
                "last_refresh": "2026-08-13T00:00:00Z",
                "tokens": {
                    "access_token": "at",
                    "account_id": "acct",
                    "refresh_token": "rt",
                },
            }
        )
    )
    tokens = read_codex_tokens(path)
    assert tokens is not None
    assert tokens.access_token == "at"
    assert tokens.account_id == "acct"

    # --- scenario: malformed_codex_auth_is_absence_not_a_crash
    for payload in [
        "{}",
        '{"tokens": {}}',
        '{"tokens": {"access_token": ""}}',
        '{"tokens": []}',
        "not json at all",
    ]:
        path = tmp_path / "auth.json"
        path.write_text(payload)
        assert read_codex_tokens(path) is None

    # --- scenario: missing_codex_auth_is_absence
    assert read_codex_tokens(tmp_path / "nope.json") is None



# --- Standing consent: background reads only after a granted foreground one


def _ok_runner(item):
    import subprocess

    return subprocess.CompletedProcess([], 0, stdout="secret-payload\n", stderr="")


def test_background_read_is_refused_without_a_standing_grant__and_2_more(tmp_path) -> None:
    # --- scenario: background_read_is_refused_without_a_standing_grant
    ledger = KeychainConsentLedger(tmp_path / "consent.json")

    def runner(item):
        raise AssertionError("no grant on record: security must not run")

    result = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN,
        allow_prompt=False,
        ledger=ledger,
        runner=runner,
    )
    assert result.outcome is CredentialOutcome.PROMPT_NOT_ALLOWED

    # --- scenario: a_granted_foreground_read_authorizes_background_reads
    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    first = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN,
        allow_prompt=True,
        ledger=ledger,
        runner=_ok_runner,
    )
    assert first.ok
    assert ledger.standing_grant(CLAUDE_CODE_KEYCHAIN.service)

    background = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN,
        allow_prompt=False,
        ledger=ledger,
        runner=_ok_runner,
    )
    assert background.ok
    assert background.secret == "secret-payload"

    # --- scenario: a_denial_revokes_the_standing_grant
    import subprocess

    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    ledger.record_success(CLAUDE_CODE_KEYCHAIN.service, 1_000.0)

    def cancels(item):
        return subprocess.CompletedProcess([], 128, stdout="", stderr="")

    denied = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN,
        allow_prompt=True,
        ledger=ledger,
        runner=cancels,
        now=2_000.0,
    )
    assert denied.outcome is CredentialOutcome.DENIED
    assert not ledger.standing_grant(CLAUDE_CODE_KEYCHAIN.service), (
        "a revoked grant falls back to foreground-only"
    )



def test_a_background_read_cannot_park_a_worker_thread_for_half_a_minute(tmp_path, monkeypatch):
    """A dialog the user must answer legitimately takes seconds. A
    BACKGROUND read must not wait on one at all -- 30s of a stalled
    worker was the hazard (2026-08-27 mining)."""
    import inspect

    from jrbar import credentials as module

    seen = {}

    def runner(item, *, timeout, allow_prompt):
        seen["timeout"] = timeout
        import subprocess

        return subprocess.CompletedProcess([], 1, stdout="", stderr="")

    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    ledger.record_success(CLAUDE_CODE_KEYCHAIN.service, 1_000.0)
    monkeypatch.setattr(module, "_run_security_reader", lambda *args, **kwargs: _completed(44))
    original = module._run_keychain_reader
    module._run_keychain_reader = runner
    try:
        read_keychain_secret(
            CLAUDE_CODE_KEYCHAIN, allow_prompt=False, ledger=ledger
        )
        background = seen["timeout"]
        read_keychain_secret(CLAUDE_CODE_KEYCHAIN, allow_prompt=True)
        foreground = seen["timeout"]
    finally:
        module._run_keychain_reader = original

    assert background <= 5.0, "no dialog is expected, so do not wait for one"
    assert foreground >= background, "a real prompt gets room to be answered"
    source = inspect.getsource(module)
    assert "_SECURITY_BACKGROUND_TIMEOUT_SECONDS" in source


@pytest.mark.parametrize("code, error", [(128, ""), (3, ""), (1, "User interaction is not allowed"), (1, "User canceled")])
def test_security_denial_revokes_both_grants_and_cools_down(tmp_path, monkeypatch, code, error):
    monkeypatch.setattr("jrbar.credentials._keychain_is_unlocked", lambda: True)
    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    ledger.record_success(CLAUDE_CODE_KEYCHAIN.service, 1000, security=True)
    calls = []

    def tool(item, **kwargs):
        calls.append(kwargs)
        return subprocess.CompletedProcess([], code, stdout="", stderr=error)

    result = read_keychain_secret(CLAUDE_CODE_KEYCHAIN, allow_prompt=False, ledger=ledger,
        security_runner=tool, runner=lambda _: pytest.fail("second dialog"), now=1001)
    assert result.outcome is CredentialOutcome.DENIED
    assert result.retry_at == 4601
    assert not ledger.security_grant(CLAUDE_CODE_KEYCHAIN.service)
    assert not ledger.standing_grant(CLAUDE_CODE_KEYCHAIN.service)
    again = read_keychain_secret(CLAUDE_CODE_KEYCHAIN, allow_prompt=True, ledger=ledger,
        security_runner=tool, now=1002)
    assert again.outcome is CredentialOutcome.COOLING_DOWN
    assert len(calls) == 1


def test_direct_grant_cannot_authorize_security_tool(tmp_path):
    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    ledger.record_success(CLAUDE_CODE_KEYCHAIN.service, 1000)
    result = read_keychain_secret(CLAUDE_CODE_KEYCHAIN, allow_prompt=False, ledger=ledger,
        runner=lambda _: _completed(0, "synthetic"),
        security_runner=lambda *a, **kw: pytest.fail("security has no foreground grant"), now=1001)
    assert result.ok
    assert not ledger.security_grant(CLAUDE_CODE_KEYCHAIN.service)


def test_locked_keychain_skips_tool_and_backs_off(tmp_path, monkeypatch):
    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    ledger.record_success(CLAUDE_CODE_KEYCHAIN.service, 1000, security=True)
    checks = []
    monkeypatch.setattr("jrbar.credentials._keychain_is_unlocked", lambda: checks.append(True) or False)
    for now in (1001, 1002):
        result = read_keychain_secret(CLAUDE_CODE_KEYCHAIN, allow_prompt=False, ledger=ledger,
            security_runner=lambda *a, **kw: pytest.fail("locked Keychain read"), now=now)
        assert result.outcome is CredentialOutcome.ACCESS_LOST
        assert result.retry_at == 1301
    assert checks == [True]


def test_prompt_tool_gets_thirty_seconds_and_timeout_never_opens_second_dialog(tmp_path):
    ledger = KeychainConsentLedger(tmp_path / "consent.json")

    def tool(item, *, timeout):
        assert timeout == 30
        raise subprocess.TimeoutExpired("synthetic", timeout)

    result = read_keychain_secret(CLAUDE_CODE_KEYCHAIN, allow_prompt=True, ledger=ledger,
        security_runner=tool, runner=lambda _: pytest.fail("second dialog"), now=1000)
    assert result.outcome is CredentialOutcome.DENIED
    assert result.retry_at == 4600


def test_background_security_timeout_revokes_grant_until_another_click(tmp_path, monkeypatch):
    monkeypatch.setattr("jrbar.credentials._keychain_is_unlocked", lambda: True)
    ledger_path = tmp_path / "consent.json"
    ledger = KeychainConsentLedger(ledger_path)
    ledger.record_success(CLAUDE_CODE_KEYCHAIN.service, 1000, security=True)
    attempts = []

    def tool(item, *, timeout):
        attempts.append(True)
        raise subprocess.TimeoutExpired("synthetic", timeout)

    for now in (2000, 2301, 2700, 3002):
        result = read_keychain_secret(
            CLAUDE_CODE_KEYCHAIN, allow_prompt=False,
            ledger=KeychainConsentLedger(ledger_path), now=now,
            security_runner=tool, runner=lambda _: pytest.fail("second reader"),
        )
        assert result.outcome is CredentialOutcome.ACCESS_LOST
    assert attempts == [True]
    assert not ledger.security_grant(CLAUDE_CODE_KEYCHAIN.service)
    assert not ledger.standing_grant(CLAUDE_CODE_KEYCHAIN.service)
    assert read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN, allow_prompt=True, ledger=ledger, now=3003,
        security_runner=lambda *a, **kw: _completed(0, "synthetic"),
    ).ok
    assert ledger.security_grant(CLAUDE_CODE_KEYCHAIN.service)


@pytest.mark.parametrize("elapsed,granted", [(0.99, True), (1.0, False), (5.0, False)])
def test_only_a_quick_foreground_security_read_can_arm_background_tool(tmp_path, monkeypatch, elapsed, granted):
    ledger = KeychainConsentLedger(tmp_path / "consent.json")
    # A slow foreground read must clear even an older security grant.
    ledger.record_success(CLAUDE_CODE_KEYCHAIN.service, 1000, security=True)
    ticks = iter((10.0, 10.0 + elapsed))
    monkeypatch.setattr("jrbar.credentials.time.monotonic", lambda: next(ticks))
    result = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN, allow_prompt=True, ledger=ledger, now=2000,
        security_runner=lambda *a, **kw: _completed(0, "synthetic"),
    )
    assert result.ok
    assert ledger.security_grant(CLAUDE_CODE_KEYCHAIN.service) is granted


@pytest.mark.parametrize("code,size", [(1, 0), (44, 0), (0, 256 * 1024 + 1)])
def test_foreground_security_failure_never_falls_through_to_another_prompt(tmp_path, code, size):
    result = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN, allow_prompt=True,
        ledger=KeychainConsentLedger(tmp_path / "consent.json"), now=1000,
        security_runner=lambda *a, **kw: _completed(code, "x" * size),
        runner=lambda _: pytest.fail("second dialog"),
    )
    assert result.outcome is CredentialOutcome.NOT_FOUND


def test_foreground_security_process_error_never_falls_through(tmp_path):
    def tool(*args, **kwargs):
        raise OSError("synthetic process error")

    result = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN, allow_prompt=True,
        ledger=KeychainConsentLedger(tmp_path / "consent.json"),
        security_runner=tool, runner=lambda _: pytest.fail("second dialog"),
    )
    assert result.outcome is CredentialOutcome.UNAVAILABLE


def test_codex_account_caption_uses_email_or_name_and_never_the_subject(tmp_path):
    import base64

    from jrbar.credentials import read_codex_tokens
    target = tmp_path / 'auth.json'
    for claims, expected in [({'email': 'sample@example.test', 'name': 'Sample Person'}, 'sample@example.test'),
                             ({'name': 'Sample Person'}, 'Sample Person'), ({'sub': 'opaque-account'}, None)]:
        body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')
        target.write_text(json.dumps({'tokens': {'access_token': 'synthetic', 'id_token': f'x.{body}.x', 'account_id': 'synthetic-account'}}))
        tokens = read_codex_tokens(target)
        assert tokens.account_label == expected
        assert tokens.account_id == 'synthetic-account'


def test_oversized_consent_timestamps_do_not_break_claude_credential_recovery(tmp_path):
    import subprocess

    from jrbar.credentials import (
        CLAUDE_CODE_KEYCHAIN,
        CredentialOutcome,
        KeychainConsentLedger,
        read_keychain_secret,
    )

    ledger_path = tmp_path / "keychain-consent.json"
    huge = 10**400
    ledger_path.write_text(
        json.dumps(
            {
                CLAUDE_CODE_KEYCHAIN.service: {
                    "granted_at": huge,
                    "security_granted_at": huge,
                    "retry_at": huge,
                }
            }
        ),
        encoding="utf-8",
    )
    ledger = KeychainConsentLedger(ledger_path)

    assert ledger.security_grant(CLAUDE_CODE_KEYCHAIN.service) is False
    assert ledger.standing_grant(CLAUDE_CODE_KEYCHAIN.service) is False
    assert ledger.retry_at(CLAUDE_CODE_KEYCHAIN.service, 1_000.0) is None

    def fake_security(*_args, **_kwargs):
        return subprocess.CompletedProcess(
            ["security"], 0, stdout='{"claudeAiOauth":{"accessToken":"synthetic-token"}}\n', stderr=""
        )

    result = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN,
        ledger=ledger,
        allow_prompt=True,
        now=1_000.0,
        security_runner=fake_security,
    )
    assert result.outcome is CredentialOutcome.OK
    assert ledger.security_grant(CLAUDE_CODE_KEYCHAIN.service) is True
