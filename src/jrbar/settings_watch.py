"""Watch settings files and their directories for edits and replacement."""
from __future__ import annotations

import os
import select
import threading
import time
from pathlib import Path

SAFETY_POLL_SECONDS = 30.0


class SettingsWatcher:
    def __init__(self, paths, *, clock=time.monotonic, start=True, on_change=None):
        self.paths = tuple(Path(path) for path in paths)
        self._clock = clock
        self._on_change = on_change
        self._change_lock = threading.Lock()
        self._dirty = threading.Event()
        self._dirty.set()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._next_poll = 0.0
        self._queue = None
        self._thread = None
        if start and hasattr(select, "kqueue"):
            self._thread = threading.Thread(target=self._run, name="JRBarSettingsWatch", daemon=True)
            self._thread.start()

    def changed(self, *, now=None):
        at = self._clock() if now is None else now
        with self._change_lock:
            if not self._dirty.is_set() and at < self._next_poll:
                return False
            self._dirty.clear()
            self._next_poll = at + SAFETY_POLL_SECONDS
            return True

    def _mark_dirty(self):
        with self._change_lock:
            already_dirty = self._dirty.is_set()
            self._dirty.set()
        if not already_dirty and not self._stop.is_set() and self._on_change is not None:
            self._on_change()

    def close(self):
        self._stop.set()
        queue = self._queue
        if queue is not None:
            try:
                queue.close()
            except OSError:
                pass

    def _run(self):
        descriptors = {}
        queue = select.kqueue()
        self._queue = queue
        try:
            pending_change = False
            while not self._stop.is_set():
                paths = {path for path in self.paths if path.is_file()}
                for path in self.paths:
                    parent = path.parent
                    while not parent.exists() and parent != parent.parent:
                        parent = parent.parent
                    paths.add(parent)
                for path in descriptors.keys() - paths:
                    os.close(descriptors.pop(path))
                for path in paths:
                    fd = descriptors.get(path)
                    if fd is not None:
                        try:
                            named, opened = path.stat(), os.fstat(fd)
                            if (named.st_dev, named.st_ino) == (opened.st_dev, opened.st_ino):
                                continue
                        except OSError:
                            pass
                        os.close(descriptors.pop(path))
                    fd = None
                    try:
                        fd = os.open(path, os.O_EVTONLY)
                        event = select.kevent(
                            fd, filter=select.KQ_FILTER_VNODE,
                            flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                            fflags=(select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND |
                                    select.KQ_NOTE_RENAME | select.KQ_NOTE_DELETE | select.KQ_NOTE_ATTRIB),
                        )
                        queue.control([event], 0, 0)
                    except OSError:
                        if fd is not None:
                            os.close(fd)
                        continue
                    descriptors[path] = fd
                self._ready.set()
                # Re-arm the new inode before asking the daemon to reload it.
                if pending_change:
                    self._mark_dirty()
                pending_change = bool(queue.control(None, max(1, len(descriptors)), SAFETY_POLL_SECONDS))
        except (OSError, ValueError):
            self._mark_dirty()  # the slow poll still recovers a lost watch
        finally:
            self._queue = None
            for fd in descriptors.values():
                os.close(fd)
            try:
                queue.close()
            except OSError:
                pass
