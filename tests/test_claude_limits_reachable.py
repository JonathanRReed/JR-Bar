"""Reading Claude's plan limits: the request works, a background read never opens
the Keychain, the setting starts off and survives a save, and Claude has exactly
one quota source.
"""

from __future__ import annotations


import io
import json

import pytest

from jrbar import claude_quota
from jrbar.settings import AgentMonitorSettings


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


def test_the_toggle_is_real_but_still_starts_off__and_1_more() -> None:
    # --- scenario: the_toggle_is_real_but_still_starts_off
    assert AgentMonitorSettings().claude_plan_limits_enabled is False
    enabled = AgentMonitorSettings().with_claude_plan_limits_enabled(True)
    assert enabled.claude_plan_limits_enabled is True
    assert enabled.with_claude_plan_limits_enabled(False).claude_plan_limits_enabled is False
    # An opt-in that does not survive a save is not an opt-in.
    assert enabled.to_dict()["claude_plan_limits_enabled"] is True

    # --- scenario: claude_declares_exactly_one_negotiated_capacity_source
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
