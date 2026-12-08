"""Reproduce turn completion bugs using synthetic hooks and a manual clock."""

import json
from datetime import timedelta

import pytest

from jrbar import daemon_controller, hook_ingress, hook_pending
from jrbar.activity_ledger import ActivityKind
from jrbar.activity_ledger_store import load_activity_ledger
from jrbar.completion_inbox import CompletionInbox
from jrbar.hook import HookProcessingOutcome, process_live_hook_batch
from jrbar.operator_state import BootIdentifier, TransitionKind
from tests.hook_sequence import START, HookSequence
from tests.test_completion_order import send
from tests.test_completion_receipts import controller_for, history, refresh, restart_monitor


@pytest.fixture
def run(tmp_path):
    with HookSequence(tmp_path) as sequence:
        sequence.monitor = restart_monitor(sequence)
        yield sequence


def restart(run, provider, monkeypatch):
    run.tick(5)
    run.monitor = restart_monitor(run)
    log = run.root / f"{provider}.jsonl"
    hints = hook_ingress.DeferredRefreshHints(
        lambda hint: run.monitor.reconcile_refresh_hint(hint, log_path=log)
    )
    submit = hook_ingress.AppOwnedHookIngressProcessor(
        hints.note, deduplicator_for=run.deduplicators, confine_to=run.root,
    )
    with monkeypatch.context() as patch:
        patch.setattr("time.time", lambda: run.wall)
        hook_pending.drain_pending_hooks(submit, state_dir=run.root, log_path_for=lambda _: str(log))
        hints.flush()
        patch.setattr(daemon_controller, "detect_log_path", lambda _: log)
        daemon_controller.replay_recent_debug_logs(run.monitor, providers=(provider,))
    return controller_for(run)


def done_times(run, controller):
    refresh(run, controller)
    refresh(run, controller)
    return [
        round(call.args[0].updated_at.timestamp() - START, 3)
        for call in controller.post_completion_notification.call_args_list
    ]


@pytest.mark.parametrize("interruption", ["none", "before_apply", "receipt_write", "changed_boot"])
def test_synced_turns_reach_history_after_restart(run, monkeypatch, interruption):
    run.event("claude", "UserPromptSubmit", prompt="First turn", turn_id="t1")
    run.monitor.write_latest_state()
    log = run.root / "claude.jsonl"
    rows = (
        ("Stop", {"turn_id": "t1"}),
        ("UserPromptSubmit", {"prompt": "Second turn", "turn_id": "t2"}),
        ("Stop", {"turn_id": "t2"}),
        ("UserPromptSubmit", {"prompt": "Third turn", "turn_id": "t3"}),
    )
    if interruption == "changed_boot":
        rows = rows[:2] + rows[3:]
    times = tuple(run.wall + index for index in range(1, len(rows) + 1))
    payloads = tuple(json.dumps(dict(hook_event_name=name, session_id="s1", **fields))
                     for name, fields in rows)
    run.tick(5)

    def publish(hint, line):
        run.monitor.reconcile_appended_line(hint, line, log_path=log)

    def interrupt(_position):
        raise KeyboardInterrupt

    def batch(**kwargs):
        return process_live_hook_batch(
            "claude", log, payloads, admitted_times=times, publish=publish,
            deduplicator_for=run.deduplicators, **kwargs,
        )

    def fail_receipt(*_):
        raise OSError("fixture receipt write failed")

    with monkeypatch.context() as patch:
        if interruption in {"before_apply", "changed_boot"}:
            with pytest.raises(KeyboardInterrupt):
                batch(before_apply=interrupt)
        else:
            if interruption == "receipt_write":
                patch.setattr("jrbar.completion_inbox.CompletionInbox._save", fail_receipt)
            assert batch() == (HookProcessingOutcome.WRITTEN,) * len(rows)
            run.monitor.write_latest_state()
    assert [json.loads(line)["occurred_at_epoch"] for line in log.read_text().splitlines()[-len(rows):]] == list(times)

    expected_history = [(ActivityKind.COMPLETED, times[0])]
    if interruption == "changed_boot":
        run.boot = BootIdentifier("boot:next")
        run.monotonic = 1.0
    else:
        expected_history.append((ActivityKind.COMPLETED, times[2]))
    monkeypatch.setattr(daemon_controller, "detect_log_path", lambda _: log)
    for attempt in range(2):
        run.tick(5)
        run.monitor = restart_monitor(run)
        expected_replay = len(rows) if attempt == 0 and interruption != "none" else 0
        assert daemon_controller.replay_recent_debug_logs(run.monitor, providers=("claude",)) == expected_replay
        if attempt == 0 and interruption == "changed_boot":
            assert run.monitor.operator_state.timing_uncertain_sources
            (receipt,) = restart_monitor(run)._completion_inbox.ready(run.wall)
            assert receipt.kind is TransitionKind.COMPLETED and receipt.history_only
        recovered = controller_for(run)
        snapshot = refresh(run, recovered)
        assert sorted(history(recovered)) == expected_history
        if attempt == 1:
            assert snapshot.operator_events == ()
        if interruption == "changed_boot":
            recovered.post_completion_notification.assert_not_called()
            recovered.post_webhook.assert_not_called()
            if attempt == 0:
                for session in ("s2", "s3"):
                    run.event("claude", "UserPromptSubmit", session=session, prompt="Later turn")
                refresh(run, recovered)
                assert sorted(history(recovered)) == expected_history
        run.monitor.write_latest_state()


def test_startup_replay_compacts_old_rows_when_the_saved_hook_is_missing(run, monkeypatch):
    for _ in range(32):
        run.event("claude", "UserPromptSubmit", prompt="Earlier turn")
    run.event("claude", "UserPromptSubmit", prompt="Saved turn")
    run.monitor.write_latest_state()
    log = run.root / "claude.jsonl"
    old_rows = log.read_text().splitlines()[:-1]
    log.write_text("\n".join(old_rows) + "\n")

    times = (run.wall + 1, run.wall + 2)
    rows = (
        json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "prompt": "Unapplied turn"}),
        json.dumps({"hook_event_name": "Stop", "session_id": "s1"}),
    )
    with monkeypatch.context() as patch:
        patch.setattr("time.time", lambda: times[-1])
        assert process_live_hook_batch(
            "claude", log, rows, admitted_times=times, publish=lambda *_: None, deduplicator_for=run.deduplicators,
        ) == (HookProcessingOutcome.WRITTEN,) * len(rows)

    monkeypatch.setattr(daemon_controller, "detect_log_path", lambda _: log)
    run.tick(5)
    run.monitor = restart_monitor(run)
    assert daemon_controller.replay_recent_debug_logs(run.monitor, providers=("claude",)) == 3
    recovered = controller_for(run)
    refresh(run, recovered)
    assert history(recovered) == [(ActivityKind.COMPLETED, times[-1])]


def test_startup_replay_flushes_960_rows_together(tmp_path, monkeypatch):
    with HookSequence(tmp_path) as run:
        run.event("claude", "UserPromptSubmit", prompt="Example")
        run.event("claude", "Stop")
        log = run.root / "claude.jsonl"
        prompt, stop = map(json.loads, log.read_text().splitlines())
        with log.open("w") as stream:
            for turn in range(480):
                for index, row in enumerate((prompt, stop)):
                    stream.write(json.dumps(dict(
                        row, event_token=f"fixture-{turn}-{index}", occurred_at_epoch=START + turn * 2 + index,
                        provider_work_id=f"fixture-{turn % 12}", safe_label=f"Claude fixture-{turn % 12}",
                    )) + "\n")
        run.tick(960)
        run.monitor = restart_monitor(run)
        assert not run.monitor.latest_state_path.exists()
        monkeypatch.setattr(daemon_controller, "detect_log_path", lambda _: log)
        saves = []
        original = CompletionInbox._save

        def count_save(inbox, pending, consumed):
            saves.append(len(pending))
            original(inbox, pending, consumed)

        monkeypatch.setattr(CompletionInbox, "_save", count_save)
        assert daemon_controller.replay_recent_debug_logs(run.monitor, providers=("claude",)) == 960
        assert saves == [480]
        assert len(restart_monitor(run)._completion_inbox.ready(run.wall)) == 480


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("at_restart", ["stopped", "active", "newer_prompt"])
def test_restart_preserves_queued_turn_merge(run, provider, monkeypatch, at_restart):
    before = controller_for(run)
    run.event(provider, "UserPromptSubmit", prompt="Example", turn_id="t0")
    refresh(run, before)
    run.event(provider, "SubagentStart", agent_id="child")
    refresh(run, before)
    run.event(provider, "Stop")
    run.event(provider, "UserPromptSubmit", prompt="Example", turn_id="t1")
    run.event(provider, "SubagentStop", agent_id="child")
    if at_restart != "active":
        run.event(provider, "Stop")
    if at_restart == "newer_prompt":
        # A newer prompt leaves the second receipt as the only record of
        # the prompt that arrived while the first Stop was held.
        run.event(provider, "UserPromptSubmit", prompt="Example", turn_id="t2")
    run.monitor.write_latest_state()

    after = restart(run, provider, monkeypatch)
    if at_restart != "active":
        assert done_times(run, after) == [30.0]
        assert history(after) == [(ActivityKind.COMPLETED, START + 30)]
    else:
        assert done_times(run, after) == []
        assert history(after) == []
        run.event(provider, "Stop")
        assert done_times(run, after) == [35.0]
        assert history(after) == [(ActivityKind.COMPLETED, START + 35)]


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_backlogged_next_turn_worker_cannot_hide_first_done(run, provider, monkeypatch):
    run.event(provider, "UserPromptSubmit", prompt="Example", turn_id="t0")
    refresh(run, controller_for(run))
    run.monitor.write_latest_state()
    for name, fields in (
        ("Stop", {}),
        ("UserPromptSubmit", {"prompt": "Example", "turn_id": "t1"}),
        ("SubagentStart", {"agent_id": "child"}),
    ):
        run.tick(5)
        payload = dict(hook_event_name=name, session_id="s1", cwd="/work/demo", **fields)
        assert hook_pending.spool_pending_hook(
            provider, json.dumps(payload), state_dir=run.root, now=lambda: run.wall,
        )

    after = restart(run, provider, monkeypatch)
    assert done_times(run, after) == [10.0]
    assert history(after) == [(ActivityKind.COMPLETED, START + 10)]
    run.event(provider, "SubagentStop", agent_id="child")
    run.event(provider, "Stop")
    assert done_times(run, after) == [10.0, 35.0]
    second = load_activity_ledger(after.activity_ledger_path).ledger.entries[0]
    assert second.duration_seconds == 20.0


@pytest.mark.parametrize("provider", ["claude", "codex", "cursor"])
@pytest.mark.parametrize("new_prompt", [False, True])
def test_stop_keeps_its_turn_after_delayed_delivery(run, provider, new_prompt):
    controller = controller_for(run)
    run.tick(5)
    send(run, provider, "UserPromptSubmit")
    refresh(run, controller)
    run.tick(5)
    if new_prompt:
        send(run, provider, "UserPromptSubmit", epoch=run.wall - 0.01)
    send(run, provider, "SessionEnd")
    refresh(run, controller)
    ended_at = run.now
    run.tick(1.25)
    stop = {"hook_event_name": "Stop", "session_id": "s1", "cwd": "/work/demo"}
    if provider == "cursor":
        stop.update(hook_event_name="stop", conversation_id="s1", status="completed")
    run.send(provider, stop, stamp=(ended_at - timedelta(seconds=0.02)).isoformat())
    assert done_times(run, controller) == ([] if new_prompt else [9.98])
    assert history(controller) == ([] if new_prompt else [(ActivityKind.COMPLETED, START + 9.98)])


@pytest.mark.parametrize("provider", ["claude", "codex", "cursor"])
@pytest.mark.parametrize("clock_case", ["skew", "rollback", "coalesced"])
def test_delayed_stop_after_clock_step_cannot_complete_new_prompt(run, provider, clock_case):
    controller = controller_for(run)
    run.tick(5)
    send(run, provider, "UserPromptSubmit")
    refresh(run, controller)

    # The newer prompt is stamped 9.97 and teardown 10.00. Skew puts the old
    # Stop on either side of teardown.
    if clock_case == "rollback":
        run.tick(4.98)
        old_stop = run.wall
        run.tick(0.04)
        run.wall -= 0.05
    else:
        run.tick(4.97)
        old_stop = START + (10.02 if clock_case == "coalesced" else 9.98)
    send(run, provider, "UserPromptSubmit")
    refresh(run, controller)
    run.tick(0.03)
    send(run, provider, "SessionEnd")
    if clock_case != "coalesced":
        refresh(run, controller)

    run.tick(1.25)
    send(run, provider, "Stop", epoch=old_stop)
    assert (done_times(run, controller), history(controller)) == ([], [])


@pytest.mark.parametrize("provider", ["claude", "codex", "cursor"])
@pytest.mark.parametrize("restore", [False, True])
def test_delayed_stop_uses_prompt_sequence_across_unsequenced_activity(run, provider, restore):
    controller = controller_for(run)
    run.tick(5)
    send(run, provider, "UserPromptSubmit", sequence=1)
    refresh(run, controller)
    run.tick(4.97)
    send(run, provider, "UserPromptSubmit", sequence=3)
    run.tick(0.005)
    send(run, provider, "PreToolUse")
    if restore:
        run.monitor.write_latest_state()
        run.monitor = restart_monitor(run)
        controller = controller_for(run)
    run.tick(0.025)
    send(run, provider, "SessionEnd", sequence=5)
    refresh(run, controller)

    run.tick(1.25)
    send(run, provider, "Stop", epoch=START + 9.98, sequence=2)
    assert (done_times(run, controller), history(controller)) == ([], [])
    send(run, provider, "Stop", epoch=START + 9.99, sequence=4)
    assert (done_times(run, controller), history(controller)) == (
        [9.99], [(ActivityKind.COMPLETED, START + 9.99)],
    )


@pytest.mark.parametrize("parent", ["missing", None])
def test_cursor_worker_beyond_startup_log_tail_stays_quiet(run, monkeypatch, parent):
    def send(name, conversation_id, *, delay=5, **fields):
        run.tick(delay)
        run.send("cursor", dict(
            hook_event_name=name, conversation_id=conversation_id, cwd="/work/shared", **fields,
        ))

    send("beforeSubmitPrompt", "root", prompt="Example")
    refresh(run, controller_for(run))
    lineage = {"parent_conversation_id": parent} if parent is not None else {}
    send("subagentStart", "missing", subagent_id="leaf", **lineage)
    if parent is None:
        send("stop", "leaf", status="completed")
    else:
        send("subagentStop", "missing", subagent_id="leaf", status="completed", **lineage)
    inbox = run.monitor._completion_inbox
    assert inbox.ready(run.wall) == ()
    (worker_stop,) = [
        event for event in run.monitor.snapshot().operator_events
        if event.kind is TransitionKind.COMPLETED
    ]
    inbox.remember((worker_stop,))
    for index in range(231):
        send("preToolUse", f"busy-{index}", delay=0.08, tool_name="Read", tool_call_id=f"call-{index}")
    assert len((run.root / "cursor.jsonl").read_text().splitlines()) == 234
    run.monitor.write_latest_state()
    if parent is not None:
        # Old snapshots saved neither the Cursor worker marker nor its parent.
        latest = run.monitor.latest_state_path
        saved = json.loads(latest.read_text())
        (worker,) = [work for work in saved["works"] if work.get("cursor_worker")]
        del worker["cursor_worker"]
        worker["parent_key"] = None
        latest.write_text(json.dumps(saved))

    after = restart(run, "cursor", monkeypatch)
    assert done_times(run, after) == []
    assert history(after) == []
    assert run.monitor._completion_inbox.ready(run.wall) == ()
    send("stop", "root", status="completed")
    assert done_times(run, after) == [round(run.wall - START, 3)]
    assert history(after) == [(ActivityKind.COMPLETED, pytest.approx(run.wall, rel=0, abs=1e-6))]
