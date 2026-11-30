"""Run CoreFoundation sources without an AppKit application."""
import ctypes as c
import os
import signal

_FD_CALLBACK = c.CFUNCTYPE(None, c.c_void_p, c.c_ulong, c.c_void_p)


class WakeSource:
    """Let Python's serial loop wait on native sources and its own wake fd."""

    def __init__(self):
        lib = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self.lib = lib
        pointer = c.c_void_p
        for name, result, arguments in (
            ("CFRunLoopGetCurrent", pointer, []),
            ("CFFileDescriptorCreate", pointer, [pointer, c.c_int, c.c_bool, _FD_CALLBACK, pointer]),
            ("CFFileDescriptorCreateRunLoopSource", pointer, [pointer, pointer, c.c_long]),
            ("CFFileDescriptorEnableCallBacks", None, [pointer, c.c_ulong]),
            ("CFFileDescriptorInvalidate", None, [pointer]),
            ("CFRunLoopAddSource", None, [pointer, pointer, pointer]),
            ("CFRunLoopRemoveSource", None, [pointer, pointer, pointer]),
            ("CFRunLoopRunInMode", c.c_int, [pointer, c.c_double, c.c_bool]),
            ("CFRelease", None, [pointer]),
        ):
            function = getattr(lib, name)
            function.restype, function.argtypes = result, arguments
        self.mode = pointer.in_dll(lib, "kCFRunLoopDefaultMode").value
        self.loop = lib.CFRunLoopGetCurrent()
        self.handle = self.source = None
        self.read_fd, self.write_fd = os.pipe()
        self.signal_fd = False
        self.callback = _FD_CALLBACK(self._drain)
        try:
            os.set_blocking(self.read_fd, False)
            os.set_blocking(self.write_fd, False)
            previous = signal.set_wakeup_fd(self.write_fd, warn_on_full_buffer=False)
            if previous != -1:
                signal.set_wakeup_fd(previous)
                raise OSError("a signal wakeup source is already installed")
            self.signal_fd = True
            self.handle = lib.CFFileDescriptorCreate(None, self.read_fd, False, self.callback, None)
            if self.handle:
                self.source = lib.CFFileDescriptorCreateRunLoopSource(None, self.handle, 0)
            if not self.source:
                raise OSError("CoreFoundation wake source unavailable")
            lib.CFRunLoopAddSource(self.loop, self.source, self.mode)
            lib.CFFileDescriptorEnableCallBacks(self.handle, 1)
        except BaseException:
            self.close()
            raise

    def _drain(self, handle, _kind, _context):
        try:
            os.read(self.read_fd, 65536)
        except BlockingIOError:
            pass
        finally:
            self.lib.CFFileDescriptorEnableCallBacks(handle, 1)

    def wake(self):
        try:
            os.write(self.write_fd, b"\0")
        except BlockingIOError:
            pass

    def wait(self, delay):
        self.lib.CFRunLoopRunInMode(self.mode, 86400.0 if delay is None else delay, True)

    def close(self):
        if self.signal_fd:
            signal.set_wakeup_fd(-1)
            self.signal_fd = False
        if self.source:
            self.lib.CFRunLoopRemoveSource(self.loop, self.source, self.mode)
            self.lib.CFRelease(self.source)
            self.source = None
        if self.handle:
            self.lib.CFFileDescriptorInvalidate(self.handle)
            self.lib.CFRelease(self.handle)
            self.handle = None
        if self.read_fd is not None:
            os.close(self.read_fd)
            os.close(self.write_fd)
            self.read_fd = self.write_fd = None


@c.CFUNCTYPE(None, c.c_void_p, c.c_void_p)
def _keepalive(_timer, _context):
    pass


class Pump:
    def __init__(self):
        lib = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self.lib = lib
        lib.CFRunLoopGetCurrent.restype = c.c_void_p
        lib.CFAbsoluteTimeGetCurrent.restype = c.c_double
        lib.CFRunLoopTimerCreate.argtypes = [c.c_void_p, c.c_double, c.c_double, c.c_ulong, c.c_long, c.c_void_p, c.c_void_p]
        lib.CFRunLoopTimerCreate.restype = c.c_void_p
        lib.CFRunLoopAddTimer.argtypes = [c.c_void_p, c.c_void_p, c.c_void_p]
        lib.CFRunLoopRunInMode.argtypes = [c.c_void_p, c.c_double, c.c_bool]
        lib.CFRunLoopRunInMode.restype = c.c_int
        lib.CFRunLoopTimerInvalidate.argtypes = [c.c_void_p]
        lib.CFRelease.argtypes = [c.c_void_p]
        self.mode = c.c_void_p.in_dll(lib, "kCFRunLoopDefaultMode").value
        self.loop = lib.CFRunLoopGetCurrent()
        self.timer = lib.CFRunLoopTimerCreate(None, lib.CFAbsoluteTimeGetCurrent() + 3600, 3600, 0, 0, _keepalive, None)
        if not self.timer:
            raise OSError("CoreFoundation keepalive unavailable")
        lib.CFRunLoopAddTimer(self.loop, self.timer, self.mode)

    def run(self, seconds):
        self.lib.CFRunLoopRunInMode(self.mode, float(seconds), False)

    def close(self):
        if self.timer:
            self.lib.CFRunLoopTimerInvalidate(self.timer)
            self.lib.CFRelease(self.timer)
            self.timer = None
