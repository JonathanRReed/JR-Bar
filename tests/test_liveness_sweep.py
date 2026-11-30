from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from jrbar import process_registry as pr
from jrbar.liveness_sweep import reap_dead_agents, synthetic_end_payloads
from jrbar.models import AgentMode, AgentStatus, ParentLink


def _status(provider, agent_id, session_id, mode=AgentMode.WORKING):
    return AgentStatus(
        provider=provider,
        agent_id=agent_id,
        display_name=agent_id,
        mode=mode,
        updated_at=datetime.now(timezone.utc),
        event_name="PostToolUse",
        session_id=session_id,
    )


def test_session_end_survives_an_active_delegation_and_one_delivery(tmp_path):
    from jrbar.delegation import _reconcile_delegating_parents

    now = datetime.fromtimestamp(1000, timezone.utc)
    parent = replace(_status("claude", "claude:session:main", "main", AgentMode.COMPLETED),
                     updated_at=now, event_name="SessionEnd")
    child = replace(
        _status("codex", "codex:session:child", "child"), updated_at=now,
        parent_links=(ParentLink("codex:session:child", parent.agent_id, "t3code", now.timestamp()),),
    )
    assert _reconcile_delegating_parents((parent, child), now)[0] == parent
    turn_stopped = replace(parent, event_name="Stop")
    assert _reconcile_delegating_parents((turn_stopped, child), now)[0].mode is AgentMode.WORKING

    entry = pr.ProcessEntry(301, 1, 5.0, "claude")
    old = pr.record_agent_process("claude", "main", entry, state_dir=tmp_path)
    # A restored compatibility row may still carry the obsolete active mode.
    ghost = replace(parent, mode=AgentMode.WORKING, updated_at=datetime.fromtimestamp(950, timezone.utc))

    def sweep_for_three_hours(end_reason):
        pr.write_record(replace(old, ended_at_epoch=960.0, end_reason=end_reason), state_dir=tmp_path)
        sent = []
        clock = [1000.0]
        for _ in range(12):
            # Restarts must not reset delivery information.
            sweeper = pr.ProcessSweeper(
                state_dir=tmp_path, table_loader=lambda: _launchd_table(), claude_index_loader=dict,
                clock=lambda: clock[0],
            )
            reap_dead_agents(
                [ghost], sweeper=sweeper, refresh_hint_handler=None,
                process_payload=lambda _p, _path, payload, **_k: sent.append(json.loads(payload)),
                log_path_for=lambda _p: tmp_path / "hooks.jsonl", now=clock[0],
            )
            clock[0] += 900
        return [(event["hook_event_name"], event["occurred_at_epoch"]) for event in sent]

    # The provider's own end went through the hook pipeline: never said again,
    # even by a record written before ``end_delivered`` existed.
    assert sweep_for_three_hours("hook") == []
    # An end the sweep wrote and never delivered is said once, then settled.
    assert sweep_for_three_hours("process_exited") == [("SessionEnd", 960.0)]


def _launchd_table():
    return {1: pr.ProcessEntry(1, 0, 0.0, "launchd")}


def test_synthetic_payloads_end_workers_then_session():
    record = pr.AgentProcessRecord("claude", "sess", 10, 1.0, "claude", "/w", 0.0)
    dead = pr.DeadAgentProcess(record, "process_exited")
    statuses = [
        _status("claude", "claude:session:sess", "sess"),
        _status("claude", "claude:agent:worker-1", "sess"),
        _status("codex", "codex:session:other", "other"),
    ]
    payloads = [json.loads(p) for p in synthetic_end_payloads(dead, statuses, now=5.0)]
    assert [p["hook_event_name"] for p in payloads] == ["SubagentStop", "SessionEnd"]
    assert payloads[0]["agent_id"] == "worker-1"
    assert payloads[1]["session_id"] == "sess"
    assert payloads[1]["reason"] == "jrbar_process_process_exited"
    assert all(p["jrbar_synthetic"] for p in payloads)


def test_reap_only_sweeps_live_rows_and_routes_through_hook_pipeline__and_2_more(tmp_path: Path) -> None:
    # --- scenario: reap_only_sweeps_live_rows_and_routes_through_hook_pipeline
    pr.record_agent_process("codex", "dead", pr.ProcessEntry(301, 1, 6.0, "codex"), state_dir=tmp_path)
    pr.record_agent_process("codex", "done", pr.ProcessEntry(302, 1, 6.0, "codex"), state_dir=tmp_path)
    sweeper = pr.ProcessSweeper(state_dir=tmp_path, table_loader=lambda: {1: pr.ProcessEntry(1, 0, 0.0, "launchd")}, claude_index_loader=dict)
    seen = []

    def fake_process(provider, log_path, payload, *, refresh_hint_handler):
        seen.append((provider, log_path, json.loads(payload), refresh_hint_handler))

    statuses = [
        _status("codex", "codex:session:dead", "dead"),
        _status("codex", "codex:session:done", "done", AgentMode.COMPLETED),
    ]
    handler = object()
    result = reap_dead_agents(
        statuses,
        sweeper=sweeper,
        refresh_hint_handler=handler,
        process_payload=fake_process,
        log_path_for=lambda provider: Path(f"/logs/{provider}.jsonl"),
    )
    assert [d.record.session_id for d in result.ended_sessions] == ["dead"]
    assert result.synthesized_events == 1
    provider, log_path, payload, passed_handler = seen[0]
    assert provider == "codex" and log_path == Path("/logs/codex.jsonl")
    assert payload["hook_event_name"] == "SessionEnd" and payload["session_id"] == "dead"
    assert passed_handler is handler

    # --- scenario: reap_swallows_pipeline_errors
    pr.record_agent_process("codex", "dead", pr.ProcessEntry(301, 1, 6.0, "codex"), state_dir=tmp_path)
    sweeper = pr.ProcessSweeper(state_dir=tmp_path, table_loader=lambda: {1: pr.ProcessEntry(1, 0, 0.0, "launchd")}, claude_index_loader=dict)

    def boom(*a, **k):
        raise RuntimeError("no")

    result = reap_dead_agents(
        [_status("codex", "codex:session:dead", "dead")],
        sweeper=sweeper,
        refresh_hint_handler=None,
        process_payload=boom,
        log_path_for=lambda p: Path("/x"),
    )
    assert result.synthesized_events == 0 and len(result.ended_sessions) == 1
    assert result.failed_sends == 1

    # --- scenario: reap_retries_a_send_the_first_attempt_lost
    """The whole point of the cooldown: a failed terminal write is a delay,
    not a disappearance. The session stays on the live list, and once the
    grace window passes the sweep emits the end again."""

    pr.record_agent_process("codex", "dead", pr.ProcessEntry(301, 1, 6.0, "codex"), state_dir=tmp_path)
    clock = [1000.0]
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path,
        table_loader=lambda: {1: pr.ProcessEntry(1, 0, 0.0, "launchd")},
        claude_index_loader=dict,
        clock=lambda: clock[0],
    )
    sent = []
    attempts = []

    def flaky(provider, log_path, payload, *, refresh_hint_handler):
        attempts.append(payload)
        if len(attempts) == 1:
            raise RuntimeError("disk wedged")
        sent.append(json.loads(payload))

    statuses = [replace(_status("codex", "codex:session:dead", "dead"),
                        updated_at=datetime.fromtimestamp(900, timezone.utc))]
    first = reap_dead_agents(
        statuses,
        sweeper=sweeper,
        refresh_hint_handler=None,
        process_payload=flaky,
        log_path_for=lambda p: Path("/x"),
    )
    assert first.synthesized_events == 0 and first.failed_sends == 1

    # Still claimed live; inside the grace window the first end is trusted.
    second = reap_dead_agents(
        statuses,
        sweeper=sweeper,
        refresh_hint_handler=None,
        process_payload=flaky,
        log_path_for=lambda p: Path("/x"),
    )
    assert second.ended_sessions == () and sent == []

    # Past the window, the sweep says it again -- and this time it lands.
    clock[0] += pr.REEMIT_AFTER_SECONDS + 1
    third = reap_dead_agents(
        statuses,
        sweeper=sweeper,
        refresh_hint_handler=None,
        process_payload=flaky,
        log_path_for=lambda p: Path("/x"),
    )
    assert third.synthesized_events == 1 and third.failed_sends == 0
    assert sent[0]["hook_event_name"] == "SessionEnd"



def test_reap_reports_the_sessions_it_found_alive__and_1_more(tmp_path: Path) -> None:
    # --- scenario: reap_reports_the_sessions_it_found_alive
    """The other half of the sweep. ``status_for_snapshot`` needs it: without
    it the silence timer is the only evidence there is, and a long tool run
    that goes quiet gets called dead while its process is right there."""

    alive = pr.ProcessEntry(300, 1, 5.0, "/opt/homebrew/bin/codex")
    pr.record_agent_process("codex", "alive", alive, state_dir=tmp_path)
    pr.record_agent_process("codex", "dead", pr.ProcessEntry(301, 1, 6.0, "codex"), state_dir=tmp_path)
    table = {300: alive, 1: pr.ProcessEntry(1, 0, 0.0, "launchd")}
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path, table_loader=lambda: table, claude_index_loader=dict, clock=lambda: 900.0
    )
    result = reap_dead_agents(
        [
            _status("codex", "codex:session:alive", "alive"),
            _status("codex", "codex:session:dead", "dead"),
        ],
        sweeper=sweeper,
        refresh_hint_handler=None,
        process_payload=lambda *a, **k: None,
        log_path_for=lambda p: Path("/x"),
    )
    assert result.live_sessions == frozenset({("codex", "alive")})
    assert [d.record.session_id for d in result.ended_sessions] == ["dead"]

    # --- scenario: reap_still_works_with_a_sweeper_that_only_knows_sweep
    """A double from before the live half existed vouches for nothing, which
    leaves the silence rule exactly as it was."""

    class OldSweeper:
        def sweep(self, sessions):
            return []

    result = reap_dead_agents(
        [_status("codex", "codex:session:s", "s")],
        sweeper=OldSweeper(),
        refresh_hint_handler=None,
        process_payload=lambda *a, **k: None,
        log_path_for=lambda p: Path("/x"),
    )
    assert result.live_sessions == frozenset()
    assert result.ended_sessions == ()

