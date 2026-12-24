"""Reading Claude's plan limits: the request works, a background read never opens
the Keychain, one switch decides, and Claude has exactly one quota source.
"""

from __future__ import annotations


import io
import json
from types import SimpleNamespace

import pytest

from jrbar import claude_quota
from jrbar.settings import load_settings


class _Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_the_fetch_is_no_longer_a_stub__and_1_more() -> None:
    # --- scenario: the_fetch_is_no_longer_a_stub
    payload = {
        "five_hour": {"utilization": 10.0},
        "seven_day": {"utilization": 20.0},
        "seven_day_opus": {"utilization": 88.0},
    }
    windows = claude_quota.fetch_windows(
        access_token="tok",
        requester=lambda url, *, method, headers, body=None, timeout: (
            200,
            json.dumps(payload).encode(),
        ),
    )
    assert [window["label"] for window in windows] == ["5-hour", "weekly", "Opus only"]

    # --- scenario: the_credential_path_is_hardened
    """Reading a credential must never happen on a background timer."""
    from jrbar.credentials import CLAUDE_CODE_KEYCHAIN, read_keychain_secret

    result = read_keychain_secret(
        CLAUDE_CODE_KEYCHAIN,
        allow_prompt=False,
        runner=lambda item: pytest.fail("background read reached the Keychain"),
    )
    assert result.secret is None


@pytest.mark.parametrize("old_switch", [False, True])
@pytest.mark.parametrize("read_usage", [False, True])
def test_only_the_claude_read_usage_switch_decides(tmp_path, monkeypatch, old_switch: bool, read_usage: bool) -> None:
    """`claude_plan_limits_enabled` was a second switch that nothing read. Left over
    in a settings file, on or off, it neither starts a request nor stops one."""
    from jrbar.provider_usage_consent import consent_gated_collectors
    from jrbar.provider_usage_settings import default_provider_usage_settings

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "claude_plan_limits_enabled": old_switch,
        "claude_plan_limits_consent_version": int(old_switch),
    }))
    assert not [key for key in load_settings(path).to_dict() if key.startswith("claude_plan_limits")]

    asked: list[str] = []

    def fetch(*, access_token: str) -> list[dict]:
        asked.append(access_token)
        return [{"label": "5-hour", "utilization": 10.0, "resets_at": 1_800_010_000.0}]

    monkeypatch.setattr(claude_quota, "fetch_windows", fetch)
    credentials = SimpleNamespace(
        get=lambda _provider, account: SimpleNamespace(
            available=account == "oauth-token", secret="synthetic-token" if account == "oauth-token" else None
        )
    )
    document = default_provider_usage_settings()
    if read_usage:
        document = document.with_usage_consent("claude", True, source="settings")
    consent_gated_collectors()["claude"](document.preference("claude"), tmp_path, 1_800_000_000.0, credentials)

    assert bool(asked) is read_usage


def test_claude_declares_exactly_one_negotiated_capacity_source() -> None:
    """Two eligible sources for one provider is a scheduling bug."""
    from jrbar.providers import negotiated_provider_sources

    capacity_rows = tuple(
        row
        for row in negotiated_provider_sources()
        if row.source_key.capability_id == "remote_quota_windows"
        and row.observation_invocation_allowed
    )
    assert tuple(row.source_key.provider_id for row in capacity_rows) == (
        "codex",
        "claude",
    )
    claude_row = capacity_rows[1]
    # `oauth`, not `local`: sharing an instance id with claude/transcripts
    # would make an OAuth 401 back off local transcript reads too.
    assert claude_row.source_key.adapter_id == "quota"
    assert claude_row.source_key.source_instance_id == "oauth"
