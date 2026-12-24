"""Bounded JSONL tails that resume at the last observed byte."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from itertools import islice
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
    starts_turn: bool = False
    has_id: bool = False
    # The replay key of this row's event, once an append has asked for it.
    token: bytes | None = None

    @property
    def value(self):
        if not self.loaded:
            try:
                self.decoded = json.loads(self.text) if self.text is not None else None
            except (ValueError, RecursionError):
                self.decoded = None
            self.loaded = True
            self.retained_bytes = None
        return self.decoded

    def identify(self, identify, *, expanded: bool = False) -> None:
        row = self.value
        row_id, self.starts_turn = identify(row) if identify and isinstance(row, dict) else (None, False)
        self.has_id = bool(row_id)
        content = self.text or ""
        if row_id:
            content = "\0" + row_id
        elif expanded and self.decoded is not None:
            with contextlib.suppress(RecursionError):
                content = json.dumps(self.decoded, sort_keys=True)
        self.key = hashlib.blake2b(content.encode("utf-8", "surrogatepass"), digest_size=16).digest()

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
    replay_rows: dict[tuple[int, ...], tuple[bytes, bool]] | None = None
    first_seen: Callable[[bytes, bytes | None], tuple[bytes, datetime]] | None = None
    current_row: tuple[bytes, bool] | None = None
    header_digest: bytes | None = None
    released_window: tuple[int, bytes, bytes | None] | None = None
    # The whole lines added since ``rows`` were read, or None when only a
    # read of the full window can tell what the rows are now.
    appended: bytes | None = None
    # A hash of ``data`` as it was read, while nothing has trimmed it.
    hashed: tuple[int, Any] | None = None

    def update(
        self, path: Path, *, previous_stamp=None, previous_window=None, header_bytes: int = 0,
    ) -> None:
        rows_are_current = previous_stamp is None or previous_stamp == self.stamp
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

            append = False
            self.hashed = self.appended = None
            if growing and self.header_digest == header_digest:
                hasher = hashlib.sha256(memoryview(data)[:length])
                append = hasher.digest() == digest
            if append:
                hasher.update(memoryview(data)[length:])
                self.hashed = len(data), hasher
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
            if (append and rows_are_current and self.stable and not self.partial_capture
                    and len(data) < self.maximum_bytes - 1
                    and data[length - 1:length] == b"\n" and data.endswith(b"\n")):
                self.appended = data[length:]
            self.data = data[-self.maximum_bytes:]
            self.released_window = None
            self.size = size

    def window(self) -> tuple[int, bytes, bytes | None]:
        if self.released_window is not None:
            return self.released_window
        if self.hashed is not None and self.hashed[0] == len(self.data):
            return len(self.data), self.hashed[1].digest(), self.header_digest
        return len(self.data), _digest(self.data), self.header_digest

    def release(self) -> None:
        """Keep the digest that verifies the next append, not the bytes: the
        parsed rows hold what is needed, and the file holds the rest."""
        self.released_window = self.window()
        self.data = b""
        self.hashed = self.appended = None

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
        self._trim(min(self.maximum_bytes, used + chunk + 1))
        return _PositionedLines(lines, positions) if positions else lines

    def _trim(self, needed: int) -> None:
        # Moving the start of the window costs a second hash of all of it, so
        # let a quarter of slack build up first.
        if len(self.data) > needed + needed // 4:
            self.data = self.data[-needed:]

    def extend(self, max_lines: int, identify, step, context) -> bool:
        """Add the appended lines to the rows of the last read, or say False
        when the full window has to be read.

        A row whose event may be new loses its replay token. A row remembers
        the context it was parsed under, so once one kept row meets the same
        context, every later one does too."""
        if self.appended is None or not self.rows or self.first_seen is None:
            return False
        lines = self.appended.decode("utf-8", errors="replace").splitlines()
        if len(lines) != self.appended.count(b"\n"):
            return False
        dropped = max(0, len(self.rows) + len(lines) - max_lines)
        if dropped >= len(self.rows) or any(row.key is None for row in self.rows.values()):
            return False
        base = self.size - len(self.data)
        rows = dict(islice(self.rows.items(), dropped, None))
        for (start, length, *_), item in rows.items():
            if item.context == context:
                context = next(reversed(rows.values())).result[0]
                break
            item.text = self.data[start - base:start - base + length].decode("utf-8", errors="replace")
            context = step(item, context)[0]
            item.text = item.token = None
        assert self.replay_rows is not None
        self.replay_rows = dict(islice(self.replay_rows.items(), dropped, None))
        offset = self.size - len(self.appended)
        begin = 0
        for line in lines:
            end = self.appended.index(b"\n", begin)
            position = offset + begin, end - begin
            begin = end + 1
            item = rows[position] = TranscriptRow(line)
            item.identify(identify)
            key, item.first_seen = self.first_seen(item.key, None)
            self.replay_rows[position] = key, item.starts_turn
            context = step(item, context)[0]
            item.text = None
        self.rows = rows
        self._trim(self.size - next(iter(rows))[0] + 2 * 8192 + 2)
        return True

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
        if expand is None:
            for position, line in zip(positions, lines, strict=True):
                item = self.rows.get(position) or TranscriptRow(line)
                item.text = line
                retained[position] = item
        else:
            expanded: list[tuple[tuple[int, ...], TranscriptRow]] = []
            for position, line in zip(positions, lines, strict=True):
                item = self.rows.get(position) or TranscriptRow(line)
                item.text = line
                values = expand(item.value)
                if values:
                    start_index = max(0, len(values) - _MAX_EXPANDED_ROWS)
                    for index in range(start_index, len(values)):
                        expanded.append(((*position, index), TranscriptRow(line, decoded=values[index], loaded=True)))
                else:
                    expanded.append((position, TranscriptRow(line, loaded=True)))
            row_limit = max(len(lines), _MAX_EXPANDED_ROWS)
            if len(expanded) > row_limit:
                expanded = expanded[-row_limit:]
            retained = dict(expanded)
        for item in retained.values():
            if item.key is None:
                item.identify(identify, expanded=expand is not None)

        previous = self.replay_rows or {}
        if self.reused_prefix:
            matched = {position: key for position, (key, _) in previous.items()
                       if position in retained and retained[position].key == key[:16]}
        else:
            matched = _match_rewritten_rows(previous, retained)

        self.replay_rows = {}
        for position, item in retained.items():
            key, stamp = self.first_seen(item.key, matched.get(position))
            self.replay_rows[position] = key, item.starts_turn
            if item.first_seen is not None and item.first_seen != stamp:
                item.context = None
            item.first_seen = stamp
            self.current_row = key, item.has_id
            try:
                yield item
            finally:
                item.text = None
                self.current_row = None
        self.rows = retained


_MATCH_PAIR_BUDGET = 16_384
_MAX_EXPANDED_ROWS = 512


def _match_sequence(old_keys: list[bytes], new_keys: list[bytes]) -> list[tuple[int, int]]:
    if not old_keys or not new_keys:
        return []
    old_len, new_len = len(old_keys), len(new_keys)
    prefix = 0
    limit = min(old_len, new_len)
    while prefix < limit and old_keys[prefix] == new_keys[prefix]:
        prefix += 1
    suffix = 0
    remaining = limit - prefix
    while suffix < remaining and old_keys[old_len - 1 - suffix] == new_keys[new_len - 1 - suffix]:
        suffix += 1

    pairs = [(index, index) for index in range(prefix)]
    old_mid_end = old_len - suffix
    new_mid_end = new_len - suffix
    if prefix < old_mid_end and prefix < new_mid_end:
        mid_old = old_keys[prefix:old_mid_end]
        mid_new = new_keys[prefix:new_mid_end]
        old_counts = Counter(mid_old)
        new_counts = Counter(mid_new)
        work = sum(old_counts[key] * count for key, count in new_counts.items() if key in old_counts)
        if work <= _MATCH_PAIR_BUDGET:
            matcher = SequenceMatcher(None, mid_old, mid_new, autojunk=False)
            for old_idx, new_idx, size in matcher.get_matching_blocks():
                for offset in range(size):
                    pairs.append((prefix + old_idx + offset, prefix + new_idx + offset))
        else:
            old_positions: dict[bytes, deque[int]] = {}
            for offset, key in enumerate(mid_old):
                old_positions.setdefault(key, deque()).append(offset)
            last_old = -1
            for new_offset, key in enumerate(mid_new):
                positions = old_positions.get(key)
                if not positions:
                    continue
                while positions and positions[0] <= last_old:
                    positions.popleft()
                if positions:
                    old_offset = positions.popleft()
                    pairs.append((prefix + old_offset, prefix + new_offset))
                    last_old = old_offset
    for offset in range(suffix):
        pairs.append((old_mid_end + offset, new_mid_end + offset))
    return pairs


def _match_rewritten_rows(previous, retained):
    if not previous or not retained:
        return {}
    old_rows = tuple(previous.values())
    new_positions = tuple(retained)
    old_keys = [key[:16] for key, _ in old_rows]
    new_keys = [item.key for item in retained.values()]
    old_turns = [index for index, (_, starts_turn) in enumerate(old_rows) if starts_turn]
    new_turns = [index for index, item in enumerate(retained.values()) if item.starts_turn]
    turn_matches = _match_sequence(
        [old_keys[index] for index in old_turns],
        [new_keys[index] for index in new_turns],
    )
    boundaries = [(old_turns[old], new_turns[new]) for old, new in turn_matches]
    boundaries.append((len(old_rows), len(new_positions)))

    # Repeated replies or ignored lines cannot match across a surviving turn.
    matched = {}
    old_start = new_start = 0
    for old_end, new_end in boundaries:
        for old, new in _match_sequence(old_keys[old_start:old_end], new_keys[new_start:new_end]):
            matched[new_positions[new_start + new]] = old_rows[old_start + old][0]
        if old_end < len(old_rows):
            matched[new_positions[new_end]] = old_rows[old_end][0]
        old_start, new_start = old_end + 1, new_end + 1
    return matched


def transcript_rows(lines, tail: TranscriptTail | None = None, identify=None, expand=None):
    if tail is not None:
        yield from tail.parsed(lines, identify, expand)
        return
    for line in lines:
        yield TranscriptRow(line)


def _digest(data: bytes | memoryview) -> bytes:
    # SHA-256 has processor instructions here and costs half of BLAKE2b.
    return hashlib.sha256(data).digest()


def transcript_stamp(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns)


# UTF-8 encodings of the separators recognized by str.splitlines().
_LINE_BREAKS = re.compile(rb"\r\n|[\n\r\v\f\x1c-\x1e]|\xc2\x85|\xe2\x80[\xa8\xa9]")
