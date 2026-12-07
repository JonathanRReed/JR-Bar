from __future__ import annotations

import json

import pytest

from jrbar import hook_ingress, process_registry, process_table
from jrbar.collector import LiveAgentMonitor
from jrbar.hook import hook_logged_at
from jrbar.hook_ingress import AppOwnedHookIngressProcessor
from jrbar.hook_ingress_protocol import HookIngressRequest
from jrbar.operator_state import BootIdentifier, ClockSample

SESSION = "11111111-1111-4111-8111-111111111111"
NOW = 1_800_000_000.0


def _processes(monkeypatch, entries):
    monkeypatch.setattr(process_registry, "list_processes", lambda **_: entries)
    monkeypatch.setattr(process_table, "read_process_entry", entries.get)


@pytest.mark.parametrize(("provider", "executable"), [("devin", "devin")])
def test_native_and_foreign_hook_show_one_session(tmp_path, monkeypatch, provider, executable):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    parent = process_registry.ProcessEntry(200, 1, NOW - 50, f"/bin/{executable}", None)
    _processes(monkeypatch, {200: parent})
    monkeypatch.setattr(hook_ingress, "_native_hook_covers", lambda owner, _: owner == provider)
    monkeypatch.setattr(hook_ingress, "_replay_arguments", lambda _: {"logged_at": hook_logged_at(NOW)})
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
    assert process_registry.load_record(
        "claude", SESSION, state_dir=tmp_path / "state" / "jrbar",
    ) is None


@pytest.mark.parametrize("native", tuple(process_registry.PROVIDER_PROCESS_NAMES))
@pytest.mark.parametrize("parent_known", [True, False])
def test_hook_config_matrix(tmp_path, monkeypatch, native, parent_known):
    from jrbar.hook import HookProcessingOutcome

    executable = sorted(process_registry.PROVIDER_PROCESS_NAMES[native])[0]
    parent = process_registry.ProcessEntry(200, 1, NOW - 50, executable, None)
    shell = process_registry.ProcessEntry(201, 200, NOW - 1, "/bin/sh", None)
    _processes(monkeypatch, {200: parent, 201: shell})
    monkeypatch.setattr(hook_ingress, "_native_hook_covers", lambda owner, _: owner == native)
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
    _processes(monkeypatch, {199: outer, 200: parent})
    log = tmp_path / "claude.jsonl"
    process = AppOwnedHookIngressProcessor(lambda hint: None, confine_to=tmp_path)
    assert process(HookIngressRequest("claude", str(log), json.dumps({
        "hook_event_name": "SessionStart", "session_id": SESSION,
    }), ppid=200, ppid_start=NOW - 50)) is HookProcessingOutcome.WRITTEN
    assert log.exists()


def test_foreign_history_stays_gone_after_restart(tmp_path, monkeypatch):
    from jrbar.hook import process_hook_payload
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
    process_hook_payload(
        "claude", log, json.dumps({
            "hook_event_name": "PreToolUse", "session_id": SESSION,
            "agent_id": "foreign-worker", "tool_name": "Bash",
        }),
        logged_at=hook_logged_at(NOW),
        refresh_hint_handler=lambda hint: monitor.reconcile_refresh_hint(hint, log_path=log),
    )
    native = process_registry.ProcessEntry(200, 1, NOW - 50, "/bin/devin", None)
    process_registry.record_agent_process("devin", SESSION, native, state_dir=state_dir, now=NOW)
    monitor.write_latest_state()

    remove_foreign_claude_history(state_dir)
    remove_foreign_claude_history(state_dir)
    restored = new_monitor()
    restored.load_latest_state()
    assert {row.session_id for row in restored.current_statuses_by_key().values()} == {genuine}
    assert SESSION not in log.read_text()
    assert "foreign-worker" not in log.read_text()
    assert genuine in log.read_text()
    assert process_registry.load_record("claude", SESSION, state_dir=state_dir) is None
    assert process_registry.load_record("claude", genuine, state_dir=state_dir) is not None


@pytest.mark.parametrize("batch", [False, True])
def test_known_grok_hook_delivers_when_only_the_compatible_config_is_installed(tmp_path, monkeypatch, batch):
    from jrbar.hook import HookProcessingOutcome
    from jrbar.hook_dedupe import ResidentDeduplicators

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    state_dir = tmp_path / "state" / "jrbar"
    owner = process_registry.ProcessEntry(200, 1, NOW - 50, "/bin/grok", None)
    _processes(monkeypatch, {200: owner})
    monkeypatch.setattr(hook_ingress, "_replay_arguments", lambda _: {"logged_at": hook_logged_at(NOW)})
    monitor = LiveAgentMonitor(clock_sampler=lambda: ClockSample(NOW, NOW, BootIdentifier("boot")))
    grok_log = state_dir / "grok.jsonl"
    dedupe = ResidentDeduplicators()
    process = AppOwnedHookIngressProcessor(
        lambda hint: monitor.reconcile_refresh_hint(hint, log_path=grok_log), confine_to=state_dir,
        deduplicator_for=dedupe,
    )
    request = HookIngressRequest("claude", str(state_dir / "claude.jsonl"), json.dumps({
        "hookEventName": "SessionStart", "sessionId": SESSION,
        "workspaceRoot": "/tmp/fixture",
    }), ppid=200, ppid_start=NOW - 50)
    try:
        if batch:
            results = process.process_batch((request, request), admitted_times=(NOW, NOW))
            assert results == (HookProcessingOutcome.WRITTEN, HookProcessingOutcome.DUPLICATE)
        else:
            assert process(request) is HookProcessingOutcome.WRITTEN
    finally:
        dedupe.close()
    assert [status.provider for status in monitor.snapshot().statuses] == ["grok"]
    assert not (state_dir / "claude.jsonl").exists()


@pytest.mark.parametrize(
    ("owner", "native_prompt", "native_stop"),
    [
        ("codex", "UserPromptSubmit", "Stop"),
        ("cursor", "beforeSubmitPrompt", "stop"),
        ("devin", "UserPromptSubmit", "Stop"),
        ("gemini", "BeforeAgent", "AfterAgent"),
        ("grok", "UserPromptSubmit", "Stop"),
        ("kiro", "userPromptSubmit", "stop"),
        ("opencode", "UserPromptSubmit", "Stop"),
    ],
)
@pytest.mark.parametrize("configured", ["prompt", "stop"])
def test_foreign_copy_is_dropped_only_for_covered_event(
    tmp_path, monkeypatch, owner, native_prompt, native_stop, configured,
):
    from types import SimpleNamespace

    executable = min(process_registry.PROVIDER_PROCESS_NAMES[owner])
    parent = process_registry.ProcessEntry(200, 1, NOW - 50, executable, None)
    _processes(monkeypatch, {200: parent})
    configured_event = native_prompt if configured == "prompt" else native_stop
    def detector(_):
        return SimpleNamespace(hooks_enabled=True, hook_events=(configured_event,))

    monkeypatch.setattr("jrbar.providers.provider_spec", lambda _: SimpleNamespace(detector=detector))
    for event, covered in (("UserPromptSubmit", configured == "prompt"), ("Stop", configured == "stop")):
        request = HookIngressRequest(
            "claude", str(tmp_path / "claude.jsonl"),
            json.dumps({"hook_event_name": event, "session_id": SESSION}), ppid=200, ppid_start=NOW - 50,
        )
        routed, _ = hook_ingress._route_shim_hook(request, state_dir=tmp_path)
        if covered:
            assert routed is None
        else:
            assert routed is not None
            assert routed.provider == owner
            assert routed.log_path == str(tmp_path / f"{owner}.jsonl")


def test_foreign_permission_hook_cannot_reserve_a_decision_slot(tmp_path, monkeypatch):
    from unittest.mock import Mock

    parent = process_registry.ProcessEntry(200, 1, NOW - 50, "/bin/claude", None)
    foreign = process_registry.ProcessEntry(201, 1, NOW - 50, "/bin/devin", None)
    _processes(monkeypatch, {200: parent, 201: foreign})
    broker = Mock()
    service = hook_ingress.HookIngressService(decision_broker=broker, socket_path=tmp_path / "unused.sock")
    payload = json.dumps({
        "hook_event_name": "PermissionRequest", "session_id": SESSION,
        "tool_name": "Read", "tool_input": {"file_path": "/work/example.txt"},
    })
    try:
        def request(pid):
            return HookIngressRequest(
                "claude", str(tmp_path / "claude.jsonl"), payload,
                ppid=pid, ppid_start=NOW - 50, decide_ms=5000,
            )

        assert service._park_decision(request(200)) is broker.park.return_value
        assert service._park_decision(request(201)) is None
        broker.park.assert_called_once()
    finally:
        service.close(timeout_seconds=5)


def test_devin_with_only_a_managed_prompt_hook_keeps_its_compatible_stop(tmp_path, monkeypatch):
    from jrbar.hook import HookProcessingOutcome
    from jrbar.models import AgentMode
    from jrbar.providers import default_devin_config_path, detect_devin_config

    monkeypatch.setenv("HOME", str(tmp_path))
    state = tmp_path / "state"
    native_log = state / "devin.jsonl"
    config = default_devin_config_path()
    config.parent.mkdir(parents=True)
    command = f"python3 -m jrbar.hook_client --provider devin --log {native_log}"
    config.write_text(json.dumps({
        "hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": command}]}]},
    }))
    assert detect_devin_config().hook_events == ("UserPromptSubmit",)
    owner = process_registry.ProcessEntry(200, 1, NOW - 50, "/bin/devin", None)
    _processes(monkeypatch, {200: owner})
    stamp = [NOW - 2]
    monkeypatch.setattr(hook_ingress, "_replay_arguments", lambda _: {"logged_at": hook_logged_at(stamp[0])})
    monitor = LiveAgentMonitor(clock_sampler=lambda: ClockSample(NOW, NOW, BootIdentifier("boot")))
    process = AppOwnedHookIngressProcessor(
        lambda hint: monitor.reconcile_refresh_hint(hint, log_path=native_log), confine_to=state,
    )

    def request(provider, event):
        return HookIngressRequest(
            provider, str(state / f"{provider}.jsonl"),
            json.dumps({"hook_event_name": event, "session_id": SESSION}), ppid=200, ppid_start=NOW - 50,
        )

    assert process(request("devin", "UserPromptSubmit")) is HookProcessingOutcome.WRITTEN
    assert process(request("claude", "UserPromptSubmit")) is HookProcessingOutcome.IGNORED
    stamp[0] = NOW
    assert process(request("claude", "Stop")) is HookProcessingOutcome.WRITTEN
    (row,) = monitor.snapshot().statuses
    assert (row.provider, row.mode) == ("devin", AgentMode.COMPLETED)
    assert not (state / "claude.jsonl").exists()


def test_disabled_gemini_stop_hook_does_not_drop_the_compatible_stop(tmp_path, monkeypatch):
    from jrbar.providers import default_gemini_config_path

    monkeypatch.setenv("HOME", str(tmp_path))
    config = default_gemini_config_path()
    config.parent.mkdir(parents=True)
    command = f"python3 -m jrbar.hook_client --provider gemini --log {tmp_path / 'gemini.jsonl'}"

    def group(name):
        return [{"hooks": [{"name": name, "type": "command", "command": command}]}]

    config.write_text(json.dumps({
        "hooksConfig": {"disabled": ["only-stop"]},
        "hooks": {"BeforeAgent": group("prompt"), "AfterAgent": group("only-stop")},
    }))
    owner = process_registry.ProcessEntry(200, 1, NOW - 50, "/bin/gemini", None)
    _processes(monkeypatch, {200: owner})
    request = HookIngressRequest(
        "claude", str(tmp_path / "claude.jsonl"),
        json.dumps({"hook_event_name": "Stop", "session_id": SESSION}), ppid=200, ppid_start=NOW - 50,
    )
    routed, _ = hook_ingress._route_shim_hook(request, state_dir=tmp_path)
    assert routed is not None and routed.provider == "gemini"
