from __future__ import annotations

import ctypes
import os
import sys

import pytest

from jrbar import process_table as pt


def test_process_table_keeps_paths_terminals_and_precise_start_times():
    class Library:
        def proc_listallpids(self, buffer, size):
            if buffer is not None:
                buffer[0], buffer[1] = 42, 43
            return 2

        def proc_pidinfo(self, pid, flavor, arg, pointer, size):
            if pid == 43:
                return 0  # process exited while enumerating
            info = ctypes.cast(pointer, ctypes.POINTER(pt.BsdInfo)).contents
            info.pid, info.ppid, info.start_sec, info.start_usec = pid, 1, 123, 456789
            info.ttydev = 9
            return size

        def proc_pidpath(self, pid, buffer, size):
            buffer.value = b"/Applications/Synthetic Agent/agent"
            return len(buffer.value)

    table = pt.read_process_table(library=Library(), terminals={9: "/dev/ttys009"}, launch_reader=lambda _: None)
    assert set(table) == {42}
    assert table[42].command == "/Applications/Synthetic Agent/agent"
    assert table[42].started_at_epoch == 123.456789
    assert table[42].tty == "/dev/ttys009"


def test_a_known_process_keeps_its_paths_until_it_becomes_another_program():
    facts = {"ppid": 1, "start_sec": 123, "comm": b"zsh", "name": b"zsh", "flags": 0, "ttydev": 9, "status": 2}
    paths = []

    class Library:
        def proc_listallpids(self, buffer, size):
            if buffer is not None:
                buffer[0] = 42
            return 1

        def proc_pidinfo(self, pid, flavor, arg, pointer, size):
            info = ctypes.cast(pointer, ctypes.POINTER(pt.BsdInfo)).contents
            info.pid = pid
            for name, value in facts.items():
                setattr(info, name, value)
            return size

        def proc_pidpath(self, pid, buffer, size):
            paths.append(pid)
            buffer.value = b"/bin/" + facts["comm"]
            return len(buffer.value)

    def read(known):
        return pt.read_process_table(library=Library(), terminals={9: "/dev/ttys009"},
                                     launch_reader=lambda _: None, known=known)

    first = read({})
    assert len(paths) == 1
    # Its parent quit and it lost its terminal: same program, no new path read.
    facts.update(ppid=7, ttydev=0)
    second = read(first)
    assert len(paths) == 1 and second == read({})
    assert (second[42].ppid, second[42].tty, second[42].command) == (7, None, "/bin/zsh")
    # exec keeps the pid and the start time; a new process has another start.
    for change in ({"comm": b"node"}, {"name": b"agent"}, {"flags": 0x4000}, {"start_sec": 124}):
        before = len(paths)
        facts.update(change)
        again = read(second)
        assert len(paths) == before + 1 and again == read({})
        second = again
    facts["status"] = 5
    assert read(second) == {}


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin libproc")
def test_native_table_identifies_this_process_without_starting_a_child(monkeypatch):
    import subprocess

    def forbidden(*args, **kwargs):
        raise AssertionError("process discovery forked a child")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    table = pt.read_process_table()
    entry = table[os.getpid()]
    assert entry.ppid == os.getppid()
    assert entry.started_at_epoch > 0
    # A framework Python's bin/python3.12 re-executes Python.app, so the
    # image the kernel reports is the one dyld loaded, not sys.executable.
    size = ctypes.c_uint32(4096)
    image = ctypes.create_string_buffer(size.value)
    assert ctypes.CDLL(None)._NSGetExecutablePath(image, ctypes.byref(size)) == 0
    assert entry.executable == os.path.realpath(image.value.decode())
    assert entry.command == pt.launch_path(os.getpid())


def test_launch_path_uses_the_required_size_erases_the_buffer_and_handles_denial():
    import errno

    buffers = []
    def read(mib, count, buffer, size, *_):
        assert list(mib) == [1, 49, 42]
        if buffer is None:
            ctypes.cast(size, ctypes.POINTER(ctypes.c_size_t)).contents.value = 20_000
        else:
            assert len(buffer) == 20_000
            buffers.append(buffer)
            buffer.raw = b"\x01\0\0\0/opt/bin/claude\0".ljust(len(buffer), b"x")
        return 0

    assert pt.launch_path(42, sysctl=read) == "/opt/bin/claude"
    assert buffers[0].raw == b"\0" * 20_000

    def denied(*_):
        ctypes.set_errno(errno.EPERM)
        return -1

    assert pt.launch_path(42, sysctl=denied) is None

    def oversized(mib, count, buffer, size, *_):
        assert buffer is None
        ctypes.cast(size, ctypes.POINTER(ctypes.c_size_t)).contents.value = 1024 * 1024 + 1
        return 0

    assert pt.launch_path(42, sysctl=oversized) is None


def test_native_table_omits_zombies_but_keeps_inaccessible_pid_as_unknown():
    import errno

    class Library:
        denied = False
        def proc_listallpids(self, buffer, size):
            if buffer is not None:
                buffer[0] = 42
            return 1
        def proc_pidinfo(self, pid, flavor, arg, pointer, size):
            if self.denied:
                ctypes.set_errno(errno.EPERM)
                return 0
            info = ctypes.cast(pointer, ctypes.POINTER(pt.BsdInfo)).contents
            info.pid, info.status = pid, 5
            return size
        def proc_pidpath(self, *_):
            raise AssertionError("zombie must not be read as live")

    lib = Library()
    assert pt.read_process_table(library=lib, terminals={}) == {}
    lib.denied = True
    denied = pt.read_process_table(library=lib, terminals={})[42]
    assert denied.command == "" and denied.started_at_epoch is None
