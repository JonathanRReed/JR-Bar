"""Read file and directory change hints from macOS FSEvents."""

from __future__ import annotations

import ctypes as c
import os
import sys
import threading
from collections.abc import Callable, Iterable
from functools import lru_cache
from pathlib import Path

_POINTER = c.c_void_p
_CALLBACK = c.CFUNCTYPE(None, _POINTER, _POINTER, c.c_size_t, c.POINTER(c.c_char_p),
                        c.POINTER(c.c_uint32), _POINTER)
_DRAIN = c.CFUNCTYPE(None, _POINTER)(lambda _: None)
# MustScanSubDirs, UserDropped, KernelDropped, EventIdsWrapped, RootChanged.
_RESCAN = 0x2F
_WATCH_ROOT = 0x04
_FILE_EVENTS = 0x10
_UNMOUNT = 0x80


def _bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = list(arguments)
    return function


@lru_cache(maxsize=1)
def _bindings():
    fs = c.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
    cf = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    dispatch = c.CDLL("/usr/lib/system/libdispatch.dylib")
    _bind(fs, "FSEventStreamCreate", _POINTER, _POINTER, _CALLBACK, _POINTER, _POINTER,
          c.c_uint64, c.c_double, c.c_uint32)
    _bind(fs, "FSEventStreamSetDispatchQueue", None, _POINTER, _POINTER)
    _bind(fs, "FSEventStreamStart", c.c_bool, _POINTER)
    _bind(fs, "FSEventStreamFlushSync", None, _POINTER)
    for name in ("FSEventStreamStop", "FSEventStreamInvalidate", "FSEventStreamRelease"):
        _bind(fs, name, None, _POINTER)
    _bind(cf, "CFArrayCreate", _POINTER, _POINTER, c.POINTER(_POINTER), c.c_long, _POINTER)
    _bind(cf, "CFStringCreateWithFileSystemRepresentation", _POINTER, _POINTER, c.c_char_p)
    _bind(cf, "CFRelease", None, _POINTER)
    _bind(dispatch, "dispatch_queue_create", _POINTER, c.c_char_p, _POINTER)
    _bind(dispatch, "dispatch_sync_f", None, _POINTER, _POINTER, type(_DRAIN))
    _bind(dispatch, "dispatch_release", None, _POINTER)
    return fs, cf, dispatch


class FileTreeWatch:
    """Report path hints. None means the watched tree needs reconciliation."""

    def __init__(
        self, directories: Iterable[Path], changed: Callable[[tuple[Path, ...] | None], None] | None,
        *, on_unmount: Callable[[tuple[Path, ...]], None] | None = None,
    ):
        if sys.platform != "darwin":
            raise OSError("FSEvents is unavailable")
        fs, cf, dispatch = _bindings()
        self._fs = fs
        self._dispatch = dispatch
        self._stream = None
        self._queue = None
        self._started = False
        self._close_lock = threading.Lock()
        self._closing = False

        @_CALLBACK
        def receive(_stream, _context, count, paths, flags, _ids):
            if self._closing:
                return
            if on_unmount is not None:
                unmounted = tuple(
                    Path(os.fsdecode(paths[i])) for i in range(count) if flags[i] & _UNMOUNT and paths[i]
                )
                if unmounted:
                    on_unmount(unmounted)
            if changed is not None:
                if any(flags[i] & _RESCAN for i in range(count)):
                    changed(None)
                else:
                    changed(tuple(Path(os.fsdecode(paths[i])) for i in range(count) if paths[i]))

        self._receive = receive
        strings = []
        paths = None
        try:
            for directory in directories:
                value = cf.CFStringCreateWithFileSystemRepresentation(None, os.fsencode(directory))
                if not value:
                    raise OSError("Could not encode an FSEvents directory")
                strings.append(value)
            callbacks = c.addressof(c.c_byte.in_dll(cf, "kCFTypeArrayCallBacks"))
            paths = cf.CFArrayCreate(None, (_POINTER * len(strings))(*strings), len(strings), callbacks)
            if not paths:
                raise OSError("Could not build the FSEvents directory array")
            self._queue = dispatch.dispatch_queue_create(b"devin.jrbar.file-tree", None)
            if not self._queue:
                raise OSError("Could not create the FSEvents queue")
            flags = _WATCH_ROOT | (_FILE_EVENTS if changed is not None else 0)
            self._stream = fs.FSEventStreamCreate(None, receive, None, paths, 2**64 - 1, 0.5, flags)
            if not self._stream:
                raise OSError("Could not create the FSEvents stream")
            fs.FSEventStreamSetDispatchQueue(self._stream, self._queue)
            self._started = fs.FSEventStreamStart(self._stream)
            if not self._started:
                raise OSError("Could not start the FSEvents stream")
        except BaseException:
            self.close()
            raise
        finally:
            if paths:
                cf.CFRelease(paths)
            for value in strings:
                cf.CFRelease(value)

    def flush(self) -> None:
        with self._close_lock:
            if self._stream and self._started:
                self._fs.FSEventStreamFlushSync(self._stream)

    def close(self) -> None:
        """Synchronously drain callbacks. Call from outside the callback queue."""
        with self._close_lock:
            self._closing = True
            stream, self._stream = self._stream, None
            queue, self._queue = self._queue, None
            if stream:
                if self._started:
                    self._fs.FSEventStreamStop(stream)
                self._fs.FSEventStreamInvalidate(stream)
                # Keep the ctypes callback alive until the serial queue has
                # finished with it, even if another caller is closing too.
                self._dispatch.dispatch_sync_f(queue, None, _DRAIN)
                self._fs.FSEventStreamRelease(stream)
            if queue:
                self._dispatch.dispatch_release(queue)
            self._receive = None
