"""Where a live session is drawn, and how to put it in front of the owner.

Opening a live CLI session used to launch ``cd <cwd> && claude --resume
<id>`` in whatever terminal was frontmost: a second process on the same
session, in a new window, while the real one kept running somewhere else.
A live session already has a window. This module finds it and raises it:

* a pane inside tmux -- ``tmux list-panes -a`` names every pane's tty, so
  the session's own tty picks the pane, and ``select-window`` /
  ``select-pane`` put it in front of the client attached to it;
* a Terminal.app or iTerm2 tab -- both name each tab's tty over Apple
  events, so the tab is selected by the session's tty exactly;
* a Ghostty terminal -- Ghostty 1.3 names each terminal surface's id and
  working directory over Apple events and can ``focus`` one. The surface
  recorded when the session started wins; otherwise the one terminal in the
  session's working directory, or the one whose title carries the
  session's name. Two candidates and no record is a tie, and a tie is never
  guessed: Ghostty is brought forward and the reply says so;
* any other host (kitty, WezTerm, Warp, an IDE's terminal) -- the app.

``--resume`` stays the path for a session that has ended. A session that is
running where JR-Bar cannot find it refuses instead of starting a second
copy of itself.

The Ghostty surface is recorded at SessionStart (``SurfaceRecorder``): the
terminal the owner just typed the command into is the focused terminal of
Ghostty's front window, in the session's working directory. That probe is
an Apple event, so it runs only when macOS already allows JR-Bar to send
Ghostty Apple events -- asked with ``AEDeterminePermissionToAutomateTarget``
and ``askUserIfNeeded`` false. Starting an agent never raises a permission
prompt; the first explicit open does, where the owner can see why.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

GHOSTTY_BUNDLE_ID: Final = "com.mitchellh.ghostty"
TERMINAL_BUNDLE_ID: Final = "com.apple.Terminal"
ITERM_BUNDLE_ID: Final = "com.googlecode.iterm2"
#: A session hosted by its provider's own desktop app is opened by that
#: app's deep link (session_actions.py), not raised as a terminal.
APP_HOSTED_BUNDLE_IDS: Final = frozenset(
    {"com.anthropic.claudefordesktop", "com.openai.codex"}
)
SCRIPT_TIMEOUT_SECONDS: Final = 3.0
TMUX_TIMEOUT_SECONDS: Final = 2.0
MAX_ANCESTRY_DEPTH: Final = 12
MAX_RECORDED_SURFACES: Final = 256
#: How stale a recorded surface may be before it is dropped on load.
RECORDED_SURFACE_TTL_SECONDS: Final = 14 * 24 * 3600.0
SURFACES_FILE_NAME: Final = "session-surfaces.json"
_TMUX_CANDIDATES: Final = ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/usr/bin/tmux")
_TTY: Final = re.compile(r"^/dev/tty[A-Za-z0-9]{1,16}$")
_SEP: Final = "\t"


# --- scripts (every argument arrives as argv, never spliced into source) ------

_TERMINAL_RAISE_BY_TTY: Final = """
on run argv
  set target to item 1 of argv
  tell application id "com.apple.Terminal"
    repeat with w in windows
      repeat with t in tabs of w
        if tty of t is target then
          set selected tab of w to t
          set index of w to 1
          activate
          return "tab"
        end if
      end repeat
    end repeat
  end tell
  return "missing"
end run
"""

_ITERM_RAISE_BY_TTY: Final = """
on run argv
  set target to item 1 of argv
  tell application id "com.googlecode.iterm2"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          if tty of s is target then
            select w
            tell t to select
            tell s to select
            activate
            return "tab"
          end if
        end repeat
      end repeat
    end repeat
  end tell
  return "missing"
end run
"""

# ``tab`` is a class in Ghostty's dictionary, so the separators are made
# outside its tell block.
_GHOSTTY_LIST_TERMINALS: Final = """
set sep to character id 9
set eol to character id 10
set out to ""
tell application id "com.mitchellh.ghostty"
  repeat with t in terminals
    set wd to ""
    try
      set wd to (working directory of t) as text
    end try
    set nm to ""
    try
      set nm to (name of t) as text
    end try
    set out to out & ((id of t) as text) & sep & wd & sep & nm & eol
  end repeat
end tell
return out
"""

_GHOSTTY_FOCUS: Final = """
on run argv
  set target to item 1 of argv
  tell application id "com.mitchellh.ghostty"
    repeat with t in terminals
      if ((id of t) as text) is target then
        focus t
        activate
        return "terminal"
      end if
    end repeat
  end tell
  return "missing"
end run
"""

# A new tab in Ghostty's front window (a new window when it has none), in the
# session's directory, with the resume command typed into the owner's own
# shell -- so the shell, its environment and its history are the usual ones
# and the tab stays open when the agent exits.
_GHOSTTY_NEW_TAB: Final = """
on run argv
  set wd to item 1 of argv
  set typed to item 2 of argv
  tell application id "com.mitchellh.ghostty"
    set cfg to {initial working directory:wd, initial input:typed}
    if (count of windows) > 0 then
      new tab in front window with configuration cfg
    else
      new window with configuration cfg
    end if
    activate
  end tell
  return "tab"
end run
"""

_GHOSTTY_FOCUSED_TERMINAL: Final = """
set sep to character id 9
tell application id "com.mitchellh.ghostty"
  set t to focused terminal of selected tab of front window
  set wd to ""
  try
    set wd to (working directory of t) as text
  end try
  return ((id of t) as text) & sep & wd
end tell
"""


@dataclass(frozen=True, slots=True)
class SessionHost:
    """What the process table says about where a session's CLI runs."""

    pid: int | None
    tty: str | None
    app_name: str | None
    bundle_id: str | None
    in_tmux: bool = False


def host_from_ancestry(pid: object, table: Mapping[int, Any]) -> tuple[str | None, str | None, bool]:
    """``(app name, bundle id, inside tmux)`` from the session's ancestry.

    The walk starts at the PARENT: the CLI's own executable is named after
    its provider (``codex``), which reads as that provider's desktop app.
    A tmux server on the way means the terminal around it is tmux's client,
    not an ancestor, so the walk stops there.
    """
    from .core_projection import terminal_from_command

    if type(pid) is not int or pid <= 1:
        return None, None, False
    entry = table.get(pid)
    current = getattr(entry, "ppid", None)
    for _ in range(MAX_ANCESTRY_DEPTH):
        if type(current) is not int or current <= 1:
            break
        entry = table.get(current)
        if entry is None:
            break
        command = getattr(entry, "command", "") or ""
        if Path(command.strip()).name.lower() == "tmux":
            return None, None, True
        match = terminal_from_command(command)
        if match is not None:
            return match[0], match[1], False
        current = getattr(entry, "ppid", None)
    return None, None, False


def _ancestry_in_table(pid: object, table: Mapping[int, Any]) -> bool:
    """Whether ``pid`` and each of its ancestors up to launchd are in ``table``."""
    if type(pid) is not int or pid <= 1:
        return True
    current: object = pid
    for _ in range(MAX_ANCESTRY_DEPTH + 1):
        entry = table.get(current)  # type: ignore[call-overload]
        if entry is None:
            return False
        current = getattr(entry, "ppid", None)
        if type(current) is not int or current <= 1:
            return True
    return True


def process_table_holding(
    pid: object,
    process_table: Callable[[], Mapping[int, Any]] | None = None,
    *,
    after_record: bool = False,
) -> Mapping[int, Any]:
    """The process table, with ``pid``'s whole ancestry in it while it runs.

    The shared table is cached for ``TABLE_CACHE_SECONDS`` and the liveness
    sweep keeps it warm, so an agent started a second ago -- the one a
    SessionStart names, a session the owner has just opened -- is missing
    from it, and a walk that stops there finds no terminal at all. A walk
    that falls off the table reads it once more, uncached."""

    def load(fresh: bool) -> Mapping[int, Any]:
        try:
            if process_table is not None:
                return process_table()
            from .process_registry import list_processes

            return list_processes(fresh=True) if fresh else list_processes()
        except Exception:
            return {}

    table = load(after_record)
    if _ancestry_in_table(pid, table):
        return table
    return load(True)


@dataclass(frozen=True, slots=True)
class GhosttyTerminal:
    id: str
    working_directory: str | None
    name: str | None


def parse_ghostty_terminals(text: object) -> tuple[GhosttyTerminal, ...]:
    if type(text) is not str:
        return ()
    terminals: list[GhosttyTerminal] = []
    for line in text.splitlines():
        parts = line.split(_SEP)
        if len(parts) < 3 or not parts[0].strip():
            continue
        working_directory = parts[1].strip() or None
        name = _SEP.join(parts[2:]).strip() or None
        terminals.append(GhosttyTerminal(parts[0].strip(), working_directory, name))
    return tuple(terminals)


def _same_directory(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False
    left_path = left.rstrip("/") or "/"
    right_path = right.rstrip("/") or "/"
    if left_path == right_path:
        return True
    try:
        return os.path.realpath(left_path) == os.path.realpath(right_path)
    except (OSError, ValueError):
        return False


def choose_ghostty_terminal(
    terminals: Sequence[GhosttyTerminal],
    *,
    recorded_id: str | None,
    cwd: str | None,
    title: str | None,
) -> GhosttyTerminal | None:
    """The one terminal this session is in, or ``None`` for a tie or a miss.

    The surface recorded at SessionStart is the strongest evidence, while
    it is still in the session's directory (a terminal the session has left
    may be running something else by now); then the only terminal in the
    session's working directory; then, among several there, the only one
    whose title carries the session's name.
    """
    if recorded_id:
        for terminal in terminals:
            if terminal.id == recorded_id and (
                not cwd or not terminal.working_directory or _same_directory(terminal.working_directory, cwd)
            ):
                return terminal
    in_directory = [terminal for terminal in terminals if _same_directory(terminal.working_directory, cwd)]
    if len(in_directory) == 1:
        return in_directory[0]
    if title and len(title.strip()) >= 3:
        needle = title.strip().lower()
        pool = in_directory or list(terminals)
        named = [terminal for terminal in pool if terminal.name and needle in terminal.name.lower()]
        if len(named) == 1:
            return named[0]
    return None


def ghostty_focus_verdict(
    runner: SurfaceRunner,
    session_cwd: str,
    *,
    recorded_id: str | None = None,
    recorded_cwd: str | None = None,
) -> tuple[bool | None, str]:
    """Whether the focused terminal of Ghostty's front window is the
    session's own, and why.

    ``True`` needs positive evidence: the focused terminal IS the surface
    recorded when the session started (``recorded_id``), and it is still in
    the session's directory -- the process's live one, or ``recorded_cwd``,
    the one it started in, since an agent that moves itself into a worktree
    leaves its own terminal reporting the old one. A directory alone never
    proves it. Ghostty learns a terminal's directory from its shell and the
    agents report none, so a plain shell the owner opened in the agent's
    directory reads exactly like the agent's own terminal -- and a reply
    typed there runs as a shell command.

    ``(False, "other_surface")`` when the focused terminal is in neither
    directory, or when the recorded surface is still open and something
    else is focused; otherwise unknown (``focused_surface_unproven``): no
    record, a record Ghostty no longer lists, a terminal that names no
    directory."""
    code, output = runner.osascript(_GHOSTTY_FOCUSED_TERMINAL)
    if code != 0 or not output:
        return None, "focused_surface_unproven"
    focused_id, _sep, focused_cwd = output.partition(_SEP)
    focused_id = focused_id.strip()
    focused_cwd = focused_cwd.strip()
    if not focused_id or not focused_cwd:
        return None, "focused_surface_unproven"
    if not any(_same_directory(focused_cwd, directory) for directory in (session_cwd, recorded_cwd)):
        return False, "other_surface"
    if not recorded_id:
        return None, "focused_surface_unproven"
    if focused_id == recorded_id:
        return True, "recorded_surface"
    code, output = runner.osascript(_GHOSTTY_LIST_TERMINALS)
    if code == 0 and any(terminal.id == recorded_id for terminal in parse_ghostty_terminals(output)):
        return False, "other_surface"
    return None, "focused_surface_unproven"


@dataclass(frozen=True, slots=True)
class TmuxPane:
    session: str
    window: str
    pane: str

    @property
    def window_target(self) -> str:
        return f"{self.session}:{self.window}"

    @property
    def target(self) -> str:
        return f"{self.session}:{self.window}.{self.pane}"


def parse_tmux_pane_for_tty(text: object, tty: str | None) -> TmuxPane | None:
    """The pane whose tty is ``tty`` in ``list-panes -a`` output."""
    if type(text) is not str or not tty:
        return None
    for line in text.splitlines():
        parts = line.split(_SEP)
        if len(parts) == 4 and parts[0] == tty and all(parts[1:]):
            return TmuxPane(parts[1], parts[2], parts[3])
    return None


def tmux_clients(text: object) -> tuple[tuple[str, str], ...]:
    """``(client tty, attached session)`` rows from ``list-clients``."""
    if type(text) is not str:
        return ()
    rows = []
    for line in text.splitlines():
        parts = line.split(_SEP)
        if len(parts) == 2 and parts[0] and parts[1]:
            rows.append((parts[0], parts[1]))
    return tuple(rows)


class SurfaceRunner:
    """Every side effect this module has, so the plans above test without
    a terminal, tmux or Apple events."""

    def osascript(self, script: str, *arguments: str) -> tuple[int, str]:
        try:
            completed = subprocess.run(
                ["/usr/bin/osascript", "-e", script, *arguments],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=SCRIPT_TIMEOUT_SECONDS,
            )
        except Exception:
            return 1, ""
        return completed.returncode, completed.stdout.strip()

    def tmux(self, *arguments: str) -> tuple[int, str]:
        executable = next(
            (path for path in _TMUX_CANDIDATES if os.access(path, os.X_OK)),
            shutil.which("tmux"),
        )
        if executable is None:
            return 1, ""
        try:
            completed = subprocess.run(
                [executable, *arguments],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=TMUX_TIMEOUT_SECONDS,
            )
        except Exception:
            return 1, ""
        return completed.returncode, completed.stdout

    def activate(self, bundle_id: str) -> bool:
        from .answer_local import raise_application

        return raise_application(bundle_id, timeout_seconds=1.0)

    def launch_in_terminal(self, bundle_id: str, command: str) -> bool:
        """Run ``command`` in a new window of that terminal, through the
        reviewed launch plans the rest of the app uses. ``False`` when that
        terminal has no reviewed plan here (the plan fell back to another
        app): the caller's own ladder decides then."""
        from .status_bar_launch import resolve_terminal_launch, terminal_launch_arguments

        try:
            plan = resolve_terminal_launch(bundle_id)
            if plan.selected_bundle_identifier != bundle_id:
                return False
            subprocess.Popen(
                terminal_launch_arguments(plan, command),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            return False
        return True

    def frontmost_bundle(self) -> str | None:
        return self.frontmost_application()[0]

    def frontmost_application(self) -> tuple[str | None, int | None]:
        from .answer_local import frontmost_application

        return frontmost_application()

    def automation_permitted(self, bundle_id: str) -> bool | None:
        return automation_permitted(bundle_id)


def _fourcc(text: str) -> int:
    return int.from_bytes(text.encode("ascii"), "big")


class _AEDesc(ctypes.Structure):
    _fields_ = [("descriptorType", ctypes.c_uint32), ("dataHandle", ctypes.c_void_p)]


def automation_permitted(bundle_id: object) -> bool | None:
    """Whether macOS already lets this process send that app Apple events.

    Never prompts (``askUserIfNeeded`` is false). ``True`` granted,
    ``False`` denied, ``None`` not decided yet or the app is not running --
    the cases where an Apple event would either ask or fail.
    """
    if type(bundle_id) is not str or not bundle_id:
        return None
    try:
        services = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/CoreServices.framework/CoreServices"
        )
        create = services.AECreateDesc
        create.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_long, ctypes.POINTER(_AEDesc)]
        create.restype = ctypes.c_int16
        determine = services.AEDeterminePermissionToAutomateTarget
        determine.argtypes = [ctypes.POINTER(_AEDesc), ctypes.c_uint32, ctypes.c_uint32, ctypes.c_bool]
        determine.restype = ctypes.c_int32
        dispose = services.AEDisposeDesc
        dispose.argtypes = [ctypes.POINTER(_AEDesc)]
        dispose.restype = ctypes.c_int16
        data = bundle_id.encode("utf-8")
        desc = _AEDesc()
        if create(_fourcc("bund"), data, len(data), ctypes.byref(desc)) != 0:
            return None
        try:
            status = determine(ctypes.byref(desc), _fourcc("****"), _fourcc("****"), False)
        finally:
            dispose(ctypes.byref(desc))
    except Exception:
        return None
    if status == 0:
        return True
    if status == -1743:  # errAEEventNotPermitted
        return False
    return None  # -1744 would ask; -600 not running


@dataclass(frozen=True, slots=True)
class RaiseOutcome:
    """What an open did: ``pane``, ``tab``, ``terminal``, ``app`` or ``none``."""

    raised: str
    app_name: str | None = None
    bundle_id: str | None = None
    detail: str | None = None

    def document(self) -> dict[str, Any]:
        return {"raised": self.raised, "app": self.app_name, "bundle_id": self.bundle_id, "detail": self.detail}


def _app_name_for_bundle(bundle: str) -> str | None:
    from .core_projection import TERMINAL_APPS

    for name, known in TERMINAL_APPS.values():
        if known == bundle:
            return name
    return None


#: How many parents the "what was tried" line names before it stops.
_TRIED_CHAIN_LIMIT: Final = 6


def _ancestor_names(pid: object, table: Mapping[int, Any]) -> list[str]:
    """The executable names above ``pid``, nearest first, for the line that
    says what a failed look went through. Names only: no paths, no arguments."""
    names: list[str] = []
    current = getattr(table.get(pid), "ppid", None) if type(pid) is int else None
    seen: set[int] = set()
    for _ in range(MAX_ANCESTRY_DEPTH):
        if type(current) is not int or current <= 1 or current in seen:
            break
        seen.add(current)
        entry = table.get(current)
        if entry is None:
            break
        command = (getattr(entry, "command", "") or "").strip()
        name = Path(command).name if command else ""
        if name:
            names.append(name[:40])
        current = getattr(entry, "ppid", None)
    return names


def not_found_message(
    host: SessionHost | None,
    outcome: RaiseOutcome,
    table: Mapping[int, Any] | None = None,
) -> str:
    """The sentence for a live session JR-Bar could not bring forward: the
    app it looked for, what it tried, and that nothing new was started."""
    ending = " Nothing new was started."
    if outcome.detail == "no tmux pane has that tty" or (host is not None and host.in_tmux):
        where = f" (tty {host.tty})" if host is not None and host.tty else ""
        return (
            "That session is still running in tmux, but no tmux pane has its terminal"
            f"{where}. Is the pane still open?{ending}"
        )
    bundle = outcome.bundle_id or (host.bundle_id if host is not None else None)
    if bundle:
        app = outcome.app_name or (host.app_name if host is not None else None) or bundle
        return (
            f"That session is still running in {app} ({bundle}), but {app} did not come forward. "
            f"Is {app} still open?{ending}"
        )
    pid = host.pid if host is not None else None
    chain = _ancestor_names(pid, table or {})[:_TRIED_CHAIN_LIMIT]
    if chain:
        tried = f" It looked through: {' > '.join(chain)}."
    elif pid in (table or {}):
        tried = " The session's process has no parent but launchd."
    else:
        tried = " It could not read the session's process."
    return (
        "That session is still running, but JR-Bar found no terminal or app that hosts it, "
        f"so it has no window to bring forward.{tried}{ending}"
    )


def _raise_tab_by_tty(runner: SurfaceRunner, bundle_id: str, tty: str | None) -> bool:
    script = {TERMINAL_BUNDLE_ID: _TERMINAL_RAISE_BY_TTY, ITERM_BUNDLE_ID: _ITERM_RAISE_BY_TTY}.get(bundle_id)
    if script is None or not tty or not _TTY.match(tty):
        return False
    code, output = runner.osascript(script, tty)
    return code == 0 and output == "tab"


def _raise_ghostty(
    runner: SurfaceRunner,
    *,
    recorded_id: str | None,
    cwd: str | None,
    title: str | None,
) -> str | None:
    """The Ghostty terminal id that was focused, or ``None``."""
    code, output = runner.osascript(_GHOSTTY_LIST_TERMINALS)
    if code != 0:
        return None
    chosen = choose_ghostty_terminal(
        parse_ghostty_terminals(output), recorded_id=recorded_id, cwd=cwd, title=title
    )
    if chosen is None:
        return None
    code, output = runner.osascript(_GHOSTTY_FOCUS, chosen.id)
    return chosen.id if code == 0 and output == "terminal" else None


def _select_tmux_pane(runner: SurfaceRunner, tty: str | None) -> TmuxPane | None:
    code, output = runner.tmux(
        "list-panes", "-a", "-F", "#{pane_tty}\t#{session_name}\t#{window_index}\t#{pane_index}"
    )
    pane = parse_tmux_pane_for_tty(output, tty) if code == 0 else None
    if pane is None:
        return None
    code, output = runner.tmux("list-clients", "-F", "#{client_tty}\t#{client_session}")
    clients = tmux_clients(output) if code == 0 else ()
    if clients and not any(session == pane.session for _tty, session in clients) and len(clients) == 1:
        # One client, looking at another session: bring it to this one.
        runner.tmux("switch-client", "-c", clients[0][0], "-t", pane.session)
    runner.tmux("select-window", "-t", pane.window_target)
    code, _ = runner.tmux("select-pane", "-t", pane.target)
    return pane if code == 0 else None


def raise_session_host(
    host: SessionHost,
    *,
    cwd: str | None,
    title: str | None,
    recorded_ghostty_id: str | None,
    runner: SurfaceRunner | None = None,
) -> RaiseOutcome:
    """Put a live session's own window in front, as exactly as its host
    allows. ``none`` means nothing was raised."""
    runner = runner or SurfaceRunner()
    if host.in_tmux:
        pane = _select_tmux_pane(runner, host.tty)
        if pane is not None:
            return RaiseOutcome("pane", "tmux", None, pane.target)
        return RaiseOutcome("none", "tmux", None, "no tmux pane has that tty")
    bundle = host.bundle_id
    if not bundle:
        return RaiseOutcome("none", None, None, "no terminal hosts that session")
    if bundle in (TERMINAL_BUNDLE_ID, ITERM_BUNDLE_ID) and _raise_tab_by_tty(runner, bundle, host.tty):
        return RaiseOutcome("tab", host.app_name, bundle, host.tty)
    if bundle == GHOSTTY_BUNDLE_ID:
        terminal_id = _raise_ghostty(runner, recorded_id=recorded_ghostty_id, cwd=cwd, title=title)
        if terminal_id is not None:
            return RaiseOutcome("terminal", host.app_name, bundle, terminal_id)
    if runner.activate(bundle):
        return RaiseOutcome("app", host.app_name, bundle, None)
    return RaiseOutcome("none", host.app_name, bundle, "the host app did not come forward")


def _surface_key(provider: str, session_id: str) -> str:
    return f"{provider}\x1f{session_id}"


#: SessionStart sources the owner made -- typing the command, ``/resume``,
#: ``/clear``, a fork -- so the session's own terminal is the focused one.
#: Claude Code and Codex also send ``compact``, which fires on
#: auto-compaction mid-turn with whatever terminal the owner is looking at.
USER_START_SOURCES: Final = frozenset({"startup", "resume", "clear", "fork"})
#: A SessionStart probed later than this after it arrived records no
#: Ghostty surface: the focused terminal is the one the command was typed
#: into only while it is still fresh, and by then it can be a sibling split
#: in the same repo, where a typed reply would run as a shell command.
SURFACE_PROBE_MAX_AGE_SECONDS: Final = 2.0


class SurfaceRecorder:
    """Where each session started, kept across restarts: the terminal app
    that hosts it (from the process table, no permission needed) and, in
    Ghostty, the exact terminal surface (when Apple events are already
    allowed). The app is what resumes an ended session in its own terminal;
    the surface is what raises a live one.

    ``note_session_start`` is called by the hook ingress for every
    SessionStart and returns at once; the probe runs on one worker thread
    with a bounded queue, so a burst of starts never slows a hook. A start
    that waited in that queue past ``SURFACE_PROBE_MAX_AGE_SECONDS`` records
    its host app and directory but no surface.

    Only a start the owner made records a surface, and it replaces the
    record -- or, when it cannot place the session, forgets the old surface,
    so a session resumed elsewhere is never proven in the terminal it left.
    Any other start (``compact``) keeps the record it finds.
    """

    def __init__(
        self,
        *,
        path: Path | None = None,
        runner: SurfaceRunner | None = None,
        process_table: Callable[[], Mapping[int, Any]] | None = None,
        wall_clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        synchronous: bool = False,
    ) -> None:
        self._path = path
        self._runner = runner or SurfaceRunner()
        self._table = process_table
        self._wall = wall_clock
        self._monotonic = monotonic
        self._synchronous = synchronous
        self._lock = threading.Lock()
        self._records: dict[str, dict[str, Any]] | None = None
        # Each start with the moment it arrived.
        self._queue: deque[tuple[tuple[str, str, str | None, int | None, bool], float]] = deque(maxlen=8)
        # The worker sleeps on this and the producer notifies it, both under
        # the lock: a start that lands as the worker finds the queue empty
        # is seen, where an Event cleared outside the lock lost it and left
        # the start waiting out the 30 s timeout.
        self._arrived = threading.Condition(self._lock)
        self._worker: threading.Thread | None = None

    def recorded(self, provider: object, session_id: object) -> str | None:
        """The Ghostty terminal the session started in, if one was proven."""
        return self._field(provider, session_id, "ghostty_terminal")

    def recorded_proven(self, provider: object, session_id: object) -> str | None:
        """The Ghostty terminal the session started in, only when recording
        proved it was the unique Ghostty terminal in the session's directory."""
        if type(provider) is not str or type(session_id) is not str:
            return None
        with self._lock:
            record = self._loaded().get(_surface_key(provider, session_id))
        if not isinstance(record, dict) or record.get("ghostty_surface_proven") is not True:
            return None
        value = record.get("ghostty_terminal")
        return value if type(value) is str and value else None

    def recorded_host(self, provider: object, session_id: object) -> str | None:
        """The bundle id of the terminal app the session started in."""
        return self._field(provider, session_id, "host_bundle")

    def recorded_cwd(self, provider: object, session_id: object) -> str | None:
        """The directory the session started in, as its SessionStart said."""
        return self._field(provider, session_id, "cwd")

    def latest_host(self, among: frozenset[str] | None = None) -> str | None:
        """The terminal app the most recent recorded session started in."""
        with self._lock:
            rows = [
                row
                for row in self._loaded().values()
                if type(row.get("host_bundle")) is str and (among is None or row["host_bundle"] in among)
            ]
        if not rows:
            return None
        return max(rows, key=lambda row: row.get("recorded_at", 0.0))["host_bundle"]

    def _field(self, provider: object, session_id: object, name: str) -> str | None:
        if type(provider) is not str or type(session_id) is not str:
            return None
        with self._lock:
            record = self._loaded().get(_surface_key(provider, session_id))
        value = record.get(name) if isinstance(record, dict) else None
        return value if type(value) is str and value else None

    def note_session_start(self, provider: object, payload_text: object, ppid: object) -> bool:
        """Queue a probe for this SessionStart; ``False`` when it is not one."""
        if type(provider) is not str or type(payload_text) is not str or '"SessionStart"' not in payload_text:
            return False
        try:
            payload = json.loads(payload_text)
        except ValueError:
            return False
        if not isinstance(payload, dict) or payload.get("hook_event_name") != "SessionStart":
            return False
        session_id = payload.get("session_id")
        cwd = payload.get("cwd")
        if type(session_id) is not str or not session_id:
            return False
        # A CLI that sends no source fires SessionStart only when started.
        source = payload.get("source")
        user_start = source is None or source in USER_START_SOURCES
        item = (
            provider,
            session_id,
            cwd if type(cwd) is str else None,
            ppid if type(ppid) is int else None,
            user_start,
        )
        if self._synchronous:
            self._probe(*item)
            return True
        with self._lock:
            self._queue.append((item, self._monotonic()))
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._drain, name="JRBarSurfaceRecorder", daemon=True)
                self._worker.start()
            self._arrived.notify()
        return True

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._arrived.wait(30.0)
                if not self._queue:
                    self._worker = None
                    return
                item, arrived = self._queue.popleft()
            try:
                self._probe(*item, late=self._monotonic() - arrived > SURFACE_PROBE_MAX_AGE_SECONDS)
            except Exception:
                continue

    def _probe(
        self,
        provider: str,
        session_id: str,
        cwd: str | None,
        ppid: int | None,
        user_start: bool = True,
        *,
        late: bool = False,
    ) -> None:
        if ppid is None or not cwd:
            if user_start:
                self._forget_surface(provider, session_id)
            return
        # The shim's parent is the agent (or the shell the agent ran the
        # hook through); either way the host is above it. The agent started
        # a moment ago, so it is rarely in the cached table yet.
        table = process_table_holding(ppid, self._table)
        _app, bundle, in_tmux = host_from_ancestry(ppid, table)
        if in_tmux or bundle is None or bundle in APP_HOSTED_BUNDLE_IDS:
            if user_start:
                # Started again somewhere this cannot place (inside tmux, an
                # app, an unreadable ancestry): the old surface is not it.
                self._forget_surface(provider, session_id)
            return
        if not user_start:
            # A compaction does not move the session, and the terminal in
            # front is whichever one the owner is reading -- often a sibling
            # split in the same repo. Keep the record its own start made.
            self._keep(provider, session_id, host_bundle=bundle, cwd=cwd)
            return
        # Probed late, the focused terminal proves nothing: the record says
        # where the session runs, and "unproven" is the safe answer.
        terminal_id = None if late else self._ghostty_surface(bundle, cwd)
        self._store(
            provider,
            session_id,
            host_bundle=bundle,
            terminal_id=terminal_id,
            cwd=cwd,
            surface_proven=terminal_id is not None,
        )

    def _ghostty_surface(self, bundle: str, cwd: str) -> str | None:
        """The focused Ghostty terminal, when it is provably this session's:
        Apple events already allowed, Ghostty in front, its focused terminal
        in the session's directory, and no other Ghostty terminal sharing or
        hiding that directory at start time."""
        if bundle != GHOSTTY_BUNDLE_ID:
            return None
        runner = self._runner
        if runner.automation_permitted(GHOSTTY_BUNDLE_ID) is not True:
            return None
        if runner.frontmost_bundle() != GHOSTTY_BUNDLE_ID:
            return None
        code, output = runner.osascript(_GHOSTTY_FOCUSED_TERMINAL)
        if code != 0:
            return None
        terminal_id, _sep, working_directory = output.partition(_SEP)
        terminal_id = terminal_id.strip()
        working_directory = working_directory.strip()
        if not terminal_id or not _same_directory(working_directory, cwd):
            return None
        list_code, list_output = runner.osascript(_GHOSTTY_LIST_TERMINALS)
        if list_code != 0:
            return None
        terminals = parse_ghostty_terminals(list_output)
        if not any(
            terminal.id == terminal_id and _same_directory(terminal.working_directory, working_directory)
            for terminal in terminals
        ):
            return None
        for terminal in terminals:
            if terminal.id == terminal_id:
                continue
            if (
                terminal.working_directory is None
                or _same_directory(terminal.working_directory, cwd)
                or _same_directory(terminal.working_directory, working_directory)
            ):
                return None
        return terminal_id

    # -- persistence --

    def _loaded(self) -> dict[str, dict[str, Any]]:
        if self._records is not None:
            return self._records
        records: dict[str, dict[str, Any]] = {}
        path = self._records_path()
        if path is not None:
            try:
                from .private_io import read_private_text

                document = json.loads(read_private_text(path, tighten=False))
            except Exception:
                document = None
            now = self._wall()
            rows = document.get("surfaces") if isinstance(document, dict) else None
            if isinstance(rows, dict):
                for key, row in rows.items():
                    if not (
                        type(key) is str
                        and isinstance(row, dict)
                        and type(row.get("recorded_at")) in (int, float)
                        and now - float(row["recorded_at"]) < RECORDED_SURFACE_TTL_SECONDS
                    ):
                        continue
                    kept: dict[str, Any] = {
                        name: row[name]
                        for name in ("host_bundle", "cwd")
                        if type(row.get(name)) is str and row[name]
                    }
                    # Drop previously unproven Ghostty surface ids on load;
                    # only records proven unique at recording time are trusted.
                    if (
                        row.get("ghostty_surface_proven") is True
                        and type(row.get("ghostty_terminal")) is str
                        and row["ghostty_terminal"]
                    ):
                        kept["ghostty_terminal"] = row["ghostty_terminal"]
                        kept["ghostty_surface_proven"] = True
                    if "host_bundle" in kept or "ghostty_terminal" in kept:
                        records[key] = {**kept, "recorded_at": float(row["recorded_at"])}
        self._records = records
        return records

    def _store(
        self,
        provider: str,
        session_id: str,
        *,
        host_bundle: str,
        terminal_id: str | None,
        cwd: str,
        surface_proven: bool = False,
    ) -> None:
        row: dict[str, Any] = {"host_bundle": host_bundle, "cwd": cwd, "recorded_at": self._wall()}
        if terminal_id:
            row["ghostty_terminal"] = terminal_id
            if surface_proven:
                row["ghostty_surface_proven"] = True
        # Every start the owner made replaces the record: a session resumed
        # in another terminal must not be raised in the one it left.
        self._update(provider, session_id, lambda _old: row)

    def _keep(self, provider: str, session_id: str, *, host_bundle: str, cwd: str) -> None:
        """A start that is not the owner's: the record stays as it is (its
        age refreshed); with none yet, only the host app is noted."""
        now = self._wall()
        self._update(
            provider,
            session_id,
            lambda old: {**old, "recorded_at": now}
            if old is not None
            else {"host_bundle": host_bundle, "cwd": cwd, "recorded_at": now},
        )

    def _forget_surface(self, provider: str, session_id: str) -> None:
        """Drop the recorded Ghostty surface, keeping the host app."""

        def forget(old: dict[str, Any] | None) -> dict[str, Any] | None:
            if old is None or ("ghostty_terminal" not in old and "ghostty_surface_proven" not in old):
                return old
            kept = {
                name: value
                for name, value in old.items()
                if name not in ("ghostty_terminal", "ghostty_surface_proven")
            }
            return kept if "host_bundle" in kept else None

        self._update(provider, session_id, forget)

    def _update(
        self,
        provider: str,
        session_id: str,
        change: Callable[[dict[str, Any] | None], dict[str, Any] | None],
    ) -> None:
        """Apply ``change`` to one record (``None`` removes it) and write
        the file; an unchanged record writes nothing."""
        key = _surface_key(provider, session_id)
        with self._lock:
            records = self._loaded()
            old = records.get(key)
            row = change(old)
            if row is old:
                return
            if row is None:
                records.pop(key, None)
            else:
                records[key] = row
            while len(records) > MAX_RECORDED_SURFACES:
                oldest = min(records, key=lambda name: records[name]["recorded_at"])
                del records[oldest]
            snapshot = {"version": 1, "surfaces": dict(records)}
        path = self._records_path()
        if path is None:
            return
        try:
            from .private_io import atomic_private_write, ensure_private_directory

            ensure_private_directory(path.parent)
            atomic_private_write(path, json.dumps(snapshot, sort_keys=True, separators=(",", ":")))
        except Exception:
            pass

    def _records_path(self) -> Path | None:
        if self._path is not None:
            return self._path
        try:
            from .state_paths import default_state_dir

            return default_state_dir() / SURFACES_FILE_NAME
        except Exception:
            return None


_DEFAULT_RECORDER: SurfaceRecorder | None = None
_RECORDER_LOCK = threading.Lock()


def default_surface_recorder() -> SurfaceRecorder:
    global _DEFAULT_RECORDER
    with _RECORDER_LOCK:
        if _DEFAULT_RECORDER is None:
            _DEFAULT_RECORDER = SurfaceRecorder()
        return _DEFAULT_RECORDER


def recorded_ghostty_surface(
    recorder: object,
    provider: object,
    session_id: object,
    *,
    require_proven: bool = False,
) -> tuple[str | None, str | None]:
    """``(terminal id, the directory the session started in)`` when the
    session's SessionStart recorded a Ghostty surface, else ``(None,
    None)`` -- the evidence ``ghostty_focus_verdict`` needs for a yes.

    When ``require_proven`` is set (terminal input delivery), only records
    proven unique at recording time are accepted."""
    try:
        if require_proven:
            terminal_id = recorder.recorded_proven(provider, session_id)  # type: ignore[attr-defined]
        else:
            terminal_id = recorder.recorded(provider, session_id)  # type: ignore[attr-defined]
        if not terminal_id:
            return None, None
        return terminal_id, recorder.recorded_cwd(provider, session_id)  # type: ignore[attr-defined]
    except Exception:
        return None, None


#: Open actions that mean "take me to the session's terminal".
RAISE_ACTIONS: Final = frozenset({"terminal", "raise"})


def _origin_host(extras: object) -> tuple[str | None, str | None]:
    """``(app name, bundle id)`` the hook's origin annotation names, for a
    session whose ancestry named no app: Codex or Claude's own app, or the
    editor it runs in. ``(None, None)`` for a terminal CLI or no annotation."""
    origin = getattr(extras, "origin", None)
    bundle = origin.get("bundle_id") if isinstance(origin, Mapping) else None
    if type(bundle) is not str or not bundle:
        return None, None
    return _app_name_for_bundle(bundle), bundle


def _live_host(
    controller: object,
    status: object,
    *,
    process_table: Callable[[], Mapping[int, Any]] | None = None,
    on_main: Callable[[Callable[[], Any]], Any] | None = None,
) -> tuple[SessionHost, object, Mapping[int, Any]] | None:
    """The live, terminal-hosted session's host, the row's extras and the
    process table that placed it, or ``None`` for an ended session or one
    its provider's app hosts."""
    extras = None
    lookup = getattr(controller, "_core_extras_for", None)
    if callable(lookup):
        try:
            extras = on_main(lambda: lookup(status)) if on_main is not None else lookup(status)
        except Exception:
            extras = None
    pid = getattr(extras, "pid", None)
    if type(pid) is not int or pid <= 1:
        return None
    started_at = getattr(extras, "started_at", None)
    table = (
        process_table_holding(pid, process_table, after_record=True)
        if started_at is not None else process_table_holding(pid, process_table)
    )
    if started_at is not None:
        from .process_registry import START_TOLERANCE_SECONDS

        entry = table.get(pid)
        current_start = getattr(entry, "started_at_epoch", None)
        if current_start is None or abs(current_start - started_at) > START_TOLERANCE_SECONDS:
            return None
    app_name, bundle_id, in_tmux = host_from_ancestry(pid, table)
    if bundle_id is None and not in_tmux:
        # The walk found no app above the process (an app this build does
        # not know by name): the hook's own origin annotation may still say
        # which app the session was started from.
        app_name, bundle_id = _origin_host(extras)
    if bundle_id in APP_HOSTED_BUNDLE_IDS:
        return None
    terminal = getattr(extras, "terminal", None)
    tty = terminal.get("tty") if isinstance(terminal, Mapping) else None
    if type(tty) is not str:
        # A brand-new row's extras can predate the daemon's process table
        # (the run loop never forks ``ps``); the table read here, on the
        # command's own thread, has the pid's row and its tty.
        tty = getattr(table.get(pid), "tty", None)
    host = SessionHost(
        pid=pid,
        tty=tty if type(tty) is str else None,
        app_name=app_name,
        bundle_id=bundle_id,
        in_tmux=in_tmux,
    )
    return host, extras, table


def _raise_live(
    host: SessionHost,
    extras: object,
    status: object,
    *,
    runner: SurfaceRunner | None,
    recorder: SurfaceRecorder | None,
) -> RaiseOutcome:
    cwd = getattr(status, "cwd", None) or getattr(extras, "cwd", None)
    return raise_session_host(
        host,
        cwd=cwd if type(cwd) is str else None,
        title=getattr(extras, "name", None),
        recorded_ghostty_id=(recorder or default_surface_recorder()).recorded(
            getattr(status, "provider", None), getattr(status, "session_id", None)
        ),
        runner=runner,
    )


def raise_for_answer(
    controller: object,
    status: object,
    *,
    on_main: Callable[[Callable[[], Any]], Any] | None = None,
    runner: SurfaceRunner | None = None,
    recorder: SurfaceRecorder | None = None,
    process_table: Callable[[], Mapping[int, Any]] | None = None,
) -> RaiseOutcome | None:
    """``answer_ask``'s "raise the session's terminal first", exactly: its
    own tab, tmux pane or Ghostty terminal comes forward, so the keystroke
    fence's focused-target proof can pass. Raising proves nothing -- the
    same fence still runs against whatever is in front afterwards."""
    try:
        live = _live_host(controller, status, process_table=process_table, on_main=on_main)
        if live is None:
            return None
        host, extras, _table = live
        return _raise_live(host, extras, status, runner=runner, recorder=recorder)
    except Exception:
        return None


def _ancestors(pid: int, table: Mapping[int, Any]) -> tuple[int, ...]:
    chain: list[int] = []
    current = getattr(table.get(pid), "ppid", None)
    for _ in range(MAX_ANCESTRY_DEPTH):
        if type(current) is not int or current <= 1 or current in chain:
            break
        chain.append(current)
        current = getattr(table.get(current), "ppid", None)
    return tuple(chain)


def session_in_front(
    controller: object,
    status: object,
    *,
    on_main: Callable[[Callable[[], Any]], Any] | None = None,
    runner: SurfaceRunner | None = None,
    recorder: SurfaceRecorder | None = None,
    process_table: Callable[[], Mapping[int, Any]] | None = None,
) -> dict[str, Any]:
    """``session_in_front``: is the owner looking at this session's own tab,
    pane or Ghostty terminal right now? For "Quiet while you watch", which
    asks it before an ask's noise is dropped: the app alone cannot tell a
    background Ghostty tab from the one in front, since every Ghostty window
    is one process.

    ``in_front`` is ``True`` only on proof (the focused tab's tty, the
    focused Ghostty terminal being the session's), ``False`` when another
    app, tab or terminal is in front, and ``None`` when it cannot be told --
    a tmux pane, a terminal with no scripting call, an Apple-events grant
    not yet decided. It never asks macOS for that grant: a background check
    must not raise a permission prompt. Nothing is raised or typed.
    """
    agent_id = getattr(status, "agent_id", "") or ""
    reply: dict[str, Any] = {"session": agent_id, "in_front": None, "evidence": "remote", "app": None}
    if not isinstance(agent_id, str) or agent_id.startswith("remote:"):
        return reply
    live = _live_host(controller, status, process_table=process_table, on_main=on_main)
    if live is None:
        return {**reply, "evidence": "not_running"}
    host, _extras, table = live
    reply["app"] = host.app_name
    runner = runner or SurfaceRunner()
    front_bundle, front_pid = runner.frontmost_application()
    if front_pid is None:
        return {**reply, "evidence": "no_frontmost_app"}
    pid = host.pid if type(host.pid) is int else 0
    ancestors = _ancestors(pid, table)
    if not ancestors:
        # A walk that cannot run is "could not be determined", never "no".
        return {**reply, "evidence": "ownership_unproven"}
    if front_pid != pid and front_pid not in ancestors:
        if host.in_tmux:
            # The terminal around a tmux pane is the tmux client's, not an
            # ancestor of the session: in front or not, this cannot say.
            return {**reply, "evidence": "tmux_unproven"}
        return {**reply, "in_front": False, "evidence": "other_app"}
    if front_bundle not in (GHOSTTY_BUNDLE_ID, TERMINAL_BUNDLE_ID, ITERM_BUNDLE_ID):
        # kitty, WezTerm, an IDE's terminal: the app is in front, the tab unknown.
        return {**reply, "evidence": "tab_unproven"}
    if runner.automation_permitted(front_bundle) is not True:
        return {**reply, "evidence": "automation_not_granted"}
    if front_bundle == GHOSTTY_BUNDLE_ID:
        from .answer_local import process_cwd

        session_cwd = process_cwd(pid)
        if not session_cwd:
            return {**reply, "evidence": "focused_surface_unproven"}
        recorded_id, recorded_cwd = recorded_ghostty_surface(
            recorder or default_surface_recorder(),
            getattr(status, "provider", None),
            getattr(status, "session_id", None),
        )
        verdict, evidence = ghostty_focus_verdict(
            runner, session_cwd, recorded_id=recorded_id, recorded_cwd=recorded_cwd
        )
        return {**reply, "in_front": verdict, "evidence": evidence}
    from .answer_local import _FOCUSED_TTY_SCRIPTS

    code, output = runner.osascript(_FOCUSED_TTY_SCRIPTS[front_bundle])
    focused = output.strip() if code == 0 else ""
    if focused and not focused.startswith("/dev/"):
        focused = f"/dev/{focused}"
    if not focused or not host.tty:
        return {**reply, "evidence": "focused_tab_unproven"}
    if focused == host.tty:
        return {**reply, "in_front": True, "evidence": "focused_tab_tty"}
    return {**reply, "in_front": False, "evidence": "other_tab"}


def _configured_open_action(
    controller: object,
    status: object,
    on_main: Callable[[Callable[[], Any]], Any] | None = None,
) -> str | None:
    """A provider profile's open action, else Settings' Clicks-open, else
    ``None``. Both are main-thread state, read through ``on_main``."""

    def read() -> str | None:
        try:
            from .provider_usage_controller_actions import profile_session_action

            configured = profile_session_action(controller, status, None)
        except Exception:
            configured = None
        if configured is None:
            try:
                configured = controller.settings.session_open_action(  # type: ignore[attr-defined]
                    str(getattr(status, "provider", "")).lower(), getattr(status, "origin", None)
                )
            except Exception:
                configured = None
        return configured

    try:
        return on_main(read) if on_main is not None else read()
    except Exception:
        return None


def _resolved_open_action(
    controller: object,
    status: object,
    args: Mapping[str, Any],
    on_main: Callable[[Callable[[], Any]], Any] | None = None,
) -> str | None:
    """The open action the controller's own ladder would take: the command's
    ``action``, a provider profile's, Settings' Clicks-open, else the row's
    default (a CLI session's is the terminal)."""
    action = args.get("action") if isinstance(args.get("action"), str) else None
    if action is not None:
        return action
    configured = _configured_open_action(controller, status, on_main)
    if configured is not None:
        return configured
    try:
        from .session_actions import default_session_open_action

        return default_session_open_action(status)  # type: ignore[arg-type]
    except Exception:
        return None


def _open_in_terminal(runner: SurfaceRunner, bundle_id: str, directory: str, typed: str) -> str | None:
    """``typed`` in a new tab of Ghostty's front window at ``directory``,
    typed into the owner's own shell (``new_tab``), else in a new window of
    that terminal through the reviewed launch plan, as ``cd <directory> &&
    <typed>`` (``new_window``); ``None`` when neither opened."""
    if bundle_id == GHOSTTY_BUNDLE_ID:
        code, output = runner.osascript(_GHOSTTY_NEW_TAB, directory, typed + "\n")
        if code == 0 and output == "tab":
            return "new_tab"
    if runner.launch_in_terminal(bundle_id, f"cd {shlex.quote(directory)} && {typed}"):
        return "new_window"
    return None


def resume_in_own_terminal(
    controller: object,
    status: object,
    args: Mapping[str, Any],
    *,
    runner: SurfaceRunner | None = None,
    recorder: SurfaceRecorder | None = None,
    on_main: Callable[[Callable[[], Any]], Any] | None = None,
) -> dict[str, Any] | None:
    """``open_session`` for an ENDED CLI session whose open is a terminal
    resume: resume it in the terminal it ran in -- a new Ghostty tab in the
    session's directory, or a new Terminal.app/iTerm2 window -- rather than
    whichever app happened to be in front. ``None`` leaves it to the
    controller's ladder (no record of the terminal, a live or remote
    session, an app or VS Code open, a terminal with no reviewed plan)."""
    from .session_actions import SESSION_OPEN_TERMINAL, session_resume_parts

    agent_id = getattr(status, "agent_id", "") or ""
    provider = getattr(status, "provider", None)
    session_id = getattr(status, "session_id", None)
    if not isinstance(agent_id, str) or agent_id.startswith("remote:"):
        return None
    if type(provider) is not str or type(session_id) is not str or not session_id:
        return None
    if _resolved_open_action(controller, status, args, on_main) not in (SESSION_OPEN_TERMINAL, "raise"):
        return None
    host = (recorder or default_surface_recorder()).recorded_host(provider, session_id)
    if host not in (GHOSTTY_BUNDLE_ID, TERMINAL_BUNDLE_ID, ITERM_BUNDLE_ID):
        return None
    runner = runner or SurfaceRunner()
    try:
        parts = session_resume_parts(status)  # type: ignore[arg-type]
    except Exception:
        return None
    if parts is None:
        return None
    opened = _open_in_terminal(runner, host, *parts)
    if opened is None:
        return None
    names = {GHOSTTY_BUNDLE_ID: "Ghostty", TERMINAL_BUNDLE_ID: "Terminal", ITERM_BUNDLE_ID: "iTerm"}
    return {
        "session": agent_id,
        "activated": names[host],
        "origin": None,
        "raised": opened,
        "app": names[host],
        "bundle_id": host,
        "detail": "resumed",
    }


#: Terminals a new session can be started in, and what the reply calls them.
_STARTABLE_TERMINALS: Final = {
    GHOSTTY_BUNDLE_ID: "Ghostty",
    TERMINAL_BUNDLE_ID: "Terminal",
    ITERM_BUNDLE_ID: "iTerm",
}
_GHOSTTY_APP: Final = Path("/Applications/Ghostty.app")


def start_session_in_terminal(
    provider: object,
    cwd: object,
    *,
    terminal: object = None,
    runner: SurfaceRunner | None = None,
    recorder: SurfaceRecorder | None = None,
) -> dict[str, Any]:
    """``new_session``: start that agent in ``cwd``, in the owner's terminal
    -- the one named, else the one their most recent session ran in, else
    Ghostty when it is installed, else Terminal.app. An explicit action; the
    agent's own first prompt is the owner's to type."""
    from .core_server import CommandError
    from .session_actions import new_session_parts

    parts = new_session_parts(provider, cwd)
    if parts is None:
        raise CommandError("invalid_args", "provider must be a known agent CLI and cwd an absolute path")
    directory, command = parts
    if not os.path.isdir(directory):
        raise CommandError("not_found", "no such directory")
    chosen = _startable_terminal(terminal, recorder)
    runner = runner or SurfaceRunner()
    opened = _open_in_terminal(runner, chosen, directory, command)
    if opened is None:
        raise CommandError("unsupported", "that terminal could not be opened")
    return {
        "provider": str(provider).lower(),
        "cwd": directory,
        "raised": opened,
        "app": _STARTABLE_TERMINALS[chosen],
        "bundle_id": chosen,
    }


def _startable_terminal(terminal: object, recorder: SurfaceRecorder | None) -> str:
    """The terminal a command is typed into: the one named, else the one the
    owner's most recent session ran in, else Ghostty when it is installed,
    else Terminal.app."""
    from .core_server import CommandError

    if terminal is not None and terminal not in _STARTABLE_TERMINALS:
        raise CommandError("invalid_args", "terminal must be Ghostty, Terminal or iTerm")
    chosen = terminal or (recorder or default_surface_recorder()).latest_host(frozenset(_STARTABLE_TERMINALS))
    if chosen is None:
        chosen = GHOSTTY_BUNDLE_ID if _GHOSTTY_APP.exists() else TERMINAL_BUNDLE_ID
    return str(chosen)


def run_command_in_terminal(
    directory: str,
    command: str,
    *,
    terminal: object = None,
    runner: SurfaceRunner | None = None,
    recorder: SurfaceRecorder | None = None,
) -> dict[str, Any]:
    """Type ``command`` into the owner's own terminal at ``directory``: a new
    Ghostty tab, or a new Terminal.app / iTerm2 window, exactly as
    ``new_session`` opens an agent. Explicit actions only (a click on Fix
    sign-in or Update); the command is chosen by the daemon, never the client.
    Raises ``CommandError``: ``not_found`` for a directory that is not there,
    ``invalid_args`` for an unreviewed terminal or a command or directory with
    a control character in it, ``unsupported`` when the terminal could not be
    opened."""
    from .core_server import CommandError

    # Typed into the owner's shell, so nothing but printable text goes in: a
    # control character (Ctrl-C, an escape sequence, a return) would be input.
    if not (type(command) is str and 1 <= len(command) <= 8_192 and command.isprintable()):
        raise CommandError("invalid_args", "the command must be printable text")
    if not (type(directory) is str and directory.isprintable()):
        raise CommandError("invalid_args", "the directory must be printable text")
    if not os.path.isdir(directory):
        raise CommandError("not_found", "no such directory")
    chosen = _startable_terminal(terminal, recorder)
    opened = _open_in_terminal(runner or SurfaceRunner(), chosen, directory, command)
    if opened is None:
        raise CommandError("unsupported", "that terminal could not be opened")
    return {"raised": opened, "app": _STARTABLE_TERMINALS[chosen], "bundle_id": chosen}


def resume_ended_session(
    agent_id: object,
    *,
    terminal: object = None,
    runner: SurfaceRunner | None = None,
    recorder: SurfaceRecorder | None = None,
    load_record: Callable[[str, str], Any] | None = None,
    record_is_live: Callable[[Any], bool] | None = None,
    process_table: Callable[[], Mapping[int, Any]] | None = None,
) -> dict[str, Any]:
    """``resume_session`` for a session the list no longer shows -- a
    History row's Resume. The session is found by its agent id in the
    process registry, which knows its directory: an ended one resumes in the
    terminal it ran in (else the one named, else the owner's latest, else
    Ghostty when installed), and one still running -- cleared from the list
    but alive -- has its own window raised instead. A second process on a
    live session is never started. Explicit only; nothing calls it on its own.
    """
    from .core_server import CommandError
    from .session_actions import SESSION_TERMINAL_OPENERS, session_resume_parts_for

    if type(agent_id) is not str or not agent_id:
        raise CommandError("invalid_args", "session is required")
    if agent_id.startswith("remote:"):
        raise CommandError("unsupported", "A session on another Mac resumes on that Mac.")
    provider, sep, session_id = agent_id.partition(":session:")
    if not sep or provider not in SESSION_TERMINAL_OPENERS or not session_id:
        raise CommandError("unsupported", "JR-Bar can resume only an agent CLI's main session.")
    if terminal is not None and terminal not in _STARTABLE_TERMINALS:
        raise CommandError("invalid_args", "terminal must be Ghostty, Terminal or iTerm")
    try:
        if load_record is None:
            from .process_registry import load_record as load_registry_record

            record = load_registry_record(provider, session_id)
        else:
            record = load_record(provider, session_id)
    except Exception:
        record = None
    directory = getattr(record, "cwd", None)
    if record is None or type(directory) is not str or not directory:
        raise CommandError("not_found", "JR-Bar has no record of where that session ran.")
    recorder = recorder or default_surface_recorder()
    runner = runner or SurfaceRunner()
    if getattr(record, "ended_at_epoch", None) is None:
        try:
            if record_is_live is None:
                from .process_registry import process_is_live

                alive = process_is_live(record)[0]
            else:
                alive = bool(record_is_live(record))
        except Exception:
            alive = True  # unknown is not "ended": never start a second copy on a guess
        if alive:
            pid = getattr(record, "pid", None)
            table = process_table_holding(pid, process_table, after_record=True)
            from .answer_local import tty_for_pid

            app_name, bundle_id, in_tmux = host_from_ancestry(pid, table)
            host = SessionHost(
                pid=pid, tty=tty_for_pid(pid), app_name=app_name, bundle_id=bundle_id, in_tmux=in_tmux
            )
            outcome = raise_session_host(
                host,
                cwd=directory,
                title=None,
                recorded_ghostty_id=recorder.recorded(provider, session_id),
                runner=runner,
            )
            if outcome.raised == "none":
                raise CommandError(
                    "not_found",
                    not_found_message(host, outcome, table),
                )
            return {"session": agent_id, "provider": provider, "cwd": directory, **outcome.document()}
    parts = session_resume_parts_for(provider, session_id, directory)
    if parts is None:
        raise CommandError("unsupported", "That session can't be resumed from here.")
    if not os.path.isdir(directory):
        raise CommandError("not_found", "That session's directory is gone.")
    chosen = terminal
    if chosen is None:
        recorded = recorder.recorded_host(provider, session_id)
        chosen = recorded if recorded in _STARTABLE_TERMINALS else recorder.latest_host(frozenset(_STARTABLE_TERMINALS))
    if chosen is None:
        chosen = GHOSTTY_BUNDLE_ID if _GHOSTTY_APP.exists() else TERMINAL_BUNDLE_ID
    opened = _open_in_terminal(runner, str(chosen), *parts)
    if opened is None:
        raise CommandError("unsupported", "that terminal could not be opened")
    return {
        "session": agent_id,
        "provider": provider,
        "cwd": directory,
        "raised": opened,
        "app": _STARTABLE_TERMINALS[str(chosen)],
        "bundle_id": chosen,
        "detail": "resumed",
    }


def open_session_surface(
    controller: object,
    status: object,
    args: Mapping[str, Any],
    *,
    runner: SurfaceRunner | None = None,
    recorder: SurfaceRecorder | None = None,
    process_table: Callable[[], Mapping[int, Any]] | None = None,
    on_main: Callable[[Callable[[], Any]], Any] | None = None,
) -> dict[str, Any] | None:
    """``open_session`` through the session's own terminal: raise it while
    it runs, resume it there once it has ended. ``None`` is the controller's
    ladder (provider links, VS Code, the frontmost terminal).

    Meant for the socket thread: ``on_main`` carries the controller reads
    (the row's extras, Settings, a provider profile) to the main thread,
    while the process table, osascript and tmux work stays off it."""
    raised = open_live_session(
        controller, status, args, runner=runner, recorder=recorder, process_table=process_table, on_main=on_main
    )
    if raised is not None:
        return raised
    if _live_host(controller, status, process_table=process_table, on_main=on_main) is not None:
        return None
    return resume_in_own_terminal(controller, status, args, runner=runner, recorder=recorder, on_main=on_main)


def open_live_session(
    controller: object,
    status: object,
    args: Mapping[str, Any],
    *,
    runner: SurfaceRunner | None = None,
    recorder: SurfaceRecorder | None = None,
    process_table: Callable[[], Mapping[int, Any]] | None = None,
    on_main: Callable[[Callable[[], Any]], Any] | None = None,
) -> dict[str, Any] | None:
    """``open_session`` for a session that is still running in a terminal:
    raise that terminal, or ``None`` to let the provider-link / ``--resume``
    ladder handle it (an ended session, a remote row, an app-hosted session,
    an explicit Open in VS Code or Open in the app).

    Raises ``CommandError`` for a session that is running where JR-Bar cannot
    find it: starting a second process on the same session is the one thing
    an open must never do.
    """
    from .core_server import CommandError

    agent_id = getattr(status, "agent_id", "") or ""
    provider = getattr(status, "provider", None)
    session_id = getattr(status, "session_id", None)
    if not isinstance(agent_id, str) or agent_id.startswith("remote:"):
        return None
    if type(provider) is not str or type(session_id) is not str or not session_id:
        return None
    action = args.get("action") if isinstance(args.get("action"), str) else None
    if action is not None and action not in RAISE_ACTIONS:
        return None
    if action is None:
        # An explicit choice elsewhere wins: a provider profile's open action,
        # then Settings > Agents & Usage > Clicks open. "Automatic" and "Terminal"
        # both mean the session's own window when it has one, and so does
        # "Its app" for a session a terminal hosts: that choice is for the
        # sessions the app runs, which _live_host leaves to the ladder. A
        # saved "app" once sent every live Claude CLI in Ghostty to
        # Claude.app instead of its own pane.
        configured = _configured_open_action(controller, status, on_main)
        if configured is not None and configured not in RAISE_ACTIONS and configured != "app":
            return None
    live = _live_host(controller, status, process_table=process_table, on_main=on_main)
    if live is None:
        return None  # ended or app-hosted: the ladder's open is the right one
    host, extras, table = live
    from .answer_decisions import release_for_open

    # The owner is going to the session to answer there: a Codex prompt
    # held behind the decide lane must appear now, not when the hold lapses.
    release_for_open(status)
    outcome = _raise_live(host, extras, status, runner=runner, recorder=recorder)
    if outcome.raised == "none":
        raise CommandError("not_found", not_found_message(host, outcome, table))
    origin = getattr(extras, "origin", None)
    return {
        "session": agent_id,
        "activated": outcome.app_name,
        "origin": origin,
        **outcome.document(),
    }


__all__ = [
    "APP_HOSTED_BUNDLE_IDS",
    "GHOSTTY_BUNDLE_ID",
    "GhosttyTerminal",
    "RaiseOutcome",
    "SessionHost",
    "SurfaceRecorder",
    "SurfaceRunner",
    "TmuxPane",
    "automation_permitted",
    "choose_ghostty_terminal",
    "default_surface_recorder",
    "ghostty_focus_verdict",
    "host_from_ancestry",
    "not_found_message",
    "open_live_session",
    "open_session_surface",
    "parse_ghostty_terminals",
    "parse_tmux_pane_for_tty",
    "process_table_holding",
    "raise_for_answer",
    "raise_session_host",
    "recorded_ghostty_surface",
    "resume_ended_session",
    "resume_in_own_terminal",
    "session_in_front",
    "start_session_in_terminal",
    "tmux_clients",
]
