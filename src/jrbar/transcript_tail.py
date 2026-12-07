"""Bounded JSONL tails that resume at the last observed byte."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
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
    identity: tuple[int, int] | None = None
    size: int = 0
    data: bytes = b""
    rows: dict[tuple[int, int], TranscriptRow] = field(default_factory=dict)
    mtime_ns: int | None = None
    stamp: tuple[int, int, int, int, int] | None = None
    stable: bool = True
    partial_capture: bool = False
    reused_prefix: bool = False
    header_data: bytes | None = None
    first_seen: Callable[[bytes], datetime] | None = None
    current_key: bytes | None = None

    def update(self, path: Path, *, verify: bool = False, header_bytes: int = 0) -> None:
        with path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            identity = (stat.st_dev, stat.st_ino)
            growth = stat.st_size - self.size
            self.header_data = handle.readline(header_bytes) if header_bytes else None
            append = (not verify and self.identity == identity and 0 < growth < self.maximum_bytes
                      and self.mtime_ns is not None and stat.st_mtime_ns > self.mtime_ns)
            # A growing in-place rewrite that passes these guards waits for periodic verification if still in the window.
            if append:
                guard = self.data[-256:]
                handle.seek(self.size - len(guard))
                append = handle.read(len(guard)) == guard
                if append:
                    added = handle.read(growth)
                    self.stable = len(added) == growth
                    data = self.data + added
            if not append:
                handle.seek(max(0, stat.st_size - self.maximum_bytes))
                expected = min(stat.st_size, self.maximum_bytes)
                data = handle.read(expected)
                self.stable = len(data) == expected
                self.rows.clear()
            after = os.fstat(handle.fileno())
            self.stamp = transcript_stamp(stat)
            self.partial_capture = transcript_stamp(after) != self.stamp
            if self.partial_capture:
                # Reads are bounded by the size captured at open. A growing
                # writer can leave that prefix readable for this pass.
                self.stable &= after.st_size > stat.st_size and after.st_mtime_ns >= stat.st_mtime_ns
            self.reused_prefix = append
            self.data = data[-self.maximum_bytes:]
            self.identity = identity
            self.size = stat.st_size
            self.mtime_ns = stat.st_mtime_ns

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

    def parsed(self, lines):
        if not isinstance(lines, _PositionedLines):
            # An unusual line separator prevents LF byte positions from
            # identifying the decoded lines. Parse those lines without memoizing.
            self.rows.clear()
            for line in lines:
                yield TranscriptRow(line)
            return
        retained = {}
        occurrences = Counter()
        raw = memoryview(self.data)
        start = self.size - len(self.data)
        for position, line in zip(lines.positions, lines, strict=True):
            item = self.rows.get(position)
            if item is None:
                item = TranscriptRow(line)
                if self.first_seen is not None:
                    offset, length = position
                    index = offset - start
                    item.key = hashlib.blake2b(raw[index:index + length], digest_size=16).digest()
            else:
                item.text = line
            if self.first_seen is not None:
                # Match equal rows in order, even when compaction moves them.
                self.current_key = item.key + occurrences[item.key].to_bytes(4, "big")
                occurrences[item.key] += 1
                stamp = self.first_seen(self.current_key)
                if item.first_seen is not None and item.first_seen != stamp:
                    item = TranscriptRow(line, key=item.key)
                item.first_seen = stamp
            retained[position] = item
            try:
                yield item
            finally:
                # The byte buffer already owns the line. Only the parser
                # needs its decoded text, while it has this row.
                item.text = None
                self.current_key = None
        self.rows = retained


def transcript_rows(lines, tail: TranscriptTail | None = None):
    if tail is not None:
        yield from tail.parsed(lines)
        return
    for line in lines:
        yield TranscriptRow(line)


def transcript_stamp(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns)


# UTF-8 encodings of the separators recognized by str.splitlines().
_LINE_BREAKS = re.compile(rb"\r\n|[\n\r\v\f\x1c-\x1e]|\xc2\x85|\xe2\x80[\xa8\xa9]")
