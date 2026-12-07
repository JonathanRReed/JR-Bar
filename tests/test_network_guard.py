"""The suite reaches no network: loopback and unix sockets only.

conftest.py refuses a connect to any address that is not loopback, and swaps
the provider status-page poller for one that starts no thread and fetches
nothing. A test that wants a feed answer injects a fake; it never depends on
what a vendor's status page says today.
"""

from __future__ import annotations

import socket

import pytest

# Reserved for documentation (RFC 5737, RFC 3849) and the reserved .invalid
# TLD: nothing answers there, and the sockets below never block, so a guard
# that stopped working could not hang the run.
_PUBLIC_V4 = ("192.0.2.1", 443)
_PUBLIC_V6 = ("2001:db8::1", 443, 0, 0)
_PUBLIC_NAME = ("status-feed-canary.invalid", 443)


def _refused_targets():
    yield socket.AF_INET, _PUBLIC_V4
    yield socket.AF_INET, _PUBLIC_NAME
    if socket.has_ipv6:
        yield socket.AF_INET6, _PUBLIC_V6


def test_a_connect_to_a_public_address_is_refused() -> None:
    for family, address in _refused_targets():
        for method in ("connect", "connect_ex"):
            with socket.socket(family, socket.SOCK_STREAM) as client:
                client.setblocking(False)
                with pytest.raises(AssertionError, match="reach the network"):
                    getattr(client, method)(address)


def test_create_connection_to_a_public_address_is_refused() -> None:
    with pytest.raises(AssertionError, match="reach the network"):
        socket.create_connection(_PUBLIC_V4, timeout=0.5)
