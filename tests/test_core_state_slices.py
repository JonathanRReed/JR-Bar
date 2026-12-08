from __future__ import annotations

import json
from types import SimpleNamespace

from jrbar.core_server import CoreServer, _Client, encode_frame
from jrbar.core_state_slices import StateSlices


def test_slices_compare_the_last_sent_state_and_keep_independent_generations():
    slices = StateSlices()
    base = {"generation": 1, "now": 100, "sessions": [], "asks": [], "usage": {"providers": []}}
    first = slices.delta(base)
    assert first["base_generation"] == 0
    assert first["slices"]["sessions"] == {"generation": 1, "value": []}
    changed = slices.delta({**base, "generation": 4, "now": 104, "asks": [{"id": "ask"}]})
    assert changed["base_generation"] == 1
    assert changed["slices"] == {"asks": {"generation": 2, "value": [{"id": "ask"}]}}
    cleared = slices.delta({**base, "generation": 6})
    assert cleared["base_generation"] == 4
    assert cleared["slices"] == {"asks": {"generation": 3, "value": []}}
    assert slices.generations["sessions"] == 1


def test_write_counters_leave_the_devices_slice_and_volatile_ages_do_not_churn():
    slices = StateSlices()
    def state(writes, age):
        return {"devices": [{"id": "fake", "write_health": {"writes": writes}}],
                "health": {"sources": {"claude": {"heard_age_seconds": age, "fresh": True}}}}
    first = slices.delta(state(1, 1))
    assert first["slices"]["devices"]["value"] == [{"id": "fake"}]
    assert slices.delta(state(2, 2))["slices"] == {}


def test_socket_fanout_sends_deltas_only_to_subscribers_and_preserves_full_clients():
    legacy, modern = [], []
    server = CoreServer(dispatch=lambda *_: {}, initial_documents=lambda: [])
    old = _Client(SimpleNamespace(sendall=lambda value: legacy.append(json.loads(value))), 1)
    new = _Client(SimpleNamespace(sendall=lambda value: modern.append(json.loads(value))), 2)
    old._held = new._held = None
    new.state_slices = True
    server._clients = [old, new]
    server._fan_out(encode_frame({"t": "state", "v": 1, "generation": 1, "sessions": [], "asks": []}))
    server._fan_out(encode_frame({"t": "state", "v": 1, "generation": 2, "sessions": [], "asks": [{"id": "ask"}]}))
    assert legacy[-1]["t"] == "state"
    assert legacy[-1]["sessions"] == []
    assert modern[-1]["t"] == "state_delta"
    assert modern[-1]["slices"] == {"asks": {"generation": 2, "value": [{"id": "ask"}]}}


def test_a_state_is_decoded_once_for_the_live_clients(monkeypatch):
    frames = [[], [], [], []]
    loads = json.loads
    decoded = []

    def count_decode(frame):
        decoded.append(frame)
        return loads(frame)

    monkeypatch.setattr(json, "loads", count_decode)
    server = CoreServer(dispatch=lambda *_: {}, initial_documents=lambda: [])
    clients = [
        _Client(SimpleNamespace(sendall=outbox.append), index)
        for index, outbox in enumerate(frames)
    ]
    server._clients = clients
    for client in clients:
        client.finish_priming()
    for client in clients[::2]:
        client.state_slices = True

    first = encode_frame({"t": "state", "v": 1, "generation": 1, "usage": {"value": float("nan")}})
    second = encode_frame({"t": "state", "v": 1, "generation": 2, "usage": {"value": 1}})
    server._fan_out(first)
    server._fan_out(second)
    assert decoded == [first, second]
    for index, outbox in enumerate(frames):
        initial, updated = map(loads, outbox)
        assert initial["usage"]["value"] is None
        if clients[index].state_slices:
            assert updated["base_generation"] == 1
            assert updated["slices"]["usage"]["value"] == {"value": 1}
        else:
            assert updated["usage"]["value"] == 1


def test_shared_baseline_replay_matches_unshared_wire_bytes(monkeypatch):
    from jrbar import core_server

    def clients(outboxes):
        result = []
        for index, outbox in enumerate(outboxes):
            client = _Client(SimpleNamespace(sendall=outbox.append), index)
            client.finish_priming()
            client.state_slices = index != 3
            result.append(client)
        return result

    expected = [[], [], [], []]
    direct = clients(expected)
    observed = [[], [], [], []]
    server = CoreServer(dispatch=lambda *_: {}, initial_documents=lambda: [])
    server._clients = clients(observed)
    computes, encodes = [], []
    advance = StateSlices.advance
    encode = core_server.encode_frame

    def count_delta(slices, current):
        computes.append(current["generation"])
        return advance(slices, current)

    def count_encode(document):
        encodes.append(document["generation"])
        return encode(document)

    monkeypatch.setattr(StateSlices, "advance", count_delta)
    monkeypatch.setattr(core_server, "encode_frame", count_encode)
    frames = [
        encode_frame({"t": "state", "v": 1, "generation": generation, "now": generation,
                      "sessions": [{"id": "synthetic", "mode": mode}],
                      "devices": [{"id": "fake", "write_health": {"writes": generation}}],
                      "usage": {"values": [10, 20], "age_seconds": generation}})
        for generation, mode in ((1, "working"), (2, "idle"), (3, "working"), (4, "working"))
    ]
    # One peer has a different history even after it shares generation 3.
    # Its per-slice versions should stay distinct until they actually match.
    direct[0].send(frames[1])
    server._clients[0].send(frames[1])
    computes.clear()
    encodes.clear()
    for frame in frames:
        for client in direct:
            assert client.send(frame)
    assert len(computes) == 14 and len(encodes) == 8
    computes.clear()
    encodes.clear()
    for frame in frames:
        server._fan_out(frame)
    assert observed == expected
    assert computes == [1, 2, 3, 3, 4, 4]
    assert encodes == [2, 3, 3, 4, 4]


def test_delayed_greeting_and_other_clients_never_supply_a_delta_baseline():
    frames = []
    client = _Client(SimpleNamespace(sendall=lambda value: frames.append(json.loads(value))), 1)
    client.state_slices = True
    # The greeting's snapshot overtook a pending coalesced state.
    client.send(encode_frame({"t": "state", "generation": 3, "asks": [{"id": "new"}]}))
    client.send(encode_frame({"t": "state", "generation": 2, "asks": []}))
    client.send(encode_frame({"t": "state", "generation": 4, "asks": []}))
    assert len(frames) == 2
    assert frames[0]["t"] == "state"
    assert frames[1]["base_generation"] == 3
    assert frames[1]["slices"]["asks"]["value"] == []


def test_roster_changes_send_only_changed_fields_and_explicit_order():
    slices = StateSlices()
    rows = [{"id": "a", "mode": "working", "provider": "claude"},
            {"id": "b", "mode": "working", "provider": "codex"}]
    slices.delta({"sessions": rows})
    update = slices.delta({"sessions": [{**rows[1], "mode": "idle"}, rows[0]]})
    assert update["slices"]["sessions"] == {
        "generation": 2, "changes": {"b": {"mode": "idle"}}, "removed": [], "order": ["b", "a"]}


def test_roster_delta_only_enumerates_fields_of_changed_rows():
    class CountedRow(dict):
        def keys(self):
            field_walks.append(self["id"])
            return super().keys()

    field_walks = []
    rows = [CountedRow(id=str(index), mode="working") for index in range(64)]
    slices = StateSlices()
    slices.delta({"sessions": rows})
    next_rows = [CountedRow(id=str(index), mode="working" if index else "idle") for index in range(64)]
    delta = slices.delta({"sessions": next_rows})

    assert delta["slices"]["sessions"]["changes"] == {"0": {"mode": "idle"}}
    assert set(field_walks) == {"0"}


def test_reordered_and_skipped_states_keep_the_last_transmitted_baseline():
    frames = []
    client = _Client(SimpleNamespace(sendall=lambda value: frames.append(json.loads(value))), 1)
    client.state_slices = True
    for generation in (1, 2, 4, 3, 7):
        client.send(encode_frame({"t": "state", "generation": generation,
                                 "health": {"left": generation, "right": generation}}))
    assert [frame["generation"] for frame in frames] == [1, 2, 4, 7]
    assert [frame["base_generation"] for frame in frames[1:]] == [1, 2, 4]
    # A receiver which missed gen 4 detects the gap in gen 7, even though
    # its per-slice generation is greater. A fresh connection gets a full state.
    assert frames[-1]["base_generation"] != frames[1]["generation"]
    fresh_frames = []
    fresh = _Client(SimpleNamespace(sendall=lambda value: fresh_frames.append(json.loads(value))), 2)
    fresh.state_slices = True
    fresh.send(encode_frame({"t": "state", "generation": 7, "health": {"left": 7, "right": 7}}))
    assert fresh_frames[0]["t"] == "state"
