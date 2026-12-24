"""What one event costs the reducer once a day of finished sessions is retained."""

import copy
import pickle
import subprocess
import sys
from dataclasses import replace

from jrbar.collector import _operator_state_from_document, _state_to_document
from jrbar.operator_state import WorkLifecycle, empty_operator_state, reduce_operator_state
from tests.test_replay_ordering import NOW, batch, clock, seed


def with_parent(incoming, parent):
    fact = replace(incoming.work_facts[0], parent_key=parent)
    return replace(incoming, work_facts=(fact,))


def test_one_hook_does_not_hash_every_finished_session_again():
    finished = tuple(
        seed(batch(NOW - 7_200, f"finished:{index}", WorkLifecycle.COMPLETED)).works[0] for index in range(800)
    )
    state = replace(empty_operator_state(), works=finished)
    state = reduce_operator_state(state, batch(NOW, "live"), clock=clock()).state
    parts = []

    def count(frame, event, _arg):
        # A part of a key hashed again on behalf of the key.
        if event == "call" and frame.f_code.co_name == frame.f_back.f_code.co_name == "__hash__":
            parts.append(frame)

    incoming = batch(NOW + 1, "live")
    previous = sys.getprofile()
    sys.setprofile(count)
    try:
        after = reduce_operator_state(state, incoming, clock=clock(NOW + 1, 11)).state
    finally:
        sys.setprofile(previous)
    assert len(after.works) == 801
    assert len(parts) < 50


def test_a_changed_parent_that_closes_a_loop_is_still_cleared():
    state = empty_operator_state()
    keys = [batch(NOW, name).work_facts[0].key for name in ("one", "two", "three", "outside")]
    one, two, three, _ = keys
    for step, (name, parent) in enumerate((("one", None), ("two", one), ("three", two), ("outside", three))):
        state = reduce_operator_state(
            state, with_parent(batch(NOW + step, name), parent), clock=clock(NOW + step, 10 + step)).state
    assert [state.works_by_key[key].parent_key for key in keys] == [None, one, two, three]

    result = reduce_operator_state(state, with_parent(batch(NOW + 4, "one"), three), clock=clock(NOW + 4, 14))

    assert [result.state.works_by_key[key].parent_key for key in keys] == [None, None, None, three]
    assert any(item.identifier.value == "parent_cycle_removed" for item in result.diagnostics)


def test_a_restored_file_with_a_loop_starts_without_it():
    state = reduce_operator_state(empty_operator_state(), batch(NOW, "one"), clock=clock()).state
    state = reduce_operator_state(state, batch(NOW + 1, "two"), clock=clock(NOW + 1, 11)).state
    one, two = state.works
    looped = replace(state, works=(replace(one, parent_key=two.key), replace(two, parent_key=one.key)))
    restored, _ = _operator_state_from_document(_state_to_document(looped), restore_work_keys=())
    assert [work.parent_key for work in restored.works] == [None, None]


def test_a_remembered_hash_stays_in_its_own_process():
    key = batch(NOW, "one").work_facts[0].key
    assert hash(key) == key._hash == hash((key.source_key, key.work_id))
    for twin in (copy.copy(key), copy.deepcopy(key), pickle.loads(pickle.dumps(key)), replace(key)):
        assert twin == key and hash(twin) == hash(key) and repr(twin) == repr(key)
    source = key.source_key
    script = (
        "import pickle, sys\n"
        "from jrbar.capacity_types import SourceKey\n"
        "from jrbar.provider_facts import WorkIdentifier, WorkKey\n"
        "key = pickle.loads(bytes.fromhex(sys.argv[1]))\n"
        f"fresh = WorkKey(SourceKey({source.provider_id!r}, {source.adapter_id!r}, "
        f"{source.source_instance_id!r}, {source.capability_id!r}), WorkIdentifier({key.work_id.value!r}))\n"
        "assert key in {fresh}\n"
        "print(hash(key))\n"
    )
    hashes = {
        subprocess.run([sys.executable, "-c", script, pickle.dumps(key).hex()], check=True, capture_output=True,
                       text=True, timeout=60, env={"PYTHONPATH": ":".join(sys.path), "PYTHONHASHSEED": seed}).stdout
        for seed in ("1", "2")
    }
    assert len(hashes) == 2
