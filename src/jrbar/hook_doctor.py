"""``jrbar hooks doctor``: which command each provider's hook runs today.

Content-free by construction: config paths, the command shape (shim /
python / legacy / none), whether the daemon's ingress socket answers, and
how many payloads are queued in ``*.pending.jsonl``. Nothing from any
payload is read or printed.
"""

from __future__ import annotations

import calendar
import json
import os
import re
import shlex
import socket
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .core_server import default_core_socket_path
from .hook_pending import pending_hook_files, pending_line_count
from .install import hook_command_arguments, hook_shim_path
from .provider_homes import environment_names_home
from .providers import (
    HOOK_CLIENT_MODULES,
    HOOK_SHIM_NAME,
    PROVIDER_SPECS,
    _is_jrbar_hook_invocation,
    detect_log_path,
    openclaw_hook_dir,
)
from .state_paths import default_state_dir

#: Providers whose PermissionRequest hook can carry JR-Bar's verdict.
DECIDE_LANE_PROVIDERS = frozenset({"claude", "codex"})


def classify_command(arguments: list[str]) -> str:
    if not arguments:
        return "none"
    if Path(arguments[0]).name == HOOK_SHIM_NAME:
        return "shim"
    if any(module in arguments for module in HOOK_CLIENT_MODULES):
        return "python"
    if _is_jrbar_hook_invocation(arguments):
        return "legacy"
    return "foreign"


_JSON_ARGV = re.compile(r"\[\s*\"[^\]]*?--provider[^\]]*?\]")


def registered_commands(config_path: Path, provider: str) -> list[list[str]]:
    """Every JR-Bar hook invocation for ``provider`` found in the config
    text: a shell command on one line (JSON, TOML), a YAML scalar folded
    over several indented lines (Hermes), or a JSON argv array embedded
    in an installed handler (OpenClaw, OpenCode, the pi extension)."""
    path = config_path.expanduser()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if path.suffix in (".yaml", ".yml"):
        # Hermes writes each command as a plain scalar folded over several
        # indented lines, breaking wherever the line got long (after the
        # shim path, after ``--log``, ...). Let the YAML parser unfold it
        # and scan the resulting strings; fall back to a regex join only
        # when the file does not parse.
        scalars = _yaml_string_scalars(text)
        if scalars is not None:
            text = "\n".join(scalar for scalar in scalars if "--provider" in scalar)
        else:
            text = re.sub(r"(--provider|--log)[ \t]*\n[ \t]+", r"\1 ", text)
    found: list[list[str]] = []
    for match in _JSON_ARGV.finditer(text):
        if text[max(0, match.start() - 24) : match.start()].rstrip().endswith("FALLBACK_COMMAND ="):
            continue  # the pi extension's python fallback, not what runs
        try:
            argv = json.loads(match.group(0))
        except ValueError:
            continue
        if (
            isinstance(argv, list)
            and all(isinstance(item, str) for item in argv)
            and "--provider" in argv
            and argv[argv.index("--provider") + 1 :][:1] == [provider]
            and argv not in found
        ):
            found.append(argv)
    pattern = re.compile(r"[^\"'\n]*--provider[= ]+" + re.escape(provider) + r"[^\"'\n]*")
    for match in pattern.finditer(text):
        candidate = match.group(0).strip()
        try:
            parts = shlex.split(candidate)
        except ValueError:
            continue
        # YAML list/key prefixes ("- command:") are not part of the argv,
        # nor is the shell around Antigravity's envelope ("... | jrbar-hook
        # ... >/dev/null 2>&1; printf '{}'").
        while parts and (parts[0] == "-" or parts[0].endswith(":") or parts[0] in ("|", ";")):
            parts = parts[1:]
        start = next((i for i, part in enumerate(parts) if Path(part).name == HOOK_SHIM_NAME), None)
        if start is None:
            start = next((i for i, part in enumerate(parts) if part == "-m"), None)
            start = max(0, start - 1) if start is not None else 0
        parts = parts[start:]
        end = next((i for i, part in enumerate(parts) if part[:1] in (">", "|", ";") or part.startswith("2>") or part.endswith(";")), None)
        if end is not None:
            parts = [part.rstrip(";") for part in parts[:end]] if end > 0 else parts
        if parts and (_is_jrbar_hook_invocation(parts) or "--provider" in parts):
            if parts not in found:
                found.append(parts)
    return found


def _yaml_string_scalars(text: str) -> list[str] | None:
    """Every string scalar in a YAML document, folded scalars joined the way
    the parser sees them; ``None`` when the text is not parseable YAML."""
    try:
        from ruamel.yaml import YAML

        data = YAML(typ="safe").load(text)
    except Exception:
        return None
    scalars: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, str):
            scalars.append(" ".join(node.split()))
        elif isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value)

    walk(data)
    return scalars


def socket_answers(path: Path, timeout: float = 0.3) -> bool:
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(timeout)
    try:
        probe.connect(str(path))
        return True
    except OSError:
        return False
    finally:
        probe.close()


#: The rejection log's ``detail`` codes (``hook_ingress_protocol.
#: HOOK_FRAME_REFUSALS``) and outcomes, in plain words.
_REFUSAL_WORDS = {
    "not_a_frame": "something other than the hook connected",
    "short_frame": "the hook stopped before sending a whole event",
    "bad_lengths": "the event's length did not match its header",
    "too_large": "the event was too large",
    "bad_header": "the event's header could not be read",
    "bad_fields": "the event's header was missing a field",
    "wrong_version": "the hook is from another JR-Bar version; reinstall hooks",
    "orphaned_decide": "the agent had already exited",
    "bad_request": "the event could not be read",
    "oversize_scan_limit": "the event could not be read within the 256 MiB scan limit",
    "oversize_scan_timeout": "the hook timed out while scanning a large pipe event",
    "oversize_identity_unreadable": "the event or session could not be read from a large event",
    "refused_full": "the monitor was busy",
    "refused_closed": "the monitor was shutting down",
    "rejected_shutdown_timeout": "the monitor was shutting down",
}


def rejected_hook_frames(state_dir: Path, *, now: float | None = None) -> dict[str, Any]:
    """Today's refused hook events from ``hook-ingress-rejections.jsonl``:
    counts, the newest reason code and provider, and a sentence. Content
    free: the log holds codes, ids, lengths and times, never a payload."""
    moment = time.time() if now is None else now
    today = time.strftime("%Y-%m-%d", time.localtime(moment))
    count = 0
    late = 0
    newest: dict[str, Any] | None = None
    try:
        text = (state_dir / "hook-ingress-rejections.jsonl").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    for line in text.splitlines():
        try:
            row = json.loads(line)
            at = calendar.timegm(time.strptime(row["recorded_at"], "%Y-%m-%dT%H:%M:%SZ"))
        except (ValueError, KeyError, TypeError):
            continue
        if time.strftime("%Y-%m-%d", time.localtime(at)) != today:
            continue
        if row.get("detail") == "cut_short":
            # Not a refusal: the hook queued the event and the monitor read
            # it from the queue a moment later.
            late += 1
            continue
        count += 1
        newest = {"at": at, "detail": row.get("detail") or row.get("reason"), "provider": row.get("provider")}
    late_sentence = None
    if late:
        events = "1 hook event" if late == 1 else f"{late} hook events"
        late_sentence = f"{events} arrived late today, queued while the monitor was busy."
    if not count or newest is None:
        return {"today": 0, "late_today": late, "newest_at": None, "newest_detail": None,
                "newest_provider": None, "sentence": late_sentence}
    events = "1 hook event was" if count == 1 else f"{count} hook events were"
    why = _REFUSAL_WORDS.get(str(newest["detail"]), "the event could not be read")
    sentence = f"{events} refused today. The newest: {why}."
    return {
        "today": count,
        "late_today": late,
        "newest_at": round(newest["at"], 3),
        "newest_detail": newest["detail"],
        "newest_provider": newest["provider"] if isinstance(newest["provider"], str) else None,
        "sentence": sentence if late_sentence is None else f"{sentence} {late_sentence}",
    }


def hook_doctor_report(
    home: Path | None = None,
    *,
    compatibility: Callable[[list[str], Path], dict[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """The report. ``compatibility`` reads each CLI's version and how it
    stands against what JR-Bar verified (hook_compatibility); by default it
    runs for the real home only, so a test home never spawns a real CLI."""
    state_dir = default_state_dir(home)
    shim = hook_shim_path()
    providers: list[dict[str, Any]] = []
    for spec in PROVIDER_SPECS:
        entry: dict[str, Any] = {"provider": spec.provider, "label": spec.label}
        try:
            config = spec.detector(home)
            entry["config_path"] = str(config.config_path)
            # Where the agent's config lives: inside a folder the daemon's
            # environment names (CLAUDE_CONFIG_DIR, CODEX_HOME), or the
            # default. A variable set only in a shell profile never reaches
            # a daemon the app launched, which is the one case this cannot
            # see: the installed path is then the default one.
            entry["config_home"] = (
                "environment" if home is None and environment_names_home(spec.provider) else "default"
            )
            entry["installed"] = bool(config.exists and config.hook_events)
            entry["hook_events"] = len(config.hook_events)
            # Hooks present but switched off in the agent's own settings
            # (Claude's disableAllHooks, Codex's hooks feature): installed,
            # and still silent. The app says so instead of "12 events hooked".
            entry["hooks_enabled"] = bool(config.hooks_enabled)
            registered = registered_commands(config.config_path, spec.provider)
            if spec.provider == "openclaw":
                # The argv lives in the installed handler, not the gateway config.
                handler = openclaw_hook_dir(home) / "handler.ts"
                registered.extend(parts for parts in registered_commands(handler, "openclaw") if parts not in registered)
            entry["registered"] = sorted({classify_command(parts) for parts in registered}) or (["none"])
            entry["registered_commands"] = [" ".join(shlex.quote(p) for p in parts) for parts in registered[:3]]
            if spec.provider in DECIDE_LANE_PROVIDERS:
                # Whether Approve/Deny from JR-Bar can answer this agent in
                # any terminal: its PermissionRequest hook runs --decide.
                entry["decide"] = (
                    "installed"
                    if any("--decide" in parts for parts in registered)
                    else "missing" if entry["installed"] else "not_installed"
                )
        except Exception as exc:
            entry["installed"] = False
            entry["error"] = exc.__class__.__name__
            entry["registered"] = ["unknown"]
            entry["registered_commands"] = []
        try:
            arguments = hook_command_arguments(spec.provider, detect_log_path(spec.provider, home))
            entry["would_install"] = classify_command(arguments)
            entry["would_install_command"] = " ".join(shlex.quote(p) for p in arguments)
        except Exception as exc:
            entry["would_install"] = "unknown"
            entry["would_install_command"] = exc.__class__.__name__
        # When this provider's hook last reached the daemon: the event log's
        # modification time, never its contents. A provider that is
        # installed but silent for days is the one that needs a repair.
        try:
            entry["last_event_at"] = round(detect_log_path(spec.provider, home).stat().st_mtime, 3)
        except (OSError, ValueError):
            entry["last_event_at"] = None
        providers.append(entry)
    pending = []
    for path in pending_hook_files(state_dir):
        try:
            lines = pending_line_count(path)
        except OSError:
            lines = -1
        pending.append({"file": path.name, "lines": lines})
    for entry in providers:
        entry["pending_lines"] = sum(
            max(0, item["lines"])
            for item in pending
            if item["file"].split(".", 1)[0] == entry["provider"]
        )
    if compatibility is None and home is None:
        from .hook_compatibility import compatibility_rows

        def compatibility(names: list[str], directory: Path) -> dict[str, dict[str, Any]]:
            return compatibility_rows(names, state_dir=directory)

    try:
        versions = (
            compatibility([entry["provider"] for entry in providers], state_dir)
            if compatibility is not None
            else {}
        )
    except Exception:
        versions = {}
    for entry in providers:
        row = versions.get(entry["provider"], {})
        # The CLI's version and how it stands against the verified ones:
        # "newer than verified" is a neutral note, never a warning.
        entry["version"] = row.get("version")
        entry["compatibility"] = row.get("compatibility") or {
            "status": "unknown",
            "note": "version not read",
            "verified": None,
        }
    ingress = state_dir / "hook-ingress.sock"
    core = default_core_socket_path()
    return {
        "checked_at": time.time(),
        "state_dir": str(state_dir),
        "shim": str(shim) if shim is not None else None,
        "shim_env": os.environ.get("JRBAR_HOOK_EXEC"),
        "ingress_socket": {"path": str(ingress), "answers": ingress.exists() and socket_answers(ingress)},
        "core_socket": {"path": str(core), "answers": core.exists() and socket_answers(core)},
        "pending": pending,
        "providers": providers,
        "rejected": rejected_hook_frames(state_dir),
    }


def render_hook_doctor(report: dict[str, Any]) -> str:
    lines = [
        f"state dir: {report['state_dir']}",
        f"hook shim: {report['shim'] or 'not built (python -m jrbar.hook_client is used)'}",
        f"ingress socket: {report['ingress_socket']['path']} "
        f"({'answering' if report['ingress_socket']['answers'] else 'not answering'})",
        f"core socket: {report['core_socket']['path']} "
        f"({'answering' if report['core_socket']['answers'] else 'not answering'})",
    ]
    if report["pending"]:
        lines.append("pending hook payloads:")
        for item in report["pending"]:
            lines.append(f"  {item['file']}: {item['lines']} line(s)")
    else:
        lines.append("pending hook payloads: none")
    rejected = report.get("rejected") or {}
    sentence = rejected.get("sentence")
    lines.append(f"hook events: {sentence}" if sentence else "refused hook events: none today")
    lines.append("providers:")
    for entry in report["providers"]:
        state = "installed" if entry.get("installed") else "not installed"
        registered = ",".join(entry.get("registered", []))
        decide = f" decide={entry['decide']}" if "decide" in entry else ""
        version = entry.get("version") or "-"
        note = (entry.get("compatibility") or {}).get("note") or ""
        lines.append(
            f"  {entry['provider']:<12} {state:<14} runs={registered:<8} "
            f"next install={entry.get('would_install')}{decide}"
        )
        lines.append(f"      version {version}" + (f" ({note})" if note else ""))
        if entry.get("config_home") == "environment":
            lines.append(f"      config {entry.get('config_path')} (the home your environment names)")
        for command in entry.get("registered_commands", []):
            lines.append(f"      {command}")
    return "\n".join(lines)


__all__ = ["classify_command", "hook_doctor_report", "registered_commands", "rejected_hook_frames", "render_hook_doctor"]
