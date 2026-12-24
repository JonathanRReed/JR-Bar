"""Plan history warm scans from file changes and a recovery deadline."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from .file_tree_watch import FileTreeWatch
from .settings_watch import SettingsWatcher

#: Nobody is waiting for this pass: a usage view starts its own scan.
HISTORY_WARM_SECONDS = 900.0
#: In case the watcher missed a change without saying so.
HISTORY_RECONCILE_SECONDS = 6 * 3600.0


def _leaf_stamp(path: Path):
    if path.name != "config.toml":
        return path.is_dir()
    try:
        info = path.stat()
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size
    except OSError:
        return None


class HistoryWarmSchedule:
    """Unchanged transcripts start no scan, however long that lasts."""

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
        self._next_warm = 0.0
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
                # Nothing watches while the stream is replaced.
                self._dirty.update(resolved)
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

    def tick(self, roots, *, warm, settled=()) -> tuple[str, ...]:
        """Start the scans that are due. ``settled`` providers finished their
        last one; returns those whose files have not changed since."""
        now = self._clock()
        reconcile = now >= self._next_reconcile
        with self._lock:
            lost = self._lost
        ancestor = self._ancestor_watch
        leaf_changed = ancestor is not None and ancestor.changed(now=now) and any(
            _leaf_stamp(path) != stamp for path, stamp in self._watched_leaves.items())
        added = roots.keys() - self._configured.keys()
        if roots != self._configured or lost or reconcile or leaf_changed:
            self._rearm(roots)
            self._configured = dict(roots)
        if reconcile:
            self._next_reconcile = now + HISTORY_RECONCILE_SECONDS
        with self._lock:
            if self._closed:
                return ()
            if self._watch_failed:
                self._dirty.update(roots)
            quiet = tuple(provider for provider in roots if provider in settled and provider not in self._dirty)
            due = now >= self._next_warm
            work = tuple(provider for provider in roots if provider not in quiet and (due or provider in added))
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
            if due and served:
                self._next_warm = now + HISTORY_WARM_SECONDS
        return quiet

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
