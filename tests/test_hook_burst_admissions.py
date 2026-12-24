"""Several late events read back together: every one of them counts."""

from __future__ import annotations

import json

import pytest

from jrbar.hook_ingress import AppOwnedHookIngressProcessor, DeferredRefreshHints
from jrbar.hook_ingress_protocol import HookIngressRequest
from jrbar.hook_pending import PendingHookDrainer
from jrbar.operator_state import RequestPhase
from tests.hook_sequence import HookSequence


class Burst(HookSequence):
    """The daemon's live ingress and its spool drain over one log."""

    def __init__(self, root, provider, monkeypatch):
        super().__init__(root)
        self.provider = provider
        self.log = self.root / f"{provider}.jsonl"
        monkeypatch.setattr("time.time", lambda: self.wall)

    def __enter__(self):
        super().__enter__()
        self.live = AppOwnedHookIngressProcessor(
            self.reread, appended_handler=self.appended, deduplicator_for=self.deduplicators, confine_to=self.root,
        )
        self.hints = DeferredRefreshHints(self.reread)
        self.spool = AppOwnedHookIngressProcessor(
            self.hints.note, deduplicator_for=self.deduplicators, confine_to=self.root,
        )
        self.drainer = PendingHookDrainer(self.spool, state_dir=self.root, after_drain=self.hints.flush)
        return self

    def reread(self, hint):
        self.monitor.reconcile_refresh_hint(hint, log_path=self.log)

    def appended(self, hint, line):
        self.monitor.reconcile_appended_line(hint, line, log_path=self.log)

    def payload(self, session, name, **fields):
        return json.dumps({"session_id": session, "cwd": "/work/demo", "hook_event_name": name, **fields})

    def fire(self, session, name, **fields):
        self.tick(1)
        return self.live(HookIngressRequest(
            self.provider, str(self.log), self.payload(session, name, **fields), received_at_epoch=self.wall,
        ))

    def queue(self, session, name, **fields):
        self.tick(1)
        row = {"provider": self.provider, "queued_at_ms": int(self.wall * 1000),
               "payload": self.payload(session, name, **fields)}
        with (self.root / f"{self.provider}.pending.jsonl").open("a") as spool:
            spool.write(json.dumps(row) + "\n")

    def lifecycles(self):
        return {work.key.work_id.value: work.lifecycle.value for work in self.monitor.operator_state.works}

    def open_asks(self):
        return sorted(request.key.work_key.work_id.value for request in self.monitor.operator_state.requests
                      if request.phase is not RequestPhase.RESOLVED)


@pytest.fixture(params=["claude", "codex"])
def burst(request, tmp_path, monkeypatch):
    with Burst(tmp_path, request.param, monkeypatch) as run:
        for session in "abcd":
            run.fire(session, "UserPromptSubmit", prompt="go")
        yield run


ASK = {"tool_name": "Bash", "tool_input": {"command": "ls"}}


def test_every_finish_in_one_pass_counts(burst):
    for session in "abc":
        burst.queue(session, "Stop", last_assistant_message="Done.")
    burst.fire("d", "PreToolUse", tool_use_id="t1", **ASK)
    assert burst.drainer.drain_now() == 3
    assert burst.lifecycles() == {"a": "completed", "b": "completed", "c": "completed", "d": "active"}


@pytest.mark.parametrize("after", [
    (("b", "PostToolUse"),),
    (("a", "PostToolUse"),),
    (("a", "PreToolUse"), ("b", "Stop"), ("a", "PostToolUse"), ("c", "UserPromptSubmit")),
])
def test_an_ask_survives_what_was_queued_behind_it(burst, after):
    burst.queue("a", "PermissionRequest", **ASK)
    for index, (session, event) in enumerate(after):
        burst.queue(session, event, tool_name="Read", tool_input={}, tool_use_id=f"other{index}")
    burst.fire("d", "PreToolUse", tool_use_id="t1", **ASK)
    burst.drainer.drain_now()
    assert burst.open_asks() == ["a"]


def test_every_ask_in_one_pass_opens_once_and_a_repeat_adds_none(burst):
    for _ in range(2):
        for session in "abc":
            burst.queue(session, "PermissionRequest", tool_use_id=f"call-{session}", **ASK)
    burst.fire("d", "PreToolUse", tool_use_id="t1", **ASK)
    burst.drainer.drain_now()
    assert burst.open_asks() == ["a", "b", "c"]
    opened = [(request.key, request.opened_at_epoch) for request in burst.monitor.operator_state.requests]
    for session in "abc":
        burst.queue(session, "PermissionRequest", tool_use_id=f"call-{session}", **ASK)
    burst.drainer.drain_now()
    assert burst.open_asks() == ["a", "b", "c"]
    assert [(request.key, request.opened_at_epoch) for request in burst.monitor.operator_state.requests] == opened


def test_a_live_event_during_the_pass_does_not_eat_the_ask(burst):
    """The live event reads the queued line first, before the pass ends."""
    burst.queue("a", "PermissionRequest", **ASK)
    burst.queue("b", "Stop", last_assistant_message="Done.")
    burst.fire("d", "PreToolUse", tool_use_id="t1", **ASK)
    drain, submitted = burst.spool, []

    def submit(request):
        outcome = drain(request)
        submitted.append(request)
        if len(submitted) == 1:
            burst.fire("d", "PostToolUse", tool_use_id="t1", **ASK)
        return outcome

    PendingHookDrainer(submit, state_dir=burst.root, after_drain=burst.hints.flush).drain_now()
    assert len(submitted) == 2
    assert burst.open_asks() == ["a"]
    assert burst.lifecycles()["b"] == "completed"


def test_a_queued_ask_from_an_ended_turn_stays_closed(burst):
    burst.queue("a", "PermissionRequest", **ASK)
    burst.queue("a", "Stop", last_assistant_message="Done.")
    burst.queue("a", "UserPromptSubmit", prompt="next")
    burst.fire("d", "PreToolUse", tool_use_id="t1", **ASK)
    burst.drainer.drain_now()
    assert burst.open_asks() == []
    assert burst.lifecycles()["a"] == "active"


def test_an_old_line_nobody_admitted_is_still_ignored(burst):
    """Reading a log again must not bring back what a later event settled."""
    burst.queue("a", "Stop", last_assistant_message="Done.")
    burst.fire("d", "PreToolUse", tool_use_id="t1", **ASK)
    burst.drainer.drain_now()
    burst.fire("a", "UserPromptSubmit", prompt="next")
    burst.monitor._reconcile_log_cursors.clear()
    burst.fire("d", "PostToolUse", tool_use_id="t1", **ASK)
    assert burst.lifecycles()["a"] == "active"
