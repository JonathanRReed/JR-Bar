"""The roster recomputes only what an event touched, and says what a full rebuild says."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from jrbar import collector, lineage_adapters
from jrbar.ask_lifetime import ask_dismissal_key
from jrbar.collector import LiveAgentMonitor, _default_clock_sample
from jrbar.family_roster import roster_differences
from jrbar.models import AgentMode, AgentStatus, HookEvent, ParentLink
from jrbar.operator_state import request_opened_epoch

START = _default_clock_sample()
LIMITS = (20.0, 120.0, 600.0, 900.0, 3600.0, 86_400.0)


class World:
    """A monitor driven by random, seeded events on a clock moved by hand."""

    def __init__(self, seed, monkeypatch, path=None):
        self.random = random.Random(seed)
        self.offset = 0.0
        self.acknowledged = frozenset()
        self.dismissed = frozenset()
        self.path = path
        self.open_calls = []
        monkeypatch.setattr(lineage_adapters, "_HERMES_ALIASES", type(lineage_adapters._HERMES_ALIASES)())
        monkeypatch.setattr(collector.time, "time", lambda: START.wall_epoch + self.offset)
        self.monitor = self.start()

    def start(self):
        monitor = LiveAgentMonitor(
            clock_sampler=self.clock, latest_state_path=self.path, sources=(),
            acknowledged_requests_supplier=lambda: self.acknowledged)
        monitor.dismissed_asks_supplier = lambda: self.dismissed
        return monitor

    def clock(self):
        return replace(START, wall_epoch=START.wall_epoch + self.offset,
                       monotonic_seconds=START.monotonic_seconds + max(0.0, self.offset))

    @property
    def now(self):
        return START.wall_epoch + self.offset

    def stamp(self, epoch):
        return datetime.fromtimestamp(epoch, timezone.utc)

    def hook(self):
        pick = self.random.choice
        provider = pick(["claude"] * 5 + ["codex", "codex", "grok", "hermes", "openclaw", "devin", "cursor"])
        session = f"s{self.random.randrange(24)}"
        agent = pick([None, None, None, "w1", "w2"]) if provider in {"claude", "codex", "devin"} else None
        name = pick(["SubagentStart", "SubagentStop", "PreToolUse", "PostToolUse"]) if agent else pick([
            "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUse", "Stop", "Stop",
            "Notification", "PermissionRequest", "PermissionRequest", "SessionEnd", "StopFailure"])
        raw = {"hook_event_name": name, "session_id": session, "cwd": f"/synthetic/p{int(session[1:]) % 3}"}
        if "Tool" in name or name == "PermissionRequest":
            call = pick(self.open_calls) if self.open_calls and name == "PostToolUse" else f"t{self.random.random()}"
            raw.update(tool_name=pick(["Read", "Bash"]), tool_use_id=call)
            if name == "PermissionRequest":
                self.open_calls = [*self.open_calls[-5:], call]
        if name == "Notification":
            raw.update(notification_type="permission_prompt", message="Claude needs your permission")
        if agent:
            raw.update(agent_id=f"{session}-{agent}", agent_type="Explore")
        if provider in {"hermes", "grok", "openclaw"} and self.random.random() < 0.4:
            raw.update(parent_session_id=f"s{self.random.randrange(24)}", child_session_id=session,
                       child_subagent_id=f"sub-{session}")
        self.monitor.ingest_record(HookEvent(
            provider, self.stamp(self.now - pick([0, 0, 0, 2, 400])), name, raw, session_id=session,
            agent_id=raw.get("agent_id"), cwd=raw["cwd"], tool_name=raw.get("tool_name")))

    def threads(self):
        pick = self.random.choice
        rows = []
        for index in range(self.random.randrange(9)):
            provider = pick(["claude", "codex", "devin", "grok"])
            child = f"{provider}:{pick(['agent', 'session'])}:{pick(['t3-', 's'])}{index}"
            parent = pick([None, f"claude:session:s{self.random.randrange(24)}", f"claude:agent:t3-{index + 1}"])
            seen = self.now - pick([-9, -3, 1, 50, 599, 3599, 86_390])
            links = [ParentLink(child, name, "t3code", seen) for name in
                     (parent, pick([None, None, f"claude:session:s{self.random.randrange(24)}"])) if name]
            if self.random.random() < 0.2:
                # Evidence about another row, carried by this one.
                links.append(ParentLink(f"codex:session:t3-{self.random.randrange(9)}",
                                        f"claude:session:s{self.random.randrange(24)}", "t3code", seen))
            rows.append(AgentStatus(
                provider=provider, agent_id=child, display_name="", mode=pick(list(AgentMode)),
                session_id=pick([None, f"s{index}"]), started_at=pick([None, seen]),
                updated_at=self.stamp(self.now - pick([-30, -8, -2, 0, 5, 118, 597, 3598, 9000])),
                event_name=pick(["T3", "Notification", "PostToolUse"]), stale=pick([False, False, True]),
                cwd=pick([None, "/synthetic/p1"]), session_title=pick([None, None, "Synthetic task"]),
                t3_thread_id=pick([None, f"th{index}"]),
                parent_links=tuple(links)))
        self.monitor.replace_external_statuses(pick(["t3code", "lineage"]), {row.agent_id: row for row in rows}.values())

    def asks(self):
        requests = self.monitor.operator_state.requests
        some = [request for request in requests if self.random.random() < 0.5]
        kind = self.random.randrange(3)
        if kind == 0:
            self.acknowledged = frozenset(request.key for request in some)
        elif kind == 1:
            # What ``follow_t3_asks`` does: no event, only the ask changes.
            self.monitor._save_permission_presentation(tuple(
                replace(request, quieted=not request.quieted) if request in some else request for request in requests))
        else:
            self.dismissed = frozenset(ask_dismissal_key(
                collector._canonical_agent_id(work), request_opened_epoch(request))
                for request in some if (work := self.monitor.operator_state.works_by_key.get(request.key.work_key)))

    def alias(self):
        """A Hermes or OpenClaw id learns its session after its rows arrived."""
        name = f"s{self.random.randrange(24)}"
        lineage_adapters.remember_hermes_aliases([(name, f"s{self.random.randrange(24)}")])

    def restart(self):
        if self.path is not None:
            self.monitor.write_latest_state()
            self.monitor = self.start()
            self.monitor.load_latest_state()

    def step(self):
        roll = self.random.random()
        if roll < 0.90:
            self.offset += self.random.choice([0, 0.01, 0.1, 0.5, 2, 7, 20])
        elif roll < 0.96:
            # Land on, just before and just after a time limit.
            self.offset += self.random.choice(LIMITS) + self.random.choice([-0.0005, 0, 0.0005, 0.5])
        elif roll < 0.98:
            self.offset += self.random.choice([5 * 3600, 23 * 3600])
        else:
            self.offset -= self.random.choice([3, 90, 4000])
        act = self.random.random()
        if act < 0.70:
            self.hook()
        elif act < 0.78:
            self.threads()
        elif act < 0.84:
            self.monitor.note_live_sessions([("claude", f"s{self.random.randrange(24)}") for _ in range(6)])
        elif act < 0.92:
            self.asks()
        elif act < 0.93:
            self.restart()
        elif act < 0.95:
            self.alias()


def assert_same(world, step):
    """Both ways from the same inputs, for the panel's rows and the liveness sweep's."""
    monitor = world.monitor
    now = collector._canonical_datetime(world.now)
    with monitor.lock:
        monitor._expire_restored_asks_locked(now)
        monitor._reapply_acknowledgements_locked()
        state = monitor.operator_state
        inputs = (state, dict(monitor._status_overlays_by_work_key), monitor._supplemental_statuses_locked(state), now)
    for retain in (False, True):
        options = {"health": monitor.restore_health, "retain_liveness_candidates": retain}
        quick = monitor._roster_snapshot(*inputs, **options)
        supplemental = inputs[2]
        projection = collector._CanonicalProjection()
        works, supplemental = projection.select(state, inputs[1], supplemental, now, 3600.0)
        whole = collector._snapshot_from_operator_state(
            state, events=(), sources=(), collected_at=now, restore_health=monitor.restore_health,
            supplemental_statuses=supplemental, stale_after_seconds=monitor.stale_after_seconds,
            tool_running_timeout_seconds=monitor.tool_running_timeout_seconds,
            completed_visible_seconds=monitor.completed_visible_seconds,
            idle_visible_seconds=monitor.idle_visible_seconds,
            post_tool_working_visible_seconds=monitor.post_tool_working_visible_seconds,
            canonical_projected_uses_age_windows=False, session_is_live=monitor.session_is_live,
            dismissed_asks=world.dismissed, retain_liveness_candidates=retain,
            project_works=lambda requests, works=works: projection.project(works, inputs[1], requests))
        for name in ("statuses", "stale_statuses", "aggregate"):
            assert getattr(quick, name) == getattr(whole, name), (step, retain, name)
        for name in ("statuses", "stale_statuses"):
            assert not roster_differences(getattr(whole, name), getattr(quick, name)), (step, retain, name)
    return len(whole.statuses) + len(whole.stale_statuses)


@pytest.mark.parametrize("restarts", [False, True])
@pytest.mark.parametrize("seed", [0, 1, 2, *(pytest.param(seed, marks=pytest.mark.full_suite) for seed in range(3, 10))])
def test_the_roster_matches_a_full_rebuild_after_every_event(tmp_path, monkeypatch, seed, restarts):
    world = World(seed, monkeypatch, tmp_path / "latest.json" if restarts else None)
    rows = 0
    for step in range(250):
        world.step()
        rows += assert_same(world, step)
    assert rows > 1000


def test_a_worker_known_only_by_a_link_keeps_its_parent_working_until_its_limit(monkeypatch):
    """The link is what makes them one family, and 600 seconds is what ends it."""
    world = World(0, monkeypatch)
    parent, child = "claude:session:main", "codex:session:helper"
    world.monitor.ingest_record(HookEvent("claude", world.stamp(world.now), "Stop",
                                          {"hook_event_name": "Stop", "session_id": "main"}, session_id="main"))
    assert_same(world, "alone")
    row = AgentStatus(
        provider="codex", agent_id=child, display_name="", mode=AgentMode.TOOL_RUNNING, session_id="helper",
        updated_at=world.stamp(world.now), event_name="T3", parent_links=(ParentLink(child, parent, "t3code", world.now),))
    world.monitor.replace_external_statuses("t3code", [row])

    def parent_mode():
        # Its process is seen, so the shorter silence rule does not end it first.
        world.monitor.note_live_sessions([("claude", "main")])
        assert_same(world, world.offset)
        snapshot = world.monitor.snapshot(check=False)
        return next((status.mode for status in (*snapshot.statuses, *snapshot.stale_statuses)
                     if status.agent_id == parent), None)

    assert parent_mode() is AgentMode.WORKING
    world.offset = 599.9
    assert parent_mode() is AgentMode.WORKING
    world.offset = 600.1
    assert parent_mode() is not AgentMode.WORKING
    assert world.monitor.roster_check_counts()["differed"] == 0


def two_sessions(monkeypatch):
    world = World(0, monkeypatch)
    for name in ("one", "two"):
        world.monitor.ingest_record(HookEvent(
            "claude", world.stamp(world.now), "UserPromptSubmit",
            {"hook_event_name": "UserPromptSubmit", "session_id": name, "cwd": f"/synthetic/{name}"},
            session_id=name, cwd=f"/synthetic/{name}"))
    world.monitor.snapshot()
    # A full rebuild starts the families over; this pass fills them again,
    # past the limits an event reaches at once.
    world.offset = 1.0
    world.monitor.snapshot(check=False)
    return world


def test_a_hook_recomputes_its_own_session_and_leaves_the_other_row_alone(monkeypatch):
    world = two_sessions(monkeypatch)
    before = {row.session_id: row for row in world.monitor.snapshot(check=False).statuses}
    roster = world.monitor._family_roster(False)
    counted = roster.recomputed
    world.offset = 2.0
    world.monitor.ingest_record(HookEvent(
        "claude", world.stamp(world.now), "PreToolUse",
        {"hook_event_name": "PreToolUse", "session_id": "one", "tool_name": "Read", "tool_use_id": "t1"},
        session_id="one", tool_name="Read"))
    after = {row.session_id: row for row in world.monitor.snapshot(check=False).statuses}
    assert roster.recomputed - counted == 1
    assert after["one"].mode is AgentMode.TOOL_RUNNING
    assert after["two"] is before["two"]


def test_a_missed_change_is_corrected_and_counted_without_its_content(monkeypatch):
    world = two_sessions(monkeypatch)
    family = world.monitor._family_roster(False)._families()[0]
    world.monitor.liveness_statuses_by_key()
    sweep = world.monitor._family_roster(True)
    assert sweep._families()
    family.rows = tuple(replace(row, message="synthetic wrong text") for row in family.rows)
    assert any(row.message for row in world.monitor.snapshot(check=False).statuses)
    assert world.monitor.roster_unchecked
    world.offset = collector.ROSTER_CHECK_SECONDS + 1
    assert not any(row.message for row in world.monitor.snapshot().statuses)
    assert not world.monitor.roster_unchecked
    assert not sweep._families()  # The process sweep's rows start over too.
    assert world.monitor.roster_check_counts() == {"checks": 2, "differed": 1, "fields": {"message": 1}}
    assert not any(row.message for row in world.monitor.snapshot(check=False).statuses)


def test_rows_t3_no_longer_reports_are_not_recomputed(monkeypatch):
    """T3 Code closed: its rows stay for their links, and stay the same objects."""
    world = two_sessions(monkeypatch)
    row = AgentStatus(
        provider="claude", agent_id="claude:session:one", display_name="", mode=AgentMode.WORKING, session_id="one",
        updated_at=world.stamp(world.now), event_name="T3", t3_thread_id="th-1")
    world.monitor.replace_external_statuses("t3code", [row])
    world.monitor.replace_external_statuses("t3code", ())
    world.offset = 2.0
    world.monitor.snapshot(check=False)
    roster = world.monitor._family_roster(False)
    counted, revision = roster.recomputed, world.monitor.revision
    for _ in range(3):
        world.monitor.replace_external_statuses("t3code", ())
        world.monitor.snapshot(check=False)
    assert (roster.recomputed, world.monitor.revision) == (counted, revision)
