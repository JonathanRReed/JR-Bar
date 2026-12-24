"""No light is written while the Mac sleeps, or before a drive answers after it.

A write made as the Mac goes to sleep can be lost: the SD slot loses power
with the bytes still on their way. macOS keeps believing in them, and the next
write that moves the file's blocks can then lock up its FAT driver, and Finder
with it (inteliwear/sidepulse issue 118). So:

* from the sleep notice until the wake notice every device write is refused;
* after the wake, each drive has to answer one small read first. The read runs
  on a thread of its own and is waited on briefly, never on the main thread. A
  drive that is slow is written at the next retry after it answers, and a dead
  one is never written.

A wake notice that never comes (the app can quit between the two) must not
leave the lights dark, so the refusal ends by itself after a few awake minutes.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final

#: How long a writer waits for a drive's first answer after a wake.
ANSWER_SECONDS: Final = 2.0
#: ``time.monotonic`` stands still while the Mac sleeps, so this counts only
#: time spent awake (or in a dark wake) without having heard of the wake.
MISSED_WAKE_SECONDS: Final = 300.0

_LOCK = threading.Lock()
_asleep_at: float | None = None
#: Moves at every sleep and wake; 0 until the first one.
_epoch = 0
#: The epoch each drive last answered in.
_answered: dict[str, int] = {}


class DeviceAsleepError(OSError):
    """A write that has to wait. An ``OSError`` like an unmounted volume, so
    every caller that copes with a missing device copes with this and retries."""


def note_sleep(*, clock: Callable[[], float] = time.monotonic) -> None:
    global _asleep_at, _epoch
    with _LOCK:
        now = clock()
        # A sleep whose wake was missed has run out and makes room for this one.
        if _asleep_at is None or now - _asleep_at >= MISSED_WAKE_SECONDS:
            _asleep_at = now
            _epoch += 1


def note_wake() -> None:
    global _asleep_at, _epoch
    with _LOCK:
        _asleep_at = None
        _epoch += 1


def asleep(*, clock: Callable[[], float] = time.monotonic) -> bool:
    with _LOCK:
        return _asleep_at is not None and clock() - _asleep_at < MISSED_WAKE_SECONDS


def answered(root: Path) -> bool:
    """Whether this drive may be written now, without asking it."""
    if asleep():
        return False
    with _LOCK:
        return _epoch == 0 or _answered.get(str(root)) == _epoch


def require_awake(
    root: Path,
    *,
    reader: Callable[[Path], object] | None = None,
    timeout: float = ANSWER_SECONDS,
) -> None:
    """Return when ``root`` may be written; raise ``DeviceAsleepError`` if not."""
    if asleep():
        raise DeviceAsleepError("the Mac is asleep")
    if answered(root):
        return
    # Imported here: device_clock leads back to device_writer.
    from . import device_clock

    read = reader or device_clock.fresh_read_bytes
    epoch = _epoch

    def ask() -> None:
        try:
            read(root / device_clock.STATUS_FILE_NAME)
        except FileNotFoundError:
            pass  # The drive answered: there is no such file on it.
        with _LOCK:
            _answered[str(root)] = epoch

    on_main = threading.current_thread() is threading.main_thread()
    device_clock.bounded(f"wake:{root}", ask, timeout=0.0 if on_main else timeout)
    if not answered(root):
        raise DeviceAsleepError(f"{root.name} has not answered since the Mac woke")


def reset() -> None:
    """Forget every sleep and wake (tests)."""
    global _asleep_at, _epoch
    with _LOCK:
        _asleep_at, _epoch = None, 0
        _answered.clear()
