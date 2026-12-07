"""A provider's own SessionEnd is never sent a second time by the liveness sweep.

The sweep says an end again only when it wrote that end itself and the
write failed. Seen on 2026-11-30 under T3 Code, which runs one agent process
per turn: a parent session whose turn had ended was still listed live while a
delegate it started was running, so the sweep re-sent the parent's own end
30 s later; and a re-sent end that landed as a new turn was starting posted
a "finished" notice for a session that was about to work again.

Every case here runs the hooks through the real pipeline into a monitor in a
temporary folder, with a fake process table and clocks. Synthetic data only.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from jrbar import process_registry as pr
from jrbar.collector import LiveAgentMonitor
from jrbar.completions import canonical_current_statuses, detect_completion_batch
from jrbar.hook import HookProcessingOutcome, process_hook_payload
from jrbar.liveness_sweep import LIVE_MODES, reap_dead_agents
from jrbar.models import AgentMode, AgentStatus, ParentLink
from jrbar.operator_state import BootIdentifier, ClockSample

T0 = 1_790_000_000.0
PARENT = "aaaaaaaa-1111-4222-8333-444444444444"
CHILD = "bbbbbbbb-1111-4222-8333-444444444444"
LAUNCHD = pr.ProcessEntry(1, 0, 0.0, "/sbin/launchd")
REGISTERED = [p for p in pr.PROVIDER_PROCESS_NAMES if p not in pr.SHARED_HOST_PROVIDERS]


def _at(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, timezone.utc)


class Desk:
    """One monitor, one state folder, one process table and one clock."""

    def __init__(self, tmp_path: Path) -> None:
        self.now = T0
        self.state = tmp_path / "state"
        self.logs = tmp_path / "logs"
        self.table: dict[int, pr.ProcessEntry] = {1: LAUNCHD}
        self.monitor = LiveAgentMonitor(
            clock_sampler=lambda: ClockSample(self.now, self.now - T0 + 100.0, BootIdentifier("synthetic"))
        )
        self.sweeper = pr.ProcessSweeper(
            state_dir=self.state,
            table_loader=lambda: dict(self.table),
            claude_index_loader=dict,
            clock=lambda: self.now,
            monotonic=lambda: self.now - T0 + 100.0,
        )
        self.resent: list[dict] = []
        self.finished: list[str] = []
        self.previous_modes: dict[str, AgentMode] = {}
        self.held_completions = set()
        # While set, every synthetic end the sweep writes fails (a wedged disk).
        self.wedged = False

    def log(self, provider: str) -> Path:
        return self.logs / f"{provider}.jsonl"

    def hook(self, provider: str, event: str, session: str, *, pid: int | None = None, **extra) -> None:
        """One hook from the agent: registered like the shim's, then persisted."""
        payload = json.dumps({"hook_event_name": event, "session_id": session, "cwd": "/work/demo", **extra})
        if pid is not None:
            self.table.setdefault(pid, pr.ProcessEntry(pid, 1, self.now - 1.0, f"/usr/local/bin/{provider}"))
            pr.note_hook_payload(
                provider, payload, state_dir=self.state, start_pid=pid,
                table_loader=lambda: dict(self.table), now=self.now,
            )
        self._persist(provider, payload)

    def _persist(self, provider: str, payload: str) -> None:
        log = self.log(provider)
        outcome = process_hook_payload(
            provider, log, payload, logged_at=_at(self.now).isoformat(),
            refresh_hint_handler=lambda hint: self.monitor.reconcile_refresh_hint(hint, log_path=log),
        )
        assert outcome is HookProcessingOutcome.WRITTEN, payload

    def sweep(self) -> None:
        """One liveness sweep and one completion check, as the daemon runs them."""

        def deliver(provider, _log, payload, **_kw):
            if self.wedged:
                raise OSError("disk wedged")
            body = json.loads(payload)
            if body.get("hook_event_name") == "SessionEnd":
                self.resent.append(body)
            self._persist(provider, payload)

        reap_dead_agents(
            tuple(self.monitor.liveness_statuses_by_key().values()),
            sweeper=self.sweeper,
            refresh_hint_handler=None,
            process_payload=deliver,
            log_path_for=self.log,
            claude_activity_loader=dict,
            now=self.now,
        )
        self.tick()

    def tick(self) -> None:
        """A refresh: the completion check the daemon runs on every change."""
        snapshot = self.monitor.snapshot()
        statuses = (*snapshot.statuses, *snapshot.stale_statuses)
        batch = detect_completion_batch(self.previous_modes, statuses, _at(self.now), held=self.held_completions)
        self.finished.extend(status.agent_id for status in batch.statuses)
        self.previous_modes = {key: row.mode for key, row in canonical_current_statuses(statuses).items()}

    def wait(self, seconds: float, *, every: float = 5.0) -> None:
        end = self.now + seconds
        while self.now < end:
            self.now = min(end, self.now + every)
            self.sweep()

    def row(self, agent_id: str) -> AgentStatus:
        return next(s for s in self.monitor.snapshot().statuses if s.agent_id == agent_id)

    def live_candidates(self) -> dict[str, AgentStatus]:
        return {
            agent_id: status
            for agent_id, status in self.monitor.liveness_statuses_by_key().items()
            if status.mode in LIVE_MODES
        }

    def t3(self, *rows: AgentStatus) -> None:
        self.monitor.replace_external_statuses("t3code", rows)
        self.tick()


def _t3_row(provider: str, session: str, mode: AgentMode, event: str, at: float, *, parent: str | None = None):
    agent_id = f"{provider}:session:{session}"
    return AgentStatus(
        provider=provider,
        agent_id=agent_id,
        display_name="Synthetic thread",
        mode=mode,
        updated_at=_at(at),
        event_name=event,
        session_id=session,
        cwd="/work/demo",
        origin="T3 Code · demo",
        t3_thread_id=f"thread-{session[:8]}",
        parent_links=(ParentLink(agent_id, parent, "t3code", at),) if parent else (),
    )


# --------------------------------------------------------------------------
# The registry: every provider, both kinds of record


@pytest.mark.parametrize("provider", REGISTERED)
def test_a_provider_end_is_delivered_and_never_said_again(tmp_path: Path, provider: str) -> None:
    table = {1: LAUNCHD, 300: pr.ProcessEntry(300, 1, 5.0, provider)}
    clock = [1000.0]
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path, table_loader=lambda: dict(table), claude_index_loader=dict, clock=lambda: clock[0],
    )
    pr.record_agent_process(provider, "s", table[300], state_dir=tmp_path, now=10.0)
    pr.note_hook_payload(provider, json.dumps({"hook_event_name": "SessionEnd", "session_id": "s"}), state_dir=tmp_path)
    ended = pr.load_record(provider, "s", state_dir=tmp_path)
    assert ended.end_reason == "hook" and ended.end_delivered and ended.ended_at_epoch is not None

    # The process exits and the session stays listed live for an hour.
    del table[300]
    said = []
    for _ in range(720):
        clock[0] += 5.0
        said.extend(sweeper.sweep([(provider, "s")]))
    assert said == []


@pytest.mark.parametrize("provider", REGISTERED)
def test_a_sweep_end_the_provider_then_confirms_is_not_said_again(tmp_path: Path, provider: str) -> None:
    """A one-shot CLI exits before its SessionEnd lands, the sweep ends it
    first and its write fails; the provider's own end then arrives."""
    table = {1: LAUNCHD, 300: pr.ProcessEntry(300, 1, 5.0, provider)}
    clock = [1000.0]
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path, table_loader=lambda: dict(table), claude_index_loader=dict, clock=lambda: clock[0],
    )
    pr.record_agent_process(provider, "s", table[300], state_dir=tmp_path, now=10.0)
    del table[300]
    first = sweeper.sweep([(provider, "s")])
    assert [d.reason for d in first] == ["process_exited"]  # written, never acknowledged

    pr.note_hook_payload(provider, json.dumps({"hook_event_name": "SessionEnd", "session_id": "s"}), state_dir=tmp_path)
    upgraded = pr.load_record(provider, "s", state_dir=tmp_path)
    assert upgraded.end_reason == "hook" and upgraded.end_delivered
    assert upgraded.ended_at_epoch == first[0].record.ended_at_epoch
    said = []
    for _ in range(120):
        clock[0] += 5.0
        said.extend(sweeper.sweep([(provider, "s")]))
    assert said == []


def test_a_provider_end_recorded_by_an_earlier_build_is_not_said_again(tmp_path: Path) -> None:
    """0.10.3 wrote ``end_reason="hook"`` without ``end_delivered``."""
    old = pr.record_agent_process("claude", "s", pr.ProcessEntry(300, 1, 5.0, "claude"), state_dir=tmp_path)
    pr.write_record(replace(old, ended_at_epoch=900.0, end_reason="hook"), state_dir=tmp_path)
    clock = [1000.0]
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path, table_loader=lambda: {1: LAUNCHD}, claude_index_loader=dict, clock=lambda: clock[0],
    )
    said = []
    for _ in range(60):
        clock[0] += 60.0
        said.extend(sweeper.sweep([("claude", "s")]))
    assert said == []


def test_each_record_of_a_session_gets_its_own_grace_window(tmp_path: Path) -> None:
    """The memory of a re-sent end belongs to that record. A session's next
    process (a T3 turn) starts with a full grace window, not the backoff
    left over from the last one."""
    table = {1: LAUNCHD, 300: pr.ProcessEntry(300, 1, 5.0, "codex")}
    clock = [1000.0]
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path, table_loader=lambda: dict(table), claude_index_loader=dict, clock=lambda: clock[0],
    )
    pr.record_agent_process("codex", "s", table[300], state_dir=tmp_path, now=10.0)
    del table[300]
    assert len(sweeper.sweep([("codex", "s")])) == 1  # its write fails
    clock[0] += pr.REEMIT_AFTER_SECONDS
    assert len(sweeper.sweep([("codex", "s")])) == 1  # said again

    # An hour later the next turn's process starts, exits, and its own end
    # fails too. One second on, it is still inside its grace window.
    clock[0] += 3600.0
    table[301] = pr.ProcessEntry(301, 1, clock[0] - 5.0, "codex")
    pr.record_agent_process("codex", "s", table[301], state_dir=tmp_path, now=clock[0] - 5.0)
    del table[301]
    assert len(sweeper.sweep([("codex", "s")])) == 1
    clock[0] += 1.0
    assert sweeper.sweep([("codex", "s")]) == []
    clock[0] += pr.REEMIT_AFTER_SECONDS
    assert [d.repeat for d in sweeper.sweep([("codex", "s")])] == [True]


# --------------------------------------------------------------------------
# Through the real hook path


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_plain_session_finishes_once_and_its_end_is_not_resent(tmp_path: Path, provider: str) -> None:
    desk = Desk(tmp_path)
    agent = f"{provider}:session:{PARENT}"
    desk.hook(provider, "SessionStart", PARENT, pid=4100, source="startup")
    desk.hook(provider, "UserPromptSubmit", PARENT, pid=4100, prompt="go")
    desk.wait(10)
    desk.now += 1
    desk.hook(provider, "Stop", PARENT, pid=4100)
    desk.wait(5)
    desk.hook(provider, "SessionEnd", PARENT, pid=4100, reason="other")
    del desk.table[4100]
    desk.wait(600)

    assert desk.resent == []
    assert desk.finished == [agent]
    assert agent not in desk.live_candidates()
    assert desk.row(agent).mode is AgentMode.COMPLETED


def test_a_t3_parent_waiting_on_its_delegate_is_not_ended_twice(tmp_path: Path) -> None:
    """The 2026-11-30 13:02-13:04 timeline: the parent's turn stops, its
    process exits with its own SessionEnd, and a delegate it started runs on
    for two and a half minutes."""
    desk = Desk(tmp_path)
    parent = f"claude:session:{PARENT}"
    desk.hook("claude", "SessionStart", PARENT, pid=4100, source="startup")
    desk.hook("claude", "UserPromptSubmit", PARENT, pid=4100, prompt="go")
    desk.wait(5)
    desk.hook("codex", "SessionStart", CHILD, pid=5100, source="startup")
    desk.hook("codex", "UserPromptSubmit", CHILD, pid=5100, prompt="work")
    desk.t3(
        _t3_row("claude", PARENT, AgentMode.WORKING, "UserPromptSubmit", desk.now),
        _t3_row("codex", CHILD, AgentMode.WORKING, "UserPromptSubmit", desk.now, parent=parent),
    )
    desk.hook("claude", "Stop", PARENT, pid=4100)
    desk.t3(
        _t3_row("claude", PARENT, AgentMode.COMPLETED, "Stop", desk.now),
        _t3_row("codex", CHILD, AgentMode.WORKING, "UserPromptSubmit", desk.now, parent=parent),
    )
    desk.wait(60)
    desk.hook("claude", "SessionEnd", PARENT, pid=4100, reason="other")
    del desk.table[4100]
    for _ in range(18):  # the delegate keeps working for 90 s
        desk.wait(5)
        desk.hook("codex", "PostToolUse", CHILD, pid=5100, tool_name="Bash")

    # Why the parent stays on the sweep's list: a fresh delegate makes its
    # parent read as working (``delegation``), and its own end projects as a
    # finished turn, so the "unless SessionEnd" guard there never applies.
    assert desk.live_candidates()[parent].mode is AgentMode.WORKING
    assert desk.resent == []
    assert desk.finished == []

    # The delegate finishes: the parent's work is done, said once.
    desk.hook("codex", "Stop", CHILD, pid=5100)
    desk.wait(120)
    assert desk.finished == [parent]
    assert desk.resent == []


@pytest.mark.parametrize("failed_end", ["provider", "sweep"])
def test_the_next_t3_turn_starting_never_reads_as_finished(tmp_path: Path, failed_end: str) -> None:
    """The 13:41 timeline. A T3 thread's turn ended minutes ago; T3 starts the
    next turn and its row reads working a moment before the new process
    sends its first hook. Neither the provider's end nor a sweep end that
    failed to land may be replayed then: either would land as the latest
    word and announce "finished" for a session about to work."""
    desk = Desk(tmp_path)
    agent = f"claude:session:{PARENT}"
    desk.hook("claude", "SessionStart", PARENT, pid=4100, source="startup")
    desk.hook("claude", "UserPromptSubmit", PARENT, pid=4100, prompt="go")
    desk.wait(10)
    desk.hook("claude", "Stop", PARENT, pid=4100)
    desk.t3(_t3_row("claude", PARENT, AgentMode.COMPLETED, "Stop", desk.now))
    if failed_end == "provider":
        desk.hook("claude", "SessionEnd", PARENT, pid=4100, reason="other")
    else:
        # No SessionEnd reaches JR-Bar, and the sweep's own end fails to land.
        record = pr.load_record("claude", PARENT, state_dir=desk.state)
        pr.write_record(replace(record, ended_at_epoch=desk.now, end_reason="process_exited"), state_dir=desk.state)
    del desk.table[4100]
    desk.wait(240)
    assert desk.finished == [agent]

    desk.t3(_t3_row("claude", PARENT, AgentMode.WORKING, "UserPromptSubmit", desk.now))
    desk.wait(10, every=2.0)
    assert desk.resent == []
    assert desk.finished == [agent]

    desk.hook("claude", "SessionStart", PARENT, pid=4200, source="resume")
    desk.hook("claude", "UserPromptSubmit", PARENT, pid=4200, prompt="next")
    desk.wait(30)
    record = pr.load_record("claude", PARENT, state_dir=desk.state)
    assert record.pid == 4200 and record.ended_at_epoch is None
    assert desk.resent == []
    assert desk.finished == [agent]


def test_a_sweep_end_that_failed_is_still_retried_through_the_real_path(tmp_path: Path) -> None:
    """The one case the re-send exists for: the agent died without a
    SessionEnd and the sweep's own end did not land."""
    desk = Desk(tmp_path)
    agent = f"codex:session:{PARENT}"
    desk.hook("codex", "SessionStart", PARENT, pid=4100, source="startup")
    desk.hook("codex", "UserPromptSubmit", PARENT, pid=4100, prompt="go")
    desk.wait(5)
    del desk.table[4100]
    lost = []

    def lose_first(provider, _log, payload, **_kw):
        if not lost:
            lost.append(payload)
            raise OSError("disk wedged")
        desk.resent.append(json.loads(payload))
        desk._persist(provider, payload)

    desk.now += 5
    desk.sweeper.refresh_before_next_sweep()
    first = reap_dead_agents(
        tuple(desk.monitor.liveness_statuses_by_key().values()), sweeper=desk.sweeper,
        refresh_hint_handler=None, process_payload=lose_first, log_path_for=desk.log,
        claude_activity_loader=dict, now=desk.now,
    )
    assert first.failed_sends == 1 and agent in desk.live_candidates()
    for _ in range(12):
        desk.now += 5
        reap_dead_agents(
            tuple(desk.monitor.liveness_statuses_by_key().values()), sweeper=desk.sweeper,
            refresh_hint_handler=None, process_payload=lose_first, log_path_for=desk.log,
            claude_activity_loader=dict, now=desk.now,
        )
    assert [body["hook_event_name"] for body in desk.resent] == ["SessionEnd"]
    assert agent not in desk.live_candidates()


# --------------------------------------------------------------------------
# A held-back repeat costs nothing (R9 S1)


def _sweep_end_that_failed(desk: Desk) -> str:
    """A Claude session whose process died with no SessionEnd, and whose
    sweep-written end failed to land. Returns its agent id."""
    desk.hook("claude", "SessionStart", PARENT, pid=4100, source="startup")
    desk.hook("claude", "UserPromptSubmit", PARENT, pid=4100, prompt="go")
    desk.wait(5)
    del desk.table[4100]
    desk.wedged = True
    desk.wait(5)
    desk.wedged = False
    assert desk.resent == []
    return f"claude:session:{PARENT}"


def test_a_failed_end_lands_on_the_first_sweep_after_t3_lets_go(tmp_path: Path) -> None:
    """R9's case. T3 lists the dead session as working, with fresh stamps,
    for ten minutes. The held-back repeat used to count each try and double
    its wait, so the end landed 330 s after T3 let go (up to 900 s)."""
    desk = Desk(tmp_path)
    agent = _sweep_end_that_failed(desk)
    for _ in range(120):
        desk.now += 5
        desk.t3(_t3_row("claude", PARENT, AgentMode.WORKING, "PreToolUse", desk.now))
        desk.sweep()
    assert desk.resent == []
    assert ("claude", PARENT) not in desk.sweeper._reemitted_at

    desk.t3()
    released = desk.now
    desk.wait(5)
    assert [body["occurred_at_epoch"] < released for body in desk.resent] == [True]
    assert desk.now - released == 5.0
    assert agent not in desk.live_candidates()
    desk.wait(600)
    assert len(desk.resent) == 1


def test_a_long_hold_then_a_lift_sends_once_per_retry_window(tmp_path: Path) -> None:
    """Hundreds of held sweeps leave no backoff behind. After the lift the end
    goes out at once, and a delivery that fails again waits its window."""
    table = {1: LAUNCHD, 300: pr.ProcessEntry(300, 1, 5.0, "codex")}
    clock = [1000.0]
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path, table_loader=lambda: dict(table), claude_index_loader=dict, clock=lambda: clock[0],
    )
    pr.record_agent_process("codex", "s", table[300], state_dir=tmp_path, now=10.0)
    del table[300]
    assert len(sweeper.sweep([("codex", "s")])) == 1  # its write fails
    ended_at = pr.load_record("codex", "s", state_dir=tmp_path).ended_at_epoch
    for _ in range(720):  # an hour of sweeps, each with something newer heard
        clock[0] += 5.0
        assert sweeper.classify([("codex", "s")], heard={("codex", "s"): clock[0]})[0] == []
    assert sweeper._reemitted_at == {}

    clock[0] += 5.0
    lifted = {("codex", "s"): ended_at - 1.0}
    assert [d.repeat for d in sweeper.classify([("codex", "s")], heard=lifted)[0]] == [True]
    # Not acknowledged (it failed again): the next try waits its full window.
    clock[0] += pr.REEMIT_AFTER_SECONDS
    assert sweeper.classify([("codex", "s")], heard=lifted)[0] == []
    clock[0] += pr.REEMIT_AFTER_SECONDS
    assert len(sweeper.classify([("codex", "s")], heard=lifted)[0]) == 1


def test_a_hold_that_never_lifts_never_replays_the_old_end(tmp_path: Path) -> None:
    """The session really started its next turn: T3 keeps it working, and
    the new process registers a new record. The old end is never sent, and
    the new turn never reads as finished."""
    desk = Desk(tmp_path)
    agent = _sweep_end_that_failed(desk)
    finished_before = list(desk.finished)
    for _ in range(60):
        desk.now += 5
        desk.t3(_t3_row("claude", PARENT, AgentMode.WORKING, "UserPromptSubmit", desk.now))
        desk.sweep()
    desk.hook("claude", "SessionStart", PARENT, pid=4200, source="resume")
    desk.hook("claude", "UserPromptSubmit", PARENT, pid=4200, prompt="next")
    for _ in range(720):
        desk.now += 5
        desk.t3(_t3_row("claude", PARENT, AgentMode.WORKING, "UserPromptSubmit", desk.now))
        desk.sweep()
    record = pr.load_record("claude", PARENT, state_dir=desk.state)
    assert record.pid == 4200 and record.ended_at_epoch is None
    assert desk.resent == []
    assert desk.finished == finished_before
    assert agent in desk.live_candidates()


def test_two_records_of_one_session_keep_their_own_holds(tmp_path: Path) -> None:
    """A hold belongs to the end it holds back. Two providers' records under
    one session id are held or sent apart; and when a session's old record
    is replaced, the new record's end is judged by its own time."""
    table = {1: LAUNCHD, 300: pr.ProcessEntry(300, 1, 5.0, "claude"), 301: pr.ProcessEntry(301, 1, 5.0, "codex")}
    clock = [1000.0]
    sweeper = pr.ProcessSweeper(
        state_dir=tmp_path, table_loader=lambda: dict(table), claude_index_loader=dict, clock=lambda: clock[0],
    )
    pr.record_agent_process("claude", "s", table[300], state_dir=tmp_path, now=10.0)
    pr.record_agent_process("codex", "s", table[301], state_dir=tmp_path, now=10.0)
    del table[300], table[301]
    assert len(sweeper.sweep([("claude", "s"), ("codex", "s")])) == 2  # both fail
    clock[0] += pr.REEMIT_AFTER_SECONDS
    heard = {("claude", "s"): clock[0], ("codex", "s"): 0.0}
    said = sweeper.classify([("claude", "s"), ("codex", "s")], heard=heard)[0]
    assert [(d.record.provider, d.repeat) for d in said] == [("codex", True)]
    assert set(sweeper._reemitted_at) == {("codex", "s")}

    # The Claude record is replaced: a new process, dead and failed in turn.
    clock[0] += 600.0
    table[302] = pr.ProcessEntry(302, 1, clock[0] - 5.0, "claude")
    pr.record_agent_process("claude", "s", table[302], state_dir=tmp_path, now=clock[0] - 5.0)
    del table[302]
    stamp_of_old_turn = clock[0] - 300.0
    assert len(sweeper.classify([("claude", "s")], heard={("claude", "s"): stamp_of_old_turn})[0]) == 1
    ended_at = pr.load_record("claude", "s", state_dir=tmp_path).ended_at_epoch
    clock[0] += pr.REEMIT_AFTER_SECONDS
    # Heard before this end: not a hold. Heard after it: held, at no cost.
    assert len(sweeper.classify([("claude", "s")], heard={("claude", "s"): stamp_of_old_turn})[0]) == 1
    clock[0] += 2 * pr.REEMIT_AFTER_SECONDS
    assert sweeper.classify([("claude", "s")], heard={("claude", "s"): ended_at + 1.0})[0] == []
    assert len(sweeper.classify([("claude", "s")], heard={("claude", "s"): ended_at - 1.0})[0]) == 1
