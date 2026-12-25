"""Cross-process duplicate suppression for normalized provider hook events."""

from __future__ import annotations

import fcntl
import json
import os
import threading
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from .private_io import (
    _fchmod_if_needed,
    _open_or_create,
    _private_parent,
    _require_leaf_identity,
    _require_opened_leaf,
    _require_owner_writable_directory,
    _require_private_leaf,
    atomic_private_write,
    ensure_private_directory,
    read_private_log_slice,
    read_private_text,
)
from .state_paths import default_state_dir

_STATE_VERSION = 1
_STATE_SUFFIX = ".dedupe.json"
_MAX_STATE_BYTES = 64 * 1024
_MAX_TOKEN_BYTES = 1024
RECOVERY_READ_BYTES = 128 * 1024
CHECKPOINT_MAX_PENDING_BYTES = RECOVERY_READ_BYTES // 2
_CHECKPOINT_TOKENS = 128
_OLD_ARRAY_PREFIX = '{"version":1,"tokens":['


def _decode_window(raw: str) -> dict:
    decoder = json.JSONDecoder()
    try:
        document, _ = decoder.raw_decode(raw)
    except (ValueError, RecursionError):
        # Recover the complete strings written by the previous in-place
        # format. Its unfinished last element does not describe an event.
        if not raw.startswith(_OLD_ARRAY_PREFIX):
            return {}
        values = []
        start = len(_OLD_ARRAY_PREFIX)
        while start < len(raw):
            try:
                token, end = decoder.raw_decode(raw, start)
            except (ValueError, RecursionError):
                break
            if not isinstance(token, str):
                break
            values.append(token)
            if raw[end:end + 1] != ",":
                break
            start = end + 1
        return {"version": _STATE_VERSION, "tokens": values}
    return document if isinstance(document, dict) else {}


class HookEventDeduplicator:
    _durable_directory = True

    def __init__(self, path: Path, *, max_tokens: int = 128) -> None:
        self.path = Path(path).expanduser()
        if type(max_tokens) is not int or not 1 <= max_tokens <= 4096:
            raise ValueError("max_tokens must be between 1 and 4096")
        self.max_tokens = max_tokens
        log_name = self.path.name.removesuffix(_STATE_SUFFIX)
        self._log_path = self.path.with_name(log_name) if log_name != self.path.name and log_name else None
        self._managed = self.path.parent == default_state_dir()

    @staticmethod
    def _valid_token(token: object) -> bool:
        if not isinstance(token, str) or not token:
            return False
        try:
            encoded = token.encode("utf-8")
        except UnicodeError:
            return False
        return len(encoded) <= _MAX_TOKEN_BYTES and all(ord(character) >= 32 for character in token)

    def _open_lock(self) -> int:
        lock_path = self.path.with_name(self.path.name + ".lock")
        ensure_private_directory(
            lock_path.parent,
            tighten_existing=self._managed,
            require_safe_existing=not self._managed,
        )
        with _private_parent(
            lock_path,
            tighten=self._managed,
            require_safe_parent=not self._managed,
        ) as (target, parent, name):
            expected = _require_private_leaf(target, parent, name)
            fd = _open_or_create(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, parent)
            try:
                opened = os.fstat(fd)
                _require_opened_leaf(target, expected, opened)
                _require_leaf_identity(target, parent, name, opened)
                if opened.st_uid != os.getuid():
                    raise OSError("unsafe hook dedupe lock")
                _fchmod_if_needed(fd, 0o600, opened)
                return fd
            except BaseException:
                os.close(fd)
                raise

    @contextmanager
    def _locked(self):
        fd = self._open_lock()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            held = os.fstat(fd)
            current = self.path.with_name(self.path.name + ".lock").lstat()
            if (held.st_dev, held.st_ino) != (current.st_dev, current.st_ino):
                raise OSError("hook dedupe lock changed while waiting")
            yield
        finally:
            os.close(fd)

    def _remember(self, tokens: list[str], token: str) -> None:
        if token in tokens:
            tokens.remove(token)
        tokens.append(token)
        if len(tokens) > self.max_tokens:
            del tokens[:-self.max_tokens]

    def _read_locked(self):
        try:
            info = self.path.lstat()
            if info.st_uid != os.getuid():
                raise OSError("unsafe hook dedupe state file")
            if info.st_size > _MAX_STATE_BYTES:
                return [], None
            raw = read_private_text(
                self.path, max_bytes=_MAX_STATE_BYTES, tighten=False, errors="surrogateescape",
            )
        except (FileNotFoundError, UnicodeError):
            return [], None
        document = _decode_window(raw)
        if document.get("version") != _STATE_VERSION:
            return [], None
        tokens: list[str] = []
        values = document.get("tokens")
        if isinstance(values, list):
            for token in values:
                if self._valid_token(token):
                    self._remember(tokens, token)
        cursor = document.get("log_cursor")
        if isinstance(cursor, list) and len(cursor) == 3 and all(type(n) is int and n >= 0 for n in cursor):
            return tokens, tuple(cursor)
        return tokens, None

    def _log_cursor(self) -> tuple[int, int, int] | None:
        if self._log_path is not None:
            try:
                info = self._log_path.lstat()
            except FileNotFoundError:
                return None
            return info.st_dev, info.st_ino, info.st_size
        return None

    def _recover_locked(self, tokens, cursor):
        at = self._log_cursor()
        if at is None or at == cursor:
            return at
        try:
            text, at = read_private_log_slice(
                self._log_path, cursor=cursor, max_bytes=RECOVERY_READ_BYTES,
                tighten_parent=self._managed, require_safe_parent=not self._managed, sync_read=True,
            )
        except FileNotFoundError:
            return None
        from .hook import _refresh_hint_for_record
        from .provider_adapters import NormalizedProviderRecord, normalized_provider_record_from_payload

        new_log = cursor is None or cursor[:2] != at[:2] or cursor[2] > at[2]
        anchor = tokens[-1] if new_log and tokens else None
        suffix = []
        for line in text.splitlines():
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    continue
                if (
                    anchor is not None and row.get("event_token") == anchor
                    and type(normalized_provider_record_from_payload(row)) is NormalizedProviderRecord
                ):
                    # The legacy checkpoint already covers this prefix.
                    suffix.clear()
                    continue
            except (ValueError, TypeError, RecursionError):
                continue
            suffix.append(row)
        recovered = []
        for row in suffix:
            try:
                record = normalized_provider_record_from_payload(row)
                if type(record) is NormalizedProviderRecord:
                    # The minimized row already carries the token that was
                    # synced. Inert rows still need their derived token.
                    recovered.append(record.event_token.value)
                    continue
                hint = _refresh_hint_for_record(record.source_key.provider_id, record) if record else None
            except (ValueError, TypeError, RecursionError):
                continue
            if hint is not None:
                recovered.append(hint.event_token.value)
        # A baseline JSON file has no cursor. Its newest token marks the
        # existing prefix when it still appears in the bounded log tail.
        if anchor in recovered:
            recovered = recovered[len(recovered) - recovered[::-1].index(anchor):]
        for token in recovered:
            self._remember(tokens, token)
        return at

    def _write_locked(self, tokens, cursor) -> None:
        document = {"version": _STATE_VERSION, "tokens": tokens}
        if cursor is not None:
            document["log_cursor"] = cursor
        payload = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(payload) > _MAX_STATE_BYTES:
            raise OSError("hook dedupe state exceeds size limit")
        atomic_private_write(
            self.path,
            payload,
            tighten_parent=self._managed,
            require_safe_parent=not self._managed,
            durable_directory=self._durable_directory,
            durable_file=self._durable_directory or cursor is None,
        )

    def _prepare_append_locked(self, tokens, cursor) -> None:
        pass

    def _finish_locked(self, tokens, cursor, recovered_cursor, count) -> None:
        self._write_locked(tokens, cursor)

    def compact(self, callback: Callable[[], bool]) -> bool:
        with self._locked():
            tokens, cursor = self._read_locked()
            self._recover_locked(tokens, cursor)
            if not callback():
                return False
            self._write_locked(tokens, self._log_cursor())
            return True

    def run_batch(
        self, event_tokens: tuple[str, ...], callback: Callable[[tuple[int, ...]], object],
    ) -> tuple[int, ...]:
        if not any(self._valid_token(token) for token in event_tokens):
            return ()
        with self._locked():
            tokens, saved_cursor = self._read_locked()
            cursor = self._recover_locked(tokens, saved_cursor)
            recovered_cursor = cursor
            original_tokens = tokens.copy()
            accepted = []
            for index, token in enumerate(event_tokens):
                if self._valid_token(token) and token not in tokens:
                    accepted.append(index)
                    self._remember(tokens, token)
            indices = tuple(accepted)
            if indices:
                self._prepare_append_locked(original_tokens, cursor)
                callback(indices)
                cursor = self._log_cursor()
            if indices or cursor != saved_cursor:
                try:
                    self._finish_locked(tokens, cursor, recovered_cursor, len(indices))
                except OSError:
                    # Once the log is synced it is the source of the window.
                    # Losing the cache write must not suppress the live hint.
                    if cursor is None or (indices and cursor == recovered_cursor):
                        raise
            return indices

    def run_once(self, event_token: str, callback: Callable[[], object]) -> bool:
        if not self._valid_token(event_token):
            return False
        if not callable(callback):
            raise TypeError("callback must be callable")
        return bool(self.run_batch((event_token,), lambda _indices: callback()))

    def write_lock(self):
        """Serialize changes to a hook log with the normal append path."""
        return self._locked()

    def accept(self, event_token: str) -> bool:
        return self.run_once(event_token, lambda: None)

    def tokens(self) -> tuple[str, ...]:
        if not self.path.exists() and self._log_cursor() is None:
            return ()
        with self._locked():
            tokens, cursor = self._read_locked()
            self._recover_locked(tokens, cursor)
            return tuple(tokens)


class ResidentHookDeduplicator(HookEventDeduplicator):
    """Keep the hot token window in memory. Replay the synced log after a cut."""

    _durable_directory = False

    def __init__(self, path: Path, *, max_tokens: int = 128) -> None:
        super().__init__(path, max_tokens=max_tokens)
        self._mutex = threading.Lock()
        self._lock_fd: int | None = None
        self._lock_identity: tuple[int, int] | None = None
        self._cached: tuple[list[str], tuple[int, int, int] | None] | None = None
        self._published_cursor: tuple[int, int, int] | None = None
        self._signature: tuple[int, ...] | None = None
        self._pending_tokens = 0
        self._dirty = False

    def _checkpoint_signature(self) -> tuple[int, ...] | None:
        try:
            st = self.path.lstat()
        except FileNotFoundError:
            return None
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns

    def _named_lock_identity(self) -> tuple[int, int] | None:
        try:
            st = self.path.with_name(self.path.name + ".lock").lstat()
        except FileNotFoundError:
            return None
        return st.st_dev, st.st_ino

    @contextmanager
    def _locked(self):
        with self._mutex:
            if not self._managed and self._lock_fd is not None:
                try:
                    parent_info = self.path.parent.lstat()
                    _require_owner_writable_directory(self.path.parent, parent_info)
                except OSError:
                    os.close(self._lock_fd)
                    self._lock_fd = None
                    raise
            if self._lock_fd is not None and self._named_lock_identity() != self._lock_identity:
                os.close(self._lock_fd)
                self._lock_fd = None
            if self._lock_fd is None:
                self._lock_fd = self._open_lock()
                st = os.fstat(self._lock_fd)
                self._lock_identity = st.st_dev, st.st_ino
            fcntl.flock(self._lock_fd, fcntl.LOCK_EX)
            try:
                if self._named_lock_identity() != self._lock_identity:
                    raise OSError("hook dedupe lock changed while waiting")
                yield
            finally:
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)

    def _read_locked(self):
        signature = self._checkpoint_signature()
        if self._cached is None or signature != self._signature:
            self._cached = super()._read_locked()
            self._published_cursor = self._cached[1]
            self._signature = signature
            self._pending_tokens = 0
            self._dirty = False
        tokens, cursor = self._cached
        return tokens.copy(), cursor

    def _write_locked(self, tokens, cursor) -> None:
        super()._write_locked(tokens, cursor)
        self._signature = self._checkpoint_signature()
        self._cached = tokens, cursor
        self._published_cursor = cursor
        self._pending_tokens = 0
        self._dirty = False

    def _pending_bytes(self, cursor) -> int:
        if cursor is None:
            return 0
        if self._published_cursor is None or cursor[:2] != self._published_cursor[:2]:
            return cursor[2]
        return cursor[2] - self._published_cursor[2]

    def _prepare_append_locked(self, tokens, cursor) -> None:
        # Stop accumulating an uncheckpointed delta if publication failed.
        # A group carries at most half the recovery reader's byte window.
        if self._dirty and self._pending_bytes(cursor) >= CHECKPOINT_MAX_PENDING_BYTES:
            self._write_locked(tokens, cursor)

    def _finish_locked(self, tokens, cursor, recovered_cursor, count) -> None:
        if cursor is None or (count and cursor == recovered_cursor):
            self._write_locked(tokens, cursor)
            return
        self._cached = tokens, cursor
        self._dirty = True
        self._pending_tokens += count
        rotated = recovered_cursor is not None and cursor[:2] != recovered_cursor[:2]
        if rotated or self._pending_tokens >= _CHECKPOINT_TOKENS or self._pending_bytes(cursor) >= CHECKPOINT_MAX_PENDING_BYTES:
            self._write_locked(tokens, cursor)

    def _flush_locked(self):
        tokens, cursor = self._read_locked()
        if self._dirty:
            self._write_locked(tokens, self._recover_locked(tokens, cursor))

    def flush(self) -> None:
        if not self._dirty:
            return
        with self._locked():
            self._flush_locked()

    def close(self) -> None:
        try:
            self.flush()
        finally:
            with self._mutex:
                if self._lock_fd is not None:
                    os.close(self._lock_fd)
                    self._lock_fd = None


class ResidentDeduplicators:
    """Share per-provider hooks dedupe configuration within the daemon."""

    def __init__(self, *, max_tokens: int = 128) -> None:
        self._max_tokens = max_tokens
        self._lock = threading.Lock()
        self._by_path: dict[Path, ResidentHookDeduplicator] = {}

    def __call__(self, path: Path) -> ResidentHookDeduplicator:
        key = Path(path).expanduser()
        with self._lock:
            deduplicator = self._by_path.get(key)
            if deduplicator is None:
                deduplicator = ResidentHookDeduplicator(key, max_tokens=self._max_tokens)
                self._by_path[key] = deduplicator
            return deduplicator

    def flush(self) -> None:
        with self._lock:
            members = tuple(self._by_path.values())
        for deduplicator in members:
            try:
                deduplicator.flush()
            except OSError:
                pass  # The synced log still covers the pending checkpoint.

    def close(self) -> None:
        with self._lock:
            members = tuple(self._by_path.values())
            self._by_path.clear()
        for deduplicator in members:
            try:
                deduplicator.close()
            except OSError:
                pass


__all__ = ["HookEventDeduplicator", "ResidentDeduplicators", "ResidentHookDeduplicator"]
