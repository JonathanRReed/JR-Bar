from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from jrbar.provider_account_identity import (
    _identity_salt,
    _salt_path,
    claude_account_metadata,
)


@pytest.mark.parametrize("during_publication", [False, True])
def test_concurrent_salt_creators_reread_one_exclusive_winner(tmp_path, monkeypatch, during_publication) -> None:
    from jrbar import private_io
    from jrbar import provider_account_identity as identity

    linked = threading.Event()
    refused = threading.Event()
    barrier = threading.Barrier(2)
    published = threading.Barrier(2)
    outcomes = []
    publish = identity.atomic_private_write
    lock = threading.Lock()
    issued = 0

    def token_bytes(_count):
        nonlocal issued
        with lock:
            issued += 1
            value = issued
        # A bound, not a wait: a loaded machine can take seconds to start the
        # second thread, and the barrier releases the moment it arrives.
        barrier.wait(timeout=30.0)
        return bytes([value]) * 32

    real_link = private_io.os.link

    def hold_publication(*args, **kwargs):
        real_link(*args, **kwargs)
        if during_publication:
            linked.set()
            assert refused.wait(timeout=30.0)

    def publish_before_read(*args, **kwargs):
        candidate = args[1]
        if candidate == (bytes([2]) * 32).hex():
            assert linked.wait(timeout=30.0)
        try:
            result = publish(*args, **kwargs)
            linked.set()
            outcomes.append("created")
            return result
        except OSError as error:
            outcomes.append("exists" if isinstance(error, FileExistsError) else "linked")
            raise
        finally:
            if candidate == (bytes([2]) * 32).hex():
                refused.set()
            # Reads start after publication; peer-read refusals have their own test.
            published.wait(timeout=30.0)

    monkeypatch.setattr(private_io.os, "link", hold_publication)
    monkeypatch.setattr(identity, "atomic_private_write", publish_before_read)
    monkeypatch.setattr("jrbar.provider_account_identity.secrets.token_bytes", token_bytes)
    results = []
    threads = [threading.Thread(target=lambda: results.append(_identity_salt(tmp_path))) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30.0)

    assert not any(thread.is_alive() for thread in threads)
    assert sorted(outcomes) == ["created", "linked" if during_publication else "exists"]
    assert len(results) == 2
    assert results[0] == results[1]
    assert results[0] in {bytes([1]) * 32, bytes([2]) * 32}
    assert _identity_salt(tmp_path) == results[0]


def test_a_salt_a_peer_is_still_publishing_is_read_again_not_given_up_on(tmp_path, monkeypatch) -> None:
    # A creator that loses the race re-reads the winner's key. For an instant
    # the winner's scratch link still exists, the leaf's link count is 2 and
    # the private read refuses it; that is not a damaged key.
    from jrbar import provider_account_identity as identity

    winner = bytes([7]) * 32
    real_read = identity._read_identity_salt
    refusals = 2

    def read_while_publishing(path):
        nonlocal refusals
        if refusals:
            refusals -= 1
            return None
        return real_read(path)

    path = identity._salt_path(tmp_path)
    identity.atomic_private_write(path, winner.hex(), overwrite=False)
    monkeypatch.setattr(identity, "_read_identity_salt", read_while_publishing)
    original_lstat = Path.lstat
    calls = []

    def lstat(self, *args, **kwargs):
        # The first look says the key is missing, so this creator tries to
        # publish its own and loses to the file that is already there.
        if self == path and not calls:
            calls.append(self)
            raise FileNotFoundError(str(self))
        return original_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", lstat)
    assert identity._identity_salt(tmp_path) == winner


def test_existing_corrupt_salt_fails_closed_without_rotation(tmp_path, monkeypatch) -> None:
    path = _salt_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("not-a-private-salt", encoding="utf-8")
    monkeypatch.setattr(
        "jrbar.provider_account_identity.secrets.token_bytes",
        lambda _count: (_ for _ in ()).throw(AssertionError("must not rotate")),
    )
    (tmp_path / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"emailAddress": "private@example.invalid"}}),
        encoding="utf-8",
    )

    _plan, discriminator = claude_account_metadata(tmp_path)

    assert discriminator is None
    assert path.read_text(encoding="utf-8") == "not-a-private-salt"


def test_real_home_uses_xdg_state_but_injected_home_stays_isolated(tmp_path, monkeypatch) -> None:
    real_home = tmp_path / "home"
    xdg = tmp_path / "xdg"
    injected = tmp_path / "fixture-home"
    monkeypatch.setattr("pathlib.Path.home", lambda: real_home)
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))

    assert _salt_path(real_home) == xdg / "jrbar" / "provider-account-identity.key"
    assert _salt_path(injected) == injected / ".local/state/jrbar/provider-account-identity.key"
