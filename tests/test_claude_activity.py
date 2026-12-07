"""Claude hook facts survive the normalized ledger and reach the core wire."""

import json
from datetime import datetime, timezone

import pytest

from jrbar import install
from jrbar.collector import LiveAgentMonitor
from jrbar.core_projection import build_state_document, project_session_rows
from jrbar.hook import HookProcessingOutcome, process_hook_payload
from jrbar.install import install_claude_hooks
from jrbar.operator_state import BootIdentifier, ClockSample


def test_claude_activity_projects_observations_without_changing_work(tmp_path):
    now = 1_800_000_000.0
    boot = BootIdentifier("claude-hook-test")
    monitor = LiveAgentMonitor(clock_sampler=lambda: ClockSample(now, now, boot))
    log = tmp_path / "claude.jsonl"

    def send(event, session="sample", *, second=1.0, **fields):
        nonlocal now
        now += second
        occurred = datetime.fromtimestamp(now, timezone.utc).isoformat()
        payload = {"hook_event_name": event, "session_id": session, **fields}
        return process_hook_payload(
            "claude", log, json.dumps(payload), logged_at=occurred,
            appended_handler=lambda hint, appended: monitor.reconcile_appended_line(
                hint, appended, log_path=log,
            ),
        )

    def session_activity():
        snapshot = monitor.snapshot()
        rows, _ = project_session_rows(snapshot, operator_state=snapshot.operator_state, now=now)
        return next(row for row in rows if row["id"] == "claude:session:sample")

    send("SessionStart", model="claude-sonnet-4-6")
    send("UserPromptSubmit")
    send("PermissionRequest", tool_name="Bash", tool_input={"command": "printf sample"})
    send("TaskCreated", task_id="task-a", task_subject="private sample subject")
    # One session can create multiple tasks in the same second. A duplicate
    # of the same task still counts once, and the worker contributes to its parent.
    assert send("TaskCreated", second=0.125, task_id="task-b", agent_id="worker") is HookProcessingOutcome.WRITTEN
    assert send("TaskCreated", second=0.125, task_id="task-b", agent_id="worker") is HookProcessingOutcome.DUPLICATE
    send("TaskCompleted", task_id="task-b", agent_id="worker")
    send("TaskCompleted", task_id="task-c")
    send("TeammateIdle", teammate_name="sample-teammate")
    send("PostModelSwitch", to_model="claude-opus-4-6[1m]")
    for state in ("fired", "stale", "disabled"):
        send("Notification", notification_type=f"quota_auto_resume_{state}")
        row = session_activity()
        assert row["mode"] == "waiting_for_input"
        assert row["claude_activity"] == {
            "model": "claude-opus-4-6[1m]",
            "tasks": {"completed": 2, "observed_total": 3},
            "idle_teammates": 1,
            "quota_auto_resume": state,
        }
    send("UserPromptSubmit")
    assert session_activity()["claude_activity"] == {
        "model": "claude-opus-4-6[1m]",
        "tasks": {"completed": 2, "observed_total": 3},
    }
    send("PostModelSwitch", to_model="unrecognized custom model")
    assert session_activity()["claude_activity"]["model"] == "claude-opus-4-6[1m]"
    for value in ("private sample subject", "sample-teammate", "task-a", "printf sample"):
        assert value not in log.read_text()

    def health(at):
        snapshot = monitor.snapshot()
        return build_state_document(
            now=at, generation=1, snapshot=snapshot, ask_statuses=(),
            unseen_completion_ids=(), operator_state=snapshot.operator_state,
        )["health"].get("provider_local")

    send("StopFailure", "sample", error="server_error")
    send("StopFailure", "sample", error="server_error")
    first_session_latest = now
    send("StopFailure", "other", error="server_error")
    for error in ("billing_error", "authentication_failed", "rate_limit"):
        send("StopFailure", "another", error=error)
    assert health(now) is None
    send("StopFailure", "another", error="server_error")
    expires = first_session_latest + 300
    assert health(expires - 0.01) == {
        "claude": {"reason": "server_error", "sessions": 3, "expires_at": expires}
    }
    assert health(expires) is None


def test_claude_hook_refresh_keeps_global_disable_and_foreign_hooks(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "_claude_hook_version", lambda: (2, 1, 251))
    config = tmp_path / "settings.json"
    log = tmp_path / "claude.jsonl"
    foreign = {"matcher": "", "hooks": [{"type": "command", "command": "/usr/bin/true"}]}
    config.write_text(json.dumps({"disableAllHooks": True, "hooks": {"TaskCreated": [foreign]}}))
    for attempt in range(2):
        result = install_claude_hooks(
            config_path=config, log_path=log, python_executable="/usr/bin/python3",
            preserve_activation=True,
        )
        assert result.changed is (attempt == 0)
    settings = json.loads(config.read_text())
    assert settings["disableAllHooks"]
    assert settings["hooks"]["TaskCreated"][0] == foreign
    for event in ("TaskCreated", "TaskCompleted", "TeammateIdle", "PostModelSwitch", "Notification", "StopFailure"):
        handler = settings["hooks"][event][-1]["hooks"][0]
        assert "--provider claude" in handler["command"]
        assert "onFailure" not in handler and "--decide" not in handler["command"]


@pytest.mark.parametrize("version, supported", [
    (None, ()),
    ("2.1.32", ()),
    ("2.1.33", ("TaskCompleted", "TeammateIdle")),
    ("2.1.84", ("TaskCompleted", "TeammateIdle", "TaskCreated")),
    ("2.1.88", ("TaskCompleted", "TeammateIdle", "TaskCreated")),
    ("2.1.89", ("TaskCompleted", "TeammateIdle", "TaskCreated", "PermissionDenied")),
    ("2.1.250", ("TaskCompleted", "TeammateIdle", "TaskCreated", "PermissionDenied")),
    ("2.1.251", ("TaskCompleted", "TeammateIdle", "TaskCreated", "PermissionDenied", "PostModelSwitch")),
])
def test_claude_installs_only_supported_versioned_hooks(tmp_path, monkeypatch, version, supported):
    from jrbar import hook_compatibility

    config = tmp_path / "settings.json"
    log = tmp_path / "claude.jsonl"
    with monkeypatch.context() as modern:
        modern.setattr(install, "_claude_hook_version", lambda: (2, 1, 332))
        install_claude_hooks(config_path=config, log_path=log)
    monkeypatch.setattr(
        hook_compatibility, "installed_versions",
        lambda binaries: {"claude": {"version": version}} if version is not None else {},
    )
    install_claude_hooks(config_path=config, log_path=log)
    hooks = json.loads(config.read_text())["hooks"]
    assert set(hooks) & install._CLAUDE_HOOK_MINIMUMS.keys() == set(supported)
    assert "PermissionRequest" in hooks
