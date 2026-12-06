"""Bounded JSONL tails that resume at the last observed byte."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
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

    def update(self, path: Path) -> None:
        with path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            identity = (stat.st_dev, stat.st_ino)
            growth = stat.st_size - self.size
            append = self.identity == identity and 0 < growth < self.maximum_bytes
            if append:
                # A rewrite can preserve the old suffix and grow. Verify
                # every byte whose parse would be reused.
                handle.seek(self.size - len(self.data))
                requested = len(self.data) + growth
                data = handle.read(requested)
                append = len(data) == requested and data.startswith(self.data)
            if not append:
                handle.seek(max(0, stat.st_size - self.maximum_bytes))
                data = handle.read(self.maximum_bytes)
                self.rows.clear()
            self.data = data[-self.maximum_bytes:]
            self.identity = identity
            self.size = stat.st_size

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
        lines = data.decode("utf-8", errors="replace").splitlines()
        positions = []
        terminated = data.endswith(b"\n")
        if len(lines) == data.count(b"\n") + int(bool(data) and not terminated):
            start_offset = self.size - len(data)
            end = len(data) - int(terminated)
            for _ in range(min(max_lines, len(lines))):
                start = data.rfind(b"\n", 0, end) + 1
                positions.append((start_offset + start, end - start))
                end = start - 1
            positions.reverse()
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
        for key, line in zip(lines.positions, lines, strict=True):
            item = self.rows.get(key)
            if item is None:
                item = TranscriptRow(line)
            else:
                item.text = line
            retained[key] = item
            try:
                yield item
            finally:
                # The byte buffer already owns the line. Only the parser
                # needs its decoded text, while it has this row.
                item.text = None
        self.rows = retained


def transcript_rows(lines, tail: TranscriptTail | None = None):
    if tail is not None:
        yield from tail.parsed(lines)
        return
    for line in lines:
        yield TranscriptRow(line)
