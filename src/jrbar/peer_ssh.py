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
# RFC 10042 also defines these ML-KEM hybrids. Keep the preference-only list as it was.
_STRICT_HYBRID_KEX: Final = (*_HYBRID_KEX, "mlkem768nistp256-sha256", "mlkem1024nistp384-sha384")
_KEX_QUERY_LOCK = Lock()
_cached_kex: tuple[Callable[..., object], frozenset[str]] | None = None

FAILURE_PQ_KEX_UNAVAILABLE: Final = "pq_kex_unavailable"
FAILURE_PQ_KEX_MISMATCH: Final = "pq_kex_mismatch"


def kex_option(hybrid_kex: str, *, required: bool) -> str:
    if required and not hybrid_kex:
        raise ValueError(FAILURE_PQ_KEX_UNAVAILABLE)
    prefix = "" if required else "^"
    return f"KexAlgorithms={prefix}{hybrid_kex}"


def is_kex_mismatch(stderr: object) -> bool:
    return isinstance(stderr, str) and "no matching key exchange method found" in stderr


def supported_kex(runner: Callable[..., object], *, timeout: float = 1.0) -> frozenset[str]:
    """Return the algorithms reported by the local client, asking it for at
    most ``timeout`` seconds."""
    global _cached_kex
    # Serialize the first query when ledger and usage sync start together.
    with _KEX_QUERY_LOCK:
        if _cached_kex is not None and _cached_kex[0] is runner:
            return _cached_kex[1]
        supported = _query_kex(runner, timeout)
        # A query that timed out or failed says nothing about the client:
        # ask again next time rather than read "no post-quantum" until restart.
        if supported:
            _cached_kex = (runner, supported)
        return supported


def hybrid_kex_list(supported: frozenset[str], *, required: bool) -> str:
    allowed = _STRICT_HYBRID_KEX if required else _HYBRID_KEX
    return ",".join(algorithm for algorithm in allowed if algorithm in supported)


def _query_kex(runner: Callable[..., object], timeout: float) -> frozenset[str]:
    try:
        result = runner(
            ("/usr/bin/ssh", "-Q", "kex"),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
            text=True,
            env={},
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return frozenset()
    stdout = getattr(result, "stdout", None)
    if getattr(result, "returncode", 1) != 0 or not isinstance(stdout, str):
        return frozenset()
    return frozenset(stdout.splitlines())
