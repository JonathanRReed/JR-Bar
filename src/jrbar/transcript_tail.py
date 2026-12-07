"""Bounded JSONL tails that resume at the last observed byte."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any


@dataclass
class TranscriptRow:
    text: str | None
    decoded: Any = None
    loaded: bool = False
    context: object = None
    result: Any = None
    retained_bytes: int | None = None
    first_seen: datetime | None = None
    key: bytes | None = None

    @property
    def value(self):
        if not self.loaded:
            try:
                self.decoded = json.loads(self.text) if self.text is not None else None
            except ValueError:
                self.decoded = None
            self.loaded = True
            self.retained_bytes = None
        return self.decoded

    def memo(self, context, build):
        if self.context != context:
            self.result = build(self.value)
            self.context = context
            # The raw line can rebuild a row when its incoming context changes.
            # Do not retain a second parsed copy of the event's message bodies.
            self.decoded = None
            self.loaded = False
            self.retained_bytes = None
        return self.result


class _PositionedLines(list[str]):
    def __init__(self, lines: list[str], positions: list[tuple[int, int]]) -> None:
        super().__init__(lines)
        self.positions = positions


@dataclass
class TranscriptTail:
    maximum_bytes: int
    size: int = 0
    data: bytes = b""
    rows: dict[tuple[int, ...], TranscriptRow] = field(default_factory=dict)
    stamp: tuple[int, int, int, int, int] | None = None
    stable: bool = True
    partial_capture: bool = False
    reused_prefix: bool = False
    header_data: bytes | None = None
    replay_rows: dict[tuple[int, ...], bytes] | None = None
    first_seen: Callable[[bytes, bytes | None], tuple[bytes, datetime]] | None = None
    current_key: bytes | None = None
    header_digest: bytes | None = None

    def update(
        self, path: Path, *, previous_stamp=None, previous_window=None, header_bytes: int = 0,
    ) -> None:
        previous_stamp = previous_stamp or self.stamp
        previous_window = previous_window or self.window()
        with path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            self.stamp = transcript_stamp(stat)
            size = stat.st_size
            previous_size = previous_stamp[3] if previous_stamp is not None else 0
            length, digest, header_digest = previous_window
            bound = max(0, size - self.maximum_bytes)
            growing = (previous_stamp is not None and self.stamp[:2] == previous_stamp[:2]
                       and 0 < size - previous_size < self.maximum_bytes and length > 0)
            start = previous_size - length if growing else bound
            handle.seek(start)
            data = handle.read(size - start)
            self.stable = len(data) == size - start
            if header_bytes:
                head = data[:header_bytes] if not start else b""
                if start:
                    handle.seek(0)
                    head = handle.readline(min(start, header_bytes))
                    if len(head) == start and not head.endswith(b"\n"):
                        head += data[:header_bytes - start]
                self.header_data = head.split(b"\n", 1)[0]
                self.header_digest = _digest(self.header_data)
            else:
                self.header_data = self.header_digest = None

            append = (growing and _digest(memoryview(data)[:length]) == digest
                      and self.header_digest == header_digest)
            if not append and start > bound:
                # Extend this same window if a rewrite removed line breaks.
                handle.seek(bound)
                prefix = handle.read(start - bound)
                self.stable &= len(prefix) == start - bound
                data = prefix + data
            if not append and self.stamp != previous_stamp:
                self.rows.clear()
            after = os.fstat(handle.fileno())
            self.partial_capture = transcript_stamp(after) != self.stamp
            if self.partial_capture:
                # A growing writer can leave the captured prefix readable.
                self.stable &= after.st_size > size and after.st_mtime_ns >= stat.st_mtime_ns
            self.reused_prefix = append or self.stamp == previous_stamp
            self.data = data[-self.maximum_bytes:]
            self.size = size

    def window(self) -> tuple[int, bytes, bytes | None]:
        return len(self.data), _digest(self.data), self.header_digest

    def lines(self, max_lines: int, *, legacy: bool = False) -> list[str]:
        # Match both existing readers' chunk boundaries and byte caps exactly.
        chunk = 64 * 1024 if legacy else 8192
        limit = self.maximum_bytes if legacy else self.maximum_bytes - 1
        position = self.size
        count = 0
        used = 0
        while position > 0 and count <= max_lines and used < limit:
            step = min(chunk, position, limit - used)
            position -= step
            end = len(self.data) - used
            count += self.data[end - step:end].count(b"\n")
            used += step
            if legacy and used > 256 * 1024 * 8:
                break
        data = self.data[-used:] if used else b""
        if not legacy and position > 0:
            preceding = len(self.data) - used - 1
            if preceding < 0 or self.data[preceding:preceding + 1] != b"\n":
                boundary = data.find(b"\n")
                data = data[boundary + 1:] if boundary >= 0 else b""
        if self.first_seen is not None and self.partial_capture and not data.endswith(b"\n"):
            end = data.rfind(b"\n") + 1
            dropped = len(data) - end
            data = data[:end]
        else:
            dropped = 0
        lines = data.decode("utf-8", errors="replace").splitlines()
        positions = []
        terminated = data.endswith(b"\n")
        if len(lines) == data.count(b"\n") + int(bool(data) and not terminated):
            start_offset = self.size - len(data) - dropped
            end = len(data) - int(terminated)
            for _ in range(min(max_lines, len(lines))):
                start = data.rfind(b"\n", 0, end) + 1
                positions.append((start_offset + start, end - start))
                end = start - 1
            positions.reverse()
        elif self.first_seen is not None:
            offset = self.size - len(data) - dropped
            start = 0
            for separator in _LINE_BREAKS.finditer(data):
                positions.append((offset + start, separator.start() - start))
                start = separator.end()
            if start < len(data):
                positions.append((offset + start, len(data) - start))
            positions = positions[-max_lines:]
            if len(positions) != min(len(lines), max_lines):
                positions = []
        if legacy and position > 0 and lines:
            lines = lines[1:]
        lines = lines[-max_lines:]
        # The legacy reader can discard the only line, or one of the last
        # max_lines lines if the retained byte window is short.
        if positions:
            positions = positions[-len(lines):] if lines else []
        if legacy:
            if positions:
                positions = [key for key, line in zip(positions, lines, strict=True) if len(line) <= 256 * 1024]
            lines = [line for line in lines if len(line) <= 256 * 1024]
        # Keep one extra chunk for the next backward reader's alignment and
        # boundary byte. A long session must not fill the cache with old text.
        self.data = self.data[-min(self.maximum_bytes, used + chunk + 1):]
        return _PositionedLines(lines, positions) if positions else lines

    def parsed(self, lines, identify=None, expand=None):
        positions = lines.positions if isinstance(lines, _PositionedLines) else ()
        if self.first_seen is None:
            retained = {}
            for index, line in enumerate(lines):
                position = positions[index] if positions else None
                item = self.rows.get(position) or TranscriptRow(line)
                item.text = line
                if position is not None:
                    retained[position] = item
                try:
                    yield item
                finally:
                    item.text = None
            self.rows = retained
            return

        if not positions:
            positions = [(-index - 1, 0) for index in range(len(lines))]
        retained = {}
        for position, line in zip(positions, lines, strict=True):
            item = self.rows.get(position) or TranscriptRow(line)
            item.text = line
            if expand is None:
                retained[position] = item
            else:
                values = expand(item.value)
                if values:
                    for index, value in enumerate(values):
                        retained[(*position, index)] = TranscriptRow(line, decoded=value, loaded=True)
                else:
                    retained[position] = TranscriptRow(line, loaded=True)
        positions = tuple(retained)
        for item in retained.values():
            if item.key is None:
                row_id = identify(item.value) if identify else None
                if row_id:
                    content = "\0" + row_id
                elif expand is not None and item.decoded is not None:
                    content = json.dumps(item.decoded, sort_keys=True)
                else:
                    content = item.text
                item.key = _digest(content.encode("utf-8", "surrogatepass"))

        previous = self.replay_rows or {}
        if self.reused_prefix:
            matched = {position: key for position, key in previous.items()
                       if position in retained and retained[position].key == key[:16]}
        else:
            # A rewrite can move surviving lines. Match them in order before
            # assigning keys to new copies of the same line.
            old_keys = tuple(previous.values())
            matcher = SequenceMatcher(None, [key[:16] for key in old_keys],
                                      [item.key for item in retained.values()], autojunk=False)
            matched = {positions[new + index]: old_keys[old + index]
                       for old, new, size in matcher.get_matching_blocks() for index in range(size)}

        self.replay_rows = {}
        for position, item in retained.items():
            key, stamp = self.first_seen(item.key, matched.get(position))
            self.replay_rows[position] = key
            if item.first_seen is not None and item.first_seen != stamp:
                item.context = None
            item.first_seen = stamp
            self.current_key = key
            try:
                yield item
            finally:
                item.text = None
                self.current_key = None
        self.rows = retained


def transcript_rows(lines, tail: TranscriptTail | None = None, identify=None, expand=None):
    if tail is not None:
        yield from tail.parsed(lines, identify, expand)
        return
    for line in lines:
        yield TranscriptRow(line)


def _digest(data: bytes | memoryview) -> bytes:
    return hashlib.blake2b(data, digest_size=16).digest()


def transcript_stamp(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns)


# UTF-8 encodings of the separators recognized by str.splitlines().
_LINE_BREAKS = re.compile(rb"\r\n|[\n\r\v\f\x1c-\x1e]|\xc2\x85|\xe2\x80[\xa8\xa9]")
