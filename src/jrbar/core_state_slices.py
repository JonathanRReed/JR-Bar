"""State slices compared against the last transmitted state, after coalescing."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

ENVELOPE = frozenset({"t", "v", "generation", "now"})


def object_changes(previous, current, path=(), *, root):
    from .core_runtime import _VOLATILE_DOC_PATHS, _path_is_volatile

    edits = []
    for key in previous.keys() - current.keys():
        edits.append({"path": [*path, key], "remove": True})
    for key, value in current.items():
        if _path_is_volatile((root, *path, key), _VOLATILE_DOC_PATHS["state"]):
            continue
        before = previous.get(key)
        if key in previous and type(before) is type(value) and before == value:
            continue
        location = (*path, key)
        if isinstance(before, dict) and isinstance(value, dict):
            edits.extend(object_changes(before, value, location, root=root))
        else:
            edits.append({"path": list(location), "value": value})
    return edits


def session_changes(previous, current):
    if not isinstance(previous, list) or not isinstance(current, list):
        return None
    if any(not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in [*previous, *current]):
        return None
    old = {row["id"]: row for row in previous}
    new = {row["id"]: row for row in current}
    if len(old) != len(previous) or len(new) != len(current):
        return None
    changes = {}
    for identity, row in new.items():
        if identity not in old:
            changes[identity] = row
            continue
        before = old[identity]
        if row == before:
            continue
        fields = {key: row.get(key) for key in row.keys() | before.keys()
                  if key not in row or key not in before or row[key] != before[key]}
        if fields:
            changes[identity] = fields
    return {"changes": changes, "removed": sorted(old.keys() - new.keys()),
            "order": [row["id"] for row in current]}


def without_write_health(state: dict) -> dict:
    if not isinstance(state.get("devices", []), list) or any(not isinstance(row, dict) for row in state.get("devices", [])):
        return state
    return {**state, "devices": [
        {key: value for key, value in device.items() if key != "write_health"}
        for device in state.get("devices", [])
    ]}


class StateSlices:
    def __init__(self):
        self.previous: dict[str, Any] | None = None
        self.generations: dict[str, int] = {}

    def delta(self, state: dict) -> dict:
        return self.advance(without_write_health(state))

    def advance(self, current: dict) -> dict:
        from .core_runtime import doc_significant_equal

        previous = self.previous or {}
        slices = {}
        for key in (current.keys() | previous.keys()) - ENVELOPE:
            value = current.get(key)
            if key in previous and key in current and doc_significant_equal("state", {key: previous[key]}, {key: value}):
                continue
            generation = self.generations.get(key, 0) + 1
            self.generations[key] = generation
            changes = session_changes(previous.get(key), value) if key == "sessions" else None
            if changes is not None:
                payload = changes
            elif isinstance(previous.get(key), dict) and isinstance(value, dict):
                patch = {"patch": object_changes(previous[key], value, root=key)}
                complete = {"value": value}
                payload = patch if len(json.dumps(patch)) < len(json.dumps(complete)) else complete
            else:
                payload = {"value": value}
            slices[key] = {"generation": generation, **payload}
        self.previous = current
        return {"t": "state_delta", "v": 1, "generation": current.get("generation", 0),
                "base_generation": previous.get("generation", 0),
                "now": current.get("now"), "slices": slices}


@dataclass(slots=True)
class _Transition:
    previous: dict | None  # Keep the identity used in the cache key alive.
    generations: dict[str, int]
    delta: dict
    encoded: bytes | None = None


class StatePublication:
    """One normalized state and one transition per distinct live baseline."""

    def __init__(self, state: dict) -> None:
        self.state = without_write_health(state)
        self._transitions = {}

    def advance(self, slices: StateSlices, *, encode: bool) -> bytes | None:
        previous = slices.previous
        key = id(previous), frozenset(slices.generations.items())
        transition = self._transitions.get(key)
        if transition is None:
            delta = slices.advance(self.state)
            transition = _Transition(previous, slices.generations.copy(), delta)
            self._transitions[key] = transition
        else:
            slices.previous = self.state
            slices.generations = transition.generations.copy()
        if not encode:
            return None
        if transition.encoded is None:
            from .core_server import encode_frame

            transition.encoded = encode_frame(transition.delta)
        return transition.encoded
