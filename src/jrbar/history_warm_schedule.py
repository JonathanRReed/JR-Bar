"""Plan history warm scans from file changes and a recovery deadline."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from .file_tree_watch import FileTreeWatch

HISTORY_RECONCILE_SECONDS = 900.0


def _existing_directory(path: Path) -> Path:
    while not path.is_dir() and path != path.parent:
        path = path.parent
    return path


class HistoryWarmSchedule:
    """A stable minute leaves the inventory and database alone."""

    def __init__(self, *, clock=time.monotonic, watch_factory=FileTreeWatch):
        self._clock = clock
        self._watch_factory = watch_factory
        self._watch = None
        self._next_reconcile = 0.0
        self._configured = {}
        self._resolved = {}
        self._hour = None
        self._lock = threading.Lock()
        self._watch_lifecycle = threading.Lock()
        self._closed = False
        self._dirty = set()
        self._lost = False

    def changed(self, paths: tuple[Path, ...] | None) -> None:
        with self._lock:
            if self._closed:
                return
            if paths is None:
                self._dirty.update(self._resolved)
                self._lost = True
                return
            for provider, roots in self._resolved.items():
                if any(path.is_relative_to(root) or root.is_relative_to(path)
                       for path in paths for root in roots):
                    self._dirty.add(provider)

    def _rearm(self, roots) -> None:
        with self._watch_lifecycle:
            if self._closed:
                return
            self._close_watch()
            resolved = {provider: tuple(path.resolve() for path in paths) for provider, paths in roots.items()}
            with self._lock:
                self._dirty.update(provider for provider in resolved if resolved[provider] != self._resolved.get(provider))
                self._dirty.intersection_update(resolved)
                self._resolved = resolved
                self._lost = False
            directories = sorted({_existing_directory(path) for paths in resolved.values() for path in paths})
            if directories:
                try:
                    self._watch = self._watch_factory(directories, self.changed)
                except (OSError, AttributeError, ValueError):
                    pass  # Use the original periodic scan when a watch cannot start.

    def tick(self, roots, *, hour, warm) -> None:
        now = self._clock()
        reconcile = now >= self._next_reconcile
        with self._lock:
            lost = self._lost
        if roots != self._configured or lost or reconcile:
            self._rearm(roots)
            self._configured = dict(roots)
        if reconcile:
            self._next_reconcile = now + HISTORY_RECONCILE_SECONDS
        with self._lock:
            if self._closed:
                return
            if reconcile or self._watch is None or hour != self._hour:
                self._dirty.update(roots)
            self._hour = hour
            work = tuple(provider for provider in roots if provider in self._dirty)
            self._dirty.difference_update(work)
        if work:
            served = ()
            try:
                served = warm(work, force=True)
            finally:
                # An in-flight scan may have started before the file changed.
                # Keep its dirty hint until a new scan takes it.
                with self._lock:
                    self._dirty.update(set(work) - set(served))

    def close(self) -> None:
        with self._watch_lifecycle:
            self._closed = True
            self._close_watch()

    def _close_watch(self) -> None:
        watch, self._watch = self._watch, None
        if watch is not None:
            watch.close()
