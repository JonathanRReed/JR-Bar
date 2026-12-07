"""The process a "while this runs" keep-awake hold waits on.

``jrbar awake -- swift test`` and ``jrbar awake --pid 4242`` hold the Mac
awake until one process exits. Two facts about that process matter: who it
is (its pid and when it started, so a pid the system hands to someone else
after a restart is never mistaken for it) and its short name ("swift"),
which is all a surface ever shows. Never its arguments: a command line can
carry a token.

The exit is learnt from the kernel, not by asking again and again: one
``kqueue`` ``NOTE_EXIT`` watch on a thread of its own, woken once when the
process ends, or by a pipe when the hold changes first.
"""

from __future__ import annotations

import ctypes
import os
import select
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .native_libproc import read_bsd_info

#: The longest name a surface shows for the process.
MAX_PROCESS_LABEL_LENGTH = 32
MAX_SESSION_EXIT_WATCHES = 256
# Darwin sys/event.h and sys/mount.h. Python's select omits these names.
_EVFILT_FS = -9
_MOUNT_CHANGES = 0x0008 | 0x0010


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    """One running process: its pid, when it started (microseconds since
    the epoch) and its short name."""

    pid: int
    started: int
    name: str


def valid_pid(value: object) -> bool:
    """A pid a hold may wait on: a positive int, never the kernel or launchd."""
    return type(value) is int and 1 < value <= 0x7FFFFFFF


def process_label(value: object) -> str | None:
    """A process's short name as a surface may show it: the last path
    component, trimmed, printable, at most 32 characters, and nothing that
    reads like an argument or an assignment. None when ``value`` is not one."""
    if type(value) is not str:
        return None
    text = os.path.basename(value.strip()).strip()
    if (
        not text
        or len(text) > MAX_PROCESS_LABEL_LENGTH
        or not text.isprintable()
        or text.startswith("-")
        or "=" in text
    ):
        return None
    return text


def read_identity(pid: int) -> ProcessIdentity | None:
    """Who ``pid`` is right now, from ``proc_pidinfo``; None when no such
    process runs (or the system will not say)."""
    if not valid_pid(pid):
        return None
    try:
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        info = read_bsd_info(libproc, pid)
        if info is None:
            return None
    except (AttributeError, OSError, ValueError):
        return None
    raw = info.pbi_name or info.pbi_comm
    name = process_label(raw.decode("utf-8", "replace")) or "a process"
    started = int(info.pbi_start_tvsec) * 1_000_000 + int(info.pbi_start_tvusec)
    return ProcessIdentity(pid=pid, started=started, name=name)


class ProcessExitWatch:
    """One ``NOTE_EXIT`` watch. ``on_exit`` runs once, on the watch's own
    thread, when the process ends -- at once when it has already gone.
    ``cancel()`` wakes the thread through a pipe; it then ends without
    calling ``on_exit``. Nothing here ticks: the thread sleeps in the
    kernel until one of the two things happens."""

    def __init__(
        self,
        pid: int,
        on_exit: Callable[[], None],
        *,
        start: bool = True,
        expected_started: int | None = None,
        identity_reader: Callable[[int], ProcessIdentity | None] = read_identity,
        on_unavailable: Callable[[], None] | None = None,
    ) -> None:
        self.pid = pid
        self._on_exit = on_exit
        self._expected_started = expected_started
        self._identity_reader = identity_reader
        self._on_unavailable = on_unavailable
        self._cancelled = threading.Event()
        self._fired = threading.Event()
        self._wake_read, self._wake_write = os.pipe()
        # The pipe closes when the thread ends; a cancel after that must
        # never write to a descriptor number the process has reused.
        self._pipe_lock = threading.Lock()
        self._pipe_open = True
        self._thread = threading.Thread(target=self._run, name="JRBarProcessExitWatch", daemon=True)
        self._started = start
        if start:
            try:
                self._thread.start()
            except BaseException:
                self._close_pipe()
                raise

    @property
    def fired(self) -> bool:
        return self._fired.is_set()

    def wait_fired(self, timeout: float) -> bool:
        """For tests: wait at most ``timeout`` for the exit to be heard."""
        return self._fired.wait(timeout)

    def cancel(self) -> None:
        if self._cancelled.is_set():
            return
        self._cancelled.set()
        if not self._started:
            self._close_pipe()
            return
        with self._pipe_lock:
            if not self._pipe_open:
                return
            try:
                os.write(self._wake_write, b"x")
            except OSError:
                pass

    def _fire(self) -> None:
        if self._cancelled.is_set() or self._fired.is_set():
            return
        self._fired.set()
        try:
            self._on_exit()
        except Exception:
            pass

    def _run(self) -> None:
        queue = None
        try:
            queue = select.kqueue()
            watch = select.kevent(
                self.pid,
                filter=select.KQ_FILTER_PROC,
                flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                fflags=select.KQ_NOTE_EXIT,
            )
            wake = select.kevent(
                self._wake_read,
                filter=select.KQ_FILTER_READ,
                flags=select.KQ_EV_ADD,
            )
            try:
                queue.control([watch], 0, 0)
            except ProcessLookupError:
                # Gone before the watch could start: that is the exit.
                self._fire()
                return
            queue.control([wake], 0, 0)
            if self._expected_started is not None:
                identity = self._identity_reader(self.pid)
                if identity is None:
                    raise OSError("Process identity unavailable after arming exit watch")
                if identity.started != self._expected_started:
                    self._fire()
                    return
            while not self._cancelled.is_set():
                events = queue.control(None, 2, None)
                if any(event.filter == select.KQ_FILTER_PROC for event in events):
                    self._fire()
                    return
        except (OSError, AttributeError, ValueError):
            # A watch the kernel refused is not an exit; the hold keeps its
            # own 24-hour bound.
            if self._on_unavailable is not None and not self._cancelled.is_set():
                self._on_unavailable()
            return
        finally:
            if queue is not None:
                queue.close()
            self._close_pipe()

    def _close_pipe(self) -> None:
        with self._pipe_lock:
            if not self._pipe_open:
                return
            self._pipe_open = False
            for descriptor in (self._wake_read, self._wake_write):
                try:
                    os.close(descriptor)
                except OSError:
                    pass


class ProcessExitSet:
    """One blocking kqueue for session exits and volume mount edges."""

    def __init__(self, on_exit: Callable[[], None], *, identity_reader=read_identity) -> None:
        self._queue = select.kqueue()
        self._lock = threading.Lock()
        self._closed = False
        self._watches: dict[int, int] = {}
        self._read_identity = identity_reader
        self._on_exit = on_exit
        self._on_mount = None
        descriptors = ()
        try:
            descriptors = os.pipe()
            self._read, self._write = descriptors
            wake = select.kevent(self._read, filter=select.KQ_FILTER_READ, flags=select.KQ_EV_ADD)
            self._queue.control([wake], 0, 0)
            self._thread = threading.Thread(target=self._run, name="JRBarSessionExitWatch", daemon=True)
            self._thread.start()
        except BaseException:
            self._queue.close()
            for descriptor in descriptors:
                os.close(descriptor)
            raise

    def _remove(self, pid: int) -> None:
        event = select.kevent(pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_DELETE)
        try:
            self._queue.control([event], 0, 0)
        except OSError:
            pass  # A delivered one-shot event has already removed its entry.
        self._watches.pop(pid, None)

    def update(self, processes: Mapping[int, int]) -> None:
        """Watch exact start identities. An unwatchable PID keeps discovery."""
        desired = dict(sorted(processes.items())[:MAX_SESSION_EXIT_WATCHES])
        disappeared = False
        with self._lock:
            if self._closed:
                return
            for pid, started in tuple(self._watches.items()):
                if desired.get(pid) != started:
                    self._remove(pid)
            for pid, started in desired.items():
                if pid in self._watches:
                    continue
                event = select.kevent(
                    pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                    fflags=select.KQ_NOTE_EXIT, udata=started,
                )
                try:
                    self._queue.control([event], 0, 0)
                except ProcessLookupError:
                    disappeared = True
                    continue
                except OSError:
                    continue
                identity = self._read_identity(pid)
                if identity is None or identity.started != started:
                    self._remove(pid)
                    disappeared = disappeared or identity is not None
                    continue
                self._watches[pid] = started
        if disappeared:
            self._on_exit()

    def _consume(self, events) -> bool:
        changed = False
        with self._lock:
            if self._closed:
                return False
            for event in events:
                if (event.filter == select.KQ_FILTER_PROC and event.ident in self._watches
                        and self._watches[event.ident] == event.udata):
                    self._watches.pop(event.ident)
                    changed = True
        return changed

    @property
    def alive(self) -> bool:
        with self._lock:
            return not self._closed

    @property
    def watching_mounts(self) -> bool:
        with self._lock:
            return not self._closed and self._on_mount is not None

    def watch_mounts(self, callback: Callable[[], None] | None) -> bool:
        with self._lock:
            if self._closed:
                return False
            if callback is None and self._on_mount is None:
                return False
            flags = select.KQ_EV_DELETE if callback is None else select.KQ_EV_ADD | select.KQ_EV_CLEAR
            try:
                event = select.kevent(0, filter=_EVFILT_FS, flags=flags, fflags=_MOUNT_CHANGES)
                self._queue.control([event], 0, 0)
            except OSError:
                self._on_mount = None
                return False
            self._on_mount = callback
            return callback is not None

    def _mount_callback(self, events):
        if not any(event.filter == _EVFILT_FS and event.fflags & _MOUNT_CHANGES for event in events):
            return None
        with self._lock:
            return self._on_mount if not self._closed else None

    def _run(self) -> None:
        try:
            while True:
                events = self._queue.control(None, MAX_SESSION_EXIT_WATCHES + 1, None)
                if any(event.filter == select.KQ_FILTER_READ for event in events):
                    return
                if self._consume(events):
                    self._on_exit()
                callback = self._mount_callback(events)
                if callback is not None:
                    callback()
        except OSError:
            with self._lock:
                callback = self._on_mount if not self._closed else None
                self._on_mount = None
            if callback is not None:
                callback()
        finally:
            with self._lock:
                self._closed = True
                self._queue.close()
                os.close(self._read)
                os.close(self._write)

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                os.write(self._write, b"x")


__all__ = [
    "MAX_PROCESS_LABEL_LENGTH",
    "ProcessExitSet",
    "ProcessExitWatch",
    "ProcessIdentity",
    "process_label",
    "read_identity",
    "valid_pid",
]
