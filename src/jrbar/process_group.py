"""Stop a child and everything it started."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from typing import Final

#: About how long a program that cannot end yet may hold up the caller.
_LIMIT_SECONDS: Final = 0.1


def kill_group(process: subprocess.Popen) -> None:
    """End ``process``, which leads its own group, and the whole group.

    One KILL misses a program that a shell is just starting, and nothing
    would ever stop that one. So KILL is sent until macOS finds nobody alive
    in the group, which takes a few milliseconds.

    Once the child has been collected, its number can belong to a stranger.
    ``Popen`` collects it under ``_waitpid_lock``, also from another thread, so
    the lock is held here. Another thread may wait with a timeout only: a wait
    without one keeps the lock until the child ends by itself.
    """
    with process._waitpid_lock:
        if process.returncode is not None:
            return
        end = time.monotonic() + _LIMIT_SECONDS
        try:
            os.killpg(process.pid, signal.SIGKILL)
            while time.monotonic() < end:
                time.sleep(0.001)
                os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # Nobody alive is left: only ended children, or none.
