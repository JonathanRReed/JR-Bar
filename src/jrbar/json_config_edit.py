"""Edit a provider JSON document without serializing its unchanged members."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

_DECODER = json.JSONDecoder()
_SPACE = re.compile(r"[ \r\n\t]*")


def _space_end(text: str, offset: int) -> int:
    return _SPACE.match(text, offset).end()


def _dump(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ": "))
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


@dataclass(frozen=True, slots=True)
class _Member:
    key: str | None
    start: int
    value_start: int
    end: int
    value: Any


def _members(text: str, start: int, end: int, *, mapping: bool) -> list[_Member]:
    members = []
    offset = _space_end(text, start + 1)
    while offset < end - 1:
        at = offset
        key = None
        if mapping:
            key, key_end = _DECODER.raw_decode(text, offset)
            at = _space_end(text, _space_end(text, key_end) + 1)
        value, next_offset = _DECODER.raw_decode(text, at)
        members.append(_Member(key, offset, at, next_offset, value))
        offset = _space_end(text, next_offset)
        if text[offset] != ",":
            break
        offset = _space_end(text, offset + 1)
    return members


def _array_matches(original: list, updated: list) -> dict[int, int]:
    before = [json.dumps(value, sort_keys=True) for value in original]
    after = [json.dumps(value, sort_keys=True) for value in updated]
    return {
        new: old
        for action, old_start, old_end, new_start, new_end in SequenceMatcher(None, before, after).get_opcodes()
        if action in {"equal", "replace"}
        for old, new in zip(range(old_start, old_end), range(new_start, new_end))
    }


def _rewrite(text: str, start: int, end: int, original: Any, updated: Any) -> str:
    if type(original) is not type(updated):
        return _dump(updated)
    if original == updated:
        return text[start:end]
    mapping = isinstance(original, dict)
    if not mapping and not isinstance(original, list):
        return _dump(updated)
    members = _members(text, start, end, mapping=mapping)
    if mapping:
        matches = {member.key: index for index, member in enumerate(members)}
        values = updated.items()
    else:
        matches = _array_matches(original, updated)
        values = enumerate(updated)

    if members:
        output = [text[start:members[0].start]]
        suffix = text[members[-1].end:end]
    else:
        output = [text[start:start + 1]]
        suffix = text[start + 1:end]
    previous = None
    for index, (key, value) in enumerate(values):
        matched = matches.get(key)
        if index:
            if matched is not None and previous is not None and matched == previous + 1:
                output.append(text[members[previous].end:members[matched].start])
            elif matched and matched > 0:
                output.append(text[members[matched - 1].end:members[matched].start])
            else:
                output.append(",")
        if matched is None:
            if mapping:
                output.extend((_dump(key), ": "))
            output.append(_dump(value))
        else:
            member = members[matched]
            output.append(text[member.start:member.value_start])
            output.append(_rewrite(text, member.value_start, member.end, member.value, value))
        previous = matched
    output.append(suffix)
    return "".join(output)


def edit_json_config(text: str, updated: dict[str, Any]) -> str:
    """Keep the text around each unchanged value and its key."""
    start = _space_end(text, 0)
    original, end = _DECODER.raw_decode(text, start)
    edited = text[:start] + _rewrite(text, start, end, original, updated) + text[end:]
    if json.loads(edited) != updated:
        raise ValueError("Could not preserve the provider JSON while editing hooks.")
    return edited
