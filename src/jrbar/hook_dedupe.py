"""Cross-process duplicate suppression for normalized provider hook events."""

from __future__ import annotations

import fcntl
import json
import os
import threading
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from .audit import TRIM_THRESHOLD_BYTES
from .private_io import (
    _fchmod_if_needed,
    _private_parent,
    _require_leaf_identity,
    _require_opened_leaf,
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

    @contextmanager
    def _locked(self):
        # Renaming the JSON must never replace the inode other writers lock.
        lock_path = self.path.with_name(self.path.name + ".lock")
        ensure_private_directory(lock_path.parent, tighten_existing=self._managed)
        with _private_parent(lock_path, tighten=self._managed) as (target, parent, name):
            expected = _require_private_leaf(target, parent, name)
            fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
            try:
                opened = os.fstat(fd)
                _require_opened_leaf(target, expected, opened)
                if opened.st_uid != os.getuid():
                    raise OSError("unsafe hook dedupe lock")
                _fchmod_if_needed(fd, 0o600, opened)
                fcntl.flock(fd, fcntl.LOCK_EX)
                _require_leaf_identity(target, parent, name, opened)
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
                self._log_path, cursor=cursor, max_bytes=TRIM_THRESHOLD_BYTES,
                tighten_parent=self._managed, sync_read=True,
            )
        except FileNotFoundError:
            return None
        from .hook import _refresh_hint_for_record
        from .provider_adapters import normalized_provider_record_from_payload

        recovered = []
        for line in text.splitlines():
            try:
                record = normalized_provider_record_from_payload(json.loads(line))
                hint = _refresh_hint_for_record(record.source_key.provider_id, record) if record else None
            except (ValueError, TypeError, RecursionError):
                continue
            if hint is not None:
                recovered.append(hint.event_token.value)
        # A baseline JSON file has no cursor. Its newest token marks the
        # existing prefix when it still appears in the bounded log tail.
        if (cursor is None or cursor[:2] != at[:2]) and tokens and tokens[-1] in recovered:
            recovered = recovered[len(recovered) - recovered[::-1].index(tokens[-1]):]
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
            self.path, payload, tighten_parent=self._managed, durable_directory=self._durable_directory,
            durable_file=self._durable_directory or cursor is None,
        )

    def run_batch(
        self, event_tokens: tuple[str, ...], callback: Callable[[tuple[int, ...]], object],
    ) -> tuple[int, ...]:
        if not any(self._valid_token(token) for token in event_tokens):
            return ()
        with self._locked():
            tokens, saved_cursor = self._read_locked()
            cursor = self._recover_locked(tokens, saved_cursor)
            recovered_cursor = cursor
            accepted = []
            for index, token in enumerate(event_tokens):
                if self._valid_token(token) and token not in tokens:
                    accepted.append(index)
                    self._remember(tokens, token)
            indices = tuple(accepted)
            if indices:
                callback(indices)
                cursor = self._log_cursor()
            if indices or cursor != saved_cursor:
                try:
                    self._write_locked(tokens, cursor)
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
    """The provider log can recover a checkpoint lost on restart."""

    _durable_directory = False

    def close(self) -> None:
        """No file descriptors are retained between batches."""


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

    def close(self) -> None:
        with self._lock:
            self._by_path.clear()


__all__ = ["HookEventDeduplicator", "ResidentDeduplicators", "ResidentHookDeduplicator"]
