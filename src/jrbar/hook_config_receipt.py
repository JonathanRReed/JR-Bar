"""Undo a hook edit using the live file and a small set of format tokens."""

from __future__ import annotations

import hashlib
import re
from difflib import SequenceMatcher
from itertools import accumulate, groupby

# Values stay in the config. Only grammar tokens and the hook switches that
# the installer sets can be reconstructed without reading the live file.
_TOKENS = re.compile(rb"""("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[a-zA-Z0-9_]+|.)""", re.DOTALL)
_SYMBOLS = tuple(bytes([byte]) for byte in b" \t\r\n{}[],:=-~") + (b"false", b"true", b"null")
_CODES = {token: code for code, token in enumerate(_SYMBOLS)}
_MAX_CONFIG_BYTES = 1024 * 1024


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def edit_receipt(original: bytes, installed: bytes) -> dict | None:
    """Describe the inverse edit without retaining any authored text."""
    before = _TOKENS.findall(original)
    after = _TOKENS.findall(installed)
    offsets = list(accumulate(map(len, after), initial=0))
    edits = []
    for kind, start, end, old_start, old_end in SequenceMatcher(None, after, before).get_opcodes():
        if kind == "equal":
            continue
        old = before[old_start:old_end]
        if any(token not in _CODES for token in old):
            return None
        runs = [[code, sum(1 for _ in group)] for code, group in groupby(_CODES[token] for token in old)]
        edits.append([offsets[start], offsets[end], runs])
    if not edits:
        return None
    return {"version": 2, "installed_hash": digest(installed), "original_hash": digest(original), "edits": edits}


def undo_edit(installed: bytes, record: object) -> bytes | None:
    if not isinstance(record, dict) or record.get("version") != 2 or record.get("installed_hash") != digest(installed):
        return None
    output = bytearray()
    position = 0
    try:
        for start, end, runs in record["edits"]:
            if not (type(start) is int and type(end) is int and position <= start <= end <= len(installed)):
                return None
            output.extend(installed[position:start])
            for code, count in runs:
                if not (type(code) is int and type(count) is int and 0 <= code < len(_SYMBOLS) and count > 0):
                    return None
                symbol = _SYMBOLS[code]
                if len(output) + count * len(symbol) > _MAX_CONFIG_BYTES:
                    return None
                output.extend(symbol * count)
            position = end
        output.extend(installed[position:])
    except (KeyError, ValueError, TypeError):
        return None
    original = bytes(output)
    return original if len(original) <= _MAX_CONFIG_BYTES and digest(original) == record.get("original_hash") else None
