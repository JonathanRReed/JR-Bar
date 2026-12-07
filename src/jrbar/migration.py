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
from itertools import islice
from pathlib import Path
from uuid import uuid4

from .private_io import (
    atomic_private_write,
    ensure_private_directory,
    read_private_text,
    read_private_text_with_identity,
    unlink_private_file_if_unchanged,
)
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
        from .install import purge_legacy_hook_backups

        purge_legacy_hook_backups()
    except (OSError, ValueError) as exc:
        _log.warning("migration: hook backups not removed (%s)", type(exc).__name__)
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
    except (OSError, OverflowError, RecursionError, TypeError, ValueError) as exc:
        _log.warning("migration: foreign history repair deferred (%s)", type(exc).__name__)
    try:
        _remove_retired_usage_sidecar(default_state_dir())
    except OSError as exc:
        _log.warning("migration: legacy usage sidecar not removed (%s)", type(exc).__name__)
    return report


def _remove_retired_usage_sidecar(state_dir: Path) -> None:
    """Retire the old graph sidecar only when its JSON cache is absent."""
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


_FOREIGN_HISTORY_MARKER = "repaired-foreign-claude-history.json"
_HISTORY_SCAN_LIMIT = 8192
_LOG_REPAIR_BYTES = 32 * 1024 * 1024


def _bounded_directory(path: Path, limit: int) -> tuple[Path, ...]:
    try:
        with os.scandir(path) as entries:
            names = tuple(Path(entry.path) for entry in islice(entries, limit + 1))
    except FileNotFoundError:
        return ()
    if len(names) > limit:
        raise ValueError("history directory exceeds the repair limit")
    return names


def _native_history_sessions(state_dir: Path, provider: str) -> set[str]:
    try:
        text = read_private_text(state_dir / f"{provider}.jsonl", max_bytes=_LOG_REPAIR_BYTES, tighten=False)
    except FileNotFoundError:
        return set()
    sessions = set()
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if (
            isinstance(row, dict)
            and row.get("provider_id", provider) == provider
            and row.get("source_instance_id") in (None, "default", "global")
            and row.get("parent_work_id") is None
            and not (row.get("agent_id") or row.get("agentId"))
        ):
            session = row.get("provider_work_id") or row.get("session_id") or row.get("sessionId")
            if isinstance(session, str):
                sessions.add(session)
    return sessions


def _foreign_claude_records(state_dir: Path):
    from .process_registry import (
        MAX_RECORD_BYTES,
        AgentProcessRecord,
        claude_session_index,
        load_record,
        provider_for_executable,
        registry_dir,
    )
    from .provider_homes import claude_homes, configured_extra_homes

    foreign = {}
    native_history = {}
    for path in _bounded_directory(registry_dir(state_dir) / "claude", _HISTORY_SCAN_LIMIT):
        if path.suffix != ".json":
            continue
        try:
            original, file_identity = read_private_text_with_identity(path, max_bytes=MAX_RECORD_BYTES, tighten=False)
            payload = json.loads(original)
            record = AgentProcessRecord.from_payload(payload) if isinstance(payload, dict) else None
        except (OSError, TypeError, ValueError, OverflowError, RecursionError):
            continue
        if record is None or record.provider != "claude" or record.started_at_epoch is None:
            continue
        owner = provider_for_executable(record.command)
        if owner in {None, "claude"}:
            continue
        native = load_record(owner, record.session_id, state_dir=state_dir)
        matched_process = (
            native is not None
            and native.provider == owner
            and native.session_id == record.session_id
            and native.pid == record.pid
            and native.started_at_epoch == record.started_at_epoch
            and provider_for_executable(native.command) == owner
        )
        if not matched_process:
            if owner not in native_history:
                native_history[owner] = _native_history_sessions(state_dir, owner)
            if record.session_id not in native_history[owner]:
                continue
        foreign[record.session_id] = (owner, path, original, file_identity)
    if not foreign:
        return foreign

    active_sessions: set[str] = set()
    count = _HISTORY_SCAN_LIMIT
    for home in claude_homes(extras=configured_extra_homes().get("claude", ())):
        sessions = home / "sessions"
        _bounded_directory(sessions, 512)
        active_sessions.update(claude_session_index(sessions))
        for project in _bounded_directory(home / "projects", count):
            if not project.is_dir():
                continue
            paths = _bounded_directory(project, count)
            count -= 1 + len(paths)
            if count < 0:
                raise ValueError("Claude transcript index exceeds the repair limit")
            for path in paths:
                if path.suffix == ".jsonl":
                    foreign.pop(path.stem, None)
    for session in active_sessions:
        foreign.pop(session, None)
    return foreign


def _local_claude_record(row: object, *, field: str = "provider_id") -> bool:
    return (
        isinstance(row, dict)
        and row.get(field, "claude") == "claude"
        and row.get("source_instance_id") in (None, "default", "global")
        and row.get("adapter_id", "hooks") == "hooks"
    )


def _repair_claude_hook_text(text: str, sessions: Collection[str]) -> str:
    kept = []
    for line in text.splitlines(keepends=True):
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            row = None
        if _local_claude_record(row) and any(
            isinstance(row.get(field), str) and row[field] in sessions
            for field in ("provider_work_id", "parent_work_id", "session_id", "sessionId")
        ):
            continue
        kept.append(line)
    return "".join(kept)


def _repair_claude_latest_text(text: str, sessions: Collection[str]) -> str:
    document = json.loads(text)
    if not isinstance(document, dict) or document.get("version", 1) not in (1, 2, 3):
        raise ValueError("unsupported latest state for history repair")
    foreign_sessions = set(sessions)
    children: dict[str, set[str]] = {}
    works = document.get("works", [])
    if not isinstance(works, list):
        raise ValueError("invalid latest state for history repair")
    for row in works:
        if not isinstance(row, dict):
            continue
        key, parent = row.get("key"), row.get("parent_key")
        if _local_claude_record(key) and _local_claude_record(parent):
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
            if name == "statuses" and isinstance(row, dict) and row.get("work_key") is not None:
                if not _local_claude_record(row["work_key"]):
                    kept.append(row)
                    continue
            key = row.get("key", row) if isinstance(row, dict) else None
            if (
                _local_claude_record(key, field=provider_field)
                and isinstance(key.get(session_field), str)
                and key[session_field] in foreign_sessions
            ):
                changed = True
            else:
                kept.append(row)
        document[name] = kept
    return json.dumps(document, separators=(",", ":")) + "\n" if changed else text


def _repair_claude_activity(ledger, owners: dict[str, str]):
    retained = [
        entry for entry in ledger.entries
        if not (
            entry.provider == "claude"
            and entry.source_instance_id in (None, "default", "global")
            and entry.subject_id in owners
        )
    ]
    known = {(entry.provider, entry.identity) for entry in retained}
    for entry in ledger.entries:
        if (
            entry.provider != "claude"
            or entry.source_instance_id not in (None, "default", "global")
            or entry.subject_id not in owners
        ):
            continue
        owner = owners[entry.subject_id]
        relabelled = replace(entry, provider=owner, subject_id=owner + entry.subject_id[len("claude"):])
        identity = (owner, relabelled.identity)
        if identity not in known:
            retained.append(relabelled)
            known.add(identity)
    return replace(ledger, entries=tuple(retained))


def remove_foreign_claude_history(state_dir: Path, *, now: Callable[[], float] = time.time) -> None:
    """Repair proven duplicate identities once, with an archive before each change."""
    from .activity_ledger_store import (
        ACTIVITY_LEDGER_NAME,
        ActivityRestoreHealth,
        _encode_document,
        load_activity_ledger,
    )
    from .collector import LATEST_STATE_MAX_BYTES
    from .hook import hook_dedupe_path
    from .hook_dedupe import HookEventDeduplicator

    marker = state_dir / _FOREIGN_HISTORY_MARKER
    if marker.exists():
        return
    log = state_dir / "claude.jsonl"
    with HookEventDeduplicator(hook_dedupe_path(log)).write_lock():
        if marker.exists():
            return
        foreign = _foreign_claude_records(state_dir)
        originals = {}
        edits = {}

        def plan(path: Path, limit: int, rewrite) -> None:
            try:
                original = read_private_text(path, max_bytes=limit, tighten=False)
            except FileNotFoundError:
                return
            updated = rewrite(original)
            if updated != original:
                originals[str(path.relative_to(state_dir))] = original
                edits[path] = updated

        if foreign:
            activity = state_dir / ACTIVITY_LEDGER_NAME
            restored = load_activity_ledger(activity)
            if restored.health not in {ActivityRestoreHealth.HEALTHY, ActivityRestoreHealth.MISSING}:
                raise ValueError("activity history is unreadable")
            owners = {f"claude:session:{session}": evidence[0] for session, evidence in foreign.items()}
            repaired = _repair_claude_activity(restored.ledger, owners)
            plan(log, _LOG_REPAIR_BYTES, lambda text: _repair_claude_hook_text(text, foreign.keys()))
            plan(
                state_dir / "latest.json", LATEST_STATE_MAX_BYTES,
                lambda text: _repair_claude_latest_text(text, foreign.keys()),
            )
            if repaired != restored.ledger:
                plan(activity, _LOG_REPAIR_BYTES, lambda _: _encode_document(repaired))
            for _, path, original, _ in foreign.values():
                originals[str(path.relative_to(state_dir))] = original

        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now()))
        if originals:
            archive = state_dir / "archive" / f"foreign-claude-history-{stamp}-{uuid4().hex}.json"
            atomic_private_write(
                archive, json.dumps({"version": 1, "originals": originals}, ensure_ascii=False),
                overwrite=False, full_sync=True,
            )
            for path, updated in edits.items():
                atomic_private_write(path, updated, full_sync=True)
            for _, path, _, file_identity in foreign.values():
                if not unlink_private_file_if_unchanged(path, expected_identity=file_identity):
                    raise OSError("attribution changed during history repair")

        atomic_private_write(marker, json.dumps({"version": 1, "completed_at": stamp}), full_sync=True)
        print(f"History repair: corrected {len(foreign)} foreign Claude sessions.", flush=True)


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
