"""A monitor driven by random, seeded events on a clock moved by hand."""

from __future__ import annotations

import json
import random
from dataclasses import replace
from datetime import datetime, timezone

from jrbar import collector, lineage_adapters
from jrbar.ask_lifetime import ask_dismissal_key
from jrbar.collector import LiveAgentMonitor, _default_clock_sample
from jrbar.hook import process_hook_payload
from jrbar.hook_dedupe import ResidentDeduplicators
from jrbar.models import AgentMode, AgentStatus, HookEvent, ParentLink
from jrbar.operator_state import request_opened_epoch

START = _default_clock_sample()
LIMITS = (20.0, 120.0, 600.0, 900.0, 3600.0, 86_400.0)


class World:
    """A monitor driven by random, seeded events on a clock moved by hand."""

    def __init__(self, seed, monkeypatch, path=None, logs=None):
        """``path`` lets it restart from its saved state. ``logs`` is a folder: most
        hooks then arrive as the daemon's do, through a provider's hook log."""
        self.logs = logs
        self.deduplicators = ResidentDeduplicators()
        self.random = random.Random(seed)
        self.offset = 0.0
        self.acknowledged = frozenset()
        self.dismissed = frozenset()
        self.path = path
        self.open_calls = []
        self.busy = "s0"
        monkeypatch.setattr(lineage_adapters, "_HERMES_ALIASES", type(lineage_adapters._HERMES_ALIASES)())
        monkeypatch.setattr(collector.time, "time", lambda: START.wall_epoch + self.offset)
        self.monitor = self.start()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.deduplicators.close()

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
        name = pick(["SubagentStart", "SubagentStop", "PreToolUse", "PostToolUse", "PermissionRequest"]) if agent else pick([
            "SessionStart", "UserPromptSubmit", "PreToolUse", "PreToolUse", "PostToolUse", "PostToolUse",
            "PostToolUseFailure", "PreCompact", "PreCompact", "PostCompact", "Stop", "Stop",
            "Notification", "PermissionRequest", "PermissionRequest", "SessionEnd", "StopFailure"])
        job = name == "Stop" and self.random.random() < 0.6
        if name in {"UserPromptSubmit", "PreToolUse"} and provider == "claude" and not agent:
            self.busy = session
        elif job or name in {"PreCompact", "PostCompact"}:
            provider, session = "claude", self.busy  # Only a session at work can do these.
        raw = {"hook_event_name": name, "session_id": session, "cwd": f"/synthetic/p{int(session[1:]) % 3}"}
        if "Tool" in name or name == "PermissionRequest":
            call = pick(self.open_calls) if self.open_calls and name == "PostToolUse" else f"t{self.random.random()}"
            raw.update(tool_name=pick(["Read", "Bash"]), tool_use_id=call)
            if name == "PermissionRequest":
                self.open_calls = [*self.open_calls[-5:], call]
        if name == "Notification":
            raw.update(notification_type="permission_prompt", message="Claude needs your permission")
        if job:
            raw.update(background_tasks=[{"type": "shell", "status": "running"}])
        if agent:
            raw.update(agent_id=f"{session}-{agent}", agent_type="Explore")
        if provider in {"hermes", "grok", "openclaw"} and self.random.random() < 0.4:
            raw.update(parent_session_id=f"s{self.random.randrange(24)}", child_session_id=session,
                       child_subagent_id=f"sub-{session}")
        if self.logs is not None and self.random.random() < 0.7:
            self.send(provider, raw)
            return
        self.monitor.ingest_record(HookEvent(
            provider, self.stamp(self.now - pick([0, 0, 0, 2, 400])), name, raw, session_id=session,
            agent_id=raw.get("agent_id"), cwd=raw["cwd"], tool_name=raw.get("tool_name")))

    def send(self, provider, raw):
        """Through the hook log. A late one brings its admission, and some are only
        written: the next hook of that provider reads both lines."""
        log, late = self.logs / f"{provider}.jsonl", self.random.random() < 0.3
        age = self.random.choice([0.5, 30, 400, 1799, 1801]) if late else 0
        unread = self.random.random() < 0.2
        process_hook_payload(
            provider, log, json.dumps({**raw, "agent_origin": "Synthetic"}),
            logged_at=self.stamp(self.now - age).isoformat(), deduplicator_for=self.deduplicators, _recent_replay=late,
            appended_handler=lambda hint, appended: None if unread else self.monitor.reconcile_appended_line(
                hint, appended, log_path=log))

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
