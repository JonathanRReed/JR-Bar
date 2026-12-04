"""Local SSH capabilities shared by both peer SFTP transports."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from threading import Lock
from typing import Final

_HYBRID_KEX: Final = (
    "mlkem768x25519-sha256",
    "sntrup761x25519-sha512",
    "sntrup761x25519-sha512@openssh.com",
)
_KEX_QUERY_LOCK = Lock()
_cached_kex: tuple[Callable[..., object], str] | None = None


def supported_hybrid_kex(runner: Callable[..., object]) -> str:
    """Return the supported hybrid algorithms in preference order."""
    global _cached_kex
    # Serialize the first query when ledger and usage sync start together.
    with _KEX_QUERY_LOCK:
        if _cached_kex is None or _cached_kex[0] is not runner:
            _cached_kex = (runner, _query_hybrid_kex(runner))
        return _cached_kex[1]


def _query_hybrid_kex(runner: Callable[..., object]) -> str:
    try:
        result = runner(
            ("/usr/bin/ssh", "-Q", "kex"),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=0.25,
            check=False,
            text=True,
            env={},
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    stdout = getattr(result, "stdout", None)
    if getattr(result, "returncode", 1) != 0 or not isinstance(stdout, str):
        return ""
    supported = set(stdout.splitlines())
    return ",".join(algorithm for algorithm in _HYBRID_KEX if algorithm in supported)
