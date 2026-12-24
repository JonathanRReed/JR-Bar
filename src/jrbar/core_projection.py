"""Pure builders for the core daemon's ``state``, ``lights``, ``settings``
and ``list_history`` documents (docs/CORE-PROTOCOL.md, protocol 1).

Nothing here imports AppKit or touches the controller. The runtime
(``core_runtime``) gathers the facts from the live controller into the
small dataclasses below and hands them here; tests build the same
dataclasses from fixtures. Every function returns plain JSON-ready dicts.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache, partial
from typing import Any, Final

from .activity_model import session_axes
from .ask_lifetime import ASK_MAY_BE_STALE_SECONDS, AskStanding, ask_standing
from .completion_visibility import (
    COMPLETED_VISIBLE_SECONDS,
    END_EVENT_NAMES,
    LIVE_VISIBLE_SECONDS,
    acknowledged_epoch_by_session,
    filter_visible_sessions,
)
from .models import AgentMode
from .operator_state import CanonicalOperatorState, select_live_request
from .provider_facts import RequestKey, WorkKey
from .quiet_agents import DOUBTFUL_QUIET_SECONDS

PROTOCOL_VERSION: Final = 1
SETTINGS_SCHEMA: Final = 3

# The provider's own bundle ids, by the origin kinds ``origin.py`` emits.
ORIGIN_BUNDLE_IDS: Final = {
    "claude_app": "com.anthropic.claudefordesktop",
    "codex_app": "com.openai.codex",
    "grok_app": "com.x.grok",
    "claude_vscode": "com.microsoft.VSCode",
    "codex_vscode": "com.microsoft.VSCode",
    "devin_vscode": "com.microsoft.VSCode",
    "grok_vscode": "com.microsoft.VSCode",
    "claude_cursor": "com.todesktop.230313mzl4w4u92",
    "codex_cursor": "com.todesktop.230313mzl4w4u92",
    "devin_cursor": "com.todesktop.230313mzl4w4u92",
    "grok_cursor": "com.todesktop.230313mzl4w4u92",
    "claude_windsurf": "com.exafunction.windsurf",
    "codex_windsurf": "com.exafunction.windsurf",
    "devin_windsurf": "com.exafunction.windsurf",
    "grok_windsurf": "com.exafunction.windsurf",
}

# Terminal emulators, by the executable name ``ps`` reports, so a CLI
# session can say which app hosts it.
TERMINAL_APPS: Final = {
    "terminal": ("Terminal", "com.apple.Terminal"),
    "iterm2": ("iTerm", "com.googlecode.iterm2"),
    "iterm": ("iTerm", "com.googlecode.iterm2"),
    "ghostty": ("Ghostty", "com.mitchellh.ghostty"),
    "kitty": ("kitty", "net.kovidgoyal.kitty"),
    "alacritty": ("Alacritty", "org.alacritty"),
    "wezterm-gui": ("WezTerm", "com.github.wez.wezterm"),
    "wezterm": ("WezTerm", "com.github.wez.wezterm"),
    "warp": ("Warp", "dev.warp.Warp-Stable"),
    "hyper": ("Hyper", "co.zeit.hyper"),
    "tabby": ("Tabby", "org.tabby"),
    "rio": ("Rio", "com.raphaelamorim.rio"),
    "code": ("Visual Studio Code", "com.microsoft.VSCode"),
    "code helper": ("Visual Studio Code", "com.microsoft.VSCode"),
    "code helper (plugin)": ("Visual Studio Code", "com.microsoft.VSCode"),
    "cursor": ("Cursor", "com.todesktop.230313mzl4w4u92"),
    "cursor helper": ("Cursor", "com.todesktop.230313mzl4w4u92"),
    "cursor helper (plugin)": ("Cursor", "com.todesktop.230313mzl4w4u92"),
    "windsurf": ("Windsurf", "com.exafunction.windsurf"),
    "claude": ("Claude", "com.anthropic.claudefordesktop"),
    "codex": ("Codex", "com.openai.codex"),
    # The Codex desktop app ships inside ChatGPT.app: its main process is
    # ``ChatGPT`` and the ``codex app-server`` that runs its threads is a
    # child of it, so a thread's ancestry ends at an executable that is not
    # named after Codex.
    "chatgpt": ("Codex", "com.openai.codex"),
    "cmux": ("cmux", "com.cmuxterm.app"),
}
TERMINAL_BUNDLE_IDS: Final = frozenset(bundle for _name, bundle in TERMINAL_APPS.values())

_WORKING_MODES: Final = frozenset(
    {AgentMode.WORKING, AgentMode.TOOL_RUNNING, AgentMode.LONG_TASK_PROGRESS}
)
#: The modes the silence timer acts on, and so the only ones a live process
#: outvotes it for: work in progress, plus the word the timer replaces it
#: with. Nothing finished, failed or idle is in here -- those have their own
#: clocks and must keep them.
_LIVE_WORK_MODES: Final = _WORKING_MODES | {AgentMode.ENDED_UNCONFIRMED}
_ESCALATION_STAGE_NAMES: Final = {0: "none", 1: "ramp", 2: "menu_bar", 3: "final"}
# ``lights.surfaces.*.why``: the documented vocabulary (docs/CORE-PROTOCOL.md).
WHY_VALUES: Final = (
    "idle",
    "working",
    "waiting",
    "completed",
    "failed",
    "capacity",
    "quiet",
    "sleep_dim",
    "idle_dim",
    "battery",
    "calendar",
    "reminder",
    "escalation",
    "preview",
    "studio",
    "unknown",
)
_GLANCE_WHY: Final = {
    "attention": "waiting",
    "fresh_completion": "completed",
    "active": "working",
    "rest": "idle",
    "fresh_failure": "failed",
    "unresolved_failure": "failed",
    "capacity": "capacity",
}
# Device display kinds (daemon_controller.LED_DISPLAY_*) that name the
# light's reason outright; ``agent`` and anything unlisted defer to the glance.
_DISPLAY_KIND_WHY: Final = {
    "battery": "battery",
    "low_battery": "battery",
    "calendar": "calendar",
    "reminders": "reminder",
    "escalation": "escalation",
    "studio": "studio",
    "dnd_dark": "quiet",
    "quota_alert": "capacity",
    "quota_runway": "capacity",
    "failure": "failed",
    "completion": "completed",
    "all_clear": "completed",
    "reset_celebration": "capacity",
    "signal_test": "preview",
    "peek": "preview",
}
# ``usage.providers[].windows[].name``: the short form the panel shows,
# keyed by the lane id the provider usage lanes carry.
USAGE_WINDOW_NAMES: Final = {
    "five-hour": "5h",
    "five_hour": "5h",
    "5h": "5h",
    "weekly": "7d",
    "seven-day": "7d",
    "seven_day": "7d",
    "7d": "7d",
    "daily": "Daily",
    "monthly": "Monthly",
    "credits": "Credits",
}
# Provider display names for the label fallback ("Claude fca1eb06").
PROVIDER_LABELS: Final = {
    "t3code": "T3 Code",
    "codex": "Codex",
    "claude": "Claude",
    "devin": "Devin",
    "grok": "Grok",
    "cursor": "Cursor",
    "hermes": "Hermes",
    "openclaw": "OpenClaw",
    "opencode": "OpenCode",
    "antigravity": "Antigravity",
    "kiro": "Kiro",
    "pi": "Pi",
}
_LEDGER_KINDS: Final = {
    "completed": "completed",
    "asked": "asked",
    "blocked": "failed",
    "threshold_crossed": "quota_crossed",
    "capacity_limited": "quota_crossed",
    "expired": "ask_expired",
}


@dataclass(frozen=True, slots=True)
class DeviceFacts:
    """One row of ``state.devices``: a strip, a Dot, or the Screen Bar."""

    id: str
    kind: str
    name: str | None = None
    path: str | None = None
    leds: int | None = None
    connected: bool | None = None
    enabled: bool | None = None
    brightness: int | None = None
    linked: bool | None = None
    last_write: float | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class SurfaceFacts:
    """One ``lights.surfaces`` entry."""

    program: str
    led_count: int | None = None
    anchor: float | None = None
    motion: str | None = None
    static_fallback: str | None = None
    brightness: float | None = None
    why: str | None = None
    override: str | None = None
    #: Only the ``dot`` surface carries this: what a linked Dot is FOR
    #: (``jrbar.dot_role`` -- ``extend`` / ``asks`` / ``status``). Absent
    #: means the surface has no role to have, or the Dot is rendering its
    #: own display.
    role: str | None = None
    why_detail: dict[str, Any] | None = None
    #: What the brightness policy ASKED for, when that differs from what the
    #: device is actually driven at. ``brightness`` is the hardware's own
    #: number -- the one the owner is looking at. Last in the field order on
    #: purpose: every existing positional caller keeps its meaning.
    brightness_policy: float | None = None
    strip_transfer: dict[str, Any] | None = None
    source_led_count: int | None = None


@dataclass(frozen=True, slots=True)
class SessionExtras:
    """What the process registry and the hook origin know about a session."""

    pid: int | None = None
    origin: dict[str, Any] | None = None
    terminal: dict[str, Any] | None = None
    # Tri-state, because "no pid" has two very different meanings: ``False``
    # is "the process registry knew this session and its process is gone",
    # ``None`` is "nobody looked, or there was never a record". Only the
    # first one turns a completion into ``ended``.
    process_alive: bool | None = None
    # What the process registry recorded from the hook payload.
    cwd: str | None = None
    # The provider's own session title: Claude's ``name`` from
    # ``~/.claude/sessions/<pid>.json``, Codex's ``thread_name`` from
    # ``~/.codex/session_index.jsonl``.
    name: str | None = None
    # Tri-state, and the difference between "Done" and a grey row: ``True``
    # is "the provider's own ``SessionEnd`` closed this session's registry
    # record" (``end_reason == "hook"``), ``False`` is "the liveness sweep
    # closed it because the process was gone" -- the synthetic end, whose
    # ``SessionEnd`` nobody sent -- and ``None`` is "no record, nobody
    # looked". A one-shot CLI run exits the moment it finishes, so
    # ``process_alive`` alone cannot tell those two apart.
    provider_ended: bool | None = None
    started_at: float | None = None


@dataclass(frozen=True, slots=True)
class LightFacts:
    """What the runtime knows about the light beyond the glance: the
    device display kind, the DND projection, the brightness dimming that
    applied, and the session that explains the state."""

    display_kind: str | None = None
    preview: bool = False
    dnd_display_admission: str | None = None
    dnd_brightness_factor: float | None = None
    dimming: tuple[str, ...] = ()
    brightness_factor: float | None = None


@dataclass(frozen=True, slots=True)
class PowerFacts:
    keep_awake: bool
    closed_lid_policy: str
    closed_lid_holding: bool
    helper_installed: bool


@dataclass(frozen=True, slots=True)
class EscalationFacts:
    stage: int = 0
    since: float | None = None


def epoch(value: object) -> float | None:
    """A datetime, an epoch number or None as an epoch float (or None)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        try:
            return float(value.timestamp())
        except (OverflowError, ValueError):
            return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    return None


#: The longest elapsed time any duration-shaped field in ``state`` or
#: ``lights`` is allowed to claim: one year. Every such field measures how
#: long something has been going on *right now*, and nothing the daemon
#: watches -- a session, an ask, a light -- survives a year. A bigger
#: number is never a long wait, it is two clocks that were subtracted from
#: each other by mistake (a ``time.monotonic()`` reading against a
#: wall-clock ``now`` reads as ~56 years), and a renderer that prints it
#: says "20704 d". Refusing it is how that bug stays fixed.
MAX_DURATION_SECONDS: Final = 366 * 24 * 60 * 60.0


def bounded_duration(value: object, *, digits: int | None = 1) -> float | None:
    """An elapsed-seconds number the daemon is willing to publish, or None.

    A negative reading clamps to zero (clock skew, a timestamp a hair in
    the future). Anything past ``MAX_DURATION_SECONDS`` is refused: it is
    not a long wait, it is two different clocks subtracted from each other.
    """

    seconds = epoch(value)
    if seconds is None or seconds > MAX_DURATION_SECONDS:
        return None
    seconds = max(0.0, float(seconds))
    return round(seconds, digits) if digits is not None else seconds


def duration_since(now: object, since: object) -> float | None:
    """``now - since`` in seconds, or ``None`` when that is not a duration.

    Both arguments must be finite readings of the *same* clock; the
    ``MAX_DURATION_SECONDS`` bound is what catches the case where they are
    not.
    """

    start = epoch(since)
    end = epoch(now)
    if start is None or end is None:
        return None
    return bounded_duration(float(end) - float(start))


def strip_session_short_id(display_name: str, session_id: str | None) -> str:
    """The menu's own title rule: the display name without its short id."""
    text = str(display_name or "").strip()
    if session_id:
        suffix = f" ({str(session_id)[:8]})"
        if text.endswith(suffix):
            return text[: -len(suffix)].strip()
    if text.endswith(")") and " (" in text:
        prefix, suffix = text.rsplit(" (", 1)
        token = suffix[:-1]
        if 6 <= len(token) <= 12 and all(char.isalnum() or char == "-" for char in token):
            return prefix.strip()
    return text


def short_session_id(session_id: str | None, agent_id: str | None = None) -> str | None:
    """The first 8 characters of the session id (or of a worker's agent id)."""
    for candidate in (session_id, agent_id):
        if isinstance(candidate, str) and candidate:
            token = candidate.rsplit(":", 1)[-1] if candidate.count(":") >= 2 else candidate
            token = token.strip()
            if token:
                return token[:8]
    return None


def human_session_title(value: str | None, provider: str = "") -> str | None:
    """Reject generated names before choosing a title on any output."""
    text = str(value or "").strip()
    if not text or re.search(r"\b[0-9a-fA-F]{8,}\b|(?:^|/)t3-[^ /]*", text):
        return None
    if text.lower() in {"session", "worker", "agent", "t3-", provider.lower(),
                        PROVIDER_LABELS.get(provider, "").lower()}:
        return None
    if text.lower() == f"{PROVIDER_LABELS.get(provider, provider.title())} session in Unknown project".lower():
        return None
    if text.startswith(("/", "~/")):
        return None
    return text


def session_label(
    *, provider: str, session_id: str | None, agent_id: str,
    display_name: str | None, cwd: str | None, extras: SessionExtras | None,
    is_worker: bool = False, parent_label: str | None = None,
    worker_ordinal: int = 1, title: str | None = None,
    project: str | None = None, started_at: float | None = None,
) -> str:
    """The session name for every output: own task, group worker, or context."""
    label, untitled = _session_label(
        provider, session_id, agent_id, display_name, cwd, extras.cwd if extras else None,
        extras.name if extras else None, is_worker, parent_label, worker_ordinal, title, project,
    )
    if untitled and started_at is not None:
        # Outside the cache: the clock text also depends on the Mac's time zone.
        try:
            label += datetime.fromtimestamp(started_at).strftime(" · %H:%M:%S")
        except (ValueError, OSError, OverflowError):
            pass
    return label


@lru_cache(maxsize=4096)
def _session_label(
    provider: str, session_id: str | None, agent_id: str, display_name: str | None, cwd: str | None,
    extras_cwd: str | None, extras_name: str | None, is_worker: bool, parent_label: str | None,
    worker_ordinal: int, title: str | None, project: str | None,
) -> tuple[str, bool]:
    """The name, and whether it is only "<provider> session" and its project."""
    from .project_names import project_name

    provider_label = PROVIDER_LABELS.get(provider, provider.title() if provider else "Agent")
    project = project or project_name(extras_cwd or cwd)
    if project and project.strip().lower() == "unknown project":
        project = None
    owns_title = not is_worker or session_id == agent_id.rsplit(":", 1)[-1]
    own = human_session_title(title, provider)
    if own is None and owns_title:
        own = human_session_title(extras_name, provider)
    if own is None:
        candidate = human_session_title(strip_session_short_id(display_name or "", session_id), provider)
        contexts = {project, parent_label, session_id, agent_id.rsplit(":", 1)[-1],
                    (cwd or "").rstrip("/").rsplit("/", 1)[-1]}
        native = agent_id.split(":", 2)[-1]
        for identity in (session_id, native):
            if identity:
                contexts.update({f"{provider_label} {identity}", f"{provider_label} session {identity}",
                                 f"{provider_label} agent {identity}"})
        fallback = provider_label + " session"
        generated = candidate == fallback or (candidate or "").startswith((fallback + " in ", fallback + " · "))
        if candidate not in contexts and candidate and not generated:
            own = candidate
    if own:
        return own, False
    if is_worker and human_session_title(parent_label, provider):
        return f"{parent_label} worker {max(1, worker_ordinal)}", False
    label = f"{provider_label} session"
    if project:
        label += f" in {project}"
    return label, True


def session_names(statuses, *, extras_by_id=None, group_resolution=None, now=None) -> dict[str, str]:
    """Resolve names once for a complete roster, including ended group heads."""
    return _distinct_names(*session_name_parts(
        statuses, extras_by_id=extras_by_id, group_resolution=group_resolution, now=now))


def _distinct_names(names, dated) -> dict[str, str]:
    counts = Counter(names.values())
    return {key: dated[key]() if counts[name] > 1 and key in dated else name for key, name in names.items()}


def session_name_parts(statuses, *, extras_by_id=None, group_resolution=None, now=None):
    """Each row's name, and for a generated one the name with its start time.

    The second is used only when another row of the roster has the same name."""
    from .agent_groups import resolve_agent_groups

    statuses = tuple(statuses)
    extras_by_id = extras_by_id or {}
    if group_resolution is None:
        stamp = now if now is not None else max((status.updated_at.timestamp() for status in statuses), default=0)
        group_resolution = resolve_agent_groups(statuses, now=stamp)
    group_by_member = {member: group for group in group_resolution.groups for member in group.members}
    ordinals = {member: ordinal for group in group_resolution.groups
                for ordinal, member in enumerate(sorted(member for member in group.members if member != group.root_work_key), 1)}
    names = {}
    for status in sorted(statuses, key=lambda item: str(getattr(item, "agent_id", "")) in ordinals):
        key = str(getattr(status, "agent_id", ""))
        group = group_by_member.get(key)
        parent = group.root_work_key if group and group.root_work_key != key else None
        names[key] = session_label(
            provider=str(getattr(status, "provider", "unknown")), session_id=getattr(status, "session_id", None), agent_id=key,
            display_name=getattr(status, "display_name", None), cwd=getattr(status, "cwd", None), extras=extras_by_id.get(key),
            is_worker=parent is not None or bool(getattr(status, "is_subagent", False)), parent_label=names.get(parent),
            worker_ordinal=ordinals.get(key, 1),
            title=getattr(status, "session_title", None), project=getattr(status, "project", None),
        )
    dated = {}
    for status in statuses:
        key = str(getattr(status, "agent_id", ""))
        provider = str(getattr(status, "provider", "unknown"))
        extras = extras_by_id.get(key)
        began = getattr(status, "started_at", None) or (extras.started_at if extras else None)
        fallback_prefix = PROVIDER_LABELS.get(provider, provider.title()) + " session"
        generated = names[key] == fallback_prefix or names[key].startswith((fallback_prefix + " in ", fallback_prefix + " · "))
        if began is not None and generated:
            dated[key] = partial(
                session_label,
                provider=provider, session_id=getattr(status, "session_id", None), agent_id=key,
                display_name=None, cwd=getattr(status, "cwd", None), extras=extras,
                project=getattr(status, "project", None), started_at=began,
            )
    return names, dated


def usage_window_name(lane_id: str | None, label: str | None, model: str | None = None) -> str:
    """``5h`` / ``7d`` / ``Daily`` / ``Weekly`` / ``Monthly`` / ``Credits``;
    a model-scoped lane keeps the model word ("7d Fable")."""
    key = str(lane_id or "").strip().lower()
    name = USAGE_WINDOW_NAMES.get(key)
    if name is None:
        text = str(label or "").strip()
        lowered = text.lower().replace("_", "-")
        if lowered in ("5-hour", "five-hour", "5 hour", "5h"):
            name = "5h"
        elif lowered in ("weekly", "7-day", "seven-day", "7 day", "7d"):
            name = "7d"
        else:
            name = text or (lane_id or "?")
    if model and name in ("5h", "7d", "Daily", "Monthly"):
        word = str(model).strip()
        if word and word.lower() not in name.lower():
            name = f"{name} {word[:1].upper()}{word[1:]}"
    return name


def origin_kind(label: str | None) -> str | None:
    if not label:
        return None
    normalized = re.sub(r"[^a-z0-9]+", "_", label.strip().lower()).strip("_")
    return normalized or None


def origin_document(label: str | None, kind: str | None = None) -> dict[str, Any] | None:
    """``{"kind", "label", "bundle_id"}`` from the hook's origin annotation."""
    if not label:
        return None
    resolved_kind = kind or origin_kind(label)
    return {
        "kind": resolved_kind,
        "label": label,
        "bundle_id": ORIGIN_BUNDLE_IDS.get(resolved_kind or ""),
    }


def terminal_from_command(command: str | None) -> tuple[str, str] | None:
    """(app name, bundle id) when ``command`` is a known terminal or IDE."""
    if not command:
        return None
    base = command.rsplit("/", 1)[-1].strip().lower()
    for key, value in TERMINAL_APPS.items():
        if base == key:
            return value
    lowered = command.lower()
    for token, value in (
        ("terminal.app", ("Terminal", "com.apple.Terminal")),
        ("iterm.app", ("iTerm", "com.googlecode.iterm2")),
        ("ghostty.app", ("Ghostty", "com.mitchellh.ghostty")),
        ("kitty.app", ("kitty", "net.kovidgoyal.kitty")),
        ("alacritty.app", ("Alacritty", "org.alacritty")),
        ("wezterm.app", ("WezTerm", "com.github.wez.wezterm")),
        ("warp.app", ("Warp", "dev.warp.Warp-Stable")),
        ("visual studio code.app", ("Visual Studio Code", "com.microsoft.VSCode")),
        ("cursor.app", ("Cursor", "com.todesktop.230313mzl4w4u92")),
        ("windsurf.app", ("Windsurf", "com.exafunction.windsurf")),
        ("claude.app", ("Claude", "com.anthropic.claudefordesktop")),
        ("codex.app", ("Codex", "com.openai.codex")),
        # Codex's own helpers (``Codex (Renderer).app``) and the bundled CLI
        # (``CodexCLI.app``) all live inside ChatGPT.app.
        ("chatgpt.app", ("Codex", "com.openai.codex")),
        # Devin for Desktop is a Windsurf build and keeps its bundle id.
        ("devin.app", ("Devin", "com.exafunction.windsurf")),
        # ``T3 Code (Nightly).app`` and its siblings (Alpha, dev).
        ("t3 code", ("T3 Code", "com.t3tools.t3code")),
        ("cmux.app", ("cmux", "com.cmuxterm.app")),
        ("antigravity.app", ("Antigravity", "com.google.antigravity")),
    ):
        if token in lowered:
            return value
    return None


def lifecycle_for_mode(
    mode: AgentMode,
    *,
    stale: bool,
    event_name: str | None = None,
    process_alive: bool | None = None,
    provider_ended: bool | None = None,
) -> str:
    """The app's five words: ``active``, ``completed``, ``failed``,
    ``ended``, ``stale``.

    ``completed`` is a claim -- the green check, "Done" -- and only a
    provider's own end event earns it. **A real terminal event wins over a
    dead process.** ``codex exec``, ``claude -p`` and ``pi -p`` each send a
    real ``Stop`` and ``SessionEnd`` and then exit: that is the normal life
    of a one-shot run, and it is ``completed``, not ``ended``. Demoting on
    ``process_alive is False`` alone meant no finished one-shot run could
    ever earn the check.

    ``ended`` -- grey, no check -- is what is left: a session whose process
    is gone and which never sent a terminal event (the liveness sweep's
    synthetic ``SessionEnd``, marked by ``provider_ended=False``), or a
    completion the collector merely *inferred* from something that was not
    an end event.

    A live process can recover a silence-inferred ``ended_unconfirmed``
    row to ``active`` or ``stale``. This keeps a quiet tool run visible.
    ``session_document`` preserves an explicitly stopped turn whose
    canonical next actor is none, even if its process remains alive.

    ``event_name`` of ``None`` means the caller has no event to judge by;
    ``provider_ended`` of ``None`` means the process registry had nothing
    to say. With neither, a dead process still reads ``ended``.
    """

    if mode is AgentMode.BLOCKED_ERROR:
        return "failed"
    # What a session that is not over reads as: the collector's own word
    # for how fresh the row is.
    running = "stale" if stale else "active"
    if mode is AgentMode.ENDED_UNCONFIRMED:
        return running if process_alive is True else "ended"
    if mode is AgentMode.COMPLETED:
        # An inference, whatever the registry thinks, and the sweep's
        # synthetic end are both "this session never said it was done".
        inferred = event_name is not None and event_name not in END_EVENT_NAMES
        synthetic_end = provider_ended is False
        if inferred or synthetic_end:
            return running if process_alive is True else "ended"
        if provider_ended is True or (event_name is not None and event_name in END_EVENT_NAMES):
            return "completed"
        if process_alive is False:
            return "ended"
        return "completed"
    if stale:
        return "stale"
    return "active"


def aggregate_counts(
    sessions: Iterable[Mapping[str, Any]],
    *,
    asks: Iterable[Mapping[str, Any]] = (),
    ready_ids: Iterable[str] = (),
) -> dict[str, int]:
    """``state.aggregate``'s counts, read off the rows the document carries.

    Every number here is a fact about ``sessions`` and ``asks`` as the app
    will receive them -- never about sessions the daemon remembers but did
    not list. The header word the app prints comes from these counts and
    from nothing else, so a count that disagrees with the rows is a header
    that disagrees with the panel.
    A quiet agent (``_mark_quiet_agents``) is listed and not working.
    """

    mains = [row for row in sessions if str(row.get("kind") or "main") == "main"]
    listed_ids = {str(row.get("id") or "") for row in sessions}
    main_ids = {str(row.get("id") or "") for row in mains}
    working_values = {mode.value for mode in _WORKING_MODES}
    return {
        # An ask counts for whichever listed session it names. A worker's ask
        # is in ``asks`` only while worker asks are on, and then it is as
        # real as a main session's: the panel gives it a row of its own.
        "needs_you": sum(1 for ask in asks if not ask.get("quieted") and str(ask.get("session") or "") in listed_ids),
        "active": sum(
            1 for row in mains if row.get("mode") in working_values and not row.get("stale") and not row.get("quiet")
        ),
        "ready": sum(1 for identifier in set(ready_ids) if identifier in main_ids),
        "failed": sum(
            1 for row in mains if row.get("lifecycle") == "failed" and not row.get("stale")
            and ("failure_signal_until" not in row or row.get("failure_signal_until") is not None)
        ),
        "total": len(mains),
    }


def aggregate_mode(counts: Mapping[str, int]) -> str:
    """The header word, derived from ``aggregate_counts`` and nothing else.

    Pure and total: the same counts always give the same word, and no
    out-of-band mode (the collector's aggregate over sessions the panel
    cannot see) gets a vote. That is what made the header say "working"
    with ``active: 0``.
    """

    if int(counts.get("needs_you", 0)) > 0:
        return "needs_you"
    if int(counts.get("failed", 0)) > 0:
        return "failed"
    if int(counts.get("active", 0)) > 0:
        return "working"
    if int(counts.get("ready", 0)) > 0:
        return "done"
    return "idle"


def why_for_glance(glance: object) -> tuple[str | None, str | None]:
    """``(why, override)`` from a ResolvedGlance-shaped object."""
    if glance is None:
        return None, None
    semantic = getattr(getattr(glance, "semantic", None), "value", None)
    override = getattr(getattr(glance, "override_reason", None), "value", None)
    why = _GLANCE_WHY.get(str(semantic)) if semantic is not None else None
    if override in (None, "none"):
        override = None
    return why, override


def light_why(glance: object, facts: LightFacts | None = None) -> str:
    """The documented ``why`` for a surface (``WHY_VALUES``).

    Precedence: a preview, then a device display kind that names the
    reason (battery, calendar, reminder, escalation, studio, quota), then
    a DND state that shows nothing (``quiet``), then the glance semantic;
    an idle light that is dimmed says why it is dim (``idle_dim`` /
    ``sleep_dim``).
    """
    facts = facts or LightFacts()
    if facts.preview:
        return "preview"
    kind = (facts.display_kind or "").strip().lower()
    if kind and kind != "agent":
        mapped = _DISPLAY_KIND_WHY.get(kind)
        if mapped is not None:
            return mapped
    if facts.dnd_display_admission == "none" or (
        facts.dnd_brightness_factor is not None and float(facts.dnd_brightness_factor) <= 0.0
    ):
        return "quiet"
    why, _override = why_for_glance(glance)
    if why is None:
        return "unknown"
    if why == "idle":
        if "idle_dim" in facts.dimming:
            return "idle_dim"
        if "sleep" in facts.dimming:
            return "sleep_dim"
        if "quiet" in facts.dimming:
            return "quiet"
    return why


def why_detail(
    why: str,
    *,
    sessions: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    asks: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    unseen_completion_ids: frozenset[str] | set[str] | tuple[str, ...] = (),
    now: float,
    monotonic_now: float | None = None,
    facts: LightFacts | None = None,
    glance: object = None,
) -> dict[str, Any]:
    """``why_detail`` for a surface: the session the light is about (when
    there is one), how long it has been in that state, and the dimming
    that shaped its brightness.

    ``seconds_in_state`` is a **duration**, never a clock reading. Two
    clocks meet here and they are not interchangeable: session ``since``
    and ask ``opened_at`` are wall-clock epochs measured against ``now``,
    while a glance's ``relay_epoch`` is a ``time.monotonic()`` reading
    (``presentation_policy``) that only means anything against
    ``monotonic_now``. Subtracting a monotonic reading from a wall clock
    is what made a light say it had been idle for 20704 days; without a
    ``monotonic_now`` the glance fallback yields ``None`` rather than a
    number that renders as nonsense.
    """
    facts = facts or LightFacts()
    session: dict[str, Any] | None = None
    mains = [row for row in sessions if row.get("kind") == "main"]
    if why in ("waiting", "escalation") and asks:
        oldest = min(asks, key=lambda ask: ask.get("opened_at") or float("inf"))
        session = next((row for row in mains if row.get("id") == oldest.get("session")), None)
    elif why == "working":
        working = [row for row in mains if row.get("mode") in {mode.value for mode in _WORKING_MODES}
                   and not row.get("stale") and not row.get("quiet")]
        session = max(working, key=lambda row: row.get("since") or 0.0, default=None)
    elif why == "completed":
        unseen = set(unseen_completion_ids)
        done = [row for row in mains if row.get("lifecycle") == "completed" and (not unseen or row.get("id") in unseen)]
        session = max(done, key=lambda row: row.get("updated_at") or 0.0, default=None)
    elif why == "failed":
        failed = [row for row in mains if row.get("lifecycle") == "failed"]
        session = max(failed, key=lambda row: row.get("updated_at") or 0.0, default=None)
    since = None
    if session is not None:
        since = epoch(session.get("since"))
        if why in ("waiting", "escalation") and session.get("ask"):
            since = epoch(session["ask"].get("opened_at")) or since
    seconds = duration_since(now, since)
    if seconds is None and glance is not None:
        # ``relay_epoch`` lives on the monotonic clock, so it can only be
        # measured against a monotonic reading of "now".
        seconds = duration_since(monotonic_now, epoch(getattr(glance, "relay_epoch", None)))
    return {
        "session": session.get("id") if session is not None else None,
        "label": session.get("label") if session is not None else None,
        "provider": session.get("provider") if session is not None else None,
        "seconds_in_state": seconds,
        "brightness_factor": facts.brightness_factor,
        "dimming": list(facts.dimming),
    }


def escalation_stage_name(stage: int) -> str:
    return _ESCALATION_STAGE_NAMES.get(int(stage), "none")


def hook_health(intake_report: object) -> dict[str, str]:
    """``state.health.hooks``: ok / missing / stale per provider."""
    result: dict[str, str] = {}
    providers = getattr(intake_report, "providers", ()) or ()
    for intake in providers:
        provider = getattr(intake, "provider", None)
        if not isinstance(provider, str):
            continue
        if not getattr(intake, "installed", False):
            result[provider] = "missing"
        elif not getattr(intake, "enabled", True):
            result[provider] = "disabled"
        elif getattr(intake, "stuck", False):
            result[provider] = "stale"
        else:
            result[provider] = "ok"
    return result


def managed_hooks(intake_report: object) -> list[str]:
    return sorted(
        str(getattr(intake, "provider"))
        for intake in (getattr(intake_report, "providers", ()) or ())
        if isinstance(getattr(intake, "provider", None), str)
        and getattr(intake, "installed", False)
    )


class _OperatorIndex:
    """One build's view of the operator state: works and live requests
    keyed by their work key, so a session or ask row does not rescan the
    whole state per row. ``first`` wins for duplicate live requests, the
    order the old scans kept."""

    __slots__ = ("live_requests_by_key", "live_requests_by_work_key", "works_by_key")

    def __init__(self, operator_state: object) -> None:
        if type(operator_state) is CanonicalOperatorState:
            self.works_by_key = operator_state.works_by_key
        else:
            works_by_key: dict[object, object] = {}
            for work in getattr(operator_state, "works", ()) or ():
                key = getattr(work, "key", None)
                if key is not None and key not in works_by_key:
                    works_by_key[key] = work
            self.works_by_key = works_by_key
        live: dict[object, object] = {}
        by_key: dict[object, object] = {}
        for request in getattr(operator_state, "requests", ()) or ():
            key = getattr(request, "key", None)
            work_key = getattr(key, "work_key", None)
            if work_key is None:
                continue
            phase = getattr(getattr(request, "phase", None), "value", "")
            if phase.startswith("live"):
                if type(key) is RequestKey:
                    by_key[key] = request
                live[work_key] = select_live_request((live.get(work_key), request))
        self.live_requests_by_key = by_key
        self.live_requests_by_work_key = live


def _request_for_status(operator_state: object, status: object, index: _OperatorIndex | None = None):
    work_key = getattr(status, "work_key", None)
    if operator_state is None or work_key is None:
        return None
    request_key = getattr(status, "request_key", None)
    if request_key is None and getattr(status, "event_name", "") == "Waiting":
        return None
    if index is not None:
        if type(request_key) is RequestKey:
            return index.live_requests_by_key.get(request_key)
        if request_key is None:
            return index.live_requests_by_work_key.get(work_key)
    return select_live_request(
        request for request in getattr(operator_state, "requests", ()) or ()
        if getattr(getattr(request, "key", None), "work_key", None) == work_key
        and (request_key is None or request.key == request_key)
    )


def _work_for_status(operator_state: object, status: object):
    work_key = getattr(status, "work_key", None)
    if operator_state is None or work_key is None:
        return None
    if type(operator_state) is CanonicalOperatorState:
        return operator_state.works_by_key.get(work_key)
    for work in getattr(operator_state, "works", ()) or ():
        if getattr(work, "key", None) == work_key:
            return work
    return None


def _extras_host_bundle_ids(extras: SessionExtras | None) -> frozenset[str]:
    """The bundle ids that could host this session: resolved terminal first,
    hook origin as the second acceptable identity -- the same set
    ``session_host`` hands the delivery fence as ``expected_bundle_ids``.
    """
    ids: set[str] = set()
    if extras is None:
        return frozenset()
    for block in (extras.terminal, extras.origin):
        bundle = (block or {}).get("bundle_id") if isinstance(block, Mapping) else None
        if isinstance(bundle, str) and bundle:
            ids.add(bundle)
    return frozenset(ids)


def request_lacks_call_identity(request: object) -> bool:
    """True when an oversized ask fell back to a shared truncated placeholder
    with no collision-resistant call identity. Such asks stay visible, but
    never authorize terminal keystroke approval."""
    request_id = getattr(getattr(getattr(request, "key", None), "request_id", None), "value", None)
    return type(request_id) is str and request_id.startswith("derived:truncated:")


def ask_request_identity(request: object) -> str | None:
    """The episode-pinned request identity carried on ask documents and verified
    when answering. Unkeyed derived requests append their opening admission
    token so a repeated call with the same derived id cannot accept a stale
    approval from an earlier invocation."""
    request_key = getattr(request, "key", None)
    if request_key is None:
        return None
    try:
        from .announcer_stack import announcer_alert_identity

        base = str(announcer_alert_identity(request_key).value)
    except Exception:
        return None
    request_id = getattr(getattr(request_key, "request_id", None), "value", None)
    if type(request_id) is str and request_id.startswith("derived:"):
        watermark = getattr(getattr(request, "semantic_event_key", None), "provider_watermark", None)
        token = getattr(getattr(watermark, "event_token", None), "value", None)
        if type(token) is str and token:
            return f"{base}:episode:{token[:16]}"
    return base


def _answer_flags(
    request: object,
    contracts_by_source: object,
    has_answer_handler: object,
    host_bundle_ids: object = None,
    *,
    decision_parked: bool = False,
) -> tuple[bool, bool]:
    """``(answerable, replyable)`` for one ask, from the provider's own
    negotiated contract.

    ``decision_parked`` wins over everything below: the agent's own
    PermissionRequest hook is holding this request for JR-Bar's verdict
    (answer_decisions.py), so an answer is a reply on that hook's socket --
    any terminal, any host, nothing typed. A held permission prompt takes
    no free text, so it is never ``replyable``.

    ``answerable`` means the answer chain can deliver a decision to this
    session: the contract declares ``answering``, the invocation binds the
    reviewed local surface, a handler is registered for it, AND the
    session's host can satisfy the delivery fence's exact focused-tab
    proof. A provider that only declares ``actionable_requests`` resolves
    to ``False`` -- the button must not offer what no daemon can type --
    and so does a session hosted by a terminal that cannot name its
    focused tab (Ghostty, an IDE panel, an unresolved or remote host):
    offering it there would advertise a control that can only refuse.
    ``replyable`` is the narrower "this ask takes free text" (input asks
    only).
    """
    from .answer_in_place import answer_capability_for_request
    from .answer_local import host_offers_focused_tab_proof
    from .provider_facts import ObservationAuthority

    if request is None or getattr(request, "_observation_authority", None) is ObservationAuthority.RESTORED_LAST_KNOWN:
        return (False, False)
    if request_lacks_call_identity(request):
        return (False, False)
    if decision_parked:
        return (True, False)
    if getattr(request, "quieted", False):
        return (False, False)
    work_key = getattr(getattr(request, "key", None), "work_key", None)
    source_key = getattr(work_key, "source_key", None)
    if source_key is None or not isinstance(contracts_by_source, Mapping):
        return (False, False)
    contract = contracts_by_source.get(source_key)
    try:
        capability = answer_capability_for_request(
            contract, getattr(request, "request_kind", None)
        )
    except Exception:
        return (False, False)
    if not getattr(capability, "supported", False):
        return (False, False)
    invocation = getattr(capability, "invocation", None)
    if callable(has_answer_handler) and invocation is not None:
        try:
            if not has_answer_handler(invocation):
                return (False, False)
        except Exception:
            return (False, False)
    if not host_offers_focused_tab_proof(host_bundle_ids):
        return (False, False)
    return (True, bool(getattr(capability, "supports_reply_text", False)))


def _pointer_stable_ask_key(ask: dict) -> tuple:
    """Display order for ``state.asks``: when the ask OPENED, then session.

    ``opened_at`` is fixed for the episode's life (the request's own
    open stamp, not the row's ever-bumping ``updated_at``), so a pending
    prompt the provider re-emits keeps its slot and a card under the
    pointer never retargets to a different request. Asks without an open
    stamp sink to the end, named by session.
    """
    opened = ask.get("opened_at")
    return (
        opened if type(opened) in (int, float) else float("inf"),
        str(ask.get("session") or ""),
    )


def ask_document(
    status: object,
    operator_state: object,
    *,
    with_session: bool,
    answer_contracts: object = None,
    has_answer_handler: object = None,
    host_bundle_ids: object = None,
    decision_lane: object = None,
    ask_previews: object = None,
    now: float | None = None,
    stale_after_seconds: float = ASK_MAY_BE_STALE_SECONDS,
    process_alive: bool | None = None,
) -> dict[str, Any]:
    request = _request_for_status(operator_state, status)
    quieted = bool(getattr(request, "quieted", getattr(status, "ask_quieted", False)))
    kind = getattr(getattr(request, "request_kind", None), "value", None)
    if kind in (None, "unknown"):
        event_name = getattr(status, "event_name", "")
        if event_name == "PermissionRequest":
            kind = "permission"
        elif getattr(status, "tool_name", None) == "ExitPlanMode":
            kind = "approval"
        else:
            kind = "input"
    opened_at = epoch(getattr(request, "opened_at_epoch", None)) or epoch(
        getattr(status, "updated_at", None)
    )
    summary = getattr(status, "message", None) or getattr(status, "tool_name", None)
    parked = None
    preview: str | None = None
    risk: str | None = None
    detail: dict[str, Any] | None = None
    if request is not None and getattr(status, "restored_ask", False) is not True:
        from .answer_decisions import (
            ask_detail_for_request,
            ask_preview_for_request,
            parked_decision_for_request,
        )

        parked = parked_decision_for_request(request, decision_lane)
        if parked is not None and not parked.decided:
            preview, risk = parked.preview, parked.risk
        else:
            # Not held, or held and already answered. The answered request
            # keeps no preview of its own, but what the person approved is
            # still what is running, so it comes from the PermissionRequest
            # the ingress saw for that exact request id, as for any ask.
            preview, risk = ask_preview_for_request(request, ask_previews)  # type: ignore[arg-type]
        # The expanded card's extra facts always come from the
        # PermissionRequest the ingress saw, held or not.
        detail = ask_detail_for_request(request, ask_previews)  # type: ignore[arg-type]
    decided = parked is not None and parked.decided
    if decided:
        # Answered from JR-Bar: the agent's own events have not closed the
        # request yet, so the approved tool may still be running, and a
        # second answer is refused (``stale_ask``) before anything is typed.
        # No surface may draw Approve, Deny or a reply field for it, and the
        # keystroke path's answer must not be offered in its place.
        answerable, replyable = False, False
    else:
        answerable, replyable = _answer_flags(
            request,
            answer_contracts,
            has_answer_handler,
            host_bundle_ids,
            # A held question is answered by picking its options
            # (``decision.choices``); its Approve/Deny stay the keystroke
            # path's to offer, exactly as before it was held.
            decision_parked=parked is not None and not parked.choices,
        )
    # The ask's exact episode identity: the canonical request key when the
    # operator state models one, ``None`` when it does not. A surface that
    # pins a card to ``request`` can have ``answer_ask`` verify the same
    # request is still live before anything is typed -- a session whose
    # provider swapped the prompt answers the NEW one, never the card's.
    request_identity = ask_request_identity(request)
    # An ask nobody has touched for ``stale_after_seconds`` is still an ask,
    # and still on every surface; it says it may be stale and offers Dismiss
    # (``ask_lifetime``). Both times are the Mac's own: when the request
    # opened and the newest thing its session said.
    last_activity_at = epoch(getattr(status, "updated_at", None))
    may_be_stale = getattr(status, "restored_ask", False) is True or (now is not None and (
        ask_standing(
            opened_at_epoch=opened_at,
            last_activity_epoch=last_activity_at,
            now_epoch=float(now),
            process_alive=process_alive is True,
            stale_after_seconds=stale_after_seconds,
        )
        is not AskStanding.CURRENT
    ))
    remote_ask = str(getattr(status, "agent_id", "") or "").startswith("remote:")
    document: dict[str, Any] = {
        "kind": kind,
        "opened_at": opened_at,
        "last_activity_at": last_activity_at,
        "stale": may_be_stale,
        "dismissible": (may_be_stale or quieted) and not remote_ask,
        **({"quieted": True} if quieted else {}),
        "summary": summary if isinstance(summary, str) else None,
        "answerable": answerable,
        "replyable": replyable,
        "request": request_identity,
        # The decide lane's hold, while the agent's permission hook waits on
        # JR-Bar: when it falls through to the agent's own prompt, whether
        # an Always allow can be sent, whether it was just answered, and a
        # held question's options.
        "decision": parked.document() if parked is not None else None,
        # What the agent wants to run, one bounded line, and a mark when it
        # is the kind of command that loses work if it runs by mistake --
        # from the held request, or from the PermissionRequest the ingress
        # saw for this exact request id.
        "preview": preview,
        "risk": risk,
        # What the card adds when the person expands it: the whole command,
        # a file edit's size, a plan. Null when the line says it all.
        "detail": detail,
    }
    if with_session:
        document = {"session": getattr(status, "agent_id", None), **document}
    return document


_SESSION_PHASES = {
    AgentMode.WORKING: "thinking",
    AgentMode.LONG_TASK_PROGRESS: "thinking",
    AgentMode.TOOL_RUNNING: "tool",
    AgentMode.WAITING_FOR_INPUT: "waiting",
    AgentMode.IDLE_READY: "idle",
    AgentMode.COMPLETED: "idle",
}


def session_document(
    status: object,
    *,
    operator_state: object,
    ask_ids: frozenset[str],
    extras: SessionExtras | None,
    workers: int,
    workers_waiting: int | None = None,
    parent_label: str | None = None,
    snoozed_until: float | None = None,
    answer_contracts: object = None,
    has_answer_handler: object = None,
    acknowledged: bool = False,
    now: float | None = None,
    ask_stale_after_seconds: float = ASK_MAY_BE_STALE_SECONDS,
) -> dict[str, Any]:
    mode = getattr(status, "mode", AgentMode.UNKNOWN)
    if not isinstance(mode, AgentMode):
        mode = AgentMode.UNKNOWN
    agent_id = str(getattr(status, "agent_id", ""))
    stale = bool(getattr(status, "stale", False))
    is_subagent = bool(getattr(status, "is_subagent", False))
    work = _work_for_status(operator_state, status)
    next_actor = getattr(getattr(work, "next_actor", None), "value", None)
    if next_actor is None:
        next_actor = (
            "user"
            if mode in (AgentMode.WAITING_FOR_INPUT, AgentMode.COMPLETED, AgentMode.BLOCKED_ERROR)
            else "provider"
        )
    updated_at = epoch(getattr(status, "updated_at", None))
    origin_label = getattr(status, "origin", None)
    origin = (extras.origin if extras is not None and extras.origin else None) or origin_document(
        origin_label if isinstance(origin_label, str) else None
    )
    provider = str(getattr(status, "provider", "unknown"))
    session_id = getattr(status, "session_id", None)
    cwd = getattr(status, "cwd", None) or (extras.cwd if extras is not None else None)
    event_name = getattr(status, "event_name", None)
    from .failure_policy import ended_without_failure, failure_signal_until
    from .project_names import project_name

    if ended_without_failure(status):
        mode = AgentMode.ENDED_UNCONFIRMED
        next_actor = "none"
    process_alive = extras.process_alive if extras is not None else None
    provider_ended = extras.provider_ended if extras is not None else None
    # A dead process without an end event is a session that stopped being
    # delivered, whatever its last mode said. A run that ended itself and
    # then exited -- every one-shot CLI turn -- is not stale, it is over.
    # A Stop that left a job running (long_task_progress) has not ended.
    if process_alive is False and (event_name not in END_EVENT_NAMES or mode is AgentMode.LONG_TASK_PROGRESS):
        stale = True
    # And the mirror, for the modes the silence timer acts on. ``stale``
    # means "the source stopped delivering and nobody can vouch for this
    # row"; the registry just did, this refresh, by finding the agent's
    # process in the table. A long tool run's row is OLD, not unvouched,
    # and the difference is not cosmetic: ``session_visibility`` ages a
    # stale row out of the list after ten quiet minutes, the aggregate
    # drops it from ``active``, and Clear offers to sweep it away -- three
    # ways to lose a session that is still running. ``since`` carries the
    # quiet. Finished and idle modes keep their own clocks, so that a
    # terminal left open does not pin a done row on screen for ever.
    if process_alive is True and mode in _LIVE_WORK_MODES:
        stale = False
    lifecycle = lifecycle_for_mode(
        mode,
        stale=stale,
        event_name=event_name if isinstance(event_name, str) else None,
        process_alive=process_alive,
        provider_ended=provider_ended,
    )
    # A provider-reported stop with no next actor is over even while its
    # process stays open. Only a silence-inferred end can recover from
    # process liveness.
    if mode is AgentMode.ENDED_UNCONFIRMED and next_actor == "none":
        lifecycle = "ended"
    # ``mode`` travels beside ``lifecycle`` and the app reads whichever is
    # more definite; a run demoted to ``ended`` must not still say
    # ``completed`` or it renders as Done with a green check.
    if lifecycle == "ended" and mode is AgentMode.COMPLETED:
        mode = AgentMode.ENDED_UNCONFIRMED
    # And the same rule the other way. A session the silence timer called
    # ``ended_unconfirmed`` whose process the registry can still see is not
    # over, so the mode beside the lifecycle must not say it is: the panel
    # would print "Ended", the aggregate would drop it from ``active``, and
    # the strip would stop showing work that is still happening. Working is
    # the honest word -- ``ended_unconfirmed`` only ever replaces a
    # working-shaped mode -- and ``since`` says how long it has been quiet.
    if lifecycle in ("active", "stale") and mode is AgentMode.ENDED_UNCONFIRMED:
        mode = AgentMode.WORKING
    failure_deadline = failure_signal_until(status)
    if failure_deadline is not None and now is not None and now >= failure_deadline:
        failure_deadline = None
    document: dict[str, Any] = {
        "id": agent_id,
        "provider": provider,
        "kind": "worker" if is_subagent else "main",
        "parent": getattr(status, "parent_agent_id", None) if is_subagent else None,
        "label": session_label(
            provider=provider,
            session_id=session_id,
            agent_id=agent_id,
            display_name=getattr(status, "display_name", None),
            cwd=cwd,
            extras=extras,
            is_worker=is_subagent,
            parent_label=parent_label,
            title=getattr(status, "session_title", None),
            project=getattr(status, "project", None),
        ),
        "short_id": short_session_id(
            agent_id if is_subagent else session_id, agent_id
        ),
        "cwd": cwd,
        "project": getattr(status, "project", None) or project_name(cwd),
        "mode": mode.value,
        "lifecycle": lifecycle,
        "failure_signal_until": failure_deadline,
        "next_actor": next_actor,
        "since": updated_at,
        "updated_at": updated_at,
        "started_at": epoch(getattr(status, "started_at", None)) or epoch(extras.started_at if extras else None),
        "last_activity_at": updated_at,
        "phase": _SESSION_PHASES.get(mode, "unknown") if not stale else "unknown",
        "stale": stale,
        "pid": extras.pid if extras is not None else None,
        "origin": origin,
        # A peer Mac's row is not locally actionable: nothing here can
        # raise its window or type its answer. The ``remote:<machine>:``
        # agent id is the namespace (``remote_peers.remote_agent_id``);
        # this flag just makes it wire-readable without string parsing.
        "remote": agent_id.startswith("remote:"),
        "ask": (
            ask_document(
                status,
                operator_state,
                with_session=False,
                answer_contracts=answer_contracts,
                has_answer_handler=has_answer_handler,
                host_bundle_ids=_extras_host_bundle_ids(extras),
                now=now,
                stale_after_seconds=ask_stale_after_seconds,
                process_alive=process_alive,
            )
            if agent_id in ask_ids
            else None
        ),
        "terminal": extras.terminal if extras is not None else None,
        "workers": workers,
        # The family mailbox's active snooze, when one covers this
        # session: the panel's "Snoozed until…" / Unsnooze read it.
        "snoozed_until": epoch(snoozed_until),
        "event": getattr(status, "event_name", None),
        "tool": getattr(status, "tool_name", None),
        "message": getattr(status, "message", None),
        # The separated record axes on the live session row too — the
        # tank's planner reads review/freshness for AQ21–AQ23 instead of
        # waiting for a roster fetch. Same ``session_axes`` the roster
        # rows carry, computed from the same fields.
        "axes": session_axes(
            lifecycle=lifecycle,
            stale=stale,
            updated_at=updated_at,
            acknowledged=acknowledged,
        ),
    }
    ask = document["ask"]
    document["ask_kind"] = ask.get("kind") if ask else None
    thread_id = getattr(status, "t3_thread_id", None)
    if thread_id:
        document["t3_thread_id"] = thread_id
    if getattr(status, "quota_working", None) is False:
        document["quota_working"] = False
    work_key = getattr(status, "work_key", None)
    if type(work_key) is WorkKey and work_key.source_key.adapter_id == "t3code":
        document["source_integration"] = "t3code"
    if workers_waiting is not None and not is_subagent:
        # Beside ``workers``: how many of them wait on a request that stays
        # quiet. Only a main row says it, and a caller that cannot tell leaves
        # it out so the app shows nothing rather than a false zero.
        document["workers_waiting"] = max(0, int(workers_waiting))
    cause = getattr(getattr(status, "terminal_cause", None), "value", None)
    if cause in {"claude_rate_limit", "codex_usage_limit", "capacity_limit"}:
        document["terminal_cause"] = cause

    return document


def primary_window(windows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The window a provider's forecast is about: the 5h one when reported,
    else the first (the app's ``UsageCenterStore.primaryWindow`` rule)."""
    for window in windows:
        if str(window.get("name") or "").lower() == "5h":
            return window
    return windows[0] if windows else None


def _provider_supports_quota(provider_id: object) -> bool:
    """Whether a quota collector exists for this provider at all.

    Read off ``provider_usage_platform``'s descriptors rather than the
    snapshot's own claims: a provider with no collector must never report
    ``quota_source: true``, whatever the last reading said.
    """
    from .provider_usage_platform import provider_descriptors

    if not isinstance(provider_id, str):
        return False
    for descriptor in provider_descriptors():
        if descriptor.provider_id == provider_id:
            return bool(descriptor.supports_quota)
    return False


def _snapshot_has_quota_source(snapshot: object) -> bool:
    """Whether THIS reading could carry a quota: the provider has a quota
    collector, and the collector did not say this account has none.

    OpenCode is the case that needs the second half: its collector exists,
    but without an OpenCode Go key (or with a Zen key that has no Go
    subscription) it reports ``unsupported``. The app must then draw no
    meter at all rather than an empty one.
    """
    from .provider_availability import NO_QUOTA_REASONS

    if not _provider_supports_quota(getattr(snapshot, "provider_id", None)):
        return False
    if getattr(snapshot, "reason_code", None) in NO_QUOTA_REASONS:
        # Whatever state carried it, "this plan has no quota" is the answer.
        return False
    state = getattr(getattr(snapshot, "state", None), "value", getattr(snapshot, "state", None))
    return state != "unsupported"


def _is_detail_lane(lane: object) -> bool:
    from .provider_usage_parsers import DETAIL_LANE_IDS

    return (getattr(lane, "lane_id", None) in DETAIL_LANE_IDS
            or (getattr(lane, "provider_id", None) == "factory" and getattr(lane, "scope", None) == "core"))


def working_by_provider(rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """How many of this Mac's agents are spending each provider's quota now.

    Workers count under their own provider. A worker that says it waits with
    no ask on its row is working: nobody was given a question.
    """
    counts: dict[str, int] = {}
    working = {mode.value for mode in _WORKING_MODES}
    for row in rows:
        if row.get("remote") or row.get("stale") or row.get("quiet") or row.get("quota_working") is False:
            continue
        ask = row.get("ask")
        if ask and not ask.get("quieted"):
            continue
        mode = row.get("mode")
        if mode in working or (row.get("kind") == "worker" and mode == AgentMode.WAITING_FOR_INPUT.value):
            provider = str(row.get("provider"))
            counts[provider] = counts.get(provider, 0) + 1
    return counts


def usage_document(
    usage_state: object,
    *,
    usage_samples: object = None,
    working: Mapping[str, int] | None = None,
    now: float | None = None,
    privacy_mode: bool | None = None,
    detected_agents: Mapping[str, bool] | None = None,
    hidden_usage_instances: frozenset[tuple[str, str]] = frozenset(),
) -> dict[str, Any] | None:
    """``state.usage``. With a ``UsageSampleBuffer`` every measured window
    gets a ``forecast``; without one it stays null. ``working`` is
    ``working_by_provider`` for the sessions beside it."""
    if usage_state is None:
        return None
    providers = []
    for snapshot in getattr(usage_state, "snapshots", ()) or ():
        windows = []
        lanes = list(getattr(snapshot, "lanes", ()) or ())
        # A model-scoped lane with its own id ("fable-only") shares its
        # reset with the account-wide window of the same horizon; that
        # sibling names the horizon ("7d Fable").
        horizon_by_reset: dict[float, str] = {}
        for lane in lanes:
            if getattr(lane, "model", None):
                continue
            base = usage_window_name(getattr(lane, "lane_id", None), getattr(lane, "label", None))
            reset = epoch(getattr(lane, "reset_at", None))
            if base in ("5h", "7d", "Daily", "Monthly") and reset is not None:
                horizon_by_reset.setdefault(round(reset), base)
        provider_id = getattr(snapshot, "provider_id", "unknown")
        for lane in lanes:
            remaining = getattr(lane, "remaining_percent", None)
            lane_id = getattr(lane, "lane_id", None)
            model = getattr(lane, "model", None)
            reset = epoch(getattr(lane, "reset_at", None))
            sibling = horizon_by_reset.get(round(reset)) if reset is not None else None
            if model and sibling is not None and str(lane_id or "").lower() not in USAGE_WINDOW_NAMES:
                lane_id = sibling
            used_pct = (
                round(100.0 - float(remaining), 1) if remaining is not None else None
            )
            elapsed = now is not None and reset is not None and reset <= now
            last_used_pct = used_pct if elapsed else None
            if elapsed:
                used_pct = None
            # Every measured window gets its own forecast, keyed on the
            # lane id the samples were recorded under (not the sibling's
            # display name), so a 7d graph does not have to wait for the
            # primary 5h card's verdict.
            window_forecast = None
            if usage_samples is not None and now is not None:
                try:
                    window_forecast = usage_samples.forecast(
                        snapshot, lane, now=now, working=working,
                        live=getattr(getattr(snapshot, "state", None), "value", None) != "stale",
                    )
                except Exception:
                    window_forecast = None
            windows.append(
                {
                    "name": usage_window_name(lane_id, getattr(lane, "label", None), model),
                    "id": getattr(lane, "lane_id", None),
                    "used_pct": used_pct,
                    "elapsed": elapsed,
                    "last_used_pct": last_used_pct,
                    "resets_at": epoch(getattr(lane, "reset_at", None)),
                    "scope": getattr(lane, "scope", None),
                    "model": getattr(lane, "model", None),
                    # False for a lane the provider's own catalog does not
                    # know: it is evidence, never an applicable constraint
                    # (S6.1: unclassified lanes must not drive decisions).
                    "bindable": getattr(lane, "bindable", True) is not False,
                    "forecast": window_forecast,
                    # Which source read this window ("claude-oauth",
                    # "claude-statusline", "cliproxy"): the card names a
                    # stand-in source instead of passing it off as direct.
                    "source": getattr(lane, "source_id", None),
                    # True for a figure the provider reports only for
                    # reference (OpenCode Go's monthly): a line under the
                    # rings, never a ring of its own.
                    "detail": _is_detail_lane(lane),
                }
            )
        state = getattr(getattr(snapshot, "state", None), "value", None)
        account_label = getattr(snapshot, "account_label", None)
        account_plan = getattr(snapshot, "account_plan", None)
        forecast = None
        primary = primary_window(windows)
        if primary is not None:
            forecast = primary.get("forecast")
        # The lane worth watching is not the one named "5h", it is the
        # one with the least headroom -- among windows the provider's own
        # catalog knows (``bindable``) and actually measured. Named on the
        # wire with its reason so the app can say why (S6.4); None when
        # nothing applicable was measured. A window whose reset has passed
        # describes a window that is over, so it cannot win however full it
        # last read (it stays in `windows`, unchanged); a window with no
        # reset time never lapses.
        constrained = None
        candidates = [
            window
            for window in windows
            if window["bindable"]
            and window["used_pct"] is not None
            and (
                now is None
                or window["resets_at"] is None
                or window["resets_at"] > now
            )
        ]
        if candidates:
            pick = max(candidates, key=lambda window: window["used_pct"])
            constrained = {
                "id": pick["id"],
                "name": pick["name"],
                "used_pct": pick["used_pct"],
                "resets_at": pick["resets_at"],
                "reason": "only_measured" if len(candidates) == 1 else "least_headroom",
                "candidates": len(candidates),
            }
        # `observed_at` is when the daemon last asked; `read_at` is when the
        # numbers on this row were read. A retained stale reading is
        # re-stamped with each failed poll's time, so only `read_at` can say
        # how old it really is. A snapshot that names no read time was read
        # when it was observed, and a read time is never later than the
        # attempt that carried it.
        observed_at = epoch(getattr(snapshot, "observed_at", None))
        read_at = epoch(getattr(snapshot, "read_at", None))
        if read_at is None:
            read_at = observed_at
        elif observed_at is not None:
            read_at = min(read_at, observed_at)
        providers.append(
            {
                "id": provider_id,
                "instance": getattr(snapshot, "source_instance_id", "default"),
                # False for a provider with no quota collector at all, so a
                # "show meters" control can hide instead of drawing dead.
                "quota_source": _snapshot_has_quota_source(snapshot),
                # The app's UsageAccount block: {plan, label, fidelity}.
                # `plan` is the provider's own word for the subscription
                # ("pro", "Max 20x"), never inferred from which windows
                # arrived -- which windows an account HAS follows from the
                # plan, not the other way round. The block is emitted as soon
                # as either half is known.
                "account": (
                    {
                        "plan": account_plan,
                        "label": account_label if isinstance(account_label, str) and account_label else None,
                        "fidelity": "stale" if state == "stale" else "official",
                    }
                    if (isinstance(account_label, str) and account_label)
                    or (isinstance(account_plan, str) and account_plan)
                    else None
                ),
                "windows": windows,
                "constrained": constrained,
                "fidelity": "stale" if state == "stale" else "official",
                "state": state,
                # The status-feed incident the usage runtime stamped on
                # this snapshot ("Anthropic: Elevated errors") — already
                # None on a stale or unanswered feed, so the wire never
                # invents one.
                "incident": getattr(snapshot, "incident", None),
                # Unused limit-reset credits the provider reports (a Codex
                # reset credit): a count only; nothing here redeems one.
                "reset_credits": getattr(snapshot, "reset_credits", None),
                "reason": getattr(snapshot, "reason_code", None),
                "action": getattr(snapshot, "action_label", None),
                "observed_at": observed_at,
                "read_at": read_at,
                "token_history_state": getattr(snapshot, "token_history_state", None),
                "tokens": {
                    "input": getattr(snapshot, "input_tokens", 0),
                    "cached_input": getattr(snapshot, "cached_input_tokens", 0),
                    "output": getattr(snapshot, "output_tokens", 0),
                },
                "estimated_cost_usd": getattr(snapshot, "estimated_cost_usd", None),
                "credits_remaining": getattr(snapshot, "credits_remaining", None),
                "forecast": forecast,
            }
        )
        from .provider_availability import availability_document

        if hasattr(snapshot, "effective_read_at"):
            providers[-1].update(availability_document(
                snapshot, now=now if now is not None else snapshot.observed_at,
                installed=(detected_agents or {}).get(provider_id),
                hidden=snapshot.identity in hidden_usage_instances,
            ))
    return {
        **({"privacy_mode": privacy_mode} if privacy_mode is not None else {}),
        "refreshed_at": epoch(getattr(usage_state, "refreshed_at", None)),
        "next_refresh_at": epoch(getattr(usage_state, "next_refresh_at", None)),
        "refreshing": bool(getattr(usage_state, "refreshing", False)),
        "providers": providers,
    }


#: The contribution sources, in the app's words. `manual` is the panel's
#: own "Quiet" menu (a `quiet` command), so it reads "override"; both
#: Focus kinds read "focus" -- the named-vs-OS distinction is the
#: schedule page's business, not a footer's.
_FOCUS_SOURCE_WORDS = {
    "manual": "override",
    "schedule": "schedule",
    "macos_focus": "focus",
    "named_focus": "focus",
}


def focus_document(
    dnd_projection: object, *, override_until: object = None, override_revision: str | None = None,
    until_focus: object = None,
) -> dict[str, Any]:
    """``state.focus``: the quiet state in the words the panel reads.

    ``mode`` is the active quiet mode (``pause``, ``dim``, ``mute``,
    ``dark``, ``asks_only``) or the literal ``"off"`` -- never null and
    never "normal", so `mode == "off"` is the one test a reader needs.
    ``source`` is ``override`` (the panel's quiet menu), ``schedule`` or
    ``focus``; null while nothing quiet is in effect. ``until`` answers
    "when does this quiet end": an override knows its own expiry, a
    schedule's ``next_transition`` is the interval's end while it is in
    effect, and with nothing in effect the next transition is a quiet
    period *starting* -- which a reader would paint as an end time, so
    the field is null then.

    ``until_focus`` is the Focus whose end ends the override (a
    ``DndOverride``), so ``until`` is only the latest it can run.

    ``display`` is the lights' admission; ``outbound`` is the admission for
    banners, sounds and webhooks by kind class (``all``, ``critical``,
    ``asks``, ``none``). The two differ when Mute is composed with a mode
    that keeps the lights on, so a reader never derives one from the other.
    """
    contributions = getattr(dnd_projection, "contributions", ()) or ()
    mode: str | None = None
    source: str | None = None
    for contribution in contributions:
        contribution_mode = getattr(getattr(contribution, "mode", None), "value", None)
        if contribution_mode:
            mode = contribution_mode
            source = getattr(getattr(contribution, "source", None), "value", None)
            break
    if source is None:
        sources = getattr(dnd_projection, "active_sources", ()) or ()
        if sources:
            source = getattr(sources[0], "value", None)
    next_transition = epoch(getattr(dnd_projection, "next_transition_epoch", None))
    from .dnd_policy import INDEFINITE_DND_OVERRIDE_EPOCH

    if source == "manual" and override_until == INDEFINITE_DND_OVERRIDE_EPOCH:
        until = None
    elif not contributions:
        until = None
    elif source == "manual":
        until = epoch(override_until) or next_transition
    else:
        until = next_transition
    return {
        **({"override_revision": override_revision} if override_revision is not None else {}),
        "mode": mode or "off",
        "source": _FOCUS_SOURCE_WORDS.get(source, source) if source else None,
        "until": until,
        "until_focus": None if until_focus is None else {
            "id": until_focus.focus, "name": until_focus.focus_name, "started": until_focus.focus_started,
        },
        "display": getattr(getattr(dnd_projection, "display_admission", None), "value", None),
        "outbound": getattr(getattr(dnd_projection, "outbound_admission", None), "value", None),
        "brightness_factor": getattr(dnd_projection, "brightness_factor", None),
        "banner_allowed": getattr(dnd_projection, "banner_allowed", None),
        "audible_allowed": getattr(dnd_projection, "audible_allowed", None),
        "summary": getattr(dnd_projection, "summary", None),
    }


def device_document(device: DeviceFacts) -> dict[str, Any]:
    document: dict[str, Any] = {"id": device.id, "kind": device.kind}
    for key in ("name", "path", "leds", "connected", "enabled", "brightness", "linked", "last_write", "error"):
        value = getattr(device, key)
        if value is not None or key in ("error",):
            document[key] = value
    return document


# What ``session_name_parts`` reads of a row. Whether the row is a worker
# shows in the grouping, which is compared as well.
_NAMED_FROM = ("provider", "session_id", "display_name", "cwd", "session_title", "project", "started_at")


class StateProjectionMemo:
    """Reuse stable slices while their typed input facts are unchanged."""

    def __init__(self) -> None:
        self._devices_key = None
        self._device_rows = ()
        self._focus_key = None
        self._focus = {}
        #: The rows of the last frame, each beside what it was made from.
        self.sessions: dict[str, tuple[tuple, dict[str, Any]]] = {}
        self._names_key = None
        self._names = {}, {}
        self._targets_key = None
        self._targets = {}
        self.checks: Counter[str] = Counter()

    def check(self, rows, fresh) -> None:
        """Count what differs from ``fresh``, rows made without this memo, and
        forget everything remembered about sessions."""
        found = {row["id"]: row for row in rows}
        differing = Counter(name for row in fresh for name in row.keys() | found[row["id"]].keys()
                            if row.get(name) != found[row["id"]].get(name))
        self.checks.update({**differing, "checks": 1, "checks_that_differed": int(bool(differing))})
        self.sessions, self._names_key, self._targets_key = {}, None, None

    def check_counts(self) -> dict[str, object]:
        """For ``jrbar doctor``: field names and counts, never a row's content."""
        counts = dict(self.checks)
        return {"checks": counts.pop("checks", 0), "differed": counts.pop("checks_that_differed", 0),
                "fields": counts}

    def devices(self, devices) -> list[dict[str, Any]]:
        facts = tuple(devices)
        if facts != self._devices_key:
            self._device_rows = tuple(device_document(device) for device in facts)
            self._devices_key = facts
        # The caller adds live write-health counters to each frame.
        return [dict(row) for row in self._device_rows]

    def focus(self, projection, **override) -> dict[str, Any]:
        from .dnd_policy import DndProjection

        if projection is not None and type(projection) is not DndProjection:
            return focus_document(projection, **override)
        facts = projection, override
        if facts != self._focus_key:
            self._focus = focus_document(projection, **override)
            self._focus_key = facts
        return dict(self._focus)


    def names(self, statuses, extras_by_id, resolution) -> tuple[dict[str, str], dict[str, Any]]:
        facts = {
            status.agent_id: (*(getattr(status, name, None) for name in _NAMED_FROM), extras_by_id.get(status.agent_id))
            for status in statuses
        }, resolution
        if facts != self._names_key:
            self._names = session_name_parts(statuses, extras_by_id=extras_by_id, group_resolution=resolution)
            self._names_key = facts
        return self._names

    def open_targets(self, statuses, resolution, *, now) -> dict[str, Any]:
        from .session_navigation import t3_open_targets

        facts = {status.agent_id: (getattr(status, "t3_thread_id", None), getattr(status, "t3_open_url", None))
                 for status in statuses}, resolution
        if facts != self._targets_key:
            self._targets = t3_open_targets(statuses, now=now, resolution=resolution)
            self._targets_key = facts
        return self._targets


def _agent_group_resolution(snapshot, *, now):
    from .agent_groups import resolve_agent_groups

    cached = getattr(snapshot, "agent_group_resolution", None)
    if cached is not None:
        return cached
    collected_at = getattr(snapshot, "collected_at", None)
    lineage_now = collected_at.timestamp() if isinstance(collected_at, datetime) else now
    if lineage_now is None:
        lineage_now = max((status.updated_at.timestamp() for status in getattr(snapshot, "statuses", ())), default=0)
    return resolve_agent_groups(
        (*getattr(snapshot, "statuses", ()), *getattr(snapshot, "stale_statuses", ())),
        now=lineage_now,
    )


def _mark_quiet_agents(rows: list[dict[str, Any]], quiet_after: Mapping[str, float | None], *, now: float) -> None:
    """Put ``quiet`` on the working rows that have gone silent
    (``quiet_agents``). ``mode`` stays the agent's last word, and only
    ``working`` can go quiet: the other two working modes mean a tool just
    started, or a job is running in the background."""
    heard = {row["id"]: row["updated_at"] for row in rows}
    for row in rows:
        at = row["updated_at"]
        if row["mode"] != AgentMode.WORKING.value or row["stale"] or row["remote"] or row["ask"] or at is None:
            continue
        if row["provider"] == "devin" and row["kind"] == "worker":
            # A Devin worker's tool calls arrive under its parent's name.
            at = max(at, heard.get(row["parent"]) or at)
        after = quiet_after.get(row["id"], DOUBTFUL_QUIET_SECONDS)
        if after is not None and now - at >= after:
            row["quiet"] = True


def _apply_agent_group_rows(rows, group_statuses, group_resolution, ask_ids, quiet_worker_ids):
    group_by_member = {member: group for group in group_resolution.groups for member in group.members}
    statuses_by_id = {status.agent_id: status for status in group_statuses}
    live_workers_by_group = {}
    working_groups = set()
    heard_groups = set()
    quiet = {row["id"] for row in rows if row.get("quiet")}
    for group in group_resolution.groups:
        live_workers = set()
        for member in group.members:
            status = statuses_by_id.get(member)
            if status is None or getattr(status, "stale", False):
                continue
            mode = getattr(status, "mode", AgentMode.UNKNOWN)
            if mode in _WORKING_MODES:
                working_groups.add(group.id)
                if member not in quiet:
                    heard_groups.add(group.id)
            if member not in quiet and member != group.root_work_key and (
                mode in _WORKING_MODES or mode is AgentMode.WAITING_FOR_INPUT
            ):
                live_workers.add(member)
        live_workers_by_group[group.id] = live_workers
    for row in rows:
        group = group_by_member.get(row["id"])
        row["group_id"] = group.id if group else None
        row["unlinked_worker"] = row["id"] in group_resolution.unlinked_workers
        if row["unlinked_worker"]:
            row["parent"] = None
            row["failure_signal_until"] = None
        if group:
            is_child = row["id"] != group.root_work_key
            row["kind"] = "worker" if is_child else "main"
            row["parent"] = group.root_work_key if is_child else None
            if is_child:
                row["failure_signal_until"] = None
            live_workers = live_workers_by_group[group.id]
            row["workers"] = 0 if is_child else len(live_workers)
            if not is_child:
                if group.id in heard_groups:
                    row.pop("quiet", None)
                if quiet_worker_ids is not None:
                    row["workers_waiting"] = len(live_workers & quiet_worker_ids)
                if (row["id"] not in ask_ids
                        and (row["stale"] or row["mode"] not in {mode.value for mode in _WORKING_MODES})
                        and row["mode"] != AgentMode.BLOCKED_ERROR.value
                        and group.id in working_groups):
                    # Group activity must not charge an idle root's provider.
                    row["quota_working"] = False
                    row["mode"] = AgentMode.WORKING.value
                    row["lifecycle"] = "active"
                    row["stale"] = False
                    if group.id not in heard_groups:
                        row["quiet"] = True


def project_session_rows(
    snapshot: object,
    *,
    ask_statuses: Iterable[object] = (),
    operator_state: object = None,
    extras_by_id: dict[str, SessionExtras] | None = None,
    snoozed_until_by_id: dict[str, float] | None = None,
    answer_contracts: object = None,
    has_answer_handler: object = None,
    acknowledged_keys: object = (),
    quiet_worker_ids: frozenset[str] | None = None,
    now: float | None = None,
    ask_stale_after_seconds: float = ASK_MAY_BE_STALE_SECONDS,
    group_resolution: object = None,
    memo: StateProjectionMemo | None = None,
) -> tuple[list[dict[str, Any]], frozenset[str]]:
    """Every session the snapshot knows, projected — before panel visibility.

    This is the roster's source: ``state.sessions`` applies
    ``filter_visible_sessions`` to what this returns, and ``list_roster``
    publishes it whole. Same dedupe (provider-namespaced ``agent_id``,
    install probes excluded), same worker counts and parent labels, same
    ``session_document`` per row — the panel's filter is a view on top of
    these rows, never a different set of facts. ``ask_ids`` is the set of
    session ids carrying a live ask (the pin ``session_visibility``
    honours).

    ``quiet_worker_ids`` are the sub-agents blocked on a request that worker
    asks keep quiet (``attention.quiet_waiting_worker_ids``). Each main row
    counts its live ones as ``workers_waiting``. ``None`` means the caller
    cannot tell, and no row then carries the key.
    """
    extras_by_id = extras_by_id or {}
    statuses: list[object] = []
    seen: set[str] = set()
    for status in list(getattr(snapshot, "statuses", ()) or ()) + list(
        getattr(snapshot, "stale_statuses", ()) or ()
    ):
        agent_id = str(getattr(status, "agent_id", ""))
        if not agent_id or agent_id in seen:
            continue
        if str(getattr(status, "session_id", "") or agent_id).endswith("-install-probe"):
            # The installer's self-test hits the live daemon; it is not a session.
            continue
        seen.add(agent_id)
        statuses.append(status)
    ask_ids = frozenset(str(getattr(status, "agent_id", "")) for status in ask_statuses)
    workers_by_parent: dict[str, int] = {}
    waiting_by_parent: dict[str, int] = {}
    for status in statuses:
        if getattr(status, "is_subagent", False) and not getattr(status, "stale", False):
            mode = getattr(status, "mode", None)
            if mode in _WORKING_MODES or mode is AgentMode.WAITING_FOR_INPUT:
                parent = getattr(status, "parent_agent_id", None)
                if parent:
                    workers_by_parent[parent] = workers_by_parent.get(parent, 0) + 1
                    if quiet_worker_ids and str(getattr(status, "agent_id", "")) in quiet_worker_ids:
                        waiting_by_parent[parent] = waiting_by_parent.get(parent, 0) + 1
    labels_by_id: dict[str, str] = {}
    ordered = sorted(statuses, key=lambda status: bool(getattr(status, "is_subagent", False)))
    documents_by_id: dict[str, dict[str, Any]] = {}
    from .failure_policy import failure_signal_until

    acknowledged_at_by_id = acknowledged_epoch_by_session(acknowledged_keys or ())
    claude = getattr(operator_state, "claude_observations", None)
    claude_sessions = dict(claude.sessions) if claude is not None else {}
    last_rows = {}
    if memo is not None:
        last_rows, memo.sessions = memo.sessions, {}
    for status in ordered:
        agent_id = str(getattr(status, "agent_id", ""))
        parent = getattr(status, "parent_agent_id", None) if getattr(status, "is_subagent", False) else None
        facts = {
            "extras": extras_by_id.get(agent_id),
            "workers": workers_by_parent.get(agent_id, 0),
            "workers_waiting": None if quiet_worker_ids is None else waiting_by_parent.get(agent_id, 0),
            "parent_label": labels_by_id.get(str(parent)) if parent else None,
            "snoozed_until": (snoozed_until_by_id or {}).get(agent_id),
            "acknowledged": agent_id in acknowledged_at_by_id,
        }
        # An ask and a failure signal read the clock, so those rows are always
        # projected. Of the session's work only its next actor is read.
        steady = memo is not None and agent_id not in ask_ids and failure_signal_until(status) is None
        inputs = status, getattr(_work_for_status(operator_state, status), "next_actor", None), facts
        last = last_rows.get(agent_id) if steady else None
        if last is not None and last[0] == inputs:
            document = last[1]
        else:
            document = session_document(
                status,
                operator_state=operator_state,
                ask_ids=ask_ids,
                answer_contracts=answer_contracts,
                has_answer_handler=has_answer_handler,
                now=now,
                ask_stale_after_seconds=ask_stale_after_seconds,
                **facts,
            )
        if steady:
            memo.sessions[agent_id] = inputs, document
            document = dict(document)
        if document["provider"] == "claude" and document["kind"] == "main" and not document["remote"]:
            activity = claude_sessions.get(getattr(status, "session_id", None))
            if activity is not None and (facts := activity.document()):
                document["claude_activity"] = facts
        labels_by_id[agent_id] = document["label"]
        documents_by_id[agent_id] = document
    rows = [documents_by_id[str(getattr(status, "agent_id", ""))] for status in statuses]
    resolution = group_resolution or _agent_group_resolution(snapshot, now=now)
    if now is not None:
        _mark_quiet_agents(rows, getattr(snapshot, "quiet_after", {}), now=now)
    _apply_agent_group_rows(rows, statuses, resolution, ask_ids, quiet_worker_ids)
    if memo is not None:
        names = _distinct_names(*memo.names(statuses, extras_by_id, resolution))
        open_targets = memo.open_targets(statuses, resolution, now=now)
    else:
        from .session_navigation import t3_open_targets

        names = session_names(statuses, extras_by_id=extras_by_id, group_resolution=resolution, now=now)
        open_targets = t3_open_targets(statuses, now=now, resolution=resolution)
    for row in rows:
        row["label"] = names[row["id"]]
        target = open_targets.get(row["id"])
        row["open_target"] = target.to_dict() if target is not None else None
        row["open_target_reason"] = target.reason if target else (
            "unproven_worker_provider_route" if row.get("unlinked_worker") else "provider_route"
        )
    return rows, ask_ids


def build_state_document(
    *,
    now: float,
    generation: int,
    snapshot: object,
    ask_statuses: tuple[object, ...] | list[object],
    unseen_completion_ids: frozenset[str] | set[str] | tuple[str, ...],
    operator_state: object = None,
    devices: tuple[DeviceFacts, ...] | list[DeviceFacts] = (),
    usage_state: object = None,
    power: PowerFacts | None = None,
    dnd_projection: object = None,
    escalation: EscalationFacts | None = None,
    intake_report: object = None,
    settings_generation: int = 0,
    extras_by_id: dict[str, SessionExtras] | None = None,
    peers: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
    deck: dict[str, Any] | None = None,
    usage_samples: object = None,
    usage_privacy_mode: bool | None = None,
    acknowledged_keys: object = (),
    snoozed_until_by_id: dict[str, float] | None = None,
    dnd_override_until: object = None,
    dnd_override_revision: str | None = None,
    dnd_until_focus: object = None,
    answer_contracts: object = None,
    has_answer_handler: object = None,
    detected_agents: Mapping[str, bool] | None = None,
    hidden_usage_instances: frozenset[tuple[str, str]] = frozenset(),
    catalog_generation: int | None = None,
    provider_updates: Mapping[str, Mapping[str, Any]] | None = None,
    quiet_worker_ids: frozenset[str] | None = None,
    ask_stale_after_seconds: float = ASK_MAY_BE_STALE_SECONDS,
    projection_memo: StateProjectionMemo | None = None,
    check_memo: bool = False,
) -> dict[str, Any]:
    """The full ``state`` frame. ``snapshot`` is a MonitorSnapshot-shaped
    object; ``deck`` is ``core_deck.build_deck_document``'s ``state.deck``;
    ``usage_samples`` is the daemon's ``UsageSampleBuffer`` for forecasts;
    ``acknowledged_keys`` are the Clear Agents receipts
    (``ClearAgentsState.acknowledged_keys``) that keep cleared rows out of
    the list.

    ``sessions`` holds only what the panel should be looking at: live
    sessions, plus finished ones nobody has acknowledged yet. Everything
    older is in ``list_history``, and ``hidden_count`` says how many main
    sessions that is (see ``completion_visibility``).

    ``check_memo`` makes every row again without ``projection_memo``, counts
    what differs, and uses the new rows."""
    unusable_hooks = dict(getattr(snapshot, "unusable_hooks", ()))
    group_resolution = _agent_group_resolution(snapshot, now=now)
    project = partial(
        project_session_rows, snapshot,
        ask_statuses=ask_statuses,
        operator_state=operator_state,
        extras_by_id=extras_by_id,
        snoozed_until_by_id=snoozed_until_by_id,
        answer_contracts=answer_contracts,
        has_answer_handler=has_answer_handler,
        acknowledged_keys=acknowledged_keys,
        quiet_worker_ids=quiet_worker_ids,
        now=now,
        ask_stale_after_seconds=ask_stale_after_seconds,
        group_resolution=group_resolution,
    )
    projected, ask_ids = project(memo=projection_memo)
    if check_memo and projection_memo is not None:
        fresh, _ = project()
        projection_memo.check(projected, fresh)
        projected = fresh
    extras_by_id = extras_by_id or {}
    # An ask is the loudest thing the panel can show, so visibility never
    # gets to evict the row that carries one: a session with a live ask
    # stays listed however stale or acknowledged it is. Without this the
    # header counted an ask and the strip pulsed amber for a session the
    # panel had no row for.
    sessions, hidden_count, visible_completion_ids = filter_visible_sessions(
        projected,
        now=now,
        acknowledged_at_by_id=acknowledged_epoch_by_session(acknowledged_keys or ()),
        pinned_ids=ask_ids,
    )
    listed_ids = {str(session.get("id") or "") for session in sessions}
    # The other half of the invariant. ``ask_statuses`` comes from the
    # attention projection and ``snapshot`` from the collector: two
    # captures that drift, so an ask can name a session the snapshot no
    # longer carries at all. Pinning cannot save a row that was never
    # projected, and a dangling ask is worse than a dropped one -- it is a
    # amber light with nothing behind it.
    asks = [
        ask_document(
            status,
            operator_state,
            with_session=True,
            answer_contracts=answer_contracts,
            has_answer_handler=has_answer_handler,
            host_bundle_ids=_extras_host_bundle_ids(
                extras_by_id.get(str(getattr(status, "agent_id", "") or ""))
            ),
            now=now,
            stale_after_seconds=ask_stale_after_seconds,
            process_alive=getattr(
                extras_by_id.get(str(getattr(status, "agent_id", "") or "")),
                "process_alive",
                None,
            ),
        )
        for status in ask_statuses
        if str(getattr(status, "agent_id", "") or "") in listed_ids
    ]
    # Pointer-stable ordering (T41): sort by when the ask OPENED, not by
    # the row's updated_at -- a provider that keeps re-emitting a pending
    # prompt must not shuffle a card out from under the pointer. New asks
    # land after older ones; an open card's slot never retargets.
    asks.sort(key=_pointer_stable_ask_key)
    # News is only news while the row that carries it is on screen: a
    # completion that aged out or was cleared stops counting here too.
    unseen = sorted(set(unseen_completion_ids) & set(visible_completion_ids))
    power = power or PowerFacts(False, "never", False, False)
    escalation = escalation or EscalationFacts()
    counts = aggregate_counts(sessions, asks=asks, ready_ids=unseen)
    document = {
        "t": "state",
        "v": PROTOCOL_VERSION,
        "generation": int(generation),
        "now": float(now),
        "aggregate": {"mode": aggregate_mode(counts), **counts},
        "sessions": sessions,
        "agent_groups": [group.to_dict() for group in group_resolution.groups
                         if listed_ids.intersection(group.members)],
        "hidden_count": int(hidden_count),
        "asks": asks,
        "devices": (projection_memo.devices(devices) if projection_memo is not None
                    else [device_document(device) for device in devices]),
        "usage": usage_document(usage_state, usage_samples=usage_samples, now=now,
                                working=working_by_provider(sessions),
                                privacy_mode=usage_privacy_mode, detected_agents=detected_agents,
                                hidden_usage_instances=hidden_usage_instances),
        "power": {
            "keep_awake": bool(power.keep_awake),
            "closed_lid": {
                "policy": power.closed_lid_policy,
                "holding": bool(power.closed_lid_holding),
                "helper_installed": bool(power.helper_installed),
            },
        },
        "focus": (projection_memo.focus if projection_memo is not None else focus_document)(
            dnd_projection, override_until=dnd_override_until,
            override_revision=dnd_override_revision, until_focus=dnd_until_focus,
        ),
        "escalation": {
            "stage": escalation_stage_name(escalation.stage),
            "since": epoch(escalation.since),
        },
        "health": {
            "hooks": hook_health(intake_report),
            "managed_hooks": managed_hooks(intake_report),
            **({"provider_local": local_health} if (
                (claude := getattr(operator_state, "claude_observations", None)) is not None
                and (local_health := claude.health_document(now))
            ) else {}),
            # Whether each agent was actually found on this Mac (the
            # installed-agent inventory), so the Agents page can say
            # "not installed" instead of implying a dead hook.
            "detected": {
                str(provider): bool(detected)
                for provider, detected in (detected_agents or {}).items()
            },
            "sources": {
                str(getattr(intake, "provider", "")): {
                    "fresh": bool(getattr(intake, "delivering", False)),
                    # Duration-shaped, so it goes through the same bound as
                    # ``seconds_in_state``: no field says "56 years".
                    "heard_age_seconds": bounded_duration(
                        getattr(intake, "heard_age_seconds", None), digits=None
                    ),
                    # The moment itself: stable between events, so a client
                    # ages it on its own clock.
                    "heard_at": epoch(getattr(intake, "event_accepted_at", None)),
                    **({"unusable_hook_records": count} if (
                        count := unusable_hooks.get(str(getattr(intake, "provider", "")), 0)
                    ) else {}),
                }
                for intake in (getattr(intake_report, "providers", ()) or ())
            },
            "intake": (
                {
                    "hook_state": getattr(
                        getattr(getattr(intake_report, "hook_state", None), "code", None), "value", None
                    ),
                    "source_health": getattr(
                        getattr(getattr(intake_report, "source_health", None), "code", None), "value", None
                    ),
                    "silence_seconds": getattr(intake_report, "silence_seconds", None),
                }
                if intake_report is not None
                else None
            ),
        },
        "peers": list(peers),
        "unseen_completions": unseen,
        "settings_generation": int(settings_generation),
    }
    if catalog_generation is not None:
        # Moves when the effect registry, packs or assignments change, so a
        # client can reload its catalog without reconnecting.
        document["catalog_generation"] = int(catalog_generation)
    if provider_updates is not None:
        # What each agent CLI's updater last did (provider_updates.py): moves
        # only with a phase, a version or a message, never with a running clock.
        document["provider_updates"] = {
            str(provider): dict(record) for provider, record in provider_updates.items()
        }
    if deck is not None:
        document["deck"] = dict(deck)
    return document


def build_lights_document(
    surfaces: dict[str, SurfaceFacts],
    *,
    linked: bool,
    devices_linked: bool | None = None,
    dot_link: dict[str, Any] | None = None,
    auto_dim: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """``linked`` is the Screen Bar following the strip; ``devices_linked``
    (when given) says a Pro and a Dot are being written as one unit;
    ``dot_link`` (when given) is the Pro + Dot link's own status row --
    ``{state, role, error}``, ``state`` one of ``off`` / ``no_dot`` /
    ``no_strip`` / ``beacon`` / ``solo`` / ``linked`` / ``failed``;
    ``auto_dim`` is the ``AutoDimResult`` document behind the ``auto_dim``
    dimming word (``{mode, source, factor, available, reading}``)."""
    document: dict[str, Any] = {"t": "lights", "v": PROTOCOL_VERSION, "surfaces": {}, "linked": bool(linked)}
    if devices_linked is not None:
        document["devices_linked"] = bool(devices_linked)
    if dot_link is not None:
        document["dot_link"] = dict(dot_link)
    if auto_dim is not None:
        document["auto_dim"] = dict(auto_dim)
    for name, facts in surfaces.items():
        entry: dict[str, Any] = {"program": facts.program}
        for key in (
            "led_count",
            "anchor",
            "motion",
            "static_fallback",
            "brightness",
            "brightness_policy",
            "why",
            "override",
            "role",
            "why_detail",
            "strip_transfer",
            "source_led_count",
        ):
            value = getattr(facts, key)
            if value is not None:
                entry[key] = value
        document["surfaces"][name] = entry
    return document


#: Keys the daemon adds to the settings document that no settings file
#: carries: facts about the daemon, not preferences. ``set_setting`` on one
#: replies ``read_only``; ``reset_settings`` ignores it.
READ_ONLY_SETTINGS: Final = frozenset({"cloud_ingest_token_path", "settings_seal", "scene_state"})


def build_settings_document(
    settings_dict: dict[str, Any],
    *,
    generation: int,
    schema: int = SETTINGS_SCHEMA,
    read_only: dict[str, Any] | None = None,
) -> dict[str, Any]:
    document = dict(settings_dict)
    colors = settings_dict.get("colors")
    if isinstance(colors, dict) and "blend_mode" in colors:
        document["colors"] = {**colors, "mix_mode": colors["blend_mode"]}
    for key, value in (read_only or {}).items():
        if key in READ_ONLY_SETTINGS:
            document[key] = value
    return {
        "t": "settings",
        "v": PROTOCOL_VERSION,
        "generation": int(generation),
        "schema": int(schema),
        "document": document,
    }


def history_rows(ledger: object, *, since: float | None = None, limit: int = 500,
                 instance_visual: object = None, privacy_mode: bool = True) -> list[dict[str, Any]]:
    """``list_history`` rows from an ActivityLedger-shaped object, newest first."""
    last_seen = float(getattr(ledger, "last_seen_epoch", 0.0) or 0.0)
    rows: list[dict[str, Any]] = []
    for entry in getattr(ledger, "entries", ()) or ():
        at = epoch(getattr(entry, "occurred_at_epoch", None))
        if at is None or (since is not None and at < float(since)):
            continue
        kind_value = getattr(getattr(entry, "kind", None), "value", None) or str(getattr(entry, "kind", ""))
        rows.append(
            {
                "at": at,
                "kind": _LEDGER_KINDS.get(kind_value, kind_value),
                "provider": getattr(entry, "provider", None),
                "session": getattr(entry, "subject_id", None),
                "label": getattr(entry, "label", None),
                "detail": getattr(entry, "detail", None),
                "duration": getattr(entry, "duration_seconds", None),
                "unseen": at > last_seen,
            }
        )
        instance = getattr(entry, "source_instance_id", None)
        if instance is not None:
            from .provider_event_identity import instance_event_label

            rows[-1]["instance"] = instance
            caption = instance_event_label(instance_visual, getattr(entry, "provider", ""),
                                           instance, privacy_mode=privacy_mode)
            if caption is not None:
                rows[-1]["instance_label"] = caption
    rows.sort(key=lambda row: row["at"], reverse=True)
    return rows[: max(0, int(limit))]


__all__ = [
    "COMPLETED_VISIBLE_SECONDS",
    "LIVE_VISIBLE_SECONDS",
    "ORIGIN_BUNDLE_IDS",
    "PROTOCOL_VERSION",
    "PROVIDER_LABELS",
    "READ_ONLY_SETTINGS",
    "SETTINGS_SCHEMA",
    "TERMINAL_APPS",
    "TERMINAL_BUNDLE_IDS",
    "USAGE_WINDOW_NAMES",
    "WHY_VALUES",
    "DeviceFacts",
    "EscalationFacts",
    "LightFacts",
    "PowerFacts",
    "SessionExtras",
    "SurfaceFacts",
    "aggregate_mode",
    "ask_document",
    "build_lights_document",
    "build_settings_document",
    "build_state_document",
    "epoch",
    "escalation_stage_name",
    "focus_document",
    "history_rows",
    "hook_health",
    "lifecycle_for_mode",
    "light_why",
    "origin_document",
    "origin_kind",
    "primary_window",
    "project_session_rows",
    "session_document",
    "session_label",
    "short_session_id",
    "strip_session_short_id",
    "terminal_from_command",
    "usage_document",
    "usage_window_name",
    "why_detail",
    "why_for_glance",
    "working_by_provider",
]
