"""Codex's packed and archived session files, only ever read.

Codex keeps one file per session, ``rollout-<time>-<id>.jsonl``. It later packs
old ones with zstd (``.jsonl.zst``) and moves some from ``sessions`` to
``archived_sessions``. The file's name stays with the session through both, so
the name says which session it is, whatever form it is in and wherever it lies.
"""

from __future__ import annotations

import io
import os
import re
import stat
from collections import deque
from dataclasses import dataclass
from pathlib import Path

try:
    from compression import zstd
except ImportError:  # Python before 3.14
    from backports import zstd

PLAIN_SUFFIX = ".jsonl"
PACKED_SUFFIX = ".jsonl.zst"
ARCHIVE_FOLDER = "archived_sessions"

_ID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_NAME = re.compile(rf"(rollout-\d{{4}}-\d\d-\d\dT\d\d-\d\d-\d\d-{_ID}(?:_{_ID})?)\.jsonl(?:\.zst)?")
#: The longest zstd frame header.
_HEADER_BYTES = 18
_PIECE_BYTES = 128 * 1024
#: The most memory one unpacking may use for its window: 128 MiB. Codex's own
#: files ask for 2 MiB.
_MAX_WINDOW_LOG = 27
#: How much of what was just unpacked is kept, so the bytes before a stopping
#: point can still be checked: one read buffer and one check.
_RECENT_BYTES = 256 * 1024 + 4096


class DamagedRollout(OSError):
    """What is inside a packed file is not what it says, now or on a retry."""


def is_packed(path: Path) -> bool:
    return path.name.endswith(PACKED_SUFFIX)


def session_name(file_name: str) -> str | None:
    """The part of a rollout's file name that never changes, or None."""
    found = _NAME.fullmatch(file_name)
    return found[1] if found else None


def folders(root: Path) -> tuple[Path, ...]:
    """``root`` and, for a Codex ``sessions`` folder, the archive beside it."""
    archive = root.parent / ARCHIVE_FOLDER
    if root.name != "sessions" or not archive.is_dir():
        return (root,)
    if archive.is_symlink():
        archive = archive.resolve()
        if archive.is_relative_to(root.resolve()):
            return (root,)
    return (root, archive)


def possible_paths(path: Path, root: Path) -> set[Path]:
    """Where Codex may have put this session's file by now, in either form."""
    session = session_name(path.name)
    if session is None:
        return {path}
    sessions, *archive = folders(root)
    places = {path.parent, sessions.joinpath(*session[8:18].split("-")), *archive}
    return {place / (session + suffix) for place in places for suffix in (PLAIN_SUFFIX, PACKED_SUFFIX)}


@dataclass(frozen=True, slots=True)
class UnpackedStat:
    """A packed file's stat with the size of what is inside it."""

    st_mode: int
    st_dev: int
    st_ino: int
    st_mtime_ns: int
    st_ctime_ns: int
    st_size: int
    packed_size: int

    @classmethod
    def of(cls, info: os.stat_result, size: int) -> UnpackedStat:
        return cls(info.st_mode, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, size, info.st_size)


def _open(path: Path) -> int:
    return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)


def unpacked_size(path: Path) -> int | None:
    """The size a packed file says it has inside, or None if it does not say."""
    try:
        descriptor = _open(path)
        try:
            header = os.read(descriptor, _HEADER_BYTES)
        finally:
            os.close(descriptor)
        return zstd.get_frame_info(header).decompressed_size
    except (OSError, zstd.ZstdError):
        return None


class _Unpacked(io.RawIOBase):
    """The inside of a packed file, a piece at a time.

    It hands out exactly the ``size`` bytes the header names. A file that is
    damaged, cut short, or holds more than it says raises ``DamagedRollout``.
    """

    def __init__(self, file: io.BufferedReader, size: int) -> None:
        self._file = file
        self._left = size
        self._made = 0
        self._recent: deque[bytes] = deque()
        self._recent_bytes = 0
        self._zstd = zstd.ZstdDecompressor(
            options={zstd.DecompressionParameter.window_log_max: _MAX_WINDOW_LOG}
        )

    def readable(self) -> bool:
        return True

    def close(self) -> None:
        self._file.close()
        super().close()

    def readinto(self, buffer) -> int:
        if not self._left:
            return 0
        while not (data := self._unpack(min(len(buffer), self._left))):
            pass
        size = len(data)
        self._left -= size
        self._made += size
        if not self._left:
            self._check_end()
        self._recent.append(data)
        self._recent_bytes += size
        while self._recent_bytes - len(self._recent[0]) >= _RECENT_BYTES:
            self._recent_bytes -= len(self._recent.popleft())
        buffer[:size] = data
        return size

    def _unpack(self, limit: int) -> bytes:
        if self._zstd.eof:
            raise DamagedRollout("packed file holds less than it says")
        packed = b""
        if self._zstd.needs_input:
            packed = self._file.read(_PIECE_BYTES)
            if not packed:
                raise DamagedRollout("packed file is cut short")
        try:
            return self._zstd.decompress(packed, max_length=limit)
        except zstd.ZstdError as error:
            raise DamagedRollout("packed file is damaged") from error

    def _check_end(self) -> None:
        while not self._zstd.eof:
            if self._unpack(1):
                raise DamagedRollout("packed file holds more than it says")
        if self._zstd.unused_data or self._file.read(1):
            raise DamagedRollout("packed file has something after its end")

    def read_before(self, count: int, offset: int) -> bytes | None:
        """The ``count`` bytes that end at ``offset``, if still held."""
        first = self._made - self._recent_bytes
        if not first <= offset - count <= offset <= self._made:
            return None
        return b"".join(self._recent)[offset - count - first:offset - first]


class RolloutReader(io.BufferedReader):
    """A packed session, read like the plain file it was.

    Unpacking can only go forward, so a reader that stops half-way is kept for
    the read that carries on from there (``pause``). Only one is ever kept.
    """

    _paused: tuple[Path, UnpackedStat, int, RolloutReader] | None = None

    def __init__(self, raw: _Unpacked, path: Path, info: UnpackedStat, buffer_size: int) -> None:
        super().__init__(raw, buffer_size)
        self._place = (path, info)

    def read_before(self, count: int, offset: int) -> bytes | None:
        return self.raw.read_before(count, offset)

    def pause(self, offset: int) -> None:
        self.forget_paused()
        RolloutReader._paused = (*self._place, offset, self)

    @classmethod
    def forget_paused(cls) -> None:
        paused, RolloutReader._paused = cls._paused, None
        if paused is not None:
            paused[-1].close()

    @classmethod
    def open(cls, path: Path, info: UnpackedStat, offset: int, buffer_size: int) -> RolloutReader | None:
        """A reader at ``offset``, or None if this is no longer that file.
        Raises ``DamagedRollout`` if the part before ``offset`` is damaged."""
        paused = cls._paused
        if paused is not None and paused[:-1] == (path, info, offset):
            RolloutReader._paused = None
            return paused[-1]
        try:
            file = open(_open(path), "rb", buffering=0)
        except OSError:
            return None
        try:
            now = os.fstat(file.fileno())
            if not stat.S_ISREG(now.st_mode) or UnpackedStat.of(now, info.st_size) != info or offset > info.st_size:
                file.close()
                return None
            reader = cls(_Unpacked(file, info.st_size), path, info, buffer_size)
            while offset:
                skipped = len(reader.read(min(offset, buffer_size)))
                offset -= skipped
            return reader
        except OSError as error:
            file.close()
            if isinstance(error, DamagedRollout):
                raise
            return None
