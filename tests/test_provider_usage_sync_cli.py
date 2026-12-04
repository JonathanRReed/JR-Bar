from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from jrbar import provider_usage_sync_cli
from jrbar.cli_control import ControlError
from jrbar.provider_instances import ProviderInstanceKey, ProviderInstanceProfile
from jrbar.provider_usage_platform import (
    ProviderSourceState,
    ProviderUsageSnapshot,
    UsageLane,
)
from jrbar.provider_usage_runtime import ProviderUsageState
from jrbar.provider_usage_settings import (
    default_provider_usage_settings,
    default_provider_usage_settings_path,
    save_provider_usage_settings,
)
from jrbar.provider_usage_sync_runtime import PeerSyncHealth, ProviderSyncRefresh
from jrbar.provider_usage_sync_service import ProviderSyncServiceState
from jrbar.provider_usage_sync_settings import load_provider_sync_settings
from jrbar.provider_usage_sync_transport import SftpFetchResult
from jrbar.settings import default_settings_path
from tests.test_provider_usage_sync_transport import peer


class Credentials:
    def __init__(self):
        self.values = {}

    def set(self, provider, account, secret):
        self.values[(provider, account)] = secret

    def get(self, provider, account):
        value = self.values.get((provider, account))
        return type(
            "Read",
            (),
            {"available": value is not None, "secret": value, "reason": None},
        )()


@pytest.mark.parametrize(("live", "saved", "sealed", "expected"), [
    (True, False, None, True),
    (False, True, None, False),
    (None, True, None, True),
    (None, False, True, True),
    (None, None, None, False),
])
def test_usage_sync_refresh_uses_post_quantum_ssh_setting(
    tmp_path, monkeypatch, live, saved, sealed, expected
):
    class Connection:
        def __init__(self, _path):
            pass

        def __enter__(self):
            if live is None:
                raise ControlError("fixture daemon is offline")
            return self

        def __exit__(self, *_exc):
            pass

        def document(self, kind):
            assert kind == "settings"
            return {"document": {"remote_peers": {"require_pq_kex": live}}}

    target = default_settings_path(tmp_path)
    target.parent.mkdir(parents=True, mode=0o700)
    if saved is not None:
        target.write_text(json.dumps({"remote_peers": {"require_pq_kex": saved}}))
        target.chmod(0o600)
    if sealed is not None:
        snapshot = target.with_name(target.name + ".sealed")
        snapshot.write_text(json.dumps({"values": {"remote_peers": {"require_pq_kex": sealed}}}))
        snapshot.chmod(0o600)

    configured = peer(tmp_path)

    def fetch(config, *, require_pq_kex):
        assert config == configured
        assert require_pq_kex is expected
        return SftpFetchResult(config.peer_id, False, None, "pq_kex_mismatch")

    class Service:
        def __init__(self, runtime):
            self.runtime = runtime

        def refresh_now(self, _state):
            result = self.runtime._fetcher(configured)
            health = (PeerSyncHealth(result.peer_id, result.reachable, result.reason, None),)
            refresh = ProviderSyncRefresh(True, None, (), None, health, 1000)
            return ProviderSyncServiceState(refresh, False, False, None)

        def close(self):
            pass

    monkeypatch.setattr(provider_usage_sync_cli, "CoreConnection", Connection)
    monkeypatch.setattr(provider_usage_sync_cli, "fetch_peer_packet", fetch)
    output = io.StringIO()
    assert provider_usage_sync_cli.main(
        ["refresh"], stdout=output, home=tmp_path,
        usage_state_loader=lambda: ProviderUsageState((), None, None, False),
        service_factory=Service,
    ) == 0
    assert "This Mac requires post-quantum SSH. The peer offers no compatible key exchange." in output.getvalue()


def test_set_device_categories_and_enable_round_trip__and_2_more(tmp_path: Path) -> None:
    # --- scenario: set_device_categories_and_enable_round_trip
    target = tmp_path / "sync.json"
    output = io.StringIO()
    assert provider_usage_sync_cli.main(
        ["set-device", "mac-mini"], stdout=output, home=tmp_path, settings_path=target
    ) == 0
    assert provider_usage_sync_cli.main(
        ["set-categories", "quota,token_usage,agent_activity"],
        stdout=output,
        home=tmp_path,
        settings_path=target,
    ) == 0
    assert provider_usage_sync_cli.main(
        ["enable"], stdout=output, home=tmp_path, settings_path=target
    ) == 0
    settings = load_provider_sync_settings(target).settings
    assert settings.device_id == "mac-mini"
    assert settings.enabled is True
    assert settings.categories == ("quota", "token_usage", "agent_activity")

    # --- scenario: add_peer_never_writes_shared_secret_into_settings
    target = tmp_path / "sync.json"
    known_hosts = tmp_path / "known_hosts"
    identity = tmp_path / "id_ed25519"
    known_hosts.write_text("fixture")
    identity.write_text("fixture")
    known_hosts.chmod(0o600)
    identity.chmod(0o600)
    output = io.StringIO()
    code = provider_usage_sync_cli.main(
        [
            "add-peer",
            "macbook",
            "--host",
            "user@macbook.tailnet.example",
            "--remote-path",
            "~/.local/state/sidepulse/provider-sync/mac-mini.packet",
            "--known-hosts",
            str(known_hosts),
            "--identity-file",
            str(identity),
            "--secret-account",
            "pairing-macbook",
        ],
        stdout=output,
        home=tmp_path,
        settings_path=target,
    )
    assert code == 0
    document = target.read_text()
    assert "pairing-macbook" in document
    assert "shared_secret" not in document
    assert "fixture-secret" not in document

    # --- scenario: export_pairing_stores_local_secret_and_import_configures_peer
    source_settings = tmp_path / "source-sync.json"
    target_settings = tmp_path / "target-sync.json"
    pairing = tmp_path / "pairing.json"
    credentials = Credentials()
    output = io.StringIO()
    provider_usage_sync_cli.main(
        ["set-device", "mac-mini"],
        stdout=output,
        home=tmp_path,
        settings_path=source_settings,
    )
    code = provider_usage_sync_cli.main(
        [
            "export-pairing",
            "macbook",
            "--output",
            str(pairing),
            "--secret-account",
            "pairing-macbook",
        ],
        stdout=output,
        home=tmp_path,
        settings_path=source_settings,
        credentials=credentials,
        random_bytes=lambda size: b"x" * size,
    )
    assert code == 0
    assert credentials.values[("sidepulse-sync", "pairing-macbook")]

    provider_usage_sync_cli.main(
        ["set-device", "macbook"],
        stdout=output,
        home=tmp_path,
        settings_path=target_settings,
    )
    known_hosts = tmp_path / "known_hosts"
    identity = tmp_path / "id_ed25519"
    known_hosts.write_text("fixture")
    identity.write_text("fixture")
    known_hosts.chmod(0o600)
    identity.chmod(0o600)
    code = provider_usage_sync_cli.main(
        [
            "import-pairing",
            "--input",
            str(pairing),
            "--host",
            "user@mac-mini.tailnet.example",
            "--remote-path",
            "~/.local/state/sidepulse/provider-sync/macbook.packet",
            "--known-hosts",
            str(known_hosts),
            "--identity-file",
            str(identity),
        ],
        stdout=output,
        home=tmp_path,
        settings_path=target_settings,
        credentials=credentials,
    )
    assert code == 0
    target = load_provider_sync_settings(target_settings).settings
    assert target.device_id == "macbook"
    assert target.peers[0].peer_id == "mac-mini"



def test_status_json_is_specific_about_disabled_and_peer_count__and_2_more(tmp_path: Path) -> None:
    # --- scenario: status_json_is_specific_about_disabled_and_peer_count
    output = io.StringIO()
    code = provider_usage_sync_cli.main(
        ["status", "--json"],
        stdout=output,
        home=tmp_path,
        settings_path=tmp_path / "sync.json",
    )
    document = json.loads(output.getvalue())
    assert code == 0
    assert document["enabled"] is False
    assert document["peer_count"] == 0
    assert document["categories"] == ["quota", "token_usage"]

    # --- scenario: refresh_uses_background_sync_service_result
    output = io.StringIO()
    usage_state = ProviderUsageState((), None, None, False)
    refresh = ProviderSyncRefresh(False, None, (), None, (), 1000)

    class Service:
        def refresh_now(self, state):
            assert state == usage_state
            return ProviderSyncServiceState(refresh, False, False, None)

        def close(self):
            pass

    code = provider_usage_sync_cli.main(
        ["refresh", "--json"],
        stdout=output,
        home=tmp_path,
        usage_state_loader=lambda: usage_state,
        service_factory=lambda **_kwargs: Service(),
    )
    assert code == 0
    document = json.loads(output.getvalue())
    assert document["enabled"] is False
    assert document["health"] == []

    # --- scenario: refresh_projects_home_specific_instance_sharing_policy
    output = io.StringIO()
    provider_usage_sync_cli.main(
        ["set-device", "mac-mini"],
        stdout=output,
        home=tmp_path,
    )
    provider_usage_sync_cli.main(["enable"], stdout=output, home=tmp_path)
    usage_settings = default_provider_usage_settings().with_profile(
        ProviderInstanceProfile(
            ProviderInstanceKey("claude", "default"),
            "Claude",
            remote_sharing_choice="status_only",
        )
    )
    save_provider_usage_settings(
        usage_settings,
        default_provider_usage_settings_path(tmp_path),
    )
    lane = UsageLane(
        provider_id="claude",
        lane_id="weekly",
        label="Weekly",
        remaining_percent=25,
        reset_at=3000,
        scope="all",
        model=None,
        feature=None,
        bindable=True,
        source_id="official",
    )
    snapshot = ProviderUsageSnapshot(
        provider_id="claude",
        account_label="account-fixture",
        observed_at=1000,
        state=ProviderSourceState.READY,
        reason_code=None,
        action_label=None,
        lanes=(lane,),
        input_tokens=100,
        cached_input_tokens=25,
        output_tokens=50,
        model_count=2,
        estimated_cost_usd=1.25,
        cache_savings_usd=0.25,
        credits_remaining=None,
        incident=None,
    )
    state = ProviderUsageState((snapshot,), 1000, 1100, False)
    captured = {}

    class Service:  # noqa: F811
        def __init__(self, runtime):
            self.runtime = runtime

        def refresh_now(self, current):
            refresh = self.runtime.refresh(current)
            captured["packet"] = refresh.local_packet
            return ProviderSyncServiceState(refresh, False, False, None)

        def close(self):
            pass

    code = provider_usage_sync_cli.main(
        ["refresh", "--json"],
        stdout=output,
        home=tmp_path,
        usage_state_loader=lambda: state,
        service_factory=lambda **kwargs: Service(**kwargs),
    )

    assert code == 0
    assert len(captured["packet"].quota_snapshots) == 1
    assert captured["packet"].machine_usage == ()

