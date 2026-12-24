"""Control verbs for the running JR-Bar: ``jrbar status | quiet | snooze |
set | get | confetti`` over the core socket, and ``jrbar toggle | awake |
open`` through the app's ``jrbar://`` links. ``jrbar awake -- <command>``
and ``jrbar awake --pid N`` talk to the core socket too: only the daemon
can watch a process exit.

The install and diagnose commands already existed; nothing let a script,
a Raycast Script Command, an Alfred workflow, cron or a Makefile *drive*
the monitor. These are user-invoked verbs on the same protocol the app
speaks (docs/CORE-PROTOCOL.md): one connection, the command, the reply,
done. They are not the retired inbound signal API, and none answers an
ask -- Approve and Deny stay where the ask is on screen.

Daemon-side verbs need the core running and say so plainly when it is
not. App-side verbs (the quick toggles, keep-awake) hand a ``jrbar://``
link to ``/usr/bin/open -g``, so they run in the app exactly as a click
would, without bringing it to the front.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from .terminal_text import sanitize_terminal_text

VERBS = frozenset(
    {"status", "quiet", "snooze", "set", "get", "confetti", "toggle", "awake", "deepwork", "open"}
)

QUIET_MODES = {
    "pause": "pause",
    "dnd": "pause",
    "dim": "dim",
    "mute": "mute",
    "asks-only": "asks_only",
    "asks_only": "asks_only",
    "dark": "dark",
}

# The quick toggles the app's links take, by the names a person types.
TOGGLE_NAMES = (
    "awake",
    "dark",
    "desktop",
    "hidden",
    "mute",
    "saver",
    "lock",
    "dock",
    "mic",
    "eject",
    "sleep",
)

MAX_SECONDS = 86_400
EXIT_NO_CORE = 3
#: A hook's JSON on stdin is a few kilobytes; anything past this is not one.
MAX_HOOK_PAYLOAD_BYTES = 1 << 20

_DURATION_PART = re.compile(r"(\d+)([smhd])")
_CLOCK = re.compile(r"(\d{1,2})(?::(\d{2}))?(am|pm|a|p)?")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86_400}


class ControlError(Exception):
    """A refusal to report, with the exit status it deserves -- and, for a
    command the daemon refused, the daemon's own error code."""

    def __init__(self, message: str, status: int = 1, *, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def parse_duration(raw: str) -> int:
    """Seconds from ``7200``, ``90s``, ``15m``, ``2h``, ``1d`` or a run of
    them (``1h30m``); ``off`` is 0. Anything else -- a typo, a negative, a
    bare unit -- is refused rather than read as zero, the same grammar the
    app's links take."""
    text = raw.strip().lower().replace(" ", "")
    if text in ("off", "0", "none", "end", "stop"):
        return 0
    if text.isascii() and text.isdigit():
        return int(text)
    position = 0
    total = 0
    for match in _DURATION_PART.finditer(text):
        if match.start() != position:
            break
        total += int(match.group(1)) * _UNIT_SECONDS[match.group(2)]
        position = match.end()
    if position != len(text) or not text:
        raise ControlError(f"not a duration: {raw!r} (try 90s, 15m, 2h, 1h30m or off)", 2)
    return total


def seconds_until(raw: str, now: float | None = None) -> int:
    """Seconds from ``now`` to the next time the clock reads ``raw`` --
    ``08:00``, ``8am``, ``8:30pm``, ``20:30`` -- later today, or tomorrow
    once today's has passed: Amphetamine's "until 8 AM". The same grammar
    as the app's ``until=`` links; a bare ``8`` is refused, since a bare
    number is a duration everywhere else."""
    text = raw.strip().lower().replace(" ", "").replace(".", "")
    match = _CLOCK.fullmatch(text)
    if match is None or (match.group(2) is None and match.group(3) is None):
        raise ControlError(f"not a time of day: {raw!r} (try 8am, 8:30pm or 20:30)", 2)
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    meridiem = match.group(3)
    if meridiem:
        if not 1 <= hour <= 12:
            raise ControlError(f"not a time of day: {raw!r}", 2)
        hour = hour % 12 + (12 if meridiem.startswith("p") else 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ControlError(f"not a time of day: {raw!r}", 2)
    base = time.time() if now is None else now
    day = time.localtime(base)
    # mktime normalises a day past the month's end and settles DST itself.
    target = time.mktime((day.tm_year, day.tm_mon, day.tm_mday, hour, minute, 0, 0, 0, -1))
    if target <= base:
        target = time.mktime((day.tm_year, day.tm_mon, day.tm_mday + 1, hour, minute, 0, 0, 0, -1))
    return max(1, int(-(-(target - base) // 1)))


def _length(duration: str | None, until: str | None, what: str) -> int | None:
    """One length from a duration or a clock time; both is refused."""
    if duration is not None and until is not None:
        raise ControlError(f"give {what} a duration or --until, not both", 2)
    if until is not None:
        return seconds_until(until)
    if duration is not None:
        return parse_duration(duration)
    return None


def describe_seconds(seconds: int) -> str:
    if seconds % 3600 == 0 and seconds >= 3600:
        return f"{seconds // 3600} h"
    if seconds >= 3600:
        return f"{seconds // 3600} h {(seconds % 3600) // 60} min"
    if seconds % 60 == 0:
        return f"{seconds // 60} min"
    return f"{seconds} s"


def parse_value(raw: str) -> Any:
    """A setting value as typed: JSON when it parses (``true``, ``0.4``,
    ``["claude"]``, ``null``), else the plain string."""
    try:
        return json.loads(raw)
    except ValueError:
        return raw


class CoreConnection:
    """One short-lived client on core.sock: the frames the daemon sends
    on connect (hello, state, lights, settings) and command replies."""

    def __init__(self, path: Path, timeout: float = 3.0) -> None:
        self.path = path
        self.timeout = timeout
        self._socket: socket.socket | None = None
        self._buffer = bytearray()
        self._seen: list[dict[str, Any]] = []
        self._next_id = 0

    def __enter__(self) -> CoreConnection:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(self.timeout)
        try:
            connection.connect(str(self.path))
        except OSError as exc:
            connection.close()
            raise ControlError(
                f"the JR-Bar monitor is not running (nothing answers at {self.path}): {exc.strerror or exc}",
                EXIT_NO_CORE,
            ) from None
        self._socket = connection
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None

    def _time_left(self, deadline: float) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ControlError("the monitor did not answer in time")
        return remaining

    def _frames(self, deadline: float) -> Iterator[dict[str, Any]]:
        assert self._socket is not None
        while True:
            while b"\n" in self._buffer:
                self._time_left(deadline)
                line, _, rest = bytes(self._buffer).partition(b"\n")
                self._buffer = bytearray(rest)
                try:
                    frame = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    continue
                if isinstance(frame, dict):
                    yield frame
            if len(self._buffer) > 1 << 20:
                raise ControlError("the monitor sent an oversized frame", 1)
            try:
                self._socket.settimeout(self._time_left(deadline))
                chunk = self._socket.recv(65536)
            except TimeoutError:
                raise ControlError("the monitor did not answer in time", 1) from None
            except OSError as exc:
                raise ControlError(f"the monitor connection failed: {exc}", 1) from None
            if not chunk:
                raise ControlError("the monitor closed the connection", 1)
            self._buffer.extend(chunk)

    def document(self, kind: str) -> dict[str, Any]:
        """The first frame of ``kind`` (``state``, ``settings``, ``hello``)."""
        for frame in self._seen:
            if frame.get("t") == kind:
                return frame
        for frame in self._frames(time.monotonic() + self.timeout):
            self._seen.append(frame)
            if frame.get("t") == kind:
                return frame
        raise ControlError(f"the monitor sent no {kind}", 1)  # pragma: no cover - loop exits by raising

    def seen(self, kind: str) -> dict[str, Any] | None:
        """A frame of ``kind`` that has already arrived, without waiting for
        one: the monitor sends only the documents it has."""
        for frame in self._seen:
            if frame.get("t") == kind:
                return frame
        return None

    def command(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Send one command and return its reply's ``result``; a refused
        reply raises with the daemon's own words."""
        assert self._socket is not None
        deadline = time.monotonic() + self.timeout
        self._next_id += 1
        identifier = f"cli-{self._next_id}"
        frame = {"t": "command", "v": 1, "id": identifier, "name": name, "args": args}
        payload = (json.dumps(frame, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")
        try:
            self._socket.settimeout(self._time_left(deadline))
            self._socket.sendall(payload)
        except OSError as exc:
            raise ControlError(f"could not send {name}: {exc}", 1) from None
        for reply in self._frames(deadline):
            if reply.get("t") != "reply" or reply.get("id") != identifier:
                self._seen.append(reply)
                continue
            if reply.get("ok") is False:
                error = reply.get("error") or {}
                message = error.get("message") or error.get("code") or "refused"
                code = error.get("code") if isinstance(error.get("code"), str) else None
                if code == "unauthenticated":
                    # The daemon's sentence already says the app has to do it.
                    raise ControlError(str(message), 1, code=code)
                raise ControlError(f"{name}: {message}", 1, code=code)
            result = reply.get("result")
            return result if isinstance(result, dict) else {}
        raise ControlError(f"no reply to {name}", 1)  # pragma: no cover


def default_socket_path() -> Path:
    from .core_server import default_core_socket_path

    return default_core_socket_path()


def open_link(url: str, runner: Callable[..., Any] = subprocess.run) -> None:
    """Hand a ``jrbar://`` link to Launch Services without raising the app."""
    result = runner(["/usr/bin/open", "-g", url], capture_output=True, text=True, timeout=10)
    if getattr(result, "returncode", 0) != 0:
        detail = (getattr(result, "stderr", "") or "").strip() or "open refused the link"
        raise ControlError(f"JR-Bar did not take {url}: {detail}", 1)


# MARK: - Verbs


def _setting_at(document: Any, path: str) -> Any:
    node = document
    for part in path.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isascii() and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise ControlError(f"no setting at {path}", 1)
    return node


def _session_line(session: dict[str, Any], asks: dict[str, dict[str, Any]]) -> str:
    provider = sanitize_terminal_text(session.get("provider") or "?") or "?"
    label = sanitize_terminal_text(
        session.get("label") or session.get("short_id") or session.get("id") or "?"
    ) or "?"
    mode = "silent" if session.get("quiet") else sanitize_terminal_text(
        session.get("mode") or session.get("lifecycle") or "")
    ask = asks.get(str(session.get("id")))
    if ask is not None:
        summary = sanitize_terminal_text(ask.get("summary") or ask.get("kind") or "waiting") or "waiting"
        return f"  ! needs you  {provider:<8} {label} -- {summary}"
    return f"  - {mode or 'idle':<10}{provider:<8} {label}"


def render_status(state: dict[str, Any], hello: dict[str, Any] | None = None) -> str:
    aggregate = state.get("aggregate") or {}
    sessions = [row for row in state.get("sessions") or [] if isinstance(row, dict)]
    asks = {
        str(ask.get("session")): ask
        for ask in state.get("asks") or []
        if isinstance(ask, dict) and ask.get("session")
    }
    raw_version = (hello or {}).get("core_version")
    version = sanitize_terminal_text(raw_version) if raw_version else ""
    head = f"JR-Bar core {version}" if version else "JR-Bar core"
    needs = int(aggregate.get("needs_you") or len(asks))
    lines = [
        f"{head} -- {len(sessions)} session{'s' if len(sessions) != 1 else ''}"
        + (f", {needs} need{'s' if needs == 1 else ''} you" if needs else "")
    ]
    ordered = sorted(sessions, key=lambda row: (str(row.get("id")) not in asks, str(row.get("provider"))))
    lines.extend(_session_line(row, asks) for row in ordered)
    focus = state.get("focus") or {}
    if isinstance(focus, dict) and focus.get("mode") not in (None, "", "off", "none"):
        summary = sanitize_terminal_text(focus.get("summary") or focus.get("mode"))
        if summary:
            lines.append(f"quiet: {summary}")
    power = state.get("power") or {}
    if isinstance(power, dict) and power.get("keep_awake"):
        lines.append("keep awake: held while agents work")
    return "\n".join(lines)


def cmd_status(args: argparse.Namespace, connect: Callable[[], CoreConnection]) -> int:
    with connect() as core:
        hello = core.document("hello")
        state = core.document("state")
        lights = None
        if args.json:
            # A client's first frames are state, lights (when the monitor
            # has one) and settings: once settings is in, lights was sent
            # or never will be.
            core.document("settings")
            lights = core.seen("lights")
    if args.json:
        body = {key: value for key, value in state.items() if key not in ("t", "v")}
        # The linked Dot's timing from the lights frame (``phase_error_ms``,
        # ``clock_rate``, ``sync_writes_hour``...), for scripts and the
        # post-install check; absent without a linked pair.
        dot_link = lights.get("dot_link") if isinstance(lights, dict) else None
        if isinstance(dot_link, dict):
            body["dot_link"] = dot_link
        print(json.dumps(body, indent=2, sort_keys=True))
    else:
        print(render_status(state, hello))
    return 0


def cmd_quiet(args: argparse.Namespace, connect: Callable[[], CoreConnection]) -> int:
    mode = QUIET_MODES.get(args.mode.lower())
    if mode is None:
        raise ControlError(f"unknown quiet mode {args.mode!r} (dark, mute, pause, dim, asks-only)", 2)
    if args.until_focus is not None:
        if args.duration is not None or args.until is not None:
            raise ControlError("give a length or --until-focus, not both", 2)
        with connect() as core:
            result = core.command("quiet", {"mode": mode, "until_focus": args.until_focus})
        name = (result.get("until_focus") or {}).get("name") or "Focus"
        print(f"quiet ({mode}) until {name} ends")
        return 0
    seconds = _length(args.duration, args.until, "quiet")
    if seconds is None:
        raise ControlError("say how long: a duration (1h, 30m, off), --until 8am or --until-focus Sleep", 2)
    if seconds > MAX_SECONDS:
        raise ControlError("quiet lasts at most a day", 2)
    with connect() as core:
        core.command("quiet", {"mode": mode, "seconds": seconds})
    print("quiet ended" if seconds == 0 else f"quiet ({mode}) for {describe_seconds(seconds)}")
    return 0


def cmd_snooze(args: argparse.Namespace, connect: Callable[[], CoreConnection]) -> int:
    seconds = parse_duration(args.duration)
    target = "all" if args.session == "all" else args.session
    with connect() as core:
        result = core.command("snooze", {"session": target, "seconds": seconds})
    count = len(result.get("sessions") or []) if isinstance(result.get("sessions"), list) else None
    what = f"{count} session{'s' if count != 1 else ''}" if count is not None else target
    print(f"unsnoozed {what}" if seconds == 0 else f"snoozed {what}")
    return 0


def cmd_set(args: argparse.Namespace, connect: Callable[[], CoreConnection]) -> int:
    value = parse_value(args.value)
    with connect() as core:
        result = core.command("set_setting", {"path": args.path, "value": value})
    kept = result.get("value", value)
    print(f"{args.path} = {json.dumps(kept)}")
    if kept != value:
        print(f"(the monitor kept {json.dumps(kept)} instead of {json.dumps(value)})", file=sys.stderr)
    return 0


def cmd_get(args: argparse.Namespace, connect: Callable[[], CoreConnection]) -> int:
    with connect() as core:
        settings = core.document("settings")
    document = settings.get("document") if isinstance(settings.get("document"), dict) else settings
    print(json.dumps(_setting_at(document, args.path), indent=2, sort_keys=True))
    return 0


def hook_session(stream: Any) -> str:
    """The session a hook's JSON payload on stdin names (``session_id``,
    or the camel-case spelling some agents use)."""
    raw = stream.read(MAX_HOOK_PAYLOAD_BYTES + 1)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if len(raw) > MAX_HOOK_PAYLOAD_BYTES:
        raise ControlError("the hook payload on stdin is too large", 2)
    try:
        payload = json.loads(raw)
    except ValueError:
        raise ControlError("--from-hook reads the hook's JSON on stdin; none arrived", 2) from None
    session = payload.get("session_id") or payload.get("sessionId") if isinstance(payload, dict) else None
    if not isinstance(session, str) or not session.strip():
        raise ControlError("the hook payload names no session_id", 2)
    return session.strip()


def cmd_confetti(
    args: argparse.Namespace,
    connect: Callable[[], CoreConnection],
    stdin: Any = None,
) -> int:
    """Ask for a burst. The daemon journals it in the named session's
    colours; the app's Confetti toy fires it when it is on and the room is
    clear. ``--from-hook`` never fails the hook that runs it: a celebration
    must not cost an agent its turn."""
    try:
        session = hook_session(stdin if stdin is not None else sys.stdin) if args.from_hook else args.session
        body: dict[str, Any] = {}
        if session:
            body["session"] = session
        if args.provider:
            body["provider"] = args.provider
        if args.why:
            body["reason"] = args.why
        with connect() as core:
            result = core.command("confetti", body)
    except ControlError as exc:
        if args.from_hook:
            print(f"jrbar confetti: {exc}", file=sys.stderr)
            return 0
        raise
    if result.get("unmatched"):
        print(
            f"jrbar confetti: no watched session is {result['unmatched']!r}; the burst wears the Toys colour",
            file=sys.stderr,
        )
    if result.get("coalesced"):
        print("confetti: one went out in the last few seconds; this one joins it")
    else:
        colours = f" in {result['provider']} colours" if result.get("provider") else ""
        print(f"confetti requested{colours} (it fires when the Confetti toy is on)")
    return 0


def _toggle_name(name: str) -> str:
    key = name.lower().replace("-", "").replace("_", "")
    if key in TOGGLE_NAMES or key in {
        "keepawake", "caffeinate", "darkmode", "appearance", "desktopicons", "icons",
        "hiddenfiles", "dotfiles", "sound", "output", "screensaver", "lockscreen",
        "dockautohide", "autohide", "microphone", "micmute", "mutemic",
        "unmount", "ejectall", "sleepnow", "suspend",
    }:
        return name
    raise argparse.ArgumentTypeError(f"unknown toggle {name!r}. Choose from {', '.join(TOGGLE_NAMES)}.")


def cmd_toggle(args: argparse.Namespace, opener: Callable[[str], None]) -> int:
    query = "" if args.state == "flip" else "?" + urlencode({"on": "1" if args.state == "on" else "0"})
    opener(f"jrbar://toggle/{quote(args.name)}{query}")
    return 0


def cmd_awake(args: argparse.Namespace, opener: Callable[[str], None]) -> int:
    seconds = _length(args.duration, args.until, "awake")
    if seconds is None:
        opener("jrbar://awake")
        return 0
    if seconds > MAX_SECONDS:
        raise ControlError("keep awake lasts at most a day", 2)
    opener("jrbar://awake?" + urlencode({"for": "off" if seconds == 0 else str(seconds)}))
    return 0


#: The system's own keep-awake tool, for when the monitor is not running.
#: ``-i`` holds the computer, never the display; ``-w`` lets go when the
#: process ends.
CAFFEINATE_WHILE = ("/usr/bin/caffeinate", "-i", "-w")


def _hold_while(
    pid: int,
    label: str | None,
    connect: Callable[[], CoreConnection],
) -> dict[str, Any]:
    """Ask the monitor to hold the Mac awake while ``pid`` runs."""
    body: dict[str, Any] = {"pid": pid, "source": "cli"}
    if label:
        body["label"] = label
    with connect() as core:
        return core.command("hold_awake", body)


def _exit_status(returncode: int) -> int:
    """A child's status as a shell reports it: 128 + the signal that ended it."""
    return 128 - returncode if returncode < 0 else returncode


def cmd_awake_while(
    command: list[str],
    connect: Callable[[], CoreConnection],
    *,
    spawn: Callable[..., Any] = subprocess.Popen,
    ignore_interrupts: Callable[[], Callable[[], None]] | None = None,
) -> int:
    """``jrbar awake -- <command…>``: run the command with the Mac held
    awake until it exits, and exit with its status. The monitor holds it
    (one lease, its exit heard from the kernel); without the monitor the
    system's ``caffeinate -i -w`` holds it instead. Only the command's
    name is ever shown or sent, never its arguments."""
    if not command:
        raise ControlError("give the command to run after --, e.g. jrbar awake -- swift test", 2)
    label = Path(command[0]).name
    try:
        child = spawn(command)
    except FileNotFoundError:
        print(f"jrbar awake: {command[0]}: command not found", file=sys.stderr)
        return 127
    except OSError as exc:
        print(f"jrbar awake: {command[0]}: {exc.strerror or exc}", file=sys.stderr)
        return 126
    fallback = None
    # The terminal sends Ctrl-C to the child too. Keep waiting for its status
    # even if the signal arrives while the monitor is connecting.
    restore = (ignore_interrupts or _ignore_interrupts)()
    try:
        try:
            _hold_while(child.pid, label, connect)
            print(f"jrbar awake: holding the Mac awake while {label} runs", file=sys.stderr)
        except ControlError as exc:
            if exc.status == EXIT_NO_CORE:
                try:
                    fallback = spawn(
                        [*CAFFEINATE_WHILE, str(child.pid)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    print(
                        f"jrbar awake: the monitor is not running; caffeinate holds the Mac awake while {label} runs",
                        file=sys.stderr,
                    )
                except OSError as spawn_error:
                    print(f"jrbar awake: nothing could hold the Mac awake: {spawn_error}", file=sys.stderr)
            else:
                print(f"jrbar awake: {exc}; {label} runs without a hold", file=sys.stderr)
        returncode = child.wait()
    finally:
        restore()
    if fallback is not None:
        try:
            fallback.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            fallback.kill()
    return _exit_status(int(returncode))


def _ignore_interrupts() -> Callable[[], None]:
    import signal

    previous = {
        number: signal.signal(number, signal.SIG_IGN)
        for number in (signal.SIGINT, signal.SIGQUIT)
    }

    def restore() -> None:
        for number, handler in previous.items():
            signal.signal(number, handler)

    return restore


def cmd_awake_pid(
    pid: int,
    connect: Callable[[], CoreConnection],
    *,
    spawn: Callable[..., Any] = subprocess.Popen,
) -> int:
    """``jrbar awake --pid N``: hold the Mac awake until that process exits.
    Returns at once; the monitor (or, without it, ``caffeinate -i -w``)
    keeps holding."""
    if pid <= 1:
        raise ControlError("--pid needs a process id above 1", 2)
    try:
        result = _hold_while(pid, None, connect)
    except ControlError as exc:
        if exc.status != EXIT_NO_CORE:
            raise
        try:
            spawn(
                [*CAFFEINATE_WHILE, str(pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as spawn_error:
            raise ControlError(f"nothing could hold the Mac awake: {spawn_error}", 1) from None
        print(f"the monitor is not running; caffeinate holds the Mac awake until process {pid} exits")
        return 0
    lease = result.get("lease") if isinstance(result.get("lease"), dict) else {}
    label = lease.get("label") if isinstance(lease.get("label"), str) else f"process {pid}"
    print(f"holding the Mac awake while {label} (pid {pid}) runs")
    return 0


def cmd_deepwork(args: argparse.Namespace, opener: Callable[[str], None]) -> int:
    """Asks-only quiet for a focused stretch (25 min by default); the app
    says what the agents did meanwhile when it ends. ``off`` ends it."""
    if args.duration is not None and args.until is None and parse_duration(args.duration) == 0:
        opener("jrbar://deepwork/end")
        return 0
    seconds = _length(args.duration, args.until, "deepwork")
    if seconds is None:
        opener("jrbar://deepwork")
        return 0
    if not 60 <= seconds <= MAX_SECONDS:
        raise ControlError("deep work lasts between a minute and a day", 2)
    opener("jrbar://deepwork?" + urlencode({"for": str(seconds)}))
    return 0


def cmd_open(args: argparse.Namespace, opener: Callable[[str], None]) -> int:
    target = args.target.strip()
    if not target.startswith("jrbar://"):
        target = "jrbar://" + target.lstrip("/")
    opener(target)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jrbar", description="Drive the running JR-Bar.")
    commands = parser.add_subparsers(dest="command", required=True)

    status = commands.add_parser("status", help="What the monitor sees now: sessions, asks, quiet.")
    status.add_argument("--json", action="store_true", help="The whole state document as JSON.")

    quiet = commands.add_parser("quiet", help="Quiet JR-Bar for a while (off ends it).")
    quiet.add_argument("duration", nargs="?", help="90s, 15m, 1h, 1h30m, or off")
    quiet.add_argument("--until", help="a time of day instead: 8am, 20:30")
    quiet.add_argument("--until-focus", metavar="NAME", help="until that Focus ends: Sleep, Work, or any")
    quiet.add_argument(
        "--mode", default="dark",
        help="dark (default: no sound, banner or light), mute (keeps the lights on), pause, dim, asks-only",
    )

    snooze = commands.add_parser("snooze", help="Snooze a session's alerts (0 unsnoozes).")
    snooze.add_argument("session", help="a session id, or all")
    snooze.add_argument("duration", help="15m, 1h, ... or off")

    setter = commands.add_parser("set", help="Write one monitor setting by dot-path.")
    setter.add_argument("path", help="e.g. global_brightness_scale or colors.agent_colors.claude")
    setter.add_argument("value", help="JSON (true, 0.4, [\"claude\"]) or a plain string")

    getter = commands.add_parser("get", help="Read one monitor setting by dot-path.")
    getter.add_argument("path")

    confetti = commands.add_parser(
        "confetti", help="Ask for a burst of confetti (fires while the Confetti toy is on)."
    )
    target = confetti.add_mutually_exclusive_group()
    target.add_argument("--session", help="wear this session's colours: its id in jrbar status, or the agent's own")
    target.add_argument("--provider", help="wear this provider's colours: claude, codex, pi, ...")
    target.add_argument(
        "--from-hook",
        action="store_true",
        help="read the session from the hook JSON on stdin (for a Stop hook); never fails the hook",
    )
    confetti.add_argument("--why", help="what earned it, for History and Event Replay")

    toggle = commands.add_parser("toggle", help="Flip or set a quick toggle in the app.")
    toggle.add_argument("name", type=_toggle_name, help=", ".join(TOGGLE_NAMES))
    toggle.add_argument("state", nargs="?", choices=("flip", "on", "off"), default="flip")

    awake = commands.add_parser(
        "awake",
        help="Keep the Mac awake (the app's hold): 2h, 30m, off; -- <command> while it runs.",
        description="Keep the Mac awake. jrbar awake -- <command…> runs the command and holds "
        "the Mac awake until it exits, with its exit status; --pid holds until a running "
        "process exits. The display may still sleep.",
    )
    awake.add_argument("duration", nargs="?", help="omit to hold until turned off")
    awake.add_argument("--until", help="a time of day instead: 8am, 20:30")
    awake.add_argument("--pid", type=int, help="hold until this running process exits")

    deep = commands.add_parser("deepwork", help="Asks-only quiet for a stretch, then what the agents did (off ends it).")
    deep.add_argument("duration", nargs="?", help="25m (default), 50m, 1h, or off")
    deep.add_argument("--until", help="a time of day instead: 11am, 16:30")

    opener = commands.add_parser("open", help="Run any jrbar:// link, e.g. panel/toggle or settings/shortcuts.")
    opener.add_argument("target")
    return parser


def main(
    argv: list[str],
    *,
    socket_path: Path | None = None,
    opener: Callable[[str], None] | None = None,
) -> int:
    # ``jrbar awake -- swift test``: everything after the first ``--`` is the
    # command, word for word, so its own flags never reach this parser.
    held_command: list[str] | None = None
    if argv[:1] == ["awake"] and "--" in argv:
        split = argv.index("--")
        argv, held_command = argv[:split], argv[split + 1 :]
    args = build_parser().parse_args(argv)
    path = socket_path or default_socket_path()

    def connect() -> CoreConnection:
        return CoreConnection(path)

    link = opener or open_link
    try:
        if args.command == "status":
            return cmd_status(args, connect)
        if args.command == "quiet":
            return cmd_quiet(args, connect)
        if args.command == "snooze":
            return cmd_snooze(args, connect)
        if args.command == "set":
            return cmd_set(args, connect)
        if args.command == "get":
            return cmd_get(args, connect)
        if args.command == "confetti":
            return cmd_confetti(args, connect)
        if args.command == "toggle":
            return cmd_toggle(args, link)
        if args.command == "awake":
            if held_command is not None or args.pid is not None:
                if held_command is not None and args.pid is not None:
                    raise ControlError("give a command after -- or --pid, not both", 2)
                if args.duration is not None or args.until is not None:
                    raise ControlError("a hold while a process runs takes no duration", 2)
                if held_command is not None:
                    return cmd_awake_while(held_command, connect)
                return cmd_awake_pid(args.pid, connect)
            return cmd_awake(args, link)
        if args.command == "deepwork":
            return cmd_deepwork(args, link)
        return cmd_open(args, link)
    except ControlError as exc:
        print(f"jrbar {args.command}: {exc}", file=sys.stderr)
        return exc.status


__all__ = ["VERBS", "ControlError", "CoreConnection", "main", "parse_duration", "render_status", "seconds_until"]
