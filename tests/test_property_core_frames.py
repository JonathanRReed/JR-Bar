"""Exercise the core reader over a private socketpair."""

import json
import random
import socket
from threading import Thread

import pytest

from jrbar.core_server import MAX_FRAME_BYTES, CommandError, CoreServer, _Client


def dispatch(name, args):
    if name == "echo":
        return {"args_keys": sorted(args)}
    if name == "nonfinite":
        return {"values": [float("nan"), float("inf")]}
    if name == "large":
        return {"value": "x" * (MAX_FRAME_BYTES + 1)}
    if name == "unencodable":
        return {"value": object()}
    if name == "error":
        raise RuntimeError("synthetic error")
    raise CommandError("unknown_command", name)


def frame(randomizer, index):
    identifier = f"c{index}"
    kind = randomizer.randrange(12)
    if kind < 5:
        message = {
            "t": "command", "id": identifier,
            "name": randomizer.choice(("echo", "nonfinite", "large", "unencodable", "error", "unknown", "subscribe")),
            "args": randomizer.choice(({}, {"number": 1}, {"state_slices": "bad"}, [], None)),
        }
        return json.dumps(message).encode(), (identifier,)
    if kind == 5:
        message = {"t": "command", "id": identifier, "name": "echo", "args": {"x": float("nan")}}
        return json.dumps(message).encode(), (identifier,)
    if kind == 6:
        return b"[" * 1500 + b"]" * 1500, (None,)
    if kind == 7:
        return b'{"t":"command","name":"echo","args":{"s":"\xff"}}', (None,)
    if kind == 8:
        return b'{"t":"command","id":' + b"9" * 5000 + b',"name":"echo"}', (None,)
    if kind == 9:
        return b'{"t":"command","id":{"nested":[1,2]},"name":5}', ("{'nested': [1, 2]}",)
    if kind == 10:
        return b'{"t":"event"}', ()
    return b"  ", ()


def exchange(tmp_path, randomizer, wire):
    server = CoreServer(
        dispatch=dispatch,
        initial_documents=tuple,
        socket_path=tmp_path / "never-bound.sock",
        clock=lambda: 200.0,
        slow_commands=(),
        scan_commands=(),
        action_commands=(),
        deck_commands=(),
    )
    server._running = True
    server_socket, client_socket = socket.socketpair()
    errors = []
    with server_socket, client_socket:
        server_socket.settimeout(15)
        client_socket.settimeout(15)

        def read_commands():
            try:
                server._read_commands(_Client(server_socket, 1))
            except Exception as error:
                errors.append(error)
            finally:
                server_socket.shutdown(socket.SHUT_WR)

        reader = Thread(target=read_commands, daemon=True)
        reader.start()
        received = bytearray()
        try:
            pos = 0
            while pos < len(wire):
                end = pos + randomizer.randint(1, 4096)
                client_socket.sendall(wire[pos:end])
                pos = end
            client_socket.shutdown(socket.SHUT_WR)
            while chunk := client_socket.recv(16384):
                received.extend(chunk)
        finally:
            reader.join(timeout=15)
            assert not reader.is_alive(), "core reader did not stop at EOF"

    assert not errors
    assert not received or received.endswith(b"\n")
    return [json.loads(line) for line in received.split(b"\n") if line]


@pytest.mark.full_suite
@pytest.mark.parametrize("seed", (1, 17, 43, 97))
def test_chunked_core_frames_reply_once_per_complete_command(tmp_path, seed):
    randomizer = random.Random(seed)
    for case in range(25):
        entries = [frame(randomizer, index) for index in range(randomizer.randint(4, 24))]
        wire = b"".join(line + b"\n" for line, _ in entries)
        wire += b'{"t":"command","id":"incomplete","name":"echo"}'
        try:
            replies = exchange(tmp_path, randomizer, wire)
            assert all(reply["t"] == "reply" for reply in replies)
            assert [reply["id"] for reply in replies] == [identifier for _, ids in entries for identifier in ids]
            json.dumps(replies, allow_nan=False)
        except Exception as error:
            pytest.fail(f"seed {seed}, case {case}: {error}\nframes: {[line[:120] for line, _ in entries]}")
