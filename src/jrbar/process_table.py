"""Read macOS process identities through libproc without starting a child."""
from __future__ import annotations

import ctypes
import errno
import os
import stat
from dataclasses import replace
from functools import lru_cache
from types import MappingProxyType


class BsdInfo(ctypes.Structure):
    # sys/proc_info.h, PROC_PIDTBSDINFO. dev_t and uid_t are uint32 on Darwin.
    _fields_ = [(name, ctypes.c_uint32) for name in (
        "flags", "status", "xstatus", "pid", "ppid", "uid", "gid", "ruid",
        "rgid", "svuid", "svgid", "reserved",
    )] + [
        ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32),
        ("nfiles", ctypes.c_uint32), ("pgid", ctypes.c_uint32),
        ("jobc", ctypes.c_uint32), ("ttydev", ctypes.c_uint32),
        ("tpgid", ctypes.c_uint32), ("nice", ctypes.c_int32),
        ("start_sec", ctypes.c_uint64), ("start_usec", ctypes.c_uint64),
    ]


@lru_cache(maxsize=1)
def _library():
    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    library.proc_listallpids.argtypes = [ctypes.c_void_p, ctypes.c_int]
    library.proc_listallpids.restype = ctypes.c_int
    library.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    library.proc_pidinfo.restype = ctypes.c_int
    library.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    library.proc_pidpath.restype = ctypes.c_int
    return library


def identity(pid: int, *, library=None) -> BsdInfo | None:
    lib = _library() if library is None else library
    info = BsdInfo()
    size = ctypes.sizeof(info)
    if lib.proc_pidinfo(pid, 3, 0, ctypes.byref(info), size) != size:
        return None
    return info


@lru_cache(maxsize=1)
def _sysctl():
    call = ctypes.CDLL(None, use_errno=True).sysctl
    call.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                     ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
    call.restype = ctypes.c_int
    return call


def launch_path(pid: int, *, sysctl=None) -> str | None:
    # Darwin returns the TOP of the argument area for a short buffer, which
    # can omit the launch path. Query its size before reading, then decode
    # only the saved path and erase the transient argument/environment area.
    call = _sysctl() if sysctl is None else sysctl
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t()
    if call(mib, 3, None, ctypes.byref(size), None, 0) != 0 or not 4 < size.value <= 1024 * 1024:
        return None
    buffer = ctypes.create_string_buffer(size.value)
    try:
        if call(mib, 3, buffer, ctypes.byref(size), None, 0) != 0:
            return None
        if not 4 < size.value <= len(buffer):
            return None
        raw = ctypes.string_at(ctypes.addressof(buffer) + 4, min(4096, size.value - 4))
        end = raw.find(b"\0")
        return os.fsdecode(raw[:end]) if end > 0 else None
    finally:
        ctypes.memset(buffer, 0, len(buffer))



def _terminals() -> dict[int, str]:
    result = {}
    with os.scandir("/dev") as entries:
        for entry in entries:
            if entry.name == "console" or entry.name.startswith("tty"):
                try:
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISCHR(info.st_mode):
                        result[info.st_rdev] = entry.path
                except OSError:
                    continue
    return result


def _image(info: BsdInfo) -> tuple[bytes, bytes, int]:
    return info.comm, info.name, info.flags & 0x4000  # PROC_FLAG_EXEC


def read_process_entry(pid: int, *, library=None, terminals=None, launch_reader=launch_path):
    """Read one process without enumerating or holding up other hooks."""
    from .process_registry import ProcessEntry

    lib = _library() if library is None else library
    ctypes.set_errno(0)
    info = identity(pid, library=lib)
    if info is None and ctypes.get_errno() in (errno.EPERM, errno.EACCES):
        return ProcessEntry(pid, 0, None, "")
    if info is None or info.pid != pid or info.status == 5:
        return None
    path = ctypes.create_string_buffer(4096)
    path_size = lib.proc_pidpath(pid, path, len(path))
    executable = os.fsdecode(path.value) if path_size > 0 else None
    command = launch_reader(pid) or executable or os.fsdecode(info.comm)
    # Do not join the first owner's parent or start time to a recycled PID.
    ctypes.set_errno(0)
    after = identity(pid, library=lib)
    if after is None and ctypes.get_errno() in (errno.EPERM, errno.EACCES):
        return ProcessEntry(pid, 0, None, "")
    if after is None or (after.start_sec, after.start_usec) != (info.start_sec, info.start_usec):
        return None
    started = info.start_sec + info.start_usec / 1_000_000
    return ProcessEntry(
        pid, info.ppid, started, command,
        terminals.get(info.ttydev) if terminals is not None else None,
        executable, start_is_exact=True, image=_image(info),
    )


def read_process_table(*, library=None, terminals=None, launch_reader=launch_path, known=MappingProxyType({})) -> dict:
    """Every process. The paths of one still running the same program as in
    ``known``, an earlier table, are taken from there: they are most of the cost."""
    lib = _library() if library is None else library
    # The process count may grow between calls. Retry a full buffer rather
    # than silently publishing a truncated table as proof of process death.
    count = lib.proc_listallpids(None, 0)
    if count <= 0:
        return {}
    for _ in range(3):
        capacity = count + max(64, count // 4)
        pids = (ctypes.c_int * capacity)()
        count = lib.proc_listallpids(pids, ctypes.sizeof(pids))
        if count <= 0:
            return {}
        if count < capacity:
            break
    else:
        return {}
    ttys = _terminals() if terminals is None else terminals
    table = {}
    for pid in pids[:count]:
        if pid <= 0:
            continue
        entry = known.get(pid)
        info = identity(pid, library=lib) if entry is not None and entry.executable else None
        if (info is not None and entry.image == _image(info) and info.pid == pid and info.status != 5
                and entry.started_at_epoch == info.start_sec + info.start_usec / 1_000_000):
            table[pid] = replace(entry, ppid=info.ppid, tty=ttys.get(info.ttydev))
            continue
        entry = read_process_entry(pid, library=lib, terminals=ttys, launch_reader=launch_reader)
        if entry is not None:
            table[pid] = entry
    return table
