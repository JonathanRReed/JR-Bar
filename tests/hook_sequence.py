"""Send synthetic hook events through the live monitor with a manual clock."""

import json
from datetime import datetime, timezone
from pathlib import Path

from jrbar.collector import LiveAgentMonitor
from jrbar.hook import process_hook_payload
from jrbar.hook_dedupe import ResidentDeduplicators
from jrbar.operator_state import BootIdentifier, ClockSample

START = datetime(2026, 12, 6, 23, 50, tzinfo=timezone.utc).timestamp()


class HookSequence:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.deduplicators = None
        self.wall = START
        self.monotonic = 1000.0
        self.boot = BootIdentifier("boot:test")
        self.monitor = LiveAgentMonitor(clock_sampler=self.clock)

    def __enter__(self):
        self.deduplicators = ResidentDeduplicators()
        return self

    def __exit__(self, *_):
        self.deduplicators.close()

    def clock(self):
        return ClockSample(self.wall, self.monotonic, self.boot)

    @property
    def now(self):
        return datetime.fromtimestamp(self.wall, tz=timezone.utc)

    def tick(self, seconds):
        self.wall += seconds
        self.monotonic += seconds

    def send(self, provider, payload, *, stamp=None):
        log = self.root / f"{provider}.jsonl"
        return process_hook_payload(
            provider,
            log,
            json.dumps(payload),
            logged_at=stamp or self.now.isoformat(),
            deduplicator_for=self.deduplicators,
            appended_handler=lambda hint, appended: self.monitor.reconcile_appended_line(
                hint, appended, log_path=log
            ),
        )

    def event(self, provider, name, *, session="s1", **fields):
        self.tick(5)
        if provider == "grok":
            payload = {"hookEventName": name, "sessionId": session, "workspaceRoot": "/work/demo"}
        else:
            payload = {"hook_event_name": name, "session_id": session, "cwd": "/work/demo"}
        return self.send(provider, {**payload, **fields})
