"""Read AppleSmartBattery's property table without starting ioreg."""

from __future__ import annotations

import ctypes as c
import plistlib
from functools import lru_cache
from typing import Any

_BINARY_PLIST = 200
_MAX_PLIST_BYTES = 1024 * 1024


@lru_cache(maxsize=1)
def _libraries():
    io = c.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
    cf = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    pointer = c.c_void_p
    io.IOServiceNameMatching.argtypes = [c.c_char_p]
    io.IOServiceNameMatching.restype = pointer
    io.IOServiceGetMatchingService.argtypes = [c.c_uint32, pointer]
    io.IOServiceGetMatchingService.restype = c.c_uint32
    io.IORegistryEntryCreateCFProperties.argtypes = [c.c_uint32, c.POINTER(pointer), pointer, c.c_uint32]
    io.IORegistryEntryCreateCFProperties.restype = c.c_int
    io.IOObjectRelease.argtypes = [c.c_uint32]
    io.IOObjectRelease.restype = c.c_int
    cf.CFPropertyListCreateData.argtypes = [pointer, pointer, c.c_long, c.c_ulong, c.POINTER(pointer)]
    cf.CFPropertyListCreateData.restype = pointer
    cf.CFDataGetLength.argtypes = [pointer]
    cf.CFDataGetLength.restype = c.c_long
    cf.CFDataGetBytePtr.argtypes = [pointer]
    cf.CFDataGetBytePtr.restype = pointer
    cf.CFRelease.argtypes = [pointer]
    cf.CFRelease.restype = None
    return io, cf


def smart_battery_properties() -> dict[str, Any] | None:
    """Return the same registry properties as ioreg -n AppleSmartBattery."""
    io, cf = _libraries()
    matching = io.IOServiceNameMatching(b"AppleSmartBattery")
    if not matching:
        return None
    entry = io.IOServiceGetMatchingService(0, matching)
    if not entry:
        # IOKit succeeded and confirmed no AppleSmartBattery exists (desktop Mac).
        return {}
    props = c.c_void_p()
    try:
        result = io.IORegistryEntryCreateCFProperties(entry, c.byref(props), None, 0)
        if result != 0 or not props.value:
            return None
        data = cf.CFPropertyListCreateData(None, props, _BINARY_PLIST, 0, None)
        if not data:
            return None
        try:
            length = cf.CFDataGetLength(data)
            address = cf.CFDataGetBytePtr(data)
            if not address or not 0 < length <= _MAX_PLIST_BYTES:
                return None
            document = plistlib.loads(c.string_at(address, length))
            return document if isinstance(document, dict) else None
        finally:
            cf.CFRelease(data)
    finally:
        if props.value:
            cf.CFRelease(props)
        io.IOObjectRelease(entry)
