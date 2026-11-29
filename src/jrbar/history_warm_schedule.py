"""Plan history warm scans from file changes and a recovery deadline."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from .file_tree_watch import FileTreeWatch
from .settings_watch import SettingsWatcher

HISTORY_RECONCILE_SECONDS = 900.0


def _leaf_stamp(path: Path):
    if path.name != "config.toml":
        return path.is_dir()
    try:
        info = path.stat()
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size
    except OSError:
        return None


class HistoryWarmSchedule:
    """A stable minute leaves the inventory and database alone."""

    def __init__(self, *, clock=time.monotonic, watch_factory=FileTreeWatch,
                 ancestor_factory=SettingsWatcher):
        self._clock = clock
        self._watch_factory = watch_factory
        self._watch = None
        self._watch_failed = False
        self._ancestor_factory = ancestor_factory
        self._ancestor_watch = None
        self._watched_leaves = {}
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
        # An extra home can be on a slow volume. Probe paths before taking
        # the lock that shutdown needs to close the native stream.
        resolved = {provider: tuple(path if path.name == "config.toml" else path.resolve() for path in paths)
                    for provider, paths in roots.items()}
        directories = set()
        leaves = {}
        for paths in resolved.values():
            for path in paths:
                stamp = _leaf_stamp(path)
                if stamp is True:
                    directories.add(path)
                else:
                    leaves[path] = stamp
        with self._watch_lifecycle:
            if self._closed:
                return
            self._close_watch()
            with self._lock:
                self._dirty.update(provider for provider in resolved if resolved[provider] != self._resolved.get(provider))
                self._dirty.intersection_update(resolved)
                self._resolved = resolved
                self._lost = False
            self._watched_leaves = leaves
            self._watch_failed = False
            if directories:
                try:
                    self._watch = self._watch_factory(sorted(directories), self.changed)
                except (OSError, AttributeError, ValueError):
                    self._watch_failed = True
            if leaves:
                # The vnode watch only observes a parent directory itself.
                # Tick filters its hints to the exact leaf and re-arms the
                # recursive stream when a transcript directory appears.
                self._ancestor_watch = self._ancestor_factory(tuple(leaves), clock=self._clock)

    def tick(self, roots, *, hour, warm) -> None:
        now = self._clock()
        reconcile = now >= self._next_reconcile
        with self._lock:
            lost = self._lost
        leaf_changes = set()
        ancestor = self._ancestor_watch
        if ancestor is not None and ancestor.changed(now=now):
            leaf_changes = {path for path, stamp in self._watched_leaves.items()
                            if _leaf_stamp(path) != stamp}
        if roots != self._configured or lost or reconcile or leaf_changes:
            self._rearm(roots)
            self._configured = dict(roots)
        if reconcile:
            self._next_reconcile = now + HISTORY_RECONCILE_SECONDS
        with self._lock:
            if self._closed:
                return
            if reconcile or self._watch_failed or hour != self._hour:
                self._dirty.update(roots)
            self._dirty.update(provider for provider, paths in self._resolved.items()
                               if leaf_changes.intersection(paths))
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
        ancestor, self._ancestor_watch = self._ancestor_watch, None
        if ancestor is not None:
            ancestor.close()
        watch, self._watch = self._watch, None
        if watch is not None:
            watch.close()
