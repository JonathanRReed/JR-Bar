from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from jrbar.provider_usage_sync_settings import ProviderSyncPeer
from jrbar.provider_usage_sync_transport import (
    SftpFetchResult,
    build_sftp_fetch_command,
    fetch_peer_packet,
    publish_local_packet,
)


def peer(tmp_path: Path) -> ProviderSyncPeer:
    known_hosts = tmp_path / "known_hosts"
    identity = tmp_path / "id_ed25519"
    known_hosts.write_text("fixture-host-key")
    identity.write_text("fixture-private-key")
    known_hosts.chmod(0o600)
    identity.chmod(0o600)
    return ProviderSyncPeer(
        peer_id="macbook",
        host="person@macbook.tailnet.example",
        remote_path="~/.local/state/sidepulse/provider-sync/local.packet",
        known_hosts=str(known_hosts),
        identity_file=str(identity),
        secret_account="pairing-macbook",
    )


def test_sftp_command_is_batch_only_strict_and_never_uses_shell__and_2_more(tmp_path: Path) -> None:
    # --- scenario: sftp_command_is_batch_only_strict_and_never_uses_shell
    command = build_sftp_fetch_command(peer(tmp_path), Path("/tmp/output.packet"), Path("/tmp/batch"))
    assert command[:2] == ["/usr/bin/sftp", "-q"]
    assert "-b" in command
    assert "-oBatchMode=yes" in command
    assert "-oStrictHostKeyChecking=yes" in command
    assert any(value.startswith("-oUserKnownHostsFile=") for value in command)
    assert any(value.startswith("-oIdentityFile=") for value in command)
    assert command[-1] == "person@macbook.tailnet.example"
    assert all(";" not in value and "\n" not in value for value in command)

    # --- scenario: publish_local_packet_is_owner_private_and_atomic
    target = tmp_path / "state" / "local.packet"
    publish_local_packet(b"fixture-packet", target)
    assert target.read_bytes() == b"fixture-packet"
    assert target.stat().st_mode & 0o777 == 0o600

    # --- scenario: fetch_peer_packet_uses_bounded_temp_and_returns_bytes
    observed = {}

    def runner(command, *, timeout, check, text, **kwargs):
        if command[0] == "/usr/bin/ssh":
            return subprocess.CompletedProcess(command, 0, "")
        assert check is False
        assert kwargs["capture_output"] is True
        assert text is True
        assert timeout == 20.0
        batch_path = Path(command[command.index("-b") + 1])
        batch = batch_path.read_text()
        assert batch.startswith("get ")
        output_path = Path(batch.split('"')[-2])
        output_path.write_bytes(b"remote-packet")
        observed["command"] = command
        return type("Completed", (), {"returncode": 0, "stderr": "", "stdout": ""})()

    result = fetch_peer_packet(peer(tmp_path), runner=runner)
    assert result == SftpFetchResult("macbook", True, b"remote-packet", None)
    assert observed["command"][0] == "/usr/bin/sftp"



def test_usage_sync_prefers_supported_hybrid_key_exchange(tmp_path: Path) -> None:
    calls = []

    def runner(command, **kwargs):
        calls.append(tuple(command))
        if command[0] == "/usr/bin/ssh":
            assert tuple(command) == ("/usr/bin/ssh", "-Q", "kex")
            return subprocess.CompletedProcess(command, 0, "mlkem768x25519-sha256\nmlkem768nistp256-sha256\n")
        assert command[:2] == ["/usr/bin/sftp", "-q"]
        assert "-oKexAlgorithms=^mlkem768x25519-sha256" in command
        assert "-oControlPath=none" in command
        return subprocess.CompletedProcess(command, 255)

    assert fetch_peer_packet(peer(tmp_path), runner=runner).reason == "sftp_failed"
    assert [command[0] for command in calls] == ["/usr/bin/ssh", "/usr/bin/sftp"]


@pytest.mark.parametrize("has_hybrid", [False, True])
def test_required_post_quantum_ssh_for_usage_sync(tmp_path: Path, has_hybrid: bool) -> None:
    calls = []

    def runner(command, **kwargs):
        calls.append(command[0])
        if command[0] == "/usr/bin/ssh":
            assert command == ("/usr/bin/ssh", "-Q", "kex")
            supported = "curve25519-sha256\n"
            if has_hybrid:
                supported += "mlkem768nistp256-sha256\n"
            return subprocess.CompletedProcess(command, 0, supported)
        assert command[0] == "/usr/bin/sftp"
        assert "-q" not in command
        assert [arg for arg in command if arg.startswith("-oKexAlgorithms=")] == [
            "-oKexAlgorithms=mlkem768nistp256-sha256"
        ]
        assert "-oControlPath=none" in command
        return subprocess.CompletedProcess(command, 255, "", "no matching key exchange method found")

    result = fetch_peer_packet(peer(tmp_path), runner=runner, require_pq_kex=True)
    assert result == SftpFetchResult(
        "macbook", False, None, "pq_kex_mismatch" if has_hybrid else "pq_kex_unavailable"
    )
    assert calls == (["/usr/bin/ssh", "/usr/bin/sftp"] if has_hybrid else ["/usr/bin/ssh"])


def test_fetch_failure_is_bounded_and_does_not_return_stderr__and_1_more(tmp_path: Path) -> None:
    # --- scenario: fetch_failure_is_bounded_and_does_not_return_stderr
    def runner(*_args, **_kwargs):
        return type(
            "Completed",
            (),
            {
                "returncode": 255,
                "stderr": "sensitive remote detail",
                "stdout": "",
            },
        )()

    result = fetch_peer_packet(peer(tmp_path), runner=runner)
    assert result.reachable is False
    assert result.packet is None
    assert result.reason == "sftp_failed"
    assert "sensitive" not in repr(result)

    # --- scenario: fetch_rejects_unsafe_known_hosts_or_identity_permissions
    configured = peer(tmp_path)
    Path(configured.identity_file).chmod(0o644)
    result = fetch_peer_packet(configured, runner=lambda *_args, **_kwargs: None)
    assert result.reachable is False
    assert result.reason == "unsafe_identity_file"


def test_publish_refuses_symlink_parent_without_writing_packet(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        publish_local_packet(b"fixture-packet", linked / "packet")
    assert not (outside / "packet").exists()

