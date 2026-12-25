"""Read-only T3 Code compatibility through its documented SQLite projection.

T3 remains the orchestrator and credential owner. JR-Bar opens the local
projection database in query-only mode, preserves the underlying provider, and
publishes immutable supplemental statuses to its canonical monitor.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from .models import AgentMode, AgentStatus, ParentLink, parse_datetime
from .project_names import repository_project
from .provider_facts import SourceKey, WorkIdentifier, WorkKey

_log = logging.getLogger(__name__)

T3_DATABASE_RELATIVE_PATH = Path("userdata") / "state.sqlite"
#: T3 Code 0.0.46 nightlies keep live threads here (upstream de3439142, #2829).
#: The projection_* tables inside it are a frozen copy of ``state.sqlite``.
T3_V2_DATABASE_RELATIVE_PATH = Path("userdata") / "statev2.sqlite"
LAYOUT_LEGACY = "legacy"
LAYOUT_V2 = "v2"
T3_SQLITE_TIMEOUT_SECONDS = 0.75
T3_SQLITE_MAX_VALUE_BYTES = 128 * 1024
T3_MAX_QUERY_STEPS = 2_000_000
T3_QUERY_PROGRESS_INTERVAL = 1_000
#: Work, not waiting: on a busy Mac 0.2 s of reading can take a second to be
#: scheduled, and a first read that gives up is started over, never finished.
T3_QUERY_CPU_SECONDS = 1.0
T3_QUERY_TIMEOUT_SECONDS = 3.0
T3_POLL_INTERVAL_SECONDS = 2.0
T3_ACTIVE_COALESCE_SECONDS = 4.0
T3_IDLE_POLL_INTERVAL_SECONDS = 12.0
T3_RECONCILE_INTERVAL_SECONDS = 180.0
T3_RECENT_WORKER_SECONDS = 600
T3_LINEAGE_STAMP_HOLD_SECONDS = 3_600
T3_WORKERS_HOLD_SECONDS = 3_600
T3_MAX_STATUSES = 1_024
T3_REASON_TRUNCATED = "t3_snapshot_truncated"
T3_MAX_THREADS = 512
T3_MAX_TITLE_LENGTH = 160
# Re-pinned 2026-10-07 against T3 Code Nightly 0.0.46 (source 611132c1):
# migrations 054-058 only add or drop indexes and tables, and the nightly
# moved its live threads to statev2.sqlite (orchestrator v2), which this
# reader now prefers when it is the fresher database. A read-only look at
# the owner's 0.0.46-nightly.20261006 install found every required column
# in both files. Stable 0.0.45 still writes state.sqlite.
T3_SOURCE_COMMIT = "611132c171f3a821bd2e32f22261135cef6330ac"
T3_MINIMUM_VERSION = "0.0.33"
T3_MAXIMUM_TESTED_VERSION = "0.0.46"
T3_REASON_MISSING = "t3_database_missing"
T3_REASON_UNSUPPORTED = "t3_schema_unsupported"
T3_REASON_BUSY = "t3_database_busy"
T3_REASON_FAILED = "t3_snapshot_failed"

_REQUIRED_COLUMNS = {
    "projection_projects": frozenset(
        {
            "project_id",
            "title",
            "workspace_root",
            "created_at",
            "updated_at",
            "deleted_at",
        }
    ),
    "projection_threads": frozenset(
        {
            "thread_id",
            "project_id",
            "title",
            "model_selection_json",
            "runtime_mode",
            "interaction_mode",
            "branch",
            "worktree_path",
            "latest_turn_id",
            "created_at",
            "updated_at",
            "archived_at",
            "settled_at",
            "pending_approval_count",
            "pending_user_input_count",
            "has_actionable_proposed_plan",
            "deleted_at",
        }
    ),
    "projection_thread_sessions": frozenset(
        {
            "thread_id",
            "status",
            "provider_name",
            "provider_instance_id",
            "runtime_mode",
            "active_turn_id",
            "last_error",
            "updated_at",
        }
    ),
}
T3_PROTOCOL_FINGERPRINT = "sha256:" + hashlib.sha256(
    json.dumps(
        {table: sorted(columns) for table, columns in sorted(_REQUIRED_COLUMNS.items())},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
).hexdigest()

#: Columns of the v2 projection this reader needs. Each is a plain column;
#: everything else (branch, worktree, lineage, model options) is read from
#: the thread's ``payload_json`` and degrades to "absent" rather than failing.
_V2_REQUIRED_COLUMNS = {
    "projection_projects": _REQUIRED_COLUMNS["projection_projects"],
    "orchestration_v2_projection_threads": frozenset(
        {
            "thread_id",
            "project_id",
            "title",
            "default_provider",
            "runtime_mode",
            "interaction_mode",
            "active_provider_thread_id",
            "created_at",
            "updated_at",
            "archived_at",
            "deleted_at",
            "payload_json",
        }
    ),
    "orchestration_v2_projection_runs": frozenset(
        {"run_id", "thread_id", "ordinal", "status", "requested_at", "completed_at", "payload_json"}
    ),
    "orchestration_v2_projection_runtime_requests": frozenset(
        {"thread_id", "kind", "status", "created_at"}
    ),
    "orchestration_v2_projection_plans": frozenset({"thread_id", "kind", "status"}),
}

_SAFE_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._~:-]{0,255}\Z")


@dataclass(frozen=True, slots=True)
class T3ReadOnlyPolicy:
    """Automatic local detection, with a separate opt-in for statistics."""

    enabled: bool
    activity_statistics_enabled: bool
    base_dir: str | None
    environment_id: str | None

    @property
    def should_instantiate(self) -> bool:
        return True

    @property
    def should_poll(self) -> bool:
        return True

    @property
    def may_scan_activity_statistics(self) -> bool:
        return self.enabled and self.activity_statistics_enabled


def _optional_setting_text(settings: object, name: str) -> str | None:
    value = getattr(settings, name, None)
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def project_t3_read_only_policy(
    settings: object,
    *,
    activity_statistics_enabled: bool | None = None,
) -> T3ReadOnlyPolicy:
    """Project settings without touching the filesystem or T3 runtime."""
    if activity_statistics_enabled is None:
        activity_statistics_enabled = (
            getattr(settings, "t3code_activity_statistics_enabled", False) is True
        )
    elif type(activity_statistics_enabled) is not bool:
        raise TypeError("activity_statistics_enabled must be a bool or None")
    return T3ReadOnlyPolicy(
        enabled=getattr(settings, "t3code_enabled", False) is True,
        activity_statistics_enabled=activity_statistics_enabled,
        base_dir=_optional_setting_text(settings, "t3code_base_dir"),
        environment_id=_optional_setting_text(settings, "t3code_environment_id"),
    )


@dataclass(frozen=True, slots=True)
class T3ThreadView:
    thread_id: str
    project_id: str
    project_title: str
    thread_title: str
    workspace_root: str
    branch: str | None
    worktree_path: str | None
    provider: str
    provider_instance: str | None
    provider_thread_id: str | None
    model: str | None
    reasoning_effort: str | None
    runtime_mode: str
    interaction_mode: str
    session_status: str | None
    active_turn_id: str | None
    latest_turn_id: str | None
    pending_approval_count: int
    pending_user_input_count: int
    has_actionable_plan: bool
    last_error_present: bool
    updated_at: datetime
    started_at: float | None = field(default=None, kw_only=True)
    deep_link: str | None
    turn_state: str | None = None
    parent_links: tuple[ParentLink, ...] = ()
    delegated_stop: bool = False
    running_unattended: bool = False
    repository_name: str | None = None
    _agent_status: AgentStatus | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def needs_user(self) -> bool:
        return bool(
            self.pending_approval_count
            or self.pending_user_input_count
            or self.has_actionable_plan
        )

    def to_agent_status(self, *, stale: bool = False) -> AgentStatus:
        if self._agent_status is not None:
            return replace(self._agent_status, stale=True) if stale else self._agent_status
        mode, event_name, message = _agent_state_for_thread(self)
        session_id = _safe_session_identifier(self.provider_thread_id) if self.provider_thread_id else None
        observation_id = session_id or "t3-" + _safe_session_identifier(self.thread_id)
        origin = _bounded_text(
            f"T3 Code · {self.project_title}"
            + (f" · {self.branch}" if self.branch else ""),
            T3_MAX_TITLE_LENGTH,
        )
        source_instance = _safe_source_instance_identifier(
            self.provider_instance or "default"
        )
        work_id = _safe_work_identifier(self.thread_id)
        work_key = WorkKey(
            SourceKey(self.provider, "t3code", source_instance, "threads"),
            WorkIdentifier(work_id),
        )
        from .project_names import project_name

        status = AgentStatus(
            provider=self.provider,
            agent_id=f"{self.provider}:session:{observation_id}",
            display_name=_bounded_text(self.thread_title, T3_MAX_TITLE_LENGTH),
            session_title=_bounded_text(self.thread_title, T3_MAX_TITLE_LENGTH),
            project=self.repository_name or project_name(self.workspace_root),
            mode=mode,
            updated_at=self.updated_at,
            event_name=event_name,
            session_id=session_id,
            cwd=self.worktree_path or self.workspace_root,
            message=message,
            origin=origin,
            stale=stale,
            work_key=work_key,
            parent_links=self.parent_links,
            t3_thread_id=self.thread_id,
            t3_open_url=self.deep_link,
            t3_running_unattended=self.running_unattended and not self.needs_user,
            started_at=self.started_at,
        )
        if not stale:
            object.__setattr__(self, "_agent_status", status)
        return status


@dataclass(frozen=True, slots=True)
class T3Snapshot:
    observed_at: datetime
    database_path: Path
    schema_fingerprint: str
    sqlite_user_version: int
    threads: tuple[T3ThreadView, ...]
    compatible: bool = True
    truncated: bool = False
    reason: str | None = None
    native_workers: tuple[AgentStatus, ...] = ()
    _statuses: tuple[AgentStatus, ...] | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if len(self.threads) + len(self.native_workers) > T3_MAX_STATUSES:
            object.__setattr__(self, "truncated", True)
            object.__setattr__(self, "reason", self.reason or T3_REASON_TRUNCATED)

    def agent_statuses(self, *, stale: bool = False) -> tuple[AgentStatus, ...]:
        statuses = self._statuses
        if statuses is None:
            statuses = _bounded_statuses((*tuple(thread.to_agent_status() for thread in self.threads), *self.native_workers))
            object.__setattr__(self, "_statuses", statuses)
        if stale:
            return tuple(replace(status, stale=True) for status in statuses)
        return statuses

    @property
    def active_count(self) -> int:
        return sum(
            status.mode
            in {
                AgentMode.WORKING,
                AgentMode.TOOL_RUNNING,
                AgentMode.WAITING_FOR_INPUT,
                AgentMode.LONG_TASK_PROGRESS,
                AgentMode.BLOCKED_ERROR,
            }
            for status in self.agent_statuses()
        )

    @property
    def needs_user_count(self) -> int:
        return sum(thread.needs_user for thread in self.threads)


def _bounded_statuses(statuses: tuple[AgentStatus, ...]) -> tuple[AgentStatus, ...]:
    if len(statuses) <= T3_MAX_STATUSES:
        return statuses
    # Keep asks and running agents before history. Mark the retained rows so
    # a partial projection never looks like a complete, healthy reading.
    ranked = sorted(statuses, key=lambda row: (
        row.is_hard_ask, row.event_name == "LineageObserved" or row.mode in {AgentMode.WORKING, AgentMode.TOOL_RUNNING, AgentMode.LONG_TASK_PROGRESS},
        row.updated_at,
    ), reverse=True)
    return tuple(replace(row, stale=True) for row in ranked[:T3_MAX_STATUSES])


@dataclass(frozen=True, slots=True)
class T3Observation:
    snapshot: T3Snapshot | None
    attempted_at: float | None
    reason: str | None
    in_flight: bool

    @property
    def available(self) -> bool:
        return self.snapshot is not None and self.snapshot.compatible

    @property
    def statuses(self) -> tuple[AgentStatus, ...]:
        if self.snapshot is None:
            return ()
        return self.snapshot.agent_statuses(stale=self.reason is not None)


def default_t3_base_dir() -> Path:
    # T3 Code reads T3CODE_HOME; T3_HOME is what this reader used to honour.
    configured = (
        os.environ.get("T3CODE_HOME", "").strip() or os.environ.get("T3_HOME", "").strip()
    )
    return Path(configured).expanduser() if configured else Path.home() / ".t3"


def _t3_root(base_dir: Path | str | None) -> Path:
    base = Path(base_dir).expanduser() if base_dir is not None else default_t3_base_dir()
    return base.absolute()


def _database_activity(path: Path) -> float | None:
    """When the database file, or its write-ahead log, last changed."""
    stamps = []
    for candidate in (path, path.with_name(path.name + "-wal")):
        try:
            stamps.append(candidate.stat().st_mtime)
        except OSError:
            continue
    return max(stamps) if stamps else None


def select_t3_database(base_dir: Path | str | None = None) -> tuple[Path, str]:
    """The database a T3 install is writing now, and its layout.

    A 0.0.46 nightly writes ``statev2.sqlite`` and leaves ``state.sqlite``
    as a frozen copy; stable 0.0.45 still writes ``state.sqlite``. When both
    exist the one that changed last wins, so a person who runs the nightly
    and then goes back to stable is read from the right file. With neither,
    the legacy path is reported so a missing database reads as before.
    """
    legacy = _t3_root(base_dir) / T3_DATABASE_RELATIVE_PATH
    v2 = _t3_root(base_dir) / T3_V2_DATABASE_RELATIVE_PATH
    legacy_seen = _database_activity(legacy) if legacy.is_file() else None
    v2_seen = _database_activity(v2) if v2.is_file() else None
    if v2_seen is None:
        return legacy, LAYOUT_LEGACY
    if legacy_seen is None or v2_seen >= legacy_seen:
        return v2, LAYOUT_V2
    return legacy, LAYOUT_LEGACY


def t3_database_path(base_dir: Path | str | None = None) -> Path:
    return select_t3_database(base_dir)[0]


def _bounded_text(value: object, maximum: int) -> str:
    text = " ".join(
        "".join(character for character in str(value) if character.isprintable()).split()
    )
    return (text or "T3 Code session")[:maximum]


def _safe_session_identifier(value: str) -> str:
    text = str(value).strip()
    if _SAFE_IDENTIFIER.fullmatch(text) is not None:
        return text
    digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
    return f"t3-{digest[:32]}"


def _safe_source_instance_identifier(value: str) -> str:
    candidate = _safe_session_identifier(value)[:64]
    try:
        SourceKey("other", "t3code", candidate, "threads")
    except ValueError:
        digest = hashlib.sha256(str(value).encode("utf-8", errors="replace")).hexdigest()
        return f"t3-instance-{digest[:48]}"
    return candidate


def _safe_work_identifier(value: str) -> str:
    candidate = _safe_session_identifier(value)[:64]
    try:
        WorkIdentifier(candidate)
    except ValueError:
        digest = hashlib.sha256(str(value).encode("utf-8", errors="replace")).hexdigest()
        return f"t3-thread-{digest[:48]}"
    return candidate


def _normalize_provider(*values: object) -> str:
    # An explicit provider name is authoritative. A model name, account label
    # or arbitrary substring never grants another provider's identity.
    for value in values:
        if isinstance(value, str) and value.strip():
            from .provider_ids import PROVIDER_ALIASES, canonical_provider_id

            name = canonical_provider_id(value)
            return name if name in PROVIDER_ALIASES else "other"
    return "other"


def _parse_model_selection(raw: object) -> tuple[str | None, str | None, str | None]:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        value = None
    if not isinstance(value, dict):
        return None, None, None
    instance = value.get("instanceId")
    model = value.get("model")
    options = value.get("options")
    # T3 writes options as [{"id": "effort", "value": "high"}, ...]; an older
    # build wrote a plain object. Both are read.
    if isinstance(options, list):
        options = {
            str(entry.get("id")): entry.get("value")
            for entry in options[:32]
            if isinstance(entry, dict) and isinstance(entry.get("id"), str)
        }
    reasoning = None
    if isinstance(options, dict):
        for key in ("reasoningEffort", "reasoning_effort", "effort", "thought_level"):
            candidate = options.get(key)
            if isinstance(candidate, str) and candidate.strip():
                reasoning = candidate.strip()[:64]
                break
    return (
        instance.strip()[:128]
        if isinstance(instance, str) and instance.strip()
        else None,
        model.strip()[:128] if isinstance(model, str) and model.strip() else None,
        reasoning,
    )


def _nonnegative_int(value: object) -> int:
    return int(value) if type(value) is int and value >= 0 else 0


def _latest_time(*values: object) -> datetime:
    parsed = [
        parse_datetime(value, fallback=datetime.fromtimestamp(0, timezone.utc))
        for value in values
        if isinstance(value, (str, datetime)) and value
    ]
    return max(parsed, default=datetime.fromtimestamp(0, timezone.utc))


def _deep_link(environment_id: str | None, thread_id: str) -> str | None:
    if not environment_id:
        return None
    return (
        "t3code://threads/"
        f"{quote(environment_id, safe='')}/{quote(thread_id, safe='')}"
    )


def delegated_infrastructure_stop(result: object) -> bool:
    """T3's terminal worker result, never the prompt or arbitrary tool output."""
    if not isinstance(result, str):
        return False
    text = result[:4096].casefold()
    return any(reason in text for reason in (
        "model is at capacity", "model at capacity", "transport error",
        "transport closed", "connection closed", "cancelled", "canceled",
        "interrupted", "orchestrator stopped",
    ))


def _agent_state_for_thread(
    thread: T3ThreadView,
) -> tuple[AgentMode, str, str | None]:
    if thread.delegated_stop:
        return AgentMode.ENDED_UNCONFIRMED, "StopInterrupted", "T3 Code task ended"
    if thread.pending_approval_count > 0:
        return (
            AgentMode.WAITING_FOR_INPUT,
            "PermissionRequest",
            "Approval needed in T3 Code",
        )
    if thread.pending_user_input_count > 0:
        return (
            AgentMode.WAITING_FOR_INPUT,
            "Notification",
            "Input needed in T3 Code",
        )
    if thread.has_actionable_plan:
        return (
            AgentMode.WAITING_FOR_INPUT,
            "Notification",
            "Plan ready in T3 Code",
        )
    status = (thread.session_status or "").casefold()
    if status in {"connecting", "starting", "running", "waiting"}:
        return AgentMode.WORKING, "UserPromptSubmit", None
    if status in {"interrupted", "cancelled", "canceled"} or thread.turn_state in {"interrupted", "cancelled", "canceled"}:
        return AgentMode.ENDED_UNCONFIRMED, "StopInterrupted", "T3 Code session ended"
    if thread.turn_state in {"pending", "running"}:
        return AgentMode.WORKING, "UserPromptSubmit", None
    if status == "error" or thread.turn_state == "error":
        return AgentMode.BLOCKED_ERROR, "StopFailure", "T3 Code session failed"
    if thread.turn_state == "completed":
        return AgentMode.COMPLETED, "Stop", "Review the completed T3 Code task"
    if status == "stopped" and (thread.active_turn_id or thread.latest_turn_id):
        return AgentMode.ENDED_UNCONFIRMED, "StopUnconfirmed", "T3 Code did not confirm the turn outcome"
    # Ready/idle is a session transport state, not proof of a successful turn.
    return AgentMode.IDLE_READY, "SessionStart", None


def _table_columns(connection: sqlite3.Connection, table: str) -> frozenset[str]:
    rows = connection.execute(f'PRAGMA table_info("{table}")').fetchall()
    return frozenset(str(row[1]) for row in rows)


def _actual_schema_fingerprint(
    connection: sqlite3.Connection,
    required: dict[str, frozenset[str]] | None = None,
) -> str:
    document = {
        table: sorted(_table_columns(connection, table))
        for table in sorted(_REQUIRED_COLUMNS if required is None else required)
    }
    return "sha256:" + hashlib.sha256(
        json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _open_read_only(
    path: Path,
    *,
    connector: Callable[..., sqlite3.Connection] = sqlite3.connect,
) -> sqlite3.Connection:
    connection = connector(
        f"file:{quote(str(path), safe='/')}?mode=ro",
        uri=True,
        timeout=T3_SQLITE_TIMEOUT_SECONDS,
    )
    connection.row_factory = sqlite3.Row
    limiter = getattr(connection, "setlimit", None)
    if not callable(limiter):
        connection.close()
        raise ValueError("T3 observation requires Python 3.11+ for bounded SQLite reads")
    limiter(sqlite3.SQLITE_LIMIT_LENGTH, T3_SQLITE_MAX_VALUE_BYTES)
    connection.execute("PRAGMA query_only = ON")
    # SQLite sorts more than 2 MB in a temporary file. One reading of a busy
    # T3 passes that, and while agents work there is a reading every few
    # seconds: gigabytes a day, written only to be thrown away. The big sorts
    # keep at most a few hundred threads, 1,024 sub-agents or 10,001 usage
    # rows, each under 128 KB, so memory stays bounded.
    connection.execute("PRAGMA temp_store = MEMORY")
    connection.execute(
        f"PRAGMA busy_timeout = {int(T3_SQLITE_TIMEOUT_SECONDS * 1000)}"
    )
    return connection


def _bound_query_budget(
    connection: sqlite3.Connection,
    *,
    maximum_query_steps: int = T3_MAX_QUERY_STEPS,
    query_timeout_seconds: float = T3_QUERY_TIMEOUT_SECONDS,
    query_cpu_seconds: float = T3_QUERY_CPU_SECONDS,
    monotonic: Callable[[], float] | None = None,
    thread_time: Callable[[], float] | None = None,
) -> None:
    wall_clock = time.monotonic if monotonic is None else monotonic
    cpu_clock = time.thread_time if thread_time is None else thread_time
    step_limit = min(
        T3_MAX_QUERY_STEPS,
        max(T3_QUERY_PROGRESS_INTERVAL, int(maximum_query_steps)),
    )
    deadline = wall_clock() + min(
        T3_QUERY_TIMEOUT_SECONDS,
        max(0.001, float(query_timeout_seconds)),
    )
    cpu_deadline = cpu_clock() + min(
        T3_QUERY_CPU_SECONDS,
        max(0.001, float(query_cpu_seconds)),
    )
    progress_calls = 0

    def query_budget_exhausted() -> int:
        nonlocal progress_calls
        progress_calls += 1
        return int(
            progress_calls * T3_QUERY_PROGRESS_INTERVAL > step_limit
            or cpu_clock() >= cpu_deadline
            or wall_clock() >= deadline
        )

    connection.set_progress_handler(query_budget_exhausted, T3_QUERY_PROGRESS_INTERVAL)


_NATIVE_THREAD = ("CASE WHEN json_valid(bound.payload_json) "
                  "THEN json_extract(bound.payload_json, '$.nativeThreadRef.nativeId') END")


def t3_answers_approvals(session_id: str, *, base_dir: Path | str | None = None) -> bool:
    """Whether a running T3 Code is working on this Claude or Codex session in
    Full access, where it answers approvals itself and records the few it asks
    a person about. A thread at rest does not count: the same session may have
    been resumed in a terminal. Only the v2 database can say."""
    from .t3_process import t3_code_running

    if not t3_code_running(base_dir=base_dir):
        return False
    modes = _bounded_v2_rows(
        base_dir,
        "SELECT threads.runtime_mode FROM orchestration_v2_projection_provider_threads AS bound "
        "JOIN orchestration_v2_projection_threads AS threads ON threads.thread_id = bound.thread_id "
        f"WHERE bound.driver IN ('codex', 'claudeAgent') AND {_NATIVE_THREAD} = ? "
        "AND threads.deleted_at IS NULL AND ("
        "EXISTS (SELECT 1 FROM orchestration_v2_projection_runs AS runs "
        f"WHERE runs.thread_id = threads.thread_id AND runs.status IN {_V2_ACTIVE_RUN}) "
        "OR json_array_length(bound.payload_json, '$.pendingBackgroundTasks') > 0) LIMIT 8",
        session_id,
    )
    return bool(modes) and all(row[0] == "full-access" for row in modes)


def t3_pending_approvals(*, base_dir: Path | str | None = None) -> frozenset[str] | None:
    """The Claude and Codex sessions T3 is asking a person to approve something
    for, or None when its v2 database cannot say. Much cheaper than a snapshot,
    which a large database may never finish within its time budget."""
    rows = _bounded_v2_rows(
        base_dir,
        f"SELECT DISTINCT {_NATIVE_THREAD} FROM orchestration_v2_projection_runtime_requests AS requests "
        "JOIN orchestration_v2_projection_provider_threads AS bound ON bound.thread_id = requests.thread_id "
        "WHERE requests.status = 'pending' "
        "AND requests.kind NOT IN ('user_input', 'dynamic_tool_call', 'auth_refresh') LIMIT 256",
    )
    return None if rows is None else frozenset(row[0] for row in rows if type(row[0]) is str)


def _bounded_v2_rows(base_dir: Path | str | None, query: str, *parameters: str) -> list | None:
    database, layout = select_t3_database(base_dir)
    if layout != LAYOUT_V2:
        return None
    connection = None
    try:
        connection = _open_read_only(database)
        _bound_query_budget(connection)
        return connection.execute(query, parameters).fetchall()
    except (OSError, ValueError, sqlite3.Error):
        return None
    finally:
        if connection is not None:
            connection.close()


def read_t3_snapshot(
    *,
    base_dir: Path | str | None = None,
    environment_id: str | None = None,
    connector: Callable[..., sqlite3.Connection] = sqlite3.connect,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> T3Snapshot:
    database, layout = select_t3_database(base_dir)
    if not database.is_file():
        raise FileNotFoundError(database)
    if layout == LAYOUT_V2:
        snapshot = _read_v2_snapshot(
            database, environment_id=environment_id, connector=connector, now=now
        )
        if snapshot is not None:
            return snapshot
        # The v2 file exists but T3 has not built the v2 projection in it
        # yet (a first launch that has not migrated): the legacy file is
        # still the live one.
        database = _t3_root(base_dir) / T3_DATABASE_RELATIVE_PATH
        if not database.is_file():
            raise FileNotFoundError(database)
    return _read_legacy_snapshot(
        database, environment_id=environment_id, connector=connector, now=now
    )


def _read_legacy_snapshot(
    database: Path,
    *,
    environment_id: str | None,
    connector: Callable[..., sqlite3.Connection],
    now: Callable[[], datetime],
) -> T3Snapshot:
    connection = _open_read_only(database, connector=connector)
    try:
        _bound_query_budget(connection)
        connection.execute("BEGIN")
        columns = {
            table: _table_columns(connection, table) for table in _REQUIRED_COLUMNS
        }
        if any(
            not required.issubset(columns.get(table, frozenset()))
            for table, required in _REQUIRED_COLUMNS.items()
        ):
            return T3Snapshot(
                observed_at=now(),
                database_path=database,
                schema_fingerprint=_actual_schema_fingerprint(connection),
                sqlite_user_version=int(
                    connection.execute("PRAGMA user_version").fetchone()[0]
                ),
                threads=(),
                compatible=False,
                reason=T3_REASON_UNSUPPORTED,
            )
        native_thread = ("sessions.provider_thread_id" if "provider_thread_id" in
                         columns["projection_thread_sessions"] else "NULL")
        turn_columns = _table_columns(connection, "projection_turns")
        turn_state = "NULL"
        if {"thread_id", "turn_id", "state"}.issubset(turn_columns):
            # All SQL fragments are fixed strings, not names supplied by the DB.
            # Duplicate turn identities cannot manufacture a completion receipt.
            turn_state = ("(SELECT CASE WHEN COUNT(*) = 1 THEN MIN(observed_turn.state) ELSE NULL END "
                          "FROM projection_turns AS observed_turn WHERE observed_turn.thread_id = threads.thread_id "
                          "AND observed_turn.turn_id = COALESCE(sessions.active_turn_id, threads.latest_turn_id))")
        # The cap keeps the most recently active threads, ranked by the same
        # three timestamps the panel shows as a thread's updated time. Older
        # threads are already hidden as idle or stale, so the ones a person
        # is working in are never the ones dropped. MAX() is NULL when any
        # argument is NULL, so each one is coalesced.
        rows = connection.execute(
            f"""
            SELECT
              threads.thread_id,
              threads.project_id,
              projects.title AS project_title,
              threads.title AS thread_title,
              projects.workspace_root,
              threads.branch,
              threads.worktree_path,
              threads.model_selection_json,
              threads.runtime_mode AS thread_runtime_mode,
              threads.interaction_mode,
              threads.latest_turn_id,
              threads.created_at AS thread_created_at,
              threads.updated_at AS thread_updated_at,
              threads.settled_at,
              threads.pending_approval_count,
              threads.pending_user_input_count,
              threads.has_actionable_proposed_plan,
              sessions.status AS session_status,
              sessions.provider_name,
              sessions.provider_instance_id,
              {native_thread} AS provider_thread_id,
              {turn_state} AS observed_turn_state,
              sessions.runtime_mode AS session_runtime_mode,
              sessions.active_turn_id,
              sessions.last_error,
              sessions.updated_at AS session_updated_at
            FROM projection_threads AS threads
            INNER JOIN projection_projects AS projects
              ON projects.project_id = threads.project_id
            LEFT JOIN projection_thread_sessions AS sessions
              ON sessions.thread_id = threads.thread_id
            WHERE threads.deleted_at IS NULL
              AND projects.deleted_at IS NULL
              AND threads.archived_at IS NULL
            ORDER BY
              MAX(
                COALESCE(threads.updated_at, ''),
                COALESCE(sessions.updated_at, ''),
                COALESCE(threads.settled_at, '')
              ) DESC,
              threads.thread_id ASC
            LIMIT ?
            """,
            (T3_MAX_THREADS + 1,),
        ).fetchall()
        truncated = len(rows) > T3_MAX_THREADS
        rows = rows[:T3_MAX_THREADS]
        threads = []
        for row in rows:
            instance_from_model, model, reasoning = _parse_model_selection(
                row["model_selection_json"]
            )
            provider_instance = row["provider_instance_id"] or instance_from_model
            provider = _normalize_provider(
                row["provider_name"],
                provider_instance,
                model,
            )
            threads.append(
                T3ThreadView(
                    thread_id=str(row["thread_id"]),
                    project_id=str(row["project_id"]),
                    repository_name=repository_project(row["worktree_path"] or row["workspace_root"]),
                    project_title=_bounded_text(
                        row["project_title"],
                        T3_MAX_TITLE_LENGTH,
                    ),
                    thread_title=_bounded_text(
                        row["thread_title"],
                        T3_MAX_TITLE_LENGTH,
                    ),
                    workspace_root=str(row["workspace_root"]),
                    branch=str(row["branch"]) if row["branch"] else None,
                    worktree_path=(
                        str(row["worktree_path"]) if row["worktree_path"] else None
                    ),
                    provider=provider,
                    provider_instance=(
                        str(provider_instance)[:128] if provider_instance else None
                    ),
                    provider_thread_id=(
                        str(row["provider_thread_id"])
                        if row["provider_thread_id"]
                        else None
                    ),
                    model=model,
                    reasoning_effort=reasoning,
                    runtime_mode=str(
                        row["session_runtime_mode"]
                        or row["thread_runtime_mode"]
                        or "unknown"
                    ),
                    interaction_mode=str(row["interaction_mode"] or "default"),
                    session_status=(
                        str(row["session_status"]) if row["session_status"] else None
                    ),
                    active_turn_id=(
                        str(row["active_turn_id"])
                        if row["active_turn_id"]
                        else None
                    ),
                    latest_turn_id=(
                        str(row["latest_turn_id"])
                        if row["latest_turn_id"]
                        else None
                    ),
                    pending_approval_count=_nonnegative_int(
                        row["pending_approval_count"]
                    ),
                    pending_user_input_count=_nonnegative_int(
                        row["pending_user_input_count"]
                    ),
                    has_actionable_plan=bool(row["has_actionable_proposed_plan"]),
                    last_error_present=bool(row["last_error"]),
                    started_at=_latest_time(row["thread_created_at"]).timestamp() or None,
                    updated_at=(
                        _latest_time(row["session_updated_at"])
                        if row["session_status"] == "error" and row["observed_turn_state"] not in {"pending", "running"}
                        else _latest_time(row["thread_updated_at"], row["session_updated_at"], row["settled_at"])
                    ),
                    deep_link=_deep_link(environment_id, str(row["thread_id"])),
                    turn_state=str(row["observed_turn_state"]) if row["observed_turn_state"] is not None else None,
                )
            )
        user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        return T3Snapshot(
            observed_at=now(),
            database_path=database,
            schema_fingerprint=_actual_schema_fingerprint(connection),
            sqlite_user_version=user_version,
            threads=tuple(threads),
            truncated=truncated,
        )
    finally:
        connection.close()


_V2_FINISHED_WORKER = frozenset({"completed", "failed", "cancelled", "interrupted"})
_V2_ACTIVE_RUN = "('preparing', 'starting', 'running', 'waiting')"
# T3 keeps a follow-up it has not released as a queued run flagged queueHeld.
# It is a note to itself, not work, and it never stands in for the latest run.
_V2_UNHELD_RUN = (
    "NOT (runs.status = 'queued' "
    "AND COALESCE(json_extract(CASE WHEN octet_length(runs.payload_json) <= 65536 THEN runs.payload_json ELSE '{}' END, '$.queueHeld'), 0) = 1)"
)


@dataclass
class _V2ReadCache:
    identity: tuple | None = None
    watermark: datetime | None = None
    reconciled_at: datetime | None = None
    rows: dict = field(default_factory=dict)
    #: The newest root and the newest worker that did not fit, as sort keys.
    left_out: tuple = (None, None)
    views: dict = field(default_factory=dict)
    payloads: dict = field(default_factory=dict)
    final_views: dict = field(default_factory=dict)
    worker_ids: set[str] = field(default_factory=set)
    projects: dict = field(default_factory=dict)
    lineage_at: datetime | None = None
    #: rowid -> (index key, row or None when older than a day); see _v2_workers.
    workers: dict = field(default_factory=dict)
    workers_at: datetime | None = None
    #: When they were last read, and T3's last sub-agent then: (time, (rowid, id)).
    workers_seen: tuple[datetime, tuple] | None = None


# Each service owns its cache. A wrapped reader keeps the public reader contract
# and can still use the same cache on its short-lived worker threads.
_v2_read_cache: ContextVar[_V2ReadCache | None] = ContextVar("t3_read_cache", default=None)


_V2_THREADS_SQL = f"""
WITH candidate_threads AS (
  SELECT thread_id, project_id, title, default_provider, runtime_mode,
    interaction_mode, active_provider_thread_id, created_at, updated_at,
    archived_at, deleted_at, {{thread_instance_column}},
    CASE WHEN octet_length(payload_json) <= 65536 THEN payload_json ELSE '{{}}' END AS payload_json
  FROM orchestration_v2_projection_threads AS threads
  WHERE threads.deleted_at IS NULL AND threads.archived_at IS NULL
    AND threads.project_id IN (SELECT project_id FROM projection_projects WHERE deleted_at IS NULL)
    AND {{lineage_filter}}
  ORDER BY julianday(threads.updated_at) DESC, threads.thread_id ASC
  LIMIT ?
)
SELECT
  threads.thread_id,
  threads.payload_json,
  threads.project_id,
  projects.title AS project_title,
  threads.title AS thread_title,
  projects.workspace_root,
  json_extract(threads.payload_json, '$.branch') AS branch,
  json_extract(threads.payload_json, '$.worktreePath') AS worktree_path,
  json_extract(threads.payload_json, '$.modelSelection') AS model_selection_json,
  json_extract(threads.payload_json, '$.settledAt') AS settled_at,
  threads.default_provider,
  {{instance_column}} AS provider_instance_id,
  threads.runtime_mode,
  threads.interaction_mode,
  threads.active_provider_thread_id,
  threads.created_at AS thread_created_at,
  threads.updated_at AS thread_updated_at,
  (SELECT COUNT(*) FROM orchestration_v2_projection_runtime_requests AS requests
     WHERE requests.thread_id = threads.thread_id
       AND requests.status = 'pending'
       AND requests.kind NOT IN ('user_input', 'dynamic_tool_call', 'auth_refresh'))
    AS pending_approval_count,
  (SELECT COUNT(*) FROM orchestration_v2_projection_runtime_requests AS requests
     WHERE requests.thread_id = threads.thread_id
       AND requests.status = 'pending' AND requests.kind = 'user_input')
    AS pending_user_input_count,
  EXISTS (SELECT 1 FROM orchestration_v2_projection_plans AS plans
            WHERE plans.thread_id = threads.thread_id
              AND plans.kind = 'proposed_plan' AND plans.status = 'active')
    AS has_actionable_proposed_plan,
  active_run.run_id AS active_run_id,
  active_run.status AS active_run_status,
  {{active_provider_column}} AS active_run_provider,
  {{active_instance_column}} AS active_run_instance,
  {{active_thread_column}} AS active_run_thread,
  json_extract(CASE WHEN octet_length(active_run.payload_json) <= 65536 THEN active_run.payload_json ELSE '{{}}' END, '$.modelSelection') AS active_run_model_selection,
  (SELECT runs.run_id FROM orchestration_v2_projection_runs AS runs
     WHERE runs.thread_id = threads.thread_id AND {_V2_UNHELD_RUN}
     ORDER BY runs.ordinal DESC LIMIT 1) AS latest_run_id,
  (SELECT runs.status FROM orchestration_v2_projection_runs AS runs
     WHERE runs.thread_id = threads.thread_id AND {_V2_UNHELD_RUN}
     ORDER BY runs.ordinal DESC LIMIT 1) AS latest_run_status,
  (SELECT COALESCE(runs.completed_at, runs.requested_at)
     FROM orchestration_v2_projection_runs AS runs
     WHERE runs.thread_id = threads.thread_id AND {_V2_UNHELD_RUN}
     ORDER BY runs.ordinal DESC LIMIT 1) AS latest_run_time
FROM candidate_threads AS threads
INNER JOIN projection_projects AS projects
  ON projects.project_id = threads.project_id
LEFT JOIN orchestration_v2_projection_runs AS active_run
  ON active_run.run_id = (
    SELECT runs.run_id FROM orchestration_v2_projection_runs AS runs
    WHERE runs.thread_id = threads.thread_id AND runs.status IN {_V2_ACTIVE_RUN}
    ORDER BY runs.ordinal DESC LIMIT 1
  )
WHERE threads.deleted_at IS NULL
  AND projects.deleted_at IS NULL
  AND threads.archived_at IS NULL
ORDER BY
  MAX(
    COALESCE(julianday(threads.updated_at), 0),
    COALESCE(julianday(latest_run_time), 0),
    COALESCE(julianday(json_extract(threads.payload_json, '$.settledAt')), 0)
  ) DESC,
  threads.thread_id ASC
"""

#: How a v2 run reads to the state mapper. The run, not a transport session,
#: is the unit of work in orchestrator v2.
_V2_ACTIVE_AS_SESSION = {
    "preparing": "starting",
    "starting": "starting",
    "running": "running",
    "waiting": "running",
}
_V2_FINISHED_AS_TURN = {
    "completed": "completed",
    "failed": "error",
    "interrupted": "interrupted",
    "cancelled": "interrupted",
    "rolled_back": "interrupted",
}


def _v2_workers(connection, select, thread_ids, known, *, changed, selected, recheck, since) -> dict:
    """The sub-agents of these threads, by rowid: T3's index key for each, and
    the row for those of the last day.

    T3 keeps every sub-agent a thread ever had, with its whole answer. Its
    index names them without reading them, so only the ones that are new,
    unfinished or changed since ``known`` are read. T3 moves a thread's own
    time with each of its sub-agents, so in ``changed`` threads the stamp of
    every known row is compared too. ``recheck`` reads all known rows again."""
    marks = ",".join("?" for _ in thread_ids)
    keys = {rowid: key for rowid, *key in connection.execute(
        "SELECT rowid, thread_id, status, completion_delivery_state, run_id "
        f"FROM orchestration_v2_projection_subagents WHERE thread_id IN ({marks})", thread_ids)}
    workers, unread, stamped = {}, [], []
    for rowid, key in keys.items():
        old_key, row = known.get(rowid, (None, None))
        if (old_key != key or key[1] not in _V2_FINISHED_WORKER
                or (row is not None and (recheck or row["child_thread_id"] in selected))):
            unread.append(rowid)
        elif row is not None and key[0] in changed:
            stamped.append(rowid)
        workers[rowid] = key, row
    listed = "WHERE worker.rowid IN (SELECT value FROM json_each(?))"
    table = "FROM orchestration_v2_projection_subagents AS worker"
    unread += [rowid for part in _json_lists(stamped)
               for rowid, stamp in connection.execute(f"SELECT rowid, updated_at {table} {listed}", (part,))
               if stamp != workers[rowid][1]["updated_at"]]
    for rowid in unread:
        workers[rowid] = keys[rowid], None
    # A first reading needs every row, so it asks by thread: a long list of
    # row numbers would use up the work this connection may do sooner.
    parts = [(listed, (part,)) for part in _json_lists(unread)] if known else [(f"WHERE thread_id IN ({marks})", thread_ids)]
    for where, values in parts:
        for row in connection.execute(
            f"{select} {table} {where} AND julianday(updated_at) >= julianday(?)", (*values, since.isoformat())
        ):
            workers[row["worker_row"]] = keys[row["worker_row"]], _v2_worker(row)
    return workers


def _json_lists(rowids: list[int]) -> list[str]:
    """Short enough for the length limit on this connection."""
    return [json.dumps(rowids[start:start + 4_096]) for start in range(0, len(rowids), 4_096)]


def _v2_worker(row: sqlite3.Row) -> dict:
    """One sub-agent, with what its answer says about the failure, not the answer."""
    worker = dict(row)
    result = worker.pop("result")
    worker["infrastructure_stop"] = worker["status"] == "failed" and delegated_infrastructure_stop(result)
    return worker


def _read_v2_snapshot(
    database: Path,
    *,
    environment_id: str | None,
    connector: Callable[..., sqlite3.Connection],
    now: Callable[[], datetime],
) -> T3Snapshot | None:
    """Threads from ``statev2.sqlite``; None when it holds no v2 projection yet."""
    connection = _open_read_only(database, connector=connector)
    try:
        _bound_query_budget(connection)
        connection.execute("BEGIN")
        columns = {table: _table_columns(connection, table) for table in _V2_REQUIRED_COLUMNS}
        if not columns["orchestration_v2_projection_threads"]:
            return None
        user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if any(
            not required.issubset(columns.get(table, frozenset()))
            for table, required in _V2_REQUIRED_COLUMNS.items()
        ):
            return T3Snapshot(
                observed_at=now(),
                database_path=database,
                schema_fingerprint=_actual_schema_fingerprint(connection, _V2_REQUIRED_COLUMNS),
                sqlite_user_version=user_version,
                threads=(),
                compatible=False,
                reason=T3_REASON_UNSUPPORTED,
            )
        instance_column = (
            "threads.provider_instance_id"
            if "provider_instance_id" in columns["orchestration_v2_projection_threads"]
            else "NULL"
        )
        query = _V2_THREADS_SQL.replace("{instance_column}", instance_column).replace(
            "{thread_instance_column}", instance_column + " AS provider_instance_id"
        )
        run_columns = columns["orchestration_v2_projection_runs"]
        for placeholder, column in (
            ("active_provider_column", "provider"),
            ("active_instance_column", "provider_instance_id"),
            ("active_thread_column", "provider_thread_id"),
        ):
            expression = f"active_run.{column}" if column in run_columns else "NULL"
            query = query.replace("{" + placeholder + "}", expression)
        subagent_columns = _table_columns(connection, "orchestration_v2_projection_subagents")
        observed_at = now()
        cutoff = observed_at - timedelta(seconds=T3_RECENT_WORKER_SECONDS)
        stat = database.stat()
        identity = (
            str(database), stat.st_dev, stat.st_ino, environment_id,
            user_version, tuple(columns.values()), subagent_columns,
        )
        cache = _v2_read_cache.get() or _V2ReadCache()
        if cache.identity != identity:
            cache = _V2ReadCache(identity=identity)
        # T3 writes UTC with either Z or +00:00, and optional fractions.
        # Re-read the watermark second to preserve the indexed text range,
        # then compare parsed instants so a newer fraction cannot be missed.
        lower_bound = cache.watermark.astimezone(timezone.utc).isoformat()[:19] if cache.watermark else ""
        metadata = connection.execute(
            "SELECT thread_id, updated_at FROM orchestration_v2_projection_threads "
            "WHERE project_id IN (SELECT project_id FROM projection_projects) AND updated_at >= ?", (lower_bound,),
        ).fetchall() if cache.watermark else ()
        updated = {row["thread_id"]: _latest_time(row["updated_at"]) for row in metadata}
        changed = {key for key, stamp in updated.items() if cache.watermark is None or stamp > cache.watermark}
        live = {key for key, row in cache.rows.items() if row["active_run_id"] is not None}
        if {"child_thread_id", "status"}.issubset(subagent_columns):
            parent_column = "thread_id" if "thread_id" in subagent_columns else "NULL"
            for parent, child in connection.execute(
                # Found in T3's own index on status, not by reading every row.
                f"SELECT {parent_column}, child_thread_id FROM orchestration_v2_projection_subagents "
                "WHERE rowid IN (SELECT rowid FROM orchestration_v2_projection_subagents "
                "WHERE status IN ('running', 'starting', 'active', 'pending'))"
            ):
                live.update(key for key in (parent, child) if key is not None)
        projects = {row[0]: tuple(row[1:]) for row in connection.execute(
            "SELECT project_id, title, workspace_root, updated_at, deleted_at FROM projection_projects"
        )}
        changed_projects = {key for key in cache.projects.keys() | projects.keys()
                            if cache.projects.get(key) != projects.get(key)}
        selected = changed | live | {key for key, row in cache.rows.items() if row["project_id"] in changed_projects}
        worker_filter = "COALESCE(json_extract(CASE WHEN octet_length(threads.payload_json) <= 65536 THEN threads.payload_json ELSE '{}' END, '$.lineage.relationshipToParent'), '') = 'subagent'"
        if "child_thread_id" in subagent_columns:
            worker_filter = f"(threads.thread_id IN (SELECT child_thread_id FROM orchestration_v2_projection_subagents WHERE child_thread_id IS NOT NULL) OR {worker_filter})"
        recent_worker = (
            f"(julianday(threads.updated_at) >= julianday(?) OR EXISTS (SELECT 1 FROM orchestration_v2_projection_runs runs "
            f"WHERE runs.thread_id = threads.thread_id AND runs.status IN {_V2_ACTIVE_RUN}))"
        )
        reconcile = (cache.reconciled_at is None
                     or not 0 <= (observed_at - cache.reconciled_at).total_seconds() < T3_RECONCILE_INTERVAL_SECONDS)
        # What was left out is not in the cache, so a list that was cut off is
        # read from the start at each of these checks.
        cold = not cache.watermark or (reconcile and any(cache.left_out))
        rows_by_id = {} if cold else {key: row for key, row in cache.rows.items() if key not in selected}
        if reconcile and rows_by_id:
            # Archival and deletion need not advance updated_at. Check only
            # identities here; idle threads still avoid the projection joins.
            retained = {row[0] for row in connection.execute(
                "SELECT thread_id FROM orchestration_v2_projection_threads "
                "WHERE deleted_at IS NULL AND archived_at IS NULL "
                "AND project_id IN (SELECT project_id FROM projection_projects WHERE deleted_at IS NULL)"
            )}
            rows_by_id = {key: row for key, row in rows_by_id.items() if key in retained}
        if cold:
            roots = connection.execute(query.replace("{lineage_filter}", f"NOT ({worker_filter})"), (T3_MAX_THREADS + 1,)).fetchall()
            workers = connection.execute(query.replace("{lineage_filter}", f"{recent_worker} AND ({worker_filter})"), (cutoff.isoformat(), T3_MAX_THREADS + 1,)).fetchall()
            rows_by_id.update((row["thread_id"], row) for row in (*roots, *workers))
        # The windows must not displace a live child or its parent, nor a
        # thread that waits for the person.
        waiting = {key for key, row in cache.rows.items()
                   if row["pending_approval_count"] > 0 or row["pending_user_input_count"] > 0}
        refresh = (live | waiting) - rows_by_id.keys() if cold else selected
        if refresh:
            # Bound both SQLite's variable count and the retained projection.
            ordered = sorted(refresh)
            for offset in range(0, len(ordered), 256):
                chunk = ordered[offset:offset + 256]
                placeholders = ",".join("?" for _ in chunk)
                predicate = f"threads.thread_id IN ({placeholders})"
                fresh = connection.execute(query.replace("{lineage_filter}", predicate), (*chunk, len(chunk))).fetchall()
                rows_by_id.update((row["thread_id"], row) for row in fresh)
        # Finished workers age out even when another thread owns all the writes.
        thread_times = {key: _latest_time(row["thread_updated_at"]) for key, row in rows_by_id.items()}
        # On a cold read the two windows already contain the timestamps we
        # need. Avoid fetching and parsing the entire history a second time.
        # A thread that has just left keeps its time here, or it would count
        # as changed at every later reading.
        if cold:
            updated |= thread_times

        def newest_first(row):
            return -thread_times[row["thread_id"]].timestamp(), row["thread_id"]

        rows = sorted(rows_by_id.values(), key=lambda row: (
            not (row["thread_id"] in live or row["active_run_id"] is not None or row["pending_approval_count"] > 0 or row["pending_user_input_count"] > 0),
            *newest_first(row),
        ))
        worker_ids = cache.worker_ids & rows_by_id.keys()
        candidate_ids = sorted(rows_by_id.keys() - cache.rows.keys() | (selected & rows_by_id.keys()))
        if "child_thread_id" in subagent_columns:
            for offset in range(0, len(candidate_ids), 256):
                chunk = candidate_ids[offset:offset + 256]
                placeholders = ",".join("?" for _ in chunk)
                worker_ids.update(row[0] for row in connection.execute(
                    "SELECT child_thread_id FROM orchestration_v2_projection_subagents "
                    f"WHERE child_thread_id IN ({placeholders})", chunk,
                ))
        roots, workers = [], []
        payloads = {}
        for row in rows:
            tid = row["thread_id"]
            previous_row = cache.rows.get(tid)
            payload = (cache.payloads[tid] if previous_row is not None and previous_row["payload_json"] == row["payload_json"]
                       else json.loads(row["payload_json"]))
            payloads[tid] = payload
            worker = row["thread_id"] in worker_ids or (payload.get("lineage") or {}).get("relationshipToParent") == "subagent"
            if worker:
                if thread_times[tid] >= cutoff or row["active_run_id"] is not None:
                    workers.append(row)
            else:
                roots.append(row)
        root_out, worker_out = (None, None) if cold else cache.left_out
        if worker_out is not None and -worker_out[0] < cutoff.timestamp():
            worker_out = None
        for kept, out in ((roots, root_out), (workers, worker_out)):
            if out is not None and (changed - rows_by_id.keys() or len(kept) < T3_MAX_THREADS
                                    or newest_first(kept[T3_MAX_THREADS - 1]) > out):
                # A thread that was left out is gone, or belongs in the list now.
                cache.reconciled_at = None
                return _read_v2_snapshot(database, environment_id=environment_id, connector=connector, now=now)
        left_out = tuple(
            min([*map(newest_first, kept[T3_MAX_THREADS:]), *([out] if out else [])], default=None)
            for kept, out in ((roots, root_out), (workers, worker_out))
        )
        truncated = any(left_out)
        rows = sorted((*roots[:T3_MAX_THREADS], *workers[:T3_MAX_THREADS]), key=newest_first)
        binding_columns = _table_columns(connection, "orchestration_v2_projection_provider_threads")
        has_driver_bindings = {"provider_thread_id", "driver"}.issubset(binding_columns)
        selected_provider_threads = {row["active_run_thread"] or row["active_provider_thread_id"] for row in rows}
        selected_provider_threads.discard(None)
        bindings = []
        if has_driver_bindings and selected_provider_threads:
            placeholders = ",".join("?" for _ in selected_provider_threads)
            bindings = [dict(binding) for binding in connection.execute(
                "SELECT provider_thread_id, driver, "
                + ("thread_id" if "thread_id" in binding_columns else "NULL AS thread_id") + ", "
                + ("provider_instance_id" if "provider_instance_id" in binding_columns else "NULL AS provider_instance_id")
                + (", status" if "status" in binding_columns else ", NULL AS status")
                + (", CASE WHEN octet_length(payload_json) <= 65536 THEN payload_json ELSE '{}' END AS payload_json" if "payload_json" in binding_columns else ", '{}' AS payload_json")
                + " FROM orchestration_v2_projection_provider_threads "
                f"WHERE provider_thread_id IN ({placeholders}) LIMIT ?",
                (*selected_provider_threads, T3_MAX_THREADS * 4),
            )]
        bindings_by_thread = {}
        for binding in bindings:
            binding["payload_json"] = json.loads(binding["payload_json"])
            bindings_by_thread.setdefault(binding["provider_thread_id"], []).append(binding)
        threads = []
        views = {}
        for row in rows:
            tid = row["thread_id"]
            binding_key = row["active_run_thread"] or row["active_provider_thread_id"]
            bound = bindings_by_thread.get(binding_key, [])
            previous = cache.views.get(tid)
            if previous is not None and cache.rows.get(tid) == row and previous[0] == bound:
                threads.append(previous[1])
                views[tid] = previous
                continue
            instance_from_model, model, reasoning = _parse_model_selection(
                row["model_selection_json"]
            )
            provider_instance = row["provider_instance_id"] or instance_from_model
            active_provider = row["active_run_provider"]
            provider = active_provider or row["default_provider"]
            provider_thread = row["active_provider_thread_id"]
            if active_provider:
                default_instance = provider_instance
                provider_instance = row["active_run_instance"] or active_provider
                provider_thread = row["active_run_thread"]
                if provider_instance != default_instance:
                    model = reasoning = None
            if row["active_run_model_selection"] is not None:
                _requested_instance, model, reasoning = _parse_model_selection(
                    row["active_run_model_selection"]
                )
            if has_driver_bindings:
                # Current v2 provider columns contain user-defined instance IDs.
                # The bound provider thread owns the actual driver identity.
                binding = bindings_by_thread.get(provider_thread, ())
                # A task that has not started has none yet and keeps T3's choice.
                if binding:
                    provider = binding[0]["driver"] if len(binding) == 1 else "other"
                if len(binding) == 1 and binding[0]["provider_instance_id"]:
                    bound_instance_id = binding[0]["provider_instance_id"]
                    if provider_instance != bound_instance_id:
                        model = reasoning = None
                    provider_instance = bound_instance_id
            active_status = row["active_run_status"]
            latest_status = row["latest_run_status"]
            threads.append(
                T3ThreadView(
                    thread_id=str(row["thread_id"]),
                    project_id=str(row["project_id"]),
                    repository_name=repository_project(row["worktree_path"] or row["workspace_root"]),
                    project_title=_bounded_text(row["project_title"], T3_MAX_TITLE_LENGTH),
                    thread_title=_bounded_text(row["thread_title"], T3_MAX_TITLE_LENGTH),
                    workspace_root=str(row["workspace_root"]),
                    branch=str(row["branch"]) if row["branch"] else None,
                    worktree_path=str(row["worktree_path"]) if row["worktree_path"] else None,
                    provider=_normalize_provider(
                        provider, provider_instance, model
                    ),
                    provider_instance=(
                        str(provider_instance)[:128] if provider_instance else None
                    ),
                    provider_thread_id=(
                        str(provider_thread)
                        if provider_thread
                        else None
                    ),
                    model=model,
                    reasoning_effort=reasoning,
                    runtime_mode=str(row["runtime_mode"] or "unknown"),
                    interaction_mode=str(row["interaction_mode"] or "default"),
                    session_status=_V2_ACTIVE_AS_SESSION.get(str(active_status)),
                    running_unattended=(
                        active_status == "running" and row["runtime_mode"] == "full-access"
                        and has_driver_bindings and row["active_run_thread"] is not None
                    ),
                    active_turn_id=str(row["active_run_id"]) if row["active_run_id"] else None,
                    latest_turn_id=str(row["latest_run_id"]) if row["latest_run_id"] else None,
                    pending_approval_count=_nonnegative_int(row["pending_approval_count"]),
                    pending_user_input_count=_nonnegative_int(row["pending_user_input_count"]),
                    has_actionable_plan=bool(row["has_actionable_proposed_plan"]),
                    last_error_present=latest_status == "failed",
                    started_at=_latest_time(row["thread_created_at"]).timestamp() or None,
                    updated_at=(
                        _latest_time(row["latest_run_time"])
                        if active_status is None and latest_status == "failed"
                        else _latest_time(row["thread_updated_at"], row["latest_run_time"], row["settled_at"])
                    ),
                    deep_link=_deep_link(environment_id, str(row["thread_id"])),
                    turn_state=(
                        None
                        if active_status is not None
                        else _V2_FINISHED_AS_TURN.get(str(latest_status))
                    ),
                )
            )
            views[tid] = (bound, threads[-1])
        from .lineage_adapters import read_t3_registry_providers, t3_parent_links, t3_subagent_key

        # Bind only the selected provider thread. Native IDs, not T3's own
        # provider-thread handles, join the hook/transcript roster.
        lineage_rows = []
        for row, thread in zip(rows, threads, strict=True):
            lineage_rows.append({
                "thread_id": thread.thread_id,
                "default_provider": thread.provider,
                "active_provider_thread_id": thread.provider_thread_id,
                "payload_json": payloads[thread.thread_id],
            })
        subagents = []
        known_workers, workers_at, workers_seen = {}, None, None
        if {"thread_id", "child_thread_id", "payload_json"}.issubset(subagent_columns):
            status_column = "status" if "status" in subagent_columns else "NULL"
            instance_column = "provider_instance_id" if "provider_instance_id" in subagent_columns else "NULL"
            if lineage_rows:
                native_ref = (
                    "CASE WHEN child_thread_id IS NULL THEN "
                    "json_extract(CASE WHEN octet_length(payload_json) <= 65536 "
                    "THEN payload_json ELSE '{}' END, '$.nativeTaskRef') ELSE NULL END"
                )
                # T3 leaves this empty for a delegated task. The child's own
                # thread still names the provider thread it runs in.
                binding_column = (
                    "COALESCE(" + ("NULLIF(provider_thread_id, '')" if "provider_thread_id" in subagent_columns else "NULL")
                    + ", (SELECT child.active_provider_thread_id FROM orchestration_v2_projection_threads child "
                    "WHERE child.thread_id = child_thread_id))"
                )
                stamp_column = "updated_at" if "updated_at" in subagent_columns else "NULL"
                select = (
                    f"SELECT worker.rowid AS worker_row, {stamp_column} AS updated_at, "
                    f"thread_id, child_thread_id, {status_column} AS status, {instance_column} AS provider_instance_id, "
                    f"{binding_column} AS binding_id, {native_ref} AS native_task_ref, "
                    "json_extract(CASE WHEN octet_length(payload_json) <= 65536 THEN payload_json ELSE '{}' END, '$.title') AS task_title, "
                    "json_extract(CASE WHEN octet_length(payload_json) <= 65536 THEN payload_json ELSE '{}' END, '$.result') AS result"
                )
                thread_ids = [row["thread_id"] for row in lineage_rows]
                day_ago = observed_at - timedelta(hours=24)
                if {"subagent_id", "status", "updated_at", "completion_delivery_state", "run_id"}.issubset(subagent_columns):
                    # Once in a while also look again at what is older than a day.
                    # A clock set back can bring those back too. SQLite gives a
                    # rowid out again only after its last row was deleted.
                    def last_worker(where, *values):
                        return tuple(connection.execute(
                            f"SELECT rowid, subagent_id FROM orchestration_v2_projection_subagents {where}", values,
                        ).fetchone() or (None, None))

                    known_workers, workers_at = cache.workers, cache.workers_at
                    if (
                        cache.workers_seen is None or workers_at is None or observed_at < cache.workers_seen[0]
                        or (observed_at - workers_at).total_seconds() >= T3_WORKERS_HOLD_SECONDS
                        or last_worker("WHERE rowid = ?", cache.workers_seen[1][0]) != cache.workers_seen[1]
                    ):
                        known_workers, workers_at = {}, observed_at
                    workers_seen = observed_at, last_worker("ORDER BY rowid DESC LIMIT 1")
                    known_workers = _v2_workers(
                        connection, select, thread_ids, known_workers,
                        changed=changed, selected=selected, recheck=reconcile, since=day_ago)
                    subagents = sorted(
                        (row for _, row in known_workers.values()
                         if row is not None and _latest_time(row["updated_at"]) >= day_ago),
                        key=lambda row: (row["updated_at"], row["worker_row"]), reverse=True,
                    )[:T3_MAX_THREADS * 2]
                else:
                    recent, parameters = "", list(thread_ids)
                    if "updated_at" in subagent_columns:
                        recent = " AND julianday(updated_at) >= julianday(?) ORDER BY updated_at DESC"
                        parameters.append(day_ago.isoformat())
                    placeholders = ",".join("?" for _ in thread_ids)
                    subagents = [_v2_worker(row) for row in connection.execute(
                        f"{select} FROM orchestration_v2_projection_subagents AS worker "
                        f"WHERE thread_id IN ({placeholders}){recent} LIMIT ?",
                        (*parameters, T3_MAX_THREADS * 2),
                    )]
        # Settled children leave the activity window before their native rows do.
        # Keep identity-only evidence without inventing worker activity.
        selected_ids = {row["thread_id"] for row in lineage_rows}
        missing = {worker["binding_id"]: worker for worker in subagents
                   if worker["child_thread_id"] not in selected_ids and worker["binding_id"]}
        if has_driver_bindings and "thread_id" in binding_columns and missing:
            placeholders = ",".join("?" for _ in missing)
            extra_bindings = connection.execute(
                "SELECT provider_thread_id, thread_id, driver, "
                + ("provider_instance_id" if "provider_instance_id" in binding_columns else "NULL AS provider_instance_id")
                + ", CASE WHEN octet_length(payload_json) <= 65536 THEN payload_json ELSE '{}' END AS payload_json "
                "FROM orchestration_v2_projection_provider_threads "
                f"WHERE provider_thread_id IN ({placeholders}) LIMIT ?", (*missing, T3_MAX_THREADS * 2),
            )
            for binding_row in extra_bindings:
                binding = dict(binding_row)
                worker = missing[binding["provider_thread_id"]]
                if binding["thread_id"] != worker["child_thread_id"]:
                    continue
                bindings.append(binding)
                lineage_rows.append({"thread_id": binding["thread_id"], "default_provider": binding["driver"],
                                     "active_provider_thread_id": binding["provider_thread_id"], "payload_json": {}})
        latest_workers = {}
        for worker in subagents:
            latest_workers.setdefault(worker["child_thread_id"], worker)
        stopped_children = {
            worker["child_thread_id"] for worker in latest_workers.values()
            if worker["status"] in {"cancelled", "interrupted"}
            or worker["infrastructure_stop"]
        }
        # Delegation records own the task title even when the child thread
        # still has its launcher's generic title.
        threads = [replace(thread, thread_title=_bounded_text(latest_workers[thread.thread_id]["task_title"], T3_MAX_TITLE_LENGTH))
                   if latest_workers.get(thread.thread_id, {}).get("task_title") else thread for thread in threads]
        threads = [replace(thread, delegated_stop=True) if thread.thread_id in stopped_children
                   and thread.active_turn_id is None and thread.turn_state in {"error", "interrupted"}
                   else thread for thread in threads]
        observed_at = now()
        # A link lives a day after it was last seen. One stamp an hour keeps it
        # alive without making every unchanged worker a new row each reading.
        lineage_at = (
            cache.lineage_at
            if cache.lineage_at is not None
            and 0 <= (observed_at - cache.lineage_at).total_seconds() < T3_LINEAGE_STAMP_HOLD_SECONDS
            else observed_at
        )
        registry_providers = read_t3_registry_providers(database.parent / "settings.json")
        keys, links = t3_parent_links(lineage_rows, bindings, observed_at=lineage_at.timestamp(),
                                      subagents=subagents, registry_providers=registry_providers)
        worker_titles = {}
        for worker in subagents:
            child = t3_subagent_key(worker, keys, registry_providers=registry_providers)
            if child and worker.get("task_title"):
                worker_titles.setdefault(child, _bounded_text(worker["task_title"], T3_MAX_TITLE_LENGTH))
        links_by_child = {}
        for link in links:
            links_by_child.setdefault(link.child, []).append(link)
        bound_thread_ids = {binding["thread_id"] for binding in bindings}
        for index, thread in enumerate(threads):
            key = keys[thread.thread_id]
            evidence = tuple(links_by_child.get(key, ()))
            # Older projections have no native binding table. Keep their
            # observation identity, but do not claim cross-provider lineage.
            native = key.split(":session:", 1)[1]
            previous = cache.final_views.get(thread.thread_id)
            same_targets = previous is not None and previous.parent_links == evidence
            same_identity = previous is not None and (
                not (links or thread.thread_id in bound_thread_ids)
                or (previous.provider == key.split(":", 1)[0] and previous.provider_thread_id == native)
            )
            if thread.thread_id not in selected and same_targets and same_identity and previous.delegated_stop == thread.delegated_stop and previous.thread_title == thread.thread_title and cache.views.get(thread.thread_id) == views.get(thread.thread_id):
                threads[index] = previous
            elif links or thread.thread_id in bound_thread_ids:
                threads[index] = replace(thread, provider=key.split(":", 1)[0], provider_thread_id=native, parent_links=evidence)
        fingerprint = _actual_schema_fingerprint(connection, _V2_REQUIRED_COLUMNS)
        if reconcile:
            cache.reconciled_at = observed_at
        cache.lineage_at = lineage_at
        cache.workers, cache.workers_at, cache.workers_seen = known_workers, workers_at, workers_seen
        cache.projects = projects
        cache.final_views = {thread.thread_id: thread for thread in threads}
        cache.worker_ids = worker_ids & {row["thread_id"] for row in rows}
        cache.views = views
        cache.payloads = {row["thread_id"]: payloads[row["thread_id"]] for row in rows}
        cache.left_out = left_out
        cache.identity = identity
        cache.rows = {row["thread_id"]: row for row in rows}
        if updated:
            latest_update = max(updated.values())
            cache.watermark = max(cache.watermark, latest_update) if cache.watermark else latest_update
        active_cache = _v2_read_cache.get()
        if active_cache is not None and active_cache is not cache:
            active_cache.__dict__.update(cache.__dict__)
        return T3Snapshot(
            observed_at=observed_at,
            database_path=database,
            schema_fingerprint=fingerprint,
            sqlite_user_version=user_version,
            threads=tuple(threads),
            native_workers=tuple(AgentStatus(
                provider=child.split(":", 1)[0], agent_id=child,
                display_name=worker_titles.get(child, "Worker"), mode=AgentMode.UNKNOWN,
                session_title=worker_titles.get(child), origin="T3 Code",
                updated_at=lineage_at, event_name="LineageObserved",
                parent_links=tuple(links_by_child[child]),
            ) for child in sorted({link.child for link in links} - {f"{thread.provider}:session:{thread.provider_thread_id}" for thread in threads})),
            truncated=truncated,
            reason=T3_REASON_TRUNCATED if truncated else None,
        )
    finally:
        connection.close()


def _t3_activity_signature(base_dir):
    root = _t3_root(base_dir)
    files = (root / T3_DATABASE_RELATIVE_PATH, root / T3_V2_DATABASE_RELATIVE_PATH)
    signature = []
    for path in (*files, *(path.with_name(path.name + "-wal") for path in files), root / "userdata/settings.json"):
        try:
            stat = path.stat()
            signature.append((stat.st_mtime_ns, stat.st_size, stat.st_ino))
        except OSError:
            signature.append(None)
    return tuple(signature)


class T3SnapshotService:
    """One daemon worker, latest-known-good state, and bounded polling."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        base_dir: Path | str | None = None,
        environment_id: str | None = None,
        reader: Callable[..., T3Snapshot] = read_t3_snapshot,
        monotonic: Callable[[], float] = time.monotonic,
        minimum_interval: float = T3_POLL_INTERVAL_SECONDS,
        process_running: Callable[[], bool] | None = None,
        activity: Callable[[], object] | None = None,
    ) -> None:
        from .t3_process import t3_code_running

        self._process_running = process_running or (lambda: t3_code_running(base_dir=self._base_dir))
        self._activity = activity or (lambda: _t3_activity_signature(self._base_dir))
        self._last_activity = None
        self._process_checked_at: float | None = None
        self._read_cache = _V2ReadCache()
        self._enabled = bool(enabled)
        self._base_dir = base_dir
        self._environment_id = environment_id
        self._reader = reader
        self._monotonic = monotonic
        self._minimum_interval = max(0.25, float(minimum_interval))
        self._lock = threading.RLock()
        self._generation = 0
        self._closed = False
        self._in_flight = False
        self._attempted_at: float | None = None
        self._has_active = False
        self._snapshot: T3Snapshot | None = None
        self._reason: str | None = None

    def observation(self) -> T3Observation:
        with self._lock:
            return self._observation_locked()

    def request(
        self,
        callback: Callable[[T3Observation], None] | None = None,
        *,
        force: bool = False,
    ) -> T3Observation:
        now = self._monotonic()
        with self._lock:
            if self._closed or not self._enabled:
                return self._observation_locked()
            interval = self._minimum_interval
            if self._snapshot is not None and self._reason is None:
                coalesce = T3_ACTIVE_COALESCE_SECONDS if self._has_active else T3_IDLE_POLL_INTERVAL_SECONDS
                interval = max(interval, coalesce)
            due = (
                force
                or self._attempted_at is None
                or now - self._attempted_at >= interval
            )
            if self._in_flight or not due:
                return self._observation_locked()
            reconcile = (self._attempted_at is not None
                         and now - self._attempted_at >= T3_RECONCILE_INTERVAL_SECONDS)
            activity = None
            if self._last_activity is not None:
                activity = self._activity()
                # Still notice a stopped host when its final database write
                # was already read, without scanning it on every idle tick.
                from .t3_process import T3_STOPPED_POLL_SECONDS

                if (not force and not reconcile and self._reason is None and activity == self._last_activity
                        and self._process_checked_at is not None
                        and now - self._process_checked_at < T3_STOPPED_POLL_SECONDS):
                    return self._observation_locked()
            self._process_checked_at = now
            if not self._process_running():
                if self._snapshot is not None:
                    self._read_cache = _V2ReadCache()
                self._snapshot = None
                self._last_activity = None
                self._reason = None
                return self._observation_locked()
            if activity is None:
                activity = self._activity()
            if not force and not reconcile and self._reason is None and self._attempted_at is not None and activity == self._last_activity:
                return self._observation_locked()
            self._generation += 1
            generation = self._generation
            self._in_flight = True
            self._attempted_at = now
            threading.Thread(
                target=self._run,
                args=(generation, callback, activity),
                name="JRBarT3Compatibility",
                daemon=True,
            ).start()
            return self._observation_locked()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._generation += 1

    def _observation_locked(self) -> T3Observation:
        return T3Observation(
            snapshot=self._snapshot,
            attempted_at=self._attempted_at,
            reason=self._reason,
            in_flight=self._in_flight,
        )

    def _run(
        self,
        generation: int,
        callback: Callable[[T3Observation], None] | None,
        activity: object,
    ) -> None:
        snapshot = None
        reason = None
        token = _v2_read_cache.set(self._read_cache)
        try:
            snapshot = self._reader(
                base_dir=self._base_dir,
                environment_id=self._environment_id,
            )
            if not snapshot.compatible:
                reason = snapshot.reason or T3_REASON_UNSUPPORTED
        except FileNotFoundError:
            reason = T3_REASON_MISSING
        except sqlite3.OperationalError as exc:
            reason = (
                T3_REASON_BUSY
                if "locked" in str(exc).casefold()
                or "busy" in str(exc).casefold()
                else T3_REASON_FAILED
            )
        except Exception:
            reason = T3_REASON_FAILED
        finally:
            _v2_read_cache.reset(token)

        observation = None
        with self._lock:
            if self._closed or generation != self._generation:
                self._in_flight = False
                return
            if snapshot is not None and snapshot.compatible:
                self._snapshot = snapshot
                self._has_active = bool(snapshot.active_count)
                self._last_activity = activity
                self._reason = None
            else:
                self._reason = reason or T3_REASON_FAILED
            self._in_flight = False
            observation = self._observation_locked()
        if callback is not None and observation is not None:
            try:
                callback(observation)
            except Exception:
                _log.warning("T3 Code compatibility observer failed", exc_info=True)


def reconcile_t3_snapshot_service(
    current: object | None,
    *,
    previous_policy: T3ReadOnlyPolicy | None,
    policy: T3ReadOnlyPolicy,
    factory: Callable[..., object] | None = None,
) -> object | None:
    """Admit one detector; the service gates disk reads on process and file changes."""
    if type(policy) is not T3ReadOnlyPolicy:
        raise TypeError("policy must be T3ReadOnlyPolicy")
    if not policy.should_instantiate:
        close = getattr(current, "close", None)
        if callable(close):
            close()
        return None
    if current is not None and previous_policy == policy:
        return current
    close = getattr(current, "close", None)
    if callable(close):
        close()
    service_factory = factory or T3SnapshotService
    return service_factory(
        enabled=True,
        base_dir=policy.base_dir,
        environment_id=policy.environment_id,
    )


def update_t3_snapshot_runtime(
    target: object,
    settings: object,
    *,
    factory: Callable[..., object] | None = None,
) -> T3ReadOnlyPolicy:
    """Reconcile automatic detection, preserving configured paths and statistics consent."""
    policy = project_t3_read_only_policy(settings)
    previous_policy = getattr(target, "_t3_read_only_policy", None)
    current = getattr(target, "_t3_snapshot_service", None)
    service = reconcile_t3_snapshot_service(
        current,
        previous_policy=(
            previous_policy
            if type(previous_policy) is T3ReadOnlyPolicy
            else None
        ),
        policy=policy,
        factory=factory,
    )
    setattr(target, "_t3_read_only_policy", policy)
    setattr(target, "_t3_snapshot_service", service)

    replace = getattr(getattr(target, "monitor", None), "replace_external_statuses", None)
    cleared = False
    if service is None or service is not current:
        if callable(replace):
            replace("t3code", ())
        cleared = True
    if service is None:
        return policy

    observation = service.observation()
    if policy.should_poll:
        service.request()
    if observation.snapshot is not None and observation.snapshot.compatible:
        if callable(replace):
            replace("t3code", _bounded_statuses(observation.statuses))
    elif not observation.in_flight and not cleared and callable(replace):
        replace("t3code", ())
    return policy


__all__ = [
    "T3_DATABASE_RELATIVE_PATH",
    "T3_MAXIMUM_TESTED_VERSION",
    "T3_MINIMUM_VERSION",
    "T3_PROTOCOL_FINGERPRINT",
    "T3_SOURCE_COMMIT",
    "T3Observation",
    "T3ReadOnlyPolicy",
    "T3Snapshot",
    "T3SnapshotService",
    "T3ThreadView",
    "default_t3_base_dir",
    "project_t3_read_only_policy",
    "read_t3_snapshot",
    "reconcile_t3_snapshot_service",
    "t3_database_path",
    "update_t3_snapshot_runtime",
]
