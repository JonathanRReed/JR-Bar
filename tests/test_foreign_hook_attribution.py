from __future__ import annotations

import json

import pytest

from jrbar import process_registry
from jrbar.collector import LiveAgentMonitor
from jrbar.hook_ingress import AppOwnedHookIngressProcessor
from jrbar.hook_ingress_protocol import HookIngressRequest
from jrbar.operator_state import BootIdentifier, ClockSample

SESSION = "11111111-1111-4111-8111-111111111111"
NOW = 1_800_000_000.0


@pytest.mark.parametrize(("provider", "executable"), [("devin", "devin")])
def test_native_and_foreign_hook_show_one_session(tmp_path, monkeypatch, provider, executable):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("JRBAR_STATE_DIR", str(tmp_path))
    parent = process_registry.ProcessEntry(200, 1, NOW - 50, f"/bin/{executable}", None)
    monkeypatch.setattr(process_registry, "list_processes", lambda **_: {200: parent})
    monitor = LiveAgentMonitor(clock_sampler=lambda: ClockSample(NOW, NOW, BootIdentifier("boot")))
    for owner in (provider, "claude"):
        log = tmp_path / f"{owner}.jsonl"
        process = AppOwnedHookIngressProcessor(
            lambda hint: monitor.reconcile_refresh_hint(hint, log_path=log), confine_to=tmp_path,
        )
        for event in ("SessionStart", "UserPromptSubmit"):
            process(HookIngressRequest(owner, str(log), json.dumps({
                "hook_event_name": event, "session_id": SESSION, "cwd": "/tmp/project",
            }), ppid=200, ppid_start=NOW - 50, queued_at_epoch=NOW))
    snapshot = monitor.snapshot()
    assert [row.provider for row in (*snapshot.statuses, *snapshot.stale_statuses)] == [provider]
    assert process_registry.load_record("claude", SESSION, state_dir=tmp_path) is None


@pytest.mark.parametrize("native", tuple(process_registry.PROVIDER_PROCESS_NAMES))
@pytest.mark.parametrize("parent_known", [True, False])
def test_hook_config_matrix(tmp_path, monkeypatch, native, parent_known):
    from jrbar.hook import HookProcessingOutcome

    executable = sorted(process_registry.PROVIDER_PROCESS_NAMES[native])[0]
    parent = process_registry.ProcessEntry(200, 1, NOW - 50, executable, None)
    shell = process_registry.ProcessEntry(201, 200, NOW - 1, "/bin/sh", None)
    monkeypatch.setattr(process_registry, "list_processes", lambda **_: {200: parent, 201: shell})
    process = AppOwnedHookIngressProcessor(lambda hint: None, confine_to=tmp_path)

    for config in process_registry.PROVIDER_PROCESS_NAMES:
        request = HookIngressRequest(config, str(tmp_path / f"{config}.jsonl"), json.dumps({
            "hook_event_name": "SessionStart", "session_id": SESSION,
        }), ppid=201, ppid_start=NOW - (1 if parent_known else 50))
        if parent_known and native != config:
            assert process(request) is HookProcessingOutcome.IGNORED
            assert not (tmp_path / f"{config}.jsonl").exists()
        else:
            assert process(request) is HookProcessingOutcome.WRITTEN


@pytest.mark.parametrize("command", ["/bin/claude", "/bin/node", "/bin/renamed-claude"])
def test_claude_parent_is_not_relabelled(tmp_path, monkeypatch, command):
    from jrbar.hook import HookProcessingOutcome

    outer = process_registry.ProcessEntry(199, 1, NOW - 60, "/bin/devin", None)
    parent = process_registry.ProcessEntry(200, 199, NOW - 50, command, None)
    monkeypatch.setattr(process_registry, "list_processes", lambda **_: {199: outer, 200: parent})
    log = tmp_path / "claude.jsonl"
    process = AppOwnedHookIngressProcessor(lambda hint: None, confine_to=tmp_path)
    assert process(HookIngressRequest("claude", str(log), json.dumps({
        "hook_event_name": "SessionStart", "session_id": SESSION,
    }), ppid=200, ppid_start=NOW - 50)) is HookProcessingOutcome.WRITTEN
    assert log.exists()


def test_foreign_history_stays_gone_after_restart(tmp_path, monkeypatch):
    from jrbar.hook import hook_logged_at, process_hook_payload
    from jrbar.migration import remove_foreign_claude_history

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    state_dir = tmp_path / "state" / "jrbar"
    log = state_dir / "claude.jsonl"
    latest = state_dir / "latest.json"

    def new_monitor():
        return LiveAgentMonitor(
            latest_state_path=latest,
            clock_sampler=lambda: ClockSample(NOW, NOW, BootIdentifier("boot")),
        )

    genuine = "22222222-2222-4222-8222-222222222222"
    monitor = new_monitor()
    for session, command in [(SESSION, "/bin/devin"), (genuine, "/bin/node")]:
        entry = process_registry.ProcessEntry(200, 1, NOW - 50, command, None)
        process_registry.record_agent_process("claude", session, entry, state_dir=state_dir, now=NOW)
        process_hook_payload(
            "claude", log, json.dumps({"hook_event_name": "SessionStart", "session_id": session}),
            logged_at=hook_logged_at(NOW),
            refresh_hint_handler=lambda hint: monitor.reconcile_refresh_hint(hint, log_path=log),
        )
    monitor.write_latest_state()

    remove_foreign_claude_history(state_dir)
    remove_foreign_claude_history(state_dir)
    restored = new_monitor()
    restored.load_latest_state()
    assert {row.session_id for row in restored.current_statuses_by_key().values()} == {genuine}
    assert SESSION not in log.read_text()
    assert genuine in log.read_text()
    assert process_registry.load_record("claude", SESSION, state_dir=state_dir) is None
    assert process_registry.load_record("claude", genuine, state_dir=state_dir) is not None
