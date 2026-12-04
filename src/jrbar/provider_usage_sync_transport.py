"""Strict SSH/SFTP transport for authenticated provider sync packets."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .peer_ssh import (
    FAILURE_PQ_KEX_MISMATCH,
    FAILURE_PQ_KEX_UNAVAILABLE,
    hybrid_kex_list,
    is_kex_mismatch,
    kex_option,
    supported_kex,
)
from .private_io import atomic_private_write
from .provider_usage_sync import MAX_SYNC_PACKET_BYTES
from .provider_usage_sync_settings import ProviderSyncPeer

SFTP_TIMEOUT_SECONDS = 20.0


@dataclass(frozen=True, slots=True)
class SftpFetchResult:
    peer_id: str
    reachable: bool
    packet: bytes | None
    reason: str | None

    def __repr__(self) -> str:
        held = f"<{len(self.packet)} bytes>" if self.packet is not None else "None"
        return (
            "SftpFetchResult("
            f"peer_id={self.peer_id!r}, reachable={self.reachable!r}, "
            f"packet={held}, reason={self.reason!r})"
        )


def _safe_owned_regular(path: Path, *, private: bool) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return bool(
        stat.S_ISREG(info.st_mode)
        and not stat.S_ISLNK(info.st_mode)
        and info.st_uid == os.getuid()
        and (not private or not info.st_mode & 0o077)
    )


def _batch_quote(value: str) -> str:
    if any(character in value for character in ('"', "\n", "\r", "\x00")):
        raise ValueError("unsafe SFTP path")
    return f'"{value}"'


def build_sftp_fetch_command(
    peer: ProviderSyncPeer,
    output_path: Path,
    batch_path: Path,
    *,
    hybrid_kex: str = "",
    require_pq_kex: bool = False,
) -> list[str]:
    if type(peer) is not ProviderSyncPeer:
        raise ValueError("invalid provider sync peer")
    output = str(Path(output_path).absolute())
    batch = str(Path(batch_path).absolute())
    _batch_quote(output)
    _batch_quote(batch)
    # A new SSH connection must negotiate its own key exchange.
    kex_options = []
    if hybrid_kex or require_pq_kex:
        kex_options.extend((f"-o{kex_option(hybrid_kex, required=require_pq_kex)}", "-oControlPath=none"))
    return [
        "/usr/bin/sftp",
        "-oLogLevel=ERROR" if require_pq_kex else "-q",
        "-b",
        batch,
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oConnectTimeout=10",
        "-oConnectionAttempts=1",
        f"-oUserKnownHostsFile={peer.known_hosts}",
        f"-oIdentityFile={peer.identity_file}",
        *kex_options,
        peer.host,
    ]


def publish_local_packet(packet: bytes, target: Path) -> Path:
    if not isinstance(packet, bytes) or not packet or len(packet) > MAX_SYNC_PACKET_BYTES:
        raise ValueError("invalid provider sync packet")
    target = Path(target).expanduser().absolute()
    return atomic_private_write(target, packet)


def fetch_peer_packet(
    peer: ProviderSyncPeer,
    *,
    runner: Callable[..., object] | None = None,
    require_pq_kex: bool = False,
) -> SftpFetchResult:
    if type(peer) is not ProviderSyncPeer:
        raise ValueError("invalid provider sync peer")
    known_hosts = Path(peer.known_hosts)
    identity = Path(peer.identity_file)
    if not _safe_owned_regular(known_hosts, private=False):
        return SftpFetchResult(peer.peer_id, False, None, "unsafe_known_hosts")
    if not _safe_owned_regular(identity, private=True):
        return SftpFetchResult(peer.peer_id, False, None, "unsafe_identity_file")
    run = subprocess.run if runner is None else runner
    hybrid_kex = hybrid_kex_list(supported_kex(run), required=require_pq_kex)
    if require_pq_kex and not hybrid_kex:
        return SftpFetchResult(peer.peer_id, False, None, FAILURE_PQ_KEX_UNAVAILABLE)
    with tempfile.TemporaryDirectory(prefix="jrbar-provider-sync-") as directory:
        root = Path(directory)
        output = root / "remote.packet"
        batch = root / "fetch.batch"
        try:
            batch.write_text(
                f"get {_batch_quote(peer.remote_path)} {_batch_quote(str(output))}\n",
                encoding="utf-8",
            )
            batch.chmod(0o600)
            command = build_sftp_fetch_command(
                peer, output, batch, hybrid_kex=hybrid_kex, require_pq_kex=require_pq_kex
            )
            completed = run(
                command,
                timeout=SFTP_TIMEOUT_SECONDS,
                check=False,
                capture_output=True,
                text=True,
                errors="replace",
            )
        except (OSError, subprocess.SubprocessError, ValueError):
            return SftpFetchResult(peer.peer_id, False, None, "sftp_unavailable")
        if getattr(completed, "returncode", 1) != 0:
            if require_pq_kex and is_kex_mismatch(getattr(completed, "stderr", None)):
                return SftpFetchResult(peer.peer_id, False, None, FAILURE_PQ_KEX_MISMATCH)
            return SftpFetchResult(peer.peer_id, False, None, "sftp_failed")
        try:
            info = output.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or stat.S_ISLNK(info.st_mode)
                or info.st_size <= 0
                or info.st_size > MAX_SYNC_PACKET_BYTES
            ):
                raise OSError("invalid fetched packet")
            descriptor = os.open(
                output,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            )
            try:
                packet = os.read(descriptor, MAX_SYNC_PACKET_BYTES + 1)
            finally:
                os.close(descriptor)
        except OSError:
            return SftpFetchResult(peer.peer_id, False, None, "invalid_remote_packet")
        if len(packet) > MAX_SYNC_PACKET_BYTES:
            return SftpFetchResult(peer.peer_id, False, None, "remote_packet_too_large")
        return SftpFetchResult(peer.peer_id, True, packet, None)


__all__ = [
    "SFTP_TIMEOUT_SECONDS",
    "SftpFetchResult",
    "build_sftp_fetch_command",
    "fetch_peer_packet",
    "publish_local_packet",
]
