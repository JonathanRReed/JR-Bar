from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from jrbar.provider_usage_collectors import ProviderHttpError, collect_antigravity
from jrbar.provider_usage_parsers import parse_antigravity_usage
from jrbar.provider_usage_settings import default_provider_usage_settings

NOW = 1000.0
SIGN_IN = "Error: Please sign in to view account usage. Launch the CLI without arguments to sign in."
TOKEN_PATH = Path(".gemini/antigravity-cli/antigravity-oauth-token")
PROFILES = Path(".t3/userdata/providers/antigravity")


def quota_payload():
    return {
        "conversation_id": "",
        "status": "SUCCESS",
        "response": "Usage report",
        "usage": {"total_tokens": 0},
        "command": {"name": "usage", "data": {"groups": [
            {"name": "Gemini Models", "buckets": [
                {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.82,
                 "reset_time": "1970-01-01T01:00:00Z"},
                {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.75},
            ]},
            {"name": "Claude and GPT models", "buckets": [
                {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1.2},
                {"id": "3p-5h", "window": "5h", "remaining_fraction": -0.1},
            ]},
        ]}},
    }


def test_cli_payload_keeps_fractions_resets_and_source():
    snapshot = parse_antigravity_usage(quota_payload(), observed_at=NOW, source_id="agy-cli")
    assert [(lane.lane_id, lane.remaining_percent, lane.reset_at, lane.window_minutes) for lane in snapshot.lanes] == [
        ("gemini-weekly", 82, 3600, 10080),
        ("gemini-five-hour", 75, None, 300),
        ("claude-gpt-weekly", 100, None, 10080),
        ("claude-gpt-five-hour", 0, None, 300),
    ]
    assert {lane.source_id for lane in snapshot.lanes} == {"agy-cli"}


def test_cli_payload_keeps_separate_argon_and_unknown_pools():
    payload = quota_payload()
    payload["command"]["data"]["groups"] = [
        {"name": "Gemini 4 Argon", "buckets": [
            {"id": "argon-pool", "name": "Five Hour Limit Remaining", "remaining_fraction": 0.4},
            {"id": "argon-daily", "window": "daily", "remaining_fraction": 0.1},
        ]},
        {"name": "Image Models", "buckets": [{"name": "Images", "reset_time": "1970-01-01T01:00:00Z"}]},
    ]
    snapshot = parse_antigravity_usage(payload, observed_at=NOW, source_id="agy-cli")
    assert [(lane.lane_id, lane.bindable, lane.window_minutes) for lane in snapshot.lanes] == [
        ("gemini-argon-five-hour", True, 300), ("other-image-models-unknown-images", False, None),
    ]
    assert (snapshot.lanes[1].remaining_percent, snapshot.lanes[1].reset_at) == (None, 3600)


@pytest.mark.parametrize("data", [None, {"groups": "invalid"}, {"groups": []}, {"groups": [None]}])
def test_cli_payload_requires_quota_groups_with_a_reading(data):
    payload = quota_payload()
    payload["command"]["data"] = data
    with pytest.raises(ValueError, match="Antigravity"):
        parse_antigravity_usage(payload, observed_at=NOW)


@pytest.fixture
def agy(tmp_path, monkeypatch):
    binary = tmp_path / ".local/bin/agy"
    binary.parent.mkdir(parents=True)
    binary.touch(mode=0o700)
    monkeypatch.setenv("PATH", ".:/usr/bin:/bin")
    return binary


def collect(home, run, *, process_output=None, http=None, endpoint=None):
    preference = default_provider_usage_settings().preference("antigravity")
    if endpoint is not None:
        preference = preference.with_option("endpoint", endpoint)

    def inert_http(*args, **kwargs):
        pytest.fail("no loopback request expected")

    return collect_antigravity(
        preference, home=home, observed_at=NOW, cli_runner=run, http_json=http or inert_http,
        command_runner=lambda args, timeout: (process_output or {}).get(args[0], ""),
        process_identity_resolver=lambda pid: (pid, "synthetic signed server"),
    )


def test_cli_uses_default_home_with_launchd_path(tmp_path, agy, monkeypatch):
    monkeypatch.setenv("JRBAR_SYNTHETIC_SECRET", "private")

    def run(args, **kwargs):
        assert args == [str(agy), "usage", "--json"]
        assert kwargs["env"]["HOME"] == str(tmp_path)
        assert all(not key.startswith("JRBAR_") for key in kwargs["env"])
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert 0 < kwargs["timeout"] <= 12
        assert not kwargs.get("shell", False)
        return subprocess.CompletedProcess(args, 0, json.dumps(quota_payload()), "")

    snapshot = collect(tmp_path, run)
    assert snapshot.state.value == "ready"
    assert {lane.source_id for lane in snapshot.lanes} == {"agy-cli"}


def make_usage_home(home, name, mtime):
    usage_home = home / PROFILES / name / "usage-home"
    token = usage_home / TOKEN_PATH
    token.parent.mkdir(parents=True)
    token.touch()
    os.utime(token, (mtime, mtime))
    return usage_home


def test_cli_tries_newest_safe_t3_home_and_reuses_it_until_failure(tmp_path, agy):
    older = make_usage_home(tmp_path, "older", 100)
    recent = make_usage_home(tmp_path, "recent", 200)
    outside_token = tmp_path / "outside"
    outside_token.touch()
    os.utime(outside_token, (300, 300))
    unsafe = make_usage_home(tmp_path, "unsafe", 300) / TOKEN_PATH
    unsafe.unlink()
    unsafe.symlink_to(outside_token)
    successful_home = recent
    tried = []

    def run(args, **kwargs):
        home = Path(kwargs["env"]["HOME"])
        tried.append(home)
        if home == successful_home:
            return subprocess.CompletedProcess(args, 0, json.dumps(quota_payload()), "")
        return subprocess.CompletedProcess(args, 1, "", SIGN_IN)

    assert collect(tmp_path, run).state.value == "ready"
    assert tried == [tmp_path, recent]
    tried.clear()
    assert collect(tmp_path, run).state.value == "ready"
    assert tried == [recent]
    tried.clear()
    successful_home = older
    assert collect(tmp_path, run).state.value == "ready"
    assert tried == [recent, tmp_path, older]
    tried.clear()
    assert collect(tmp_path, run).state.value == "ready"
    assert tried == [older]
    tried.clear()
    os.utime(older / TOKEN_PATH, (400, 400))
    assert collect(tmp_path, run).state.value == "ready"
    assert tried == [tmp_path, older]


@pytest.mark.parametrize("code,out,err,state,reason", [
    (1, "", SIGN_IN, "needs_sign_in", "sign_in_required"),
    (0, "not JSON", "", "error", "invalid_provider_response"),
    (0, "{}", "", "error", "invalid_provider_response"),
    (1, "", "Error: service unavailable", "error", "invalid_provider_response"),
    (None, "", "", "error", "timeout"),
])
def test_cli_classifies_failures(tmp_path, agy, code, out, err, state, reason):
    def run(args, **kwargs):
        if code is None:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        return subprocess.CompletedProcess(args, code, out, err)

    snapshot = collect(tmp_path, run)
    assert (snapshot.state.value, snapshot.reason_code, snapshot.lanes) == (state, reason, ())
    assert snapshot.action_label == ("Sign in to Antigravity" if state == "needs_sign_in" else "Retry")


def test_cli_is_skipped_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr("jrbar.provider_usage_collectors.resolve_cli", lambda *args, **kwargs: None)
    snapshot = collect(tmp_path, lambda *args, **kwargs: pytest.fail("agy is missing"))
    assert (snapshot.state.value, snapshot.reason_code) == ("unavailable", "quota_service_not_running")


def test_cli_tries_at_most_three_t3_profiles_and_skips_an_escaping_usage_home(tmp_path, agy):
    homes = [make_usage_home(tmp_path, f"profile-{i}", i + 100) for i in range(5)]
    outside = tmp_path / "outside/usage-home"
    token = outside / TOKEN_PATH
    token.parent.mkdir(parents=True)
    token.touch()
    os.utime(token, (200, 200))
    link = tmp_path / PROFILES / "linked/usage-home"
    link.parent.mkdir()
    link.symlink_to(outside, target_is_directory=True)
    tried = []

    def run(args, **kwargs):
        tried.append(Path(kwargs["env"]["HOME"]))
        return subprocess.CompletedProcess(args, 1, "", SIGN_IN)

    assert collect(tmp_path, run).reason_code == "sign_in_required"
    assert tried == [tmp_path, homes[4], homes[3], homes[2]]


def test_cli_is_used_when_the_discovered_app_server_fails(tmp_path, agy):
    def failed(*args, **kwargs):
        raise ProviderHttpError(0, "network_error")

    snapshot = collect(
        tmp_path, lambda args, **kwargs: subprocess.CompletedProcess(args, 0, json.dumps(quota_payload()), ""),
        process_output={"ps": "123 /synthetic/language_server\n", "lsof": "127.0.0.1:3456 (LISTEN)"},
        http=failed,
    )
    assert snapshot.state.value == "ready"
    assert {lane.source_id for lane in snapshot.lanes} == {"agy-cli"}


def test_running_app_takes_priority_and_never_uses_gemini_sign_in(tmp_path, agy, monkeypatch):
    def no_gemini_access(*args):
        pytest.fail("Antigravity must not resolve Gemini credentials")

    monkeypatch.setattr("jrbar.provider_usage_collectors.gemini_auth_path", no_gemini_access)
    snapshot = collect(
        tmp_path, lambda *args, **kwargs: pytest.fail("the app returned quota"),
        process_output={"ps": "123 /synthetic/language_server\n", "lsof": "127.0.0.1:3456 (LISTEN)"},
        http=lambda *args, **kwargs: {"groups": [{"displayName": "Gemini Models", "buckets": [
            {"bucketId": "weekly", "remaining": {"remainingFraction": 0.5}},
        ]}]},
    )
    assert snapshot.state.value == "ready"
    assert [(lane.source_id, lane.remaining_percent) for lane in snapshot.lanes] == [("antigravity-app", 50)]


@pytest.mark.parametrize("endpoint", ["http://127.0.0.1:3456", "https://example.invalid:3456"])
def test_explicit_endpoint_failure_does_not_fall_back(tmp_path, agy, endpoint):
    def rejected(*args, **kwargs):
        assert endpoint.startswith("http://127.0.0.1:")
        raise ProviderHttpError(401, "unauthorized")

    snapshot = collect(tmp_path, lambda *args, **kwargs: pytest.fail("explicit endpoint"), http=rejected, endpoint=endpoint)
    assert snapshot.state.value != "ready"
