"""Open JR-Bar again after it crashes.

The daemon is the app's child, so it learns at once when the app has gone.
``app.lock`` says how it went (docs/CORE-PROTOCOL.md, "When the app
crashes"): the app writes ``quitting`` before any quit, update or install, so
a free lock that still says ``running`` means a crash.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from .private_io import atomic_private_write

LOCK_NAME = "app.lock"
HISTORY_NAME = "app-reopens.json"
#: Reopened this many times inside the window, the next crash is left closed.
REOPEN_LIMIT = 3
REOPEN_WINDOW_SECONDS = 600.0


def app_crashed(state_dir: Path) -> bool:
    """Whether the app died without quitting, on a Mac where the person asked
    for JR-Bar to be kept running. False while any copy holds the lock."""
    try:
        with open(state_dir / LOCK_NAME, "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            words = lock.read(128).split()
    except OSError:
        return False
    return len(words) == 3 and words[0] == b"running" and words[2] == b"reopen"


def enclosing_app(executable: str) -> Path | None:
    """The JR-Bar.app this daemon ships in, or None in a source checkout."""
    parents = Path(executable).parents
    if len(parents) < 6 or parents[2].name != "jrbar-core.app" or parents[5].suffix != ".app":
        return None
    return parents[5] if parents[5].is_dir() else None


def open_app(app: Path) -> None:
    """Through Launch Services, as Finder does, with none of the daemon's own
    environment: ``open`` hands its environment to the app."""
    keep = ("HOME", "USER", "LOGNAME", "TMPDIR")
    environment = {name: os.environ[name] for name in keep if name in os.environ}
    environment["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    subprocess.Popen(
        ["/usr/bin/open", "-g", str(app)], env=environment, start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def tell_kept_crashing() -> None:
    """A plain macOS alert: it needs no permission and outlives this process."""
    from CoreFoundation import CFUserNotificationDisplayNotice, kCFUserNotificationCautionAlertLevel

    CFUserNotificationDisplayNotice(
        0, kCFUserNotificationCautionAlertLevel, None, None, None, "JR-Bar keeps crashing",
        "It crashed several times in a few minutes, so it is staying closed. Open JR-Bar to try again.", "OK",
    )


def _history(path: Path, now: float) -> list[float]:
    try:
        times = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return []
    if not isinstance(times, list):
        return []
    return [at for at in times if type(at) in (int, float) and 0 <= now - at < REOPEN_WINDOW_SECONDS]


def reopen_after_crash(
    state_dir: Path,
    now: float,
    *,
    app: Path | None = None,
    opener: Callable[[Path], None] = open_app,
    tell: Callable[[], None] = tell_kept_crashing,
) -> str | None:
    """Open the app again, or say once that it kept crashing. Returns the log
    line, or None when there was nothing to do."""
    app = app or enclosing_app(sys.executable)
    if app is None or not app_crashed(state_dir):
        return None
    path = state_dir / HISTORY_NAME
    recent = _history(path, now)
    stay_closed = len(recent) >= REOPEN_LIMIT
    # Written first: a reopen that is not counted could loop for ever. Telling
    # the person starts a new count, so opening JR-Bar by hand is a fresh try.
    atomic_private_write(path, json.dumps([] if stay_closed else [*recent, now]).encode())
    if stay_closed:
        tell()
        return "JR-Bar kept crashing; leaving it closed"
    opener(app)
    return f"JR-Bar crashed; opening it again ({len(recent) + 1} of {REOPEN_LIMIT})"
