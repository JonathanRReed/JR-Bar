"""``python -m jrbar core``: the production controller, headless, behind
the protocol-1 socket (docs/CORE-PROTOCOL.md).

The controller class is the same one the menu-bar app runs
(``application_composition.compose_status_bar_application``); this module
subclasses its final form and

* skips every AppKit surface in ``applicationDidFinishLaunching_`` (status
  item, menus, hotkeys, windows, the Screen Bar window) while keeping the
  timers, hook ingress, event and cloud sockets, device writers, power
  holds, calendar and remote peers;
* taps the emission seams (``refresh_``, ``record_activity_entries``,
  ``apply_escalation``, ``_dnd_projection_changed``,
  ``sync_virtual_status_device``, ``_apply_hardware_write_result``) to
  publish ``state`` / ``lights`` / ``event`` frames;
* turns ``settings`` into a property with a generation so every save,
  from any code path, republishes the ``settings`` document;
* answers protocol commands on the main thread (the socket thread hands
  each one over with ``performSelectorOnMainThread``).

Everything AppKit is imported lazily so importing this module stays inert.
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

from . import __version__, app_reopen, core_deck, scene_leases
from .ask_lifetime import stale_after_seconds_for
from .attention import quiet_waiting_worker_ids
from .completion_visibility import END_EVENT_NAMES
from .core_auth import CoreAuthority, authority_from_process
from .core_projection import (
    READ_ONLY_SETTINGS,
    DeviceFacts,
    EscalationFacts,
    LightFacts,
    PowerFacts,
    SessionExtras,
    StateProjectionMemo,
    SurfaceFacts,
    build_lights_document,
    build_settings_document,
    build_state_document,
    history_rows,
    light_why,
    origin_document,
    terminal_from_command,
    why_detail,
    why_for_glance,
    working_by_provider,
)
from .core_server import (
    CORE_SOCKET_IN_USE_EXIT,
    SLOW_LANE_RECEIVED_AT,
    CommandError,
    CoreServer,
    CoreSocketInUseError,
    core_socket_occupied,
    default_core_socket_path,
)
from .core_usage_samples import SAMPLES_FILE_NAME, UsageSampleBuffer
from .dashboard_feed import DashboardCache, DashboardHistory
from .env import SERVE_ACCESS_TOKEN_ENV
from .hook_pending import (
    PENDING_STARTUP_BUDGET_SECONDS,
    PendingHookDrainer,
    orphaned_drain_files,
    pending_hook_files,
    pending_line_count,
)
from .login_shell_path import default_login_shell_probe
from .refresh_admission import repaint
from .state_paths import default_state_dir

CORE_VERSION: Final = __version__
LINKED_SYNC_TICK_SECONDS: Final = 1.0
HOOK_BATCH_SECONDS: Final = 0.12
URGENT_HOOK_BATCH_SECONDS: Final = 0.04
SUPERVISION_SECONDS: Final = 2.0
EXTRAS_TTL_SECONDS: Final = 30.0
# How long after a session's last event the daemon keeps re-reading a
# registry record the liveness sweep closed. Long enough for a provider's
# own ``SessionEnd`` to land behind its process's exit, short enough that a
# session that really was killed settles and stops costing a file read.
UNSETTLED_EXTRAS_SECONDS: Final = 60.0
# A live session whose pid the last process table has not seen yet (it is
# younger than the table) is looked up again this soon, or as soon as the
# table worker brings a newer table, whichever comes first.
EXTRAS_TABLE_RETRY_SECONDS: Final = 5.0
# How long ``answer_ask`` waits on the answer surface's worker before it gives
# up and says so. A delivery is a few process reads and one posted key; the
# surface's own budget (answer_local.DELIVERY_BUDGET_SECONDS) is smaller, so
# this only ever fires when the worker itself is wedged.
ANSWER_REPLY_BUDGET_SECONDS: Final = 6.0
MAX_EXTRA_LOOKUPS_PER_BUILD: Final = 6
PREVIEW_MAX_SECONDS: Final = 30.0
# A calibration preview is held, not flashed: the sheet is open for
# minutes while the eye decides, so the device keeps the patch until the
# sheet ends it or this backstop passes -- a dead client must not leave a
# strip lit on a colour nobody asked for. Every `preview_calibration`
# call re-arms the deadline.
CALIBRATION_HOLD_SECONDS: Final = 600.0
# The guided flow's named patches; a literal "#RRGGBB" is also accepted.
CALIBRATION_PATCHES: Final = {
    "white": "#FFFFFF",
    "red": "#FF0000",
    "green": "#00FF00",
    "blue": "#0000FF",
    "grey": "#808080",
}
# The Creator Micro 2: how often the daemon looks for the pad over HID
# (a background enumerate, ~30 ms), how long an inspected keymap stays
# good for planning, how long a setup operation may take (a runtime stop
# of up to 17 s plus the transfer), and how long a device approval may.
DECK_PROBE_SECONDS: Final = 10.0
DECK_INSPECTION_TTL_SECONDS: Final = 120.0
DECK_SETUP_TIMEOUT_SECONDS: Final = 60.0
DECK_APPROVE_TIMEOUT_SECONDS: Final = 15.0
DECK_INTEGRATION_TTL_SECONDS: Final = 2.0
# ``health.detected`` re-runs the reviewed installed-agent markers at most
# this often: the scan is a few dozen lstats, but ``state`` rebuilds on
# every refresh and "is the CLI still installed" does not move that fast.
DETECTED_AGENTS_TTL_SECONDS: Final = 60.0
# While the login-shell PATH probe has not answered, the scan is repeated
# this soon: a CLI that lives only in a login-shell directory is unknown,
# and the answer is due any moment (login_shell_path).
DETECTED_AGENTS_PENDING_TTL_SECONDS: Final = 2.0
# Display kinds a live claim arms for a bounded window only. The lights
# document reads the kind the last sync recorded; when the write path
# misses, that record survives the claim by hours -- a dead quota blink
# reported itself as "capacity" long after its window closed. A recorded
# kind past its own deadline cannot still be playing, so the why falls
# back to the glance.
_TRANSIENT_KIND_DEADLINE: Final = {
    "quota_alert": "quota_blink_until",
    "reset_celebration": "quota_reset_celebration_until",
    "connection_notice": "connection_notice_until",
    "reminders": "reminders_glow_until",
    "calendar": "calendar_glow_until",
    "completion": "completion_sweep_until",
    "all_clear": "all_clear_until",
    "peek": "peek_until",
    "signal_test": "test_signal_until",
}
_HEALTHY_DIAGNOSTIC_CODES: Final = frozenset(
    {
        "source_checkout",
        "installed_package",
        "packaged_bundle",
        "not_applicable",
        "verified",
        "installed",
        "private",
        "configured",
        "healthy",
        "bounded",
        "connected",
    }
)


def _running_commit() -> str | None:
    """The commit this daemon runs: ``JRBAR_COMMIT`` from an installed
    deployment (scripts/install-agents.sh), else the checkout's HEAD."""
    explicit = os.environ.get("JRBAR_COMMIT")
    if explicit:
        return explicit
    root = Path(__file__).resolve().parents[2]
    if not (root / ".git").exists():
        return None
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = completed.stdout.strip()
    return value or None


def mono_to_epoch(value: object) -> float | None:
    """A ``time.monotonic()`` reading as wall-clock epoch seconds."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return time.time() + (float(value) - time.monotonic())


def anchored_since(
    memo: tuple[float, float] | None,
    blocked_since: object,
    *,
    wall: Callable[[], float] = time.time,
    mono: Callable[[], float] = time.monotonic,
) -> tuple[tuple[float, float] | None, float | None]:
    """The wall-clock epoch an escalation episode began, fixed once.

    ``blocked_since`` is a ``time.monotonic()`` stamp, and that clock stands
    still while the Mac sleeps. Converting it afresh on every state build
    (``mono_to_epoch``) slides the epoch forward by the length of each nap,
    so the light says the ask waited less than the ask's own ``opened_at``
    shows. The epoch is worked out when the stamp first appears and kept
    with it in ``memo``; a different stamp (a new oldest ask, Resume
    Escalation) is a new episode and anchors again. Returns the memo to
    keep and the epoch, both ``None`` when nothing is blocking."""
    if blocked_since is None or isinstance(blocked_since, bool) or not isinstance(blocked_since, (int, float)):
        return None, None
    value = float(blocked_since)
    if memo is not None and memo[0] == value:
        return memo, memo[1]
    epoch = wall() - (mono() - value)
    return (value, epoch), epoch


def split_path(path: str) -> list[str | int]:
    parts: list[str | int] = []
    for piece in str(path).split("."):
        if not piece:
            continue
        parts.append(int(piece) if piece.isascii() and piece.isdigit() else piece)
    return parts


def get_path(root: Any, path: str) -> tuple[Any, bool]:
    path = "colors.blend_mode" if path == "colors.mix_mode" else path
    node = root
    for part in split_path(path):
        if isinstance(part, int):
            if not isinstance(node, list) or not 0 <= part < len(node):
                return None, False
            node = node[part]
        else:
            if not isinstance(node, dict) or part not in node:
                return None, False
            node = node[part]
    return node, True


def set_path(root: Any, path: str, value: Any) -> bool:
    path = "colors.blend_mode" if path == "colors.mix_mode" else path
    parts = split_path(path)
    if not parts:
        return False
    node = root
    for part in parts[:-1]:
        if isinstance(part, int):
            if not isinstance(node, list) or not 0 <= part < len(node):
                return False
            node = node[part]
        else:
            if not isinstance(node, dict):
                return False
            node = node.setdefault(part, {})
    leaf = parts[-1]
    if isinstance(leaf, int):
        if not isinstance(node, list) or not 0 <= leaf < len(node):
            return False
        node[leaf] = value
        return True
    if not isinstance(node, dict):
        return False
    node[leaf] = value
    return True


def plan_extra_lookups(
    agent_ids: list[str],
    cached: dict[str, tuple[float, Any]],
    *,
    now: float,
    ttl: float,
    budget: int,
) -> list[str]:
    """Which sessions get a registry / session-title lookup this build.

    Never-looked-up sessions come first, then the stalest expired entries,
    within ``budget``: refreshing the same first few every build starved
    everything after them of a label (each expired at the same moment, so
    the budget went to the same ids every time)."""
    fresh: list[str] = []
    expired: list[tuple[float, str]] = []
    for agent_id in agent_ids:
        entry = cached.get(agent_id)
        if entry is None:
            fresh.append(agent_id)
        elif now - entry[0] >= ttl:
            expired.append((entry[0], agent_id))
    expired.sort()
    chosen = fresh[:budget]
    chosen.extend(agent_id for _at, agent_id in expired[: max(0, budget - len(chosen))])
    return chosen


# Paths whose values move on every build without the document having
# changed: a stamped clock, monotonic ages, and now-relative forecasts.
# ``*`` matches any mapping key or list index. Comparing significance
# without them is what makes an unchanged projection skip its broadcast --
# the server's byte-level dedupe can never fire while these fields tick.
# A missed field degrades to the old publish-everything behaviour, never
# to wrong data.
# The other side of the same coin: a volatile field is only as fresh as the
# last broadcast that went out, and a quiet rebuild sends nothing. A client
# that prints one verbatim shows a stale number, so it works the value out
# from a stamp in a document it holds (the app ages a light's wait from the
# state document's session times and reads ``seconds_in_state`` only as a
# fallback).
_VOLATILE_DOC_PATHS: dict[str, tuple[tuple[str, ...], ...]] = {
    "state": (
        ("now",),
        ("generation",),
        ("health", "sources", "*", "heard_age_seconds"),
        ("health", "intake", "silence_seconds"),
        ("usage", "providers", "*", "forecast", "exhausts_at"),
        ("usage", "providers", "*", "windows", "*", "forecast", "exhausts_at"),
        # How old a quota reading is grows with the clock. Sending the whole
        # usage slice each time it ticked was four fifths of the state bytes
        # on a working Mac (measured 2026-11-14). The app ages a reading
        # from ``read_at`` on its own clock; a new read, a reset or a state
        # change still earns a broadcast.
        ("usage", "providers", "*", "last_good_age_seconds"),
        # Battery estimates move on every read; a percent step or a plug
        # change is what earns a broadcast.
        ("power", "battery", "minutes_left"),
        ("power", "battery", "minutes_to_full"),
        ("power", "battery", "draw_watts"),
        ("power", "battery", "temperature_c"),
        ("power", "battery", "runway", "minutes_left"),
        # A device's write health moves with every write; starting or
        # stopping failing, or a new reason, is what earns a broadcast. The
        # refusal count and stamp tick with every retry of a dead device.
        ("devices", "*", "write_health", "latency_ms"),
        ("devices", "*", "write_health", "writes"),
        ("devices", "*", "write_health", "transformed"),
        ("devices", "*", "write_health", "refused"),
        ("devices", "*", "write_health", "last_refusal_at"),
    ),
    "lights": (
        ("now",),
        ("generation",),
        # A duration that grows every second, not a stamp: a client that
        # prints it as received shows the value of the last broadcast.
        ("surfaces", "*", "why_detail", "seconds_in_state"),
        # The product of the dimming steps, to three places: it drifts with
        # the ambient sensor while the light looks the same. A surface's own
        # brightness, its program and the list of dimming steps are what a
        # person can see change, and each of those earns a broadcast that
        # carries the factor with it.
        ("surfaces", "*", "why_detail", "brightness_factor"),
        ("linked_skew_at",),
        ("linked_skew_ms",),
        ("auto_dim", "lux"),
        ("auto_dim", "factor"),
        # The sensor's value, smoothed and raw: it moves with every read,
        # and the brightness it earns already shows in the surfaces.
        ("auto_dim", "reading"),
        ("auto_dim", "raw"),
        # The Dot's phase error drifts by tenths of a millisecond between
        # reads; the sync tick sends the frame itself when it reaches
        # another 5 ms step or crosses the tolerance (readout_mark).
        ("dot_link", "phase_error_ms"),
    ),
}


def _path_is_volatile(path: tuple[str, ...], volatile: tuple[tuple[str, ...], ...]) -> bool:
    return any(
        len(pattern) == len(path)
        and all(segment == "*" or segment == part for segment, part in zip(pattern, path))
        for pattern in volatile
    )


def _equal_ignoring_volatile(a: Any, b: Any, path: tuple[str, ...], volatile) -> bool:
    if _path_is_volatile(path, volatile):
        return True
    if isinstance(a, dict) and isinstance(b, dict):
        for key in a.keys() ^ b.keys():
            if not _path_is_volatile((*path, str(key)), volatile):
                return False
        return all(
            _equal_ignoring_volatile(a[key], b[key], (*path, str(key)), volatile)
            for key in a.keys() & b.keys()
        )
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(
            _equal_ignoring_volatile(x, y, (*path, str(index)), volatile)
            for index, (x, y) in enumerate(zip(a, b))
        )
    return type(a) is type(b) and a == b


_VOLATILE_END: Final = object()


def _volatile_trie(patterns: tuple[tuple[str, ...], ...]) -> dict:
    root: dict = {}
    for pattern in patterns:
        node = root
        for segment in pattern:
            node = node.setdefault(segment, {})
        node[_VOLATILE_END] = True
    return root


_VOLATILE_TRIES: Final = {kind: _volatile_trie(patterns) for kind, patterns in _VOLATILE_DOC_PATHS.items()}


def _trie_children(nodes: tuple[dict, ...], key: str) -> tuple[dict, ...]:
    children = []
    for node in nodes:
        child = node.get(key)
        if child is not None:
            children.append(child)
        star = node.get("*")
        if star is not None:
            children.append(star)
    return tuple(children)


def _equal_significant(a: Any, b: Any, nodes: tuple[dict, ...]) -> bool:
    if not nodes:
        if not isinstance(a, (dict, list, tuple)):
            return type(a) is type(b) and a == b
        # No volatile path runs through this subtree: one comparison in C.
        # Only when that says "different" does the exact walk run, so a
        # list against a tuple of the same items still counts as equal.
        return a == b or _equal_ignoring_volatile(a, b, (), ())
    if any(_VOLATILE_END in node for node in nodes):
        return True
    if isinstance(a, dict) and isinstance(b, dict):
        for key in a.keys() ^ b.keys():
            if not any(_VOLATILE_END in node for node in _trie_children(nodes, str(key))):
                return False
        return all(
            _equal_significant(a[key], b[key], _trie_children(nodes, str(key)))
            for key in a.keys() & b.keys()
        )
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(
            _equal_significant(x, y, _trie_children(nodes, str(index)))
            for index, (x, y) in enumerate(zip(a, b))
        )
    return type(a) is type(b) and a == b


def doc_significant_equal(kind: str, a: Any, b: Any) -> bool:
    """True when two builds of the same document differ only in volatile
    fields -- the ones that tick without a state change.

    Only the branches a volatile path runs through are walked in Python;
    every other subtree is one ``==`` in C (2.2 ms a state document before,
    about 0.03 ms now). A value compared on its own keeps its type, as
    before: ``1`` and ``1.0`` differ. Inside a list or mapping that no
    volatile path runs through, numbers compare by value, so a ``1`` there
    becoming ``1.0`` (or ``True`` becoming ``1``) with nothing else changed
    no longer earns a broadcast of an equal value."""
    trie = _VOLATILE_TRIES.get(kind)
    return _equal_significant(a, b, (trie,) if trie else ())


def screen_bar_anchor(own: float | None, hardware: float | None, *, linked: bool) -> float | None:
    """The Screen Bar's playback anchor. Linked to a strip it follows the
    strip's write-completion moment: the strip loops from there and never
    re-anchors on a Screen Bar re-sync, so the bar must not either."""
    if linked and hardware is not None:
        return hardware
    return own


def device_transitions(
    previous: dict[tuple[str, str, str], str] | None, devices: list[Any]
) -> tuple[dict[tuple[str, str, str], str], list[tuple[str, str, str]]]:
    """Track mounted strips by their device identity and volume."""
    from .daemon_controller import device_connection_signature, device_identity_rekeys

    names = {device.device_id: device.name for device in devices if device.connected}
    current = {entry: names[entry[0]] for entry in device_connection_signature(devices)}
    if previous is None:
        return current, []
    rekeys = device_identity_rekeys(previous, current)
    new_ids = {entry[0] for entry in current}
    events = [
        ("device_connected", name, entry[0])
        for entry, name in current.items() if entry not in previous and entry[0] not in rekeys.values()
    ]
    events.extend(
        ("device_disconnected", name, entry[0])
        for entry, name in previous.items() if entry[0] not in new_ids and entry[0] not in rekeys
    )
    return current, events


def settings_from_document(document: dict[str, Any], *, scratch_dir: Path | None = None):
    """Round a settings dict through the real loader's rules (validation,
    defaults, the schema gates), in memory. The JSON round trip hands the
    loader exactly the values a file on disk would; the temp file this used
    to write and read back cost a Settings toggle opens, chmods and a
    virus-scanner pass on the run loop. ``scratch_dir`` is accepted for old
    callers and no longer written."""
    from .settings import settings_from_mapping

    return settings_from_mapping(json.loads(json.dumps(document)))


class CoreCommandBox:
    """One command crossing from the socket thread to the main thread."""

    __slots__ = ("args", "error", "name", "result")

    def __init__(self, name: str, args: dict[str, Any]) -> None:
        self.name = name
        self.args = args
        self.result: Any = None
        self.error: CommandError | None = None


class CoreCallableBox:
    """A callable crossing to the main thread -- ``runCoreCallable:``.

    For commands that run off the main thread (``main_thread=False``) but
    still need a short critical section there: touching AppKit, the
    command journal (not thread-safe), or controller state other threads
    read.
    """

    __slots__ = ("callable", "error", "result")

    def __init__(self, callable_: Callable[[], Any]) -> None:
        self.callable = callable_
        self.result: Any = None
        self.error: BaseException | None = None


@dataclass(slots=True)
class _Preview:
    program: str
    until_monotonic: float
    started_epoch: float
    device_ids: tuple[str, ...]
    # A held preview owns its devices' write path until it ends or expires;
    # a `preview_program` flash does not -- three seconds can ride out one
    # refresh, a ten-minute calibration hold cannot.
    held: bool = False
    # For a companion lit only to be matched against (the strip beside a
    # Dot under calibration): the primary session's device id, so ending or
    # applying on the Dot drops the strip's patch too.
    companion_of: str | None = None
    channel_gains: tuple[float, float, float] | None = None


@dataclass(frozen=True, slots=True)
class CommandSpec:
    handler: Callable[[Any, dict[str, Any]], Any]
    main_thread: bool = True


_CLASS_CACHE: dict[type, type] = {}
_MAIN_THREAD_COMMANDS: dict[str, CommandSpec] = {}
# Tests replace these; production resolves them lazily from Foundation/AppKit.
NSTimer: Any = None
NSApp: Any = None


def _timer_api():
    if NSTimer is not None:
        return NSTimer
    from .daemon_loop import Timer as timer

    return timer


def _application():
    if NSApp is not None:
        return NSApp
    from .daemon_loop import application

    return application()


def _schedule_timer(interval: float, target, selector: str, repeats: bool):
    return _timer_api().scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
        interval, target, selector, None, repeats
    )


def command(name: str, *, main_thread: bool = True):
    def register(function):
        _MAIN_THREAD_COMMANDS[name] = CommandSpec(function, main_thread)
        return function

    return register


def command_names() -> tuple[str, ...]:
    return tuple(sorted(_MAIN_THREAD_COMMANDS))


# --- command handlers (self is the headless controller) ----------------------


def _find_status(self, session: object):
    if not isinstance(session, str) or not session:
        raise CommandError("invalid_args", "session is required")
    snapshot = getattr(self, "last_snapshot", None)
    if snapshot is None:
        raise CommandError("not_found", "no snapshot yet")
    for status in (*snapshot.statuses, *getattr(snapshot, "stale_statuses", ())):
        if status.agent_id == session:
            return status
    raise CommandError("not_found", "no such session")


def _find_open_status(self, session: object):
    try:
        return _find_status(self, session)
    except CommandError as error:
        if error.code != "not_found":
            raise
        from .models import AgentStatus

        lookup = getattr(getattr(self, "monitor", None), "cached_open_status", None)
        cached = lookup(session) if callable(lookup) else None
        if isinstance(cached, AgentStatus) and cached.t3_thread_id:
            return cached
        service = getattr(self, "_t3_snapshot_service", None)
        if service is not None:
            observation = service.observation()
            if observation.available and observation.reason is None:
                for status in observation.statuses:
                    if status.agent_id == session and status.t3_thread_id:
                        return status
        raise


def _command_journal(self):
    """The durable command ledger, lazily loaded from the state dir.

    ``answer_ask`` writes its intent before the effect so a crash
    mid-answer leaves an ``accepted`` record — outcome unknown — and a
    retried command id replays its first receipt instead of re-typing.
    A journal that cannot load or persist degrades to memory-only: the
    answer path still runs, the ledger simply forgets on restart.
    """
    journal = getattr(self, "_jrbar_command_journal", None)
    if journal is None:
        from .command_journal import CommandJournal
        try:
            journal = CommandJournal.load(default_state_dir())
        except Exception:
            journal = CommandJournal()
        self._jrbar_command_journal = journal
    return journal


def _ask_event_identity(status, operator_state: object = None) -> str | None:
    """The episode identity the ask diff and events are keyed on.

    The canonical request's episode identity when the status carries one;
    ``None`` when it does not (a legacy-path ask). ``None`` is the honest
    "cannot prove replacement": the diff then falls back to session presence,
    exactly as before this field existed.
    """
    if operator_state is not None:
        from .core_projection import _request_for_status, ask_request_identity

        request = _request_for_status(operator_state, status)
        if request is not None:
            return ask_request_identity(request)
    request_key = getattr(status, "request_key", None)
    if request_key is None:
        return None
    try:
        from .announcer_stack import announcer_alert_identity

        return str(announcer_alert_identity(request_key).value)
    except Exception:
        return None


def _diff_ask_episodes(previous: dict, current: dict, *, retained=frozenset()) -> list[tuple[str, str, object, str | None]]:
    """(kind, agent_id, status, request_identity) for the ask-set change.

    Keyed by session AND episode: a session present on both sides whose
    request identity moved emits ``ask_resolved`` for the old episode and
    ``ask_opened`` for the new one — a surface holding A's card never has
    it silently become B. Identities of ``None`` (unmodelled asks) never
    prove a replacement; presence alone decides, as before.
    """
    events: list[tuple[str, str, object, str | None]] = []
    def closes(status) -> bool:
        return not getattr(status, "ask_quieted", False) or getattr(status, "request_key", None) not in retained

    for agent_id, (status, identity) in current.items():
        quieted = getattr(status, "ask_quieted", False)
        previous_entry = previous.get(agent_id)
        if previous_entry is None:
            if not quieted:
                events.append(("ask_opened", agent_id, status, identity))
            continue
        prev_status, prev_identity = previous_entry
        if identity is not None and prev_identity is not None and identity != prev_identity:
            if closes(prev_status):
                events.append(("ask_resolved", agent_id, prev_status, prev_identity))
            if not quieted:
                events.append(("ask_opened", agent_id, status, identity))
        elif not quieted and getattr(prev_status, "ask_quieted", False):
            events.append(("ask_opened", agent_id, status, identity))
    for agent_id, (status, identity) in previous.items():
        if agent_id not in current and closes(status):
            events.append(("ask_resolved", agent_id, status, identity))
    return events


@command("open_session", main_thread=False)
def _cmd_open_session(self, args):
    """Open a session: raise a live one's own window, resume an ended one.

    Runs on the socket thread, not the main run loop: finding and raising a
    session's window is a process-table walk, osascript and tmux calls --
    seconds on the first open, while macOS asks for Automation consent --
    and on the main thread that stalls every refresh and timer behind it.
    The row, its extras, Settings and the controller's own open ladder are
    main-thread state and hop over through ``_core_on_main``.
    """
    on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())
    status = on_main(lambda: _find_open_status(self, args.get("session")))
    # A live CLI session already has a window: raise that tab, pane or
    # Ghostty terminal instead of starting a second ``--resume`` process;
    # an ended one resumes in the terminal it ran in (answer_surfaces.py).
    # ``None`` is a remote or app-hosted session, an explicit app/VS Code
    # choice, or no record of its terminal: the ladder below.
    from .answer_surfaces import open_session_surface
    from .session_navigation import controller_t3_target

    hosted = on_main(lambda: controller_t3_target(self, status))
    raised = None if hosted is not None else open_session_surface(self, status, args, on_main=on_main)
    if raised is not None:
        return raised

    def ladder():
        self.open_session(
            status, args.get("action") if isinstance(args.get("action"), str) else None, remember=False
        )
        extras = self._core_extras_for(status)
        return {
            "session": status.agent_id,
            **({"open_target": hosted.to_dict()} if hosted else {}),
            "activated": "T3 Code" if hosted else (extras.terminal or {}).get("app") if extras is not None else None,
            "origin": extras.origin if extras is not None else None,
        }

    return on_main(ladder)


@command("answer_ask", main_thread=False)
def _cmd_answer_ask(self, args):
    """Answer one live ask in the session's own terminal.

    The whole command is one round trip: the answer goes through the reviewed
    ``local.answer_in_place`` surface (answer_local.py) on the runtime's
    worker, and this handler waits for that surface's own verdict so the reply
    says what actually happened rather than "dispatched". Every refusal code
    the surface can produce is documented in docs/CORE-PROTOCOL.md.

    ``only_if_frontmost`` (default true) does not gate the safety checks --
    nothing does. False means "raise the session's terminal first"; the same
    chain then runs against whatever is genuinely in front.

    Runs on the socket thread, not the main run loop: the surface verdict
    wait is up to ``ANSWER_REPLY_BUDGET_SECONDS`` and holding it on the main
    thread stalls every refresh, timer and other command behind it. The
    pieces that are main-thread state -- the journal (not thread-safe), the
    answer controller's in-flight bookkeeping, the refresh -- hop over
    through ``_core_on_main``.
    """
    on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())
    lock = getattr(self, "_core_answer_ask_lock", None)
    if lock is None:
        # A controller built before the socket server (or a test stub)
        # still gets mutual exclusion once the attribute lands.
        lock = threading.Lock()
        try:
            self._core_answer_ask_lock = lock
        except Exception:
            pass
    from .announcer_stack import announcer_alert_identity
    from .answer_controller import AnswerBrowserCommand
    from .answer_in_place import MAX_ANSWER_REPLY_LENGTH, AnswerActionKind
    from .answer_local import raise_application, session_host

    status = _find_status(self, args.get("session"))
    if getattr(status, "restored_ask", False) is True:
        raise CommandError("stale_request", "This ask was restored after a restart. Answer it in the agent's session.")
    backlog_gate = getattr(self, "_core_backlog_gate", None)
    if backlog_gate is not None and not backlog_gate.is_set():
        raise CommandError(
            "stale_ask",
            "JR-Bar is still catching up on earlier hook events; answer in the agent's window or wait a moment.",
        )
    # The decide lane first: a PermissionRequest the agent's own hook is
    # holding for JR-Bar is answered by replying to that hook, from any
    # terminal, with nothing typed (answer_decisions.py). ``None`` is "not
    # held here" and the keystroke path below takes it as before.
    from .answer_decisions import answer_through_decision_lane

    lane_reply = answer_through_decision_lane(
        self, status, args, journal_for=_command_journal, on_main=on_main
    )
    if lane_reply is not None:
        return lane_reply
    decision = str(args.get("decision") or "approve").lower()
    if decision not in ("approve", "deny"):
        raise CommandError("invalid_args", "decision must be approve or deny")
    reply_text = args.get("reply_text")
    if reply_text is not None:
        # An ``input`` ask takes the words themselves: normalized to one
        # bounded printable line here, then typed into the session's
        # terminal and submitted by the same fenced surface.
        if type(reply_text) is not str:
            raise CommandError("invalid_args", "reply_text must be a string")
        normalized = " ".join(reply_text.split())[:MAX_ANSWER_REPLY_LENGTH]
        if not normalized or not normalized.isprintable():
            raise CommandError(
                "invalid_args", "reply_text must be non-empty printable text"
            )
        reply_text = normalized
    from .core_projection import (
        _request_for_status,
        ask_request_identity,
        request_lacks_call_identity,
    )

    state = getattr(self, "current_operator_state", None)
    request = _request_for_status(state, status)
    if request is None:
        raise CommandError("not_found", "no live ask for that session")
    if request_lacks_call_identity(request):
        raise CommandError(
            "unsupported",
            "This oversized ask lacks a unique call identity; answer it in the agent's own window.",
        )
    # A card pinned to one request must never answer its replacement: when
    # the caller names the ask it is looking at, a different live request
    # refuses BEFORE anything is armed or typed (T07). An identity the
    # daemon cannot even compute cannot verify — same refusal.
    expected_request = args.get("request")
    if expected_request is not None:
        live_identity = ask_request_identity(request)
        if expected_request != live_identity:
            raise CommandError(
                "stale_request",
                "that request was replaced — the card is stale; answer the current ask",
            )
    if getattr(request, "quieted", False):
        raise CommandError("stale_ask", "This ask was probably answered. Open the session to check.")
    from .provider_facts import ObservationAuthority

    if getattr(request, "_observation_authority", None) is ObservationAuthority.RESTORED_LAST_KNOWN:
        raise CommandError("stale_request", "This ask was restored after a restart. Answer it in the agent's session.")
    surface = getattr(self, "local_answer_surface", None)
    if surface is None:
        raise CommandError("unsupported", "no local answer surface is registered")
    from .command_journal import STATUS_ACCEPTED, STATUS_COMPLETED
    # The journal is lazily created and not thread-safe: the getter hops
    # to main so two socket threads cannot race the one-time load.
    journal = on_main(lambda: _command_journal(self))
    command_id = args.get("command_id")
    if type(command_id) is not str or not command_id:
        command_id = None
    record = on_main(
        lambda: journal.begin(
            "answer_ask",
            {"session": status.agent_id,
             "decision": "reply" if reply_text is not None else decision,
             "request": expected_request},
            command_id=command_id,
        )
    )
    if record.status != STATUS_ACCEPTED:
        # A retry of a settled command replays its first receipt — the
        # second send never re-types an answer (T09/T70).
        if record.status == STATUS_COMPLETED and record.receipt is not None:
            return {**record.receipt, "replayed": True}
        raise CommandError(
            (record.error or {}).get("code", "send_failed"),
            (record.error or {}).get("message", "that command already failed"),
        )
    # One in-flight answer at a time: the surface's completed event is
    # shared, so a second command must not arm it while the first waits.
    with lock:
        if not bool(args.get("only_if_frontmost", True)):
            # Explicitly asked to answer a terminal that is not in front: raise it,
            # then let the unchanged check chain decide. Never a bypass.
            # The session's own tab, tmux pane or Ghostty terminal first
            # (answer_surfaces.py), so the focused-target proof can pass;
            # the app-level raise below stays the fallback.
            from .answer_surfaces import raise_for_answer

            raise_for_answer(self, status, on_main=on_main)
            host = session_host(
                getattr(status, "provider", None),
                getattr(status, "session_id", None),
                getattr(status, "origin", None),
            )
            for bundle_id in sorted(host.bundle_ids):
                if raise_application(bundle_id):
                    break
        command_payload = AnswerBrowserCommand(
            work_key=request.key.work_key,
            generation=state.generation,
            request_identity=announcer_alert_identity(request.key),
            action=(
                AnswerActionKind.REPLY
                if reply_text is not None
                else AnswerActionKind.APPROVE
                if decision == "approve"
                else AnswerActionKind.DENY
            ),
            reply_text=reply_text,
        )
        snapshot = self.last_snapshot
        surface.arm()
        try:
            accepted = on_main(
                lambda: self.answer_controller.perform_browser_answer(
                    command_payload, state, tuple(snapshot.statuses)
                )
            )
            if not accepted:
                raise CommandError("unsupported", "this ask cannot be answered from here")
            # The long pole: wait on the socket thread so the main run
            # loop keeps driving timers, refreshes and other commands.
            if not surface.completed.wait(ANSWER_REPLY_BUDGET_SECONDS):
                raise CommandError("busy", "answering did not finish in time")
            outcome = surface.last_outcome
            if outcome is None:
                raise CommandError("send_failed", "the answer surface reported nothing")
            if not outcome.delivered:
                raise CommandError(outcome.code, outcome.message)
        except CommandError as error:
            # The journal settles as the same refusal the caller sees — a
            # retry of this command id replays that verdict, never re-runs.
            on_main(
                lambda error=error: journal.settle(
                    record.command_id,
                    error={"code": error.code, "message": str(error)})
            )
            raise
        except Exception as error:
            # Anything else that goes wrong after the intent was recorded
            # settles it too: left open it would read "outcome unknown" for
            # a month and a retry of the same id would run the answer again.
            on_main(
                lambda error=error: journal.settle(
                    record.command_id,
                    error={"code": "internal", "message": error.__class__.__name__})
            )
            raise
    on_main(lambda: repaint(self))
    result = {
        "session": status.agent_id,
        "decision": "reply" if reply_text is not None else decision,
        "answered": True,
        **outcome.document(),
    }
    on_main(lambda: journal.settle(record.command_id, receipt=result))
    return result


#: "Quiet this run" reaches next morning at most; a week is past any use.
MAX_RUN_SNOOZE_SECONDS: Final = 7 * 86_400


def _set_run_snooze(self, status, seconds: float) -> bool:
    """One run's own snooze on the mailbox (snooze_scope.py): quiet its
    exact key for ``seconds``, or lift it (``seconds <= 0``). True when the
    stored preferences changed."""
    from .snooze_scope import with_run_snooze, without_run_snooze

    work_key = getattr(status, "work_key", None)
    if work_key is None:
        return False
    now = time.time()
    preferences = tuple(getattr(self, "mailbox_preferences", ()) or ())
    if seconds > 0:
        updated = with_run_snooze(preferences, work_key, now=now, until=now + seconds)
    else:
        updated = without_run_snooze(preferences, work_key, now=now)
    if updated == preferences:
        return False
    self._publish_mailbox_preferences(updated)
    return True


@command("snooze")
def _cmd_snooze(self, args):
    from .agent_browser_payloads import AgentBrowserActionPayload
    from .navigation_policy import OperatorActionKind

    seconds = float(args.get("seconds") or 0)
    session = args.get("session") or "all"
    scope = args.get("scope") or "family"
    if scope not in ("family", "run"):
        raise CommandError("invalid_args", "scope must be family or run")
    state = getattr(self, "current_operator_state", None)
    if state is None:
        raise CommandError("not_found", "no operator state yet")
    if scope == "run":
        # "Quiet this run": that row alone, never its family -- the exact
        # length asked for, not the family snooze's presets.
        if session == "all":
            raise CommandError("invalid_args", "a run snooze names one session")
        if seconds > MAX_RUN_SNOOZE_SECONDS:
            raise CommandError("invalid_args", "a run stays quiet for a week at most")
        status = _find_status(self, session)
        if getattr(status, "work_key", None) is None:
            raise CommandError("unsupported", "that row has no run of its own to quiet")
        try:
            _set_run_snooze(self, status, seconds)
        except (OSError, ValueError) as exc:
            raise CommandError("send_failed", f"could not save the snooze: {exc}") from None
        repaint(self)
        # What quiets the row now: its own deadline, or the family snooze
        # already in force that a run's never replaces.
        return {
            "sessions": [status.agent_id],
            "until": self._core_snoozed_untils([status]).get(status.agent_id),
            "scope": "run",
        }
    if session == "all":
        if seconds <= 0:
            # Unsnooze-all means every family actually snoozed — quiet
            # working rows too, not just the sessions currently asking.
            snapshot = getattr(self, "last_snapshot", None)
            pool = [*snapshot.statuses, *getattr(snapshot, "stale_statuses", ())] if snapshot else []
            snoozed = set(self._core_snoozed_untils(pool))
            targets = [status for status in pool if status.agent_id in snoozed]
        else:
            targets = list(self._core_ask_statuses())
    else:
        targets = [_find_status(self, session)]
    applied: list[str] = []
    for status in targets:
        work_key = getattr(status, "work_key", None)
        if work_key is None:
            continue
        if seconds <= 0:
            # Unsnooze lifts whatever quiets the row: its family's snooze
            # and its own run snooze alike.
            try:
                if _set_run_snooze(self, status, 0):
                    applied.append(status.agent_id)
            except Exception as exc:
                self._core_log(f"unsnooze failed for {self._core_label(status)}: {exc}")
            payload = AgentBrowserActionPayload(work_key, state.generation, OperatorActionKind.UNSNOOZE)
        else:
            preset = "15-minutes" if seconds <= 900 else "1-hour" if seconds <= 3600 else "tomorrow"
            payload = AgentBrowserActionPayload(
                work_key, state.generation, OperatorActionKind.SNOOZE, snooze_preset=preset
            )
        try:
            if self._apply_preference_action(payload) and status.agent_id not in applied:
                applied.append(status.agent_id)
        except Exception as exc:
            self._core_log(f"snooze failed for {self._core_label(status)}: {exc}")
    repaint(self)
    return {"sessions": applied, "until": (time.time() + seconds) if seconds > 0 else None, "scope": "family"}


@command("clear_completed")
def _cmd_clear_completed(self, args):
    """Acknowledge every finished-or-stale row the panel is listing.

    Not "clear recent completions": the rows the user is looking at, whatever
    made them stop -- a Stop, a closed terminal, a process that died, a source
    that went quiet. Afterwards ``state.sessions`` holds only live sessions and
    the rest are in ``list_history``. ``sessions`` may name a subset;
    ``"all"`` (the default) takes the lot.
    """
    import secrets

    from .clear_agents import ClearAgentsPlanError, plan_clear_agents_commit
    from .completion_visibility import project_clearable_sessions

    snapshot = getattr(self, "last_snapshot", None)
    if snapshot is None:
        raise CommandError("not_found", "no snapshot yet")
    if getattr(self, "_clear_agents_operation_pending", False):
        raise CommandError("busy", "a clear is already in flight")
    requested = args.get("sessions")
    if requested in (None, "all", "*"):
        session_ids = None
    elif isinstance(requested, (list, tuple)):
        session_ids = [str(value) for value in requested if isinstance(value, str)]
        if not session_ids:
            return {"batch": None, "cleared": []}
    else:
        raise CommandError("invalid_args", "sessions must be a list or \"all\"")
    with self._core_lock:
        listed = [
            str(row.get("id") or "")
            for row in (self._core_documents.get("state") or {}).get("sessions") or ()
        ]
    if not listed:
        # No published document yet (a command before the first refresh):
        # fall back to the snapshot's own rows.
        listed = [
            str(getattr(status, "agent_id", ""))
            for status in (*snapshot.statuses, *getattr(snapshot, "stale_statuses", ()))
        ]
    try:
        preview = project_clearable_sessions(
            (*snapshot.statuses, *getattr(snapshot, "stale_statuses", ())),
            listed_ids=listed,
            state=self.clear_agents_state,
            now_epoch=time.time(),
            session_ids=session_ids,
        )
        if preview.clearable_count <= 0:
            return {"batch": None, "cleared": []}
        plan = plan_clear_agents_commit(
            preview,
            preview,
            self.clear_agents_state,
            batch_id=secrets.token_hex(16),
            committed_at_epoch=time.time(),
        )
    except ClearAgentsPlanError as error:
        raise CommandError("refused", str(getattr(error, "reason", error))) from error
    except (TypeError, ValueError) as error:
        raise CommandError("internal", str(error)) from error
    self._clear_agents_preview = preview
    _apply_clear_agents_plan(self, plan)
    # Every acknowledged row, not only the twenty the popover previews.
    cleared = sorted({key.agent_id for key in plan.batch_receipt.newly_added_keys})
    return {"batch": plan.batch_receipt.batch_id, "cleared": cleared}


def _apply_clear_agents_plan(self, plan) -> None:
    """Save the receipts and republish, in order, on this thread.

    The menu's own path hands the write to the persistence writer and picks
    the result up later on the main thread. A command has to answer now: the
    reply says the rows are gone, so the next ``state`` must already agree.
    """
    from .clear_agents_store import save_clear_agents_state

    try:
        save_clear_agents_state(self.clear_agents_path, plan.next_state)
    except (OSError, TypeError, ValueError) as error:
        raise CommandError("refused", f"could not save the clear receipts: {error}") from error
    self.clear_agents_state = plan.next_state
    self._core_publish_state()


@command("undo_clear")
def _cmd_undo_clear(self, args):
    """Put a cleared batch back, inside its 300 s window.

    The rows return to ``state.sessions`` exactly as they were: the undo
    removes the receipts, and visibility is recomputed from them.
    """
    from .clear_agents import ClearAgentsPlanError, plan_clear_agents_undo

    latest = self.clear_agents_state.latest_batch
    batch = str(args.get("batch") or (latest.batch_id if latest is not None else ""))
    if latest is None or latest.batch_id != batch:
        raise CommandError("not_found", "no such batch")
    try:
        plan = plan_clear_agents_undo(self.clear_agents_state, batch_id=batch, now_epoch=time.time())
    except ClearAgentsPlanError as error:
        reason = getattr(getattr(error, "reason", None), "value", "refused")
        raise CommandError("expired" if reason == "expired" else "refused", str(reason)) from error
    restored = sorted({key.agent_id for key in plan.batch_receipt.newly_added_keys})
    _apply_clear_agents_plan(self, plan)
    return {"batch": batch, "restored": restored}


@command("dismiss_session")
def _cmd_dismiss_session(self, args):
    """Acknowledge one live or stuck row until its session next speaks.

    The same receipt ``clear_completed`` writes, aimed at a single session
    the batch clear would never touch: its ``completed_at_epoch`` is the
    row's own ``updated_at``, so the row leaves ``state.sessions`` now and
    returns the moment a newer event lands. A row pinned by an open ask is
    refused -- the ask is the point -- and a ``remote:`` row is the peer's
    to manage.
    """
    from .clear_agents import (
        MAX_COMPLETION_RECEIPTS,
        ClearAgentsState,
        CompletionPresentationKey,
        CompletionPresentationReceipt,
    )
    from .clear_agents_store import save_clear_agents_state

    status = _find_status(self, args.get("session"))
    agent_id = status.agent_id
    if agent_id.startswith("remote:"):
        raise CommandError("refused", "a remote session is the peer's to manage")
    if agent_id in {s.agent_id for s in self._core_ask_statuses()}:
        raise CommandError("refused", "the session has an open ask")
    try:
        key = CompletionPresentationKey(
            source_key=status.work_key.source_key,
            agent_id=agent_id,
            event_name=status.event_name,
            completed_at_epoch=status.updated_at.timestamp(),
        )
    except (AttributeError, TypeError, ValueError, OSError, OverflowError) as error:
        raise CommandError("refused", "the session cannot be acknowledged") from error
    state = getattr(self, "clear_agents_state", None)
    if type(state) is not ClearAgentsState:
        state = ClearAgentsState()
    # Keys the live (un-undone) batch still claims must stay: dropping one
    # would make ``latest_batch`` invalid on the next state.
    protected = (
        set(state.latest_batch.newly_added_keys)
        if state.latest_batch is not None and not state.latest_batch.undone
        else frozenset()
    )
    merged = {receipt.key: receipt for receipt in state.receipts}
    merged[key] = CompletionPresentationReceipt(
        key=key, acknowledged_at_epoch=time.time()
    )
    kept = sorted(merged.values(), key=lambda receipt: receipt.key)
    if len(kept) > MAX_COMPLETION_RECEIPTS:
        # Retire the oldest acknowledgements first; a dismissed row simply
        # reappears if its receipt ages out.
        excess = len(kept) - MAX_COMPLETION_RECEIPTS
        droppable = [
            receipt.key
            for receipt in sorted(kept, key=lambda r: r.acknowledged_at_epoch)
            if receipt.key not in protected
        ][:excess]
        dropped = set(droppable)
        kept = [receipt for receipt in kept if receipt.key not in dropped]
    try:
        next_state = ClearAgentsState(
            generation=state.generation + 1,
            receipts=tuple(kept),
            latest_batch=state.latest_batch,
        )
    except ValueError as error:
        raise CommandError("internal", f"could not record the dismissal: {error}") from error
    try:
        save_clear_agents_state(self.clear_agents_path, next_state)
    except (OSError, TypeError, ValueError) as error:
        raise CommandError("refused", f"could not save the dismissal: {error}") from error
    self.clear_agents_state = next_state
    self._core_publish_state()
    return {"session": agent_id, "dismissed": True}


def _ask_dismissal_store(self):
    """The Mac's record of dismissed asks, with its file under the state dir."""
    from .ask_dismissals import default_ask_dismissals_path, load_ask_dismissals

    if getattr(self, "ask_dismissals_path", None) is None:
        self.ask_dismissals_path = default_ask_dismissals_path(default_state_dir())
        self.ask_dismissals.absorb(load_ask_dismissals(self.ask_dismissals_path))
    return self.ask_dismissals


@command("dismiss_ask")
def _cmd_dismiss_ask(self, args):
    """Take one ask that may be stale off JR-Bar's surfaces.

    Only an ask the daemon itself calls stale (``ask.stale``: older than the
    "may be stale" mark, from a session silent for as long) can be dismissed,
    so a fresh ask is never hidden by a stray command. The dismissal is the
    Mac's own: it sends nothing to the agent, approves and denies nothing, and
    leaves the agent's prompt exactly where it was. A later ask on the same
    session is a different ask and is not covered.
    """
    from .ask_dismissals import save_ask_dismissals
    from .core_projection import ask_document

    status = _find_status(self, args.get("session"))
    agent_id = status.agent_id
    if agent_id.startswith("remote:"):
        raise CommandError("refused", "a remote session is the peer's to manage")
    if agent_id not in {s.agent_id for s in self._core_ask_statuses()}:
        raise CommandError("not_found", "no open ask for that session")
    cached = (getattr(self, "_core_extras", None) or {}).get(agent_id)
    document = ask_document(
        status,
        getattr(self, "current_operator_state", None),
        with_session=False,
        now=time.time(),
        stale_after_seconds=stale_after_seconds_for(self.settings),
        process_alive=getattr(cached[1], "process_alive", None) if cached else None,
    )
    expected = args.get("request")
    if expected is not None and expected != document.get("request"):
        raise CommandError(
            "stale_request",
            "that request was replaced — the card is stale; look at the current ask",
        )
    if not document.get("dismissible"):
        raise CommandError("refused", "only a quieted or possibly stale ask can be dismissed")
    opened_at = document.get("opened_at")
    store = _ask_dismissal_store(self)
    if not store.add(agent_id, opened_at, at=time.time()):
        raise CommandError("internal", "could not record the dismissal")
    store.prune(now=time.time())
    try:
        save_ask_dismissals(self.ask_dismissals_path, store)
    except (OSError, TypeError, ValueError) as error:
        store.forget(agent_id, opened_at)
        raise CommandError("refused", f"could not save the dismissal: {error}") from error
    monitor = getattr(self, "monitor", None)
    if monitor is not None:
        monitor.revision += 1
    repaint(self)
    return {"session": agent_id, "dismissed": True, "opened_at": opened_at}


def _apply_settings_document(self, document: dict[str, Any], *, touched: list[str]) -> int:
    """Validate, take and publish a new settings document, then reply.

    The reply no longer waits on the disk or on a refresh: the settings
    document goes out as soon as ``self.settings`` is set, the save goes to
    the persistence writer (coalesced, flushed at quit), and the refresh
    that applies the change runs right after the reply."""
    try:
        candidate = settings_from_document(document)
    except Exception as error:
        raise CommandError("invalid_value", f"settings did not validate: {error}") from error
    save_soon = getattr(self, "_core_save_settings_soon", None)
    if not callable(save_soon):
        legacy = self._core_legacy()
        try:
            legacy.save_settings(candidate)
        except Exception as error:
            raise CommandError("refused", f"could not save settings: {error}") from error
    scene_leases.settings_changed(self, self.settings, candidate, touched=touched)
    self.settings = candidate
    if callable(save_soon):
        save_soon()
    self._core_after_settings_change(touched)
    return self._core_settings_generation


@command("scene_lease")
def _cmd_scene_lease(self, args):
    holder = scene_leases.leases(self)
    expired = holder.expire()
    try:
        result = holder.apply(args, scene_leases.selected_scene(self))
    except CommandError:
        if expired:
            self._core_publish_settings()
            self.schedule_event_refresh()
        raise
    self._core_publish_settings()
    self.schedule_event_refresh()
    return result


@command("set_setting")
def _cmd_set_setting(self, args):
    path = str(args.get("path") or "")
    if not path:
        raise CommandError("invalid_path", "path is required")
    if split_path(path)[0] in READ_ONLY_SETTINGS:
        raise CommandError("read_only", f"{path!r} is a fact about the daemon, not a preference")
    document = self.settings.to_dict()
    _current, exists = get_path(document, path)
    if not exists and not isinstance(get_path(document, ".".join(str(p) for p in split_path(path)[:-1]))[0], dict):
        raise CommandError("invalid_path", f"cannot write {path!r}")
    if not set_path(document, path, args.get("value")):
        raise CommandError("invalid_path", f"cannot write {path!r}")
    if path == "dashboard_feed_privacy":
        from .settings import DASHBOARD_FEED_PRIVACY_LEVELS

        if args.get("value") not in DASHBOARD_FEED_PRIVACY_LEVELS:
            raise CommandError("invalid_value", "Choose full, no_titles, or counts_only.")
    if split_path(path)[0] == "provider_display":
        from .provider_display import provider_display

        try:
            provider_display(document.get("provider_display"))
        except ValueError as error:
            raise CommandError("invalid_value", str(error)) from error
    generation = _apply_settings_document(self, document, touched=[path])
    value, _ = get_path(self.settings.to_dict(), path)
    return {"generation": generation, "path": path, "value": value}


@command("reset_settings")
def _cmd_reset_settings(self, args):
    from .settings import AgentMonitorSettings, DeviceDisplaySetting

    paths = [str(path) for path in (args.get("paths") or []) if isinstance(path, str)]
    defaults = AgentMonitorSettings().to_dict()
    # A defaults document carries no remembered devices, so a
    # ``devices.N.<field>`` reset has no row to read -- the leaf default
    # on a stock DeviceDisplaySetting is the answer instead. Identity
    # fields (id, name, path) are not preferences and never reset.
    device_defaults = {
        key: value
        for key, value in DeviceDisplaySetting(device_id="", name="", path="").to_dict().items()
        if key not in ("id", "name", "path")
    }
    document = self.settings.to_dict()
    reset: list[str] = []
    for path in paths:
        value, found = get_path(defaults, path)
        if not found:
            parts = split_path(path)
            if (
                len(parts) == 3
                and parts[0] == "devices"
                and isinstance(parts[1], int)
                and parts[2] in device_defaults
            ):
                value, found = device_defaults[parts[2]], True
        if found and set_path(document, path, json.loads(json.dumps(value))):
            reset.append(path)
    generation = _apply_settings_document(self, document, touched=reset) if reset else self._core_settings_generation
    return {"generation": generation, "reset": reset}


@command("set_brightness")
def _cmd_set_brightness(self, args):
    target = args.get("device") or "all"
    try:
        value = float(args.get("value"))
    except (TypeError, ValueError) as error:
        raise CommandError("invalid_args", "value must be a number") from error
    value = max(0.0, min(1.0, value))
    devices = [
        device
        for device in self.status_bar_devices(remember=False)
        if target == "all" or device.device_id == target
    ]
    if not devices:
        raise CommandError("not_found", "no such device")
    for device in devices:
        self.set_device_brightness(device.device_id, value * 255.0)
    if target == "all":
        # The panel slider: in ambient auto-dim, a vote for how bright the
        # lights should be at this much light (jrbar.core_lights). Auto-dim
        # scales only the hardware, so only a slider over hardware votes.
        try:
            from . import core_lights

            virtual = self._core_legacy().VIRTUAL_DEVICE_ID
            if any(device.connected and device.device_id != virtual for device in devices):
                core_lights.note_brightness_nudge(self, value)
        except Exception:
            pass
    self._core_publish_lights()
    return {"value": value, "devices": [device.device_id for device in devices]}


@command("set_device_display")
def _cmd_set_device_display(self, args):
    legacy = self._core_legacy()
    device = args.get("device")
    mode = str(args.get("mode") or "agent")
    if mode not in legacy.LED_DISPLAY_CHOICES:
        raise CommandError("invalid_args", f"unknown display mode {mode!r}")
    if not isinstance(device, str) or not device:
        raise CommandError("invalid_args", "device is required")
    self.set_device_display(device, mode)
    return {"device": device, "mode": mode}


@command("apply_calibration")
def _cmd_apply_calibration(self, args):
    device = args.get("device")
    profile = args.get("profile") or {}
    if not isinstance(device, str) or not device or not isinstance(profile, dict):
        raise CommandError("invalid_args", "device and profile are required")
    known = {entry.device_id for entry in self.settings.devices} | {
        entry.device_id for entry in self.status_bar_devices(remember=False)
    }
    if device not in known:
        raise CommandError("not_found", "no such device")

    def number(key: str) -> float | None:
        if key not in profile:
            return None
        try:
            value = float(profile[key])
        except (TypeError, ValueError) as error:
            raise CommandError("invalid_args", f"{key} must be a number") from error
        if value != value or value in (float("inf"), float("-inf")):
            raise CommandError("invalid_args", f"{key} must be finite")
        return value

    settings = self.settings
    applied: dict[str, float] = {}
    for channel in ("red", "green", "blue"):
        key = f"{channel}_gain"
        value = number(key)
        if value is not None:
            # The mutator clamps to MIN..MAX_CHANNEL_GAIN; the reply echoes
            # what persisted, not what was asked for.
            settings = settings.with_device_channel_gain(device, channel, value)
            applied[key] = settings.channel_gains_for_device(device)[
                ("red", "green", "blue").index(channel)
            ]
    glow = number("resting_glow")
    if glow is not None:
        settings = settings.with_device_resting_glow(device, glow)
        applied["resting_glow"] = settings.resting_glow_for_device(device)
    brightness = number("brightness")
    if brightness is not None:
        # Brightness is calibration too: two LEDs an arm's length away (the
        # Dot) read far brighter than eight across a desk, so matching by
        # eye ends here as often as it ends on the gains.
        settings = settings.with_device_brightness(device, brightness)
        applied["brightness"] = float(settings.brightness_for_device(device))
    with self._core_settings_save_lock:
        self._core_legacy().save_settings(settings)
        self.settings = settings
    # The applied values ARE the live ones now: a held preview still
    # showing the working numbers would be claiming a calibration the
    # device is no longer running.
    self._core_end_calibration_preview(device, refresh=False)
    self._core_after_settings_change(["devices"])
    return {"device": device, "profile": applied, "generation": self._core_settings_generation}


@command("preview_program")
def _cmd_preview_program(self, args):
    from .led_status import LedDisplayState, led_count_for_target

    legacy = self._core_legacy()
    surface = str(args.get("surface") or "screen_bar")
    program = args.get("program")
    if not isinstance(program, str) or not program.strip():
        raise CommandError("invalid_args", "program is required")
    try:
        seconds = float(args.get("seconds", 3.0))
    except (TypeError, ValueError) as error:
        raise CommandError("invalid_args", "seconds must be a number") from error
    seconds = max(0.2, min(PREVIEW_MAX_SECONDS, seconds))
    wanted_leds = {"hardware": 8, "dot": 2}.get(surface)
    targets = [
        device
        for device in self.status_bar_devices(remember=False)
        if device.connected
        and device.device_id != legacy.VIRTUAL_DEVICE_ID
        and (
            surface == device.device_id
            or (wanted_leds is not None and led_count_for_target(device.target) == wanted_leds)
        )
    ]
    # A held calibration preview owns its surface for minutes; a flash
    # over it would drop the hold's entry and paint the patch away.
    existing = self._core_previews.get(surface)
    held = self._core_held_preview_devices()
    if (existing is not None and existing.held) or any(
        device.device_id in held for device in targets
    ):
        raise CommandError("busy", "a calibration preview holds this surface")
    device_ids: list[str] = []
    for device in targets:
        controller = self.agent_controller_for_device(device)
        try:
            shown = _preview_in_desk_order(self, program, device)
            controller.sync_program(legacy.apply_brightness(shown, controller.brightness), LedDisplayState.IDLE)
        except Exception as exc:
            raise CommandError("refused", f"device refused the program: {exc}") from exc
        device_ids.append(device.device_id)
    if surface not in ("screen_bar",) and not device_ids:
        raise CommandError("not_found", "no such surface")
    self._core_previews[surface] = _Preview(program, time.monotonic() + seconds, time.time(), tuple(device_ids))
    self._core_publish_lights()
    return {"surface": surface, "until": time.time() + seconds, "devices": device_ids}


def _preview_in_desk_order(self, program: str, device) -> str:
    """``program`` as ``device`` should play it: mirrored for a strip set to
    ``reversed``, exactly as its live light is, so Play on strip runs a
    comet the way the Effect Studio thumbnail and the strip's own agent
    light run it. Previews are drawn with LED 0 on the left."""
    from .led_status import led_count_for_target
    from .motion_shapes import oriented_program

    try:
        direction = self.settings.device_led_direction(device.device_id)
        led_count = led_count_for_target(device.target)
    except Exception:
        return program
    return oriented_program(program, led_count=led_count, direction=direction)


@command("preview_calibration")
def _cmd_preview_calibration(self, args):
    """Show a calibration patch through the GIVEN values, held on the device.

    Unlike ``preview_program`` this writes bytes that have already been
    through the device's write boundary -- resting glow and the caller's
    gains applied here, never the stored ones and never twice. ``sync_program``
    would apply the stored profile on top, which is how the old sheet's
    preview lied: the hex it built carried the working gains and the write
    path carried the stored ones, so the strip showed neither.
    """
    import re

    from .led_status import (
        LedDisplayState,
        apply_brightness,
        apply_channel_gain_to_program,
        apply_resting_glow_to_program,
        apply_strip_transform_to_program,
        led_count_for_target,
        normalize_brightness,
        normalize_channel_gain,
    )

    legacy = self._core_legacy()
    device_id = args.get("device")
    if not isinstance(device_id, str) or not device_id:
        raise CommandError("invalid_args", "device is required")
    devices = self.status_bar_devices(remember=False)
    device = next(
        (entry for entry in devices if entry.device_id == device_id and entry.connected),
        None,
    )
    if device is None:
        raise CommandError("not_found", "no such device")

    def number(key: str, default: float, lo: float, hi: float) -> float:
        raw = args.get(key)
        if raw is None:
            return default
        try:
            value = float(raw)
        except (TypeError, ValueError) as error:
            raise CommandError("invalid_args", f"{key} must be a number") from error
        if value != value or value in (float("inf"), float("-inf")):
            raise CommandError("invalid_args", f"{key} must be finite")
        return max(lo, min(hi, value))

    gains_arg = args.get("gains")
    if not isinstance(gains_arg, dict):
        raise CommandError("invalid_args", "gains must be a mapping")
    try:
        gains = (
            normalize_channel_gain(float(gains_arg["red"])),
            normalize_channel_gain(float(gains_arg["green"])),
            normalize_channel_gain(float(gains_arg["blue"])),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise CommandError("invalid_args", "gains need numeric red, green and blue") from error
    resting_glow = number("resting_glow", device.resting_glow, 0.0, 0.35)
    brightness = normalize_brightness(number("brightness", device.brightness, 0.0, 255.0))

    patch = args.get("patch", "white")
    if isinstance(patch, str) and patch in CALIBRATION_PATCHES:
        patch_hex = CALIBRATION_PATCHES[patch]
    elif isinstance(patch, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", patch):
        patch_hex = patch.upper()
    else:
        raise CommandError("invalid_args", "patch must be a name or #RRGGBB")
    companion = bool(args.get("companion", False))

    # The nominal patch: the colour the device SHOULD read as, with the
    # caller's brightness as the program's own `brightness N` line. All the
    # transforms below run on this nominal text exactly as the live path
    # runs on rendered programs.
    nominal = apply_brightness(f"{patch_hex} 500ms\nrepeat", brightness)
    until_monotonic = time.monotonic() + CALIBRATION_HOLD_SECONDS
    until_epoch = time.time() + CALIBRATION_HOLD_SECONDS
    started_epoch = time.time()

    if device.device_id == legacy.VIRTUAL_DEVICE_ID:
        # The Screen Bar's boundary is the code-domain one: its on-screen
        # engine multiplies the encoded code, so gains multiply the code
        # too -- the strip's light-domain decode would double-dim it. The
        # bar itself renders from the lights document, so the preview is
        # the surface entry; nothing is written to hardware.
        program = apply_channel_gain_to_program(
            apply_resting_glow_to_program(nominal, resting_glow),
            gains,
        )
        self._core_previews["screen_bar"] = _Preview(
            program, until_monotonic, started_epoch, (device.device_id,), held=True
        )
        self._core_publish_lights()
        return {
            "device": device_id,
            "surface": "screen_bar",
            "until": until_epoch,
            "program": program,
            "companion": None,
        }

    leds = led_count_for_target(device.target)
    program = apply_strip_transform_to_program(
        nominal, resting_glow=resting_glow, gains=gains
    )
    surface = (
        "dot"
        if leds == 2
        else "hardware" if self._core_is_followed_strip(device) else device.device_id
    )
    # The hold is registered BEFORE the write: a queued live command that
    # lands between them used to paint over the patch and then be refused
    # at the write boundary for the rest of the 600 s hold (2026-09-11
    # audit). The except path withdraws the registration a refused write
    # never earned.
    self._core_previews[surface] = _Preview(
        program, until_monotonic, started_epoch, (device.device_id,), held=True, channel_gains=gains
    )
    controller = self.agent_controller_for_device(device)
    try:
        # IDLE, not ASK: the state is bookkeeping on the controller, and an
        # ASK left there makes the next real ask's arrival_fresh check read
        # "already asking", so its crest never plays.
        controller.sync_transferred_program(program, LedDisplayState.IDLE)
    except Exception as exc:
        self._core_previews.pop(surface, None)
        raise CommandError("refused", f"device refused the program: {exc}") from exc

    companion_id: str | None = None
    if companion and leds == 2:
        # Dot brightness matching: the followed strip shows the same patch
        # through the strip's OWN stored profile, so the user dims the Dot
        # down to meet the light it actually sits beside. The strip's entry
        # is held too, or the next refresh would repaint it mid-comparison.
        strip_id = self._core_followed_strip_id()
        strip = next(
            (entry for entry in devices if entry.device_id == strip_id and entry.connected),
            None,
        )
        if strip is not None:
            companion_nominal = apply_brightness(
                f"{patch_hex} 500ms\nrepeat",
                strip.brightness,
            )
            companion_program = apply_strip_transform_to_program(
                companion_nominal,
                resting_glow=strip.resting_glow,
                gains=strip.channel_gains,
            )
            # Same order as the primary: the hold exists before the write,
            # and is withdrawn if the strip refuses it.
            self._core_previews["hardware"] = _Preview(
                companion_program,
                until_monotonic,
                started_epoch,
                (strip.device_id,),
                held=True,
                companion_of=device.device_id,
                channel_gains=strip.channel_gains,
            )
            strip_controller = self.agent_controller_for_device(strip)
            try:
                strip_controller.sync_transferred_program(companion_program, LedDisplayState.IDLE)
            except Exception as exc:
                self._core_previews.pop("hardware", None)
                raise CommandError("refused", f"companion strip refused the program: {exc}") from exc
            companion_id = strip.device_id

    self._core_publish_lights()
    return {
        "device": device_id,
        "surface": surface,
        "until": until_epoch,
        "program": program,
        "companion": companion_id,
    }


@command("end_calibration_preview")
def _cmd_end_calibration_preview(self, args):
    device = args.get("device")
    if not isinstance(device, str) or not device:
        raise CommandError("invalid_args", "device is required")
    ended = self._core_end_calibration_preview(device)
    return {"device": device, "ended": ended}


@command("apply_effect")
def _cmd_apply_effect(self, args):
    """The protocol-1 alias: ``effect`` null or ``"none"`` is the remove.

    ``set_assignment``/``clear_assignment`` are the current spellings; this
    one stays for older clients and answers the same fuller assignment
    document, parameters sidecar included.
    """
    from . import core_effects
    from .effect_assignment_store import (
        EffectAssignmentRecord,
        EffectAssignmentStoreError,
        default_effect_assignment_path,
        save_effect_assignments,
    )

    cache = getattr(type(self), "_effect_assignment_cache", None)
    if cache is None:
        raise CommandError("unsupported", "effect assignments are unavailable")
    effect = args.get("effect")
    scope = args.get("scope") or "global"
    target = args.get("target")
    removing = effect in (None, "", "none")
    before_count = 0
    try:
        before_count = len(cache.snapshot().assignments)
        document = cache.snapshot()
        if removing:
            from .effect_studio import AssignmentScope

            document = document.without_assignment(AssignmentScope(str(scope)), target)
        else:
            record = EffectAssignmentRecord.create(effect, scope, target, registry=cache.registry())
            document = document.with_assignment(record)
        save_effect_assignments(default_effect_assignment_path(), document)
        cache.replace(document)
    except (EffectAssignmentStoreError, TypeError, ValueError) as error:
        raise CommandError("invalid_args", str(error)) from error
    if removing:
        removed = len(document.assignments) < before_count
        table = core_effects.load_assignment_parameters()
        if table.pop(core_effects.assignment_key(str(scope), target), None) is not None:
            try:
                core_effects.save_assignment_parameters(table)
            except OSError:
                pass
    else:
        assigned = cache.registry().get(str(effect))
        pack_effect = core_effects.pack_effect_for(_effect_packs(self), str(effect))
        parameters = _jsonable(
            core_effects.normalize_parameters(assigned, args.get("parameters"), pack_effect=pack_effect)
        ) if assigned is not None else {}
        table = core_effects.load_assignment_parameters()
        key = core_effects.assignment_key(str(scope), target)
        if parameters:
            table[key] = parameters
        else:
            table.pop(key, None)
        try:
            core_effects.save_assignment_parameters(table)
        except OSError as error:
            self._core_log(f"core: assignment parameters not saved: {error}")
    repaint(self)
    result = _assignments_document(self)
    if removing:
        result.update({"effect": None, "scope": scope, "target": target, "removed": removed})
    else:
        result.update({
            "effect": effect,
            "scope": scope,
            "target": target,
            "assignment": {
                "effect_id": effect,
                "scope": scope,
                "target_id": target,
                "parameters": parameters,
            },
        })
    return result


def _jsonable(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return value


def _effects_cache(self):
    cache = getattr(type(self), "_effect_assignment_cache", None)
    if cache is None:
        raise CommandError("unsupported", "effect assignments are unavailable")
    return cache


def _effect_packs(self) -> tuple:
    """The installed effect packs.

    ``EffectPackStore.list`` decodes, validates and re-exports every pack,
    which a state build paid on every refresh, so the list is cached on a
    store fingerprint (``EffectPackStore.fingerprint``, one stat pass): an
    unchanged store is not read again, and a pack the ``jrbar effects`` CLI
    installs, updates or removes while the daemon runs is seen at the next
    build. The store still fails closed: one pack that is not canonical
    makes every pack unavailable, and that verdict is cached under the
    fingerprint too, so it is logged once per change to the files and not
    once per build. A store that cannot even be stamped (a link, an unsafe
    pack file) and an error that may pass (an ``OSError``) are logged and
    never cached. A file that is not a pack (``.DS_Store``, a scratch file an
    interrupted write left) is skipped by the store and does not count.
    """
    from .state_paths import effect_pack_store_in_use

    if not effect_pack_store_in_use():
        self._core_effect_packs_cache = None
        return ()
    from .effect_pack_store import EffectPackStore, EffectPackStoreError

    store = EffectPackStore()
    try:
        key = (str(store.root), store.fingerprint())
    except Exception as exc:
        self._core_log(f"core: effect packs unavailable: {exc.__class__.__name__}")
        return ()
    cached = getattr(self, "_core_effect_packs_cache", None)
    if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == key:
        return cached[1]
    keep = True
    try:
        packs = tuple(store.list())
    except EffectPackStoreError as exc:
        self._core_log(f"core: effect packs unavailable: {exc.__class__.__name__}")
        if isinstance(exc.__cause__, OSError):
            return ()
        packs = ()
    except Exception as exc:
        self._core_log(f"core: effect packs unavailable: {exc.__class__.__name__}")
        return ()
    try:
        # Kept only if nothing moved while it was read: a change in that
        # window would otherwise be served under the stamp taken before it.
        keep = (str(store.root), store.fingerprint()) == key
    except Exception:
        keep = False
    if keep:
        self._core_effect_packs_cache = (key, packs)
    return packs


def _effect_catalog(self) -> dict[str, Any]:
    from . import core_effects

    cache = _effects_cache(self)
    packs = _effect_packs(self)
    paths = {pack.pack_id: str(getattr(self, "_core_pack_paths", {}).get(pack.pack_id, "")) or None for pack in packs}
    return _jsonable(
        core_effects.catalog_document(
            cache.registry(),
            packs,
            # Content-derived, so the Studio badge tracks the catalog
            # instead of reading "gen 0" until something saves an
            # assignment; the cache's counter still moves it.
            generation=core_effects.catalog_generation(
                cache.registry(), packs, revision=cache.generation
            ),
            pack_paths={key: value for key, value in paths.items() if value},
        )
    )


def _assignments_document(self) -> dict[str, Any]:
    from . import core_effects

    cache = _effects_cache(self)
    document = cache.snapshot()
    active_scene = scene_leases.effective_scene(self)
    return core_effects.assignment_document(
        document,
        parameters=core_effects.load_assignment_parameters(),
        active_scene=active_scene,
        generation=core_effects.assignments_generation(document, active_scene=active_scene),
    )


def _require_effect(self, effect_id: object):
    cache = _effects_cache(self)
    if not isinstance(effect_id, str) or not effect_id:
        raise CommandError("unknown_effect", "effect_id is required")
    effect = cache.registry().get(effect_id)
    if effect is None:
        raise CommandError("unknown_effect", f"no such effect: {effect_id}")
    return effect


@command("list_effects", main_thread=False)
def _cmd_list_effects(self, args):
    return _effect_catalog(self)


@command("render_effect", main_thread=False)
def _cmd_render_effect(self, args):
    from . import core_effects

    effect = _require_effect(self, args.get("effect_id"))
    try:
        led_count = int(args.get("led_count") or 8)
    except (TypeError, ValueError) as error:
        raise CommandError("invalid_args", "led_count must be a number") from error
    pack_effect = core_effects.pack_effect_for(_effect_packs(self), effect.identifier)
    parameters = core_effects.normalize_parameters(effect, args.get("parameters"), pack_effect=pack_effect)
    color = args.get("color") if isinstance(args.get("color"), str) else None
    try:
        program = core_effects.render_effect(effect, parameters, led_count=led_count, color=color)
    except Exception as error:
        raise CommandError("internal", f"render failed: {error.__class__.__name__}") from error
    return {
        "effect_id": effect.identifier,
        "program": program,
        "led_count": core_effects._render_led_count(led_count),
        "parameters": _jsonable(parameters),
        "cadence": core_effects.effect_cadence(effect, parameters),
    }


@command("list_assignments", main_thread=False)
def _cmd_list_assignments(self, args):
    return _assignments_document(self)


def _assignment_scope(value: object):
    from .effect_studio import AssignmentScope

    try:
        return AssignmentScope(str(value or ""))
    except ValueError as error:
        raise CommandError("invalid_scope", "unknown assignment scope") from error


def _save_assignments(self, document) -> None:
    """Keep the assignments. The caller repaints once everything that goes
    with them (the motion, its parameters) is saved too."""
    from .effect_assignment_store import (
        EffectAssignmentStoreError,
        default_effect_assignment_path,
        save_effect_assignments,
    )

    cache = _effects_cache(self)
    try:
        save_effect_assignments(default_effect_assignment_path(), document)
    except (EffectAssignmentStoreError, OSError) as error:
        raise CommandError("refused", f"could not save assignments: {error}") from error
    cache.replace(document)


# Semantic-scope targets the event-driven router can actually deliver:
# ``_semantic_kind`` only ever produces these four, so assigning the rest
# would persist a row nothing ever resolves.
_ROUTABLE_SEMANTIC_TARGETS: Final = frozenset(
    {"asking", "failure", "completion", "notification"}
)


#: Values that shape a finite pass, meaningless to a loop that plays for
#: as long as the agent works; a provider's live motion never stores them.
_LOOP_ONLY_EXCLUDED_PARAMETERS: Final = frozenset({"pass_mode"})


def _apply_provider_motion_assignment(self, effect, scope, target_id, parameters=None) -> str | None:
    """Provider-scope motion assignments write the live color policy.

    ``provider_animation``-catalog effects are the persistent per-provider
    motion the solo renderers read through ``colors.provider_animation``,
    and ``parameters`` -- the Effect Studio values, tempo included -- ride
    along into ``colors.provider_animation_parameters``, so the knobs that
    shaped the preview shape the strip. Recording the assignment alone
    would leave the picker's promise a dead write, so a provider target
    also lands in settings. Returns a warning string when the motion could
    not be applied; the assignment itself is already saved either way.
    """
    from .effect_studio import AssignmentScope

    if effect.catalog != "provider_animation" or scope is not AssignmentScope.PROVIDER:
        return None
    legacy = self._core_legacy()
    values = {
        name: value
        for name, value in (parameters or {}).items()
        if name not in _LOOP_ONLY_EXCLUDED_PARAMETERS
    }
    try:
        colors = self.settings.colors.with_agent_animation(
            target_id, effect.identifier
        ).with_agent_animation_parameters(target_id, values)
    except (TypeError, ValueError):
        return f"{effect.identifier} is not a motion this build can apply"
    settings = self.settings.with_colors(colors)
    try:
        with self._core_settings_save_lock:
            legacy.save_settings(settings)
            self.settings = settings
    except Exception as error:
        return f"the motion was assigned but settings would not save: {error}"
    self._core_publish_settings()
    return None


def _clear_provider_motion_assignment(self, record) -> None:
    """Undo the settings half of a provider-scope motion assignment."""
    from .effect_studio import AssignmentScope

    if record is None or record.scope is not AssignmentScope.PROVIDER:
        return
    cache = _effects_cache(self)
    effect = cache.registry().get(record.effect_id)
    if effect is None or effect.catalog != "provider_animation":
        return
    legacy = self._core_legacy()
    # Back to what the provider plays when nobody chose -- OpenCode's own
    # Pendulum, not an Automatic nobody picked.
    colors = self.settings.colors.without_agent_animation(record.target_id)
    settings = self.settings.with_colors(colors)
    try:
        with self._core_settings_save_lock:
            legacy.save_settings(settings)
            self.settings = settings
    except Exception as error:
        raise CommandError(
            "refused", f"could not clear provider motion: settings would not save: {error}"
        ) from error
    self._core_publish_settings()


@command("set_assignment")
def _cmd_set_assignment(self, args):
    from . import core_effects
    from .effect_assignment_store import EffectAssignmentRecord, EffectAssignmentStoreError
    from .effect_studio import AssignmentScope, EffectStudioError, plan_assignment

    effect = _require_effect(self, args.get("effect_id"))
    if args.get("scope") == "mix":
        pack_effect = core_effects.pack_effect_for(_effect_packs(self), effect.identifier)
        parameters = _jsonable(core_effects.normalize_parameters(effect, args.get("parameters"), pack_effect=pack_effect))
        descriptor = {"effect_id": effect.identifier, "parameters": parameters}
        settings = self.settings.with_colors(replace(self.settings.colors,
            blend_mode="effect", mix_effect=descriptor))
        try:
            with self._core_settings_save_lock:
                self._core_legacy().save_settings(settings)
                self.settings = settings
        except OSError as error:
            raise CommandError("save_failed", "Mix effect could not be saved") from error
        self._core_publish_settings()
        repaint(self)
        return {**_assignments_document(self), "mix_effect": descriptor}
    scope = _assignment_scope(args.get("scope"))
    target = args.get("target_id")
    target = str(target).strip() if target is not None else None
    if target == "":
        target = None
    if scope is AssignmentScope.SEMANTIC and target not in _ROUTABLE_SEMANTIC_TARGETS:
        raise CommandError(
            "unroutable_semantic",
            f"{target} is a persistent state, not a deliverable effect; "
            "assign to a provider or scene instead",
        )
    if scope is AssignmentScope.SEMANTIC and target in ("asking", "failure") and effect.identifier != "alert":
        raise CommandError("reserved_semantic", "asking and failure keep their reserved effects")
    cache = _effects_cache(self)
    try:
        plan = plan_assignment(effect.identifier, scope, target, cache.registry())
        record = EffectAssignmentRecord(plan.effect_id, plan.scope, plan.target_id)
        document = cache.snapshot().with_assignment(record)
    except (EffectStudioError, EffectAssignmentStoreError, TypeError, ValueError) as error:
        raise CommandError("invalid_target", str(error)) from error
    _save_assignments(self, document)
    pack_effect = core_effects.pack_effect_for(_effect_packs(self), effect.identifier)
    parameters = _jsonable(core_effects.normalize_parameters(effect, args.get("parameters"), pack_effect=pack_effect))
    table = core_effects.load_assignment_parameters()
    key = core_effects.assignment_key(plan.scope.value, plan.target_id)
    if parameters:
        table[key] = parameters
    else:
        table.pop(key, None)
    try:
        core_effects.save_assignment_parameters(table)
    except OSError as error:
        self._core_log(f"core: assignment parameters not saved: {error}")
    motion_error = _apply_provider_motion_assignment(
        self, effect, plan.scope, plan.target_id, parameters
    )
    repaint(self)
    result = _assignments_document(self)
    result["assignment"] = {
        "effect_id": plan.effect_id,
        "scope": plan.scope.value,
        "target_id": plan.target_id,
        "parameters": parameters,
    }
    if motion_error is not None:
        result["motion_warning"] = motion_error
    return result


@command("list_lid_presets", main_thread=False)
def _cmd_list_lid_presets(self, args):
    """Every lid look for Effect Studio's Lid moments, drawn for the Pro and
    the Dot, with the one each transition plays now."""
    from . import lid_presets
    from .daemon_controller import lid_accent_color

    return lid_presets.lid_presets_document(self.settings, accent=lid_accent_color(self))


@command("play_lid_preset")
def _cmd_play_lid_preset(self, args):
    """Plays one lid look on the connected strip and Dot exactly as a lid
    change would, drawn for each device, then hands the light back."""
    from . import lid_presets
    from .settings import LedAnimationSetting

    kind = str(args.get("kind") or "")
    name = str(args.get("name") or "")
    entry = lid_presets.preset(kind, name)
    if entry is None:
        raise CommandError("invalid_args", f"no lid look {name!r} for {kind!r}")
    _name, seconds, program = entry
    animation = LedAnimationSetting(
        program, seconds, shape=lid_presets.LID_PRESET_SHAPES.get((kind, name))
    )
    self.play_lid_animation(kind, animation=animation)
    return {"kind": kind, "name": name, "seconds": seconds}


@command("list_finish_looks", main_thread=False)
def _cmd_list_finish_looks(self, args):
    """The done celebration's looks for Effect Studio's Moments, drawn for
    the Pro and the Dot in the done colour, and the one in use."""
    from . import celebrations
    from .led_status import _done_celebration_program

    colors = self.settings.colors
    done = colors.mode_color("done")
    labels = {"bloom": "Bloom", "land": "Land", "ripple": "Ripple"}
    looks = []
    for style in celebrations.DONE_CELEBRATION_STYLES:
        drawn = {
            led_count: celebrations.done_celebration_program(style, done, led_count=led_count)
            or _done_celebration_program(done, led_count)
            for led_count in (8, 2)
        }
        looks.append(
            {"style": style, "label": labels.get(style, style), "program": drawn[8], "dot_program": drawn[2]}
        )
    return {
        "current": colors.done_celebration_style,
        "enabled": colors.done_celebration_enabled,
        "looks": looks,
    }


@command("preview_provider_motion", main_thread=False)
def _cmd_preview_provider_motion(self, args):
    """Preview the provider's chosen motion at its own tempo, independently of Mix."""
    from .presentation_policy import solo_working_program

    provider = str(args.get("provider") or "").strip()
    if not provider:
        raise CommandError("invalid_args", "provider is required")
    try:
        led_count = max(2, min(8, int(args.get("led_count") or 8)))
    except (TypeError, ValueError) as error:
        raise CommandError("invalid_args", "led_count must be a number") from error
    # A preview shows Water part full, not this provider's own puddle.
    colors = replace(self.agent_render_colors(), render_working_minutes=None, render_push=0.0)
    return {
        "provider": provider,
        "led_count": led_count,
        "motion": colors.agent_animation(provider),
        "program": solo_working_program(provider, colors, led_count=led_count),
    }


@command("lid_moved")
def _cmd_lid_moved(self, args):
    """The app saw the lid move while Water is showing (``lights.lid_motion``):
    rock the water once. Rationed, so a restless lid never wears the strip."""
    try:
        push = float(args.get("push"))
    except (TypeError, ValueError) as error:
        raise CommandError("invalid_args", "push must be a number from -1 to 1") from error
    moved = self.water_on_show() and self.water_light.nudge(push, time.monotonic())
    if moved:
        self.schedule_water_calm()
        self.schedule_event_refresh(urgent=True)
    return {"sloshed": moved}


@command("clear_assignment")
def _cmd_clear_assignment(self, args):
    from . import core_effects

    scope = _assignment_scope(args.get("scope"))
    target = args.get("target_id")
    target = str(target).strip() if target is not None else None
    if target == "":
        target = None
    cache = _effects_cache(self)
    current = cache.snapshot()
    removed_record = current.assignment_for(scope, target)
    document = current.without_assignment(scope, target)
    removed = len(document.assignments) < len(current.assignments)
    if removed:
        _clear_provider_motion_assignment(self, removed_record)
        _save_assignments(self, document)
        table = core_effects.load_assignment_parameters()
        if table.pop(core_effects.assignment_key(scope.value, target), None) is not None:
            try:
                core_effects.save_assignment_parameters(table)
            except OSError:
                pass
        repaint(self)
    result = _assignments_document(self)
    result["removed"] = removed
    return result


def _reload_effect_registry(self) -> None:
    from . import core_effects

    # The daemon changed the store itself: drop the kept list rather than
    # trust that the fingerprint moved (timestamps have a granularity).
    self._core_effect_packs_cache = None
    cache = _effects_cache(self)
    cache.replace(cache.snapshot(), registry=core_effects.registry_with_packs(_effect_packs(self)))


@command("import_effect_pack")
def _cmd_import_effect_pack(self, args):
    from .effect_pack_store import EffectPackStore, EffectPackStoreError, PackMutationStatus

    raw = args.get("path")
    if not isinstance(raw, str) or not raw.strip():
        raise CommandError("invalid_args", "path is required")
    path = Path(raw).expanduser()
    # ``update: true`` is the explicit replace the Studio offers after a
    # conflict (and the one "Save as Effect…" uses to grow Yours); it used
    # to be dropped here, so the retry met the same conflict again.
    update = args.get("update") is True
    try:
        receipt = EffectPackStore().install(path, update=update)
    except EffectPackStoreError as error:
        raise CommandError("invalid_pack", str(error)) from error
    except OSError as error:
        raise CommandError("invalid_pack", f"cannot read pack: {error.__class__.__name__}") from error
    if receipt.status is PackMutationStatus.REFUSED:
        code = "conflict" if receipt.reason == "already_installed" else "refused"
        raise CommandError(code, f"pack {receipt.pack_id} refused: {receipt.reason}")
    if not hasattr(self, "_core_pack_paths"):
        self._core_pack_paths = {}
    self._core_pack_paths[receipt.pack_id] = str(path)
    _reload_effect_registry(self)
    repaint(self)
    catalog = _effect_catalog(self)
    pack = next((entry for entry in catalog["packs"] if entry["id"] == receipt.pack_id), None)
    catalog["imported"] = {
        "id": receipt.pack_id,
        "name": pack["name"] if pack else receipt.pack_id,
        "effects": len(pack["effects"]) if pack else 0,
    }
    return catalog


@command("remove_effect_pack")
def _cmd_remove_effect_pack(self, args):
    from .effect_pack_store import EffectPackStore, EffectPackStoreError, PackMutationStatus

    raw = args.get("pack_id")
    if not isinstance(raw, str) or not raw.strip():
        raise CommandError("invalid_args", "pack_id is required")
    try:
        receipt = EffectPackStore().remove(raw.strip())
    except EffectPackStoreError as error:
        raise CommandError("remove_failed", str(error)) from error
    if receipt.status is PackMutationStatus.REFUSED:
        code = "not_installed" if receipt.reason == "not_installed" else "refused"
        raise CommandError(code, f"pack {receipt.pack_id} refused: {receipt.reason}")
    paths = getattr(self, "_core_pack_paths", None)
    if type(paths) is dict:
        paths.pop(receipt.pack_id, None)
    _reload_effect_registry(self)
    repaint(self)
    catalog = _effect_catalog(self)
    catalog["removed"] = {"id": receipt.pack_id}
    return catalog


@command("export_effect_pack", main_thread=False)
def _cmd_export_effect_pack(self, args):
    from . import core_effects
    from .effect_packs import MAX_PACK_BYTES, EffectPackError
    from .private_export import write_private_export

    raw = args.get("path")
    if not isinstance(raw, str) or not raw.strip():
        raise CommandError("invalid_args", "path is required")
    path = Path(raw).expanduser()
    ids = [str(item) for item in (args.get("ids") or []) if isinstance(item, str)]
    if not ids:
        raise CommandError("invalid_args", "ids[] is empty")
    name = args.get("name") if isinstance(args.get("name"), str) else None
    cache = _effects_cache(self)
    try:
        payload, encoded = core_effects.build_export_pack(cache.registry(), _effect_packs(self), ids, name=name, path=path)
    except KeyError as error:
        raise CommandError("unknown_effect", f"no such effect: {error.args[0]}") from error
    except (EffectPackError, ValueError) as error:
        raise CommandError("export_failed", str(error)) from error
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        written = write_private_export(path, encoded, max_bytes=MAX_PACK_BYTES)
    except (OSError, ValueError) as error:
        raise CommandError("export_failed", f"could not write {path}: {error.__class__.__name__}") from error
    return {"path": str(written), "effects": len(payload["effects"]), "bytes": len(encoded), "id": payload["id"]}


def _scene_pack_summary(pack) -> dict[str, Any]:
    """One ``list_scene_packs`` row: the ``ScenePackSummary`` the app decodes."""
    return {
        "id": pack.pack_id,
        "name": pack.name,
        "scenes": [entry.scene.value for entry in pack.scenes],
        "installed": True,
    }


# The strip tour ``preview_scene_pack`` renders, one step per scene the pack
# overrides: the colour names the scene, the policy's brightness dims it,
# the policy's motion picks the interpolation. A pack is policy, not pixels
# -- this is what its policies *feel* like, not a stored animation.
_SCENE_PACK_COLORS: Final = {
    "focus": "#FF9F0A",
    "calm": "#0A84FF",
    "night": "#5E5CE6",
    "demo": "#FFD60A",
    "travel": "#64D2FF",
    "dnd": "#6E6E73",
}
_SCENE_PACK_STEP_MS: Final = {"full": 600, "reduced": 900, "static": 1400}
_SCENE_PACK_INTERPOLATION: Final = {"full": "pulse", "reduced": "cosine", "static": "none"}


def _dimmed_color(color: str, brightness: float) -> str:
    try:
        factor = max(0.0, min(1.0, float(brightness)))
    except (TypeError, ValueError):
        factor = 1.0
    red = int(color[1:3], 16)
    green = int(color[3:5], 16)
    blue = int(color[5:7], 16)
    return f"#{round(red * factor):02X}{round(green * factor):02X}{round(blue * factor):02X}"


def _scene_pack_program(pack, *, led_count: int) -> str:
    """Compile the pack's scene-by-scene policy tour into a safe program."""
    from .core_effects import BASE_COLOR
    from .presentation_compiler import compile_presentation_program

    lines: list[str] = []
    for entry in pack.scenes:
        policy = entry.policy
        color = _dimmed_color(
            _SCENE_PACK_COLORS.get(entry.scene.value, BASE_COLOR),
            getattr(policy, "brightness", 1.0),
        )
        motion = getattr(getattr(policy, "effective_motion", None), "value", "static")
        lines.append(
            f"{color} {_SCENE_PACK_STEP_MS.get(motion, 1400)}ms "
            f"{_SCENE_PACK_INTERPOLATION.get(motion, 'none')}"
        )
    if len(lines) > 1:
        lines.append("repeat")
    compiled = compile_presentation_program(
        "\n".join(lines) or "off", led_count=led_count
    )
    return compiled.program


@command("list_scene_packs", main_thread=False)
def _cmd_list_scene_packs(self, args):
    from .scene_pack_store import ScenePackStore, ScenePackStoreError

    try:
        packs = ScenePackStore().list()
    except ScenePackStoreError as error:
        raise CommandError("internal", str(error)) from error
    return {"packs": [_scene_pack_summary(pack) for pack in packs]}


@command("import_scene_pack")
def _cmd_import_scene_pack(self, args):
    from .effect_pack_store import PackMutationStatus
    from .scene_pack_store import ScenePackStore, ScenePackStoreError

    raw = args.get("path")
    if not isinstance(raw, str) or not raw.strip():
        raise CommandError("invalid_args", "path is required")
    path = Path(raw).expanduser()
    store = ScenePackStore()
    try:
        # Validate and preview BEFORE any mutation -- the store re-validates
        # the same plan on install, so a refused pack never writes a byte.
        plan = store.preview_source(path)
    except ScenePackStoreError as error:
        raise CommandError("invalid_pack", str(error)) from error
    try:
        if args.get("update"):
            receipt = store.update(plan.pack)
        else:
            receipt = store.install(plan.pack)
    except ScenePackStoreError as error:
        raise CommandError("invalid_pack", str(error)) from error
    if receipt.status is PackMutationStatus.REFUSED:
        code = "conflict" if receipt.reason == "already_installed" else "refused"
        raise CommandError(code, f"scene pack {receipt.pack_id} refused: {receipt.reason}")
    self._core_log(f"core: imported scene pack {receipt.pack_id} ({len(plan.pack.scenes)} scenes)")
    return {
        "pack_id": receipt.pack_id,
        "name": plan.pack.name,
        "scenes": [entry.scene.value for entry in plan.pack.scenes],
        "installed": True,
        "migrated": bool(plan.migrated),
        "status": receipt.status.value,
    }


@command("preview_scene_pack", main_thread=False)
def _cmd_preview_scene_pack(self, args):
    from .core_effects import _render_led_count
    from .scene_pack_store import ScenePackStore, ScenePackStoreError

    pack_id = args.get("pack_id")
    if not isinstance(pack_id, str) or not pack_id.strip():
        raise CommandError("invalid_args", "pack_id is required")
    try:
        plan = ScenePackStore().preview(pack_id.strip())
    except ScenePackStoreError as error:
        raise CommandError("not_found", f"no such scene pack: {pack_id}") from error
    led_count = _render_led_count(args.get("led_count"))
    try:
        program = _scene_pack_program(plan.pack, led_count=led_count)
    except Exception as error:
        raise CommandError("internal", f"preview render failed: {error.__class__.__name__}") from error
    return {"pack_id": plan.pack.pack_id, "led_count": led_count, "program": program}


#: Seconds after the daemon is ready before the transcript caches warm.
USAGE_WARM_DELAY_SECONDS = 8.0


def _usage_history_service(self):
    """The daemon's one ``UsageHistoryService`` (scans off the socket thread)."""
    from . import core_usage_history

    service = getattr(self, "_core_usage_history_service", None)
    if service is None:
        from .usage_index_worker import history_document, in_process

        def scan(provider, days):
            return core_usage_history.scan_provider_pass(provider, days=days)

        def scan_in_child(provider, days, interactive):
            return core_usage_history.ProjectedScan(
                history_document(self.settings, provider, days, interactive=interactive),
            )

        service = core_usage_history.UsageHistoryService(
            scan,
            self._core_publish_event,
            log=self._core_log,
            enabled=lambda: self.settings.token_history_enabled,
            prioritized_scan=None if in_process() else scan_in_child,
        )
        self._core_usage_history_service = service
    return service


def _stop_usage_history(self) -> None:
    service = getattr(self, "_core_usage_history_service", None)
    if service is not None:
        service.close()
        self._core_usage_history_service = None
    schedule = getattr(self, "_core_usage_warm_schedule", None)
    if schedule is not None:
        schedule.close()
        self._core_usage_warm_schedule = None


def _sync_token_history(self):
    from .token_history_index import set_enabled

    set_enabled(self.settings.token_history_enabled)
    _stop_usage_history(self)
    reuse = getattr(self, "_core_native_graph_reuse", None)
    if reuse is not None:
        reuse.close()
        self._core_native_graph_reuse = None
    if self.settings.token_history_enabled and getattr(self, "_core_ready_at", None) is not None:
        _usage_history_warm_later(self)


def _process_age_seconds() -> float | None:
    """Seconds since this process was spawned, from libproc's start time;
    None when it cannot be read. For the launch timing line only."""
    try:
        from .antigravity_process_identity import _process_facts

        facts = _process_facts(os.getpid())
    except Exception:
        return None
    if facts is None:
        return None
    return max(0.0, time.time() - (facts[2] + facts[3] / 1_000_000))


def _usage_history_warm_later(self) -> None:
    """Warm the transcript caches shortly after start so the first
    ``usage_history`` answers inside its budget instead of a cold scan."""

    from .token_history_index import set_enabled

    set_enabled(self.settings.token_history_enabled)
    if not self.settings.token_history_enabled:
        return
    if getattr(self, "_core_usage_warm_schedule", None) is not None:
        return
    from .history_warm_schedule import HistoryWarmSchedule

    service = _usage_history_service(self)
    # This clock runs while the Mac sleeps, so waking up brings a pass.
    schedule = HistoryWarmSchedule(clock=lambda: time.clock_gettime(time.CLOCK_MONOTONIC))
    self._core_usage_warm_schedule = schedule

    def warm() -> None:
        # Waiting on the service's own stopping flag, not sleeping: a quit
        # inside the delay ends this thread now rather than leaving it to
        # wake during interpreter shutdown.
        if service.stopping.wait(USAGE_WARM_DELAY_SECONDS):
            return
        from .core_usage_history import HISTORY_PROVIDERS
        from .provider_homes import primary_codex_home
        from .token_history_index import history_roots, note_checked

        try:
            while self.settings.token_history_enabled and not service.stopping.is_set():
                settings = self.settings
                selected = set(settings.usage_graph_providers)
                snapshot = getattr(self, "last_snapshot", None)
                if snapshot is not None:
                    selected.update(status.provider for status in snapshot.statuses)
                roots = history_roots(
                    (provider for provider in HISTORY_PROVIDERS if provider in selected),
                    extras=getattr(settings, "provider_extra_homes", None),
                )
                if "codex" in roots:
                    roots["codex"] += (primary_codex_home() / "config.toml",)
                settled = service.settled()
                quiet = schedule.tick(roots, warm=service.warm, settled=settled)
                note_checked({**settled, **dict.fromkeys(quiet, time.time())})
                # A first read or a rebuild carries on now, not next time.
                if unfinished := service.unfinished():
                    service.warm(unfinished, force=True)
                if service.stopping.wait(60.0):
                    return
        except Exception as error:
            self._core_log(f"core: usage history warm-up failed: {error.__class__.__name__}")
        finally:
            schedule.close()

    threading.Thread(target=warm, name="JRBarUsageWarm", daemon=True).start()


@command("usage_history", main_thread=False)
def _cmd_usage_history(self, args):
    from . import core_usage_history

    if not self.settings.token_history_enabled:
        raise CommandError("disabled", "Token history is off.")
    observe = args.get("observe", False)
    if type(observe) is not bool:
        raise CommandError("invalid_args", "observe must be a boolean")
    provider = str(args.get("provider") or "").strip()
    if not provider:
        raise CommandError("not_found", "provider is required")
    range_name = str(args.get("range") or "30d")
    if core_usage_history.range_days(range_name) is None:
        raise CommandError("invalid_range", "range must be 7d, 30d, 90d or 365d")
    with self._core_lock:
        state = self._core_documents.get("state") or {}
    account = None
    source_state = None
    for entry in ((state.get("usage") or {}).get("providers") or []):
        if entry.get("id") == provider:
            account = entry.get("account")
            source_state = entry.get("state")
            break
    # A provider with no configured account still answers when the daemon
    # can say something true about it: transcripts to scan, or a price table
    # to quote (some providers have no transcripts here, but Usage Center still
    # shows its rate card, marked estimated). Anything else is not found.
    if (
        account is None
        and source_state is None
        and provider not in core_usage_history.HISTORY_PROVIDERS
        and provider not in core_usage_history.REFERENCE_MODEL
    ):
        raise CommandError("not_found", f"no usage source for {provider}")
    # Transcript totals span configured homes, not the first quota account.
    service = _usage_history_service(self)
    try:
        if observe:
            document = service.observe(provider, range_name, state=source_state)
            if document is None:
                raise CommandError("unavailable", "No local history reading is available yet. Try Refresh.")
            return document
        return service.document(provider, range_name, state=source_state, budget=0)
    except core_usage_history.UsageHistoryScanError:
        raise CommandError("unavailable", core_usage_history.FAILURE_MESSAGE) from None


@command("usage_graph", main_thread=False)
def _cmd_usage_graph(self, args):
    """The shared-axis usage chart -- the Overview's Usage pane.

    Days, metric and providers are per-request overrides. The requested
    graph runs in a disposable user-initiated worker, unless nothing it
    counts has changed: then the daemon answers with the saved chart.
    """
    from .t3_compat import T3ReadOnlyPolicy
    from .usage_index_worker import UsageIndexUnavailable, graph_document, in_process

    if not self.settings.token_history_enabled:
        raise CommandError("disabled", "Token history is off.")
    t3_policy = getattr(self, "_t3_read_only_policy", None)
    if type(t3_policy) is not T3ReadOnlyPolicy:
        t3_policy = None
    try:
        options = {"days": args.get("days"), "metric": args.get("metric"),
                   "provider_ids": args.get("providers"), "t3_policy": t3_policy}
        if in_process():
            from .usage_graph_worker import usage_graph_document

            return usage_graph_document(self.settings, indexed_only=True, **options)
        return graph_document(self.settings, **options)
    except ValueError as error:
        raise CommandError("invalid_args", str(error)) from error
    except UsageIndexUnavailable:
        raise CommandError("unavailable", "The local usage graph could not be read. Try again.") from None


@command("usage_report", main_thread=False)
def _cmd_usage_report(self, args):
    """Tokens and estimated cost by project, model, provider or day."""
    from datetime import date

    from .core_usage_history import FAILURE_MESSAGE, UsageHistoryScanError
    from .usage_index_worker import UsageIndexUnavailable, in_process, report_document
    from .usage_report import GROUPS, read_usage_report, report_days

    if not self.settings.token_history_enabled:
        raise CommandError("disabled", "Token history is off.")
    by = args.get("by", "project")
    if by not in GROUPS:
        raise CommandError("invalid_args", "by must be one of " + ", ".join(GROUPS))
    try:
        first, last = report_days(args.get("from"), args.get("to"), date.today())
        if in_process():
            return read_usage_report(first, last, by)
        return report_document(self.settings, first, last, by)
    except ValueError as error:
        raise CommandError("invalid_args", str(error)) from None
    except (UsageHistoryScanError, UsageIndexUnavailable):
        raise CommandError("unavailable", FAILURE_MESSAGE) from None


@command("refresh_usage")
def _cmd_refresh_usage(self, args):
    providers = tuple(p for p in (args.get("providers") or []) if isinstance(p, str))
    instance = args.get("instance")
    if instance is not None:
        if not isinstance(instance, str) or not instance or len(providers) != 1:
            raise CommandError("invalid_args", "instance requires one provider")
        from .provider_instances import ProviderInstanceKey

        try:
            ProviderInstanceKey(providers[0], instance)
        except (ValueError, TypeError):
            raise CommandError("invalid_args", "invalid provider instance") from None
    scope = ((providers[0], instance),) if instance is not None else providers or None
    self._request_provider_usage(force=True, providers=scope)
    return {"requested_at": time.time(), "providers": list(providers)}


@command("reset_status")
def _cmd_reset_status(self, args):
    from .provider_reset_settings_action import reset_replay_documents

    if "retry" in args and type(args["retry"]) is not bool:
        raise CommandError("invalid_args", "retry must be a boolean")
    if args.get("retry"):
        self._persist_reset_delivery_state(retry=True)
    documents = reset_replay_documents(self)
    return {"events": documents[:16], "remaining": max(0, len(documents) - 16),
            "persistence": self._reset_persistence().document()}


@command("reset_receipt")
def _cmd_reset_receipt(self, args):
    """The app's report on a ``quota_reset`` it was sent: ``delivered``
    (the burst was on screen), ``held``, ``dropped``, ``expired`` or
    ``suppressed``, with a one-word reason. Recorded on the event in the
    reset delivery store, so a celebration that never landed is visible
    in ``provider-reset-events.json`` instead of failing silently, and
    ``delivered``/``dropped`` close the greet's replay offer for good.
    """
    event_id = args.get("event_id")
    if not isinstance(event_id, str) or not event_id:
        raise CommandError("invalid_args", "event_id is required")
    outcome = args.get("outcome")
    if not isinstance(outcome, str) or not outcome:
        raise CommandError("invalid_args", "outcome is required")
    reason = args.get("reason")
    if not isinstance(reason, str) or not reason:
        reason = "unspecified"
    from .provider_reset_settings_action import apply_app_reset_receipt

    try:
        result = apply_app_reset_receipt(self, event_id, outcome, reason)
    except KeyError as error:
        raise CommandError("not_found", f"no such reset event: {event_id}") from error
    except ValueError as error:
        raise CommandError("invalid_args", str(error)) from error
    log = getattr(self, "_core_log", None)
    if callable(log):
        log(f"reset receipt {event_id}: {outcome} ({reason})")
    return result


# Usage hooks (lane oss): the Settings Hooks section's rules and Test button.
@command("usage_hooks_status", main_thread=False)
def _cmd_usage_hooks_status(self, args):
    from .usage_hooks_cli import core_status_command

    return core_status_command(self, args)


@command("usage_hooks_test", main_thread=False)
def _cmd_usage_hooks_test(self, args):
    from .usage_hooks_cli import core_test_command

    return core_test_command(self, args)


# The Claude statusLine switch (lane oss): writes ~/.claude/settings.json,
# never over someone else's statusLine.
@command("claude_statusline_install")
def _cmd_claude_statusline_install(self, args):
    from .claude_statusline_source import core_install_command

    return core_install_command(self, args)


@command("claude_statusline_uninstall")
def _cmd_claude_statusline_uninstall(self, args):
    from .claude_statusline_source import core_uninstall_command

    return core_uninstall_command(self, args)


def _provider_credentials(self):
    from .provider_credential_store import ProviderCredentialStore

    store = getattr(self, "_jrbar_provider_credential_store", None)
    if store is None:
        store = ProviderCredentialStore()
        self._jrbar_provider_credential_store = store
    return store


@command("devin_session_profiles", main_thread=False)
def _cmd_devin_session_profiles(self, args):
    from .devin_session import profiles

    return profiles(args)


@command("devin_session_import", main_thread=False)
def _cmd_devin_session_import(self, args):
    from .devin_session import import_session

    return import_session(args, _provider_credentials(self))


@command("factory_session_profiles", main_thread=False)
def _cmd_factory_session_profiles(self, args):
    from .factory_session import profiles

    return profiles(args, credentials=_provider_credentials(self))


@command("factory_session_import", main_thread=False)
def _cmd_factory_session_import(self, args):
    from .factory_session import import_session

    return import_session(args, _provider_credentials(self))


@command("factory_session_disconnect", main_thread=False)
def _cmd_factory_session_disconnect(self, args):
    from .factory_session import disconnect

    result = disconnect(args, _provider_credentials(self))
    request = getattr(self, "_request_provider_usage", None)
    if callable(request):
        on_main = getattr(self, "_core_on_main", lambda action: action())
        on_main(lambda: request(force=True, providers=(("factory", result["instance"]),)))
    return result


@command("set_provider_credential", main_thread=False)
def _cmd_set_provider_credential(self, args):
    from .provider_credential_commands import change_credential

    try:
        return change_credential(args, _provider_credentials(self))
    except CommandError:
        raise
    except Exception:
        raise CommandError("credential_unavailable", "provider credential storage is unavailable") from None


@command("connect_factory_api_key", main_thread=False)
def _cmd_connect_factory_api_key(self, args):
    from .provider_credential_commands import change_credential
    from .provider_usage_factory import validate_factory_api_key

    try:
        return change_credential(
            {**args, "provider": "factory", "account": "api-key"},
            _provider_credentials(self), validate=validate_factory_api_key,
        )
    except CommandError:
        raise
    except Exception:
        raise CommandError("credential_unavailable", "provider credential storage is unavailable") from None


@command("delete_provider_credential", main_thread=False)
def _cmd_delete_provider_credential(self, args):
    from .provider_credential_commands import change_credential

    try:
        return change_credential(args, _provider_credentials(self), delete=True)
    except CommandError:
        raise
    except Exception:
        raise CommandError("credential_unavailable", "provider credential storage is unavailable") from None


@command("list_providers")
def _cmd_list_providers(self, args):
    only = args.get("provider")
    instance = args.get("instance")
    if only is not None and (not isinstance(only, str) or not only):
        raise CommandError("invalid_args", "provider must be a nonempty string")
    if instance is not None and (not isinstance(instance, str) or not instance):
        raise CommandError("invalid_args", "instance must be a nonempty string")
    from .provider_management import ProviderManagementError, provider_rows

    try:
        rows = provider_rows(
            credentials=_provider_credentials(self),
            state=getattr(self, "provider_usage_state", None),
            only=only,
            instance=instance,
        )
    except ProviderManagementError as exc:
        raise CommandError(exc.code, str(exc)) from exc
    return {"providers": rows}


@command("set_provider_enabled")
def _cmd_set_provider_enabled(self, args):
    provider = args.get("provider")
    enabled = args.get("enabled")
    instance = args.get("instance") or "default"
    if not isinstance(provider, str) or not provider:
        raise CommandError("invalid_args", "provider is required")
    if type(enabled) is not bool:
        raise CommandError("invalid_args", "enabled must be a boolean")
    if not isinstance(instance, str) or not instance:
        raise CommandError("invalid_args", "instance must be a nonempty string")
    from .provider_management import ProviderManagementError, set_provider_enabled

    try:
        row = set_provider_enabled(
            provider,
            enabled,
            source_instance_id=instance,
            credentials=_provider_credentials(self),
        )
    except ProviderManagementError as exc:
        raise CommandError(exc.code, str(exc)) from exc
    # Either direction lands in the next state push: an enable needs a
    # fresh read, a disable needs the row to stop showing the old quota.
    try:
        self._request_provider_usage(force=True, providers=(provider,))
    except Exception:
        pass
    return {"provider": row}


@command("set_provider_usage_consent")
def _cmd_set_provider_usage_consent(self, args):
    provider = args.get("provider")
    enabled = args.get("enabled")
    instance = args.get("instance") or "default"
    source = args.get("source") or "settings"
    if not isinstance(provider, str) or not provider:
        raise CommandError("invalid_args", "provider is required")
    if type(enabled) is not bool:
        raise CommandError("invalid_args", "enabled must be a boolean")
    if not isinstance(instance, str) or not instance:
        raise CommandError("invalid_args", "instance must be a nonempty string")
    if not isinstance(source, str):
        raise CommandError("invalid_args", "source must be a string")
    from .provider_management import ProviderManagementError, set_provider_usage_consent

    try:
        row = set_provider_usage_consent(
            provider,
            enabled,
            source=source,
            source_instance_id=instance,
            credentials=_provider_credentials(self),
        )
    except ProviderManagementError as exc:
        raise CommandError(exc.code, str(exc)) from exc
    # On needs a first read; off needs the card to stop showing the number.
    try:
        scope = (provider,) if instance == "default" else ((provider, instance),)
        self._request_provider_usage(force=True, providers=scope)
    except Exception:
        pass
    return {"provider": row}


@command("set_provider_options")
def _cmd_set_provider_options(self, args):
    provider = args.get("provider")
    options = args.get("options")
    instance = args.get("instance", "default")
    if not isinstance(provider, str) or not provider:
        raise CommandError("invalid_args", "provider is required")
    if not isinstance(options, dict):
        raise CommandError("invalid_args", "options must be an object")
    if not isinstance(instance, str) or not instance:
        raise CommandError("invalid_args", "instance must be a nonempty string")
    from .provider_management import ProviderManagementError, set_provider_options

    try:
        row = set_provider_options(provider, options, source_instance_id=instance,
                                   credentials=_provider_credentials(self))
    except ProviderManagementError as exc:
        raise CommandError(exc.code, str(exc)) from exc
    try:
        scope = ((provider, instance),)
        self._request_provider_usage(force=True, providers=scope)
    except Exception:
        pass
    return {"provider": row}


@command("provider_consent")
def _cmd_provider_consent(self, args):
    action = args.get("action")
    provider = args.get("provider")
    browser = args.get("browser")
    profile = args.get("profile")
    instance = args.get("instance")
    if instance is not None and (not isinstance(instance, str) or not instance):
        raise CommandError("invalid_args", "instance must be a nonempty string")
    from .provider_browser_consent import load_browser_consents
    from .provider_management import (
        ProviderManagementError,
        grant_browser_consent,
        revoke_browser_consent,
    )

    if action == "list":
        rows = [
            {
                "provider_id": consent.provider_id,
                "source_instance_id": consent.source_instance_id,
                "browser": consent.browser,
                "profile": consent.profile,
                "domains": list(consent.domains),
                "fields": list(consent.fields),
                "background_repair": consent.background_repair,
                "granted_at": consent.granted_at,
            }
            for consent in load_browser_consents().store.consents
            if (provider is None or consent.provider_id == provider)
            and (instance is None or consent.source_instance_id == instance)
        ]
        return {"consents": rows}
    for name, value in (("provider", provider), ("browser", browser), ("profile", profile)):
        if not isinstance(value, str) or not value:
            raise CommandError("invalid_args", f"{name} is required")
    try:
        if action == "grant":
            consent = grant_browser_consent(
                provider,
                browser,
                profile,
                background_repair=bool(args.get("background_repair")),
                source_instance_id=instance or "default",
            )
        elif action == "revoke":
            consent = revoke_browser_consent(
                provider,
                browser,
                profile,
                source_instance_id=instance or "default",
                credentials=_provider_credentials(self),
            )
            try:
                self._request_provider_usage(force=True, providers=(provider,))
            except Exception:
                pass
        else:
            raise CommandError("invalid_args", "action must be list, grant, or revoke")
    except ProviderManagementError as exc:
        raise CommandError(exc.code, str(exc)) from exc
    return {"consent": consent}


@command("provider_add_instance")
def _cmd_provider_add_instance(self, args):
    provider = args.get("provider")
    instance = args.get("instance")
    label = args.get("label")
    if not isinstance(provider, str) or not provider:
        raise CommandError("invalid_args", "provider is required")
    if not isinstance(instance, str) or not instance:
        raise CommandError("invalid_args", "instance is required")
    if label is not None and not isinstance(label, str):
        raise CommandError("invalid_args", "label must be a string")
    from .provider_management import (
        ProviderManagementError,
        add_provider_instance,
    )

    try:
        row = add_provider_instance(
            provider,
            instance,
            label=label,
            credentials=_provider_credentials(self),
        )
    except ProviderManagementError as exc:
        raise CommandError(exc.code, str(exc)) from exc
    try:
        self._request_provider_usage(force=True, providers=(provider,))
    except Exception:
        pass
    return {"provider": row}


def _require_usage_on(self, provider, instance):
    """A click that would read a provider's sign-in needs its usage on: the
    card says "usage off" until the person turns the provider on."""
    from .provider_usage_consent import is_usage_off

    state = getattr(self, "provider_usage_state", None)
    for item in getattr(state, "snapshots", ()) or ():
        if getattr(item, "identity", None) == (provider, instance) and is_usage_off(item):
            from .provider_ids import provider_display_name

            label = provider_display_name(str(provider))
            raise CommandError(
                "usage_off",
                f"{label} usage is off. Turn it on in Settings > Agents first; "
                "nothing is read or sent until you do.",
            )


@command("provider_action", main_thread=False)
def _cmd_provider_action(self, args):
    on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())
    provider = args.get("provider")
    instance = args.get("instance") or "default"
    action = args.get("action")
    if not isinstance(provider, str) or not provider:
        raise CommandError("invalid_args", "provider is required")
    if not isinstance(instance, str) or not instance:
        raise CommandError("invalid_args", "instance must be a nonempty string")
    if action is not None and (
        not isinstance(action, str) or action not in {"resign_in", "hide", "open_app", "sign_in", "manage"}
    ):
        raise CommandError("invalid_args", "action must be resign_in, hide, open_app, sign_in or manage")
    from .provider_browser_access import perform_provider_usage_action
    from .provider_usage_platform import provider_descriptor

    try:
        descriptor = provider_descriptor(provider)
    except ValueError as exc:
        raise CommandError("unknown_provider", f"unknown provider {provider!r}") from exc
    on_main(lambda: _require_usage_on(self, provider, instance))
    if action in {None, "hide", "open_app", "sign_in", "manage"}:
        from .provider_availability import availability_document

        snapshot = next((item for item in getattr(getattr(self, "provider_usage_state", None), "snapshots", ())
                         if item.identity == (provider, instance)), None)
        detect = getattr(self, "_core_detected_agents", lambda: {})
        if snapshot is not None:
            availability = availability_document(snapshot, now=time.time(), installed=on_main(detect).get(provider))
            if action in {"hide", "open_app"} and availability["action_kind"] != action:
                raise CommandError("unavailable", "This provider action is no longer available")
            if action == "hide":
                from .provider_usage_settings import (
                    ProviderUsageSettingsWriteRefusedError,
                    load_provider_usage_settings,
                    save_provider_usage_settings,
                )

                def hide():
                    loaded = load_provider_usage_settings()
                    updated = loaded.settings.with_option(provider, "panel_hidden", "true", source_instance_id=instance)
                    try:
                        save_provider_usage_settings(updated, loaded=loaded)
                    except ProviderUsageSettingsWriteRefusedError as exc:
                        raise CommandError("settings_changed", str(exc)) from exc
                    self._request_provider_usage(force=True, providers=((provider, instance),))

                on_main(hide)
                return {"provider": provider, "instance": instance, "message": "Provider hidden from the panel."}
            if action == "open_app" or (action is None and availability["action_kind"] == "open_app"):
                try:
                    completed = subprocess.run(["/usr/bin/open", "-a", descriptor.label],
                                               capture_output=True, timeout=5, check=False)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise CommandError("unavailable", f"Could not open {descriptor.label}") from exc
                if completed.returncode != 0:
                    raise CommandError("not_found", f"Could not open {descriptor.label} on this Mac")
                on_main(lambda: self._request_provider_usage(force=True, providers=((provider, instance),)))
                return {"provider": provider, "instance": instance, "message": f"Opening {descriptor.label}."}
            if availability["action_kind"] == "hide":
                raise CommandError("invalid_args", "Choose the explicit hide action")
            kind = availability["action_kind"]
            if action in {"sign_in", "manage"} and kind != action:
                raise CommandError("unavailable", "This provider action changed. Reload providers and try again.")
            if kind == "manage":
                from .provider_availability import status_sentence

                message = (
                    status_sentence(snapshot.reason_code, descriptor.label)
                    if (snapshot.reason_code or "").startswith("cliproxy_")
                    else f"Open Settings > Agents and choose {descriptor.label} to reconnect or allow access."
                )
                return {"provider": provider, "instance": instance,
                        "message": message}
            if kind == "sign_in":
                return _cmd_provider_sign_in(self, {"provider": provider, "instance": instance})
            staged_action = availability.get("action", snapshot.action_label)
            if staged_action in {"Retry", "Retry later"}:
                on_main(lambda: self._request_provider_usage(force=True, providers=((provider, instance),)))
                return {"provider": provider, "instance": instance,
                        "message": f"{descriptor.label} usage refresh requested."}
            if provider == "claude" and staged_action in {
                "Connect Claude usage", "Reconnect Claude", "Allow Claude Keychain access",
            }:
                action = "resign_in"
    if action in {"hide", "open_app", "sign_in", "manage"}:
        raise CommandError("unavailable", "No current provider row for this action")
    if provider == "factory" or (provider in {"kimi", "kilo", "kiro"} and action is None):
        snapshots = getattr(getattr(self, "provider_usage_state", None), "snapshots", ())
        if any(item.identity == (provider, instance) and getattr(item.state, "value", item.state) == "disabled"
               for item in snapshots):
            raise CommandError("usage_off", f"Turn on {descriptor.label} usage before refreshing it")
        scope = ((provider, instance),)
        on_main(lambda: self._request_provider_usage(force=True, providers=scope))
        return {"provider": provider, "instance": instance,
                "message": f"{descriptor.label} usage refresh requested."}
    if action == "resign_in":
        # "Re-sign in" / "Update provider" from the Usage Center: re-pull
        # whatever sign-in the provider's own tooling holds even when no
        # staged action label is on the card, then the same feedback +
        # outcome-watch + forced-refresh tail the staged flow uses.
        from .provider_reconnect import reconnect_provider

        state = getattr(self, "provider_usage_state", None)
        snapshot = next(
            (
                item
                for item in getattr(state, "snapshots", ()) or ()
                if getattr(item, "identity", None) == (provider, instance)
            ),
            None,
        )
        result = reconnect_provider(
            provider,
            instance,
            reason_code=getattr(snapshot, "reason_code", None),
        )
        message = result.message
        def after_click():
            feedback = getattr(self, "_show_provider_usage_feedback", None)
            if callable(feedback):
                try:
                    feedback(message)
                except Exception:
                    pass
            try:
                self._jrbar_reconnect_watch = (provider, instance, time.time())
            except Exception:
                pass
            try:
                scope = (
                    (provider,)
                    if instance == "default"
                    else ((provider, instance),)
                )
                self._request_provider_usage(force=True, providers=scope)
            except Exception:
                pass

        on_main(after_click)
        return {
            "provider": provider,
            "instance": instance,
            "message": message,
            "sign_in_url": result.sign_in_url,
        }
    message = perform_provider_usage_action(self, provider, instance)
    if message is None:
        raise CommandError(
            "unsupported",
            "no staged action matches this provider's current state",
        )
    return {"provider": provider, "instance": instance, "message": message}


@command("provider_sign_in", main_thread=False)
def _cmd_provider_sign_in(self, args):
    """Fix sign-in: the best automatic thing for a provider whose card is not
    ready (``provider_sign_in.py``). Explicit only: a click, never a timer.
    It waits on its own action lane (``core_server.ACTION_LANE_COMMANDS``)
    because a Claude Code renewal can take up to 90 s, and nothing else the
    app sends, reads included, may wait behind it."""
    provider = _known_provider(args.get("provider"))
    instance = args.get("instance") or "default"
    terminal = args.get("terminal")
    if not isinstance(instance, str) or not instance:
        raise CommandError("invalid_args", "instance must be a nonempty string")
    _require_usage_on(self, provider, instance)
    if terminal is not None and not isinstance(terminal, str):
        raise CommandError("invalid_args", "terminal must be a bundle identifier")
    on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())
    state = getattr(self, "provider_usage_state", None)
    snapshot = next(
        (
            item
            for item in getattr(state, "snapshots", ()) or ()
            if getattr(item, "identity", None) == (provider, instance)
        ),
        None,
    )
    reason_code = getattr(snapshot, "reason_code", None)
    action_label = getattr(snapshot, "action_label", None)
    signed_out = None
    if snapshot is not None:
        card_state = getattr(getattr(snapshot, "state", None), "value", None)
        signed_out = card_state == "needs_sign_in" or reason_code == "authentication_required"
    fixer = getattr(self, "_jrbar_provider_sign_in", None)
    if fixer is None:
        from .provider_sign_in import ProviderSignIn

        fixer = ProviderSignIn(log=getattr(self, "_core_log", None))
        self._jrbar_provider_sign_in = fixer
    result = fixer.sign_in(
        provider,
        instance,
        terminal=terminal,
        reason_code=reason_code,
        signed_out=signed_out,
        action_label=action_label if isinstance(action_label, str) else None,
    )

    def after_click() -> None:
        # The same tail the staged flow has: the sentence reaches the
        # feedback sink, the outcome watch is armed, and the provider's usage
        # refresh is forced so the card flips in seconds, not at the next poll.
        feedback = getattr(self, "_show_provider_usage_feedback", None)
        if callable(feedback):
            try:
                feedback(result.message)
            except Exception:
                pass
        try:
            self._jrbar_reconnect_watch = (provider, instance, time.time())
        except Exception:
            pass
        try:
            scope = (provider,) if instance == "default" else ((provider, instance),)
            self._request_provider_usage(force=True, providers=scope)
        except Exception:
            pass

    on_main(after_click)
    return {
        "provider": provider,
        "instance": instance,
        "outcome": result.outcome,
        "message": result.message,
        "command": result.command,
        "sign_in_url": result.sign_in_url,
    }


def _provider_updates_of(self):
    """The daemon's one ``ProviderUpdates`` (``provider_updates.py``): the
    updater runs and the opt-in update check. Built on first use."""
    updates = getattr(self, "_jrbar_provider_updates", None)
    if updates is None:
        from .provider_updates import ProviderUpdates

        def checks_enabled() -> bool:
            return getattr(getattr(self, "settings", None), "provider_update_checks_enabled", False) is True

        publish = getattr(self, "_core_publish_state_soon", None)
        updates = ProviderUpdates(
            checks_enabled=checks_enabled,
            on_change=publish if callable(publish) else None,
            log=getattr(self, "_core_log", None),
        )
        self._jrbar_provider_updates = updates
    return updates


def _known_provider(provider: object) -> str:
    """``provider`` as a string the provider registry knows, else the same
    refusals ``provider_action`` gives."""
    if not isinstance(provider, str) or not provider:
        raise CommandError("invalid_args", "provider is required")
    from .provider_usage_platform import provider_descriptor

    try:
        provider_descriptor(provider)
    except ValueError as exc:
        raise CommandError("unknown_provider", f"unknown provider {provider!r}") from exc
    return provider


@command("provider_update", main_thread=False)
def _cmd_provider_update(self, args):
    """Settings > Agents & Usage' Update button: run the provider's own updater on a
    worker thread and reply at once (``provider_updates.py``). The command is
    the daemon's own table's; the app sends only a provider id. Explicit
    only: nothing starts an updater on a timer."""
    return _provider_updates_of(self).update(_known_provider(args.get("provider")))


@command("provider_update_check", main_thread=False)
def _cmd_provider_update_check(self, args):
    """The Agents refresh asks for a fresh "update available" look. Does
    nothing at all (no request, no thread) unless
    ``provider_update_checks_enabled`` is on."""
    return _provider_updates_of(self).check(forced=True)


def _firmware_service_of(self):
    """The daemon's one ``FirmwareService`` (``firmware_update.py``): what
    Settings > Devices & Lighting shows about each device's firmware and the update job.
    Built on first use; it does nothing until a command asks."""
    service = getattr(self, "_jrbar_firmware", None)
    if service is None:
        from . import daemon_controller as legacy
        from .device_writer import discover_devices
        from .firmware_update import DeviceRef, FirmwareService

        def refs() -> list:
            def collect() -> list:
                found = []
                for device in self.status_bar_devices(remember=False):
                    if device.device_id == legacy.VIRTUAL_DEVICE_ID:
                        continue
                    found.append(
                        DeviceRef(
                            id=device.device_id,
                            name=device.name,
                            root=Path(device.root),
                            connected=bool(device.connected),
                        )
                    )
                return found

            return self._core_on_main(collect)

        def partners(ref) -> list:
            # A linked pair is written as one, so it is held as one.
            if not bool(getattr(self.settings, "devices_linked", True)):
                return []
            return [other.root for other in refs() if other.connected and other.id != ref.id]

        battery_memo: list = [0.0, None]

        def battery():
            now = time.monotonic()
            if now - battery_memo[0] > 15.0:
                battery_memo[0] = now
                try:
                    from .battery import read_battery_snapshot

                    battery_memo[1] = read_battery_snapshot()
                except Exception:
                    battery_memo[1] = None
            return battery_memo[1]

        def changed() -> None:
            _repaint_after_firmware(self, getattr(service, "job", None))
            publish = getattr(self, "_core_publish_state_soon", None)
            if callable(publish):
                publish()
            # The hardware writer pauses and resumes with the hold.
            try:
                self._core_on_main(self.reconcile_lid_observation)
            except Exception:
                pass

        service = FirmwareService(
            state_dir=default_state_dir(),
            devices=refs,
            find_roots=lambda: [candidate.root for candidate in discover_devices()],
            partners=partners,
            battery=battery,
            on_change=changed,
        )
        self._jrbar_firmware = service
    return service


def _repaint_after_firmware(self, job) -> None:
    """Paint every strip again, once, when an update has let go of it. The
    drive still holds our ``LEDS.LED``, so nothing else would notice that the
    device restarted and is dark."""
    from . import daemon_controller as legacy
    from .firmware_hold import held_reason

    if job is None or job.outcome is None or held_reason(job.root) is not None:
        return
    if getattr(self, "_core_firmware_repainted", None) is job:
        return
    self._core_firmware_repainted = job

    def paint() -> None:
        for controller in (self.agent_led_controllers_by_device or {}).values():
            controller.pending_reboot_repaint = True
        repaint(self)

    try:
        self._core_on_main(paint)
    except Exception:
        legacy.log_status_bar(f"core: repaint after firmware failed: {traceback.format_exc(limit=3)}")


@command("firmware_status", main_thread=False)
def _cmd_firmware_status(self, args):
    """Settings > Devices & Lighting > Firmware: each device's firmware read fresh and
    compared offline with the pinned releases. No request leaves the Mac and
    nothing is written (``firmware_update.py``)."""
    return _firmware_service_of(self).status_document()


@command("prepare_package_upgrade", main_thread=False)
def _cmd_prepare_package_upgrade(_self, _args):
    from .firmware_hold import prepare_package_upgrade

    return {"ready": prepare_package_upgrade()}


@command("firmware_update", main_thread=False)
def _cmd_firmware_update(self, args):
    """Update one device's firmware: a click on "Download and update" after
    the confirmation sheet, or ``jrbar firmware upgrade --yes``. Explicit
    only: the only network request firmware ever causes happens inside this
    command, and nothing starts it on a timer. Replies at once; the job
    reports through ``state.firmware``."""
    from .firmware_update import UpdateRefused

    package = args.get("package")
    if package is not None and (not isinstance(package, str) or not package or len(package) > 4096):
        raise CommandError("invalid_args", "package must be a path")
    try:
        job = _firmware_service_of(self).start_update(
            args.get("device"),
            confirm=args.get("confirm") is True,
            from_file=Path(package) if package else None,
        )
    except UpdateRefused as refusal:
        raise CommandError(refusal.kind, refusal.message) from None
    return {"started": True, "job": job.to_document()}

@command("ntfy_test", main_thread=False)
def _cmd_ntfy_test(self, args):
    """Settings > Remote's Test button: one fixed line to the saved ntfy
    topic, now, because the person clicked. It needs a usable topic but not
    the on switch or the away condition, and it replies with the outcome in
    plain words (``ntfy_alert.py``). Nothing else ever calls this."""
    service = self.phone_alerts_service()
    outcome = service.send_test(self.settings)
    return {"sent": outcome.sent, "reason": outcome.reason, "message": outcome.message}


def _hooks_command(self, args, *, install: bool):
    from .install import install_note, install_provider_hooks, uninstall_provider_hooks
    from .state_paths import default_state_dir

    providers = [p for p in (args.get("providers") or []) if isinstance(p, str) and p]
    if not providers:
        raise CommandError("invalid_args", "providers[] is required")
    try:
        detected = self._core_detected_agents()
    except Exception:
        detected = {}
    results: dict[str, Any] = {}
    changed = False
    for provider in providers:
        # A provider whose CLI was never found cannot be hooked; the reply
        # carries that per provider, not as a failed command.
        if install and detected.get(provider) is False:
            results[provider] = {
                "ok": False,
                "detected": False,
                "error": "no CLI found on PATH",
            }
            continue
        try:
            result = (
                install_provider_hooks(provider, state_dir=default_state_dir())
                if install
                else uninstall_provider_hooks(provider, state_dir=default_state_dir())
            )
            changed = changed or bool(result.changed)
            results[provider] = {
                "ok": True,
                "detected": detected.get(provider),
                **result.to_dict(),
                # What the person still has to do, when an install changed
                # something and the agent needs a new session to see it.
                "note": install_note(result) if install else "",
            }
        except Exception as exc:
            results[provider] = {
                "ok": False,
                "detected": detected.get(provider),
                "error": str(exc)[:500],
            }
    self.performSelectorOnMainThread_withObject_waitUntilDone_(
        "hooksUpdated:",
        {"ok": True, "changed": changed, "provider": ",".join(providers), "install": install},
        False,
    )
    return {"providers": providers, "results": results}


@command("install_hooks", main_thread=False)
def _cmd_install_hooks(self, args):
    return _hooks_command(self, args, install=True)


@command("uninstall_hooks", main_thread=False)
def _cmd_uninstall_hooks(self, args):
    return _hooks_command(self, args, install=False)


@command("refresh_hooks", main_thread=False)
def _cmd_refresh_hooks(self, args):
    from .install import InstallResult, refresh_managed_hooks
    from .state_paths import default_state_dir

    refreshed = refresh_managed_hooks(state_dir=default_state_dir())
    results: dict[str, Any] = {}
    changed = False
    for provider, result in refreshed.items():
        if isinstance(result, InstallResult):
            changed = changed or result.changed
            results[provider] = {"ok": True, **result.to_dict()}
        else:
            results[provider] = {"ok": False, "error": str(result)[:500]}
    self.performSelectorOnMainThread_withObject_waitUntilDone_(
        "hooksUpdated:",
        {"ok": True, "changed": changed, "provider": ",".join(results), "install": True},
        False,
    )
    return {"providers": sorted(results), "results": results}


@command("set_closed_lid_policy")
def _cmd_set_closed_lid_policy(self, args):
    legacy = self._core_legacy()
    policy = str(args.get("policy") or "")
    if policy not in legacy.CLOSED_LID_AWAKE_CHOICES:
        raise CommandError("invalid_args", f"unknown policy {policy!r}")
    self.set_closed_lid_awake_policy(policy)
    return {"policy": self.settings.closed_lid_awake_policy}


def _quiet_until_focus(self, mode, wanted):
    from . import focus_sync
    from .dnd_policy import ANY_FOCUS

    if not isinstance(wanted, str) or not wanted:
        raise CommandError("invalid_args", "until_focus must be a Focus name or 'any'")
    focus, name = ANY_FOCUS, None
    if wanted != ANY_FOCUS:
        if not self.settings.focus_named_rules_enabled:
            raise CommandError("unsupported", "Focus names are off")
        try:
            modes = focus_sync.configured_focus_modes()
        except focus_sync.FocusSyncUnavailableError as error:
            raise CommandError("unsupported", "Focus names cannot be read") from error
        found = [row for row in modes if row[0] == wanted] or [
            row for row in modes if row[1].casefold() == wanted.casefold()
        ]
        if not found:
            raise CommandError("not_found", "no such Focus")
        focus, name = found[0]
    if not self._finish_dnd_change(
        self.dnd_controller.quiet_until_focus(mode, focus, name),
        success_message=f"Quiet until {name or 'Focus'} ends.",
    ):
        raise CommandError("refused", "Quiet was not applied")
    self._core_publish_state()
    hold = self.dnd_controller.focus_hold
    return {
        "until": hold.until_epoch if hold is not None else None, "mode": mode.value,
        "until_focus": {"id": focus, "name": name, "started": hold is not None and hold.focus_started},
    }


@command("quiet")
def _cmd_quiet(self, args):
    from math import isfinite

    from .dnd_policy import INDEFINITE_DND_OVERRIDE_EPOCH, MAX_DND_OVERRIDE_SECONDS, DndMode, DndOverride

    raw = str(args.get("mode") or "dnd").lower()
    mode = {
        "dnd": DndMode.PAUSE,
        "pause": DndMode.PAUSE,
        "dim": DndMode.DIM,
        "mute": DndMode.MUTE,
        "dark": DndMode.DARK,
        "asks_only": DndMode.ASKS_ONLY,
    }.get(raw)
    if mode is None:
        raise CommandError("invalid_args", f"unknown quiet mode {raw!r}")
    if args.get("until_focus") is not None:
        return _quiet_until_focus(self, mode, args["until_focus"])
    try:
        raw_seconds = args.get("seconds", 1800)
        if isinstance(raw_seconds, bool):
            raise ValueError("boolean duration")
        seconds = float(raw_seconds)
        if not isfinite(seconds):
            raise ValueError("nonfinite duration")
    except (TypeError, ValueError, OverflowError) as error:
        raise CommandError("invalid_args", "seconds must be a finite number") from error
    indefinite = args.get("indefinite", False)
    if type(indefinite) is not bool:
        raise CommandError("invalid_args", "indefinite must be a boolean")
    if indefinite:
        override = DndOverride.for_mode(mode, created_epoch=time.time(), until_epoch=INDEFINITE_DND_OVERRIDE_EPOCH)
        if not self._finish_dnd_change(self.dnd_controller.set_override(override), success_message="Quiet until turned off."):
            raise CommandError("refused", "Quiet was not applied")
        self._core_publish_state()
        return {"until": None, "mode": mode.value, "indefinite": True}
    if seconds <= 0:
        if not self._end_dnd_override():
            raise CommandError("refused", "DND override was not ended")
        self._core_publish_state()
        return {"until": None}
    seconds = min(MAX_DND_OVERRIDE_SECONDS, max(60.0, seconds))
    if not self._set_dnd_for_duration(mode, seconds):
        raise CommandError("refused", "DND override was not applied")
    self._core_publish_state()
    override = self.settings.dnd_settings().override
    until = override.until_epoch if override is not None else None
    return {"until": until if until is not None else time.time() + seconds, "mode": mode.value}


@command("quiet_lease")
def _cmd_quiet_lease(self, args):
    from .dnd_controller import QuietLeaseConflict, QuietLeaseRefused

    lease_id = args.get("lease_id")
    action = args.get("action")
    if not isinstance(lease_id, str) or not lease_id or len(lease_id) > 128 or not lease_id.isascii():
        raise CommandError("invalid_args", "lease_id must be 1 to 128 ASCII characters")
    if action not in ("acquire", "release"):
        raise CommandError("invalid_args", "action must be acquire or release")
    revision = args.get("expected_revision")
    if action == "acquire" and (not isinstance(revision, str) or not revision or len(revision) > 128):
        raise CommandError("invalid_args", "acquire requires expected_revision")
    try:
        if action == "acquire":
            result = self.dnd_controller.acquire_quiet_lease(lease_id, revision)
        else:
            result = self.dnd_controller.release_quiet_lease(lease_id)
    except QuietLeaseConflict as error:
        raise CommandError("conflict", str(error)) from error
    except QuietLeaseRefused as error:
        raise CommandError("refused", str(error)) from error
    self._core_publish_state()
    return result


@command("hold_awake")
def _cmd_hold_awake(self, args):
    """The person's keep-awake lease (jrbar.core_power.hold_awake)."""
    from . import core_power

    return core_power.hold_awake(self, args)


@command("release_awake")
def _cmd_release_awake(self, args):
    from . import core_power

    return core_power.release_awake(self, args)


@command("session_energy", main_thread=False)
def _cmd_session_energy(self, args):
    """Which agent session is keeping the CPU busy (jrbar.session_energy)."""
    from . import core_power

    return core_power.session_energy(self, args)


def _dashboard_policy(controller):
    settings = controller.settings
    return settings.dashboard_feed_privacy, settings.token_history_enabled


def _build_dashboard_feed(controller, policy):
    from datetime import datetime, timedelta

    from . import core_power, dashboard_feed
    from .provider_homes import with_extra_homes
    from .providers import HOOK_PROVIDERS
    from .session_history import ledger_session_starts
    from .session_usage import session_usage_document

    privacy, usage_enabled = policy

    def capture():
        snapshot = getattr(controller, "last_snapshot", None)
        usage = getattr(controller, "provider_usage_state", None)
        return (
            controller._core_documents.get("state", {}), snapshot, usage,
            controller.ensure_activity_ledger().entries, controller.settings,
            getattr(controller, "_t3_read_only_policy", None),
        )

    state, snapshot, usage, entries, settings, t3_policy = controller._core_on_main(capture)
    now = time.time()
    statuses = {
        status.agent_id: status
        for status in (*getattr(snapshot, "statuses", ()), *getattr(snapshot, "stale_statuses", ()))
        if not status.agent_id.startswith("remote:")
    }
    requests = [
        (status.agent_id, status.provider, status.session_id, status.cwd)
        for row in state.get("sessions", ())
        if (status := statuses.get(row["id"])) is not None
    ]
    session_usage = {}
    if usage_enabled and privacy != "counts_only":
        with with_extra_homes(settings):
            session_usage = session_usage_document(requests)["sessions"]
    for row in state.get("sessions", ()):
        if privacy != "counts_only" and row.get("source_integration") == "t3code":
            status = statuses.get(row["id"])
            if status is not None and not session_usage.get(row["id"], {}).get("model"):
                session_usage.setdefault(row["id"], {})["model"] = status.tool_name
    energy_sessions = core_power.energy_sessions(snapshot)
    energy = core_power.measure_session_energy(controller, energy_sessions) if energy_sessions else {}
    start_day = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    start_cutoff = (start_day - timedelta(days=dashboard_feed.START_DAYS - 1)).timestamp()
    current_starts = {
        (status.provider, status.session_id or status.agent_id): status.started_at
        for status in statuses.values()
        if not status.is_subagent and status.started_at is not None
    }
    history = controller._core_dashboard_history.read(
        entries, current_starts, now=now, usage_enabled=usage_enabled,
        load_starts=lambda: ledger_session_starts(
            default_state_dir(), since_epoch=start_cutoff, now=now, provider_ids=HOOK_PROVIDERS,
        ),
        load_usage=lambda: dashboard_feed.read_history_usage(settings, t3_policy),
    )
    return dashboard_feed.build_bundle(
        privacy, state, energy, session_usage, dashboard_feed.usage_projection(usage, state.get("usage"), now=now),
        entries, history,
    )


@command("dashboard_feed", main_thread=False)
def _cmd_dashboard_feed(self, _args):
    server = self._core
    if server is None:
        from .dashboard_feed import empty_bundle

        return empty_bundle()
    return self._core_dashboard_cache.read(
        lambda: _dashboard_policy(self), server.queue_background_scan,
        lambda policy: _build_dashboard_feed(self, policy),
    )


@command("presence")
def _cmd_presence(self, args):
    """The app's report of what it senses: a live microphone, camera or
    screen share, a locked screen, its own Focus reading, a meeting's end
    (jrbar.presence)."""
    from . import core_power

    return core_power.set_presence(self, args)


@command("environment")
def _cmd_environment(self, args):
    from .core_environment import report

    return report(self, args)


# --- light controls that lived only in the legacy window (jrbar.core_lights) ---


@command("list_cues")
def _cmd_list_cues(self, args):
    from . import core_lights

    return core_lights.list_cues(self, args)


@command("set_cue")
def _cmd_set_cue(self, args):
    from . import core_lights

    return core_lights.set_cue(self, args)


@command("burn_init", main_thread=False)
def _cmd_burn_init(self, args):
    from . import core_lights

    return core_lights.burn_init(self, args)


@command("calibration_profile")
def _cmd_calibration_profile(self, args):
    from . import core_lights

    return core_lights.calibration_profile(self, args)


@command("list_focuses", main_thread=False)
def _cmd_list_focuses(self, args):
    from . import core_lights

    return core_lights.list_focuses(self, args)


@command("auto_dim_learning", main_thread=False)
def _cmd_auto_dim_learning(self, args):
    from . import core_lights

    return core_lights.auto_dim_learning(self, args)


@command("check_palette", main_thread=False)
def _cmd_check_palette(self, args):
    from . import core_lights

    return core_lights.check_palette(self, args)


@command("preview_fleet", main_thread=False)
def _cmd_preview_fleet(self, args):
    from . import core_lights

    return core_lights.preview_fleet(self, args)


@command("what_plays", main_thread=False)
def _cmd_what_plays(self, args):
    from . import core_lights

    return core_lights.what_plays(self, args)


@command("list_light_log")
def _cmd_list_light_log(self, args):
    from . import core_lights

    return core_lights.list_light_log(self, args)


@command("resolve_effect", main_thread=False)
def _cmd_resolve_effect(self, args):
    from . import core_lights

    return core_lights.resolve_effect(self, args)


# --- the linked Pro + Dot, and the SidePulse's eject guard ---------------------


@command("linked_sync_check")
def _cmd_linked_sync_check(self, args):
    """A minute of aligned white flashes on both devices (jrbar.linked_check)."""
    from . import linked_check

    return linked_check.start_check(self, args)


@command("eject_guard", main_thread=False)
def _cmd_eject_guard(self, args):
    """The eject guard's real launchd state (jrbar.eject_guard_commands)."""
    from . import eject_guard_commands

    return eject_guard_commands.status(self, args)


@command("protect_sidepulse", main_thread=False)
def _cmd_protect_sidepulse(self, args):
    """Reinstall the eject guard for the mounted SidePulse. Explicit only."""
    from . import eject_guard_commands

    return eject_guard_commands.protect(self, args)


@command("release_sidepulse", main_thread=False)
def _cmd_release_sidepulse(self, args):
    """Put the eject guard back to protecting nothing. Explicit only."""
    from . import eject_guard_commands

    return eject_guard_commands.release(self, args)


def _history_rows_named(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Name each History row the way the panel names its session now.

    A row keeps the label written when it was recorded, often the
    collector's project/prompt guess or a bare id; the last published
    roster carries the provider's own title. The names are read from that
    document only: this command runs off the main thread, where
    ``_core_extras_for`` must never be called. A session the roster no
    longer lists keeps its stored label."""
    with self._core_lock:
        state = self._core_documents.get("state") or {}
    names: dict[str, str] = {}
    for session in state.get("sessions") or ():
        if not isinstance(session, dict):
            continue
        session_id, label = session.get("id"), session.get("label")
        if isinstance(session_id, str) and isinstance(label, str) and label.strip():
            names[session_id] = label.strip()
    named: list[dict[str, Any]] = []
    for row in rows:
        label = names.get(row.get("session")) if isinstance(row.get("session"), str) else None
        if label is None and row.get("session"):
            from .core_projection import human_session_title, session_label
            title = row.get("detail") if human_session_title(row.get("label"), row.get("provider") or "") is None else None
            label = session_label(provider=row.get("provider") or "", session_id=row["session"],
                                  agent_id=row["session"], display_name=row.get("label"),
                                  cwd=row.get("cwd"), extras=None, title=title)
        if label is None or label == row.get("label"):
            named.append(row)
            continue
        renamed = {**row, "label": label}
        # The recorded detail was the label without the provider's title;
        # once the title is the label, repeating it under itself says nothing.
        if renamed.get("detail") == label:
            renamed["detail"] = None
        named.append(renamed)
    return named


@command("list_history", main_thread=False)
def _cmd_list_history(self, args):
    since = args.get("since")
    floor = float(since) if isinstance(since, (int, float)) else None
    try:
        limit = int(args.get("limit") or 500)
    except (TypeError, ValueError):
        limit = 500
    # The ledger lives on the main thread (lazy restore mutates controller
    # state), so it is fetched there; the frozen object then reads off-main.
    on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())
    ledger = on_main(lambda: self.ensure_activity_ledger())
    from .provider_event_identity import controller_event_identity
    visual, privacy = controller_event_identity(self)
    rows = _history_rows_named(
        self, history_rows(ledger, since=floor,
                           limit=limit, instance_visual=visual, privacy_mode=privacy)
    )
    # The power log's rows ("let go: Mac too hot", "put the Mac to sleep")
    # sit beside the sessions' in the one History list.
    from . import core_power

    rows = core_power.merge_history(
        self,
        rows,
        since=floor,
        limit=limit,
        last_seen=float(ledger.last_seen_epoch or 0.0),
    )
    gap = getattr(self, "_core_gap", None)
    if gap is not None:
        from .keep_awake import merge_history_rows

        rows = merge_history_rows(rows, gap.history_rows(
            since=floor,
            last_seen=float(ledger.last_seen_epoch or 0.0),
        ), limit=limit)
    return {"rows": rows, "total": len(ledger.entries), "last_seen": ledger.last_seen_epoch}


@command("list_commands")
def _cmd_list_commands(self, args):
    """The durable command journal: what was asked, and how it settled.

    ``commands`` are the recent records (newest first, bounded); the
    ``outcome_unknown`` ids are the ones a restart must not pretend
    finished — an ``accepted`` record with no settlement is evidence of
    a command whose effect was never confirmed.
    """
    journal = _command_journal(self)
    report = journal.reconcile()
    records = sorted(
        (r for r in journal._records.values() if r.status != "accepted"),
        key=lambda r: r.settled_at or 0, reverse=True,
    )[:50]
    return {
        "outcome_unknown": report["outcome_unknown"],
        "counts": {
            "completed": report["completed"],
            "failed": report["failed"],
            "pending": len(report["outcome_unknown"]),
        },
        "commands": [r.to_payload() for r in records],
    }


@command("list_roster")
def _cmd_list_roster(self, args):
    """Every session the collector retains, panel visibility aside.

    ``state.sessions`` is a view; this is the record set under it —
    workers, the quiet-stale, the acknowledged, the aged-out — each row
    the same ``session_document`` shape the panel reads, plus the
    separated axes and the visibility verdict the panel would give.
    """
    from .agent_roster import ROSTER_SCOPES

    scope = str(args.get("scope") or "all")
    if scope not in ROSTER_SCOPES:
        raise CommandError(
            "invalid_value", f"scope must be one of {', '.join(ROSTER_SCOPES)}"
        )
    provider = args.get("provider")
    parent = args.get("parent")
    since = args.get("since")
    try:
        limit = int(args.get("limit") or 0) or None
    except (TypeError, ValueError):
        limit = None
    document = _roster_document(
        self,
        scope=scope,
        provider=str(provider) if provider else None,
        parent=str(parent) if parent else None,
        since=float(since) if isinstance(since, (int, float)) else None,
        limit=limit if limit is not None else 500,
    )
    document["generation"] = self._core_state_generation
    return document


def _quiet_worker_ids(controller, statuses) -> frozenset[str] | None:
    """The sub-agents waiting on a request that worker asks keep quiet, for
    the parent rows' ``workers_waiting``. ``None`` when the controller cannot
    say, so a row carries no count rather than a false zero."""
    settings = getattr(controller, "settings", None)
    if settings is None:
        return None
    live_keys = getattr(controller, "_live_actionable_request_keys", None)
    try:
        quiet = quiet_waiting_worker_ids(
            statuses,
            settings,
            live_request_keys=live_keys() if callable(live_keys) else None,
            resolution=getattr(getattr(controller, "last_snapshot", None), "agent_group_resolution", None),
        )
    except Exception as exc:
        # Not fatal (the rows carry no count), but never silent: one line the
        # first time, and again only after it recovered and failed anew.
        log = getattr(controller, "_core_log", None)
        if callable(log) and not getattr(controller, "_core_quiet_ids_failing", False):
            log(f"core: workers_waiting unavailable: {exc.__class__.__name__}")
        try:
            controller._core_quiet_ids_failing = True
        except Exception:
            pass
        return None
    if getattr(controller, "_core_quiet_ids_failing", False):
        controller._core_quiet_ids_failing = False
    return quiet


def _roster_document(
    self,
    *,
    scope: str,
    provider: str | None,
    parent: str | None,
    since: float | None,
    limit: int,
):
    """The projection both ``list_roster`` and ``audit_export`` share."""
    from .agent_roster import build_roster_document, roster_rows
    from .completion_visibility import acknowledged_epoch_by_session
    from .core_projection import project_session_rows

    snapshot = getattr(self, "last_snapshot", None)
    statuses = (
        [*snapshot.statuses, *getattr(snapshot, "stale_statuses", ())]
        if snapshot is not None
        else []
    )
    ask_statuses = self._core_ask_statuses()
    extras: dict[str, SessionExtras] = {}
    extras_cache = getattr(self, "_core_extras", None)
    if statuses and isinstance(extras_cache, dict):
        now_mono = time.monotonic()
        ordered = [status.agent_id for status in statuses if not status.stale]
        ordered += [status.agent_id for status in statuses if status.stale]
        planned = set(
            plan_extra_lookups(
                ordered,
                extras_cache,
                now=now_mono,
                ttl=EXTRAS_TTL_SECONDS,
                budget=MAX_EXTRA_LOOKUPS_PER_BUILD,
            )
        )
        for status in statuses:
            cached = extras_cache.get(status.agent_id)
            if status.agent_id in planned:
                extras[status.agent_id] = self._core_extras_for(status)
            elif cached is not None:
                extras[status.agent_id] = cached[1]
    projected, ask_ids = project_session_rows(
        snapshot,
        ask_statuses=ask_statuses,
        operator_state=getattr(self, "current_operator_state", None),
        extras_by_id=extras,
        snoozed_until_by_id=self._core_snoozed_untils(statuses),
        answer_contracts=getattr(self, "_answer_contracts_by_source", None),
        has_answer_handler=getattr(
            getattr(self, "answer_handler_registry", None), "has_handler", None
        ),
        acknowledged_keys=self._core_acknowledged_keys(),
        quiet_worker_ids=_quiet_worker_ids(self, statuses),
        now=time.time(),
        ask_stale_after_seconds=stale_after_seconds_for(getattr(self, "settings", None)),
    )
    rows = roster_rows(
        projected,
        ask_ids=ask_ids,
        acknowledged_at_by_id=acknowledged_epoch_by_session(self._core_acknowledged_keys()),
        now=time.time(),
    )
    return build_roster_document(
        rows,
        now=time.time(),
        scope=scope,
        provider=provider,
        parent=parent,
        since=since,
        limit=limit,
    )


@command("audit_export")
def _cmd_audit_export(self, args):
    """The redacted audit bundle: roster + activity + the named gaps.

    ``scope``/``provider``/``since`` narrow the session rows the same way
    ``list_roster`` does; ``format`` selects ``json`` (the document) or
    ``markdown`` (the rendered report). The export is the projections the
    surfaces already show — the audit cannot claim more than the app
    knows (spec S7.4/T36).
    """
    from .agent_roster import ROSTER_MAX_LIMIT, ROSTER_SCOPES
    from .audit_export import _redact_text, audit_export_document, audit_export_markdown
    from .core_projection import history_rows
    from .core_usage_history import SCANNED_PROVIDERS

    scope = str(args.get("scope") or "all")
    if scope not in ROSTER_SCOPES:
        raise CommandError("invalid_value", f"unknown roster scope: {scope}")
    since = args.get("since")
    since = float(since) if isinstance(since, (int, float)) else None
    roster = _roster_document(
        self,
        scope=scope,
        provider=str(args["provider"]) if args.get("provider") else None,
        parent=str(args["parent"]) if args.get("parent") else None,
        since=since,
        limit=ROSTER_MAX_LIMIT,
    )
    ledger = self.ensure_activity_ledger()
    from .provider_event_identity import controller_event_identity
    visual, privacy = controller_event_identity(self)
    rows = history_rows(ledger, since=since, limit=2000, instance_visual=visual, privacy_mode=privacy)

    gaps: list[str] = []
    # ``ids`` narrows the bundle to the rows a surface is showing (the
    # Overview's preset, project, search and selection are app-side cuts
    # the roster scopes cannot express); ``view`` names that cut so the
    # export says what it is a slice of.
    view_ids = args.get("ids")
    if isinstance(view_ids, list):
        wanted = {value for value in view_ids if isinstance(value, str)}
        retained = len(roster.get("sessions") or [])
        roster = {
            **roster,
            "sessions": [row for row in roster.get("sessions") or [] if row.get("id") in wanted],
        }
        rows = [row for row in rows if row.get("session") in wanted]
        home_dir = str(Path.home())
        raw_view = str(args.get("view") or "the current view")
        view = str(_redact_text(raw_view, home=home_dir))[:200]
        gaps.append(
            f"Exported the {len(roster['sessions'])} sessions in {view}; "
            f"the roster retains {retained}."
        )
    if getattr(self, "last_snapshot", None) is None:
        gaps.append("No collector snapshot yet — session coverage is empty, not quiet.")
    retained = int((getattr(ledger, "entries", ()) and len(ledger.entries)) or 0)
    if retained > len(rows):
        gaps.append(
            f"Activity ledger retains {retained} entries; this export carries {len(rows)}."
        )
    pricing = None
    try:
        # Zero budget: the export carries whatever the scan cache already
        # holds and names it pending otherwise — it never blocks a save
        # on a cold transcript scan.
        service = _usage_history_service(self)
        per_provider: dict[str, Any] = {}
        for provider in SCANNED_PROVIDERS:
            doc = service.document(provider, "30d", budget=0)
            per_provider[provider] = {
                key: doc.get(key)
                for key in ("records", "estimated_records", "unpriced_records",
                            "unpriced_models", "pending", "stale")
                if key in doc
            }
        pricing = {"range": "30d", "providers": per_provider}
        if any(row.get("pending") for row in per_provider.values()):
            gaps.append("A usage scan is in progress — pricing coverage is partial.")
    except Exception:
        gaps.append("Usage history unavailable — pricing coverage could not be read.")

    document = audit_export_document(
        roster=roster,
        history_rows=rows,
        pricing=pricing,
        gaps=gaps,
        scope=scope,
        since=since,
        generated_at=time.time(),
        core_version=CORE_VERSION,
        home=str(Path.home()),
    )
    fmt = str(args.get("format") or "json")
    if fmt == "markdown":
        payload: dict[str, Any] = {"format": "markdown", "document": document,
                                   "text": audit_export_markdown(document)}
    else:
        payload = {"format": "json", "document": document}

    # ``path`` writes the bundle the same way ``export_effect_pack`` does:
    # a user-picked destination, scratch-write, identity-checked publish.
    raw_path = args.get("path")
    if isinstance(raw_path, str) and raw_path.strip():
        from .private_export import write_private_export

        path = Path(raw_path).expanduser()
        encoded = (
            payload["text"].encode("utf-8")
            if fmt == "markdown"
            else (json.dumps(document, indent=1, sort_keys=True) + "\n").encode("utf-8")
        )
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            written = write_private_export(path, encoded, max_bytes=8 * 1024 * 1024)
        except (OSError, ValueError) as error:
            raise CommandError(
                "export_failed", f"could not write {path}: {error.__class__.__name__}"
            ) from error
        payload["written"] = {"path": str(written), "bytes": len(encoded)}
    return payload


@command("session_timeline", main_thread=False)
def _cmd_session_timeline(self, args):
    """A session's transcript as bounded, paginated timeline items.

    Off the main run loop: transcript discovery and parsing are file I/O
    that used to stall every timer and refresh behind a page turn. The
    snapshot/ledger reads below are immutable swaps; the transcript side
    is cached in session_timeline.py.

    ``id`` is a roster row id — the status's provider/session_id/cwd
    resolve the transcript. An ended session whose status has aged out
    is still inspectable via ``session`` + ``provider`` (+ optional
    ``cwd``). ``before`` is the seq cursor for older pages. Items carry
    occurrence time only; per-row ingestion time was never recorded
    (spec S7.2 — the distinction is surfaced, not fabricated).
    """
    from .provider_homes import with_extra_homes
    from .session_timeline import TIMELINE_DEFAULT_LIMIT, session_timeline

    agent_id = args.get("id")
    provider = args.get("provider")
    session_id = args.get("session")
    cwd = args.get("cwd")
    if isinstance(agent_id, str) and agent_id:
        status = next(
            (
                status
                for status in [
                    *getattr(getattr(self, "last_snapshot", None), "statuses", ()),
                    *getattr(
                        getattr(self, "last_snapshot", None), "stale_statuses", ()
                    ),
                ]
                if getattr(status, "agent_id", None) == agent_id
            ),
            None,
        )
        if status is None:
            # A row that aged out between roster load and click still
            # resolves when the caller carried its provider/session/cwd —
            # only a bare unknown id is a real not_found.
            if not (isinstance(provider, str) and provider and session_id):
                raise CommandError("not_found", f"unknown session id: {agent_id}")
        else:
            provider = provider or getattr(status, "provider", None)
            session_id = session_id or getattr(status, "session_id", None)
            cwd = cwd or getattr(status, "cwd", None)
    if not isinstance(provider, str) or not provider:
        raise CommandError("invalid_value", "provider is required")
    try:
        limit = int(args.get("limit") or 0)
    except (TypeError, ValueError):
        limit = 0
    before = args.get("before")
    with with_extra_homes(getattr(self, "settings", None)):
        document = session_timeline(
            provider,
            str(session_id) if session_id else None,
            cwd=str(cwd) if cwd else None,
            limit=limit or TIMELINE_DEFAULT_LIMIT,
            before=int(before) if isinstance(before, (int, float)) else None,
        )
    if isinstance(agent_id, str) and agent_id:
        document["session"] = agent_id
    return document


@command("compare_sessions", main_thread=False)
def _cmd_compare_sessions(self, args):
    """Two runs side by side on retained facts only (S7.4).

    Each side carries the projected roster row's axes, the transcript
    aggregate (messages, tools, failures/retries, span), and the
    ledger's interruption counts for that agent id. ``warnings`` always
    names ``not_a_controlled_benchmark``; ``gaps`` names what is not
    tracked (artifacts, model). Refuses ``not_found`` for an unknown id.

    Runs on the socket thread like ``session_timeline``: the roster and
    ledger are mutable controller state, so they hop to main for one
    snapshot; the transcript walk and parse (``compare_runs``) stay off.
    """
    from .agent_roster import ROSTER_MAX_LIMIT
    from .provider_homes import with_extra_homes
    from .run_compare import compare_runs

    id_a, id_b = args.get("a"), args.get("b")
    if not (isinstance(id_a, str) and id_a and isinstance(id_b, str) and id_b):
        raise CommandError("invalid_value", "a and b session ids are required")
    if id_a == id_b:
        raise CommandError("invalid_value", "choose two different sessions")

    snapshot = getattr(self, "last_snapshot", None)
    statuses = [
        *getattr(snapshot, "statuses", ()),
        *getattr(snapshot, "stale_statuses", ()),
    ]
    by_id = {getattr(s, "agent_id", None): s for s in statuses}
    status_a, status_b = by_id.get(id_a), by_id.get(id_b)
    if status_a is None:
        raise CommandError("not_found", f"unknown session id: {id_a}")
    if status_b is None:
        raise CommandError("not_found", f"unknown session id: {id_b}")

    def _gather():
        roster = _roster_document(
            self, scope="all", provider=None, parent=None,
            since=None, limit=ROSTER_MAX_LIMIT,
        )
        rows = {row.get("id"): row for row in roster.get("sessions", ())}
        ledger = self.ensure_activity_ledger()
        return rows.get(id_a), rows.get(id_b), getattr(ledger, "entries", ())

    on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())
    row_a, row_b, ledger_entries = on_main(_gather)
    with with_extra_homes(getattr(self, "settings", None)):
        return compare_runs(
            row_a=row_a, row_b=row_b,
            status_a=status_a, status_b=status_b,
            ledger_entries=ledger_entries,
            id_a=id_a, id_b=id_b,
        )


@command("session_usage", main_thread=False)
def _cmd_session_usage(self, args):
    """Per-session model, tokens, cost and context (the panel's rows).

    ``ids`` are roster row ids; each resolves its status's provider,
    ``session_id`` and cwd the way ``session_timeline`` does, then the
    session's own transcript is read incrementally (session_usage.py).
    Off the main run loop for the same reason as the timeline: it is file
    I/O. A remote row, an unknown id, a provider without a transcript
    reader, and a transcript that is not on disk each come back as a named
    gap rather than a zero. ``since`` (epoch) adds ``tokens_since`` per
    session -- the Usage Center's "who is burning this window". Every
    session also carries ``window_tokens``, counted from when its
    provider's primary usage window opened (the Agent Overview's share).
    """
    from .provider_homes import with_extra_homes
    from .session_usage import SESSION_USAGE_MAX_IDS, session_usage_document, window_openings
    raw_ids = args.get("ids")
    if isinstance(raw_ids, str):
        raw_ids = [raw_ids]
    if not isinstance(raw_ids, list) or not raw_ids:
        raise CommandError("invalid_value", "ids must be a nonempty list of session ids")
    ids = [value for value in raw_ids if isinstance(value, str) and value][:SESSION_USAGE_MAX_IDS]
    if not ids:
        raise CommandError("invalid_value", "ids must be a nonempty list of session ids")
    since = args.get("since")
    since = float(since) if isinstance(since, (int, float)) and not isinstance(since, bool) else None
    snapshot = getattr(self, "last_snapshot", None)
    statuses = {
        getattr(status, "agent_id", None): status
        for status in [
            *getattr(snapshot, "statuses", ()),
            *getattr(snapshot, "stale_statuses", ()),
        ]
    }
    requests: list[tuple[str, str | None, str | None, str | None]] = []
    remote: dict[str, str] = {}
    for agent_id in ids:
        if agent_id.startswith("remote:"):
            # The transcript lives on the peer; nothing local can read it.
            remote[agent_id] = "remote"
            continue
        status = statuses.get(agent_id)
        if status is None:
            requests.append((agent_id, None, None, None))
            continue
        session_id = getattr(status, "session_id", None)
        cwd = getattr(status, "cwd", None)
        requests.append((
            agent_id,
            getattr(status, "provider", None),
            str(session_id) if session_id else None,
            str(cwd) if cwd else None,
        ))
    try:
        openings = window_openings(getattr(self, "provider_usage_state", None))
    except Exception:
        openings = {}
    with with_extra_homes(getattr(self, "settings", None)):
        document = session_usage_document(requests, since=since, window_opened=openings)
    document["gaps"].update(remote)
    return document


def _outcomes(self):
    """The daemon's one ``OutcomeRuntime`` (outcome_runtime.py)."""
    runtime = getattr(self, "_core_outcomes", None)
    if runtime is None:
        from .outcome_runtime import OUTCOMES_FILE_NAME, OutcomeRuntime

        runtime = OutcomeRuntime(default_state_dir() / OUTCOMES_FILE_NAME, log=self._core_log)
        self._core_outcomes = runtime
    return runtime


def _outcome_names(self) -> dict[str, Any]:
    """Where an outcome's session may be named now: the last published
    ``state`` and the History list. Neither command runs on the main thread,
    so the monitor itself is not asked."""
    from .outcome_runtime import local_mains

    with self._core_lock:
        roster = (self._core_documents.get("state") or {}).get("sessions") or ()
    on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())
    ledger = on_main(lambda: self.ensure_activity_ledger())
    return {
        "roster": local_mains(roster, getattr(self, "last_snapshot", None)),
        "history": _history_rows_named(self, history_rows(ledger)),
    }


@command("outcomes_report", main_thread=False)
def _cmd_outcomes_report(self, args):
    """Totals by project for any connection, without a title."""
    from .provider_homes import with_extra_homes

    with with_extra_homes(getattr(self, "settings", None)):
        return _outcomes(self).report(args, **_outcome_names(self))


@command("outcomes_review", main_thread=False)
def _cmd_outcomes_review(self, args):
    """The sessions to review, with titles, projects and commit evidence."""
    from .provider_homes import with_extra_homes

    with with_extra_homes(getattr(self, "settings", None)):
        return _outcomes(self).review(args, **_outcome_names(self))


@command("outcomes_configure", main_thread=False)
def _cmd_outcomes_configure(self, args):
    return _outcomes(self).configure(args)


@command("outcomes_decide", main_thread=False)
def _cmd_outcomes_decide(self, args):
    return _outcomes(self).decide(args)


@command("replay_events")
def _cmd_replay_events(self, args):
    """The resumable event stream's suffix after a cursor.

    ``hello.cursor`` anchors a fresh client; each event frame carries its
    own ``cursor``. A foreign stream or evicted cursor is answered
    ``resync_required`` with the reason and the live tail — the caller
    resubscribes rather than trusting an empty page."""
    server = getattr(self, "_core", None)
    replay = getattr(server, "replay_events", None)
    if not callable(replay):
        raise CommandError("unsupported", "this core cannot replay events")
    after = args.get("after")
    try:
        limit = int(args.get("limit") or 500)
    except (TypeError, ValueError):
        limit = 500
    document = replay(
        after=str(after) if after else None,
        limit=limit,
    )
    document["generation"] = self._core_state_generation
    return document


@command("mark_history_seen")
def _cmd_mark_history_seen(self, args):
    """The user just looked at History: advance the ledger's ``last_seen``.

    ``unseen`` rows and the "while you were away" banner measure from the
    last look, not from a restart. It waits on the slow lane behind the History read sent
    before it, so the look is stamped when the command arrived: a scan
    ahead of it must not mark what came in meanwhile as seen.
    """
    received = args.get(SLOW_LANE_RECEIVED_AT)
    # NaN and infinity fail the range check; a stamp from the future is
    # never trusted over the clock.
    at = float(received) if type(received) in (int, float) and 0 < received <= time.time() else None
    self.mark_activity_seen_now(at)
    return {"last_seen": self.ensure_activity_ledger().last_seen_epoch}


@command("confetti")
def _cmd_confetti(self, args):
    """A burst asked for from outside JR-Bar (``jrbar confetti``, a hook, CI).

    Journals one ``confetti`` event in the named session's provider colours
    (confetti_requests.py); the app's Confetti toy decides whether it fires.
    A repeat inside the coalescing window is answered, never journaled.
    """
    from .confetti_requests import CONFETTI_EVENT_KIND, ConfettiGate, resolve_confetti_request

    snapshot = getattr(self, "last_snapshot", None)
    statuses = (*snapshot.statuses, *getattr(snapshot, "stale_statuses", ())) if snapshot else ()
    try:
        request = resolve_confetti_request(args, statuses)
    except ValueError as error:
        raise CommandError("invalid_args", str(error)) from None
    result = {"session": request.session, "provider": request.provider, "unmatched": request.unmatched}
    server = getattr(self, "_core", None)
    if server is None:
        raise CommandError("unavailable", "the event stream is not running")
    gate = getattr(self, "_core_confetti_gate", None)
    if gate is None:
        gate = self._core_confetti_gate = ConfettiGate()
    if not gate.admit(time.monotonic()):
        return {**result, "sent": False, "coalesced": True}
    body = server.publish_event({"kind": CONFETTI_EVENT_KIND, **request.event_fields()})
    return {**result, "sent": True, "coalesced": False, "event": body.get("id"), "cursor": body.get("cursor")}


@command("serve_token", main_thread=False)
def _cmd_serve_token(self, args):
    """The loopback status endpoint's bearer token, for the reveal row.

    The token travels on the local Unix socket only -- never inside the
    HTTP document it guards. ``None`` when the daemon was not launched
    with one; the app's copy action reports that honestly.
    """
    token = getattr(self, "_core_serve_access_token", None)
    return {
        "token": token,
        "enabled": bool(getattr(self.settings, "serve_enabled", False)),
        "running": getattr(self, "_core_serve_server", None) is not None,
    }


def _seal_of(self):
    """The settings seal, or the refusal that says there is none."""
    from .settings_seal import SealState

    seal = getattr(self, "_core_seal", None)
    if seal is None or seal.state is SealState.UNAVAILABLE:
        raise CommandError(
            "seal_unavailable",
            "protected settings cannot be sealed: JR-Bar has no seal key (the Keychain was not available)",
        )
    return seal


def _sync_companion_ledger(self) -> None:
    """Put the consent files' seals (companion_seal.py) into the settings, which
    seal them. Run loop only."""
    companions = getattr(self, "_core_companions", None)
    if companions is None:
        return
    ledger = companions.ledger()
    if ledger != getattr(self.settings, "companion_seals", ledger):
        self.settings = replace(self.settings, companion_seals=ledger)
        self._core_settings_dirty = True
        self._core_save_settings_soon()
    # Not settled here: the seals stay pending until a save of the settings
    # lands (``_core_flush_settings``). A save that loses to an outside edit
    # brings the older ledger back from disk, and the next sync puts the
    # pending seals in again instead of judging the files by the old ones.


def _seal_current_settings(self, seal) -> None:
    """Seal what the daemon holds now and write it; nothing is sealed if the
    write fails."""
    before = seal.begin_adopt(self.settings.to_dict())
    try:
        written = False
        for attempt in range(2):
            self._core_settings_dirty = True
            written = self._core_flush_settings()
            if written:
                break
            if attempt == 0 and self._core_settings_conflict is not None:
                # The file changed since it was read: take it, put the pending
                # consent seals back into it, then write again.
                self._core_adopt_settings_from_disk()
                _sync_companion_ledger(self)
                seal.begin_adopt(self.settings.to_dict())
        if not written:
            raise CommandError("refused", "could not write the sealed settings; nothing was sealed")
    except BaseException:
        seal.restore(before)
        raise
    self._core_publish_settings()


@command("adopt_seal")
def _cmd_adopt_seal(self, args):
    """Seal the settings the daemon holds now as the baseline (docs/CORE-PROTOCOL.md,
    "Protected settings"). The app sends it after it authenticates when the
    daemon says ``not_sealed``, and from Settings > General > Advanced > Reset protection."""
    seal = _seal_of(self)
    first = seal.state.value != "sealed"
    companions = getattr(self, "_core_companions", None)
    if companions is not None:
        # adopt_all runs each file through the check first: a grant written
        # since the last once-a-second look is held back, not sealed.
        companions.adopt_all()
        _sync_companion_ledger(self)
    _seal_current_settings(self, seal)
    legacy = self._core_legacy()
    legacy.log_status_bar(
        "core: protected settings sealed" if first else "core: protected settings sealed again (reset)"
    )
    return {"state": seal.state.value}


@command("keep_protected_change")
def _cmd_keep_protected_change(self, args):
    """Apply the protected values a foreign edit of settings.json tried to set
    and the daemon ignored, and seal them: a person said yes in the app."""
    seal = _seal_of(self)
    candidate = seal.candidate()
    if not candidate:
        raise CommandError("nothing_to_keep", "there is no ignored change to keep")
    expected = args.get("keys") if isinstance(args, dict) else None
    if expected is not None:
        # The button the person clicked named what it keeps. Anything else
        # held back (another protected setting, a later change) is not kept
        # by a click that did not show it.
        if not isinstance(expected, list) or not all(isinstance(key, str) for key in expected):
            raise CommandError("invalid_value", "keys must be a list of names")
        if set(expected) != set(candidate):
            raise CommandError(
                "changed",
                "more than this change is waiting; review every ignored change in the banner at the top of Settings",
            )
    companions = getattr(self, "_core_companions", None)
    labels = companions.labels if companions is not None else {}
    kept_files = [name for name in candidate if name in labels]
    for label in kept_files:
        # A consent file's ignored change: take it and seal it.
        companions.keep(label)
        del candidate[label]
    if companions is not None:
        _sync_companion_ledger(self)
    document = self.settings.to_dict()
    document.update(json.loads(json.dumps(candidate)))
    try:
        accepted = settings_from_document(document)
    except Exception as error:
        raise CommandError("invalid_value", f"the ignored settings did not validate: {error}") from error
    kept = sorted(candidate)
    previous = self.settings
    self.settings = accepted
    try:
        _seal_current_settings(self, seal)
    except BaseException:
        self.settings = previous
        raise
    self._core_after_settings_change(kept)
    self._core_legacy().log_status_bar("core: a protected setting changed outside JR-Bar was kept by the person")
    return {"state": seal.state.value, "kept": sorted([*kept, *kept_files])}


@command("doctor", main_thread=False)
def _cmd_doctor(self, args):
    # Diagnostics shell out (codesign, probes) and scan pending-hook
    # state -- none of it belongs on the run loop that drives the daemon.
    return self._core_doctor_document()


@command("new_session", main_thread=False)
def _cmd_new_session(self, args):
    """Start an agent in a directory, in the owner's own terminal -- a new
    Ghostty tab there, or a new Terminal.app / iTerm2 window. Explicit only:
    the Overview's "New session here"; nothing calls it on its own, and the
    agent's first prompt is still the owner's to type (answer_surfaces.py)."""
    from .answer_surfaces import start_session_in_terminal

    return start_session_in_terminal(
        args.get("provider"), args.get("cwd"), terminal=args.get("terminal")
    )


@command("resume_session", main_thread=False)
def _cmd_resume_session(self, args):
    """History's Resume, by agent id: a session the list still shows opens
    exactly as ``open_session`` would (raised while it runs, resumed once it
    has ended); one the list no longer shows is found in the process
    registry and resumed in the terminal it ran in, or raised when it turns
    out to be running still (answer_surfaces.py). Explicit only."""
    from .answer_surfaces import resume_ended_session

    session = args.get("session")
    on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())

    def listed():
        try:
            return _find_open_status(self, session)
        except CommandError:
            return None

    if on_main(listed) is not None:
        # open_session hops only its main-thread pieces; its raise stays here.
        return _cmd_open_session(self, {"session": session})
    return resume_ended_session(session, terminal=args.get("terminal"))


@command("session_in_front", main_thread=False)
def _cmd_session_in_front(self, args):
    """Whether the owner is looking at that session's own tab, pane or
    Ghostty terminal right now, for "Quiet while you watch": ``in_front``
    true on proof, false when something else is in front, null when it
    cannot be told. Never raises, types or asks for a permission
    (answer_surfaces.py)."""
    from .answer_surfaces import session_in_front

    status = _find_status(self, args.get("session"))
    on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())
    return session_in_front(self, status, on_main=on_main)


@command("hooks_doctor", main_thread=False)
def _cmd_hooks_doctor(self, args):
    """``jrbar hooks doctor`` as data, for Settings > Agents & Usage: per provider,
    whether its hooks are installed and in which shape, whether the decide
    lane is, when its last event arrived and how many are queued. Content
    free: paths, shapes, counts and times, never a payload. Repair is
    ``install_hooks``."""
    from .hook_doctor import hook_doctor_report

    report = hook_doctor_report()
    _provider_updates_of(self).refresh_capabilities()
    return report


@command("t3code_integration")
def _cmd_t3code_integration(self, args):
    """Automatic integration status, with the legacy setting for older clients."""
    from .t3code_toggle import T3CodeToggleRefused, t3code_integration, t3code_observation

    enabled = args.get("enabled")
    if enabled is not None and type(enabled) is not bool:
        raise CommandError("invalid_args", "enabled is true or false")
    try:
        document, settings = t3code_integration(enabled)
    except T3CodeToggleRefused as error:
        raise CommandError("refused", f"integrations.json was not changed: {error}") from error
    if enabled is not None:
        try:
            from .t3_compat import update_t3_snapshot_runtime

            update_t3_snapshot_runtime(self, settings)
        except Exception as exc:
            self._core_log(f"core: t3 reconcile failed: {exc.__class__.__name__}")
    document["observation"] = (
        t3code_observation(getattr(self, "_t3_snapshot_service", None))
    )
    return document


@command("quit")
def _cmd_quit(self, args):
    self.performSelector_withObject_afterDelay_("coreQuit:", None, 0.15)
    return {"bye": True}


@command("ping")
def _cmd_ping(self, args):
    return {"pong": True, "now": time.time()}


# --- the Creator Micro 2 deck (app/README.md, "The Creator Micro 2 deck") ----


def deck_probe() -> list[dict[str, Any]]:
    """One read-only HID enumeration: the pads this Mac can see right now
    (``serial_number``, ``bus_type``, ``product_id``). Tests replace it."""
    from .creator_micro_hidapi import HidApiTransport

    rows = []
    for row in HidApiTransport().enumerate():
        rows.append(
            {
                "serial_number": row.get("serial_number"),
                "bus_type": row.get("bus_type"),
                "product_id": row.get("product_id"),
            }
        )
    return rows


def _deck_index(args: dict[str, Any], *, limit: int = core_deck.CONTROL_COUNT) -> int:
    value = args.get("index")
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < limit:
        raise CommandError("invalid_args", f"index must be 0..{limit - 1}")
    return value


def _deck_plan_args(args: dict[str, Any]) -> tuple[int, int, bool]:
    profile = args.get("profile", 0)
    layer = args.get("layer", 0)
    include_auxiliary = args.get("include_auxiliary", False)
    if type(profile) is not int:
        raise CommandError("invalid_plan", "invalid selected profile")
    if type(layer) is not int:
        raise CommandError("invalid_plan", "invalid selected layer")
    if type(include_auxiliary) is not bool:
        raise CommandError("invalid_plan", "include_auxiliary must be a bool")
    return profile, layer, include_auxiliary


def _deck_layers_arg(args: dict[str, Any]) -> tuple[tuple[int, ...], tuple[tuple[int, str], ...]] | None:
    """Optional ``layers`` rows ({"layer": int, "name": str}) for a
    multi-layer apply: every listed layer is claimed and named."""
    rows = args.get("layers")
    if rows is None:
        return None
    if type(rows) is not list or not rows or len(rows) > 24:
        raise CommandError("invalid_plan", "layers must be a list of {layer, name} rows")
    indexes = []
    names = []
    for row in rows:
        if type(row) is not dict or set(row) != {"layer", "name"}:
            raise CommandError("invalid_plan", "layers rows must be {layer, name}")
        layer, name = row["layer"], row["name"]
        if type(layer) is not int or layer < 0:
            raise CommandError("invalid_plan", "invalid selected layer")
        if type(name) is not str or not name.strip() or len(name) > 64 or not name.isprintable():
            raise CommandError("invalid_plan", "invalid layer name")
        indexes.append(layer)
        names.append((layer, name))
    return tuple(indexes), tuple(names)


def _deck_plan(preview, profile: int, layer: int, include_auxiliary: bool,
               layer_indexes=None, layer_names=None):
    """Re-plan the inspected keymap for another layer without touching the
    device (``plan_keymap`` is pure; ``setup.apply`` re-verifies it)."""
    from .creator_micro_keymap import plan_keymap

    plan = preview.plan
    try:
        return plan_keymap(
            plan.original_json,
            {"profile_index": plan.observed_profile, "layer_index": plan.observed_layer + 1},
            profile_index=profile,
            layer_index=layer,
            layer_indexes=layer_indexes,
            layer_names=layer_names,
            include_auxiliary=include_auxiliary,
        )
    except ValueError as error:
        raise CommandError("invalid_plan", str(error)) from error


@command("deck_press", main_thread=False)
def _cmd_deck_press(self, args):
    index = _deck_index(args)
    if getattr(self, "_deck_input_check_active", False):
        raise CommandError("input_check", core_deck.INPUT_CHECK_MESSAGE)
    return self._core_deck_press(index)


#: What a deck control may say to an ask beyond a press's approve: the
#: verbs ``answer_ask`` takes (``always`` and ``answer`` only while the
#: decide lane holds the agent's own prompt; the answer path says so).
DECK_ANSWER_DECISIONS: Final = frozenset({"approve", "deny", "always", "answer"})


@command("deck_answer", main_thread=False)
def _cmd_deck_answer(self, args):
    """An explicit answer from a deck control: the Rail's Deny, Always allow
    or a choice, a Stream Deck key through serve's ``/answer``. The slot's
    session is answered through ``answer_ask`` -- the same fences, journal
    and decide lane as the panel -- and never falls back to revealing: a
    slot with no live ask refuses. A plain press keeps ``deck_press``."""
    from .deck_session_board import SLOTS_PER_BANK

    index = _deck_index(args, limit=SLOTS_PER_BANK)
    if getattr(self, "_deck_input_check_active", False):
        raise CommandError("input_check", core_deck.INPUT_CHECK_MESSAGE)
    decision = str(args.get("decision") or "").lower()
    if decision not in DECK_ANSWER_DECISIONS:
        raise CommandError("invalid_args", "decision must be approve, deny, always or answer")
    on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())

    def _slot():
        revision, identity = self._core_deck_board().resolve_slot(index)
        if identity is None:
            raise CommandError("not_found", core_deck.NO_SESSION_MESSAGE)
        status = self._core_deck_status_for_identity(identity)
        if status is None:
            raise CommandError("not_found", core_deck.RESERVED_MESSAGE)
        return identity, status

    identity, status = on_main(_slot)
    answer = {"session": status.agent_id, "decision": decision, "only_if_frontmost": True}
    for key in ("answers", "request", "command_id"):
        if args.get(key) is not None:
            answer[key] = args[key]
    result = _cmd_answer_ask(self, answer)
    self._core_log(f"deck: {core_deck.control_label(index)} answers {self._core_label(status)}: {decision}")
    return {"index": index, "identity": identity, "session": status.agent_id, "action": "answer_ask", **result}


@command("deck_pin")
def _cmd_deck_pin(self, args):
    from .deck_control_center import revoke_deck_context
    from .deck_session_board import SLOTS_PER_BANK

    index = _deck_index(args, limit=SLOTS_PER_BANK)
    board = self._core_deck_board()
    _revision, identity = board.resolve_slot(index)
    if identity is None:
        raise CommandError("not_found", core_deck.NO_SESSION_MESSAGE)
    revoke_deck_context(self)
    board.toggle_pin(index)
    self._core_deck_store_board()
    pinned = identity in set(board.serialize()["pinned"])
    self._core_deck_publish()
    return {"index": index, "identity": identity, "pinned": pinned}


@command("deck_bank")
def _cmd_deck_bank(self, args):
    from .deck_control_center import change_deck_bank

    delta = args.get("delta", 1)
    if isinstance(delta, bool) or type(delta) is not int:
        raise CommandError("invalid_args", "delta must be an integer")
    board = self._core_deck_board()
    count = board.snapshot().bank_count
    steps = abs(delta) % max(1, count)
    for _ in range(steps):
        change_deck_bank(self, 1 if delta > 0 else -1)
    snapshot = board.snapshot()
    self._core_publish_state()
    return {"index": snapshot.bank, "count": snapshot.bank_count}


@command("deck_scope")
def _cmd_deck_scope(self, args):
    from .deck_controller import cycle_deck_scope

    delta = args.get("delta", 1)
    if isinstance(delta, bool) or type(delta) is not int:
        raise CommandError("invalid_args", "delta must be an integer")
    controls = getattr(self, "_deck_control_settings", None)
    count = 1 + len(controls.all_scopes()) if controls is not None else 1
    for _ in range(abs(delta) % count):
        cycle_deck_scope(self, 1 if delta > 0 else -1)
    snapshot = self._core_deck_board().snapshot()
    self._core_publish_state()
    return {"scope": snapshot.scope, "scopes": list(controls.all_scopes()) if controls is not None else []}


@command("deck_rail")
def _cmd_deck_rail(self, args):
    board = self._core_deck_board()
    try:
        board.set_rail_edge(args.get("edge"))
    except ValueError as error:
        raise CommandError("invalid_args", "edge must be off, left, right, top or bottom") from error
    self._core_deck_store_board()
    self._core_publish_state()
    return {"edge": board.snapshot().rail_edge}


@command("deck_clear_absent")
def _cmd_deck_clear_absent(self, args):
    from .deck_control_center import revoke_deck_context

    board = self._core_deck_board()
    before = len(board.serialize()["slots"])
    revoke_deck_context(self)
    board.clear_inactive()
    self._core_deck_store_board()
    after = board.snapshot()
    self._core_deck_publish()
    self._core_log(f"deck: cleared {before - len(board.serialize()['slots'])} absent slots")
    return {
        "removed": before - len(board.serialize()["slots"]),
        "banks": {"index": after.bank, "count": after.bank_count},
    }


@command("deck_plan_keymap", main_thread=False)
def _cmd_deck_plan_keymap(self, args):
    profile, layer, include_auxiliary = _deck_plan_args(args)
    layers = _deck_layers_arg(args)
    preview = self._core_deck_inspect()
    return core_deck.plan_document(
        _deck_plan(preview, profile, layer, include_auxiliary,
                   layer_indexes=None if layers is None else layers[0],
                   layer_names=None if layers is None else layers[1]))


@command("deck_apply_keymap", main_thread=False)
def _cmd_deck_apply_keymap(self, args):
    from .creator_micro_setup_runtime import SetupPreview, begin_creator_micro_apply

    profile, layer, include_auxiliary = _deck_plan_args(args)
    layers = _deck_layers_arg(args)
    preview = self._core_deck_inspect()
    plan = _deck_plan(preview, profile, layer, include_auxiliary,
                      layer_indexes=None if layers is None else layers[0],
                      layer_names=None if layers is None else layers[1])
    self._deck_control_labels = plan.control_labels
    result = self._core_deck_run_setup(
        lambda: begin_creator_micro_apply(self, SetupPreview(preview.approved_serial, plan))
    )
    if result.code not in ("keymap_verified", "already_configured"):
        raise CommandError(result.code, core_deck.receipt_message(result.code))
    document = {"code": result.code, "message": core_deck.receipt_message(result.code), "changes": list(plan.changes)}
    document.update(self._core_deck_keymap_document(preview.approved_serial))
    return document


@command("deck_restore_keymap", main_thread=False)
def _cmd_deck_restore_keymap(self, args):
    from .creator_micro_setup_runtime import begin_creator_micro_restore

    # The confirmation is the app's; the daemon never runs the alert.
    result = self._core_deck_run_setup(lambda: begin_creator_micro_restore(self, confirm=lambda: True))
    if result.code not in ("keymap_restored", "already_restored"):
        raise CommandError(result.code, core_deck.receipt_message(result.code))
    document = {"code": result.code, "message": core_deck.receipt_message(result.code)}
    document.update(self._core_deck_keymap_document(self._core_deck_integration()[1]))
    return document


@command("deck_approve_device", main_thread=False)
def _cmd_deck_approve_device(self, args):
    from .creator_micro_settings import save_creator_micro_choice_async

    # Approval is of a pad that is here: look once more (it may have just
    # come on), then refuse rather than enable a remembered serial blindly.
    self._core_deck_probe_now(wait=True)
    if not self._core_deck_probe_rows():
        raise CommandError("no_device", core_deck.NO_DEVICE_MESSAGE)
    self._core_deck_settings_done.clear()
    save_creator_micro_choice_async(self, True)
    if not self._core_deck_settings_done.wait(DECK_APPROVE_TIMEOUT_SECONDS):
        raise CommandError("busy", "Creator Micro 2 approval did not finish in time.")
    result = self._core_deck_settings_result
    if result is None or not result.saved:
        reason = getattr(result, "reason", "settings_save_failed")
        message = core_deck.NO_DEVICE_MESSAGE if reason == "no_device" else f"Creator Micro 2: {reason.replace('_', ' ')}."
        raise CommandError(reason if reason in ("no_device", "ambiguous_device_identity", "device_identity_unavailable") else "refused", message)
    self._core_deck_integration_cache = None
    _enabled, serial = self._core_deck_integration()
    self._core_deck_probe_now()
    self._core_publish_state_soon()
    return {"serial": serial, "approved": True}


@command("deck_disable", main_thread=False)
def _cmd_deck_disable(self, args):
    """The off half of approve: writes `creator_micro_enabled = false` so
    the output service is torn down; the approved serial stays, so the
    next enable does not ask for the pad again."""
    from .creator_micro_settings import save_creator_micro_choice_async

    self._core_deck_settings_done.clear()
    save_creator_micro_choice_async(self, False)
    if not self._core_deck_settings_done.wait(DECK_APPROVE_TIMEOUT_SECONDS):
        raise CommandError("busy", "Creator Micro 2 disable did not finish in time.")
    result = self._core_deck_settings_result
    if result is None or not result.saved:
        reason = getattr(result, "reason", "settings_save_failed")
        raise CommandError("refused", f"Creator Micro 2: {reason.replace('_', ' ')}.")
    self._core_deck_integration_cache = None
    self._core_publish_state_soon()
    return {"enabled": False}


@command("deck_check_input")
def _cmd_deck_check_input(self, args):
    enabled = args.get("enabled")
    if type(enabled) is not bool:
        raise CommandError("invalid_args", "enabled must be a bool")
    self._core_deck_set_input_check(enabled)
    self._core_publish_state()
    return {"enabled": enabled}


def _deck_bindings_update(value, previous) -> tuple:
    """The ``bindings`` argument: a full replacement list of auxiliary
    (13..19) and analog-sector (20..23) mappings, {"index": int,
    "action": kind | null}. Matrix-key bindings already in
    deck-controls.json (keys 0-12) are kept."""
    from .deck_actions import DeckAction

    if type(value) is not list or len(value) > 11:
        raise CommandError("invalid_args", "bindings must be a list of auxiliary control mappings")
    aux = []
    for row in value:
        if type(row) is not dict or set(row) != {"index", "action"}:
            raise CommandError("invalid_args", "binding rows must be {index, action}")
        index, action = row["index"], row["action"]
        if type(index) is not int or not 13 <= index < 24:
            raise CommandError("invalid_args", "binding index must name an auxiliary control (13-23)")
        if action is not None:
            if type(action) is not str:
                raise CommandError("invalid_args", "binding action must be a deck action kind or null")
            try:
                aux.append((index, DeckAction(action)))
            except (TypeError, ValueError) as error:
                raise CommandError("invalid_args", "binding action must be a deck action kind or null") from error
    if len({index for index, _action in aux}) != len(aux):
        raise CommandError("invalid_args", "duplicate auxiliary binding")
    kept = tuple(entry for entry in previous.bindings if not 13 <= entry[0] < 24)
    return tuple(sorted((*kept, *aux)))


def _deck_layer_map_update(value) -> tuple:
    if type(value) is not list or len(value) > 24:
        raise CommandError("invalid_args", "layer_map must be a list of {layer, scope} rows")
    entries = []
    for row in value:
        if type(row) is not dict or set(row) != {"layer", "scope"}:
            raise CommandError("invalid_args", "layer_map rows must be {layer, scope}")
        entries.append((row["layer"], row["scope"]))
    return tuple(entries)


def _deck_scopes_update(value) -> tuple:
    if type(value) is not list or len(value) > 24:
        raise CommandError("invalid_args", "scopes must be a list of provider ids")
    scopes = []
    for scope in value:
        if type(scope) is not str:
            raise CommandError("invalid_args", "scopes must be provider id strings")
        if scope not in scopes:
            scopes.append(scope)
    return tuple(scopes)


def _deck_layer_owners_update(value) -> tuple:
    if type(value) is not list or len(value) > 24:
        raise CommandError("invalid_args", "layer_owners must be a list of {layer, owner} rows")
    entries = []
    for row in value:
        if type(row) is not dict or set(row) != {"layer", "owner"}:
            raise CommandError("invalid_args", "layer_owners rows must be {layer, owner}")
        entries.append((row["layer"], row["owner"]))
    return tuple(entries)


@command("deck_set_settings", main_thread=False)
def _cmd_deck_set_settings(self, args):
    from dataclasses import replace

    from .deck_control_settings import DeckControlSettings, load_deck_controls, save_deck_controls
    from .deck_settings_controller import DeckSettingsApplyResult

    updates = {key: args[key] for key in ("enabled", "session_mode", "analog_enabled") if key in args}
    if any(type(value) is not bool for value in updates.values()):
        raise CommandError("invalid_args", "enabled, session_mode and analog_enabled must be bools")
    previous = getattr(self, "_deck_control_settings", None)
    if type(previous) is not DeckControlSettings:
        try:
            previous = load_deck_controls()
        except (OSError, ValueError, TypeError) as error:
            raise CommandError("refused", "Deck settings could not be read safely.") from error
    if "bindings" in args:
        updates["bindings"] = _deck_bindings_update(args["bindings"], previous)
    if "layer_map" in args:
        updates["layer_map"] = _deck_layer_map_update(args["layer_map"])
    if "scopes" in args:
        updates["scopes"] = _deck_scopes_update(args["scopes"])
    if "ownership" in args:
        if type(args["ownership"]) is not str or args["ownership"] not in ("yield", "hold"):
            raise CommandError("invalid_args", "ownership must be yield or hold")
        updates["ownership"] = args["ownership"]
    if "layer_owners" in args:
        updates["layer_owners"] = _deck_layer_owners_update(args["layer_owners"])
    if not updates:
        raise CommandError(
            "invalid_args",
            "enabled, session_mode and analog_enabled must be bools; bindings, layer_map, layer_owners and scopes must be lists",
        )
    try:
        candidate = replace(previous, **updates)
    except (TypeError, ValueError) as error:
        raise CommandError("invalid_args", str(error)) from error
    if candidate != previous:
        try:
            save_deck_controls(candidate, expected=previous)
        except ValueError as error:
            raise CommandError("refused", "Deck settings changed. Reload before saving.") from error
        except OSError as error:
            raise CommandError("refused", "Could not save device actions. The previous settings are unchanged.") from error
        generation = int(getattr(self, "_deck_settings_save_generation", 0)) + 1
        self._deck_settings_save_generation = generation
        self._deck_settings_save_in_flight = True
        self.performSelectorOnMainThread_withObject_waitUntilDone_(
            "applyDeckSettingsResult:", DeckSettingsApplyResult(generation, previous, candidate), True
        )
    self._core_publish_state_soon()
    return {
        "enabled": candidate.enabled,
        "session_mode": candidate.session_mode,
        "analog_enabled": candidate.analog_enabled,
        "bindings": [{"index": index, "action": action.kind} for index, action in candidate.bindings],
        "layer_map": [{"layer": layer, "scope": scope} for layer, scope in candidate.layer_map],
        "scopes": list(candidate.scopes),
        "ownership": candidate.ownership,
        "layer_owners": [{"layer": layer, "owner": owner} for layer, owner in candidate.layer_owners],
    }


def _freeze_launch_heap() -> None:
    """Everything alive after launch lives as long as the daemon, and a full
    collection walked all of it (about 100k objects, 11 to 14 ms with every
    thread stopped). Frozen, later passes skip it."""
    gc.collect()
    gc.freeze()


# --- the headless controller ---------------------------------------------------


def build_headless_controller_class() -> type:
    """Subclass the composed production controller for headless service."""
    from . import daemon_controller as legacy

    base = legacy.StatusBarController
    cached = _CLASS_CACHE.get(base)
    if cached is not None:
        return cached

    class JRCoreHeadlessController(base):
        headless = True

        def schedule_event_refresh(self, *, urgent: bool = False) -> None:
            promote = urgent and not self._event_refresh_urgent
            if urgent:
                self._event_refresh_urgent = True
            if (self.event_refresh_pending and not promote) or getattr(self, "_runtime_termination_started", False):
                return
            self.event_refresh_pending = True
            try:
                self.performSelectorOnMainThread_withObject_waitUntilDone_("coreArmEventRefresh:", None, False)
            except Exception:
                self.event_refresh_pending = False

        def coreArmEventRefresh_(self, _payload):
            if not self.event_refresh_pending:
                return
            interval = URGENT_HOOK_BATCH_SECONDS if self._event_refresh_urgent else HOOK_BATCH_SECONDS
            deadline = time.monotonic() + interval
            timer = self._core_event_refresh_timer
            if timer is not None:
                if deadline >= self._core_event_refresh_deadline:
                    return
                timer.invalidate()
                self._core_event_refresh_timer = None
            try:
                self._core_event_refresh_timer = _schedule_timer(interval, self, "coreFlushEventRefresh:", False)
                self._core_event_refresh_deadline = deadline
            except Exception:
                self.event_refresh_pending = False
                raise

        def coreFlushEventRefresh_(self, _timer):
            if _timer is not self._core_event_refresh_timer:
                return
            self._core_event_refresh_timer = None
            if self.event_refresh_pending:
                self.refreshFromEvent_(None)
            else:
                self._event_refresh_urgent = False

        def _install_dnd_environment_observers(self):
            from .core_environment import EnvironmentFallback

            self._core_environment_fallback = EnvironmentFallback(self)

        def _remove_dnd_environment_observers(self):
            fallback = getattr(self, "_core_environment_fallback", None)
            if fallback is not None:
                fallback.close()
            super()._remove_dnd_environment_observers()

        def _set_calendar_observation_active(self, active, *, now=None) -> None:
            super()._set_calendar_observation_active(active, now=now)
            if not (self._calendar_observation_active or self._reminders_observation_active):
                self._core_close_eventkit_watch()

        def _set_reminders_observation_active(self, active, *, now=None) -> None:
            super()._set_reminders_observation_active(active, now=now)
            if not (self._calendar_observation_active or self._reminders_observation_active):
                self._core_close_eventkit_watch()

        def _core_ensure_eventkit_watch(self) -> None:
            if self._core_eventkit_watch is not None:
                return
            if not (self._calendar_observation_active or self._reminders_observation_active):
                return
            from .native_eventkit import EKEntityTypeEvent, EKEntityTypeReminder, EKEventStore, StoreChangeWatch
            from .native_run_loop import WakeSource

            try:
                permitted = (
                    (self._calendar_observation_active
                     and EKEventStore.authorizationStatusForEntityType_(EKEntityTypeEvent) == 3)
                    or (self._reminders_observation_active
                        and EKEventStore.authorizationStatusForEntityType_(EKEntityTypeReminder) == 3)
                )
                if not permitted:
                    return
                waiter = WakeSource()
                try:
                    watch = StoreChangeWatch(self._core_eventkit_changed)
                except BaseException:
                    waiter.close()
                    raise
            except (AttributeError, OSError, RuntimeError, ValueError):
                return  # The ordinary observation deadline remains valid.
            self._core_eventkit_watch = watch
            _application().set_native_wait(waiter)

        def _core_eventkit_changed(self) -> None:
            super()._calendar_observation_timer_fired()
            super()._reminders_observation_timer_fired()

        def _calendar_observation_timer_fired(self) -> None:
            self._core_ensure_eventkit_watch()
            super()._calendar_observation_timer_fired()

        def _reminders_observation_timer_fired(self) -> None:
            self._core_ensure_eventkit_watch()
            super()._reminders_observation_timer_fired()

        def _core_close_eventkit_watch(self) -> None:
            watch, self._core_eventkit_watch = self._core_eventkit_watch, None
            if watch is not None:
                try:
                    watch.close()
                finally:
                    _application().set_native_wait(None)

        def _install_accessibility_display_observer(self):
            self._apply_accessibility_display_preferences(
                legacy.refresh_accessibility_display_preferences(self._accessibility_display_preferences)
            )

        # -- settings with a generation --------------------------------------

        @property
        def settings(self):
            return getattr(self, "_core_settings_value", None)

        @settings.setter
        def settings(self, value) -> None:
            previous = getattr(self, "_core_settings_value", None)
            if previous is not None:
                scene_leases.settings_changed(self, previous, value)
            self._core_settings_value = value
            from .token_history_index import set_enabled

            set_enabled(value.token_history_enabled)
            if previous is not None and previous.token_history_enabled != value.token_history_enabled:
                _sync_token_history(self)
            if previous is not None:
                from .ambient_effect_runtime import stop_disabled_cues

                stop_disabled_cues(self)
                if ((previous.presence_enabled and not value.presence_enabled)
                        or (previous.focus_sync_enabled and not value.focus_sync_enabled)):
                    from . import core_power

                    facts = core_power.presence_facts(self)
                    if facts is not None:
                        core_power._apply_presence(self, facts)
                if previous.focus_named_rules_enabled and not value.focus_named_rules_enabled:
                    self.last_active_focus_ids.clear()
                    self._focus_ids_cache = None
                    self._focus_observation_available = None
                old_devices = {device.device_id: device.enabled for device in previous.devices}
                new_devices = {device.device_id: device.enabled for device in value.devices}
                writer = self._hardware_write_worker
                if old_devices != new_devices and writer is not None:
                    old_generation = self._hardware_write_generation
                    self._hardware_write_generation += 1
                    cancel = getattr(writer, "cancel_generation", None)
                    if callable(cancel):
                        cancel(old_generation)
                    self._device_discovery_cache = None
                hooks = getattr(self, "_jrbar_usage_hook_jobs", None)
                if hooks is not None and not value.usage_hooks.get("enabled", False):
                    hooks.cancel()
                if not value.remote_peers.enabled:
                    self.stop_remote_peer_timer()
                elif getattr(self, "_runtime_started", False):
                    self.start_remote_peer_timer()
                alerts = getattr(self, "_jrbar_phone_alerts", None)
                if alerts is not None and not value.ntfy_enabled:
                    alerts.cancel()
            self._core_settings_generation = getattr(self, "_core_settings_generation", 0) + 1
            if getattr(self, "_core", None) is not None:
                self._core_publish_settings()

        # -- construction ----------------------------------------------------

        def init(self):
            self = super().init()
            if self is None:
                return None
            self._core = None
            self._core_socket_path = None
            # Closed to privileged commands until ``run_core`` sets the one the
            # process started with (core_auth.py).
            self._core_authority = CoreAuthority.closed()
            self._core_lock = threading.RLock()
            # Serializes answer_ask's arm -> dispatch -> wait window now that
            # the command runs on the socket thread: two in-flight answers
            # must not share the answer surface's single completion event.
            self._core_answer_ask_lock = threading.Lock()
            self._core_documents: dict[str, dict[str, Any]] = {}
            self._core_projection_memo = StateProjectionMemo()
            # Which of the monitor's full rebuilds the panel rows were last checked with.
            self._core_rows_checked_with = None
            self._core_state_generation = 0
            self._core_lights_generation = 0
            # Set for the duration of the legacy refresh: publishes requested
            # from inside it (the virtual-device sync, the DND projection
            # callback, escalation) are dropped outright; the refresh tail
            # publishes each kind once, so nothing is lost.
            self._core_in_refresh = False
            # Broadcast stamps behind doctor's ``performance.frames``.
            self._core_state_frame_times: deque[float] = deque()
            self._core_lights_frame_times: deque[float] = deque()
            self._core_doctor_rusage: tuple[float, float] | None = None
            self._core_doctor_at: float | None = None
            self._core_hardware_anchor: dict[str, float] = {}
            # When each device's writer last started a program, and that as wall time.
            self._core_write_starts: dict[str, tuple[float, float]] = {}
            # device_id -> volume root, so a disconnect can invalidate the
            # memoized STATUS.TXT LED count for the root it leaves behind.
            self._core_device_roots: dict[str, Path] = {}
            self._core_previews: dict[str, _Preview] = {}
            self._core_prev_asks: dict[str, Any] | None = None
            self._core_prev_devices: dict[tuple[str, str, str], str] | None = None
            self._core_device_inventory_known = False
            self._core_inventory_error: str | None = None
            self._core_inventory_timer = None
            self._core_inventory_slow = False
            self._core_inventory_watch = None
            self._core_inventory_unmounts: set[Path] = set()
            self._core_inventory_start_mounts: dict[Path, str] | None = None
            self._core_extras: dict[str, tuple[float, SessionExtras]] = {}
            self._core_process_records_seen: dict[str, tuple[object, float]] = {}
            # Rows whose last lookup found a live pid the process table had
            # not seen yet; the table worker's next read expires them.
            self._core_extras_awaiting_table: set[str] = set()
            # PID, start and table capture time fence both reuse and a
            # changed ancestor chain. The dict is pruned when it grows.
            self._core_terminal_by_pid: dict[tuple[int, float | None, float], dict[str, Any] | None] = {}
            # Reads the process table off the run loop (never a ``ps`` here).
            self._core_process_table = None
            # Names a run-loop stall while it happens (jrbar.run_loop_watchdog).
            self._core_watchdog = None
            # A settings change the persistence writer has not written yet.
            self._core_settings_dirty = False
            self._core_settings_save_lock = threading.Lock()
            # A save that lost to an outside edit of settings.json, waiting
            # for the run loop to take the file (any thread may set it).
            self._core_settings_conflict: str | None = None
            # The settings seal (settings_seal.py): set by ``run_core`` when the
            # app gave the daemon a key; None leaves the settings unsealed.
            self._core_seal = None
            self._core_companions = None
            self._core_seal_signature: tuple[int, int] | None = None
            self._core_seal_revision = -1
            # (size, mtime_ns) of an unparsable settings.json at the last
            # look: the file is set aside only if the next look finds it
            # unchanged (an editor's save may still be in progress).
            self._core_settings_unsettled: tuple[int, int] | None = None
            self._core_settings_watcher = None
            self._core_focus_watcher = None
            # The last refusal logged, so one that can never succeed is said
            # once, not on every refresh.
            self._core_settings_refusal: str | None = None
            from . import settings as settings_module

            settings_module.set_write_conflict_observer(self._core_note_settings_conflict)
            self._core_command_in_flight: str | None = None
            self._core_started_at = time.time()
            self._core_pending_drainer = None
            # Clear while the launch's spool drain is unfinished: the ingress
            # holds live hooks behind it (hook_pending).
            self._core_backlog_gate: threading.Event | None = None
            # The time this daemon was not running, once a launch looked (daemon_gap).
            self._core_gap = None
            self._core_visual_expiry_timer = None
            self._core_provider_health_timer = None
            self._core_provider_health_at = None
            self._core_visual_expiry_at = None
            self._core_linked_sync_timer = None
            self._core_workspace_retry_timer = None
            self._core_settings_timer = None
            self._core_deck_timer = None
            self._core_event_refresh_timer = None
            self._core_event_refresh_deadline = 0.0
            self._core_supervision_timer = None
            self._core_supervisor_watch = None
            self._core_supervisor_pid = None
            self._core_liveness_due = None
            self._core_liveness_watch = None
            self._core_row_checker = None
            self._core_liveness_identities: dict[int, int] = {}
            self._core_liveness_watch_closed = False
            self._core_liveness_watch_lock = threading.Lock()
            self._core_last_stage_event = 0
            # Linked Pro + Dot: the Dot request riding on the Pro's worker
            # command, the Dot result waiting for the main thread, and the
            # last measured write skew (Dot completion minus Pro completion).
            self._core_linked_companion: tuple[str, int, Any] | None = None
            self._core_linked_results: dict[str, tuple[Any, Any]] = {}
            self._core_linked_skew_ms: float | None = None
            # Where the Dot's last timed program starts in the strip's lap.
            self._core_linked_dot_origin_ms = 0.0
            # The strip's latest nominal program and its LED count: what a
            # linked ``extend`` Dot replays. Set on every write to the
            # followed strip, cleared when no connected strip remains --
            # before the clear, a departed strip's last program looped on
            # the Dot forever.
            self._core_linked_pro_program: tuple[str, Any] | None = None
            self._core_linked_pro_leds = 8
            # The skew's measurement instant (epoch), so a reader can tell
            # "11 ms, just now" from "11 ms, three hours ago". Published
            # only together with the skew itself.
            self._core_linked_skew_at: float | None = None
            # Whether the last coupled Pro+Dot batch landed clean on both
            # devices. The lights document only stamps the Dot with the
            # strip's anchor while this is true -- an uncoupled batch means
            # the two are not running from one clock, and claiming the
            # shared anchor anyway was the lie this field exists to retire.
            self._core_linked_pair_ok = False
            # A short description of the last failed linked Dot write (the
            # exception class name, or the write's own error), surfaced as
            # ``lights.dot_link.error``; cleared by the next clean coupled
            # write.
            self._core_linked_dot_error: str | None = None
            # The pair's shared clock (jrbar.linked_runtime): the strip's
            # recorded start, the Dot's clock, and the closed loop.
            self._core_linked = self._core_new_linked_sync()
            self._core_linked_last_dot_request = None
            # device_id -> monotonic time a bounded cue stops moving. A cue
            # that ends holds whatever its last line painted until something
            # writes again; these deadlines are what puts the live status
            # program back (coreVisualExpiry_).
            self._core_finite_cue_end: dict[str, float] = {}
            # Usage window samples behind ``usage.providers[].forecast``.
            self._core_usage_samples = UsageSampleBuffer.load(default_state_dir() / SAMPLES_FILE_NAME)
            self._core_dashboard_cache = DashboardCache()
            self._core_dashboard_history = DashboardHistory()
            # The Creator Micro 2 deck.
            self._core_deck_last_input: tuple[int, str, float] | None = None
            # session -> (the ask its key shows, when the key first showed it).
            self._core_deck_shown_asks: dict[str, tuple[str, float]] = {}
            self._core_deck_receipt: dict[str, Any] | None = None
            self._core_deck_last_output_reason: tuple[str, str] | None = None
            self._core_deck_inspection: tuple[float, Any] | None = None
            self._core_deck_keymap_generation = 0
            self._core_deck_setup_done = threading.Event()
            self._core_deck_setup_result: Any = None
            self._core_deck_settings_done = threading.Event()
            self._core_deck_settings_result: Any = None
            self._core_deck_devices: list[dict[str, Any]] = []
            self._core_deck_probe_at = 0.0
            self._core_deck_probe_pending = False
            # hidapi's IOHIDManager keeps the run loop of whichever thread
            # first touched it, so every probe has to run on the SAME
            # thread. A fresh thread per probe left the manager holding a
            # run loop that had gone with its thread, and the next
            # enumeration -- or a device arriving mid-enumeration -- died
            # on a pointer-authentication trap inside CoreFoundation, which
            # takes the whole daemon with it. One long-lived worker, woken
            # by an event, is the whole fix.
            self._core_deck_probe_wake = threading.Event()
            self._core_deck_probe_done = threading.Event()
            self._core_deck_probe_worker: threading.Thread | None = None
            self._core_deck_probe_error: str | None = None
            self._core_deck_integration_cache: tuple[float, bool, str | None] | None = None
            self._core_deck_lock = threading.Lock()
            # Live device position from the output owner's device.status
            # polls; input reports carry no layer field. None until the pad
            # answers, so the document falls back to the inspected values.
            self._deck_active_layer: int | None = None
            self._deck_active_profile: int | None = None
            cls = JRCoreHeadlessController
            if not cls.__dict__.get("_core_instance_names_declared", False):
                from .controller_attributes import declare_instance_attributes

                declare_instance_attributes(cls, self)
                cls._core_instance_names_declared = True
            return self

        # -- launch (the non-hostile half of the production launch) ---------

        def applicationDidFinishLaunching_(self, _notification):
            if getattr(self, "_runtime_started", False) or getattr(self, "_runtime_termination_started", False):
                return None
            try:
                self._core_launch()
            except CoreSocketInUseError as error:
                self._core_startup_exit_status = CORE_SOCKET_IN_USE_EXIT
                legacy.log_status_bar(str(error))
                self._core_stop_server()
                _application().terminate_(self)
            except Exception:
                # AppKit swallows exceptions raised in delegate callbacks; a
                # daemon that came up half-way must say so and stop.
                self._core_startup_exit_status = 1
                legacy.log_status_bar(f"core: launch failed: {traceback.format_exc(limit=8)}")
                self._core_stop_server()
                _application().terminate_(self)
                raise

        def _core_launch(self) -> None:
            self._core_launch_started = time.monotonic()
            self.load_operator_local_state()
            # Apply synced hooks before a trim or a spooled prompt can hide them.
            self.replay_debug_logs()
            self.trim_oversized_state_logs()
            legacy.log_status_bar("core: launching headless")
            # The login shell's PATH is asked for on a thread of its own, so
            # a cold shell right after a login never holds up the first
            # state build. Until it answers, a CLI outside the literal
            # install locations is unknown, not "not installed".
            default_login_shell_probe().ensure_started(on_done=self._core_login_path_ready)
            # The backlog the shim spooled while the daemon was down drains
            # here, before the ingress socket opens. A fresh replay is
            # stamped when it is drained (hook_ingress._replay_arguments),
            # so the order it reaches the monitor in is the order it counts
            # in: drained after the session's own first live hook, a spooled
            # prompt would land on top of the Stop that followed it. A long
            # outage leaves thousands of lines (about 4 ms each), so this
            # pass stops at a budget, the sockets open, and the thread that
            # drains on the interval (started further down) finishes the same
            # pass. Live hooks that arrive meanwhile are accepted but held
            # behind it (``_core_backlog_gate``, read by the ingress service).
            # Its refresh hints wait for the end of each pass, so the monitor
            # rereads each provider's log once per drain, not once per hook.
            from .daemon_gap import DaemonGap
            from .hook_ingress import DeferredRefreshHints

            # Looks at the backlog before the drain takes it away.
            self._core_gap = DaemonGap(default_state_dir(), now=time.time(), log=legacy.log_status_bar)
            self._core_backlog_gate = threading.Event()
            self._core_backlog_gate.set()
            self._core_pending_hints = DeferredRefreshHints(self.handle_hook_event_message)
            self._core_pending_drainer = PendingHookDrainer(
                self._core_submit_pending,
                after_drain=self._core_pending_hints.flush,
                log=legacy.log_status_bar,
                first_pass_budget_seconds=PENDING_STARTUP_BUDGET_SECONDS,
                hold_live=self._core_backlog_gate.clear,
                release_live=self._core_backlog_gate.set,
            )
            try:
                self._core_pending_drainer.drain_now()
            except Exception as exc:
                legacy.log_status_bar(f"hook_pending drain failed: {exc}")
            self.start_event_server()
            self.start_cloud_ingest_server()
            self._runtime_started = True
            self._install_dnd_environment_observers()
            self._refresh_dnd_environment("start")
            sys.setswitchinterval(0.001)
            self._install_accessibility_display_observer()
            self.reconcile_lid_observation()
            # Commands run on the server's threads and captures on this one.
            # Made here, both get the same record and the same lock.
            _outcomes(self)
            self._core_start_server()
            self._core_sync_serve_server()
            repaint(self)
            self.timer = _schedule_timer(legacy.STATUS_BAR_REFRESH_SECONDS, self, "refresh:", True)
            self._core_reconcile_liveness_deadline()
            self.start_remote_peer_timer()
            # The Screen Bar is the app's; the daemon only computes its program.
            self.virtual_status_device.hide()
            self._core_pending_drainer.start()
            from .integration_settings import default_integration_settings_path
            from .provider_browser_consent import default_browser_consent_path
            from .provider_usage_settings import default_provider_usage_settings_path
            from .settings import settings_file_path
            from .settings_watch import SAFETY_POLL_SECONDS, SettingsWatcher

            self._core_settings_watcher = SettingsWatcher((settings_file_path(), default_integration_settings_path(),
                default_browser_consent_path(), default_provider_usage_settings_path()),
                on_change=lambda: self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    "coreSettingsChanged:", None, False))
            self.performSelectorOnMainThread_withObject_waitUntilDone_("coreSettingsChanged:", None, False)
            self._core_settings_timer = _schedule_timer(SAFETY_POLL_SECONDS, self, "coreSettingsRecovery:", True)
            self.coreWorkspaceFallback_(None)
            self._core_start_watchdog()
            if os.environ.get("JRBAR_SUPERVISED") == "1":
                self._core_watch_supervisor()
            _usage_history_warm_later(self)
            self._core_ready_at = time.monotonic()
            legacy.log_status_bar(f"core: ready pid={os.getpid()} socket={self._core.socket_path}")
            # Whatever the first client does not need waits one run-loop
            # pass: 'ready' still means the socket answers, and the app's
            # first state no longer queues behind the pad, the installed
            # agents, the remote peers or a sweep of the logs.
            _schedule_timer(0.0, self, "coreLaunchDeferred:", False)

        def _core_start_watchdog(self) -> None:
            from .run_loop_watchdog import RunLoopWatchdog

            def record(milliseconds: float) -> None:
                self._performance().record("run_loop_stall", milliseconds, main_thread=False)

            try:
                watchdog = RunLoopWatchdog(
                    log=legacy.log_status_bar,
                    in_flight=lambda: self._core_command_in_flight,
                    record=record,
                )
                watchdog.start()
            except Exception as exc:
                legacy.log_status_bar(f"core: run loop watchdog failed to start: {exc.__class__.__name__}")
                return
            self._core_watchdog = watchdog
            _application().watchdog = watchdog

        def coreLaunchDeferred_(self, _timer) -> None:
            if getattr(self, "_runtime_termination_started", False) or getattr(self, "_core", None) is None:
                return
            started = time.monotonic()

            def start_deck() -> None:
                if not self._core_deck_integration()[0]:
                    return
                # The Creator Micro 2 output service and deck input, exactly
                # as the menu-bar app started them (provider_usage_status_bar).
                from .deck_controller import _lifecycle_lock
                from .optional_integration_runtime import start_optional_integration_runtime

                # A deck_set_settings answered since 'ready' may already
                # have started one on its restart thread; a second here
                # would orphan it, still running with nobody to close it.
                with _lifecycle_lock(self):
                    if getattr(self, "_jrbar_optional_integration_runtime", None) is None:
                        self._jrbar_optional_integration_runtime = start_optional_integration_runtime(self)
                self._core_deck_probe_now()

            def start_remote_peers() -> None:
                if self.settings.remote_peers.enabled:
                    self.start_remote_peer_refresh()

            def trim_logs() -> None:
                def run() -> None:
                    from .audit import run_state_housekeeping

                    state_dir = default_state_dir()
                    legacy.trim_oversized_logs(state_dir)
                    run_state_housekeeping(state_dir)

                threading.Thread(target=run, daemon=True).start()

            def note_gap() -> None:
                self._core_gap.start(self._core_on_main_later, self._core_record_gap)

            # AppKit swallows what a timer callback raises, so each step says
            # its own failure and never keeps the next one from starting.
            for label, step in (
                ("gap note", note_gap),
                ("deck", start_deck),
                ("installed agents", self.refresh_installed_agent_inventory),
                ("remote peers", start_remote_peers),
                ("log trim", trim_logs),
            ):
                try:
                    step()
                except Exception as exc:
                    legacy.log_status_bar(f"core: deferred launch step {label} failed: {exc}")
            try:
                _freeze_launch_heap()
            except Exception as exc:
                legacy.log_status_bar(f"core: deferred launch step gc freeze failed: {exc}")
            finished = time.monotonic()
            launch_started = getattr(self, "_core_launch_started", started)
            ready_at = getattr(self, "_core_ready_at", started)
            age = _process_age_seconds()
            spawn = "" if age is None else f"spawn_to_ready={age - (finished - ready_at):.2f}s "
            legacy.log_status_bar(
                f"core: launch timing {spawn}launch_to_ready={ready_at - launch_started:.2f}s "
                f"deferred={finished - started:.2f}s"
            )

        def _core_record_gap(self, found) -> bool:
            """Turns that finished while the daemon was away, into History only."""
            from .daemon_gap import history_entries

            entries = history_entries(found.turns, self.ensure_activity_ledger())
            return not entries or self.record_activity_entries(entries, notify_entries=())

        def applicationWillTerminate_(self, notification):
            if getattr(self, "_runtime_termination_started", False):
                return None
            self._core_stop_server()
            try:
                return super().applicationWillTerminate_(notification)
            finally:
                self._core_quit_flush()

        def _core_quit_flush(self) -> None:
            """The daemon's last words: the usage sample buffer to disk,
            then every mounted strip off."""
            if self._core_gap is not None and getattr(self, "_core_ready_at", None) is not None:
                self._core_gap.stop(time.time())
            # A consent sealed in the last second has not reached the
            # settings yet: put it in, so the next start judges the consent
            # files by the seals they were written under.
            try:
                _sync_companion_ledger(self)
            except Exception:
                legacy.log_status_bar(f"core: consent seals not synced at quit: {traceback.format_exc(limit=3)}")
            # The persistence writer has drained by now; a toggle whose
            # write failed or never got queued is written here.
            if self._core_settings_dirty:
                self._core_flush_settings()
            if self._core_settings_conflict is not None:
                # Not worth a refresh now, but the memory an outside edit
                # replaced is still kept as settings.json.replaced.
                self._core_adopt_settings_from_disk(quitting=True)
                # The file that won carries the older ledger: put the pending
                # seals back in, so a consent kept in the last moments is
                # still sealed at the next start.
                try:
                    _sync_companion_ledger(self)
                except Exception:
                    legacy.log_status_bar(
                        f"core: consent seals not synced after an outside edit at quit: {traceback.format_exc(limit=3)}"
                    )
                if self._core_settings_dirty:
                    # A deleted or unreadable file is written out from memory.
                    self._core_flush_settings()
            from .token_history_index import set_enabled

            set_enabled(False)
            _stop_usage_history(self)
            native_reuse = getattr(self, "_core_native_graph_reuse", None)
            if native_reuse is not None:
                native_reuse.close()
            try:
                self._core_usage_samples.save()
            except Exception as exc:
                legacy.log_status_bar(f"core: usage samples save at quit failed: {exc.__class__.__name__}")
            self._core_lights_off()

        def _core_lights_off(self) -> list[str]:
            """Write ``off`` to every connected hardware strip, Pro and Dot
            alike, straight to the volume.

            The controllers' paths are the wrong tool here: they dedupe on
            the last program identity (a linked Dot whose last write was
            the Pro's program would skip an identical ``off``), replace
            ``off`` with the resting glow, and ride a worker the legacy
            teardown has already closed. One direct write per device, no
            glow, no dedupe, so a quit never leaves a strip looping.
            """
            from .device_writer import write_led_program

            written: list[str] = []
            try:
                devices = self.status_bar_devices(remember=False)
            except Exception as exc:
                legacy.log_status_bar(f"core: quit: device scan failed: {exc.__class__.__name__}")
                return written
            for device in devices:
                if device.device_id == legacy.VIRTUAL_DEVICE_ID or not device.connected:
                    continue
                try:
                    write_led_program("off", device_path=device.target, preserve_existing_inode=True)
                    written.append(device.device_id)
                except Exception as exc:
                    legacy.log_status_bar(f"core: quit: {device.name} off failed: {exc.__class__.__name__}: {exc}")
            legacy.log_status_bar(f"core: quit: strips off: {', '.join(written) or 'none mounted'}")
            return written

        def quit_(self, _sender):
            self.closed_lid_awake.release()
            self.keep_awake.release()
            _application().terminate_(self)

        def coreQuit_(self, _sender):
            self.quit_(None)

        def _core_watch_supervisor(self) -> None:
            from .process_watch import ProcessExitWatch, read_identity

            pid = os.getppid()
            self._core_supervisor_pid = pid

            def post(selector: str) -> None:
                self.performSelectorOnMainThread_withObject_waitUntilDone_(selector, None, False)

            identity = read_identity(pid)
            if os.getppid() != pid or pid == 1:
                post("coreSupervisorExited:")
                return
            if identity is not None:
                try:
                    self._core_supervisor_watch = ProcessExitWatch(
                        pid, lambda: post("coreSupervisorExited:"),
                        expected_started=identity.started,
                        on_unavailable=lambda: post("coreSupervisionFallback:"),
                    )
                    return
                except (OSError, RuntimeError):
                    pass
            post("coreSupervisionFallback:")

        def coreSupervisorExited_(self, _payload) -> None:
            if not getattr(self, "_runtime_termination_started", False):
                legacy.log_status_bar("core: supervisor vanished; exiting")
                try:
                    reopened = app_reopen.reopen_after_crash(default_state_dir(), time.time())
                except Exception as exc:
                    reopened = f"JR-Bar could not be opened again: {exc.__class__.__name__}"
                if reopened:
                    legacy.log_status_bar(f"core: {reopened}")
                self.quit_(None)

        def coreSupervisionFallback_(self, _payload) -> None:
            if getattr(self, "_runtime_termination_started", False) or self._core_supervision_timer is not None:
                return
            if os.getppid() != self._core_supervisor_pid:
                self.coreSupervisorExited_(None)
                return
            self._core_supervision_timer = _schedule_timer(SUPERVISION_SECONDS, self, "coreSupervisionTick:", True)

        def coreSupervisionTick_(self, _timer) -> None:
            if os.getppid() != self._core_supervisor_pid:
                self.coreSupervisorExited_(None)

        def _core_liveness_interval(self) -> float:
            from .liveness_sweep import claude_turn_may_end_on_idle
            from .process_registry import SWEEP_MIN_INTERVAL_SECONDS

            snapshot = getattr(self, "last_snapshot", None)
            rows = getattr(snapshot, "statuses", ())
            if any(getattr(row, "is_hard_ask", False) or claude_turn_may_end_on_idle(row) for row in rows):
                return legacy.LIVENESS_POLL_SECONDS
            return SWEEP_MIN_INTERVAL_SECONDS

        def _core_reconcile_liveness_deadline(self) -> None:
            now = self._runtime_worker_monotonic()
            interval = self._core_liveness_interval()
            previous = getattr(self, "liveness_timer", None)
            if previous is not None and self._core_liveness_due is not None and self._core_liveness_due <= now + interval:
                return
            if previous is not None:
                previous.invalidate()
            self._core_liveness_due = now + interval
            self.liveness_timer = _schedule_timer(interval, self, "pollLiveness:", False)

        def pollLiveness_(self, timer):
            if getattr(self, "_runtime_termination_started", False):
                return
            if timer is not None:
                if timer is not self.liveness_timer:
                    return
                self.liveness_timer = None
                self._core_liveness_due = None
            elif (self._liveness_worker_sweep_at is not None
                  and self._core_liveness_due is not None
                  and self._runtime_worker_monotonic() < self._core_liveness_due):
                return
            # An earlier exit-driven read can reset the process table's
            # cache just before the slow deadline. Recovery still checks
            # the live table now, even when a watch refused one PID.
            fresh = timer is not None and self._core_liveness_interval() != legacy.LIVENESS_POLL_SECONDS
            self._core_submit_liveness(fresh=fresh)
            self._core_reconcile_liveness_deadline()

        def coreLivenessExited_(self, _payload) -> None:
            if self._core is not None and not getattr(self, "_runtime_termination_started", False):
                self._core_submit_liveness(fresh=True)

        def _core_submit_liveness(self, *, fresh: bool) -> None:
            from .runtime_scheduler import (
                LatestWinsWorker,
                RuntimeWorkCommand,
                RuntimeWorkerDomain,
                RuntimeWorkPriority,
            )

            worker = getattr(self, "_core_liveness_worker", None)
            clock = self._runtime_worker_monotonic
            if worker is None:
                worker = LatestWinsWorker(
                    RuntimeWorkerDomain.LIVENESS, executor=self._core_run_liveness,
                    result_handler=lambda *_: None, dispatch_main=lambda drain: drain(), monotonic=clock,
                )
                self._runtime_worker_registry.register(RuntimeWorkerDomain.LIVENESS, worker)
                self._core_liveness_worker = worker
            now = clock()
            self._liveness_worker_sweep_at = now
            worker.submit(RuntimeWorkCommand(
                RuntimeWorkerDomain.LIVENESS, "liveness", 1, now + legacy.LIVENESS_POLL_SECONDS,
                fresh, priority=RuntimeWorkPriority.URGENT if fresh else RuntimeWorkPriority.COALESCIBLE,
            ))

        def _core_run_liveness(self, command) -> None:
            watch = getattr(self, "_core_liveness_watch", None)
            identities = getattr(self, "_core_liveness_identities", None)
            if identities is not None and (watch is None or not watch.alive):
                self._core_update_liveness_watches(identities)
            sweeper = getattr(self, "_process_sweeper", None)
            if getattr(command, "payload", False) and sweeper is not None:
                sweeper.refresh_before_next_sweep()
            try:
                if self.reap_dead_agent_processes():
                    self.schedule_event_refresh(urgent=True)
                self._core_check_rows()
            finally:
                self._liveness_worker_sweep_at = self._runtime_worker_monotonic()

        def _core_check_rows(self) -> None:
            """Compare the published rows with the agents' own records. Log only."""
            from .provider_homes import claude_project_roots, codex_session_roots
            from .row_check import LOG_NAME, RowChecker

            readings = getattr(getattr(self, "monitor", None), "t3_statuses", None)
            snapshot = getattr(self, "last_snapshot", None)
            if snapshot is None or not callable(readings):
                return
            if self._core_row_checker is None:
                homes = self.settings.provider_extra_homes or {}
                self._core_row_checker = RowChecker(
                    default_state_dir() / LOG_NAME,
                    lambda: claude_project_roots(extras=tuple(homes.get("claude", ()))),
                    lambda: codex_session_roots(extras=tuple(homes.get("codex", ()))),
                    log=legacy.log_status_bar,
                )
            try:
                self._core_row_checker.run(snapshot.statuses, t3=readings(), now=time.time())
            except Exception as exc:
                legacy.log_status_bar(f"row check failed: {exc.__class__.__name__}")

        def _core_update_liveness_watches(self, identities) -> None:
            with self._core_liveness_watch_lock:
                self._core_liveness_identities = dict(identities)
                watch = self._core_liveness_watch
                stopped = watch is not None and not watch.alive
                if stopped:
                    self._core_liveness_watch = watch = None
                if watch is None and (identities or self._device_inventory_active):
                    watch = self._core_start_kernel_watch()
                    if watch is not None and self._device_inventory_active:
                        watch.watch_mounts(self._core_mount_changed)
                    if watch is not None and stopped:
                        legacy.log_status_bar("core: restarted the process and mount watch")
            if watch is not None:
                watch.update(identities)

        def _core_start_kernel_watch(self):
            """Create the shared watch while holding the lifecycle lock."""
            from .process_watch import ProcessExitSet

            if self._core_liveness_watch_closed:
                return None
            try:
                watch = ProcessExitSet(lambda: self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    "coreLivenessExited:", None, False,
                ))
            except (AttributeError, OSError, RuntimeError):
                return None
            self._core_liveness_watch = watch
            return watch

        def _set_device_inventory_active(self, active, *, now=None) -> None:
            changed = active != self._device_inventory_active
            if changed:
                with self._core_liveness_watch_lock:
                    watch = self._core_liveness_watch
                    if watch is None and active:
                        watch = self._core_start_kernel_watch()
                    if watch is not None:
                        watch.watch_mounts(self._core_mount_changed if active else None)
            super()._set_device_inventory_active(active, now=now)
            if changed and active and self._core_devices_loading() and not self._core_inventory_slow:
                wait = legacy.STATUS_BAR_DEVICE_POLL_SECONDS + legacy.DEVICE_INVENTORY_SCAN_TIMEOUT
                self._core_inventory_timer = _schedule_timer(wait, self, "coreInventoryDeadline:", False)
            elif changed and not active:
                self._core_cancel_inventory_deadline()

        def _core_cancel_inventory_deadline(self) -> None:
            if self._core_inventory_timer is not None:
                self._core_inventory_timer.invalidate()
                self._core_inventory_timer = None

        def coreInventoryDeadline_(self, timer) -> None:
            if timer is self._core_inventory_timer and self._core_devices_loading():
                self._core_inventory_timer = None
                self._core_inventory_slow = True
                self._core_publish_state()

        def _device_inventory_timer_fired(self) -> None:
            if self._device_inventory_active and not self._core_device_inventory_known and self._core_inventory_watch is None:
                from .file_tree_watch import FileTreeWatch

                try:
                    self._core_inventory_watch = FileTreeWatch(
                        (legacy.MOUNT_ROOT,), None, on_unmount=self._core_inventory_note_unmounts,
                    )
                except OSError:
                    # The inventory can still compare its first mount identities.
                    pass
            super()._device_inventory_timer_fired()

        def _core_inventory_note_unmounts(self, paths) -> None:
            with self._core_lock:
                self._core_inventory_unmounts.update(path for path in paths if path.parent == legacy.MOUNT_ROOT)

        def _core_close_inventory_watch(self) -> None:
            watcher, self._core_inventory_watch = self._core_inventory_watch, None
            if watcher is not None:
                watcher.close()

        def _core_record_inventory_mounts(self, mounts) -> None:
            self._core_inventory_start_mounts = mounts

        def _discover_inventory_devices(self, excluded_roots):
            if self._core_device_inventory_known:
                return super()._discover_inventory_devices(excluded_roots)
            options: dict[str, Any] = {"excluded_roots": excluded_roots} if excluded_roots else {}
            if self._core_inventory_start_mounts is None:
                options["record_mounts"] = self._core_record_inventory_mounts
            candidates = legacy.discover_devices(**options)
            watcher = self._core_inventory_watch
            if watcher is not None:
                watcher.flush()
            return candidates

        def _device_inventory_interval(self) -> float:
            watch = self._core_liveness_watch
            if watch is None or not watch.watching_mounts:
                return super()._device_inventory_interval()
            if self._device_inventory_stable_polls < 2:
                return legacy.STATUS_BAR_DEVICE_POLL_SECONDS
            return 30.0

        def _core_mount_changed(self) -> None:
            self.performSelectorOnMainThread_withObject_waitUntilDone_("coreMountChanged:", None, False)

        def coreMountChanged_(self, _payload) -> None:
            if not self._device_inventory_active or self._runtime_termination_started:
                return
            self._device_inventory_stable_polls = 0
            self._device_inventory_fire_at = self._presentation_monotonic() + legacy.STATUS_BAR_DEVICE_POLL_SECONDS
            self.reconcile_lid_observation()
            self._device_inventory_timer_fired()

        def coreWorkspaceFallback_(self, _timer):
            previous = self._core_workspace_retry_timer
            self._core_workspace_retry_timer = None
            if previous is not None and previous is not _timer:
                previous.invalidate()
            fallback = getattr(self, "_core_environment_fallback", None)
            if fallback is None or self._core is None:
                return
            try:
                fallback.tick(getattr(self._core, "environment_reporter_connected", False))
            except Exception:
                legacy.log_status_bar(f"core: native environment fallback failed: {traceback.format_exc(limit=3)}")
            if not fallback.reported and fallback.native is None:
                delay = max(0.001, fallback.ready_at - time.monotonic())
                self._core_workspace_retry_timer = _schedule_timer(delay, self, "coreWorkspaceFallback:", False)

        def _core_arm_visual_expiry(self) -> None:
            deadlines = [preview.until_monotonic for preview in self._core_previews.values()]
            deadlines.extend(self._core_finite_cue_end.values())
            layer = getattr(self, "_ambient_screen_bar_layer_until", None)
            if layer is not None:
                deadlines.append(layer)
            soonest = min(deadlines, default=None)
            if soonest == self._core_visual_expiry_at:
                return
            if self._core_visual_expiry_timer is not None:
                self._core_visual_expiry_timer.invalidate()
                self._core_visual_expiry_timer = None
            self._core_visual_expiry_at = soonest
            if soonest is not None:
                self._core_visual_expiry_timer = _schedule_timer(
                    max(0.0, soonest - time.monotonic()), self, "coreVisualExpiry:", False,
                )

        def coreVisualExpiry_(self, _timer):
            self._core_visual_expiry_timer = None
            self._core_visual_expiry_at = None
            now = time.monotonic()
            expired = [name for name, preview in self._core_previews.items() if preview.until_monotonic <= now]
            for name in expired:
                self._core_previews.pop(name, None)
            if self._core_repaint_finished_cues(now):
                expired.append("finite-cue")
            try:
                if expired:
                    repaint(self)
                    self._core_publish_lights()
            finally:
                self._core_arm_visual_expiry()

        def _core_arm_linked_sync(self, link) -> bool:
            from . import core_power

            active = (
                link.get("role") == "extend"
                and link.get("state") in {"linked", "failed"}
                and self._core_linked.epoch is not None
                and core_power.lid_closed(self) is not True
                and bool(getattr(self.settings, "linked_dot_clock_correction", True))
            )
            if active and self._core_linked_sync_timer is None:
                self._core_linked_sync_timer = _schedule_timer(
                    LINKED_SYNC_TICK_SECONDS, self, "coreLinkedSyncTick:", True,
                )
            if active:
                return False
            if self._core_linked_sync_timer is not None:
                self._core_linked_sync_timer.invalidate()
                self._core_linked_sync_timer = None
            had_reading = self._core_linked.phase_error_ms is not None
            self._core_linked.phase_error_ms = None
            if "phase_error_ms" in link:
                link["phase_error_ms"] = None
            return had_reading

        def coreLinkedSyncTick_(self, _timer):
            try:
                self._core_linked_sync_tick(time.monotonic())
            except Exception:
                legacy.log_status_bar(f"core: linked sync tick failed: {traceback.format_exc(limit=3)}")

        def coreDeckProbeTick_(self, _timer):
            self._core_deck_timer = None
            if not self._core_deck_integration()[0]:
                return
            now = time.monotonic()
            try:
                if now - self._core_deck_probe_at >= DECK_PROBE_SECONDS:
                    self._core_deck_probe_now()
            finally:
                remaining = self._core_deck_probe_at + DECK_PROBE_SECONDS - now
                self._core_deck_timer = _schedule_timer(
                    remaining if remaining > 0 else DECK_PROBE_SECONDS, self, "coreDeckProbeTick:", False,
                )

        def coreSettingsChanged_(self, _payload):
            watcher = self._core_settings_watcher
            if watcher is not None and watcher.changed():
                self.coreSettingsRecovery_(None)

        def coreSettingsRecovery_(self, _timer):
            try:
                self._core_seal_watch()
            except Exception:
                legacy.log_status_bar(f"core: settings seal watch failed: {traceback.format_exc(limit=3)}")

        def _core_seal_watch(self) -> None:
            """Look at settings.json when its size or time changed, so a protected
            value edited by hand is noticed (and written over) within a second
            instead of at the next save, and tell the app when the seal's news
            changes."""
            seal = self._core_seal
            if seal is None:
                return
            from . import settings as settings_module
            from .settings_seal import SealState

            companions = getattr(self, "_core_companions", None)
            if companions is not None:
                companions.inspect_all()
                _sync_companion_ledger(self)

            if seal.state is not SealState.UNAVAILABLE:
                signature = settings_module._file_signature(seal.path)
                if signature != self._core_seal_signature:
                    self._core_seal_signature = signature
                    try:
                        document, _digest = settings_module._read_document(seal.path)
                    except Exception:
                        document = None
                    if document is not None:
                        seal.inspect(document)
                    if seal.needs_rewrite() and seal.state is SealState.SEALED:
                        if self._core_settings_conflict is None:
                            self._core_settings_conflict = "a protected setting changed outside JR-Bar"
                        self._core_adopt_settings_from_disk()
                        if self._core_settings_dirty:
                            self._core_save_settings_soon()
            if seal.revision != self._core_seal_revision:
                self._core_seal_revision = seal.revision
                self._core_publish_settings()

        def _core_repaint_finished_cues(self, now: float) -> bool:
            """True when a bounded cue just ended and the device needs the
            live status program back.

            The write path dedupes on what it last wrote, so a device that
            has finished a cue and is sitting on its last frame looks
            up-to-date to the deduper -- the identity has to be cleared or the
            refresh below writes nothing at all.
            """
            done = [
                device_id
                for device_id, deadline in self._core_finite_cue_end.items()
                if deadline <= now
            ]
            screen_layer_end = getattr(self, "_ambient_screen_bar_layer_until", None)
            if screen_layer_end is not None and screen_layer_end <= now:
                self._ambient_screen_bar_layer_until = None
                done.append(legacy.VIRTUAL_DEVICE_ID)
            for device_id in done:
                self._core_finite_cue_end.pop(device_id, None)
                controller = self.agent_led_controllers_by_device.get(device_id)
                if controller is None:
                    continue
                controller.last_program_identity = None
                controller.last_attempt_monotonic = 0.0
            return bool(done)

        def corePublishState_(self, _payload):
            self._core_publish_state()

        def coreClientsChanged_(self, count):
            try:
                clients = int(count)
            except (TypeError, ValueError):
                clients = 0
            self.coreWorkspaceFallback_(None)
            if clients == 0:
                # The app went away: from here on, what happens is "while you
                # were away" until it comes back and looks.
                self.mark_activity_seen_now()
            else:
                self._core_publish_state()
                self._core_publish_lights()

        # -- surfaces this controller never has --------------------------------

        def set_settings_message(self, message: str) -> None:
            if isinstance(message, str) and message:
                legacy.log_status_bar(f"core: {message}")

        def _deliver_semantic_notification(self, event_key, interruption_class, **kwargs) -> bool:
            # Banners are the app's: the ledger and ask events carry the facts.
            return False

        def hooksUpdated_(self, payload):
            self.hooks_update_in_flight = False
            if not payload.get("ok"):
                legacy.log_status_bar(f"core: hooks failed: {payload.get('error')}")
                return
            self.refresh_intake_report(force=True)
            self.reload_monitor()
            repaint(self)

        # -- emission seams ----------------------------------------------------

        def _core_recover_quiet_inputs(self) -> bool:
            """Refresh independent inputs when the full projection has no clock edge."""
            snapshot = self.last_snapshot
            usage = getattr(self, "provider_usage_state", None)
            if (
                snapshot is None
                or snapshot.statuses
                or snapshot.stale_statuses
                # Rows not yet checked against a full rebuild get their check,
                # even when they say there is nothing to show.
                or getattr(getattr(self, "monitor", None), "roster_unchecked", False)
                or self._lid_observation_has_power_demand()
                or self.closed_lid_awake.active()
                or self._core_time_driven_state_live()
                or self.settings.remote_peers.publish_enabled
                or self.settings.rainstick_idle_enabled
                or self.settings.milestone_odometer_enabled
                or any(row.lanes for row in getattr(usage, "snapshots", ()))
            ):
                return False
            prior_intake = self.current_intake_report
            prior_dnd = self.current_dnd_projection()
            self.ingest_transcript_fallback()
            self._request_t3_snapshot()
            self.read_battery_snapshot()
            self._refresh_dnd_environment("handle_environment_refresh")
            intake = self.refresh_intake_report()
            return intake == prior_intake and self.current_dnd_projection() == prior_dnd

        def refresh_(self, sender):
            if scene_leases.leases(self).expire():
                self._core_publish_settings()
            previous_asks = self._core_prev_asks
            previous_devices = self._core_prev_devices
            if self._core_settings_conflict is not None:
                self._core_adopt_settings_from_disk()
            if self._core_settings_dirty and not self._core_settings_write_queued():
                # The last settings write failed: the retry belongs on
                # the writer too, not as an fsync on the run loop.
                self._core_save_settings_soon()
            try:
                # "Update available" is opt in: free while the setting is off.
                _provider_updates_of(self).tick()
            except Exception as exc:
                legacy.log_status_bar(f"core: update check failed: {exc.__class__.__name__}")
            # Forget a departed strip BEFORE the legacy refresh plans the
            # Dot's next write: the disconnecting refresh itself would
            # otherwise still submit the ghost program it is reacting to.
            try:
                self._core_note_device_inventory(
                    [
                        d
                        for d in self.status_bar_devices(remember=False)
                        if d.device_id != legacy.VIRTUAL_DEVICE_ID
                    ],
                    (),
                )
            except Exception as exc:
                # A failure here is the linked-Dot ghost-write fix failing,
                # not noise: name it in the log.
                legacy.log_status_bar(f"core: inventory note failed: {exc.__class__.__name__}: {exc}")
            # Everything the legacy refresh publishes mid-pipeline (the
            # virtual-device sync, the DND callback, escalation) defers to
            # the two builds at the tail: one state build, one lights
            # build, per admitted tick.
            self._core_in_refresh = True
            try:
                result = super().refresh_(sender)
            finally:
                self._core_in_refresh = False
            self._core_capture_outcomes()
            if getattr(self, "_core", None) is None:
                return result
            if self._core_gap is not None:
                self._core_gap.touch(time.time())
            self._core_reconcile_liveness_deadline()
            operator_for_asks = getattr(self, "current_operator_state", None)
            asks = {
                status.agent_id: (status, _ask_event_identity(status, operator_for_asks))
                for status in self._core_ask_statuses()
            }
            reopened = []
            if previous_asks is not None:
                operator = getattr(self, "current_operator_state", None)
                retained = frozenset(r.key for r in getattr(operator, "requests", ()) if r.phase.value != "resolved")
                for kind, agent_id, status, identity in _diff_ask_episodes(
                    previous_asks, asks, retained=retained,
                ):
                    fields = dict(
                        session=agent_id,
                        provider=status.provider,
                        label=self._core_label(status),
                        detail=(
                            status.message or status.tool_name
                            if kind == "ask_opened"
                            else None
                        ),
                        request=identity,
                    )
                    prior = previous_asks.get(agent_id)
                    if kind == "ask_opened" and prior is not None and getattr(prior[0], "ask_quieted", False):
                        reopened.append(fields)
                    else:
                        self._core_publish_event(kind, **fields)
            self._core_prev_asks = asks
            physical = [
                d
                for d in self.status_bar_devices(remember=False)
                if d.device_id != legacy.VIRTUAL_DEVICE_ID
            ]
            if self._core_devices_loading():
                self._core_prev_devices = None
                transitions = []
            else:
                self._core_prev_devices, transitions = device_transitions(previous_devices, physical)
                for kind, name, device_id in transitions:
                    self._core_publish_event(kind, label=name, detail=device_id)
            self._core_note_device_inventory(physical, transitions)
            if (
                not getattr(self, "_production_last_refresh_admitted", True)
                and asks.keys() == (previous_asks or {}).keys()
                and not transitions
                and not self._core_time_driven_state_live()
            ):
                # Admission found nothing changed and no ask or device moved:
                # the documents would rebuild to what was last sent. The 15 s
                # heartbeat refresh still publishes whatever time moved.
                return result
            self._core_publish_state()
            for fields in reopened:
                self._core_publish_event("ask_opened", **fields)
            self._core_publish_lights()
            return result

        def _core_capture_outcomes(self) -> None:
            """Offer the refreshed snapshot to the outcome record.

            It reads the monitor's own rows, so it does not depend on the
            lights, the odometer or what the person cleared from the panel.
            """
            _outcomes(self).capture(
                self.last_snapshot,
                lambda write: self._persistence_writer.submit("outcomes", write, replace_pending=True),
            )

        def _core_time_driven_state_live(self) -> bool:
            """Clock changes that still owe a state frame after a quiet refresh."""
            if self._core_prev_asks:
                return True
            provider_health_at = getattr(self, "_core_provider_health_at", None)
            if provider_health_at is not None and provider_health_at <= time.time():
                return True
            last_state = (getattr(self, "_core_documents", None) or {}).get("state") or {}
            providers = (last_state.get("usage") or {}).get("providers", ())
            if providers:
                now = time.time()
                if any(not window["elapsed"] and window["resets_at"] is not None and window["resets_at"] <= now
                       for provider in providers for window in provider["windows"]):
                    return True
            stage = getattr(self, "current_escalation_stage", 0)
            try:
                value = stage() if callable(stage) else int(stage or 0)
            except (TypeError, ValueError):
                value = 0
            return bool(value and value > 0)

        def record_activity_entries(self, entries, *, before_notifying=None, notify_entries=None) -> bool:
            if not super().record_activity_entries(
                entries, before_notifying=before_notifying, notify_entries=notify_entries,
            ):
                return False
            if getattr(self, "_core", None) is None:
                return True
            if notify_entries is not None:
                entries = notify_entries
            for entry in entries or ():
                kind = getattr(getattr(entry, "kind", None), "value", "")
                mapped = {"completed": "completed", "blocked": "failed", "threshold_crossed": "quota_crossed"}.get(kind)
                if mapped is None:
                    continue
                extra: dict[str, Any] = {}
                if mapped == "quota_crossed":
                    extra["instance"] = getattr(entry, "source_instance_id", None)
                if mapped == "completed":
                    # The finish banner's two facts: how long it ran and the
                    # first line of its last message (finish_summary).
                    extra["duration"] = entry.duration_seconds
                    extra["summary"] = (
                        getattr(self, "_completion_summaries", None) or {}
                    ).get(entry.subject_id)
                self._core_publish_event(
                    mapped,
                    session=entry.subject_id,
                    provider=entry.provider,
                    label=entry.label,
                    detail=entry.detail,
                    at=entry.occurred_at_epoch,
                    **extra,
                )

            return True

        def apply_escalation(self, *, allow_refresh: bool = False) -> None:
            previous_stage = getattr(self, "escalation_last_stage", 0)
            previous_chimed = getattr(self, "escalation_chimed", False)
            super().apply_escalation(allow_refresh=allow_refresh)
            if getattr(self, "_core", None) is None:
                return
            stage = getattr(self, "escalation_last_stage", 0)
            chimed_now = getattr(self, "escalation_chimed", False) and not previous_chimed
            if stage != previous_stage or chimed_now:
                oldest = self._core_oldest_ask()
                self._core_publish_event(
                    "escalation_stage",
                    session=oldest.agent_id if oldest is not None else None,
                    provider=oldest.provider if oldest is not None else None,
                    label=self._core_label(oldest) if oldest is not None else None,
                    stage=int(stage),
                    sound="glass" if chimed_now else None,
                )
                self._core_publish_state()

        def _dnd_projection_changed(self, projection) -> None:
            super()._dnd_projection_changed(projection)
            self._core_sync_focus_watch()
            self._core_publish_state()

        def _core_sync_focus_watch(self) -> None:
            """Watch the Focus files only while a quiet waits on a Focus and
            the person allowed names; the ordinary refresh covers the rest."""
            wanted = (
                self.settings.focus_named_rules_enabled
                and getattr(getattr(self, "dnd_controller", None), "focus_hold", None) is not None
            )
            watcher = self._core_focus_watcher
            if wanted == (watcher is not None):
                return
            if watcher is not None:
                watcher.close()
                self._core_focus_watcher = None
                return
            from .focus_sync import ASSERTIONS_PATH, MODE_CONFIGURATIONS_PATH
            from .settings_watch import SettingsWatcher

            self._core_focus_watcher = SettingsWatcher(
                (ASSERTIONS_PATH, MODE_CONFIGURATIONS_PATH),
                on_change=lambda: self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    "coreFocusFilesChanged:", None, False),
            )
            self._core_focus_watcher.changed()

        def coreFocusFilesChanged_(self, _payload):
            watcher = self._core_focus_watcher
            if watcher is not None and watcher.changed():
                self.dnd_controller.refresh()

        # -- power: the lease, the thermal governor, sleep on release -----------

        def sync_keep_awake(self, mode) -> None:
            """The legacy sync, told first what the holds yield to (the
            sessions a lease waits on, the battery floor, heat, the lid) and
            followed by the power events it recorded (jrbar.core_power)."""
            from . import core_power

            try:
                core_power.before_keep_awake_sync(self)
            except Exception:
                legacy.log_status_bar(f"core: power environment failed: {traceback.format_exc(limit=3)}")
            super().sync_keep_awake(mode)
            try:
                core_power.after_keep_awake_sync(self)
            except Exception:
                legacy.log_status_bar(f"core: power events failed: {traceback.format_exc(limit=3)}")

        def low_power_active(self, battery_snapshot) -> bool:
            """The charge threshold, or the time left: a fast drain at 20% can
            be closer to empty than a slow one at 8% (jrbar.core_power)."""
            if super().low_power_active(battery_snapshot):
                return True
            try:
                from . import core_power

                return core_power.low_battery_by_time_left(self, battery_snapshot)
            except Exception:
                return False

        # -- presence: a call holds the ladder at the light ----------------------

        def current_escalation_stage(self) -> int:
            """The legacy stage, adjusted for whether anyone can see it: held
            at the light on a call, past the invisible menu-bar pulse while the
            screen is locked (jrbar.presence, signals.presence_escalation_stage)."""
            stage = super().current_escalation_stage()
            try:
                from . import core_power

                return core_power.escalation_stage(self, stage)
            except Exception:
                return stage

        def corePresenceExpired_(self, _timer) -> None:
            from . import core_power

            try:
                core_power.presence_expired(self)
            except Exception:
                legacy.log_status_bar(f"core: presence expiry failed: {traceback.format_exc(limit=3)}")

        def sync_virtual_status_device(self, *args, **kwargs) -> None:
            super().sync_virtual_status_device(*args, **kwargs)
            self._core_publish_lights()

        def _core_new_linked_sync(self):
            from .device_clock import DeviceClocks
            from .linked_runtime import LinkedSync

            try:
                path = default_state_dir() / "device-clocks.json"
            except Exception:
                path = None
            return LinkedSync(DeviceClocks(path))

        def _core_note_hardware_write(self, command, result) -> None:
            super()._apply_hardware_write_result(command, result)
            try:
                request = getattr(result, "request", None)
                write = getattr(result, "write", None)
                if request is not None and write is not None and write.changed and write.error is None:
                    # The program's clock starts when the device takes the
                    # bytes -- the write's fsync return -- not when the
                    # worker got round to reporting it after the readback.
                    started = getattr(write, "applied_at", None)
                    if started is None:
                        started = getattr(result, "completed_at", None)
                    anchor = mono_to_epoch(started)
                    if anchor is not None:
                        self._core_hardware_anchor[request.device.device_id] = anchor
                    self._core_linked_note_strip_start(request, write, started, anchor)
                if request is not None and write is not None and write.error is None:
                    from .led_status import (
                        finite_cue_duration_ms,
                        led_count_for_target,
                    )

                    if write.changed and write.program:
                        # A bounded cue on EITHER device: note when it stops.
                        # The Pro was found dark after a `repeat 8` completion
                        # flourish, and the Dot holding one lit LED after the
                        # same cue, because nothing re-armed the live program
                        # (2026-09-10).
                        span = finite_cue_duration_ms(write.program)
                        if span:
                            self._core_finite_cue_end[request.device.device_id] = (
                                time.monotonic() + span / 1000.0
                            )
                        else:
                            self._core_finite_cue_end.pop(request.device.device_id, None)

                    controller = self.agent_led_controllers_by_device.get(request.device.device_id)
                    layer_end = getattr(controller, "ambient_layer_until", None)
                    if layer_end is not None:
                        self._core_finite_cue_end[request.device.device_id] = layer_end

                    if led_count_for_target(request.device.target) != 2 and write.program:
                        # The strip's latest program is what a linked Dot
                        # replays, whichever path asks to write the Dot next.
                        # Its LED COUNT rides along: a program means nothing
                        # without the device it was rendered for, and the Dot
                        # has to narrow it before it can play it.
                        #
                        # NOMINAL, not the written bytes. The written program
                        # has already been through the strip transfer, and
                        # handing that to the Dot's own controller transfers
                        # it a SECOND time: #D187F5 arrived as #3103FF and
                        # `brightness 131` arrived as `brightness 1`, which
                        # is a Dot the owner reads as broken (2026-09-10).
                        # Only the FOLLOWED strip feeds the Dot: with two
                        # strips mounted, letting the second one's write
                        # overwrite the program would have the Dot extend a
                        # strip the lights document is not calling
                        # ``hardware``.
                        if self._core_is_followed_strip(request.device):
                            self._core_linked_pro_program = (
                                write.nominal_program or write.program,
                                write.state,
                            )
                            self._core_linked_pro_leds = led_count_for_target(request.device.target)
            except Exception:
                pass

        def _core_linked_note_strip_start(self, request, write, started, anchor, *, followed: bool = False) -> None:
            """Record ``A_pro``: the followed strip's current program and the
            moment it started, from the write's I/O timestamp -- reasserts
            included, since a reassert restarts the strip too. A timed Dot
            plays the strip's loop from that same start, so its lights anchor
            is the strip's, not its own write's (jrbar.linked_runtime)."""
            from .led_status import led_count_for_target
            from .linked_runtime import LinkedEpoch

            device = request.device
            leds = led_count_for_target(device.target)
            epoch = self._core_linked.epoch
            if leds == 2:
                if getattr(write, "timed", None) is not None and epoch is not None:
                    # The Dot's program starts ``origin_ms`` into the strip's
                    # lap (a Continue Dot starts between two passes), so the
                    # app plays it from that much after the strip's start --
                    # 413 ms for a comet, 744 for a chase -- whether or not
                    # the batch was a clean coupled pair.
                    origin_s = float(getattr(self, "_core_linked_dot_origin_ms", 0.0) or 0.0) / 1000.0
                    self._core_hardware_anchor[device.device_id] = epoch.anchor_epoch + origin_s
                return
            if started is None or anchor is None or not write.program:
                return
            if not followed and not self._core_is_followed_strip(device):
                return
            self._core_linked.note_epoch(
                LinkedEpoch(anchor=float(started), anchor_epoch=float(anchor), device_id=device.device_id)
            )

        def _core_followed_strip_id(self) -> str | None:
            """The strip a linked Dot follows: the first connected strip in
            inventory order.

            ``status_bar_devices`` sorts connected devices first, then by
            name and mount path, and ``_core_build_lights`` names that same
            first strip the ``hardware`` surface -- so this is the one the
            app already sees as the hardware, and the only one whose writes
            may set the program a linked Dot replays.
            """
            from .led_status import led_count_for_target

            try:
                for device in self.status_bar_devices(remember=False):
                    if device.device_id == legacy.VIRTUAL_DEVICE_ID or not device.connected:
                        continue
                    if led_count_for_target(device.target) != 2:
                        return device.device_id
            except Exception:
                return None
            return None

        def _core_is_followed_strip(self, device) -> bool:
            """Whether this device's writes may set the linked program.

            When the inventory cannot see the writer at all -- a test
            double, or a strip mid-disconnect whose row is already gone --
            there is nothing to follow but the writer itself, so it
            records. A visible inventory that names a different strip
            vetoes the write.
            """
            followed = self._core_followed_strip_id()
            return followed is None or device.device_id == followed

        def _core_linked_pro_desk_program(self, body: str | None) -> str | None:
            """The Pro's program in desk order, for a linked Dot to follow.

            The strip's program is kept as it was written, and a Pro set to
            ``reversed`` wrote it mirrored so its light runs the right way
            on the desk. The Dot narrows whatever it is handed LED by LED,
            so it played that mirror as it stood: a comet the Pro ran left
            to right ran right to left on the Dot. Mirroring it once more
            puts it back the way the person sees it. A Pro that is not
            reversed, or a program with no recorded start to name its strip,
            is handed on as it is.

            Everything after this reads the program in desk order, so
            ``_core_dot_plan`` hands ``plan_dot_surface`` a forward strip:
            Continue's geometry turning a reversed strip's end round as
            well would put the Dot at the far end of the desk.
            """
            if not body:
                return body
            direction = self._core_linked_strip_direction()
            if direction != "reversed":
                return body
            from .motion_shapes import oriented_program

            return oriented_program(
                body,
                led_count=int(getattr(self, "_core_linked_pro_leds", 8) or 8),
                direction=direction,
            )

        def _core_linked_strip_direction(self) -> str:
            """Which way round the strip a linked Dot follows is mounted.

            The strip the sync last recorded a start for names it: the Dot's
            plan runs on the write worker, where the device list (main-thread
            state) is not to be read. Every strip write that feeds the Dot
            records that start before the Dot is planned, so a program with
            no start behind it reads as a forward strip.
            """
            epoch = getattr(getattr(self, "_core_linked", None), "epoch", None)
            return self._core_led_direction(epoch.device_id if epoch is not None else None)

        def _core_held_preview_devices(self) -> frozenset:
            """Device ids a held preview currently owns.

            A three-second ``preview_program`` flash rides out one refresh;
            a ten-minute calibration hold cannot -- every sync would
            overwrite the patch the user is matching by eye. Requests for
            these devices are not built, and an in-flight command that
            predates the hold is refused at the write boundary.
            """
            # .copy(): the hardware-write worker calls this off the main
            # thread while commands insert and pop -- iterating the live
            # dict was a "dictionary changed size" that read as a failed
            # write (2026-09-11 audit).
            return frozenset(
                held_id
                for preview in self._core_previews.copy().values()
                if preview.held
                for held_id in preview.device_ids
            )

        def _core_end_calibration_preview(self, device_id: str, *, refresh: bool = True) -> bool:
            """Drop the held preview(s) a calibration session owns -- the
            device's own and a companion strip's -- and hand the devices
            back to the live render. Idempotent: the sheet calls this on
            Apply, on Cancel AND on disappear, so a second call must be a
            no-op rather than an error.
            """
            # .copy() for the same reason as _core_held_preview_devices:
            # this can run on the write worker while the dict mutates.
            dropped = [
                name
                for name, preview in self._core_previews.copy().items()
                if preview.held
                and (device_id in preview.device_ids or preview.companion_of == device_id)
            ]
            for name in dropped:
                preview = self._core_previews.pop(name)
                for held_id in preview.device_ids:
                    # The deduper believes the preview bytes are what is
                    # playing; clear the identity so the refresh writes the
                    # live program even when it is byte-identical to what
                    # the preview left on the device.
                    controller = self.agent_led_controllers_by_device.get(held_id)
                    if controller is not None:
                        controller.last_program_identity = None
                        controller.last_attempt_monotonic = 0.0
            if not dropped:
                return False
            if refresh:
                repaint(self)
            self._core_publish_lights()
            return True

        def rekey_led_controllers_for_device(self, old_id: str, new_id: str) -> None:
            super().rekey_led_controllers_for_device(old_id, new_id)
            for entries in (self._core_hardware_anchor, self._core_write_starts, self._core_device_roots):
                if old_id in entries:
                    entries[new_id] = entries.pop(old_id)
            for preview in self._core_previews.values():
                preview.device_ids = tuple(new_id if value == old_id else value for value in preview.device_ids)
                if preview.companion_of == old_id:
                    preview.companion_of = new_id

        def _core_note_device_inventory(self, devices, transitions) -> None:
            """Forget what departed hardware was playing.

            ``_core_linked_pro_program`` was set on every followed-strip
            write and never cleared, so a linked ``extend`` Dot kept
            looping the unplugged strip's last program forever -- the Dot
            looked busy beside a desk with no strip on it. A departure
            drops the device's write anchor, and the last strip leaving
            drops everything the link had claimed: the replayed program,
            the measured skew, the pair's clean-write record and its last
            error. The Dot's dedupe identity is cleared with them, or its
            next own-display request looks "already written" against the
            program it is no longer supposed to play.
            """
            from .led_status import (
                invalidate_led_count_cache,
                led_count_for_target,
            )

            # Remember each connected device's volume so a disconnect can
            # drop its memoized STATUS.TXT answer -- a different device
            # remounting at the same root is re-read, not trusted.
            for device in devices:
                target = getattr(device, "target", None)
                if getattr(device, "connected", False) and target is not None:
                    self._core_device_roots[device.device_id] = Path(target).parent

            for kind, _name, device_id in transitions:
                if kind == "device_disconnected":
                    root = self._core_device_roots.pop(device_id, None)
                    if root is not None:
                        invalidate_led_count_cache(root)
                    self._core_hardware_anchor.pop(device_id, None)
                    # A held calibration preview outlives its device by
                    # minutes; left in place it would keep claiming the
                    # surface -- and suppressing live writes -- if the
                    # hardware came back inside the hold window, and a
                    # departed Dot would leave its companion strip stuck
                    # on the patch. refresh=False: the caller IS a refresh.
                    self._core_end_calibration_preview(device_id, refresh=False)
            try:
                strip_present = any(
                    bool(getattr(device, "connected", False))
                    and led_count_for_target(device.target) != 2
                    for device in devices
                )
            except Exception:
                return
            if strip_present:
                return
            if (
                self._core_linked_pro_program is None
                and self._core_linked_skew_ms is None
                and not self._core_linked_pair_ok
                and self._core_linked_dot_error is None
                and self._core_linked.epoch is None
            ):
                # Nothing linked was ever claimed: resetting the Dot's
                # dedupe identity anyway would force a rewrite every
                # refresh the strip stays unplugged.
                return
            self._core_linked_pro_program = None
            self._core_linked_pro_leds = 8
            self._core_linked_skew_ms = None
            self._core_linked_skew_at = None
            self._core_linked_dot_origin_ms = 0.0
            self._core_linked_pair_ok = False
            self._core_linked_dot_error = None
            self._core_linked.forget()
            for device in devices:
                try:
                    if not device.connected or led_count_for_target(device.target) != 2:
                        continue
                except Exception:
                    continue
                controller = self.agent_led_controllers_by_device.get(device.device_id)
                if controller is None:
                    continue
                controller.last_program_identity = None
                controller.last_attempt_monotonic = 0.0

        # -- what the Dot is FOR (jrbar.dot_role) ------------------------------

        def _core_dot_beacon_facts(self):
            """Whether a person is needed right now, for the ``asks`` role.

            The published ``state`` document already counts exactly this,
            past stale rows and cleared receipts, and the app reads the same
            numbers -- so the Dot and the Agent Browser can never disagree
            about whether anybody is waiting.
            """
            from .dot_role import DotBeaconFacts

            with self._core_lock:
                aggregate = (self._core_documents.get("state") or {}).get("aggregate") or {}
            try:
                stage = int(self.current_escalation_stage())
            except Exception:
                stage = 0
            try:
                failure_active = self.active_failure_signal() is not None
            except Exception:
                failure_active = False
            mode = str(aggregate.get("mode") or "")
            # ``needs_you`` counts answerable asks; ``mode`` is the whole
            # fleet's headline and says "needs_you" for a session that is
            # merely waiting on input with no ask row to answer. Either is a
            # person being needed, which is the only question this surface
            # exists to answer, so a headline with no countable ask still
            # lights the beacon.
            asks = int(aggregate.get("needs_you") or 0)
            from . import core_power

            return DotBeaconFacts(
                ask_count=max(asks, 1 if mode == "needs_you" else 0),
                blocked=bool(aggregate.get("failed") or 0) or mode == "failed",
                failure_active=failure_active,
                capacity_active=(
                    self.settings.quota_alerts_enabled
                    and time.monotonic() < getattr(self, "_capacity_notice_until", 0.0)
                    and not self.quiet_active()
                ),
                unseen_completions=int(aggregate.get("ready") or 0),
                escalation_stage=stage,
                # The ``call`` role's busylight, and the shut lid that turns
                # an ``extend`` Dot into the asks beacon (jrbar.dot_role).
                on_call=core_power.on_call(self),
                in_meeting=core_power.in_meeting(self),
                lid_closed=core_power.lid_closed(self) is True,
                lights_off=self.current_dnd_projection().lights_off,
            )

        def _core_dot_plan(
            self, controller=None, program: str | None = None, device=None, *, describe_only: bool = False
        ):
            """The role's whole answer for the Dot, or ``None`` to fall through.

            ``None`` means ``status`` (or ``extend`` with nothing to extend):
            the Dot renders its own two-LED semantic display
            (``dot_binary_heartbeat`` through the ambient dispatch) exactly
            as an unlinked Dot always has.

            ``controller`` is optional because the ``lights`` frame wants the
            role and the ``why`` without wanting a brightness line; it also
            passes ``describe_only``, so an ``extend`` Dot's program is not
            worked out on the main thread every frame.

            Brightness: with ``linked_follow_brightness`` (the default) the
            Dot takes the STRIP's policy -- the brightness lines already in
            the strip's nominal program -- times ``linked_dot_scale`` in
            light, capped only by the Dot's own manual brightness. Its own
            auto-brightness is ignored: it used to cap the Dot below the
            strip ("100%" read dimmer) and restart it on every auto step.
            Off, the Dot's own policy (auto included) is the cap instead.
            """
            from . import core_power
            from .dot_role import DotRole, normalize_dot_role, plan_dot_surface
            from .led_status import normalize_brightness

            if not bool(getattr(self.settings, "devices_linked", True)):
                return None
            role = normalize_dot_role(getattr(self.settings, "dot_role", None))
            strip = getattr(self, "_core_linked_pro_program", None)
            body = program if program is not None else (strip[0] if strip else None)
            body = self._core_linked_pro_desk_program(body)
            brightness = None
            extend_scale = None
            finalize = None
            follow = bool(getattr(self.settings, "linked_follow_brightness", True))
            if controller is not None:
                own = normalize_brightness(getattr(controller, "brightness", 255))
                manual = own
                if device is not None:
                    try:
                        manual = normalize_brightness(self.settings.brightness_for_device(device.device_id))
                    except Exception:
                        manual = own
                extend = role == DotRole.EXTEND.value and core_power.lid_closed(self) is not True
                if extend:
                    # Exactly one place applies ``linked_dot_scale``, and it
                    # applies it to LIGHT, line by line on the strip's own
                    # brightness policy (``scale_program_brightness``). A
                    # code-domain multiply looks like a ratio and is not one:
                    # 0.3 landed as 6.7% of the strip's light.
                    extend_scale = float(getattr(self.settings, "linked_dot_scale", 0.3))
                    brightness = manual if follow else own
                else:
                    # ``asks`` is not a continuation of anything and is not
                    # scaled at all -- an attention beacon dimmed to a third
                    # is a beacon nobody notices. Following, it takes the
                    # strip's policy (its brightness line) as its level.
                    strip_level = min(
                        (
                            int(parts[1])
                            for parts in (line.strip().split() for line in (body or "").splitlines())
                            if len(parts) == 2 and parts[0] == "brightness" and parts[1].isdigit()
                        ),
                        default=255,
                    )
                    brightness = min(strip_level, manual) if follow else min(strip_level, own)
                transfer = getattr(controller, "_for_strip", None)
                finalize = transfer if callable(transfer) else None
            # Each device's own mounting (``DeviceDisplaySetting.led_direction``).
            # The Dot's own says which of its LEDs is nearest the strip. The
            # followed strip's was spent above: ``body`` is already in desk
            # order (``_core_linked_pro_desk_program``), so Continue reads it
            # as a forward strip and joins it at the end the Dot sits by.
            led_direction = self._core_led_direction(device.device_id if device is not None else None)
            strip_direction = "forward"
            return plan_dot_surface(
                role=getattr(self.settings, "dot_role", None),
                semantic=getattr(getattr(self, "_current_resolved_glance", None), "semantic", None),
                facts=self._core_dot_beacon_facts(),
                strip_program=body,
                strip_led_count=int(getattr(self, "_core_linked_pro_leds", 8) or 8),
                brightness=brightness,
                extend_light_scale=extend_scale,
                finalize=finalize,
                extend_style=str(getattr(self.settings, "dot_extend_style", "continue")),
                extend_side=str(getattr(self.settings, "dot_extend_side", "after_last")),
                led_direction=led_direction,
                include_completions=bool(
                    getattr(self.settings, "dot_role_include_completions", False)
                ),
                describe_only=describe_only,
                strip_direction=strip_direction,
            )

        def _core_led_direction(self, device_id: str | None) -> str:
            """``forward`` or ``reversed``: which way round a device is
            mounted, from the one schema (``DeviceDisplaySetting.led_direction``
            through ``AgentMonitorSettings.device_led_direction``), and
            ``forward`` for a device with no row or settings without one."""
            if device_id is None:
                return "forward"
            from .motion_shapes import normalize_led_direction

            reader = getattr(self.settings, "device_led_direction", None)
            try:
                value = reader(device_id) if callable(reader) else "forward"
            except Exception:
                value = "forward"
            return normalize_led_direction(value)

        def _core_linked_dot_follows(self, request) -> bool:
            """True when this request targets the Dot and its role says the
            daemon, not the Dot's own display path, decides what it shows.

            The role is the authority, and it outranks a per-device display
            kind: an ``extend`` or ``asks`` Dot that still carries a stale
            ``quota_runway`` from before roles existed follows its role.
            ``asks`` needs no strip at all -- an attention beacon is not a
            continuation of anything.
            """
            from .dot_role import DotRole, normalize_dot_role
            from .led_status import led_count_for_target

            role = normalize_dot_role(getattr(self.settings, "dot_role", None))
            if role == DotRole.STATUS.value:
                return False
            if not bool(getattr(self.settings, "devices_linked", True)):
                return False
            if role == DotRole.EXTEND.value and getattr(self, "_core_linked_pro_program", None) is None:
                return False
            try:
                if led_count_for_target(request.device.target) != 2:
                    return False
            except Exception:
                return False
            identity = str(getattr(request, "coalesce_identity", "") or "")
            # Previews the operator asked for (calibration, Effect Studio)
            # still reach the Dot; ambient candidates and ordinary renders
            # do not: the role owns this surface.
            return identity in ("", "latest") or identity.startswith("ambient-")

        def _sync_hardware_device(self, request):
            from .linked_check import CHECK_REANCHOR_IDENTITY

            if str(getattr(request, "coalesce_identity", "") or "") == CHECK_REANCHOR_IDENTITY:
                return self._core_linked_check_reanchor(request)
            if request.device.device_id in self._core_held_preview_devices():
                # A re-anchor this command was queued for is spent here: left
                # pending, the next unrelated Dot write took it and was
                # logged (and counted) as a re-sync.
                self._core_linked_drop_force(request)
                # A request queued before the hold began, or one that
                # slipped past the build-time skip: the held patch is the
                # truth on this device until the sheet ends it. Reporting
                # an unchanged write keeps the result pipeline honest
                # without repainting over the preview.
                return legacy.HardwareWriteResult(
                    request=request,
                    write=legacy.LedStatusWrite(
                        state=legacy.LedDisplayState.IDLE,
                        target=getattr(request.device, "target", None),
                        program="",
                        changed=False,
                    ),
                    label=f"{request.device.name} Calibration preview",
                    agent_display_rendered=False,
                    completed_at=self._runtime_worker_monotonic(),
                )
            if self._core_linked_dot_follows(request):
                if str(getattr(request, "coalesce_identity", "") or "latest") in ("", "latest"):
                    self._core_linked_last_dot_request = request
                controller = self.agent_controller_for_device(request.device)
                plan = self._core_dot_plan(controller, device=request.device)
                if plan is not None:
                    strip = getattr(self, "_core_linked_pro_program", None)
                    state = strip[1] if strip else legacy.LedDisplayState.IDLE
                    write = self._core_linked_write_dot(controller, plan, request.device, state)
                    return legacy.HardwareWriteResult(
                        request=request,
                        write=write,
                        label=f"{request.device.name} {plan.role}",
                        agent_display_rendered=True,
                        completed_at=self._runtime_worker_monotonic(),
                    )
                # The role claimed this surface and then could not plan it,
                # so the Dot is about to render something from a completely
                # different vocabulary (its own binary heartbeat) while the
                # protocol still says `role: extend`. That disagreement is
                # exactly what made the 2026-09-10 defect so hard to place;
                # it is worth a line in the flight recorder every time.
                reason = str(getattr(request, "coalesce_identity", "") or "latest")
                if reason != getattr(self, "_core_dot_plan_gap_logged", None):
                    self._core_dot_plan_gap_logged = reason
                    legacy.log_status_bar(
                        f"core: dot role could not plan ({reason}); falling through"
                    )
            # Not the linked write path (no role drives it, or the role
            # could not plan): a queued re-anchor is spent here too.
            self._core_linked_drop_force(request)
            return super()._sync_hardware_device(request)

        def _core_linked_check_reanchor(self, request):
            """The closed loop's re-anchor while Check sync holds the Dot, on
            the write worker. The hold keeps every other write off the Dot,
            so this one is the check's own: the flash, re-phased from the
            strip's start. A check that ended before the worker got here has
            already put the live program back, so the re-anchor is spent."""
            from .linked_check import reanchor_during_check

            link = self._core_linked
            write = None
            if link.check_until is not None and time.monotonic() < link.check_until:
                write = reanchor_during_check(self, request.device)
            if write is None:
                self._core_linked_drop_force(request)
                write = legacy.LedStatusWrite(
                    state=legacy.LedDisplayState.IDLE,
                    target=getattr(request.device, "target", None),
                    program="",
                    changed=False,
                )
            return legacy.HardwareWriteResult(
                request=request,
                write=write,
                label=f"{request.device.name} sync check",
                agent_display_rendered=False,
                completed_at=self._runtime_worker_monotonic(),
            )

        # -- linked Pro + Dot writes -------------------------------------------

        def _core_linked_write_dot(self, controller, plan, device, state, *, force: bool = False, reason: str = "dot"):
            """Write the Dot's plan, timed from the strip's recorded start.

            An ``extend`` plan is rotated to the phase the strip is on at the
            moment the Dot will parse it and retimed for the Dot's own clock,
            at the write boundary (``linked_sync.apply_device_timing``) --
            so EVERY Dot write is phase-correct by construction, coupled or
            alone, reassert or brightness change. Its dedupe token leaves the
            rotation out (the rotation changes every millisecond; the
            program does not) and carries the strip's start instead, so a
            strip restart always rewrites the Dot and nothing else does.
            A Dot write the closed loop asked for (``take_force``) or that
            rides on a strip restart (``force``) bypasses the deduper."""
            from .dot_role import DotRole
            from .linked_runtime import trim_setting
            from .linked_sync import DeviceTiming

            link = self._core_linked
            pending = link.take_force()
            if pending is not None:
                force, reason = True, pending
            epoch = link.epoch
            self._core_linked_dot_plan_seen = getattr(plan, "rung", None)
            timed = plan.role == DotRole.EXTEND.value and plan.timed and epoch is not None
            # Where the Dot's program starts in the strip's lap: the lights
            # frame plays it from the strip's start plus this, as the Dot does.
            self._core_linked_dot_origin_ms = (
                float(getattr(plan, "origin_ms", 0.0) or 0.0) if timed else 0.0
            )
            if not timed:
                if force:
                    return controller.sync_program(
                        plan.program, state, force=True, hold_visible=False
                    )
                return controller.sync_program(plan.program, state, hold_visible=False)
            correction = bool(getattr(self.settings, "linked_dot_clock_correction", True))
            drifted = link.current_error(link.now())
            rate = link.rate_for_write(device.device_id, correction=correction, commit=force)
            trim = trim_setting(self.settings)
            # The program starts ``origin_ms`` into the strip's lap (a
            # ``continue`` Dot starts between two passes), so the rotation
            # the phase asks for is that much shorter.
            phase_trim = trim - float(getattr(plan, "origin_ms", 0.0) or 0.0)
            # The Dot's own transfer (its calibration gains and resting glow)
            # changes the bytes without changing the plan, so it is part of
            # the identity: a calibration applied to a linked Dot used to be
            # deduped away until something else rewrote it.
            token = (
                "linked",
                plan.role,
                plan.program,
                round(epoch.anchor, 6),
                rate,
                trim,
                tuple(getattr(controller, "channel_gains", ()) or ()),
                float(getattr(controller, "resting_glow", 0.0) or 0.0),
            )
            write = controller.sync_program(
                plan.program,
                state,
                dedupe_token=token,
                force=force,
                trim_on_reassert=False,
                timing=DeviceTiming(anchor=epoch.anchor, rate=rate, trim_ms=phase_trim),
                hold_visible=False,
            )
            if getattr(write, "changed", False) and getattr(write, "error", None) is None:
                # No read of the Dot's clock here: this is the write worker,
                # which carries the strip too, and a stalled Dot read held
                # the strip's next command for half a second. The loop's
                # next 20 s read carries the clock back to this write.
                link.note_dot_write(
                    dot_id=device.device_id,
                    write=write,
                    epoch=epoch,
                    trim_ms=phase_trim,
                    reason=reason,
                )
                if reason in ("reanchor", "blind"):
                    # One line per Dot-only re-anchor, for the log classifier:
                    # at most one every 20 s, and never a strip write.
                    error_words = "unmeasured" if drifted is None else f"{drifted:.0f} ms"
                    legacy.log_status_bar(
                        f"linked sync: re-anchor (error {error_words}, rate {rate:.4f}x, "
                        f"{reason}, {getattr(write.timed, 'rotation', '?')})"
                    )
            return write

        def _core_linked_dot_device(self):
            """The connected Dot, when there is exactly the one to link."""
            from .led_status import led_count_for_target

            try:
                dots = [
                    device
                    for device in self.status_bar_devices(remember=False)
                    if device.connected
                    and device.device_id != legacy.VIRTUAL_DEVICE_ID
                    and led_count_for_target(device.target) == 2
                ]
            except Exception:
                return None
            return dots[0] if len(dots) == 1 else None

        def _core_linked_extend_active(self) -> bool:
            from . import core_power
            from .dot_role import DotRole, normalize_dot_role

            return (
                bool(getattr(self.settings, "devices_linked", True))
                # Nothing to keep in step while quiet holds the pair dark.
                and not self.current_dnd_projection().lights_off
                and normalize_dot_role(getattr(self.settings, "dot_role", None)) == DotRole.EXTEND.value
                and core_power.lid_closed(self) is not True
                and self._core_linked.epoch is not None
                and self._core_linked_dot_device() is not None
            )

        def _core_linked_request_dot_write(self, reason: str, *, check: bool = False) -> bool:
            """Queue a Dot-only write that bypasses the deduper: the strip
            restarted without the Dot in the same batch, or the closed loop
            wants a re-anchor. The Dot's own last request is reused when it
            is still for this Dot, so nothing about it is invented.

            ``check``: the re-anchor is for a running Check sync, which holds
            the Dot, so the request is marked for the check's own write
            (``_core_linked_check_reanchor``) -- still on the write worker,
            never the main thread: a Dot's USB write has stalled for more
            than two seconds."""
            from dataclasses import replace

            from .linked_check import CHECK_REANCHOR_IDENTITY
            from .models import AgentMode

            dot = self._core_linked_dot_device()
            if dot is None or not getattr(self, "_hardware_write_active", False):
                return False
            request = self._core_linked_last_dot_request
            if request is None or request.device.device_id != dot.device_id:
                try:
                    request = legacy.HardwareWriteRequest(dot, AgentMode.IDLE_READY, None, (), None, 0.0)
                except Exception:
                    return False
            if check:
                request = replace(request, coalesce_identity=CHECK_REANCHOR_IDENTITY)
            self._core_linked.request_force(reason)
            try:
                self._hardware_write_worker.submit(self._hardware_write_command(request, time.monotonic()))
            except Exception:
                return False
            return True

        def _core_linked_drop_force(self, request) -> None:
            """A Dot command that will not reach the linked write path spends
            any re-anchor that was queued for the Dot."""
            from .led_status import led_count_for_target

            try:
                if led_count_for_target(request.device.target) != 2:
                    return
            except Exception:
                return
            self._core_linked.take_force()

        def _core_linked_sync_tick(self, now: float) -> None:
            """The closed loop, once a second while the pair needs sync:
            every 20 s a fresh read of the Dot's ``ticks`` (off the main
            thread), the predicted phase error from it, and a Dot-only
            re-anchor when that error is past the tolerance -- at most one
            every 20 s. The strip is never rewritten for sync."""
            link = self._core_linked
            if not self._core_linked_extend_active():
                link.phase_error_ms = None
                return
            if not bool(getattr(self.settings, "linked_dot_clock_correction", True)):
                return
            dot = self._core_linked_dot_device()
            if dot is None:
                return
            link.consume()
            if link.read_due(now):
                link.start_read(dot.device_id, Path(dot.target).parent)
            from .linked_runtime import readout_mark

            tolerance = getattr(self.settings, "linked_sync_tolerance_ms", 40.0)
            if readout_mark(link.current_error(now), tolerance) != getattr(self, "_core_linked_sent_mark", None):
                # The readout ("Within N ms", "Re-syncing") moved: a fresh
                # read landed or the drift carried the error a step on.
                self._core_publish_lights(force=True)
            reason = link.due(
                tolerance_ms=tolerance,
                now=now,
                dot_id=dot.device_id,
            )
            if reason is None:
                return
            link.note_reanchor_requested(now)
            if link.check_until is not None and now < link.check_until:
                # A drift re-anchor during a check is the check's own write,
                # not a counted re-sync; a blind one still counts.
                self._core_linked_request_dot_write("check" if reason == "reanchor" else reason, check=True)
                return
            self._core_linked_request_dot_write(reason)

        def _submit_hardware_write_requests(self, requests, now: float) -> None:
            """With ``devices_linked`` and a Pro plus one Dot mounted, the
            Dot's request rides on the FOLLOWED strip's worker command: the
            worker writes the strip, then the Dot immediately after, from
            the same presentation, relay epoch and anchor, so the two loop
            as one. Other strips in the batch submit on their own --
            coupling them to the Dot's clock would make a second strip's
            write decide what the Dot replays."""
            from .led_status import led_count_for_target

            pro = dot = None
            if bool(getattr(self.settings, "devices_linked", True)) and len(requests) >= 2:
                dots = [r for r in requests if led_count_for_target(r.device.target) == 2]
                followed = self._core_followed_strip_id()
                if followed is not None:
                    strip = next(
                        (r for r in requests if r.device.device_id == followed), None
                    )
                else:
                    # The inventory cannot see the writers (test doubles):
                    # the batch's own order, device_id-sorted upstream, is
                    # the deterministic pick.
                    strips = [
                        r for r in requests if led_count_for_target(r.device.target) != 2
                    ]
                    strip = strips[0] if strips else None
                if strip is not None and len(dots) == 1:
                    pro, dot = strip, dots[0]
            if dot is not None and str(getattr(dot, "coalesce_identity", "") or "latest") in ("", "latest"):
                self._core_linked_last_dot_request = dot
            if pro is None or dot is None:
                self._core_linked_companion = None
                # A batch that did not couple the pair cannot vouch for it:
                # until the next coupled write lands clean, the Dot keeps
                # its own anchor in the lights document.
                self._core_linked_pair_ok = False
                return super()._submit_hardware_write_requests(requests, now)
            command = self._hardware_write_command(pro, now)
            self._core_linked_companion = (command.key, command.generation, dot)
            # The Dot's own pending command (from an unlinked refresh) must
            # not fire a second, skewed write.
            try:
                self._hardware_write_worker.discard_pending_prefix(self._hardware_worker_key(dot.device))
            except Exception:
                pass
            self._hardware_write_worker.submit(command)
            for request in requests:
                if request is not pro and request is not dot:
                    self._hardware_write_worker.submit(self._hardware_write_command(request, now))

        def _execute_hardware_write_command(self, command):
            result = super()._execute_hardware_write_command(command)
            companion = self._core_linked_companion
            if companion is None or companion[0] != command.key or companion[1] != command.generation:
                return result
            dot_request = companion[2]
            if dot_request.device.device_id in self._core_held_preview_devices():
                # The Dot went under a held calibration preview after this
                # batch was queued: writing the strip's replay now would
                # paint over the patch mid-match.
                return result
            try:
                dot_result = self._core_linked_dot_write(dot_request, result)
            except Exception as exc:
                self._core_linked_dot_error = f"{exc.__class__.__name__}"
                self._core_linked_pair_ok = False
                legacy.log_status_bar(f"core: linked dot write failed: {exc.__class__.__name__}")
                return result
            dot_command = self._hardware_write_command(dot_request, command.deadline - 1.0)
            self._core_linked_results[command.key] = (dot_command, dot_result)
            return result

        def _core_linked_dot_write(self, dot_request, pro_result):
            """The Dot's program, written in the Pro's own worker command.

            Linked mode means one clock across both devices: the Dot is
            written from the Pro's presentation, immediately after it, so
            the two restart together. What the Dot PLAYS is its role's
            business (``jrbar.dot_role``) -- the strip's animation narrowed
            to two LEDs for ``extend``, the attention beacon for ``asks``.

            It used to be the Pro's exact bytes, on the theory that "the
            firmware ignores per-index colours beyond its LED count" made
            them LEDs 0 and 1 of the same wave. It does ignore them, which
            is the problem: an eight-LED chase whose lit index was anywhere
            but 0 or 1 arrived at the Dot as two black LEDs.
            """
            write = getattr(pro_result, "write", None)
            # The NOMINAL program, never the written bytes: the Dot's own
            # controller runs the strip transfer again on whatever it is
            # handed, so passing already-transferred text decodes the colours
            # and the brightness twice (2026-09-10: `brightness 131` reached
            # the hardware as `brightness 1`). And the RUNNING one: after a
            # reassert that is the trimmed variant the strip is looping.
            program = getattr(write, "nominal_program", "") or getattr(write, "program", None)
            if not program or getattr(write, "error", None) is not None:
                # The strip did not restart: the Dot goes through the same
                # planner, phased from the strip's recorded start, and the
                # deduper decides -- never a rotation that assumes a fresh
                # strip start.
                return self._sync_hardware_device(dot_request)
            # The strip just restarted, so the Dot restarts with it whatever
            # its deduper thinks: an unchanged narrowed text used to be
            # skipped, leaving the Dot on the old start (116 strip-only
            # restarts in 8.7 h of one day's log).
            self._core_linked_note_strip_start(
                pro_result.request,
                write,
                getattr(write, "applied_at", None) or getattr(pro_result, "completed_at", None),
                mono_to_epoch(getattr(write, "applied_at", None) or getattr(pro_result, "completed_at", None)),
                followed=True,
            )
            self._core_linked_pro_program = (program, write.state)
            controller = self.agent_controller_for_device(dot_request.device)
            plan = self._core_dot_plan(controller, program, device=dot_request.device)
            if plan is None:
                return self._sync_hardware_device(dot_request)
            dot_write = self._core_linked_write_dot(
                controller, plan, dot_request.device, write.state, force=True, reason="coupled"
            )
            return legacy.HardwareWriteResult(
                request=dot_request,
                write=dot_write,
                label=f"{dot_request.device.name} {plan.role} with {pro_result.request.device.name}",
                agent_display_rendered=True,
                completed_at=self._runtime_worker_monotonic(),
            )

        def _apply_hardware_write_result(self, command, result) -> None:
            self._core_note_hardware_write(command, result)
            companion = self._core_linked_results.pop(getattr(command, "key", ""), None)
            if companion is None:
                self._core_linked_follow_uncoupled_restart(result)
                self._core_publish_lights()
                return
            dot_command, dot_result = companion
            if dot_command.generation != self._hardware_write_generation:
                self._core_publish_lights()
                return
            # The pair's word on this coupled batch: a clean pair clears the
            # last linked-write error. A Dot-side write error is a
            # linked-write failure worth naming; the Pro failing only means
            # this batch did not couple, not that the Dot's own write went
            # wrong.
            dot_error = getattr(dot_result.write, "error", None)
            pro_ok = getattr(result.write, "error", None) is None
            self._core_linked_pair_ok = pro_ok and dot_error is None
            if dot_error is not None:
                self._core_linked_dot_error = str(dot_error)
            elif pro_ok:
                self._core_linked_dot_error = None
            # The gap between the two writes' I/O, kept as a DIAGNOSTIC only.
            # It used to be medianed and baked into the Dot's next program,
            # and each new sample changed the rotation, which rewrote the Dot
            # within a second of every coupled write (79 times in one day's
            # log). The Dot's phase comes from the strip's recorded start now.
            pro_at = getattr(result.write, "applied_at", None) or getattr(result, "completed_at", None)
            dot_at = getattr(dot_result.write, "applied_at", None) or getattr(dot_result, "completed_at", None)
            try:
                skew = float(dot_at) - float(pro_at)
            except Exception:
                skew = None
            if skew is not None and getattr(dot_result.write, "changed", False) and getattr(result.write, "changed", False):
                self._core_linked_skew_ms = round(skew * 1000.0, 1)
                self._core_linked_skew_at = time.time()
                legacy.log_status_bar_debug(f"linked write: dot {self._core_linked_skew_ms} ms after pro")
            self._core_note_hardware_write(dot_command, dot_result)
            self._core_publish_lights()

        def _core_linked_follow_uncoupled_restart(self, result) -> None:
            """The strip restarted in a batch the Dot was not in (its own
            reassert, a strip-only refresh): the Dot follows at once, on the
            strip's new start, instead of looping from the old one until
            something else happens to write it."""
            from .led_status import led_count_for_target

            try:
                request = getattr(result, "request", None)
                write = getattr(result, "write", None)
                if request is None or write is None or not write.changed or write.error is not None:
                    return
                if led_count_for_target(request.device.target) == 2:
                    return
                epoch = self._core_linked.epoch
                if epoch is None or epoch.device_id != request.device.device_id:
                    return
                if not self._core_linked_extend_active():
                    return
                self._core_linked_request_dot_write("strip_restart")
            except Exception:
                return

        # -- the Creator Micro 2 deck ------------------------------------------

        @property
        def _deck_last_input(self):
            """``DeckInputDispatch`` records every observed control here (from
            the HID thread); the daemon turns each one into a ``deck_input``
            event and a fresh ``state``."""
            return self._core_deck_last_input

        @_deck_last_input.setter
        def _deck_last_input(self, value) -> None:
            self._core_deck_last_input = value
            if getattr(self, "_core", None) is None or type(value) is not tuple or len(value) != 3:
                return
            index, kind, at = value
            self._core_publish_event(
                "deck_input",
                label=core_deck.control_label(int(index), dict(getattr(self, "_deck_control_labels", ()) or ())),
                input={"index": int(index), "kind": core_deck.input_kind(int(index), str(kind)), "at": mono_to_epoch(at)},
            )
            self._core_publish_state_soon()

        def _core_publish_state_soon(self) -> None:
            if threading.current_thread() is threading.main_thread():
                self._core_publish_state()
            else:
                self.performSelectorOnMainThread_withObject_waitUntilDone_("corePublishState:", None, False)

        def _core_deck_board(self):
            from .deck_control_center import ensure_deck_board

            return ensure_deck_board(self)

        def _core_deck_store_board(self) -> None:
            store = getattr(self, "_deck_board_store", None)
            board = getattr(self, "_deck_session_board", None)
            if store is not None and board is not None:
                store.submit(board)

        def _core_deck_publish(self) -> None:
            from .deck_control_center import publish_deck_frame

            try:
                publish_deck_frame(self)
            except Exception as exc:
                legacy.log_status_bar(f"core: deck frame not published: {exc.__class__.__name__}")
            self._core_publish_state()

        def _core_deck_note_receipt(self, code: str, message: str, detail: str = "") -> None:
            """The receipt the app shows. ``detail`` is the device's or the
            OS's own words: the sentence says what to do, the detail says
            what actually happened, which is all a first-contact failure on
            real hardware leaves behind."""
            self._core_deck_receipt = {"code": code, "message": message, "at": time.time()}
            if detail:
                self._core_deck_receipt["detail"] = detail[:256]
            self._core_publish_event(
                "deck_receipt", label=core_deck.DECK_NAME, code=code, message=message,
                **({"detail": detail[:256]} if detail else {}),
            )

        def applyCreatorMicroOutputReceipt_(self, receipt) -> None:
            self._creator_micro_output_receipt = receipt
            reason = str(getattr(receipt, "reason", "") or "")
            detail = str(getattr(receipt, "detail", "") or "")
            if reason and (reason, detail) != self._core_deck_last_output_reason:
                self._core_deck_last_output_reason = (reason, detail)
                legacy.log_status_bar(f"deck: {reason}" + (f" ({detail})" if detail else ""))
                self._core_deck_note_receipt(reason, core_deck.receipt_message(reason, source="output"), detail)
            self._core_publish_state()

        def applyCreatorMicroSettings_(self, result) -> None:
            from .creator_micro_settings import apply_creator_micro_settings

            if not apply_creator_micro_settings(self, result):
                return
            self._core_deck_integration_cache = None
            self._core_deck_settings_result = result
            self._core_deck_settings_done.set()

        def applyCreatorMicroSetupResult_(self, result) -> None:
            """The setup thread's answer, without the Python alerts: the
            inspection is cached for planning and the pad is handed back to
            the output service; an apply or restore records its receipt.

            The socket thread parked in ``_core_deck_run_setup`` is always
            released, whatever happens in here."""
            if getattr(result, "generation", None) is not getattr(self, "_creator_micro_setup_generation", None):
                # An older setup's result: the waiter, if there is one, is
                # parked on the setup that replaced it.
                return
            try:
                self._core_apply_setup_result(result)
            finally:
                # Last, once this handler is finished with the shared setup
                # state: a release from a handler still running would land on
                # the next operation's wait, which clears the flag first.
                self._core_deck_setup_done.set()

        def _core_apply_setup_result(self, result) -> None:
            from .creator_micro_setup_runtime import SetupPreview, SetupResult

            self._creator_micro_setup_busy = False
            if (
                getattr(self, "_runtime_termination_started", False)
                or getattr(self, "_deck_runtime_stopping", False)
                or getattr(self, "_deck_runtime_generation", None) is not result.generation
            ):
                # The deck runtime was reconfigured, or is stopping, since this
                # setup began. The change that overtook it owns the pad (it
                # restarts the output service itself), so nothing here may
                # restart it or record a receipt; the waiter hears
                # "superseded" now instead of sleeping out its timeout.
                self._core_deck_setup_result = SetupResult(result.generation, result.operation, "superseded")
                legacy.log_status_bar(f"deck: {result.operation} -> superseded")
                return
            code = str(result.code)
            if code == "inspection_ready":
                preview = getattr(result, "preview", None)
                self._core_deck_inspection = (time.monotonic(), preview) if type(preview) is SetupPreview else None
                if getattr(result, "runtime_was_stopped", False):
                    self.reconfigureDeckRuntime_(None)
            else:
                if getattr(result, "runtime_was_stopped", False) or getattr(
                    self, "_creator_micro_setup_runtime_needs_restart", False
                ):
                    self._creator_micro_setup_runtime_needs_restart = False
                    self.reconfigureDeckRuntime_(None)
                self._core_deck_keymap_generation += 1
                self._core_deck_inspection = None
                self._core_deck_note_receipt(code, core_deck.receipt_message(code))
                legacy.log_status_bar(f"deck: {result.operation} -> {code}")
                if code == "keymap_verified":
                    self._core_deck_set_input_check(True)
            self._core_deck_setup_result = result
            self._core_publish_state()

        # The deck selectors of deck_status_bar.install_deck_status_bar, so the
        # daemon is whole even when the base class was composed without them.
        def reconfigureDeckRuntime_(self, _sender) -> None:
            from .deck_controller import reconfigure_deck_runtime

            reconfigure_deck_runtime(self)

        def applyDeckSettingsResult_(self, payload) -> None:
            from .deck_settings_controller import apply_deck_settings_result

            apply_deck_settings_result(self, payload)

        def applyDeckAutomationResult_(self, receipt) -> None:
            if not getattr(self, "_runtime_termination_started", False):
                self._deck_action_receipt = receipt

        def applyDeckLayer_(self, payload) -> None:
            from .deck_controller import apply_deck_layer

            apply_deck_layer(self, payload)

        def applyDeckInput_(self, batch) -> None:
            """A physical input batch (main thread): the same executor as the
            menu-bar app, with the 0.8 session-key rule (answer a live ask
            when its terminal is in front, else reveal). Delivery leaves the
            main thread inside ``apply_deck_input``."""
            from .deck_controller import apply_deck_input

            apply_deck_input(self, batch)

        def _core_deck_executor(self):
            from .deck_control_center import deck_executor

            executor = deck_executor(self)
            executor._session_revealer = self._core_deck_reveal_or_answer
            return executor

        def _core_deck_statuses(self) -> tuple:
            """The sessions the deck keys map onto: the last refresh's
            snapshot, live rows then stale ones -- the same rows the state
            document was just built from. Asking the monitor instead rebuilt
            a whole second snapshot inside every state build."""
            snapshot = getattr(self, "last_snapshot", None)
            if snapshot is not None:
                return (*getattr(snapshot, "statuses", ()), *getattr(snapshot, "stale_statuses", ()))
            monitor = getattr(self, "monitor", None)
            current = getattr(monitor, "current_statuses_by_key", None)
            if callable(current):
                try:
                    return tuple(current().values())
                except Exception:
                    pass
            return ()

        def _core_deck_status_for_identity(self, identity: str):
            from .deck_session_board import session_identity

            for status in self._core_deck_statuses():
                if session_identity(status) == identity:
                    return status
            return None

        def _core_deck_live_ask(self, status, index=None) -> str | None:
            """The exact ask a press on this session's key would approve. A
            quieted ask is not on the key: that press opens the session."""
            from .core_projection import _request_for_status, ask_request_identity

            request = _request_for_status(getattr(self, "current_operator_state", None), status, index)
            if request is None or getattr(request, "quieted", False):
                return None
            return ask_request_identity(request)

        def _core_deck_note_shown_asks(self, statuses) -> None:
            """Remember which ask each key shows and since when (main thread).
            A key that left the bank is forgotten: coming back is a new look."""
            from .core_projection import _OperatorIndex

            now, before = time.monotonic(), self._core_deck_shown_asks
            shown: dict[str, tuple[str, float]] = {}
            index = _OperatorIndex(getattr(self, "current_operator_state", None))
            for status in statuses:
                ask = self._core_deck_live_ask(status, index)
                if ask is not None:
                    known = before.get(status.agent_id)
                    shown[status.agent_id] = known if known is not None and known[0] == ask else (ask, now)
            self._core_deck_shown_asks = shown

        def _core_deck_ask_to_approve(self, status) -> str | None:
            """The ask this press may approve: the one the key has shown long
            enough to be looked at. ``stale_request`` when it only just
            changed; ``None`` when nothing exact is waiting."""
            ask = self._core_deck_live_ask(status)
            if ask is None:
                return None
            now = time.monotonic()
            shown = self._core_deck_shown_asks.get(status.agent_id)
            if shown is None or shown[0] != ask:
                self._core_deck_shown_asks[status.agent_id] = (ask, now)
            elif now - shown[1] >= core_deck.ASK_SETTLE_SECONDS:
                return ask
            raise CommandError("stale_request", core_deck.ASK_CHANGED_MESSAGE)

        def _core_deck_try_answer(self, status) -> dict[str, Any] | None:
            """Answer the ask the key has been showing, through the answer_ask
            path, when the daemon confirms its terminal is frontmost; ``None``
            means reveal instead (no ask, not in front, or not answerable).
            Raises ``stale_request`` when the ask changed: that press does
            nothing."""
            on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())
            if getattr(status, "restored_ask", False) is True:
                return None
            ask = on_main(lambda: self._core_deck_ask_to_approve(status))
            if ask is None:
                return None
            try:
                return _cmd_answer_ask(
                    self,
                    {"session": status.agent_id, "decision": "approve", "only_if_frontmost": True, "request": ask},
                )
            except CommandError as error:
                if error.code == "stale_request":
                    raise CommandError("stale_request", core_deck.ASK_CHANGED_MESSAGE) from error
                if error.code not in ("not_found", "not_frontmost", "unsupported"):
                    legacy.log_status_bar(f"deck: answer refused: {error.code}")
                return None

        def _core_deck_reveal_or_answer(self, identity: str, revision: int | None):
            """Answer-first reveal. Runs on whichever thread called it: the
            status read and the AppKit reveal hop to main, while the answer
            attempt's reply wait stays on the caller — the hardware input
            path posts ``deliver`` to a worker for exactly this reason."""
            from .deck_actions_macos import DeckActionReceipt
            from .deck_control_center import reveal_deck_session

            on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())
            status = on_main(lambda: self._core_deck_status_for_identity(identity))
            try:
                if status is not None and self._core_deck_try_answer(status) is not None:
                    return DeckActionReceipt("ask_answered", True)
            except CommandError as error:
                legacy.log_status_bar(f"deck: press did nothing: {error.code}")
                return DeckActionReceipt("ask_changed", False)
            return on_main(lambda: reveal_deck_session(self, identity, revision))

        def _core_deck_press(self, index: int) -> dict[str, Any]:
            """Runs on the socket thread: every board/settings/AppKit touch
            hops to main, so the answer attempt's ≤6s reply wait never
            parks the run loop behind a key press."""
            from .deck_control_center import reveal_deck_session
            from .deck_session_board import SLOTS_PER_BANK

            on_main = getattr(self, "_core_on_main", None) or (lambda fn: fn())

            def _action_result(action):
                receipt = self._core_deck_executor().execute(action)
                self._deck_action_receipt = receipt
                result: dict[str, Any] = {
                    "index": index,
                    "action": action.kind,
                    "identity": None,
                    "session": None,
                    "receipt": receipt.code,
                }
                if action.kind in ("next_bank", "previous_bank"):
                    snapshot = self._core_deck_board().snapshot()
                    result["bank"] = {"index": snapshot.bank, "count": snapshot.bank_count}
                elif action.kind in ("next_scope", "previous_scope"):
                    result["scope"] = self._core_deck_board().snapshot().scope
                elif not receipt.success:
                    raise CommandError("refused", core_deck.receipt_message(receipt.code, source="action"))
                legacy.log_status_bar(f"deck: {core_deck.control_label(index)} runs {action.kind}: {receipt.code}")
                self._core_publish_state()
                return result

            def _resolve_slot():
                if index >= SLOTS_PER_BANK:
                    raise CommandError("not_found", core_deck.AUXILIARY_MESSAGE)
                board = self._core_deck_board()
                revision, identity = board.resolve_slot(index)
                if identity is None:
                    raise CommandError("not_found", core_deck.NO_SESSION_MESSAGE)
                status = self._core_deck_status_for_identity(identity)
                if status is None:
                    raise CommandError("not_found", core_deck.RESERVED_MESSAGE)
                return revision, identity, status

            settings = on_main(lambda: getattr(self, "_deck_control_settings", None))
            action = settings.action_for(index) if settings is not None else None
            if action is not None:
                return on_main(lambda: _action_result(action))
            revision, identity, status = on_main(_resolve_slot)
            result = {"index": index, "identity": identity, "session": status.agent_id}
            answered = self._core_deck_try_answer(status)
            if answered is not None:
                legacy.log_status_bar(f"deck: key {index + 1} answers {self._core_label(status)}")
                result.update({"action": "answer_ask", "decision": answered.get("decision"), "answered": True})
                return result

            def _reveal():
                receipt = reveal_deck_session(self, identity, revision)
                self._deck_action_receipt = receipt
                if not receipt.success:
                    raise CommandError("refused", core_deck.receipt_message(receipt.code, source="action"))
                extras = self._core_extras_for(status)
                result.update(
                    {
                        "action": "reveal_session",
                        "receipt": receipt.code,
                        "activated": (extras.terminal or {}).get("app") if extras is not None else None,
                    }
                )
                # The receipt, never the session's title: a title is a project
                # name, and this line goes into the log a bug report carries.
                legacy.log_status_bar(f"deck: key {index + 1} reveals: {receipt.code}")
                self._core_publish_state()
                return result

            return on_main(_reveal)

        def _core_deck_set_input_check(self, enabled: bool) -> None:
            self._deck_input_check_active = bool(enabled)
            runner = getattr(self, "_deck_automation_runner", None)
            if enabled and runner is not None:
                self._deck_automation_runner = None
                runner.close()
            dispatch = getattr(getattr(self, "_jrbar_optional_integration_runtime", None), "_deck_dispatch", None)
            if dispatch is not None:
                dispatch.reset_connection()

        def _core_deck_run_setup(self, start: Callable[[], Any]):
            """Start a setup operation (inspect / apply / restore) and wait
            for its result on the Deck worker; the main thread receives
            it through ``applyCreatorMicroSetupResult:``."""
            if getattr(self, "_creator_micro_setup_busy", False):
                raise CommandError("busy", "Creator Micro 2 setup is already running.")
            self._core_deck_setup_done.clear()
            self._core_deck_setup_result = None
            thread = start()
            if thread is None:
                raise CommandError("busy", "Creator Micro 2 setup is already running.")
            if not self._core_deck_setup_done.wait(DECK_SETUP_TIMEOUT_SECONDS):
                raise CommandError("busy", "Creator Micro 2 did not answer in time.")
            result = self._core_deck_setup_result
            if result is None:
                raise CommandError("internal", "setup produced no result")
            return result

        def _core_deck_inspect(self):
            """The inspected keymap (a ``SetupPreview``), reading the device
            when the cached one is older than ``DECK_INSPECTION_TTL_SECONDS``."""
            from .creator_micro_setup_runtime import SetupPreview, begin_creator_micro_inspection

            cached = self._core_deck_inspection
            if cached is not None and time.monotonic() - cached[0] < DECK_INSPECTION_TTL_SECONDS:
                return cached[1]
            result = self._core_deck_run_setup(lambda: begin_creator_micro_inspection(self))
            preview = getattr(result, "preview", None)
            if result.code != "inspection_ready" or type(preview) is not SetupPreview:
                code = result.code if result.code != "inspection_ready" else "setup_failed"
                # The setup thread's detail is the only account of a refused
                # open; without it every hardware failure reads the same.
                detail = str(getattr(result, "detail", "") or "")
                message = core_deck.receipt_message(code)
                raise CommandError(code, f"{message} ({detail[:160]})" if detail else message)
            return preview

        def _core_deck_integration(self) -> tuple[bool, str | None]:
            """(creator_micro_enabled, approved serial) from integrations.json."""
            cached = self._core_deck_integration_cache
            now = time.monotonic()
            if cached is not None and now - cached[0] < DECK_INTEGRATION_TTL_SECONDS:
                return cached[1], cached[2]
            enabled, serial = False, None
            try:
                from .integration_settings import load_integration_settings

                settings = load_integration_settings().settings
                serial = getattr(settings, "creator_micro_device_serial", None)
                serial = serial.strip() if isinstance(serial, str) and serial.strip() else None
                enabled = bool(getattr(settings, "creator_micro_enabled", False)) and serial is not None
            except Exception as exc:
                legacy.log_status_bar(f"core: integration settings unreadable: {exc.__class__.__name__}")
            self._core_deck_integration_cache = (now, enabled, serial)
            return enabled, serial

        def _core_deck_probe_rows(self) -> list[dict[str, Any]]:
            with self._core_deck_lock:
                return list(self._core_deck_devices)

        def _core_deck_probe_once(self) -> None:
            """One HID enumeration, on the probe thread and nowhere else."""
            error = None
            try:
                rows = deck_probe()
            except Exception as exc:
                rows, error = [], f"{exc.__class__.__name__}"
            with self._core_deck_lock:
                changed = rows != self._core_deck_devices or error != self._core_deck_probe_error
                self._core_deck_devices = rows
                self._core_deck_probe_error = error
                self._core_deck_probe_pending = False
                # Inside the lock: a ``wait`` caller that queues the next
                # probe can never clear ``done`` for the one that just
                # finished, so its wait always lands on its own answer.
                self._core_deck_probe_done.set()
            if changed and getattr(self, "_core", None) is not None:
                legacy.log_status_bar(f"deck: probe {len(rows)} pad(s)" + (f" ({error})" if error else ""))
                self._core_publish_state_soon()

        def _core_deck_probe_loop(self) -> None:
            while True:
                self._core_deck_probe_wake.wait()
                self._core_deck_probe_wake.clear()
                self._core_deck_probe_once()

        def _core_deck_probe_now(self, *, wait: bool = False) -> None:
            """Ask the probe thread to look for the pad over HID; a changed
            answer republishes ``state``. With ``wait``, an in-flight probe
            counts: the caller blocks on its completion instead of reading
            the previous (possibly stale ``no_device``) answer."""
            with self._core_deck_lock:
                if self._core_deck_probe_pending:
                    if wait:
                        # The requester that queued this probe already
                        # cleared ``done``; waiting on it lands on the
                        # in-flight probe's completion.
                        pass
                    else:
                        return
                else:
                    self._core_deck_probe_pending = True
                    if self._core_deck_probe_worker is None:
                        self._core_deck_probe_worker = threading.Thread(
                            target=self._core_deck_probe_loop, name="JRBarDeckProbe", daemon=True
                        )
                        self._core_deck_probe_worker.start()
                    self._core_deck_probe_at = time.monotonic()
                    self._core_deck_probe_done.clear()
                    self._core_deck_probe_wake.set()
            if wait:
                self._core_deck_probe_done.wait(2.0)

        def _core_deck_keymap_document(self, serial: str | None) -> dict[str, Any]:
            facts = self._core_deck_keymap_facts(serial)
            return {"state": facts.state, "backup_at": facts.backup_at, "generation": self._core_deck_keymap_generation}

        @staticmethod
        def _core_deck_file_stamp(path):
            try:
                info = path.stat()
            except OSError:
                return None
            return (info.st_mtime_ns, info.st_size)

        def _core_deck_keymap_facts(self, serial: str | None):
            """``keymap_facts`` gated on the two files' stamps: the backup
            and its journal are read and parsed only when either moved, so
            a state build costs two stats, not up to ~1 MB of reads."""
            path = self._core_deck_backup_path(serial)
            stamps = (
                self._core_deck_file_stamp(path) if path else None,
                self._core_deck_file_stamp(path.with_suffix(".recovery.json")) if path else None,
            )
            cached = getattr(self, "_core_deck_keymap_facts_memo", None)
            if cached is not None and cached[0] == path and cached[1] == stamps:
                return cached[2]
            facts = core_deck.keymap_facts(path)
            self._core_deck_keymap_facts_memo = (path, stamps, facts)
            return facts

        def _core_deck_keymap_layers(self, raw, layer_scopes, layer_owners):
            """``keymap_layer_rows`` memoized on its exact inputs: the VIA
            JSON embedded in the backup is parsed once per build set, not
            once per build."""
            key = (raw, tuple(sorted(layer_scopes.items())), tuple(sorted(layer_owners.items())))
            cached = getattr(self, "_core_deck_keymap_layers_memo", None)
            if cached is not None and cached[0] == key:
                return cached[1]
            rows = core_deck.keymap_layer_rows(raw, layer_scopes, layer_owners)
            self._core_deck_keymap_layers_memo = (key, rows)
            return rows

        @staticmethod
        def _core_deck_backup_path(serial: str | None):
            if not serial:
                return None
            from .creator_micro_setup import device_backup_key
            from .integration_settings import default_integration_settings_path

            try:
                return default_integration_settings_path().parent / f"creator-micro-keymap-{device_backup_key(serial)}.json"
            except ValueError:
                return None

        def _core_deck_document(self, sessions: list[dict[str, Any]]) -> dict[str, Any]:
            from .creator_micro_lighting import CreatorMicroBrightnessProfile
            from .deck_control_center import refresh_deck_board
            from .deck_session_board import session_identity

            enabled, approved_serial = self._core_deck_integration()
            if enabled and self._core_deck_timer is None:
                self._core_deck_timer = _schedule_timer(DECK_PROBE_SECONDS, self, "coreDeckProbeTick:", False)
            elif not enabled and self._core_deck_timer is not None:
                self._core_deck_timer.invalidate()
                self._core_deck_timer = None
            deck_statuses = self._core_deck_statuses()
            try:
                snapshot = refresh_deck_board(self, statuses=deck_statuses, persist=enabled)
            except Exception as exc:
                legacy.log_status_bar(f"core: deck board unavailable: {exc.__class__.__name__}")
                snapshot = self._core_deck_board().snapshot()
            controls = getattr(self, "_deck_control_settings", None)
            effective = controls.effective_bindings() if controls is not None else ()
            bindings = {index: action.kind for index, action in effective}
            control_labels = dict(getattr(self, "_deck_control_labels", ()) or ())
            rows = self._core_deck_probe_rows()
            receipt = getattr(self, "_creator_micro_output_receipt", None)
            reason = str(getattr(receipt, "reason", "") or "")
            service_connected = bool(getattr(receipt, "available", False)) or reason in (
                "device_conflict",
                "per_key_output_unsupported",
                "unsupported_firmware",
            )
            serial = approved_serial
            if serial is None and rows:
                serial = next((row.get("serial_number") for row in rows if isinstance(row.get("serial_number"), str)), None)
            row = next((row for row in rows if row.get("serial_number") == serial), None) if serial else None
            inspection = self._core_deck_inspection
            plan = inspection[1].plan if inspection is not None else None
            # The live position comes from the output owner's device.status
            # polls; until the pad has answered (or ever, without a service)
            # the inspected values are the honest ones.
            live_layer = getattr(self, "_deck_active_layer", None)
            live_profile = getattr(self, "_deck_active_profile", None)
            device = None
            if serial is not None or rows:
                device = core_deck.device_document(
                    serial=serial,
                    transport=core_deck.transport_word(row.get("bus_type")) if row else None,
                    connected=row is not None or service_connected,
                    approved=enabled and approved_serial is not None and serial == approved_serial,
                    layer=live_layer if live_layer is not None else (plan.observed_layer if plan is not None else None),
                    profile=live_profile if live_profile is not None else (plan.observed_profile if plan is not None else None),
                    conflict="foreign_responses" if reason == "device_conflict" else None,
                    receipt=self._core_deck_receipt,
                )
            labels = {row["id"]: row.get("label") for row in sessions if isinstance(row, dict) and row.get("id")}
            statuses = {}
            for status in deck_statuses:
                identity = session_identity(status)
                if identity is not None:
                    statuses[identity] = status
            self._core_deck_note_shown_asks(
                status for slot in snapshot.slots if (status := statuses.get(slot.identity)) is not None
            )
            slots = []
            for slot in snapshot.slots:
                status = statuses.get(slot.identity) if slot.identity else None
                slots.append(
                    core_deck.DeckSlotFacts(
                        index=slot.index,
                        identity=slot.identity,
                        session=status.agent_id if status is not None else None,
                        label=(labels.get(status.agent_id) or self._core_label(status)) if status is not None else None,
                        provider=status.provider if status is not None else None,
                        state=slot.state,
                        pinned=slot.pinned,
                        navigable=slot.navigable,
                    )
                )
            keymap = self._core_deck_keymap_facts(serial)
            layer_scopes = dict(getattr(controls, "layer_map", ()) or ())
            layer_owners = dict(getattr(controls, "layer_owners", ()) or ())
            layers = self._core_deck_keymap_layers(
                plan.original_json if plan is not None else keymap.original_json,
                layer_scopes,
                layer_owners,
            )
            try:
                brightness = self.effective_brightness_for_device(CreatorMicroBrightnessProfile()) / 255.0
            except Exception:
                brightness = 0.4
            last = self._core_deck_last_input
            last_input = None
            if type(last) is tuple and len(last) == 3:
                last_input = {
                    "index": int(last[0]),
                    "kind": core_deck.input_kind(int(last[0]), str(last[1])),
                    "at": mono_to_epoch(last[2]),
                }
            colors = getattr(self.settings, "colors", None)
            return core_deck.build_deck_document(
                device=device,
                slots=slots,
                bank=snapshot.bank,
                bank_count=snapshot.bank_count,
                rail_edge=snapshot.rail_edge,
                keymap_state=core_deck.observed_keymap_state(plan, keymap.state),
                backup_at=keymap.backup_at,
                keymap_generation=self._core_deck_keymap_generation,
                layers=layers,
                input_check=bool(getattr(self, "_deck_input_check_active", False)),
                last_input=last_input,
                settings={
                    "enabled": bool(getattr(controls, "enabled", False)),
                    "session_mode": bool(getattr(controls, "session_mode", False)),
                    "analog_enabled": bool(getattr(controls, "analog_enabled", False)),
                    "bindings": [(index, action.kind) for index, action in getattr(controls, "bindings", ()) or ()],
                    "layer_map": list(layer_scopes.items()),
                    "scopes": list(getattr(controls, "scopes", ()) or ()),
                    "ownership": getattr(controls, "ownership", "yield"),
                    "layer_owners": list(layer_owners.items()),
                },
                bindings=bindings,
                control_labels=control_labels,
                colors=colors,
                brightness=brightness,
                driven=bool(getattr(receipt, "available", False)) and bool(getattr(controls, "session_mode", False)),
                scope=snapshot.scope,
                scopes=controls.all_scopes() if controls is not None else (),
            )

        # -- server plumbing ---------------------------------------------------

        def _core_legacy(self):
            return legacy

        def _core_log(self, message: str) -> None:
            legacy.log_status_bar(message)

        def _core_start_server(self) -> None:
            server = CoreServer(
                dispatch=self._core_dispatch,
                initial_documents=self._core_initial_documents,
                socket_path=self._core_socket_path or default_core_socket_path(),
                core_version=CORE_VERSION,
                on_client_change=self._core_client_change,
                log=legacy.log_status_bar,
                reset_replay_source=self._core_reset_replay_documents,
                # Who may send a privileged command: set from the app's secret
                # at startup (``run_core``). A controller built any other way
                # gets the closed authority, which refuses them all.
                authority=self._core_authority,
            )
            server.start()
            self._core = server
            if os.environ.get("JRBAR_SUPERVISED") == "1":
                print("jrbar core: socket ready", flush=True)
            # A decide-lane hold that lapses, is let go or is decided changes
            # what every ask card may offer; the broker says so here.
            from .answer_decisions import default_decision_broker

            default_decision_broker().set_on_change(self._core_publish_state_soon)
            self._core_publish_settings()

        def _core_sync_serve_server(self) -> None:
            """Start/stop the loopback status endpoint to match settings.

            ``serve_enabled`` is the switch the Settings > Remote card
            writes. Startup takes the token into memory before any worker
            can inherit the daemon environment.
            """
            enabled = bool(getattr(self.settings, "serve_enabled", False))
            token = getattr(self, "_core_serve_access_token", None)
            server = getattr(self, "_core_serve_server", None)
            if not enabled or not token:
                if server is not None:
                    self._core_serve_server = None
                    # shutdown() deadlocks unless serve_forever is actually
                    # running -- the started event gates it (the test
                    # fixture's inert Thread never opens the loop).
                    try:
                        if self._core_serve_started.is_set():
                            server.shutdown()
                        server.server_close()
                    except Exception:
                        pass
                    legacy.log_status_bar("core: serve stopped")
                return
            if server is not None:
                return
            from .serve import SERVE_DEFAULT_PORT, create_serve_server
            from .serve_answers import ControllerAnswers

            try:
                port = int(os.environ.get("JRBAR_SERVE_PORT") or SERVE_DEFAULT_PORT)
            except ValueError:
                port = SERVE_DEFAULT_PORT
            try:
                # /answer and /asks.json read serve_answer_enabled on every
                # request, so flipping it needs no restart of the port.
                server = create_serve_server(
                    port=port,
                    status_access_token=token.encode("utf-8"),
                    answers=ControllerAnswers(self),
                    dashboard=lambda: _cmd_dashboard_feed(self, {}),
                )
            except OSError as error:
                legacy.log_status_bar(f"core: serve could not bind :{port}: {error}")
                return
            self._core_serve_server = server
            self._core_serve_started = threading.Event()

            def _serve_loop() -> None:
                self._core_serve_started.set()
                server.serve_forever(poll_interval=0.5)

            threading.Thread(target=_serve_loop, daemon=True, name="jrbar-serve").start()
            legacy.log_status_bar(
                f"core: serving status on http://127.0.0.1:{port}/status.json"
            )

        def _core_stop_server(self) -> None:
            _stop_usage_history(self)
            self._core_cancel_inventory_deadline()
            self._core_close_inventory_watch()
            self._core_close_eventkit_watch()
            watcher = getattr(self, "_core_settings_watcher", None)
            self._core_settings_watcher = None
            if watcher is not None:
                watcher.close()
            focus_watcher = self._core_focus_watcher
            self._core_focus_watcher = None
            if focus_watcher is not None:
                focus_watcher.close()
            watchdog = getattr(self, "_core_watchdog", None)
            self._core_watchdog = None
            if watchdog is not None:
                _application().watchdog = None
                watchdog.stop()
            supervisor = getattr(self, "_core_supervisor_watch", None)
            self._core_supervisor_watch = None
            if supervisor is not None:
                supervisor.cancel()
            with self._core_liveness_watch_lock:
                self._core_liveness_watch_closed = True
                liveness_watch, self._core_liveness_watch = self._core_liveness_watch, None
            if liveness_watch is not None:
                liveness_watch.close()
            drainer = self._core_pending_drainer
            self._core_pending_drainer = None
            if drainer is not None:
                drainer.stop()
            serve_server = getattr(self, "_core_serve_server", None)
            self._core_serve_server = None
            if serve_server is not None:
                try:
                    started = getattr(self, "_core_serve_started", None)
                    if started is not None and started.is_set():
                        serve_server.shutdown()
                    serve_server.server_close()
                except Exception:
                    pass
            for name in (
                "_core_visual_expiry_timer", "_core_linked_sync_timer", "_core_workspace_retry_timer",
                "_core_settings_timer", "_core_deck_timer", "_core_supervision_timer", "_core_event_refresh_timer",
                "_core_provider_health_timer",
            ):
                timer = getattr(self, name, None)
                setattr(self, name, None)
                if timer is not None:
                    timer.invalidate()
            self.stop_resident_hook_deduplicators()
            server = self._core
            self._core = None
            if server is not None:
                from .answer_decisions import default_decision_broker

                default_decision_broker().set_on_change(None)
                server.stop()

        def _core_client_change(self, count: int) -> None:
            self.performSelectorOnMainThread_withObject_waitUntilDone_("coreClientsChanged:", int(count), False)

        def _core_submit_pending(self, request) -> object:
            from .hook_ingress import AppOwnedHookIngressProcessor

            hints = getattr(self, "_core_pending_hints", None)
            processor = AppOwnedHookIngressProcessor(
                hints.note if hints is not None else self.handle_hook_event_message,
                deduplicator_for=self.resident_hook_deduplicators(),
                confine_to=default_state_dir(),
            )
            return processor(request)

        def _core_dispatch(self, name: str, args: dict[str, Any]) -> Any:
            spec = _MAIN_THREAD_COMMANDS.get(name)
            if spec is None:
                raise CommandError("unknown_command", f"no such command: {name}")
            needs_inventory = name in {"firmware_status", "firmware_update", "burn_init", "linked_sync_check"}
            if name in {
                "set_brightness", "set_device_display", "apply_calibration", "preview_calibration",
            }:
                needs_inventory = args.get("device") != legacy.VIRTUAL_DEVICE_ID
            if name == "what_plays":
                device = args.get("device")
                needs_inventory = isinstance(device, str) and bool(device) and device != legacy.VIRTUAL_DEVICE_ID
            if name == "preview_program":
                needs_inventory = (args.get("surface") or "screen_bar") != "screen_bar"
            if needs_inventory:
                if self._core_devices_loading():
                    raise CommandError("checking_devices", "Still checking for devices. Try again when the check finishes.")
                if self._core_inventory_error is not None:
                    raise CommandError("devices_unavailable", self._core_inventory_error)
            if not spec.main_thread:
                return spec.handler(self, args)
            box = CoreCommandBox(name, args)
            self.performSelectorOnMainThread_withObject_waitUntilDone_("runCoreCommand:", box, True)
            if box.error is not None:
                raise box.error
            return box.result

        def runCoreCommand_(self, box):
            spec = _MAIN_THREAD_COMMANDS.get(box.name)
            self._core_command_in_flight = box.name
            try:
                if spec is None:
                    raise CommandError("unknown_command", f"no such command: {box.name}")
                box.result = spec.handler(self, box.args)
            except CommandError as error:
                box.error = error
            except Exception as error:
                legacy.log_status_bar(f"core: command {box.name} failed: {traceback.format_exc(limit=6)}")
                box.error = CommandError("internal", f"{error.__class__.__name__}: {error}"[:500])
            finally:
                self._core_command_in_flight = None

        def runCoreCallable_(self, box):
            try:
                box.result = box.callable()
            except Exception as error:
                box.error = error

        def _core_on_main(self, callable_: Callable[[], Any]) -> Any:
            """Run ``callable_`` on the main thread from a socket thread.

            Only for the short critical sections of a ``main_thread=False``
            command -- the callable must not wait on the socket thread or
            the two threads deadlock each other.
            """
            box = CoreCallableBox(callable_)
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                "runCoreCallable:", box, True
            )
            if box.error is not None:
                raise box.error
            return box.result

        def _core_on_main_later(self, callable_: Callable[[], Any]) -> None:
            """Queue ``callable_`` for the main thread and return at once --
            for a watch thread that must never wait on the main thread (a
            keep-awake process exit). Errors are logged, not raised."""
            box = CoreCallableBox(callable_)
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                "runCoreCallableLogged:", box, False
            )

        def runCoreCallableLogged_(self, box):
            try:
                box.callable()
            except Exception:
                legacy.log_status_bar(f"core: queued main-thread call failed: {traceback.format_exc(limit=4)}")

        def _core_initial_documents(self):
            with self._core_lock:
                documents = dict(self._core_documents)
            return [documents[kind] for kind in ("state", "lights", "settings") if kind in documents]

        # -- publishing --------------------------------------------------------

        def _core_arm_provider_health(self, now: float) -> None:
            state = getattr(self, "current_operator_state", None)
            observations = getattr(state, "claude_observations", None)
            deadline = observations.next_health_change_at(now) if observations is not None else None
            if deadline == getattr(self, "_core_provider_health_at", None):
                return
            previous = getattr(self, "_core_provider_health_timer", None)
            if previous is not None:
                previous.invalidate()
                self._core_provider_health_timer = None
            self._core_provider_health_at = deadline
            if deadline is not None:
                self._core_provider_health_timer = _schedule_timer(
                    max(0.001, deadline - now), self, "coreProviderHealthTick:", False,
                )

        def coreProviderHealthTick_(self, timer) -> None:
            if timer is not self._core_provider_health_timer:
                return
            self._core_provider_health_timer = None
            self._core_provider_health_at = None
            self._core_publish_state()

        def _core_publish_state(self) -> None:
            if getattr(self, "_core_in_refresh", False):
                # Inside a refresh the tail publishes once; a mid-pipeline
                # request (DND, escalation) would only rebuild the same
                # projection.
                return
            server = getattr(self, "_core", None)
            if server is None:
                return
            try:
                document = self._core_build_state()
            except Exception:
                legacy.log_status_bar(f"core: state projection failed: {traceback.format_exc(limit=6)}")
                return
            self._core_arm_provider_health(document["now"] if "now" in document else time.time())
            with self._core_lock:
                previous = self._core_documents.get("state")
                if previous is not None and doc_significant_equal("state", previous, document):
                    return
                self._core_documents["state"] = document
            server.publish_state(document)
            self._core_note_frame(self._core_state_frame_times)
            # Claude statusLine text (lane oss): the shim prints this line.
            from .claude_statusline_source import publish_statusline_text

            publish_statusline_text(self, document)

        def _core_publish_lights(self, *, force: bool = False) -> None:
            """Build and send the lights frame when it changed in a way that
            matters. ``force`` sends it anyway: the linked sync tick uses it
            when the Dot's phase error moved to another readout step, which
            the drift alone (volatile) never earns."""
            if getattr(self, "_core_in_refresh", False):
                return
            server = getattr(self, "_core", None)
            if server is None:
                return
            self._core_arm_visual_expiry()
            try:
                document = self._core_build_lights()
            except Exception:
                legacy.log_status_bar(f"core: lights projection failed: {traceback.format_exc(limit=6)}")
                return
            link = document.get("dot_link") or {}
            force = self._core_arm_linked_sync(link) or force
            with self._core_lock:
                previous = self._core_documents.get("lights")
                if not force and previous is not None and doc_significant_equal("lights", previous, document):
                    return
                self._core_documents["lights"] = document
            from .linked_runtime import readout_mark

            self._core_linked_sent_mark = readout_mark(link.get("phase_error_ms"), link.get("tolerance_ms"))
            server.publish_lights(document)
            self._core_lights_generation += 1
            self._core_note_frame(self._core_lights_frame_times)

        def _core_note_frame(self, times: deque) -> None:
            """One broadcast stamp, pruned to the rolling 60 s window here so
            the deque stays bounded even when nobody ever calls ``doctor``."""
            now = time.monotonic()
            times.append(now)
            while times and times[0] < now - 60.0:
                times.popleft()

        def _core_publish_settings(self) -> None:
            server = getattr(self, "_core", None)
            settings = self.settings
            if server is None or settings is None:
                return
            try:
                document = build_settings_document(
                    settings.to_dict(),
                    generation=self._core_settings_generation,
                    read_only=self._core_read_only_settings(),
                )
            except Exception:
                legacy.log_status_bar(f"core: settings projection failed: {traceback.format_exc(limit=6)}")
                return
            with self._core_lock:
                self._core_documents["settings"] = document
            server.publish_settings(document)

        def _core_read_only_settings(self) -> dict[str, Any]:
            """The daemon's own facts the Settings window shows but never
            writes: the cloud ingest bearer token's path, and whether the
            protected settings are sealed."""
            from .state_paths import cloud_ingest_token_path

            seal = getattr(self, "_core_seal", None)
            return {
                "scene_state": scene_leases.scene_state(self),
                "cloud_ingest_token_path": str(cloud_ingest_token_path()),
                "settings_seal": (
                    seal.document() if seal is not None else {"state": "unavailable", "changed": None}
                ),
            }

        def _core_publish_event(self, kind: str, **fields: Any) -> None:
            server = getattr(self, "_core", None)
            if server is None:
                return
            document = {"kind": kind}
            from .provider_event_identity import public_event_fields
            fields = public_event_fields(self, kind, fields)
            document.update({key: value for key, value in fields.items() if value is not None})
            server.publish_event(document)

        def _core_reset_replay_documents(self) -> list[dict[str, Any]]:
            """The greet's durable ``quota_reset`` replay: persisted
            resets still inside the app's freshness window that have no
            closing app receipt yet (docs/CORE-PROTOCOL.md). Read at
            greet time, so a late load of the delivery store is seen.
            """
            from .provider_reset_settings_action import reset_replay_documents

            try:
                from .provider_event_identity import public_event_fields
                return [public_event_fields(self, "quota_reset", document)
                        for document in reset_replay_documents(self, now=time.time())]
            except Exception:
                return []

        def _core_escalation_since(
            self,
            *,
            wall: Callable[[], float] = time.time,
            mono: Callable[[], float] = time.monotonic,
        ) -> float | None:
            """``state.escalation.since``: when the oldest blocking ask's
            escalation episode began, as a wall-clock epoch fixed for the
            episode (``anchored_since``), so it neither drifts across a
            sleep nor changes between two builds of an unchanged state."""
            memo, since = anchored_since(
                getattr(self, "_core_escalation_anchor", None),
                getattr(self, "ask_blocked_since", None),
                wall=wall,
                mono=mono,
            )
            self._core_escalation_anchor = memo
            return since

        def _core_request_app(self, kind: str, **fields: Any) -> bool:
            """Ask the connected app for one of its own commands on behalf of
            a deck key: ``open_window {window}`` or ``reveal_ask``. The app
            runs it through its command router, as it runs a ``jrbar://``
            link. False when no app is connected, so the key's receipt says
            so rather than claiming a window opened."""
            server = getattr(self, "_core", None)
            try:
                # client_count is a property on CoreServer, not a method.
                connected = server is not None and server.client_count > 0
            except Exception:
                # A deck press must never crash the input worker, but a
                # probe that fails has to show in the log.
                legacy.log_status_bar(
                    f"core: app request probe failed: {traceback.format_exc(limit=4)}"
                )
                connected = False
            if not connected:
                return False
            self._core_publish_event(kind, **fields)
            return True

        def _show_provider_usage_feedback(self, message: str) -> None:
            # The Usage Center that asked shows the reply's message; the
            # daemon has no window of its own to put it in.
            legacy.log_status_bar(f"provider action: {message}")

        def _core_after_settings_change(self, touched: list[str]) -> None:
            if "dashboard_feed_privacy" in touched or "token_history_enabled" in touched:
                self._core_dashboard_cache.invalidate(_dashboard_policy(self))
            joined = " ".join(touched)
            try:
                if "closed_lid" in joined:
                    self.sync_closed_lid_awake()
                if "cloud_ingest" in joined:
                    self.start_cloud_ingest_server()
                if "transcript_monitoring" in joined:
                    self.reload_monitor()
                if "remote_peers" in joined and self.settings.remote_peers.enabled:
                    self.start_remote_peer_refresh()
                if "serve_enabled" in joined:
                    self._core_sync_serve_server()
                if "virtual_status_device" in joined or "screen_bar" in joined:
                    self.virtual_status_device.hide()
            except Exception as exc:
                legacy.log_status_bar(f"core: settings side effect failed: {exc}")
            # After the reply, not before it: a toggle's answer must not wait
            # on a whole refresh. A burst of toggles coalesces into one.
            self.schedule_event_refresh()

        def _core_save_settings_soon(self) -> None:
            """Save the settings on the persistence writer, coalesced: the
            reply does not wait on two fsyncs, and a burst of toggles writes
            once. The write takes the settings as they are when it runs, so
            it never lands an older document over a newer one."""
            from .persistence_writer import PersistenceDisposition

            self._core_settings_dirty = True
            writer = getattr(self, "_persistence_writer", None)
            disposition = None
            if writer is not None:
                try:
                    disposition = writer.submit(
                        "core-settings",
                        self._core_flush_settings,
                        replace_pending=True,
                    )
                except Exception:
                    disposition = None
            if disposition is None or disposition in (
                PersistenceDisposition.REFUSED_FULL,
                PersistenceDisposition.REFUSED_CLOSED,
            ):
                self._core_flush_settings()

        def _core_settings_write_queued(self) -> bool:
            writer = getattr(self, "_persistence_writer", None)
            try:
                snapshot = writer.snapshot() if writer is not None else None
            except Exception:
                return False
            return bool(snapshot is not None and (snapshot.pending_count or snapshot.running))

        def _core_flush_settings(self) -> bool:
            """Write the settings if a change is waiting; True when nothing
            is left unsaved. Runs on the persistence writer, at quit, and on
            the next refresh after a failed write.

            An I/O error is retried on the next refresh. A write that lost to
            an outside edit of settings.json is not retried: the next refresh
            takes the file instead (``_core_adopt_settings_from_disk``). A
            write that is refused for good (a file from a newer version) is
            said once and not retried: memory stays live for the session. A
            file that cannot be read right now (a half-written save) is a
            different case and is retried like an I/O error."""
            from .settings import (
                SettingsConcurrentWriteError,
                SettingsFileUnreadableError,
                SettingsWriteRefusedError,
            )

            with self._core_settings_save_lock:
                for _ in range(3):
                    if not self._core_settings_dirty:
                        return True
                    self._core_settings_dirty = False
                    current = self.settings
                    try:
                        legacy.save_settings(current)
                    except SettingsConcurrentWriteError as exc:
                        # The observer has recorded it from inside the save;
                        # this covers a save that was replaced in a test.
                        if self._core_settings_conflict is None:
                            self._core_settings_conflict = str(exc)
                        return False
                    except SettingsFileUnreadableError as exc:
                        # A half-written file can pass: keep the change, try
                        # again on the next refresh and at quit, and let the
                        # refresh look at the file the way it does after a
                        # lost save (it may be an editor's save in progress).
                        self._core_settings_dirty = True
                        if self._core_settings_conflict is None:
                            self._core_settings_conflict = str(exc)
                        message = f"{exc.__class__.__name__}: {exc}"
                        if message != self._core_settings_refusal:
                            self._core_settings_refusal = message
                            legacy.log_status_bar(
                                f"core: settings are not saved yet, retrying on the next refresh: {message}"
                            )
                        return False
                    except SettingsWriteRefusedError as exc:
                        message = f"{exc.__class__.__name__}: {exc}"
                        if message != self._core_settings_refusal:
                            self._core_settings_refusal = message
                            legacy.log_status_bar(
                                f"core: settings are not saved and will not be retried: {message}"
                            )
                        return False
                    except Exception as exc:
                        self._core_settings_dirty = True
                        legacy.log_status_bar(
                            f"core: settings save failed, retrying on the next refresh: "
                            f"{exc.__class__.__name__}: {exc}"
                        )
                        return False
                    self._core_settings_refusal = None
                    companions = getattr(self, "_core_companions", None)
                    if companions is not None:
                        # The file holds these seals now; they need not stay pending.
                        companions.settled(getattr(current, "companion_seals", None) or {})
                    if self.settings is not current:
                        # A newer document arrived while this one was written.
                        self._core_settings_dirty = True
                return not self._core_settings_dirty

        def _core_note_settings_conflict(self, target, error) -> None:
            """Remember that a save lost to an outside edit of settings.json.

            Called from inside ``save_settings``, on whichever thread was
            saving (the writer, the LED worker, the run loop), so it only
            records: the run loop takes the file at its next refresh."""
            try:
                from . import settings as settings_module

                if Path(target) != settings_module.settings_file_path():
                    return
            except Exception:
                return
            if self._core_settings_conflict is None:
                self._core_settings_conflict = str(error) or "settings.json changed on disk"

        def _core_adopt_settings_from_disk(self, *, quitting: bool = False) -> None:
            """Take settings.json after an outside edit, on the run loop.

            A save lost to somebody else's change to the file (a hand edit, a
            restore, ``jrbar battery configure``). Memory is stale, so the
            file wins when it parses and validates: what memory held is kept
            as ``settings.json.replaced``, memory becomes the file, and the
            Settings screen follows. A file that does not parse is set aside
            and memory is written out again; a deleted file is written out
            again. Nothing here overwrites a valid outside edit."""
            from . import settings as settings_module
            from .settings import OutsideEditOutcome

            reason = self._core_settings_conflict
            self._core_settings_conflict = None
            try:
                # The save lock keeps a flush that began before this from
                # landing its older document over the file just taken.
                with self._core_settings_save_lock:
                    previous = self.settings
                    adoption = settings_module.adopt_outside_edit(
                        previous, unsettled=self._core_settings_unsettled
                    )
                    if adoption.outcome is OutsideEditOutcome.ADOPTED:
                        self._core_settings_dirty = False
                        self.settings = adoption.settings
                    elif adoption.outcome is OutsideEditOutcome.UNCHANGED:
                        self._core_settings_dirty = False
                    elif adoption.outcome is not OutsideEditOutcome.UNSETTLED:
                        self._core_settings_dirty = True
            except Exception as exc:
                self._core_settings_conflict = reason
                message = f"core: settings.json changed on disk; reading it failed: {exc.__class__.__name__}"
                if message != self._core_settings_refusal:
                    self._core_settings_refusal = message
                    legacy.log_status_bar(message)
                return
            outcome = adoption.outcome
            if outcome is OutsideEditOutcome.UNSETTLED:
                # Could be an editor's save still in progress: look once more
                # on the next refresh before setting anything aside. At quit
                # there is no next refresh, so the file is left as it is.
                if quitting:
                    legacy.log_status_bar(
                        "core: settings.json was changed outside JR-Bar and cannot be read; left as it is"
                    )
                else:
                    self._core_settings_conflict = reason
                    self._core_settings_unsettled = adoption.signature
                return
            self._core_settings_unsettled = None
            self._core_settings_refusal = None
            seal = self._core_seal
            if seal is not None and seal.needs_rewrite():
                # The file holds a protected value the seal does not vouch for:
                # whatever else was taken, write the held values over it.
                self._core_settings_dirty = True
            if outcome is OutsideEditOutcome.ADOPTED:
                kept = (
                    "your previous settings are in settings.json.replaced"
                    if adoption.backup is not None
                    else "your previous settings could not be kept"
                )
                legacy.log_status_bar(f"core: settings.json was changed outside JR-Bar; using the file ({kept})")
                changed = sorted(
                    key
                    for key in {*previous.to_dict(), *adoption.settings.to_dict()}
                    if previous.to_dict().get(key) != adoption.settings.to_dict().get(key)
                )
                if not quitting:
                    self._core_after_settings_change(changed)
            elif outcome is OutsideEditOutcome.INVALID:
                legacy.log_status_bar(
                    "core: settings.json was changed outside JR-Bar and could not be read; "
                    "set it aside as settings.json.corrupt-<time> and will save the current settings"
                )
            elif outcome is OutsideEditOutcome.MISSING:
                legacy.log_status_bar("core: settings.json was removed outside JR-Bar; saving the current settings again")
            elif not (seal is not None and seal.needs_rewrite()):
                # (A protected value that was ignored has its own line.)
                legacy.log_status_bar("core: settings.json was touched outside JR-Bar; it holds the same settings")

        # -- facts -------------------------------------------------------------

        def _core_ask_statuses(self):
            projection = getattr(self, "current_attention_projection", None)
            if projection is None:
                return []
            try:
                return legacy.ask_statuses(projection, self.settings, include_quieted=True)
            except Exception:
                return []

        def _core_oldest_ask(self):
            tracked = getattr(self, "ask_blocked_by_agent", {}) or {}
            if not tracked:
                return None
            oldest_id = min(tracked, key=tracked.get)
            for status in self._core_ask_statuses():
                if status.agent_id == oldest_id:
                    return status
            return None

        def _core_label(self, status) -> str | None:
            if status is None:
                return None
            from .core_projection import session_label

            # Events use the same projected title and ordinal as the panel.
            document = (getattr(self, "_core_documents", None) or {}).get("state") or {}
            for row in document.get("sessions", ()):
                if row.get("id") == status.agent_id:
                    return row["label"]
            cached = (getattr(self, "_core_extras", None) or {}).get(status.agent_id)
            return session_label(
                provider=status.provider, session_id=status.session_id,
                agent_id=status.agent_id, display_name=status.display_name,
                cwd=status.cwd, extras=cached[1] if cached else None,
                is_worker=status.is_subagent,
                title=getattr(status, "session_title", None), project=getattr(status, "project", None),
            )

        def _core_extras_for(self, status) -> SessionExtras | None:
            cached = self._core_extras.get(status.agent_id)
            if (
                cached is not None
                and time.monotonic() - cached[0] < EXTRAS_TTL_SECONDS
                and not self._core_extras_unsettled(cached[1], status)
            ):
                return cached[1]
            extras, table_has_it = self._core_lookup_extras_from_table(status)
            if len(self._core_extras) > 256:
                # Session ids never repeat, so the map would grow for the
                # daemon's uptime; a clear is cheaper than an eviction
                # policy for a cache this cheap to refill.
                self._core_extras.clear()
                self._core_extras_awaiting_table.clear()
                self._core_process_records_seen.clear()
            stamp = time.monotonic()
            if table_has_it:
                self._core_extras_awaiting_table.discard(status.agent_id)
            else:
                # Its terminal and tty are not known yet: look again after
                # the table worker's next read, or in a few seconds at most.
                stamp -= EXTRAS_TTL_SECONDS - EXTRAS_TABLE_RETRY_SECONDS
                self._core_extras_awaiting_table.add(status.agent_id)
            self._core_extras[status.agent_id] = (stamp, extras)
            return extras

        def _core_process_table_worker(self):
            from .process_registry import ProcessTableRefresher

            worker = getattr(self, "_core_process_table", None)
            if worker is None:
                worker = ProcessTableRefresher(on_refreshed=self._core_process_table_refreshed)
                self._core_process_table = worker
            return worker

        def _core_process_table_refreshed(self) -> None:
            # On the table worker's thread: hand the news to the run loop.
            try:
                self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    "coreProcessTableRefreshed:", None, False
                )
            except Exception:
                pass

        def coreProcessTableRefreshed_(self, _payload) -> None:
            """A newer process table landed: rows that were waiting for their
            pid in it are looked up again on the next state build."""
            waiting = self._core_extras_awaiting_table
            if not waiting:
                return
            expired = False
            for agent_id in tuple(waiting):
                cached = self._core_extras.get(agent_id)
                if cached is not None:
                    self._core_extras[agent_id] = (float("-inf"), cached[1])
                    expired = True
            waiting.clear()
            if expired:
                self._core_publish_state()

        @staticmethod
        def _core_extras_unsettled(extras: SessionExtras, status) -> bool:
            """Whether a cached answer of "the sweep ended this" is still
            worth re-reading.

            A one-shot CLI can exit before its own ``SessionEnd`` reaches the
            daemon, so the liveness sweep sometimes closes the record first
            and the provider's event upgrades it a moment later. Caching the
            first answer for a full ``EXTRAS_TTL_SECONDS`` would leave a
            finished run reading ``ended`` for half a minute before flipping
            to Done. Only a freshly-ended session with a terminal event on it
            is re-read, so a session that really was killed costs one small
            file read per refresh for a minute and then settles.
            """

            if extras.provider_ended is not False:
                return False
            if getattr(status, "event_name", None) not in END_EVENT_NAMES:
                return False
            updated_at = getattr(status, "updated_at", None)
            stamp = updated_at.timestamp() if hasattr(updated_at, "timestamp") else None
            return stamp is not None and time.time() - stamp < UNSETTLED_EXTRAS_SECONDS

        def _core_lookup_extras_from_table(self, status) -> tuple[SessionExtras, bool]:
            """``(extras, settled)``. Reads one registry record and the
            last process table; never forks ``ps``, because this runs on the
            run loop inside every state build. ``settled`` is False when the
            session's process is alive but the table has not seen it yet:
            the table worker has been asked for a newer one."""
            from .process_registry import SHARED_HOST_PROVIDERS, load_record, pid_exists

            pid = None
            record = None
            cwd = None
            name = None
            # None until the process registry actually answers: "no record"
            # must not read as "the process died".
            process_alive: bool | None = None
            # None until the record says how the session closed: ``hook`` is
            # the provider's own SessionEnd, anything else (``process_exited``,
            # ``pid_reused``) is the liveness sweep closing a session that
            # never said it was done.
            provider_ended: bool | None = None
            session_id = getattr(status, "session_id", None)
            if session_id:
                try:
                    record = load_record(status.provider, session_id)
                except Exception:
                    record = None
                shared_host = str(getattr(status, "provider", "")) in SHARED_HOST_PROVIDERS
                if record is not None:
                    cwd = record.cwd or None
                    if shared_host:
                        # The pid on file is the shared host's (``devin
                        # acp``), alive by design -- it can neither vouch
                        # for the session nor prove it dead, and it must
                        # not lend the row a terminal. Only the record's
                        # own end is session-level truth; liveness stays
                        # with the silence timer.
                        if record.ended_at_epoch is not None:
                            provider_ended = record.end_reason == "hook"
                        record = None
                    else:
                        alive = record.ended_at_epoch is None and pid_exists(record.pid)
                        process_alive = True if alive else None
                        if record.ended_at_epoch is not None:
                            process_alive = False
                            provider_ended = record.end_reason == "hook"
                        if alive:
                            pid = record.pid
                # A session whose ask JR-Bar closed by age ended by the Mac's
                # own record, not the agent's: never the green "done".
                if self.ask_dismissals.was_expired(status.provider, session_id):
                    provider_ended = False
                name, cwd = self._core_session_title(status.provider, session_id, pid or (record.pid if record else None), cwd)
            origin_label = getattr(status, "origin", None)
            origin = origin_document(origin_label if isinstance(origin_label, str) else None)
            terminal = None
            settled = True
            if pid is not None:
                seen = self._core_process_records_seen
                previous = seen.get(status.agent_id)
                if previous is None or previous[0] != record:
                    previous = seen[status.agent_id] = (record, time.monotonic())
                terminal, settled = self._core_terminal_for_pid(
                    pid, started_at_epoch=getattr(record, "started_at_epoch", None),
                    observed_after=previous[1], exact=getattr(record, "start_is_exact", False),
                )
            extras = SessionExtras(
                pid=pid,
                origin=origin,
                terminal=terminal,
                process_alive=process_alive,
                cwd=cwd,
                name=name,
                provider_ended=provider_ended,
                started_at=getattr(record, "started_at_epoch", None),
            )
            return extras, settled

        def _core_session_title(self, provider: str, session_id: str, pid: int | None, cwd: str | None):
            """(name, cwd) from the provider's own session record: Claude's
            ``~/.claude/sessions/<pid>.json`` name, Codex's session index
            title; ``cwd`` is filled from the same file when the registry
            had none."""
            name = None
            try:
                if provider == "claude":
                    from .process_registry import claude_session_details

                    details = claude_session_details(session_id, pid)
                    if details:
                        name = details.get("name")
                        cwd = cwd or details.get("cwd")
                elif provider == "codex":
                    from .collector import codex_session_title

                    name = codex_session_title(session_id)
            except Exception:
                name = None
            return name, cwd

        def _core_terminal_for_pid(
            self, pid: int, *, started_at_epoch: float | None = None,
            observed_after: float, exact: bool,
        ) -> tuple[dict[str, Any] | None, bool]:
            """``(terminal, settled)`` for a live pid, from the last process
            table and never a fork: the terminal app the process runs under
            and its tty, both from the pid's own row and its ancestors.

            ``settled`` is False when there is no table yet, or the process
            is younger than the table (its pid is missing, or the row is an
            earlier owner of a reused pid); the table worker is asked for a
            newer one and the caller looks again once it lands."""
            from .process_registry import START_TOLERANCE_SECONDS, cached_process_table

            cached = cached_process_table()
            table = cached[1] if cached is not None and cached[0] > observed_after else None
            entry = table.get(pid) if table else None
            if (
                entry is not None
                and started_at_epoch is not None
                and entry.started_at_epoch is not None
                and abs(entry.started_at_epoch - started_at_epoch)
                > (0.0 if exact and entry.start_is_exact else START_TOLERANCE_SECONDS)
            ):
                entry = None
            if entry is None:
                try:
                    self._core_process_table_worker().request()
                except Exception:
                    pass
                return None, False
            key = (pid, entry.started_at_epoch, cached[0])
            if key in self._core_terminal_by_pid:
                return self._core_terminal_by_pid[key], True
            terminal: dict[str, Any] = {}
            try:
                current = pid
                for _ in range(12):
                    row = table.get(current)
                    if row is None or current <= 1:
                        break
                    match = terminal_from_command(row.command)
                    if match is not None:
                        terminal = {"app": match[0], "bundle_id": match[1]}
                        break
                    current = row.ppid
            except Exception:
                terminal = {}
            tty = getattr(entry, "tty", None)
            if tty:
                terminal["tty"] = tty
            result = terminal or None
            if len(self._core_terminal_by_pid) > 256:
                self._core_terminal_by_pid.clear()
            self._core_terminal_by_pid[key] = result
            return result, True

        def _core_devices_loading(self) -> bool:
            return (self._runtime_started and not self._core_device_inventory_known
                    and self._core_inventory_error is None and self._device_discovery_cache is None
                    and self.leds_enabled and self._physical_device_demand())

        def _apply_device_inventory_result(self, result) -> None:
            first_inventory = not self._core_device_inventory_known
            if first_inventory:
                self._core_cancel_inventory_deadline()
                self._core_inventory_slow = False
                if result.error is None:
                    self._core_device_inventory_known = True
                    self._core_prev_devices = None
                self._core_inventory_error = result.error
            super()._apply_device_inventory_result(result)
            if not first_inventory:
                return
            if result.error is None:
                physical = [
                    d for d in self.status_bar_devices(remember=False)
                    if d.device_id != legacy.VIRTUAL_DEVICE_ID
                ]
                self._core_close_inventory_watch()
                with self._core_lock:
                    mounts = self._core_inventory_start_mounts
                    if mounts is not None:
                        for path in self._core_inventory_unmounts:
                            mounts.pop(path, None)
                    self._core_inventory_unmounts.clear()
                identities = {key: identity for key, _, identity in self.last_connected_device_signature or ()}
                baseline = None
                if mounts is not None:
                    preexisting = [
                        d for d in physical if d.connected and d.root in mounts
                        and mounts[d.root] == identities.get(d.device_id)
                    ]
                    baseline, _ = device_transitions(None, preexisting)
                self._core_prev_devices, transitions = device_transitions(baseline, physical)
                self._core_inventory_start_mounts = None
                for kind, name, device_id in transitions:
                    self._core_publish_event(kind, label=name, detail=device_id)
            self._core_publish_state()

        def _core_device_facts(self, *, hide_physical: bool = False) -> tuple[DeviceFacts, ...]:
            from .led_status import led_count_for_target

            facts: list[DeviceFacts] = []
            # Two different links, one field name -- which mechanism a row's
            # ``linked`` describes follows its ``kind``: the Screen Bar's is
            # its own setting (``link_screen_bar_to_hardware``, default on),
            # while a Pro or Dot reports whether the ``devices_linked`` link
            # is in effect for the pair -- which needs one of each connected.
            # Until the split a Dot's ``linked: true`` was claiming "the
            # Screen Bar follows the strip", a fact about a different device.
            bar_linked = bool(getattr(self.settings, "link_screen_bar_to_hardware", True))
            devices = self.status_bar_devices(remember=False)
            if hide_physical:
                devices = [device for device in devices if device.device_id == legacy.VIRTUAL_DEVICE_ID]
            strip_connected = dot_connected = False
            for device in devices:
                if device.device_id == legacy.VIRTUAL_DEVICE_ID or not device.connected:
                    continue
                try:
                    if led_count_for_target(device.target) == 2:
                        dot_connected = True
                    else:
                        strip_connected = True
                except Exception:
                    continue
            pair_linked = bool(getattr(self.settings, "devices_linked", True)) and (
                strip_connected and dot_connected
            )
            for device in devices:
                if device.device_id == legacy.VIRTUAL_DEVICE_ID:
                    facts.append(
                        DeviceFacts(
                            id="screen-bar",
                            kind="screen_bar",
                            name=legacy.VIRTUAL_DEVICE_NAME,
                            leds=legacy.LED_COUNT,
                            enabled=bool(self.settings.virtual_status_device_enabled),
                            brightness=self._core_brightness_percent(device),
                            linked=bar_linked,
                        )
                    )
                    continue
                leds = led_count_for_target(device.target)
                facts.append(
                    DeviceFacts(
                        id=device.device_id,
                        kind="dot" if leds == 2 else "pro",
                        name=device.name,
                        path=str(device.root),
                        leds=leds,
                        connected=bool(device.connected),
                        brightness=self._core_brightness_percent(device),
                        # A row whose device is not connected is not linked
                        # to anything, whatever the pair's standing is.
                        linked=pair_linked and bool(device.connected),
                        last_write=self._core_hardware_anchor.get(device.device_id),
                        error=self.device_errors.get(device.device_id),
                    )
                )
            return tuple(facts)

        def _core_brightness_code(self, device) -> int | None:
            """The 0-255 ``brightness N`` the device's own policy drives it at."""
            try:
                return int(round(self.effective_brightness_for_device(device)))
            except Exception:
                return int(round(float(device.brightness))) if device.brightness is not None else None

        def _core_signal_brightness_code(self, device) -> int | None:
            """The 0-255 ``brightness N`` an admitted signal drives the device
            at: the plan that cuts through idle, sleep and night dims."""
            try:
                return int(round(self.effective_signal_brightness_for_device(device)))
            except Exception:
                return int(round(float(device.brightness))) if device.brightness is not None else None

        def _core_brightness_percent(self, device) -> int | None:
            code = self._core_brightness_code(device)
            return None if code is None else int(round(code / 255.0 * 100.0))

        def _core_working_by_provider(self) -> dict[str, int] | None:
            """Working agents by provider in the published state; None before one."""
            with self._core_lock:
                state = self._core_documents.get("state")
            return None if state is None else working_by_provider(state.get("sessions") or ())

        def _core_acknowledged_keys(self):
            """The Clear Agents receipts that keep cleared rows off the list."""
            from .clear_agents import ClearAgentsState

            state = getattr(self, "clear_agents_state", None)
            if type(state) is not ClearAgentsState:
                return frozenset()
            return state.acknowledged_keys

        def _core_login_path_ready(self) -> None:
            """The login-shell probe has its first answer, on the probe's own
            thread: forget the detection made without it and rebuild the
            state, so Settings and Setup stop saying "unknown"."""
            self._core_detected_agents_cache = None
            self._core_publish_state_soon()

        def _core_detected_agents(self) -> dict[str, bool]:
            """``{hook provider: the agent's CLI or app is on this Mac}``.

            The reviewed inventory markers (``installed_agent_inventory``)
            reduced to one flag per hook provider. Our own hook files
            (``LOCAL_HARNESS``) answer "are the hooks in", not "is the agent
            installed", so they never count. Cached for a minute: the scan
            is a few dozen lstats, but ``state`` rebuilds on every refresh
            and the answer does not move that fast.

            Never waits on the login shell. Until its probe has answered
            (``login_shell_path``) a provider whose only detector is a PATH
            marker and that the literal locations did not find is left out
            of the answer, so the app shows "unknown" rather than "not
            installed" and ``install_hooks`` does not refuse it. That
            partial answer is cached for seconds, not a minute.
            """
            now = time.monotonic()
            cached = getattr(self, "_core_detected_agents_cache", None)
            if (
                isinstance(cached, tuple)
                and len(cached) == 3
                and now - float(cached[0]) < float(cached[2])
            ):
                return dict(cached[1])
            probe = default_login_shell_probe()
            unresolved = False
            try:
                from .installed_agent_inventory import (
                    collect_installed_agent_inventory,
                    default_inventory_roots,
                )
                from .installed_agents import (
                    InstalledSurfaceKind,
                    SurfaceDetectorKind,
                    SurfacePresence,
                    installed_surface_registrations,
                )
                from .providers import HOOK_PROVIDERS

                unresolved = not probe.resolved()
                result = collect_installed_agent_inventory(default_inventory_roots())
                present = {
                    observation.key
                    for observation in result.reduction.observations
                    if observation.presence is not SurfacePresence.ABSENT
                }
                detected: dict[str, bool] = {}
                path_only: set[str] = set()
                for registration in installed_surface_registrations():
                    if registration.kind is InstalledSurfaceKind.LOCAL_HARNESS:
                        continue
                    provider = registration.provider_id
                    if provider not in HOOK_PROVIDERS:
                        # The inventory groups Google's surfaces under
                        # "google"; the hook provider is the surface's own
                        # name ("cursor-cli" -> "cursor").
                        provider = registration.surface_id.split("-", 1)[0]
                    if provider not in HOOK_PROVIDERS:
                        continue
                    if registration.detector_kind is SurfaceDetectorKind.PATH_MARKER:
                        path_only.add(provider)
                    if registration.key in present:
                        detected[provider] = True
                    else:
                        detected.setdefault(provider, False)
                if unresolved:
                    probe.ensure_started(on_done=self._core_login_path_ready)
                    for provider in path_only:
                        if detected.get(provider) is False:
                            del detected[provider]
            except Exception:
                self._core_log(
                    f"core: agent detection failed: {traceback.format_exc(limit=3)}"
                )
                detected = dict(cached[1]) if isinstance(cached, tuple) and len(cached) == 3 else {}
            ttl = DETECTED_AGENTS_PENDING_TTL_SECONDS if unresolved else DETECTED_AGENTS_TTL_SECONDS
            self._core_detected_agents_cache = (now, detected, ttl)
            if unresolved and probe.resolved():
                # The answer landed while this scan ran, and its
                # ``_core_login_path_ready`` may already have cleared the
                # cache before this store: drop the partial answer again.
                self._core_detected_agents_cache = None
            return dict(detected)

        def _core_catalog_generation(self) -> int | None:
            """``state.catalog_generation``: the Effect Studio's reload cue.

            Content-derived (``core_effects.catalog_generation``), so a pack
            installed through the ``jrbar effects`` CLI while the daemon ran
            still moves it; the assignment cache's own revision folds in.
            """
            from . import core_effects

            cache = getattr(type(self), "_effect_assignment_cache", None)
            if cache is None:
                return None
            return int(
                core_effects.catalog_generation(
                    cache.registry(),
                    _effect_packs(self),
                    revision=cache.generation,
                )
            )

        def _core_snoozed_untils(self, statuses) -> dict[str, float]:
            """``agent_id`` -> the active ``snoozed_until`` that quiets the row.

            Snooze lives on the mailbox, never on the session: the family's
            preference covers every row in the family, and a run's own
            ("Quiet this run", ``snooze_scope`` run) covers that row alone.
            The later deadline wins. The row reports it so the panel can
            show "Snoozed" and offer Unsnooze without a second document."""
            from .mailbox_preferences import MailboxSnoozeScope
            from .snooze_scope import active_snooze_until

            try:
                state = getattr(self, "current_operator_state", None)
                preferences = getattr(self, "mailbox_preferences", ()) or ()
                if state is None or not preferences:
                    return {}
                now = time.time()
                result: dict[str, float] = {}
                for status in statuses:
                    work_key = getattr(status, "work_key", None)
                    agent_id = str(getattr(status, "agent_id", "") or "")
                    if work_key is None or not agent_id:
                        continue
                    deadlines = []
                    family = legacy._family_work_key(state, work_key)
                    if family is not None:
                        preference = legacy._preference_for_work_key(preferences, family)
                        if getattr(preference, "snooze_scope", None) is not MailboxSnoozeScope.RUN:
                            deadlines.append(active_snooze_until(preference, now))
                    own = legacy._preference_for_work_key(preferences, work_key)
                    if getattr(own, "snooze_scope", None) is MailboxSnoozeScope.RUN:
                        deadlines.append(active_snooze_until(own, now))
                    until = max((value for value in deadlines if value is not None), default=None)
                    if until is not None:
                        result[agent_id] = until
                return result
            except Exception:
                return {}

        def _core_build_state(self) -> dict[str, Any]:
            from .lid_sleep import sleep_helper_installed

            self._core_state_generation += 1
            snapshot = getattr(self, "last_snapshot", None)
            ask_statuses = self._core_ask_statuses()
            try:
                unseen = frozenset(status.agent_id for status in legacy.unseen_completions(snapshot, self)) if snapshot else frozenset()
            except Exception:
                unseen = frozenset()
            extras: dict[str, SessionExtras] = {}
            if snapshot is not None:
                statuses = [*snapshot.statuses, *getattr(snapshot, "stale_statuses", ())]
                now = time.monotonic()
                # Live sessions first; a stale row still deserves its registry
                # cwd and title (one file read: its process is gone, so no ps).
                ordered = [status.agent_id for status in statuses if not status.stale]
                ordered += [status.agent_id for status in statuses if status.stale]
                planned = set(
                    plan_extra_lookups(
                        ordered,
                        self._core_extras,
                        now=now,
                        ttl=EXTRAS_TTL_SECONDS,
                        budget=MAX_EXTRA_LOOKUPS_PER_BUILD,
                    )
                )
                for status in statuses:
                    cached = self._core_extras.get(status.agent_id)
                    if status.agent_id in planned:
                        extras[status.agent_id] = self._core_extras_for(status)
                    elif cached is not None:
                        extras[status.agent_id] = cached[1]
            try:
                intake = self.refresh_intake_report()
            except Exception:
                intake = getattr(self, "current_intake_report", None)
            try:
                helper = sleep_helper_installed()
            except Exception:
                helper = False
            wall_now = time.time()
            usage_state = getattr(self, "provider_usage_state", None)
            samples = self._core_usage_samples
            try:
                samples.record_state(usage_state, now=wall_now)
                samples.save_if_due()
            except Exception:
                legacy.log_status_bar(f"core: usage samples failed: {traceback.format_exc(limit=3)}")
            try:
                detected_agents = self._core_detected_agents()
            except Exception:
                detected_agents = None
            try:
                catalog_generation = self._core_catalog_generation()
            except Exception:
                catalog_generation = None
            try:
                provider_updates = _provider_updates_of(self).document()
            except Exception:
                provider_updates = None
            all_statuses = (
                [*snapshot.statuses, *getattr(snapshot, "stale_statuses", ())]
                if snapshot is not None
                else []
            )
            usage_settings = getattr(self, "_jrbar_provider_usage_settings_snapshot", None)
            hidden_usage_instances = frozenset(
                preference.identity for preference in getattr(usage_settings, "providers", ())
                if preference.option("panel_hidden") == "true"
            )
            devices_loading = self._core_devices_loading()
            devices_error = self._core_inventory_error if self.leds_enabled and self._physical_device_demand() else None
            full_rebuild = getattr(self.monitor, "roster_checks", {}).get("checks")
            check_memo = full_rebuild != self._core_rows_checked_with
            self._core_rows_checked_with = full_rebuild
            if check_memo:
                self._ambient_fleet_inputs = None  # the next refresh plans the lights' bands afresh too
            document = build_state_document(
                now=wall_now,
                generation=self._core_state_generation,
                snapshot=snapshot,
                ask_statuses=ask_statuses,
                unseen_completion_ids=unseen,
                operator_state=getattr(self, "current_operator_state", None),
                devices=self._core_device_facts(hide_physical=devices_loading or devices_error is not None),
                usage_state=usage_state,
                usage_samples=samples,
                usage_privacy_mode=getattr(getattr(self, "_jrbar_provider_presentation_settings", None),
                                           "privacy_mode", True),
                power=PowerFacts(
                    keep_awake=bool(getattr(self.keep_awake, "holding_requested", False)),
                    closed_lid_policy=str(self.settings.closed_lid_awake_policy),
                    closed_lid_holding=bool(self.closed_lid_awake.active()),
                    helper_installed=bool(helper),
                ),
                dnd_projection=self.current_dnd_projection(),
                escalation=EscalationFacts(
                    stage=int(self.current_escalation_stage()),
                    since=self._core_escalation_since(),
                ),
                intake_report=intake,
                settings_generation=self._core_settings_generation,
                extras_by_id=extras,
                acknowledged_keys=self._core_acknowledged_keys(),
                snoozed_until_by_id=self._core_snoozed_untils(
                    [*snapshot.statuses, *getattr(snapshot, "stale_statuses", ())] if snapshot else ()
                ),
                dnd_override_until=getattr(self.settings, "dnd_override_until_epoch", None),
                dnd_override_revision=getattr(getattr(self, "dnd_controller", None), "override_revision", None),
                dnd_until_focus=getattr(getattr(self, "dnd_controller", None), "focus_hold", None),
                answer_contracts=getattr(self, "_answer_contracts_by_source", None),
                has_answer_handler=getattr(
                    getattr(self, "answer_handler_registry", None), "has_handler", None
                ),
                detected_agents=detected_agents,
                hidden_usage_instances=hidden_usage_instances,
                catalog_generation=catalog_generation,
                provider_updates=provider_updates,
                quiet_worker_ids=_quiet_worker_ids(self, all_statuses),
                ask_stale_after_seconds=stale_after_seconds_for(self.settings),
                projection_memo=self._core_projection_memo,
                check_memo=check_memo,
            )
            if devices_loading:
                document["devices_loading"] = True
                if self._core_inventory_slow:
                    document["devices_loading_slow"] = True
            elif devices_error is not None:
                document["devices_error"] = devices_error
            firmware = getattr(self, "_jrbar_firmware", None)
            if firmware is not None:
                # The update job, while one exists (firmware_update.py).
                job_document = firmware.job_document()
                if job_document is not None:
                    document["firmware"] = job_document
            try:
                document["deck"] = self._core_deck_document(document["sessions"])
            except Exception:
                legacy.log_status_bar(f"core: deck projection failed: {traceback.format_exc(limit=6)}")
            try:
                # Peer fleet facts, not projections: who was reachable at the
                # last refresh and how many rows they published. ``peers`` is
                # absent (not empty) while the feature is off.
                if self.settings.remote_peers.enabled:
                    refresh = getattr(self, "_remote_refresh", None)
                    health = tuple(getattr(refresh, "health", ()) or ())
                    if health:
                        document["peers"] = [
                            {
                                "machine": peer.machine,
                                "host": peer.host,
                                "reachable": bool(peer.reachable),
                                "rows": int(getattr(peer, "row_count", 0) or 0),
                                **({"failure": peer.failure} if getattr(peer, "failure", None) else {}),
                            }
                            for peer in health
                        ]
            except Exception:
                legacy.log_status_bar(f"core: peers projection failed: {traceback.format_exc(limit=6)}")
            try:
                from . import core_power

                core_power.augment_power_document(self, document)
                core_power.augment_presence_document(self, document, now=wall_now)
            except Exception:
                legacy.log_status_bar(f"core: power projection failed: {traceback.format_exc(limit=6)}")
            try:
                from . import core_lights

                core_lights.augment_device_health(document)
            except Exception:
                legacy.log_status_bar(f"core: write health failed: {traceback.format_exc(limit=3)}")
            return document

        def _core_light_facts(self, device, *, preview: bool, display_kind: str | None) -> LightFacts:
            """The dimming and DND facts behind one surface's ``why``."""
            dimming: list[str] = []
            factor: float | None = None
            try:
                plan = self.ambient_brightness_plan_for_device(device) if device is not None else None
            except Exception:
                plan = None
            if plan is not None:
                product = 1.0
                for step in getattr(plan, "trace", ()) or ():
                    word = {"idle_dim": "idle_dim", "sleep_dim": "sleep", "dnd_dim": "quiet", "night_dim": "auto_dim"}.get(
                        getattr(step, "name", "")
                    )
                    step_factor = getattr(step, "factor", None)
                    if word is None or step_factor is None:
                        continue
                    if float(step_factor) < 1.0:
                        dimming.append(word)
                        product *= float(step_factor)
                factor = round(product, 3)
            try:
                dnd = self.current_dnd_projection()
            except Exception:
                dnd = None
            admission = getattr(getattr(dnd, "display_admission", None), "value", None)
            return LightFacts(
                display_kind=display_kind,
                preview=preview,
                dnd_display_admission=admission,
                dnd_brightness_factor=getattr(dnd, "brightness_factor", None),
                dimming=tuple(dimming),
                brightness_factor=factor,
            )

        def _core_why_detail(self, why: str, facts: LightFacts, glance) -> dict[str, Any]:
            with self._core_lock:
                state = self._core_documents.get("state") or {}
            return why_detail(
                why,
                sessions=state.get("sessions") or [],
                asks=state.get("asks") or [],
                unseen_completion_ids=tuple(state.get("unseen_completions") or ()),
                now=time.time(),
                # The glance's ``relay_epoch`` is a monotonic reading; it is
                # only a duration against a monotonic "now".
                monotonic_now=time.monotonic(),
                facts=facts,
                glance=glance,
            )

        def _core_build_lights(self) -> dict[str, Any]:
            from .dot_role import normalize_dot_role
            from .dot_role import replace_brightness_line as apply_brightness_line
            from .led_status import (
                NEUTRAL_CHANNEL_GAINS,
                delivered_brightness,
                led_count_for_target,
                strip_transfer_metadata,
            )
            from .presentation_policy import MotionClass

            glance = getattr(self, "_current_resolved_glance", None)
            _why, override = why_for_glance(glance)
            linked = bool(getattr(self.settings, "link_screen_bar_to_hardware", True))
            devices_linked = bool(getattr(self.settings, "devices_linked", True))
            dot_role = normalize_dot_role(getattr(self.settings, "dot_role", None))
            # ``screen_bar_phase_offset_ms`` in seconds: the fixed nudge
            # between the Screen Bar and a linked strip, positive holding
            # the bar's t=0 back behind the strip's write.
            bar_phase_offset = float(
                getattr(self.settings, "screen_bar_phase_offset_ms", 0.0) or 0.0
            ) / 1000.0
            surfaces: dict[str, SurfaceFacts] = {}
            hardware_anchor: float | None = None
            # The program a LINKED Screen Bar presents: what the followed
            # strip received. Set alongside the ``hardware``
            # surface below.
            hardware_mirror_program: str | None = None
            hardware_mirror_nominal: str | None = None
            hardware_mirror_gains = NEUTRAL_CHANNEL_GAINS
            # Beside each mirror program: the device that plays it and the
            # display kind it renders, which decide the bar's ``brightness
            # N`` below. A preview carries no kind -- it plays at the
            # device's ambient brightness.
            hardware_mirror_source: tuple[Any, str | None] | None = None
            # The lone-Dot mirror source: with no strip mounted the bar can
            # still follow hardware -- the Dot's program, widened 2 -> 8.
            dot_anchor: float | None = None
            dot_mirror_program: str | None = None
            dot_mirror_nominal: str | None = None
            dot_mirror_gains = NEUTRAL_CHANNEL_GAINS
            dot_mirror_source: tuple[Any, str | None] | None = None
            first_strip = True
            # Connectivity, tracked apart from surfaces: a connected device
            # with no program yet has no surface, but ``dot_link`` still has
            # to call it connected.
            dot_connected = strip_connected = False
            display_kinds = getattr(self, "last_led_display_kind_by_device", {}) or {}
            # One device list per build -- each call re-sorts and re-reads
            # per-device settings, and this build used to ask twice.
            devices = self.status_bar_devices(remember=False)
            for device in devices:
                if device.device_id == legacy.VIRTUAL_DEVICE_ID or not device.connected:
                    continue
                leds = led_count_for_target(device.target)
                if leds == 2:
                    dot_connected = True
                else:
                    strip_connected = True
                controller = self.agent_led_controllers_by_device.get(device.device_id)
                program = getattr(controller, "last_program", None)
                if not isinstance(program, str) or not program:
                    continue
                anchor = self._core_hardware_anchor.get(device.device_id)
                # The writer holds the new program a moment before this thread
                # hears when it started. Sent with the old start, the Screen
                # Bar jumped twice. (A Dot plays from the strip's start.)
                write_start, started = anchored_since(self._core_write_starts.get(device.device_id),
                                                      getattr(controller, "last_applied_monotonic", None))
                if write_start is not None:
                    self._core_write_starts[device.device_id] = write_start
                if leds != 2 and anchor is not None and started is not None and started > anchor + 0.02:
                    anchor = started
                preview = self._core_previews.get("hardware" if leds != 2 else "dot") or self._core_previews.get(device.device_id)
                previewing = preview is not None and device.device_id in preview.device_ids
                if previewing:
                    anchor = preview.started_epoch
                # The recorded display kind is only rewritten on a
                # successful sync; a missed write leaves it frozen at a
                # long-finished claim (a quota alert reported "capacity"
                # for three hours after its blink had ended). Transient
                # claims are time-windowed, so a recorded kind whose
                # window passed cannot be what the strip is still
                # playing -- report the glance instead of the corpse.
                recorded_kind = display_kinds.get(device.device_id)
                deadline_field = _TRANSIENT_KIND_DEADLINE.get(recorded_kind or "")
                if deadline_field is not None and (
                    time.monotonic()
                    > float(getattr(self, deadline_field, 0.0) or 0.0)
                ):
                    recorded_kind = None
                facts = self._core_light_facts(
                    device, preview=previewing, display_kind=recorded_kind
                )
                surface_why = light_why(glance, facts)
                name = "dot" if leds == 2 else ("hardware" if first_strip else f"hardware:{device.device_id}")
                if leds != 2 and first_strip:
                    first_strip = False
                    hardware_anchor = anchor
                    # Drive colors retain the strip's clipped tails and hue floor.
                    # The display removes the source calibration after sampling.
                    hardware_mirror_program = program
                    hardware_mirror_nominal = getattr(controller, "last_nominal_program", None) or program
                    hardware_mirror_gains = (
                        preview.channel_gains if previewing and preview.channel_gains is not None
                        else getattr(controller, "channel_gains", NEUTRAL_CHANNEL_GAINS)
                    )
                    hardware_mirror_source = (device, None if previewing else recorded_kind)
                if leds == 2:
                    dot_anchor = anchor
                    dot_mirror_program = program
                    dot_mirror_nominal = getattr(controller, "last_nominal_program", None) or program
                    dot_mirror_gains = (
                        preview.channel_gains if previewing and preview.channel_gains is not None
                        else getattr(controller, "channel_gains", NEUTRAL_CHANNEL_GAINS)
                    )
                    dot_mirror_source = (device, None if previewing else recorded_kind)
                surfaces[name] = SurfaceFacts(
                    program=program,
                    led_count=leds,
                    anchor=anchor,
                    motion=None,
                    static_fallback=None,
                    # What the DEVICE receives, not what the policy asked
                    # for. The two had drifted by 2.2x on the Dot -- the
                    # document said 0.51 beside a strip being driven at 0.23
                    # -- and the surface with the drift is the one the owner
                    # was told was broken.
                    brightness=delivered_brightness(program),
                    brightness_policy=(self._core_brightness_percent(device) or 0) / 100.0,
                    why=surface_why,
                    override=override,
                    why_detail=self._core_why_detail(surface_why, facts, glance),
                )
            if "dot" in surfaces and surfaces["dot"].why != "preview":
                # The Dot's ROLE outranks its per-device display kind. That
                # kind is recorded by the render path the role took away, so
                # on a role-driven Dot it is frozen at whatever it was the
                # last time the Dot rendered for itself -- which is how a
                # long-finished quota alert kept the Dot's ``why`` at
                # ``capacity`` beside a strip that said ``working``.
                dot = surfaces["dot"]
                # The role and the why only: planning the Dot's program here
                # ran a comet's whole continuation on the main thread every
                # frame.
                dot_plan = self._core_dot_plan(describe_only=True)
                # Linked Pro + Dot also share an anchor, so the app reads the
                # two as one unit (core_runtime linked writes) -- but only a
                # coupled batch that landed clean earns the shared stamp. A
                # batch that went out uncoupled or failed leaves the Dot its
                # own anchor rather than claiming a sync nobody measured.
                coupled = (
                    devices_linked
                    and "hardware" in surfaces
                    and hardware_anchor is not None
                    and self._core_linked_pair_ok
                )
                # A ``continue`` Dot's program starts between two passes,
                # ``origin_ms`` into the strip's lap.
                origin_s = float(getattr(self, "_core_linked_dot_origin_ms", 0.0) or 0.0) / 1000.0
                anchor = (hardware_anchor + origin_s) if coupled else dot.anchor
                why = dot_plan.why if dot_plan is not None else dot.why
                surfaces["dot"] = SurfaceFacts(
                    program=dot.program,
                    led_count=dot.led_count,
                    anchor=anchor,
                    brightness=dot.brightness,
                    brightness_policy=dot.brightness_policy,
                    why=why,
                    override=dot.override,
                    role=dot_plan.role if dot_plan is not None else None,
                    why_detail=(
                        self._core_why_detail(
                            why,
                            self._core_light_facts(None, preview=False, display_kind=None),
                            glance,
                        )
                        if dot_plan is not None
                        else dot.why_detail
                    ),
                )
            # What a linked bar mirrors: the followed strip when one is
            # mounted, else a lone Dot. Keep the source canvas with its
            # program so the app widens sampled pixels, including rolls. Never ``asks``: the
            # beacon is deliberately dark until someone is needed, and the
            # bar must not mirror that darkness -- it keeps its own render.
            mirror = surfaces.get("hardware")
            mirror_anchor = hardware_anchor
            mirror_program = hardware_mirror_program
            mirror_source = hardware_mirror_source
            mirror_nominal = hardware_mirror_nominal
            mirror_gains = hardware_mirror_gains
            if mirror is None and "dot" in surfaces and dot_role not in ("asks", "call"):
                mirror = surfaces["dot"]
                mirror_anchor = dot_anchor
                mirror_program = dot_mirror_program or mirror.program
                mirror_source = dot_mirror_source
                mirror_nominal = dot_mirror_nominal
                mirror_gains = dot_mirror_gains
            virtual = self.virtual_status_device
            call = getattr(virtual, "_live_program_call", None)
            virtual_device = next(
                (d for d in devices if d.device_id == legacy.VIRTUAL_DEVICE_ID),
                None,
            )
            # A linked bar plays the mirrored program at the bar's OWN
            # ``brightness N`` (``mirror_code``), never the strip's. The
            # strip's ambient N starts from the display backlight (auto
            # brightness) and the display then dims the bar by that
            # backlight again: dimmed twice, the band measured Y~0.058,
            # brown beside full-bright UI (2026-09-22). The bar's ambient
            # plan (``bar_code``) keeps every user-intent dim (idle, sleep,
            # DND, night). The app applies its display color floor after
            # sampling. The bar's own auto brightness is off by default.
            # N scales the whole program: timing, phase and ``off`` beats
            # are untouched, so a dark beat stays dark.
            if virtual_device is not None:
                bar_code = self._core_brightness_code(virtual_device) or 0
                bar_brightness = int(round(bar_code / 255.0 * 100.0)) / 100.0
            else:
                bar_code = self.settings.brightness_for_device(legacy.VIRTUAL_DEVICE_ID)
                bar_brightness = bar_code / 255.0
            mirror_code = bar_code
            mirror_transfer = strip_transfer_metadata(
                mirror_gains,
                getattr(virtual_device, "channel_gains", NEUTRAL_CHANNEL_GAINS),
            )
            mirror_device, mirror_kind = mirror_source or (None, None)
            if (
                linked
                and mirror is not None
                and mirror_device is not None
                and mirror_kind is not None
                and mirror_kind
                not in (
                    legacy.LED_DISPLAY_AGENT,
                    legacy.LED_DISPLAY_BATTERY,
                    legacy.LED_DISPLAY_STUDIO,
                    legacy.LED_DISPLAY_QUOTA_RUNWAY,
                )
            ):
                # Only those four kinds render at the ambient plan. A signal
                # (completion, failure, calendar...) renders at the SIGNAL
                # plan -- no backlight term, cutting through idle, sleep and
                # night dims -- times its style's intensity, the way the
                # bar's own render does (daemon_controller
                # ``_sync_hardware_device``). The ambient code played an
                # idle-time completion at ~25% beside a full-bright strip.
                # The mirrored N over the strip's signal plan is that
                # intensity, the one term the two plans do not share.
                source_plan = self._core_signal_brightness_code(mirror_device) or 0
                played = delivered_brightness(mirror_nominal or mirror.program) * 255.0
                intensity = min(1.0, played / source_plan) if source_plan > 0 else 1.0
                bar_signal = (
                    self._core_signal_brightness_code(virtual_device)
                    if virtual_device is not None
                    else None
                )
                mirror_code = int(round((bar_code if bar_signal is None else bar_signal) * intensity))
            preview = self._core_previews.get("screen_bar")
            bar_facts = self._core_light_facts(
                virtual_device, preview=preview is not None, display_kind=display_kinds.get(legacy.VIRTUAL_DEVICE_ID)
            )
            bar_why = light_why(glance, bar_facts)
            if preview is not None:
                surfaces["screen_bar"] = SurfaceFacts(
                    program=preview.program,
                    led_count=legacy.LED_COUNT,
                    anchor=preview.started_epoch,
                    motion="continuous",
                    static_fallback="off",
                    brightness=bar_brightness,
                    why="preview",
                    why_detail=self._core_why_detail("preview", bar_facts, glance),
                )
            elif call is not None:
                program, kwargs = call
                motion = kwargs.get("motion")
                anchor = mono_to_epoch(kwargs.get("started_at"))
                anchor = screen_bar_anchor(anchor, mirror_anchor, linked=linked)
                if linked and mirror_anchor is not None:
                    anchor = mirror_anchor + bar_phase_offset
                if linked and mirror is not None:
                    # Linked means the bar FOLLOWS the mirrored device: its
                    # own program and source canvas on its own anchor,
                    # rather than the virtual render's
                    # re-reading of the same state. The display's brightness
                    # line is its own gain. The renderer samples drive colors
                    # before decoding emission and removing source calibration.
                    mirrored = apply_brightness_line(
                        mirror_program or mirror.program, mirror_code
                    )
                    surfaces["screen_bar"] = SurfaceFacts(
                        program=mirrored,
                        led_count=legacy.LED_COUNT,
                        anchor=anchor,
                        # What the mirrored program drives the bar at: the
                        # bar's own ``brightness N`` (see ``mirror_code``).
                        brightness=delivered_brightness(mirrored),
                        brightness_policy=bar_brightness,
                        why=mirror.why,
                        override=override,
                        why_detail=mirror.why_detail,
                        strip_transfer=mirror_transfer,
                        source_led_count=mirror.led_count,
                    )
                else:
                    surfaces["screen_bar"] = SurfaceFacts(
                        program=str(program),
                        led_count=legacy.LED_COUNT,
                        anchor=anchor,
                        motion=motion.value if isinstance(motion, MotionClass) else None,
                        static_fallback=kwargs.get("static_fallback_program"),
                        brightness=bar_brightness,
                        why=bar_why,
                        override=override,
                        why_detail=self._core_why_detail(bar_why, bar_facts, glance),
                    )
            elif linked and mirror is not None:
                # The bar only mirrors the device while the two are linked;
                # unlinked and idle, it has no program of its own to claim.
                mirrored = apply_brightness_line(
                    mirror_program or mirror.program, mirror_code
                )
                surfaces["screen_bar"] = SurfaceFacts(
                    program=mirrored,
                    led_count=legacy.LED_COUNT,
                    anchor=(
                        mirror_anchor + bar_phase_offset
                        if mirror_anchor is not None
                        else None
                    ),
                    # Same rule as the live-call branch above: the bar's own
                    # ``brightness N``, not the mirrored device's.
                    brightness=delivered_brightness(mirrored),
                    brightness_policy=bar_brightness,
                    why=mirror.why,
                    override=override,
                    why_detail=mirror.why_detail,
                    strip_transfer=mirror_transfer,
                    source_led_count=mirror.led_count,
                )
            try:
                auto_dim = self.auto_dim_result().to_dict()
            except Exception:
                auto_dim = None
            document = build_lights_document(
                surfaces,
                linked=linked,
                devices_linked=devices_linked and "dot" in surfaces and "hardware" in surfaces,
                dot_link=self._core_dot_link(dot_connected, strip_connected, dot_role),
                auto_dim=auto_dim,
            )
            from .write_health import health_document

            if self.water_on_show() and any(facts.why == "working" for facts in surfaces.values()):
                document["lid_motion"] = True
            document["generation"] = self._core_lights_generation + 1
            document["device_write_health"] = {
                device.device_id: health_document(str(device.target.parent))
                for device in devices
                if device.device_id != legacy.VIRTUAL_DEVICE_ID and device.target is not None
            }
            receipts = self._core_device_receipts(devices)
            if receipts:
                document["device_receipts"] = receipts
            # The skew and its measurement instant travel together: a reader
            # shown only the number could not tell a fresh 11 ms from one
            # measured before the strip was last unplugged.
            if (
                document.get("devices_linked")
                and self._core_linked_skew_ms is not None
                and self._core_linked_skew_at is not None
            ):
                document["linked_skew_ms"] = self._core_linked_skew_ms
                document["linked_skew_at"] = self._core_linked_skew_at
            try:
                from . import core_lights

                core_lights.augment_lights_cues(self, document)
            except Exception:
                legacy.log_status_bar(f"core: cue naming failed: {traceback.format_exc(limit=3)}")
            return document

        def _core_device_receipts(self, devices) -> dict[str, Any]:
            """``lights.device_receipts``: per device, what its card should
            say that no setting explains. Today one thing: another writer
            (upstream's app, a shell ``echo``, a second JR-Bar) changed the
            device's program behind our back, found by a fresh read at the
            reassert cadence. Twice in ten minutes and JR-Bar stops
            rewriting it, so the two never fight over the flash."""
            receipts: dict[str, Any] = {}
            window = 600.0
            now = time.monotonic()
            for device in devices:
                controller = self.agent_led_controllers_by_device.get(device.device_id)
                seen = [at for at in getattr(controller, "foreign_writes", None) or () if now - at < window]
                if not seen:
                    continue
                receipts[device.device_id] = {
                    "foreign_write_at": mono_to_epoch(max(seen)),
                    "foreign_writes": len(seen),
                    "paused": bool(getattr(controller, "foreign_write_paused", False)),
                }
            return receipts

        def _core_dot_link(self, dot_connected: bool, strip_connected: bool, dot_role: str) -> dict[str, Any]:
            """The ``lights.dot_link`` row: one honest word for what the
            Pro + Dot link is doing right now.

            The words a settings toggle cannot say on its own -- the strip
            is gone, the last coupled write failed -- used to be guesswork
            the app did from ``devices_linked`` and the surface list. The
            ``role`` echoes the normalized setting (``null`` only when no
            role is in play at all: the link off or no Dot connected), and
            ``error`` carries a short description of the last linked-write
            failure -- the exception class name, or the write's own error.
            """
            from .dot_role import DotRole

            if not bool(getattr(self.settings, "devices_linked", True)):
                return {"state": "off", "role": None, "error": None}
            if not dot_connected:
                return {"state": "no_dot", "role": None, "error": None}
            if dot_role in (DotRole.ASKS.value, DotRole.CALL.value):
                # A beacon needs no strip: it is lit by asks (and, for the
                # ``call`` role, by a call), not by light borrowed from the Pro.
                return {"state": "beacon", "role": dot_role, "error": None}
            if dot_role == DotRole.STATUS.value:
                return {"state": "solo", "role": dot_role, "error": None}
            if not strip_connected:
                return {"state": "no_strip", "role": dot_role, "error": None}
            if self._core_linked_dot_error is not None:
                return {"state": "failed", "role": dot_role, "error": self._core_linked_dot_error}
            # The steady state: extend with both devices connected is
            # "linked". What keeps it honest is the timing beside it: the
            # predicted phase error from the Dot's own clock, the rate that
            # clock runs at, and how often the loop had to re-anchor --
            # never a bare "in step".
            dot = self._core_linked_dot_device()
            timing = self._core_linked.document(
                dot_id=dot.device_id if dot is not None else None,
                tolerance_ms=getattr(self.settings, "linked_sync_tolerance_ms", 40.0),
                correction=bool(getattr(self.settings, "linked_dot_clock_correction", True)),
            )
            plan = getattr(self, "_core_linked_dot_plan_seen", None)
            return {
                "state": "linked",
                "role": dot_role,
                "error": None,
                **timing,
                "style": str(getattr(self.settings, "dot_extend_style", "continue")),
                "rung": plan,
            }

        def _core_doctor_document(self) -> dict[str, Any]:
            from .doctor import collect_diagnostics
            from .install import hook_shim_path
            from .memory_probe import memory_report
            from .runtime_images import appkit_loaded

            checks: list[dict[str, Any]] = []
            try:
                result = collect_diagnostics()
                for finding in result.findings:
                    healthy = finding.code.value in _HEALTHY_DIAGNOSTIC_CODES
                    checks.append(
                        {
                            "name": finding.check.value,
                            "ok": healthy,
                            "detail": f"{finding.code.value} ({finding.count}/{finding.limit})",
                        }
                    )
            except Exception as exc:
                checks.append({"name": "diagnostics", "ok": False, "detail": f"unavailable: {exc.__class__.__name__}"})
            shim = hook_shim_path()
            checks.append(
                {
                    "name": "hook shim",
                    "ok": shim is not None,
                    "detail": str(shim) if shim is not None else "python -m jrbar.hook_client",
                }
            )
            pending = pending_hook_files()
            orphaned = orphaned_drain_files()
            backlog = 0
            for path in pending:
                try:
                    backlog += pending_line_count(path)
                except OSError:
                    backlog = -1
                    break
            detail = f"{len(pending)} files"
            if backlog >= 0:
                detail += f", {backlog} lines"
            if orphaned:
                detail += f", {len(orphaned)} stranded mid-drain"
            checks.append({
                "name": "pending hook lines",
                "ok": not pending and not orphaned,
                "detail": detail,
            })
            checks.append({
                "name": "run loop watchdog",
                "ok": True,
                "detail": "Counts long individual callbacks. Earlier monitors counted time spent waiting in the queue.",
            })
            try:
                performance = self._core_performance_document()
            except Exception:
                performance = {
                    "metrics": {},
                    "cpu": {"user_s": None, "system_s": None, "percent_since_last": None},
                    "frames": {
                        "state_generation": self._core_state_generation,
                        "lights_generation": self._core_lights_generation,
                        "state_per_minute": 0,
                        "lights_per_minute": 0,
                    },
                }
            server = self._core
            with self._core_lock:
                state = self._core_documents.get("state") or {}
            hooks = ((state.get("health") or {}).get("hooks")) or {}
            devices = {device.get("id"): ("connected" if device.get("connected", device.get("enabled")) else "absent") for device in state.get("devices") or []}
            deck_device = (state.get("deck") or {}).get("device")
            if deck_device:
                devices["creator-micro"] = "connected" if deck_device.get("connected") else "absent"
            return {
                "ok": all(check["ok"] for check in checks),
                "core_version": CORE_VERSION,
                "commit": _running_commit(),
                "python": sys.executable,
                "pid": os.getpid(),
                "socket": str(server.socket_path) if server is not None else None,
                "uptime_seconds": round(time.time() - self._core_started_at, 1),
                "clients": server.client_count if server is not None else 0,
                "hooks": hooks,
                "devices": devices,
                "settings_generation": self._core_settings_generation,
                "state_generation": self._core_state_generation,
                "commands": list(command_names()),
                "checks": checks,
                "memory": memory_report(),
                "appkit_loaded": appkit_loaded(),
                "performance": performance,
                "row_checks": self._core_row_checker.report() if self._core_row_checker is not None else None,
            }

        def _core_performance_document(self) -> dict[str, Any]:
            """The timings, CPU and frame counters behind ``doctor``.

            ``metrics`` is the production ``PerformanceRegistry`` (the same
            numbers the legacy Why panel renders). ``percent_since_last`` is
            CPU consumed between doctor calls: ``null`` on the first call,
            which has nothing to divide by. ``frames`` counts state/lights
            documents actually broadcast, per-minute over a rolling 60 s
            window of publish stamps. ``roster_checks`` counts the full
            rebuilds the changed-only roster was compared with, and
            ``panel_checks`` the same for the panel's rows.
            """
            import resource

            metrics: dict[str, Any] = {}
            performance = getattr(self, "_performance", None)
            if callable(performance):
                for metric in performance().snapshot().metrics:
                    metrics[metric.name] = {
                        "count": metric.count,
                        "p50_ms": round(metric.p50_ms, 3),
                        "p95_ms": round(metric.p95_ms, 3),
                        "max_ms": round(metric.maximum_ms, 3),
                        "outcomes": dict(metric.outcomes),
                    }
            usage = resource.getrusage(resource.RUSAGE_SELF)
            user_s, system_s = usage.ru_utime, usage.ru_stime
            now = time.monotonic()
            percent = None
            if self._core_doctor_rusage is not None and self._core_doctor_at is not None:
                wall = now - self._core_doctor_at
                if wall > 0:
                    cpu_used = (user_s - self._core_doctor_rusage[0]) + (system_s - self._core_doctor_rusage[1])
                    percent = cpu_used / wall * 100.0
            self._core_doctor_rusage = (user_s, system_s)
            self._core_doctor_at = now
            cutoff = now - 60.0
            for times in (self._core_state_frame_times, self._core_lights_frame_times):
                while times and times[0] < cutoff:
                    times.popleft()
            return {
                "metrics": metrics,
                "cpu": {
                    "user_s": round(user_s, 3),
                    "system_s": round(system_s, 3),
                    "percent_since_last": round(percent, 1) if percent is not None else None,
                },
                "frames": {
                    "state_generation": self._core_state_generation,
                    "lights_generation": self._core_lights_generation,
                    "state_per_minute": len(self._core_state_frame_times),
                    "lights_per_minute": len(self._core_lights_frame_times),
                },
                "roster_checks": self.monitor.roster_check_counts(),
                "panel_checks": self._core_projection_memo.check_counts(),
            }

    # Attribute reads on this NSObject subclass walk four classes and the
    # Objective-C runtime before the instance answers; declared names end
    # the walk at the first class (jrbar.controller_attributes).
    from .controller_attributes import DEFAULTS, declare

    declare(JRCoreHeadlessController, DEFAULTS)
    _CLASS_CACHE[base] = JRCoreHeadlessController
    return JRCoreHeadlessController


# --- entry point ------------------------------------------------------------


def _install_log_mirror(get_server: Callable[[], CoreServer | None]) -> None:
    from . import daemon_controller as legacy

    original = legacy.log_status_bar

    def log_status_bar(message: str) -> None:
        original(message)
        server = get_server()
        if server is not None:
            try:
                server.publish_log(str(message))
            except Exception:
                pass

    legacy.log_status_bar = log_status_bar


#: core-crash.log holds real crash output only, newest first kept.
CRASH_LOG_LIMIT_BYTES = 256 * 1024
_ARMED_MARKER = "--- crash capture armed "


def open_crash_log(path: Path):
    """The file a fatal fault's stacks go to. It holds crash output only:
    the per-launch "armed" lines older builds wrote are dropped (they went
    to the regular log since 0.10.1), and a crash loop keeps only the newest
    half of ``CRASH_LOG_LIMIT_BYTES``. faulthandler needs the descriptor
    before any crash, so the file exists, empty, until one writes to it."""
    try:
        data = path.read_bytes()
    except OSError:
        data = None
    if data is not None:
        kept = b"".join(line for line in data.splitlines(keepends=True)
                        if not line.startswith(_ARMED_MARKER.encode()))
        if len(kept) > CRASH_LOG_LIMIT_BYTES:
            kept = kept[-CRASH_LOG_LIMIT_BYTES // 2:]
        if kept != data:
            try:
                if kept.strip():
                    path.write_bytes(kept)
                else:
                    path.unlink()
            except OSError:
                pass
    return open(path, "a", buffering=1)


def build_core_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jrbar core", description="Run the JR-Bar core daemon (headless).")
    parser.add_argument("--socket", default=None, help="core socket path (default: ~/.local/state/jrbar/core.sock)")
    return parser


def run_core(argv: list[str] | None = None) -> int:
    os.environ.pop(SERVE_ACCESS_TOKEN_ENV, None)
    args = build_core_parser().parse_args(argv)
    socket_path = Path(args.socket).expanduser() if args.socket else default_core_socket_path()
    try:
        occupied = core_socket_occupied(socket_path)
    except OSError as error:
        print(f"jrbar core: could not check the core socket at {socket_path}: {error}", file=sys.stderr)
        return 1
    if occupied:
        print(f"jrbar core: another process already owns the core socket at {socket_path}.", file=sys.stderr)
        return CORE_SOCKET_IN_USE_EXIT
    from . import daemon_controller as legacy_module

    # First of all: take the secret the supervising app put on our stdin pipe
    # (or note that there is none) before anything can start a child that
    # would inherit the pipe. The log line goes out after the log exists.
    startup_notes: list[str] = []
    authority = authority_from_process(log=startup_notes.append)
    for note in startup_notes:
        legacy_module.log_status_bar(note)
    from .ipc import another_instance_alive
    from .memory_probe import start_if_requested

    # JRBAR_STACK_DUMPS=1: `kill -USR1 <core pid>` appends every Python
    # thread's stack to core-stacks.log — the one way to name a CPU burst
    # from outside on a machine where py-spy needs root. Opt-in: a
    # signal landing mid-syscall took the daemon down once (2026-09-16),
    # so it is never armed on a production launch.
    if os.environ.get("JRBAR_STACK_DUMPS") == "1":
        try:
            import faulthandler

            from .state_paths import default_state_dir

            stacks = open(default_state_dir() / "core-stacks.log", "a", buffering=1)
            faulthandler.register(signal.SIGUSR1, file=stacks, all_threads=True, chain=False)
        except (ImportError, AttributeError, RuntimeError, ValueError, OSError):
            pass

    # Crash breadcrumbs: a fatal fault (a segfault inside a pyobjc bridge,
    # an abort) writes every Python thread's stack to core-crash.log in the
    # state dir before the process dies. ``faulthandler.enable`` fires only
    # on fatal signals -- unlike the opt-in SIGUSR1 dump above, it can never
    # interrupt a healthy syscall.
    try:
        import faulthandler

        from .state_paths import default_state_dir

        crash_handle = open_crash_log(default_state_dir() / "core-crash.log")
        faulthandler.enable(file=crash_handle)
        legacy_module.log_status_bar(f"core: crash capture armed pid={os.getpid()}")
    except (ImportError, AttributeError, RuntimeError, ValueError, OSError):
        pass

    # JRBAR_TRACEMALLOC=1 profiles retained allocations from here on.
    start_if_requested(lambda message: legacy_module.log_status_bar(message))

    if another_instance_alive():
        print("jrbar core: another JR-Bar (core or status bar) already owns the event socket; exiting.", file=sys.stderr)
        return 1

    from .application_composition import compose_status_bar_application
    from .daemon_loop import application as daemon_application
    from .migration import run_startup_migration

    run_startup_migration()
    compose_status_bar_application()
    controller_class = build_headless_controller_class()
    application = daemon_application()
    # Before the controller loads the settings: every read of settings.json in
    # this process goes through the seal (settings_seal.py).
    from .settings import install_document_seal, settings_file_path
    from .settings_seal import SettingsSeal

    seal = SettingsSeal(
        authority.seal_key,
        path=settings_file_path(),
        previously_sealed=authority.seal_key is not None and not authority.seal_key_is_new,
        log=lambda line: legacy_module.log_status_bar(line),
    )
    install_document_seal(seal)
    # The seals of the consent files beside it (companion_seal.py). Until the
    # controller has read the settings there is no ledger, and nothing is checked.
    from .companion_seal import CompanionSeals, install_companion_seals
    from .integration_settings import default_integration_settings_path
    from .provider_browser_consent import default_browser_consent_path
    from .provider_usage_settings import default_provider_usage_settings_path

    holder: list[Any] = []
    companions = CompanionSeals(
        seal,
        {
            "provider_usage": default_provider_usage_settings_path(),
            "browser_consent": default_browser_consent_path(),
            "integrations": default_integration_settings_path(),
        },
        lambda: holder[0].settings.companion_seals if holder else None,
        log=lambda line: legacy_module.log_status_bar(line),
    )
    install_companion_seals(companions)
    controller = controller_class.alloc().init()
    holder.append(controller)
    controller._core_companions = companions
    controller._core_seal = seal
    controller._core_socket_path = socket_path
    controller._core_authority = authority
    controller._core_serve_access_token = authority.serve_access_token
    _install_log_mirror(lambda: getattr(controller, "_core", None))
    application.setDelegate_(controller)

    def _terminate(_signum, _frame) -> None:
        controller.performSelectorOnMainThread_withObject_waitUntilDone_("coreQuit:", None, False)

    signal.signal(signal.SIGTERM, _terminate)
    signal.signal(signal.SIGINT, _terminate)
    print(f"jrbar core {CORE_VERSION} starting (pid {os.getpid()})", flush=True)
    application.run()
    return getattr(controller, "_core_startup_exit_status", 0)


__all__ = [
    "CORE_VERSION",
    "CoreCommandBox",
    "anchored_since",
    "build_headless_controller_class",
    "command_names",
    "deck_probe",
    "device_transitions",
    "get_path",
    "mono_to_epoch",
    "plan_extra_lookups",
    "run_core",
    "screen_bar_anchor",
    "set_path",
    "settings_from_document",
    "split_path",
]
