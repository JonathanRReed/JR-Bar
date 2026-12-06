"""One-time copy of SidePulse config, state and data into the JR-Bar locations.

Runs at daemon start and from ``jrbar setup``. Every copy is additive:
the SidePulse trees are never modified or removed, nothing already present
under a JR-Bar location is overwritten, and the run is recorded in
``<state dir>/migrated-from-sidepulse.json`` so it happens once. Logging is
content-free: area names and counts, never file contents.

Areas (old, flattened into new):

* ``~/.config/sidepulse/agent-monitor/*`` and the files beside it in
  ``~/.config/sidepulse/`` -> ``~/.config/jrbar/``
* ``~/.local/state/sidepulse/agent-monitor/*`` and the files beside it in
  ``~/.local/state/sidepulse/`` -> ``~/.local/state/jrbar/`` (sockets and
  ``*.pid`` are skipped; they belong to a process, not to the user)
* ``~/.local/share/sidepulse/*`` -> ``~/.local/share/jrbar/`` (the
  installer's ``app-backup-*`` copies of the old SidePulse.app are skipped)
* ``~/Library/Application Support/SidePulse/*``
  -> ``~/Library/Application Support/JR-Bar/``

Provider hook rewrites and the Keychain copy-forward are handled by their
own installers and stores. The one thing startup does besides moving files
is unloading the retired menu-bar LaunchAgent (``status_bar_launch``).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import stat
import tempfile
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

from .private_io import atomic_private_write, ensure_private_directory, read_private_text
from .sd_eject_guard_launch import default_user_data_dir
from .settings import default_config_dir, legacy_config_dirs
from .state_paths import default_state_dir, legacy_state_dirs

MIGRATION_MARKER_NAME = "migrated-from-sidepulse.json"
MIGRATION_DOCUMENT = "jrbar.migration"
MIGRATION_DOCUMENT_VERSION = 1
_SKIPPED_STATE_SUFFIXES = (".pid", ".sock")
_SKIPPED_DATA_PREFIXES = ("app-backup-",)

_log = logging.getLogger("jrbar.migration")


def legacy_data_dir(home: Path | None = None) -> Path:
    return default_user_data_dir(home) / "sidepulse"


def default_data_dir(home: Path | None = None) -> Path:
    return default_user_data_dir(home) / "jrbar"


def legacy_app_support_dir(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / "Library" / "Application Support" / "SidePulse"


def default_app_support_dir(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / "Library" / "Application Support" / "JR-Bar"


@dataclass(frozen=True)
class MigrationArea:
    """One old->new directory mapping."""

    name: str
    sources: tuple[Path, ...]
    destination: Path
    # Entry names (relative to a source) never copied.
    skip: Callable[[Path], bool] = lambda _path: False
    # Directory entries in a source that are themselves other sources (the
    # nested agent-monitor dir inside the sidepulse root) and must not be
    # copied as a subtree.
    exclude_names: frozenset[str] = frozenset()


@dataclass(frozen=True)
class AreaResult:
    name: str
    destination: Path
    copied: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    reason: str | None = None

    @property
    def performed(self) -> bool:
        return bool(self.copied)


@dataclass(frozen=True)
class MigrationReport:
    marker_path: Path
    areas: tuple[AreaResult, ...] = ()
    dry_run: bool = False
    already_migrated: bool = False
    errors: tuple[str, ...] = field(default_factory=tuple)

    @property
    def performed(self) -> bool:
        return any(area.performed for area in self.areas)

    @property
    def copied_count(self) -> int:
        return sum(len(area.copied) for area in self.areas)

    def summary_lines(self) -> list[str]:
        if self.already_migrated:
            return []
        if not self.performed and not self.errors:
            return []
        verb = "would copy" if self.dry_run else "copied"
        lines = [f"migration: {verb} {self.copied_count} SidePulse entries into the JR-Bar directories"]
        for area in self.areas:
            if area.copied:
                lines.append(f"  {area.name}: {len(area.copied)} -> {area.destination}")
        for error in self.errors:
            lines.append(f"  warning: {error}")
        return lines


def _is_socket(path: Path) -> bool:
    try:
        return stat.S_ISSOCK(path.lstat().st_mode)
    except OSError:
        return False


def _skip_state_entry(path: Path) -> bool:
    return path.name.endswith(_SKIPPED_STATE_SUFFIXES) or _is_socket(path)


def _skip_data_entry(path: Path) -> bool:
    return path.name.startswith(_SKIPPED_DATA_PREFIXES)


def migration_areas(
    home: Path | None = None,
    *,
    config_dir: Path | None = None,
    state_dir: Path | None = None,
    data_dir: Path | None = None,
    app_support_dir: Path | None = None,
    legacy_config: tuple[Path, ...] | None = None,
    legacy_state: tuple[Path, ...] | None = None,
    legacy_data: Path | None = None,
    legacy_app_support: Path | None = None,
) -> tuple[MigrationArea, ...]:
    """The four areas with defaults resolved from ``home`` and the XDG env."""
    old_config = legacy_config if legacy_config is not None else legacy_config_dirs(home)
    old_state = legacy_state if legacy_state is not None else legacy_state_dirs(home)
    return (
        MigrationArea(
            "config",
            old_config,
            config_dir or default_config_dir(home),
            exclude_names=frozenset({"agent-monitor"}),
        ),
        MigrationArea(
            "state",
            old_state,
            state_dir or default_state_dir(home),
            skip=_skip_state_entry,
            exclude_names=frozenset({"agent-monitor"}),
        ),
        MigrationArea(
            "data",
            (legacy_data if legacy_data is not None else legacy_data_dir(home),),
            data_dir or default_data_dir(home),
            skip=_skip_data_entry,
        ),
        MigrationArea(
            "app-support",
            (legacy_app_support if legacy_app_support is not None else legacy_app_support_dir(home),),
            app_support_dir or default_app_support_dir(home),
        ),
    )


def _iter_entries(source: Path, area: MigrationArea) -> Iterable[Path]:
    try:
        entries = sorted(source.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return ()
    return tuple(entry for entry in entries if entry.name not in area.exclude_names)


def _ignore_process_files(directory: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    for name in names:
        path = Path(directory) / name
        if name.endswith(_SKIPPED_STATE_SUFFIXES) or _is_socket(path) or path.is_symlink():
            ignored.add(name)
    return ignored


def _copy_entry(entry: Path, target: Path, *, dry_run: bool = False) -> bool:
    if target.is_symlink():
        return False
    if entry.is_dir():
        if target.exists() and not target.is_dir():
            return False
        copied = not target.exists()
        if not dry_run:
            ensure_private_directory(target, tighten_existing=False)
        children = sorted(entry.iterdir())
        ignored = _ignore_process_files(str(entry), [child.name for child in children])
        for child in children:
            if child.name not in ignored:
                child_copied = _copy_entry(child, target / child.name, dry_run=dry_run)
                copied = child_copied or copied
        return copied
    if target.exists():
        return False
    if dry_run:
        return True
    ensure_private_directory(target.parent, tighten_existing=False)
    with tempfile.TemporaryDirectory(prefix=".jrbar-migrate-", dir=target.parent) as scratch:
        staged = Path(scratch) / entry.name
        shutil.copy2(entry, staged, follow_symlinks=False)
        if not stat.S_ISREG(staged.lstat().st_mode):
            raise OSError("migration source is not a regular file")
        ensure_private_directory(target.parent, tighten_existing=False)
        try:
            os.link(staged, target, follow_symlinks=False)
        except FileExistsError:
            return False
        staged.unlink()
    return True


def _migrate_area(area: MigrationArea, *, dry_run: bool) -> AreaResult:
    settings = area.destination / "settings.json"
    if area.name == "config" and (settings.exists() or settings.is_symlink()):
        skipped = tuple(entry.name for source in area.sources for entry in _iter_entries(source, area))
        return AreaResult(area.name, area.destination, skipped=skipped, reason="settings.json already present")
    if area.destination.is_symlink():
        raise OSError("migration destination is a symlink")
    entries = [entry for source in area.sources for entry in _iter_entries(source, area)]
    if not entries:
        return AreaResult(area.name, area.destination, reason="nothing to migrate")
    if area.name == "config":
        # Settings signal an existing install, so publish them after every other config file.
        entries.sort(key=lambda entry: entry.name == "settings.json")

    copied: list[str] = []
    skipped: list[str] = []
    for entry in entries:
        relative = entry.name
        if entry.is_symlink() or area.skip(entry):
            skipped.append(relative)
            continue
        if _copy_entry(entry, area.destination / relative, dry_run=dry_run):
            copied.append(relative)
        else:
            skipped.append(relative)
    return AreaResult(area.name, area.destination, tuple(copied), tuple(skipped))


def _write_marker(marker: Path, report_areas: tuple[AreaResult, ...]) -> None:
    document = {
        "schema": MIGRATION_DOCUMENT,
        "version": MIGRATION_DOCUMENT_VERSION,
        "migrated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "areas": {
            area.name: {
                "destination": str(area.destination),
                "copied": list(area.copied),
                "skipped": list(area.skipped),
                **({"reason": area.reason} if area.reason else {}),
            }
            for area in report_areas
        },
    }
    ensure_private_directory(marker.parent, tighten_existing=False)
    atomic_private_write(
        marker, json.dumps(document, indent=2, sort_keys=True) + "\n",
        overwrite=False, tighten_parent=False,
    )


def migrate_from_sidepulse(
    home: Path | None = None,
    *,
    dry_run: bool = False,
    areas: tuple[MigrationArea, ...] | None = None,
    marker_path: Path | None = None,
    logger: logging.Logger | None = None,
) -> MigrationReport:
    """Copy SidePulse-era files into the JR-Bar directories, once.

    Idempotent: the marker file short-circuits every later call, and a call
    that finds the marker missing still never overwrites a JR-Bar file. A
    failure inside one area is recorded and the others still run; the
    marker records a successful scan, including a retry whose files already
    exist. A fresh machine with no legacy entries keeps a clean state directory.
    """
    log = logger or _log
    resolved_areas = areas if areas is not None else migration_areas(home)
    state_destination = next(area.destination for area in resolved_areas if area.name == "state")
    marker = marker_path or state_destination / MIGRATION_MARKER_NAME
    if marker.exists():
        return MigrationReport(marker, dry_run=dry_run, already_migrated=True)

    results: list[AreaResult] = []
    errors: list[str] = []
    for area in resolved_areas:
        try:
            result = _migrate_area(area, dry_run=dry_run)
        except OSError as exc:
            errors.append(f"{area.name}: {type(exc).__name__}")
            log.warning("migration: %s failed (%s)", area.name, type(exc).__name__)
            result = AreaResult(area.name, area.destination, reason=type(exc).__name__)
        results.append(result)
        if result.copied:
            log.info(
                "migration: %s %s %d entries (%d skipped)",
                area.name,
                "would copy" if dry_run else "copied",
                len(result.copied),
                len(result.skipped),
            )

    report = MigrationReport(marker, tuple(results), dry_run=dry_run, errors=tuple(errors))
    scanned_entries = report.performed or any(area.skipped for area in report.areas)
    if scanned_entries and not dry_run and not errors:
        try:
            _write_marker(marker, report.areas)
        except FileExistsError:
            pass
        except OSError as exc:
            report = replace(report, errors=(*report.errors, f"marker: {type(exc).__name__}"))
            log.warning("migration: marker not written (%s)", type(exc).__name__)
    return report


def run_startup_migration() -> MigrationReport | None:
    """Bring a SidePulse install's files forward before anything reads them.

    Called by the daemon at start. Never blocks startup: a failure is logged
    content-free, the daemon starts with whatever is present, and the next
    start retries. Every start also unloads the retired menu-bar
    LaunchAgent, which an older ``jrbar setup`` installed with KeepAlive.
    """
    try:
        from .status_bar_launch import remove_retired_launch_agents

        for path in remove_retired_launch_agents():
            print(f"migration: removed the retired LaunchAgent {path.name}", flush=True)
    except Exception as exc:  # pragma: no cover - defensive startup guard
        _log.warning("migration: retired LaunchAgent not removed (%s)", type(exc).__name__)
    try:
        report = migrate_from_sidepulse()
    except Exception as exc:  # pragma: no cover - defensive startup guard
        _log.warning("migration: skipped at startup (%s)", type(exc).__name__)
        return None
    for line in report.summary_lines():
        print(line, flush=True)
    try:
        remove_foreign_claude_history(default_state_dir())
    except (OSError, ValueError) as exc:
        _log.warning("migration: foreign Claude hooks not removed (%s)", type(exc).__name__)
    try:
        _remove_retired_usage_sidecar(default_state_dir())
    except OSError as exc:
        _log.warning("migration: legacy usage sidecar not removed (%s)", type(exc).__name__)
    return report


def _remove_retired_usage_sidecar(state_dir: Path) -> None:
    """Retire the old graph sidecar only when its JSON cache is absent."""
    from .private_io import unlink_private_file_if_unchanged

    graph_cache = state_dir / "usage-scan-cache.json"
    try:
        graph_cache.lstat()
        return
    except FileNotFoundError:
        pass
    sidecar = state_dir / "usage-scan-cache.files.sqlite3"
    try:
        info = sidecar.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1:
        unlink_private_file_if_unchanged(sidecar, expected_identity=(info.st_dev, info.st_ino))


def remove_foreign_claude_history(state_dir: Path) -> None:
    """Remove old foreign Claude hooks while their process evidence is on disk."""
    from .activity_ledger_store import ACTIVITY_LEDGER_NAME, load_activity_ledger, save_activity_ledger
    from .collector import LATEST_STATE_MAX_BYTES
    from .hook import hook_dedupe_path
    from .hook_dedupe import HookEventDeduplicator
    from .process_registry import (
        MAX_RECORD_BYTES,
        AgentProcessRecord,
        claude_session_index,
        provider_for_executable,
        registry_dir,
    )

    registry = registry_dir(state_dir) / "claude"
    foreign = {}
    for path in registry.glob("*.json"):
        try:
            record = AgentProcessRecord.from_payload(json.loads(
                read_private_text(path, max_bytes=MAX_RECORD_BYTES, tighten=False)
            ))
        except (OSError, TypeError, ValueError):
            continue
        if record is not None and record.provider == "claude":
            owner = provider_for_executable(record.command)
            if owner is not None and owner != "claude":
                foreign[record.session_id] = path
    if not foreign:
        return
    for session in claude_session_index():
        foreign.pop(session, None)
    if not foreign:
        return

    log = state_dir / "claude.jsonl"
    with HookEventDeduplicator(hook_dedupe_path(log)).write_lock():
        _remove_foreign_hook_lines(log, foreign.keys())

    latest = state_dir / "latest.json"
    _remove_foreign_latest_rows(latest, foreign.keys(), LATEST_STATE_MAX_BYTES)

    path = state_dir / ACTIVITY_LEDGER_NAME
    ledger = load_activity_ledger(path).ledger
    agent_ids = {f"claude:session:{session}" for session in foreign}
    entries = tuple(
        entry for entry in ledger.entries
        if entry.provider != "claude" or entry.subject_id not in agent_ids
    )
    if entries != ledger.entries:
        save_activity_ledger(path, replace(ledger, entries=entries))

    # Remove the attribution evidence last, so an interrupted migration can
    # resume before the monitor restores or replays any of these files.
    for path in foreign.values():
        path.unlink(missing_ok=True)


def _remove_foreign_hook_lines(log: Path, sessions: Collection[str]) -> None:
    try:
        lines = read_private_text(log, max_bytes=32 * 1024 * 1024).splitlines(keepends=True)
    except FileNotFoundError:
        lines = []
    kept = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        foreign = (
            isinstance(row, dict) and row.get("provider_id", "claude") == "claude"
            and any(
                isinstance(value, str) and value in sessions
                for value in (
                    row.get("provider_work_id"), row.get("parent_work_id"),
                    row.get("session_id"), row.get("sessionId"),
                )
            )
        )
        if not foreign:
            kept.append(line)
    if len(kept) != len(lines):
        atomic_private_write(log, "".join(kept))

def _remove_foreign_latest_rows(path: Path, sessions: Collection[str], max_bytes: int) -> None:
    try:
        document = json.loads(read_private_text(path, max_bytes=max_bytes))
    except (FileNotFoundError, ValueError):
        return
    if not isinstance(document, dict) or document.get("version", 1) not in {1, 2, 3}:
        return
    foreign_sessions = set(sessions)
    children: dict[str, set[str]] = {}
    works = document.get("works")
    if isinstance(works, list):
        for row in works:
            if not isinstance(row, dict):
                continue
            key, parent = row.get("key"), row.get("parent_key")
            if isinstance(key, dict) and isinstance(parent, dict) and key.get("provider_id") == "claude":
                child_id, parent_id = key.get("work_id"), parent.get("work_id")
                if isinstance(child_id, str) and isinstance(parent_id, str):
                    children.setdefault(parent_id, set()).add(child_id)
    pending = list(foreign_sessions)
    while pending:
        added = children.get(pending.pop(), set()) - foreign_sessions
        pending.extend(added)
        foreign_sessions.update(added)

    changed = False
    for name in ("works", "requests", "presentation_hints", "work_order_marks", "request_order_marks", "statuses"):
        rows = document.get(name)
        if not isinstance(rows, list):
            continue
        provider_field, session_field = (
            ("provider", "session_id") if name == "statuses" else ("provider_id", "work_id")
        )
        kept = []
        for row in rows:
            key = row.get("key", row) if isinstance(row, dict) else None
            foreign = isinstance(key, dict) and (
                key.get(provider_field) == "claude"
                and isinstance(key.get(session_field), str)
                and key[session_field] in foreign_sessions
            )
            if not foreign:
                kept.append(row)
        if len(kept) != len(rows):
            document[name] = kept
            changed = True
    if changed:
        atomic_private_write(path, json.dumps(document, separators=(",", ":")) + "\n")


__all__ = [
    "MIGRATION_MARKER_NAME",
    "AreaResult",
    "MigrationArea",
    "MigrationReport",
    "default_app_support_dir",
    "default_data_dir",
    "legacy_app_support_dir",
    "legacy_data_dir",
    "migrate_from_sidepulse",
    "migration_areas",
    "run_startup_migration",
]
