"""Local observations from Claude's session and error hooks."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import HookEvent

_MODEL = re.compile(r"(?:claude-[a-zA-Z0-9.-]{1,80}|sonnet|opus|haiku|opusplan|default)(?:\[1m\])?")
_DIGEST = re.compile(r"[0-9a-f]{32}")
_QUOTA_STATES = {"fired", "stale", "disabled"}
_TASK_LIMIT = 256
_SESSION_LIMIT = 256
_ERROR_WINDOW = 300
_ERROR_THRESHOLD = 3


@dataclass(frozen=True, slots=True)
class ClaudeActivityUpdate:
    kind: str
    value: str

    @classmethod
    def parse(cls, kind: object, value: object) -> ClaudeActivityUpdate | None:
        if type(kind) is not str or type(value) is not str:
            return None
        valid = (
            (kind == "model" and _MODEL.fullmatch(value))
            or (kind in {"task_created", "task_completed", "teammate_idle"} and _DIGEST.fullmatch(value))
            or (kind == "quota" and value in _QUOTA_STATES)
            or (kind in {"server_error", "turn_boundary"} and value == "")
        )
        return cls(kind, value) if valid else None


def activity_update(record: HookEvent) -> ClaudeActivityUpdate | None:
    if record.provider != "claude":
        return None
    raw = record.raw
    event = record.event_name
    if event in {"TaskCreated", "TaskCompleted", "TeammateIdle"}:
        identity = raw.get("teammate_name" if event == "TeammateIdle" else "task_id")
        if type(identity) is not str or not identity or len(identity) > 128 or not identity.isprintable():
            return None
        kind = {
            "TaskCreated": "task_created",
            "TaskCompleted": "task_completed",
            "TeammateIdle": "teammate_idle",
        }[event]
        digest = hashlib.sha256(identity.encode()).hexdigest()[:32]
        return ClaudeActivityUpdate(kind, digest)
    if event == "Notification":
        notification = raw.get("notification_type")
        if type(notification) is str and notification.startswith("quota_auto_resume_"):
            return ClaudeActivityUpdate.parse("quota", notification.removeprefix("quota_auto_resume_"))
    if event == "StopFailure" and raw.get("error") == "server_error":
        return ClaudeActivityUpdate("server_error", "")
    if record.agent_id is not None:
        return None
    if event in {"UserPromptSubmit", "SessionEnd", "Interrupt"}:
        return ClaudeActivityUpdate("turn_boundary", "")
    if event in {"SessionStart", "PostModelSwitch"}:
        return ClaudeActivityUpdate.parse("model", raw.get("model" if event == "SessionStart" else "to_model"))
    return None


@dataclass(frozen=True, slots=True)
class ClaudeSessionActivity:
    model: str | None = None
    tasks: frozenset[str] = frozenset()
    completed: frozenset[str] = frozenset()
    task_limit_reached: bool = False
    idle_teammates: frozenset[str] = frozenset()
    quota_auto_resume: str | None = None

    def apply(self, update: ClaudeActivityUpdate) -> ClaudeSessionActivity:
        kind, value = update.kind, update.value
        if kind == "model":
            return replace(self, model=value)
        if kind == "quota":
            return replace(self, quota_auto_resume=value)
        if kind == "turn_boundary":
            return replace(self, idle_teammates=frozenset(), quota_auto_resume=None)
        if kind == "teammate_idle":
            if len(self.idle_teammates) < _TASK_LIMIT:
                return replace(self, idle_teammates=self.idle_teammates | {value})
            return self
        if self.task_limit_reached:
            return self
        tasks = self.tasks | {value}
        if len(tasks) > _TASK_LIMIT:
            return replace(self, tasks=frozenset(), completed=frozenset(), task_limit_reached=True)
        completed = self.completed | {value} if kind == "task_completed" else self.completed
        return replace(self, tasks=tasks, completed=completed)

    def document(self) -> dict:
        result = {}
        if self.model is not None:
            result["model"] = self.model
        if self.tasks:
            result["tasks"] = {"completed": len(self.completed), "observed_total": len(self.tasks)}
        if self.idle_teammates:
            result["idle_teammates"] = len(self.idle_teammates)
        if self.quota_auto_resume is not None:
            result["quota_auto_resume"] = self.quota_auto_resume
        return result


@dataclass(frozen=True, slots=True)
class ClaudeObservations:
    sessions: tuple[tuple[str, ClaudeSessionActivity], ...] = ()
    server_errors: tuple[tuple[str, float], ...] = ()

    def apply(self, session: str, update: ClaudeActivityUpdate, at: float, now: float) -> ClaudeObservations:
        if update.kind == "server_error":
            if not now - _ERROR_WINDOW < at <= now:
                return self
            errors = {key: time for key, time in self.server_errors if time > now - _ERROR_WINDOW}
            errors[session] = max(at, errors.get(session, 0.0))
            newest = sorted(errors.items(), key=lambda item: item[1], reverse=True)[:_SESSION_LIMIT]
            return replace(self, server_errors=tuple(newest))
        sessions = dict(self.sessions)
        current = sessions.pop(session, None)
        if current is None and update.kind == "turn_boundary":
            return self
        sessions[session] = (current or ClaudeSessionActivity()).apply(update)
        return replace(self, sessions=tuple(sessions.items())[-_SESSION_LIMIT:])

    def health_document(self, now: float) -> dict:
        errors = sorted(self._recent_errors(now), reverse=True)
        if len(errors) < _ERROR_THRESHOLD:
            return {}
        return {"claude": {
            "reason": "server_error",
            "sessions": len(errors),
            "expires_at": errors[_ERROR_THRESHOLD - 1] + _ERROR_WINDOW,
        }}

    def _recent_errors(self, now: float) -> list[float]:
        return [at for _, at in self.server_errors if at <= now < at + _ERROR_WINDOW]

    def next_health_change_at(self, now: float) -> float | None:
        errors = self._recent_errors(now)
        return min(errors) + _ERROR_WINDOW if len(errors) >= _ERROR_THRESHOLD else None
