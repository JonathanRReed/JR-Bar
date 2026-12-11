"""Owner-only filesystem writes, event redaction, and bounded retention."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path

PRIVATE_DIRECTORY_MODE = 0o700
PRIVATE_FILE_MODE = 0o600


def document_digest(document: dict[str, object]) -> str:
    """Return the SHA-256 of a JSON document in one canonical encoding."""
    encoded = json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def decode_strict_json(raw: str, error: type[Exception]) -> object:
    """Parse JSON, raising ``error`` for a repeated or non-string key or a NaN."""

    def strict_object(pairs: list[tuple[object, object]]) -> dict[object, object]:
        result: dict[object, object] = {}
        for key, value in pairs:
            if type(key) is not str or key in result:
                raise error
            result[key] = value
        return result

    def reject_constant(_value: str) -> None:
        raise error

    return json.loads(raw, object_pairs_hook=strict_object, parse_constant=reject_constant)


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _chmod(path: Path, mode: int) -> None:
    os.chmod(path, mode, follow_symlinks=False)


# A chmod that changes nothing still rewrites the inode, and a read that made
# three of them (the folder twice, the file once) cost 5.1 ms against 0.14 ms
# without. The daemon's run loop did that for every session record on every
# state build and stalled for seconds in the folder's chmod when the disk was
# busy (2026-10-08). Tightening is unchanged: a mode that is already private is
# left alone, any other is set.
def _chmod_if_needed(path: Path, mode: int, info: os.stat_result) -> None:
    if stat.S_IMODE(info.st_mode) != mode:
        _chmod(path, mode)


def _fchmod_if_needed(descriptor: int, mode: int, info: os.stat_result) -> None:
    if stat.S_IMODE(info.st_mode) != mode:
        os.fchmod(descriptor, mode)


def _require_directory(path: Path, info: os.stat_result) -> None:
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise OSError(f"refusing non-directory path: {path}")


def _require_owner_writable_directory(path: Path, info: os.stat_result) -> None:
    _require_directory(path, info)
    if info.st_uid != os.getuid():
        raise OSError(f"refusing non-owner private directory: {path}")
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise OSError(f"refusing group- or world-writable private directory: {path}")


def _require_regular_file(path: Path, info: os.stat_result) -> None:
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise OSError(f"refusing non-regular file: {path}")
    if info.st_nlink != 1:
        raise OSError(f"refusing multiply-linked file: {path}")


def _validate_ancestors(path: Path) -> None:
    absolute = path.absolute()
    current = Path(absolute.anchor)
    parts = absolute.parts[1:] if absolute.anchor else absolute.parts
    for part in parts[:-1]:
        current /= part
        info = _lstat(current)
        if info is None:
            continue
        if stat.S_ISLNK(info.st_mode) and info.st_uid == 0:
            resolved = current.stat()
            if stat.S_ISDIR(resolved.st_mode):
                continue
        _require_directory(current, info)


def _create_directory_chain(
    path: Path,
    *,
    tighten_existing: bool = True,
    require_safe_existing: bool = False,
) -> None:
    missing: list[Path] = []
    cursor = path
    while True:
        info = _lstat(cursor)
        if info is not None:
            _require_directory(cursor, info)
            if require_safe_existing and not missing:
                _require_owner_writable_directory(cursor, info)
            break
        parent = cursor.parent
        if parent == cursor:
            raise OSError(f"no existing directory ancestor for {path}")
        missing.append(cursor)
        cursor = parent
    for directory in reversed(missing):
        created = True
        try:
            os.mkdir(directory, PRIVATE_DIRECTORY_MODE)
        except FileExistsError:
            created = False
            info = directory.lstat()
            _require_directory(directory, info)
        if created:
            _chmod(directory, PRIVATE_DIRECTORY_MODE)
        elif tighten_existing:
            _chmod_if_needed(directory, PRIVATE_DIRECTORY_MODE, info)
        elif require_safe_existing and directory == path:
            _require_owner_writable_directory(directory, info)


def ensure_private_directory(
    path: Path,
    *,
    tighten_existing: bool = True,
    require_safe_existing: bool = False,
) -> Path:
    """Create a private directory; tighten an existing one when owned here."""
    target = Path(path).expanduser()
    _validate_ancestors(target)
    info = _lstat(target)
    if info is None:
        _create_directory_chain(
            target,
            tighten_existing=tighten_existing,
            require_safe_existing=require_safe_existing,
        )
    else:
        _require_directory(target, info)
        if tighten_existing:
            _chmod_if_needed(target, PRIVATE_DIRECTORY_MODE, info)
        elif require_safe_existing:
            _require_owner_writable_directory(target, info)
    return target


def _open_flags(*, append: bool = False, exclusive: bool = False) -> int:
    flags = os.O_WRONLY | os.O_CREAT
    flags |= os.O_APPEND if append else os.O_TRUNC
    if exclusive:
        flags |= os.O_EXCL
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    return flags


def _open_directory_flags() -> int:
    return (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )


@contextmanager
def _private_parent(
    path: Path,
    *,
    tighten: bool = True,
    require_safe_parent: bool = False,
) -> Iterator[tuple[Path, int, str]]:
    """Hold a stable no-follow descriptor for one private file's parent."""
    target = Path(path).expanduser()
    _validate_ancestors(target)
    if tighten:
        ensure_private_directory(target.parent)
        parent_info = _lstat(target.parent)
        if parent_info is None:
            raise FileNotFoundError(target)
        _require_directory(target.parent, parent_info)
    else:
        parent_info = _lstat(target.parent)
        if parent_info is None:
            raise FileNotFoundError(target)
        _require_directory(target.parent, parent_info)
    descriptor = os.open(target.parent, _open_directory_flags())
    try:
        opened = os.fstat(descriptor)
        _require_directory(target.parent, opened)
        if (
            opened.st_dev != parent_info.st_dev
            or opened.st_ino != parent_info.st_ino
        ):
            raise OSError(f"private parent changed while opening: {target.parent}")
        if tighten:
            _fchmod_if_needed(descriptor, PRIVATE_DIRECTORY_MODE, opened)
        elif require_safe_parent:
            _require_owner_writable_directory(target.parent, opened)
        yield target, descriptor, target.name
    finally:
        os.close(descriptor)


def _leaf_stat(parent_descriptor: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _require_private_leaf(
    target: Path,
    parent_descriptor: int,
    name: str,
) -> os.stat_result | None:
    info = _leaf_stat(parent_descriptor, name)
    if info is not None:
        _require_regular_file(target, info)
    return info


def _require_opened_leaf(
    target: Path,
    expected: os.stat_result | None,
    opened: os.stat_result,
) -> None:
    _require_regular_file(target, opened)
    if expected is not None and (
        opened.st_dev != expected.st_dev or opened.st_ino != expected.st_ino
    ):
        raise OSError(f"private file changed while opening: {target}")


def _require_leaf_identity(
    target: Path,
    parent_descriptor: int,
    name: str,
    opened: os.stat_result,
) -> None:
    current = _require_private_leaf(target, parent_descriptor, name)
    if current is None or (
        current.st_dev != opened.st_dev or current.st_ino != opened.st_ino
    ):
        raise OSError(f"private file changed during operation: {target}")


def _replace_private_leaf(
    scratch_name: str,
    target_name: str,
    parent_descriptor: int,
    *,
    src_dir_fd: int | None = None,
) -> None:
    """Atomic dirfd-relative replace, kept narrow for fault injection."""
    os.replace(
        scratch_name,
        target_name,
        src_dir_fd=parent_descriptor if src_dir_fd is None else src_dir_fd,
        dst_dir_fd=parent_descriptor,
    )


_F_FULLFSYNC = getattr(fcntl, "F_FULLFSYNC", None)


def _flush(descriptor: int, *, full: bool = False) -> None:
    """Flush one descriptor; ``full`` asks the drive itself, not its cache.

    On macOS ``os.fsync`` returns once the drive has the data in its own
    cache, which a power cut loses. ``F_FULLFSYNC`` makes the drive write
    its cache to the media first. On this Mac that is about 4 ms for a file
    and 4 ms for its folder, against 0.1 ms for ``fsync`` and nothing for a
    folder, so it is kept for small documents rewritten rarely. A filesystem
    that cannot do it (a network share, some disk images) gets ``fsync``."""
    if full and _F_FULLFSYNC is not None:
        try:
            fcntl.fcntl(descriptor, _F_FULLFSYNC)
            return
        except OSError:
            pass
    os.fsync(descriptor)


def _fsync_private_parent(parent_descriptor: int, *, full: bool = False) -> None:
    """Durably publish a directory entry, kept narrow for fault injection."""
    _flush(parent_descriptor, full=full)


def _write_all(descriptor: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError("private write made no progress")
        view = view[written:]


def ensure_private_file(path: Path) -> Path:
    """Create or tighten one sensitive regular file without changing bytes."""
    with _private_parent(path) as (target, parent_descriptor, name):
        info = _require_private_leaf(target, parent_descriptor, name)
        if info is None:
            descriptor = os.open(
                name,
                _open_flags(exclusive=True),
                PRIVATE_FILE_MODE,
                dir_fd=parent_descriptor,
            )
            try:
                opened = os.fstat(descriptor)
                _require_opened_leaf(target, None, opened)
                os.fchmod(descriptor, PRIVATE_FILE_MODE)
                os.fsync(descriptor)
                _require_leaf_identity(
                    target,
                    parent_descriptor,
                    name,
                    opened,
                )
            finally:
                os.close(descriptor)
        else:
            descriptor = os.open(
                name,
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0),
                dir_fd=parent_descriptor,
            )
            try:
                opened = os.fstat(descriptor)
                _require_opened_leaf(target, info, opened)
                if stat.S_IMODE(opened.st_mode) != PRIVATE_FILE_MODE:
                    os.fchmod(descriptor, PRIVATE_FILE_MODE)
                    os.fsync(descriptor)
                _require_leaf_identity(
                    target,
                    parent_descriptor,
                    name,
                    opened,
                )
            finally:
                os.close(descriptor)
        return target


#: How many ``<name>.corrupt-<stamp>`` copies of one file are kept.
QUARANTINE_KEEP = 3
_QUARANTINE_STAMP = "%Y%m%dT%H%M%SZ"
_QUARANTINE_SUFFIX = re.compile(r"\.corrupt-(\d{8}T\d{6}Z)(?:-(\d+))?\Z")
_QUARANTINE_COPY_MAX_BYTES = 4 * 1024 * 1024


def daemon_log_line(message: str) -> None:
    """One line in the shape the daemon's own log uses."""
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        print(f"{stamp} {message}", flush=True)
    except OSError:
        # Logging is best effort during interpreter and test-runner teardown.
        return


def private_file_identity(path: Path) -> tuple[int, int] | None:
    """``(device, inode)`` of a private regular file, or None when there is none.

    Taken before a read, it lets ``quarantine_private_file`` refuse to move
    a file another writer published after the failed read."""
    try:
        info = Path(path).expanduser().lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return (info.st_dev, info.st_ino)


def _quarantine_copies(
    parent_descriptor: int,
    name: str,
) -> list[tuple[tuple[str, int], str]]:
    """Existing quarantine copies of ``name``, oldest first."""
    found: list[tuple[tuple[str, int], str]] = []
    for entry in os.listdir(parent_descriptor):
        if not entry.startswith(f"{name}.corrupt-"):
            continue
        match = _QUARANTINE_SUFFIX.fullmatch(entry[len(name):])
        if match is not None:
            found.append(((match.group(1), int(match.group(2) or 1)), entry))
    found.sort()
    return found


def _next_quarantine_name(
    name: str,
    copies: list[tuple[tuple[str, int], str]],
    now: float,
) -> str:
    """A name that sorts after every copy already there, even when the clock
    went backwards or two files are set aside in the same second."""
    stamp = time.strftime(_QUARANTINE_STAMP, time.gmtime(now))
    count = 1
    if copies and copies[-1][0][0] >= stamp:
        stamp, count = copies[-1][0][0], copies[-1][0][1] + 1
    suffix = "" if count == 1 else f"-{count}"
    return f"{name}.corrupt-{stamp}{suffix}"


def _prune_quarantine(parent_descriptor: int, name: str, keep: int) -> None:
    copies = _quarantine_copies(parent_descriptor, name)
    for _, entry in copies[: max(0, len(copies) - keep)]:
        try:
            info = _leaf_stat(parent_descriptor, entry)
            if info is not None and stat.S_ISREG(info.st_mode):
                os.unlink(entry, dir_fd=parent_descriptor)
        except OSError:
            continue


def quarantine_private_file(
    path: Path,
    *,
    now: float | None = None,
    keep: int = QUARANTINE_KEEP,
    copy: bool = False,
    reason: str = "it could not be read",
    expected_identity: tuple[int, int] | None = None,
    log: Callable[[str], None] | None = None,
) -> Path | None:
    """Set a file aside as ``<name>.corrupt-<UTC stamp>`` so a save cannot destroy it.

    A store that cannot decode its file starts empty, and its next save would
    overwrite the only copy of what the person had. Move the file aside
    first (``copy=True`` keeps it in place and writes a copy, for a file whose
    good rows were kept). The newest ``keep`` copies stay, the copy is
    private (0600), and one line goes to the log, naming the file and not its
    folder. Returns the copy, or None when there was nothing to set aside: no
    file, a link, or a file that is no longer the one that was read.

    Best effort, like the reads it follows: a failure is logged and returns
    None, because the store is already starting empty. The stores call this
    right after a failed read; they are each the only writer of their file.
    """
    target = Path(path).expanduser()
    emit = daemon_log_line if log is None else log
    moment = time.time() if now is None else float(now)
    try:
        with _private_parent(target, tighten=False) as (target, parent_descriptor, name):
            info = _require_private_leaf(target, parent_descriptor, name)
            if info is None:
                return None
            if expected_identity is not None and (
                (info.st_dev, info.st_ino) != expected_identity
            ):
                return None
            copies = _quarantine_copies(parent_descriptor, name)
            if not copy:
                for _ in range(8):
                    destination = _next_quarantine_name(name, copies, moment)
                    _chmod_leaf(target, parent_descriptor, name, info)
                    try:
                        os.link(
                            name,
                            destination,
                            src_dir_fd=parent_descriptor,
                            dst_dir_fd=parent_descriptor,
                            follow_symlinks=False,
                        )
                    except FileExistsError:
                        copies = _quarantine_copies(parent_descriptor, name)
                        continue
                    os.unlink(name, dir_fd=parent_descriptor)
                    _fsync_private_parent(parent_descriptor)
                    _prune_quarantine(parent_descriptor, name, keep)
                    emit(f"{name}: {reason}; moved aside as {destination}")
                    return target.with_name(destination)
                raise OSError("no free quarantine name")
        payload, identity = read_private_bytes_with_identity(
            target,
            tighten=False,
            max_bytes=_QUARANTINE_COPY_MAX_BYTES,
        )
        if expected_identity is not None and identity != expected_identity:
            return None
        with _private_parent(target, tighten=False) as (_, parent_descriptor, name):
            copies = _quarantine_copies(parent_descriptor, name)
        for _, entry in reversed(copies):
            try:
                existing = read_private_bytes(
                    target.with_name(entry),
                    tighten=False,
                    max_bytes=_QUARANTINE_COPY_MAX_BYTES,
                )
            except OSError:
                continue
            if existing == payload:
                return target.with_name(entry)
        for _ in range(8):
            destination = _next_quarantine_name(name, copies, moment)
            try:
                atomic_private_write(
                    target.with_name(destination),
                    payload,
                    overwrite=False,
                    tighten_parent=False,
                )
            except FileExistsError:
                with _private_parent(target, tighten=False) as (_, parent_descriptor, _):
                    copies = _quarantine_copies(parent_descriptor, name)
                continue
            with _private_parent(target, tighten=False) as (_, parent_descriptor, _):
                _prune_quarantine(parent_descriptor, name, keep)
            emit(f"{name}: {reason}; kept a copy as {destination}")
            return target.with_name(destination)
        raise OSError("no free quarantine name")
    except OSError as error:
        emit(f"{target.name}: could not be set aside ({error.__class__.__name__})")
        return None


def _chmod_leaf(
    target: Path,
    parent_descriptor: int,
    name: str,
    expected: os.stat_result,
) -> None:
    """Tighten one leaf to 0600 through an open descriptor, never a link."""
    descriptor = os.open(
        name,
        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        dir_fd=parent_descriptor,
    )
    try:
        _require_opened_leaf(target, expected, os.fstat(descriptor))
        os.fchmod(descriptor, PRIVATE_FILE_MODE)
    finally:
        os.close(descriptor)


_SNAPSHOT_BLOCK_BYTES = 4096
_SNAPSHOT_REUSE_MAX_BYTES = 2 * 1024 * 1024


@lru_cache(maxsize=1)
def _snapshot_clone():
    if sys.platform != "darwin":
        return None
    import ctypes

    clone = getattr(ctypes.CDLL(None), "fclonefileat", None)
    if clone is not None:
        clone.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32)
        clone.restype = ctypes.c_int
    return clone


@contextmanager
def _snapshot_source(target, parent, name, expected, payload, mode):
    if (
        expected is None
        or max(expected.st_size, len(payload)) > _SNAPSHOT_REUSE_MAX_BYTES
        or stat.S_IMODE(expected.st_mode) != mode
    ):
        yield None, []
        return
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
    try:
        opened = os.fstat(descriptor)
        _require_opened_leaf(target, expected, opened)
        previous = os.pread(descriptor, _SNAPSHOT_REUSE_MAX_BYTES + 1, 0)
        identity = (opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns)
        current = os.fstat(descriptor)
        if identity != (current.st_size, current.st_mtime_ns, current.st_ctime_ns):
            yield None, []
            return
        _require_leaf_identity(target, parent, name, opened)
        changes = []
        for offset in range(0, len(payload), _SNAPSHOT_BLOCK_BYTES):
            block = payload[offset:offset + _SNAPSHOT_BLOCK_BYTES]
            if block != previous[offset:offset + len(block)]:
                changes.append((offset, block))
        if previous == payload:
            yield descriptor, None
        elif sum(len(block) for _, block in changes) * 2 <= len(payload):
            yield descriptor, changes
        else:
            yield None, []
    finally:
        os.close(descriptor)


def atomic_private_write(
    path: Path,
    data: str | bytes,
    *,
    overwrite: bool = True,
    mode: int = PRIVATE_FILE_MODE,
    durable_directory: bool = True,
    tighten_parent: bool = True,
    require_safe_parent: bool = False,
    full_sync: bool = False,
    reuse_snapshot_blocks: bool = False,
    durable_file: bool = True,
) -> Path:
    """Publish a sensitive file atomically; optional create-only never replaces.

    What it guarantees. The bytes go to a scratch file that is renamed over
    the target, so a reader sees the old file or the new one, never a torn
    one, whatever happens to this process or in what order. That holds
    against a crash of the process or a kill. It does not by itself hold
    against a power cut: on macOS ``fsync`` only reaches the drive's cache,
    so the write can be lost (the previous version then stays, still whole).

    ``full_sync=True`` makes the write survive a power cut: the file and the
    directory entry are flushed with ``F_FULLFSYNC`` (``fsync`` where the
    filesystem has no such call). It costs about 10 ms a write on this Mac
    against 0.3 ms, so it is for the small documents a person would be hurt
    to lose, rewritten rarely (settings, the activity ledger), and never for
    a log line or a state file written every few seconds.

    ``durable_directory=False`` skips the directory flush after the rename:
    for a cache rebuilt from other records, a crash may then leave the
    previous version in place, never a torn one.

    ``reuse_snapshot_blocks=True`` can clone an existing bounded snapshot
    and patch the changed blocks before the same flush and rename.

    ``durable_file=False`` publishes an atomic, reconstructible checkpoint.
    The caller must have synced the authoritative records elsewhere."""
    if mode not in (PRIVATE_FILE_MODE, PRIVATE_DIRECTORY_MODE):
        raise ValueError("private file mode must be 0o600 or 0o700")
    if not durable_file and (durable_directory or full_sync):
        raise ValueError("an unsynced checkpoint cannot request durable publication")
    payload = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    with _private_parent(
        path,
        tighten=tighten_parent,
        require_safe_parent=require_safe_parent,
    ) as (target, parent_descriptor, name):
        expected = _require_private_leaf(target, parent_descriptor, name)
        scratch_name = (
            f"{name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp"
        )
        descriptor = None
        scratch_identity: tuple[int, int] | None = None
        try:
            changes = []
            cloned = False
            if reuse_snapshot_blocks and overwrite:
                with _snapshot_source(target, parent_descriptor, name, expected, payload, mode) as (source, changes):
                    if changes is None:
                        if durable_directory:
                            _flush(source, full=full_sync)
                            _fsync_private_parent(parent_descriptor, full=full_sync)
                        return target
                    clone = _snapshot_clone() if source is not None else None
                    if clone is not None:
                        # macOS CLONE_NOOWNERCOPY. The source is an open fd.
                        cloned = clone(source, parent_descriptor, os.fsencode(scratch_name), 2) == 0
                        if cloned:
                            copied = _require_private_leaf(target.with_name(scratch_name), parent_descriptor, scratch_name)
                            scratch_identity = (copied.st_dev, copied.st_ino)
                            # An outside writer can change the source after
                            # the block comparison. In that case overwrite
                            # the scratch fully before publishing it.
                            source_now = os.fstat(source)
                            if (source_now.st_size, source_now.st_mtime_ns, source_now.st_ctime_ns) != (
                                expected.st_size, expected.st_mtime_ns, expected.st_ctime_ns,
                            ):
                                changes = None
            if cloned:
                flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC
            else:
                flags = _open_flags(exclusive=True)
            descriptor = os.open(scratch_name, flags, mode, dir_fd=parent_descriptor)
            opened = os.fstat(descriptor)
            _require_opened_leaf(target.with_name(scratch_name), copied if cloned else None, opened)
            scratch_identity = (opened.st_dev, opened.st_ino)
            os.fchmod(descriptor, mode)
            if cloned and changes is not None:
                for offset, block in changes:
                    os.lseek(descriptor, offset, os.SEEK_SET)
                    _write_all(descriptor, block)
            else:
                _write_all(descriptor, payload)
            if cloned:
                os.ftruncate(descriptor, len(payload))
            if durable_file:
                _flush(descriptor, full=full_sync)
            os.close(descriptor)
            descriptor = None

            _require_private_leaf(target, parent_descriptor, name)
            if overwrite:
                _replace_private_leaf(scratch_name, name, parent_descriptor)
            else:
                # link is an atomic no-replace publication, unlike a preceding
                # existence check followed by rename. Drop the scratch link
                # before private readers validate the leaf's link count.
                os.link(scratch_name, name, src_dir_fd=parent_descriptor,
                        dst_dir_fd=parent_descriptor, follow_symlinks=False)
                os.unlink(scratch_name, dir_fd=parent_descriptor)
            if durable_directory:
                if full_sync:
                    _fsync_private_parent(parent_descriptor, full=True)
                else:
                    _fsync_private_parent(parent_descriptor)
            return target
        finally:
            if descriptor is not None:
                os.close(descriptor)
            scratch_info = _leaf_stat(parent_descriptor, scratch_name)
            if scratch_info is not None:
                _require_regular_file(target.with_name(scratch_name), scratch_info)
                if scratch_identity is None or (
                    scratch_info.st_dev,
                    scratch_info.st_ino,
                ) != scratch_identity:
                    raise OSError("private scratch changed during operation")
                os.unlink(scratch_name, dir_fd=parent_descriptor)


@dataclass(slots=True)
class _TransactionLeaf:
    target: Path
    parent_descriptor: int
    name: str
    original: bytes | None
    original_stat: os.stat_result | None
    original_descriptor: int | None
    preserve_metadata: bool = False
    published_identity: tuple[int, int] | None = None
    published_stat: os.stat_result | None = None
    removed: bool = False


def _file_version(info: os.stat_result | None) -> tuple[int, ...] | None:
    if info is None:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns)


def _copy_config_metadata(source: int, destination: int, info: os.stat_result) -> None:
    scratch = os.fstat(destination)
    if (scratch.st_uid, scratch.st_gid) != (info.st_uid, info.st_gid):
        os.fchown(destination, info.st_uid, info.st_gid)
    if sys.platform == "darwin":
        import ctypes

        library = ctypes.CDLL(None, use_errno=True)
        # Apply ACLs and xattrs while the scratch file is still 0600, before
        # widening POSIX mode bits, so a deny ACL is never absent on a wider mode.
        # COPYFILE_ACL | COPYFILE_XATTR. Keep the new contents and timestamps.
        if library.fcopyfile(source, destination, None, (1 << 0) | (1 << 2)) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
    elif hasattr(os, "listxattr"):
        for attr in os.listxattr(source):
            os.setxattr(destination, attr, os.getxattr(source, attr))
    os.fchmod(destination, stat.S_IMODE(info.st_mode))


@dataclass(slots=True)
class PrivateWriteTransaction:
    """Recoverable multi-file publisher anchored to held parent descriptors.

    The first write snapshots one bounded original leaf. Later writes to the
    same leaf keep that original rollback point. Rollback restores or removes
    only the inode published by this transaction, so a concurrent replacement
    is preserved and reported instead of overwritten.
    """

    _stack: ExitStack = field(default_factory=ExitStack, init=False)
    _parents: dict[Path, tuple[int, tuple[int, int]]] = field(default_factory=dict, init=False)
    _leaves: dict[Path, _TransactionLeaf] = field(default_factory=dict, init=False)
    _order: list[Path] = field(default_factory=list, init=False)
    _closed: bool = field(default=False, init=False)

    def __enter__(self) -> PrivateWriteTransaction:
        if self._closed:
            raise RuntimeError("private write transaction is closed")
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        try:
            if exc is not None:
                try:
                    self.rollback()
                except OSError as rollback_error:
                    raise OSError("installer rollback failed") from rollback_error
        finally:
            self.close()
        return False

    def _parent(
        self,
        target: Path,
        expected_identity: tuple[int, int] | None,
    ) -> int:
        parent = target.parent
        cached = self._parents.get(parent)
        if cached is None:
            context = _private_parent(target, tighten=False)
            _, descriptor, _ = self._stack.enter_context(context)
            opened = os.fstat(descriptor)
            identity = (opened.st_dev, opened.st_ino)
            cached = (descriptor, identity)
            self._parents[parent] = cached
        descriptor, identity = cached
        if expected_identity is not None and identity != expected_identity:
            raise OSError(f"private parent changed before transaction: {parent}")
        return descriptor

    def _leaf(
        self,
        path: Path,
        *,
        max_original_bytes: int,
        expected_identity: tuple[int, int] | None,
        expected_parent_identity: tuple[int, int] | None,
    ) -> _TransactionLeaf:
        target = Path(path).expanduser()
        existing = self._leaves.get(target)
        if existing is not None:
            return existing
        if max_original_bytes < 0:
            raise ValueError("max_original_bytes must be nonnegative")
        parent_descriptor = self._parent(target, expected_parent_identity)
        info = _require_private_leaf(target, parent_descriptor, target.name)
        current_identity = None if info is None else (info.st_dev, info.st_ino)
        if current_identity != expected_identity:
            raise OSError(f"private file changed before transaction: {target}")
        original = None
        descriptor = None
        if info is not None:
            if info.st_size > max_original_bytes:
                raise OSError("private file exceeds maximum size")
            descriptor = os.open(
                target.name,
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0),
                dir_fd=parent_descriptor,
            )
            self._stack.callback(os.close, descriptor)
            opened = os.fstat(descriptor)
            _require_opened_leaf(target, info, opened)
            original = _read_bounded_descriptor(descriptor, max_original_bytes)
            info = _require_private_leaf(target, parent_descriptor, target.name)
            if _file_version(info) != _file_version(opened):
                raise OSError(f"private file changed before transaction: {target}")
        leaf = _TransactionLeaf(
            target=target,
            parent_descriptor=parent_descriptor,
            name=target.name,
            original=original,
            original_stat=info,
            original_descriptor=descriptor,
        )
        self._leaves[target] = leaf
        self._order.append(target)
        return leaf

    def write(
        self,
        path: Path,
        data: str | bytes,
        *,
        max_original_bytes: int,
        expected_identity: tuple[int, int] | None = None,
        expected_parent_identity: tuple[int, int] | None = None,
        preserve_metadata: bool = False,
    ) -> tuple[int, int]:
        """Publish one leaf and return the exact published inode identity."""
        if self._closed:
            raise RuntimeError("private write transaction is closed")
        payload = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        leaf = self._leaf(
            path,
            max_original_bytes=max_original_bytes,
            expected_identity=expected_identity,
            expected_parent_identity=expected_parent_identity,
        )
        leaf.preserve_metadata |= preserve_metadata
        if leaf.preserve_metadata:
            self._require_editable_config(leaf)
        self._require_current(leaf)
        return self._publish(leaf, payload)

    @staticmethod
    def _require_editable_config(leaf: _TransactionLeaf) -> None:
        if leaf.original_stat is not None and not (leaf.original_stat.st_mode & stat.S_IWUSR):
            raise PermissionError(f"refusing read-only config: {leaf.target}")

    @staticmethod
    def _require_current(leaf: _TransactionLeaf) -> None:
        expected = None if leaf.removed else leaf.published_stat or leaf.original_stat
        current = _require_private_leaf(leaf.target, leaf.parent_descriptor, leaf.name)
        if _file_version(current) != _file_version(expected):
            raise OSError(f"private file changed during transaction: {leaf.target}")

    def require_original(
        self, path: Path, contents: bytes | None, *,
        max_original_bytes: int, expected_identity: tuple[int, int] | None,
        expected_parent_identity: tuple[int, int] | None,
    ) -> None:
        leaf = self._leaf(
            path, max_original_bytes=max_original_bytes, expected_identity=expected_identity,
            expected_parent_identity=expected_parent_identity,
        )
        if leaf.original != contents:
            raise OSError(f"private file contents changed before transaction: {leaf.target}")

    def remove(self, path: Path, *, preserve_metadata: bool = False) -> None:
        """Remove a leaf already checked by `require_original`."""
        leaf = self._leaves[Path(path).expanduser()]
        leaf.preserve_metadata |= preserve_metadata
        if leaf.preserve_metadata:
            self._require_editable_config(leaf)
        self._require_current(leaf)
        os.unlink(leaf.name, dir_fd=leaf.parent_descriptor)
        leaf.removed = True
        _fsync_private_parent(leaf.parent_descriptor)

    def ensure_empty_file(
        self,
        path: Path,
        *,
        expected_identity: tuple[int, int] | None = None,
        expected_parent_identity: tuple[int, int] | None = None,
    ) -> None:
        target = Path(path).expanduser()
        parent_descriptor = self._parent(target, expected_parent_identity)
        info = _require_private_leaf(target, parent_descriptor, target.name)
        current_identity = None if info is None else (info.st_dev, info.st_ino)
        if current_identity != expected_identity:
            raise OSError(f"private file changed before transaction: {target}")
        if info is None:
            self.write(
                target,
                b"",
                max_original_bytes=0,
                expected_identity=None,
                expected_parent_identity=expected_parent_identity,
            )

    def verify(self, path: Path, expected: str | bytes, *, max_bytes: int) -> None:
        target = Path(path).expanduser()
        leaf = self._leaves.get(target)
        if leaf is None or leaf.published_identity is None:
            raise OSError(f"private transaction does not own published file: {target}")
        info = _require_private_leaf(target, leaf.parent_descriptor, leaf.name)
        if info is None or (info.st_dev, info.st_ino) != leaf.published_identity:
            raise OSError(f"private file changed before verification: {target}")
        descriptor = os.open(
            leaf.name,
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
            dir_fd=leaf.parent_descriptor,
        )
        try:
            opened = os.fstat(descriptor)
            _require_opened_leaf(target, info, opened)
            actual = _read_bounded_descriptor(descriptor, max_bytes)
            _require_leaf_identity(target, leaf.parent_descriptor, leaf.name, opened)
        finally:
            os.close(descriptor)
        payload = expected.encode("utf-8") if isinstance(expected, str) else bytes(expected)
        if actual != payload:
            raise OSError("private transaction post-verification failed")

    def fsync_parent(self, path: Path) -> None:
        target = Path(path).expanduser()
        leaf = self._leaves.get(target)
        if leaf is None:
            raise OSError(f"private transaction does not own file: {target}")
        _fsync_private_parent(leaf.parent_descriptor)

    def rollback(self) -> None:
        errors: list[OSError] = []
        for target in reversed(self._order):
            leaf = self._leaves[target]
            if leaf.published_identity is None and not leaf.removed:
                continue
            try:
                self._require_current(leaf)
                if leaf.original is None:
                    os.unlink(leaf.name, dir_fd=leaf.parent_descriptor)
                    _fsync_private_parent(leaf.parent_descriptor)
                else:
                    self._publish(leaf, leaf.original, rollback=True)
                leaf.published_identity = None
                leaf.published_stat = None
                leaf.removed = False
            except OSError as exc:
                errors.append(exc)
        if errors:
            raise errors[0]

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._stack.close()

    def _publish(
        self,
        leaf: _TransactionLeaf,
        payload: bytes,
        *,
        rollback: bool = False,
    ) -> tuple[int, int]:
        scratch_name = (
            f"{leaf.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp"
        )
        preserving_metadata = (
            leaf.preserve_metadata
            and leaf.original_descriptor is not None
            and leaf.original_stat is not None
        )
        target_mode = (
            stat.S_IMODE(leaf.original_stat.st_mode)
            if (preserving_metadata or (rollback and leaf.original_stat is not None))
            else PRIVATE_FILE_MODE
        )
        use_private_staging = bool(target_mode & 0o077)
        stage_name: str | None = None
        stage_fd: int | None = None
        descriptor = None
        scratch_identity: tuple[int, int] | None = None
        try:
            scratch_parent_fd = leaf.parent_descriptor
            scratch_path = leaf.target.with_name(scratch_name)
            if use_private_staging:
                stage_name = (
                    f".{leaf.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.stage"
                )
                os.mkdir(stage_name, PRIVATE_DIRECTORY_MODE, dir_fd=leaf.parent_descriptor)
                stage_fd = os.open(
                    stage_name,
                    _open_directory_flags(),
                    dir_fd=leaf.parent_descriptor,
                )
                stage_info = os.fstat(stage_fd)
                _require_directory(leaf.target.with_name(stage_name), stage_info)
                if stage_info.st_uid != os.getuid():
                    raise OSError("private staging directory ownership mismatch")
                _fchmod_if_needed(stage_fd, PRIVATE_DIRECTORY_MODE, stage_info)
                scratch_parent_fd = stage_fd
                scratch_path = leaf.target.with_name(stage_name) / scratch_name
            descriptor = os.open(
                scratch_name,
                _open_flags(exclusive=True),
                PRIVATE_FILE_MODE,
                dir_fd=scratch_parent_fd,
            )
            opened = os.fstat(descriptor)
            _require_opened_leaf(scratch_path, None, opened)
            scratch_identity = (opened.st_dev, opened.st_ino)
            _write_all(descriptor, payload)
            if preserving_metadata and leaf.original_descriptor is not None and leaf.original_stat is not None:
                _copy_config_metadata(leaf.original_descriptor, descriptor, leaf.original_stat)
            else:
                os.fchmod(descriptor, target_mode)
            os.fsync(descriptor)
            staged = os.fstat(descriptor)
            if not rollback:
                opened_parent = os.fstat(leaf.parent_descriptor)
                parent = _lstat(leaf.target.parent)
                if parent is None or (parent.st_dev, parent.st_ino) != (opened_parent.st_dev, opened_parent.st_ino):
                    raise OSError(f"private parent changed during transaction: {leaf.target.parent}")
            self._require_current(leaf)
            if stage_fd is None:
                _replace_private_leaf(
                    scratch_name,
                    leaf.name,
                    leaf.parent_descriptor,
                )
            else:
                _replace_private_leaf(
                    scratch_name,
                    leaf.name,
                    leaf.parent_descriptor,
                    src_dir_fd=stage_fd,
                )
            leaf.published_identity = scratch_identity
            leaf.published_stat = os.fstat(descriptor)
            published = _require_private_leaf(
                leaf.target,
                leaf.parent_descriptor,
                leaf.name,
            )
            if published is None or (published.st_dev, published.st_ino) != scratch_identity:
                raise OSError(f"private transaction publish changed: {leaf.target}")
            if (published.st_mtime_ns, published.st_size) != (staged.st_mtime_ns, staged.st_size):
                leaf.published_stat = staged
                raise OSError(f"private transaction publish changed: {leaf.target}")
            _fsync_private_parent(leaf.parent_descriptor)
            return scratch_identity
        finally:
            if descriptor is not None:
                os.close(descriptor)
            cleanup_dir_fd = leaf.parent_descriptor if stage_fd is None else stage_fd
            cleanup_path = (
                leaf.target.with_name(scratch_name)
                if stage_name is None
                else leaf.target.with_name(stage_name) / scratch_name
            )
            try:
                scratch = _leaf_stat(cleanup_dir_fd, scratch_name)
                if scratch is not None:
                    _require_regular_file(cleanup_path, scratch)
                    if scratch_identity is None or (scratch.st_dev, scratch.st_ino) != scratch_identity:
                        raise OSError("private transaction scratch changed")
                    os.unlink(scratch_name, dir_fd=cleanup_dir_fd)
            finally:
                if stage_fd is not None:
                    os.close(stage_fd)
                if stage_name is not None:
                    try:
                        os.rmdir(stage_name, dir_fd=leaf.parent_descriptor)
                    except FileNotFoundError:
                        pass


def _read_bounded_descriptor(descriptor: int, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    remaining = max_bytes + 1
    while remaining > 0:
        chunk = os.read(descriptor, min(65_536, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    payload = b"".join(chunks)
    if len(payload) > max_bytes:
        raise OSError("private file exceeds maximum size")
    return payload


def unlink_private_file_if_unchanged(
    path: Path,
    *,
    expected_identity: tuple[int, int] | None = None,
) -> bool:
    """Unlink a single private regular file through its held parent descriptor."""
    with _private_parent(path, tighten=False) as (target, parent_descriptor, name):
        expected = _require_private_leaf(target, parent_descriptor, name)
        if expected is None:
            return False
        if expected_identity is not None and (expected.st_dev, expected.st_ino) != expected_identity:
            return False
        current = _require_private_leaf(target, parent_descriptor, name)
        if current is None or (current.st_dev, current.st_ino) != (expected.st_dev, expected.st_ino):
            raise OSError(f"private file changed before unlink: {target}")
        os.unlink(name, dir_fd=parent_descriptor)
        os.fsync(parent_descriptor)
        return True


def append_private_text(path: Path, text: str) -> Path:
    """Append text to a private regular file without following symlinks."""
    append_private_text_at(path, text)
    return path


def _last_log_line_end(descriptor: int, size: int) -> int:
    while size:
        start = max(0, size - 65_536)
        end = os.pread(descriptor, size - start, start).rfind(b"\n")
        if end >= 0:
            return start + end + 1
        size = start
    return 0


def append_private_text_at(
    path: Path,
    text: str,
    *,
    tighten_parent: bool = True,
    require_safe_parent: bool = False,
    repair_line_end: bool = False,
) -> tuple[int, int, int, int] | None:
    """Append like ``append_private_text``; returns ``(device, inode, start,
    end)`` of the bytes this call wrote, or None when that cannot be said
    for certain (the write took more than one call, so another appender
    may sit between its pieces)."""
    with _private_parent(
        path,
        tighten=tighten_parent,
        require_safe_parent=require_safe_parent,
    ) as (target, parent_descriptor, name):
        expected = _require_private_leaf(target, parent_descriptor, name)
        flags = _open_flags(append=True, exclusive=expected is None)
        can_read = repair_line_end and (expected is None or bool(expected.st_mode & stat.S_IRUSR))
        if can_read:
            flags = (flags & ~os.O_WRONLY) | os.O_RDWR
        descriptor = os.open(
            name,
            flags,
            PRIVATE_FILE_MODE,
            dir_fd=parent_descriptor,
        )
        try:
            opened = os.fstat(descriptor)
            _require_opened_leaf(target, expected, opened)
            if opened.st_uid != os.getuid():
                raise OSError(f"refusing private append to foreign-owned file: {target}")
            _fchmod_if_needed(descriptor, PRIVATE_FILE_MODE, opened)
            data = str(text).encode("utf-8")
            if repair_line_end:
                # Remove only the unterminated record a killed appender
                # never finished. Completed records stay in place.
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                _require_leaf_identity(target, parent_descriptor, name, opened)
                size = os.fstat(descriptor).st_size
                if size:
                    reader = descriptor
                    if not can_read:
                        reader = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                                         dir_fd=parent_descriptor)
                    try:
                        _require_opened_leaf(target, opened, os.fstat(reader))
                        if os.pread(reader, 1, size - 1) != b"\n":
                            size = _last_log_line_end(reader, size)
                            os.ftruncate(descriptor, size)
                    finally:
                        if reader != descriptor:
                            os.close(reader)
            try:
                written = os.write(descriptor, data) if data else 0
                whole = written == len(data)
                if not whole:
                    _write_all(descriptor, data[max(0, written):])
                os.fsync(descriptor)
                if repair_line_end and expected is None:
                    _fsync_private_parent(parent_descriptor)
                end = os.lseek(descriptor, 0, os.SEEK_CUR)
            except OSError:
                if repair_line_end:
                    # Every hook appender takes this lock. An I/O error
                    # leaves the old prefix intact for an individual retry.
                    if expected is None:
                        _require_leaf_identity(target, parent_descriptor, name, opened)
                        os.unlink(name, dir_fd=parent_descriptor)
                    else:
                        os.ftruncate(descriptor, size)
                raise
        finally:
            os.close(descriptor)
        if not whole and not repair_line_end:
            return None
        return (opened.st_dev, opened.st_ino, end - len(data), end)


def read_private_bytes_with_identity(
    path: Path,
    *,
    tighten: bool = True,
    max_bytes: int | None = None,
    tail: bool = False,
) -> tuple[bytes, tuple[int, int]]:
    """Read one private file and return bytes with its verified inode identity.

    With ``tail=True`` an over-``max_bytes`` file yields its NEWEST
    ``max_bytes`` instead of raising -- the mode for append-only logs
    whose freshest lines are the ones that matter. The first returned
    line may be a partial record; line-oriented callers skip it when it
    fails to parse. (The raising default stayed the claude outage of
    2026-08-21: the events log crossed the cap, every reconcile read
    raised, and the provider went silent while its log kept growing.)
    """
    if (
        max_bytes is not None
        and (
            not isinstance(max_bytes, int)
            or isinstance(max_bytes, bool)
            or max_bytes < 0
        )
    ):
        raise ValueError("max_bytes must be a nonnegative integer or None")
    with _private_parent(path, tighten=tighten) as (
        target,
        parent_descriptor,
        name,
    ):
        expected = _require_private_leaf(target, parent_descriptor, name)
        if expected is None:
            raise FileNotFoundError(target)
        descriptor = os.open(
            name,
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
            dir_fd=parent_descriptor,
        )
        try:
            opened = os.fstat(descriptor)
            _require_opened_leaf(target, expected, opened)
            if tighten:
                _fchmod_if_needed(descriptor, PRIVATE_FILE_MODE, opened)
            if max_bytes is not None and opened.st_size > max_bytes:
                if not tail:
                    raise OSError("private file exceeds maximum size")
                os.lseek(descriptor, opened.st_size - max_bytes, os.SEEK_SET)
            chunks: list[bytes] = []
            remaining = None if max_bytes is None else max_bytes + 1
            while remaining is None or remaining > 0:
                read_size = 65_536 if remaining is None else min(65_536, remaining)
                chunk = os.read(descriptor, read_size)
                if not chunk:
                    break
                chunks.append(chunk)
                if remaining is not None:
                    remaining -= len(chunk)
            _require_leaf_identity(
                target,
                parent_descriptor,
                name,
                opened,
            )
            payload = b"".join(chunks)
            if max_bytes is not None and len(payload) > max_bytes:
                raise OSError("private file exceeds maximum size")
            return payload, (opened.st_dev, opened.st_ino)
        finally:
            os.close(descriptor)


def read_private_bytes(
    path: Path,
    *,
    tighten: bool = True,
    max_bytes: int | None = None,
    tail: bool = False,
) -> bytes:
    return read_private_bytes_with_identity(
        path,
        tighten=tighten,
        max_bytes=max_bytes,
        tail=tail,
    )[0]


def read_private_text(
    path: Path,
    *,
    encoding: str = "utf-8",
    errors: str = "strict",
    tighten: bool = True,
    max_bytes: int | None = None,
    tail: bool = False,
) -> str:
    return read_private_bytes(
        path,
        tighten=tighten,
        max_bytes=max_bytes,
        tail=tail,
    ).decode(encoding, errors)


def read_private_log_slice(
    path: Path,
    *,
    cursor: tuple[int, int, int] | None,
    max_bytes: int,
    tighten: bool = True,
    tighten_parent: bool | None = None,
    require_safe_parent: bool = False,
    encoding: str = "utf-8",
    errors: str = "replace",
    sync_read: bool = False,
    through: tuple[int, int, int] | None = None,
) -> tuple[str, tuple[int, int, int]]:
    """(newly appended text, next cursor) for an append-only private log.

    ``cursor`` is (device, inode, offset). A matching cursor on a file at
    least ``offset`` bytes long yields ONLY the bytes appended since --
    the read that makes per-event reconciles O(new data) instead of
    re-parsing a bounded tail every time (a busy hook stream pegged a
    full core doing exactly that, 2026-08-21). A missing, mismatched, or
    shrunken cursor -- rotation, trim, first sight -- yields the newest
    ``max_bytes`` as a fresh start. The next cursor always stops at the
    last newline boundary, so a torn trailing line is re-delivered whole
    on the next read instead of being half-parsed and skipped past.
    """
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    with _private_parent(
        path,
        tighten=tighten if tighten_parent is None else tighten_parent,
        require_safe_parent=require_safe_parent,
    ) as (
        target,
        parent_descriptor,
        name,
    ):
        expected = _require_private_leaf(target, parent_descriptor, name)
        if expected is None:
            raise FileNotFoundError(target)
        descriptor = os.open(
            name,
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
            dir_fd=parent_descriptor,
        )
        try:
            opened = os.fstat(descriptor)
            _require_opened_leaf(target, expected, opened)
            if tighten:
                _fchmod_if_needed(descriptor, PRIVATE_FILE_MODE, opened)
            identity = (opened.st_dev, opened.st_ino)
            size = opened.st_size
            if through is not None:
                if identity != through[:2] or through[2] > size:
                    raise OSError("log changed before applying its appended line")
                size = through[2]
            start = 0
            if (
                cursor is not None
                and (cursor[0], cursor[1]) == identity
                and 0 <= cursor[2] <= size
            ):
                start = cursor[2]
            if size - start > max_bytes:
                start = size - max_bytes
            os.lseek(descriptor, start, os.SEEK_SET)
            chunks: list[bytes] = []
            remaining = min(max_bytes, size - start)
            while remaining > 0:
                chunk = os.read(descriptor, min(65_536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            _require_leaf_identity(
                target,
                parent_descriptor,
                name,
                opened,
            )
            payload = b"".join(chunks)
            if sync_read and b"\n" in payload:
                os.fsync(descriptor)
        finally:
            os.close(descriptor)
    boundary = payload.rfind(b"\n")
    if boundary < 0:
        return "", (identity[0], identity[1], start)
    complete = payload[: boundary + 1]
    return (
        complete.decode(encoding, errors),
        (identity[0], identity[1], start + boundary + 1),
    )


def read_private_text_with_identity(
    path: Path,
    *,
    encoding: str = "utf-8",
    errors: str = "strict",
    tighten: bool = True,
    max_bytes: int | None = None,
) -> tuple[str, tuple[int, int]]:
    payload, identity = read_private_bytes_with_identity(
        path,
        tighten=tighten,
        max_bytes=max_bytes,
    )
    return payload.decode(encoding, errors), identity


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    max_age_seconds: float | None = None
    max_files: int | None = None
    max_total_bytes: int | None = None
    now_epoch: float | None = None
    patterns: tuple[str, ...] = ("*",)
    recursive: bool = True

    def __post_init__(self) -> None:
        for name in ("max_age_seconds", "max_files", "max_total_bytes"):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} must be nonnegative")
        if not self.patterns:
            raise ValueError("patterns must not be empty")


@dataclass(frozen=True, slots=True)
class _RetentionEntry:
    path: Path
    relative: str
    modified: float
    size: int
    device: int
    inode: int


def _retention_entries(
    root: Path,
    patterns: tuple[str, ...],
    *,
    recursive: bool,
) -> list[_RetentionEntry]:
    entries: list[_RetentionEntry] = []
    for directory, directory_names, file_names in os.walk(root, followlinks=False):
        base = Path(directory)
        if not recursive:
            directory_names[:] = []
        safe_directories = []
        for name in directory_names:
            child = base / name
            info = _lstat(child)
            if info is not None and stat.S_ISDIR(info.st_mode):
                _chmod(child, PRIVATE_DIRECTORY_MODE)
                safe_directories.append(name)
        directory_names[:] = safe_directories
        for name in file_names:
            path = base / name
            info = _lstat(path)
            if (
                info is None
                or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
            ):
                continue
            relative_path = path.relative_to(root)
            if not any(relative_path.match(pattern) for pattern in patterns):
                continue
            _chmod(path, PRIVATE_FILE_MODE)
            entries.append(
                _RetentionEntry(
                    path=path,
                    relative=str(relative_path),
                    modified=info.st_mtime,
                    size=info.st_size,
                    device=info.st_dev,
                    inode=info.st_ino,
                )
            )
    entries.sort(key=lambda entry: (entry.modified, entry.relative))
    return entries


def _unlink_unchanged_regular(entry: _RetentionEntry) -> bool:
    current = _lstat(entry.path)
    if (
        current is None
        or not stat.S_ISREG(current.st_mode)
        or current.st_nlink != 1
        or current.st_dev != entry.device
        or current.st_ino != entry.inode
    ):
        return False
    entry.path.unlink()
    return True


def enforce_retention(root: Path, policy: RetentionPolicy) -> tuple[Path, ...]:
    """Remove expired, then oldest regular files without following symlinks."""
    selected_root = ensure_private_directory(Path(root).expanduser())
    entries = _retention_entries(
        selected_root,
        policy.patterns,
        recursive=policy.recursive,
    )
    removed: list[Path] = []
    remaining: list[_RetentionEntry] = []
    now = time.time() if policy.now_epoch is None else float(policy.now_epoch)
    for entry in entries:
        expired = (
            policy.max_age_seconds is not None
            and now - entry.modified > float(policy.max_age_seconds)
        )
        if expired and _unlink_unchanged_regular(entry):
            removed.append(entry.path)
        else:
            remaining.append(entry)

    total_bytes = sum(entry.size for entry in remaining)
    while remaining and (
        (policy.max_files is not None and len(remaining) > policy.max_files)
        or (
            policy.max_total_bytes is not None
            and total_bytes > policy.max_total_bytes
        )
    ):
        oldest = remaining.pop(0)
        if _unlink_unchanged_regular(oldest):
            removed.append(oldest.path)
            total_bytes -= oldest.size
    return tuple(removed)
