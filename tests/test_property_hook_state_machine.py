"""Generated hook sequences, run through the same ingest as live hooks."""

from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from tempfile import TemporaryDirectory

import pytest

from jrbar.attention import project_attention, regate_actionable_attention
from jrbar.completions import (
    canonical_current_statuses,
    detect_attention_transitions,
    detect_completion_batch,
)
from jrbar.hook import HookProcessingOutcome
from jrbar.models import AgentMode
from jrbar.operator_state import MAX_CANONICAL_WORKS, RequestPhase, TransitionKind
from jrbar.provider_facts import NextActor
from jrbar.settings import AgentMonitorSettings
from tests.hook_sequence import START, HookSequence
from tests.property_shrink import shrink

PROVIDERS = ("claude", "codex", "grok", "gemini", "opencode", "cursor", "devin")
SEEDS = (1, 2, 12, 19, 29, 42, 67, 86, 119, 137, 169, 179, 194, 211, 239, 271, 290, 307, 331, 359, 381, 403, 431, 463, 499)
OPS = {
    "new": 4, "prompt": 8, "pretool": 8, "posttool": 8, "toolfail": 2,
    "ask": 4, "notify_ask": 2, "stop": 6, "stopfail": 2, "end": 2,
    "compact": 2, "resume": 2, "sub_start": 3, "sub_tool": 4, "sub_stop": 3,
    "sub_ask": 1, "dup": 3, "reorder": 2, "drop": 2, "unknown": 1,
    "after_end": 1, "sleep": 1, "midnight": 1, "walljump": 1, "interrupt": 2, "denied": 1,
}
CURSOR_EVENTS = {
    "SessionStart": "sessionStart", "UserPromptSubmit": "beforeSubmitPrompt",
    "PreToolUse": "preToolUse", "PostToolUse": "postToolUse",
    "PostToolUseFailure": "postToolUseFailure", "PreCompact": "preCompact",
    "Stop": "stop", "SessionEnd": "sessionEnd",
}
ASK_PHASES = {RequestPhase.LIVE_UNACKNOWLEDGED, RequestPhase.LIVE_ACKNOWLEDGED}


@dataclass(frozen=True)
class Frame:
    provider: str
    payload: dict
    stamp: str
    duplicate: bool = False

    @property
    def identity(self):
        return self.provider, self.stamp, json.dumps(self.payload, sort_keys=True)


@dataclass(frozen=True)
class Step:
    wall: float
    monotonic: float
    frames: tuple[Frame, ...]


def hook_frame(provider, session, event, occurrence, **fields):
    stamp = datetime.fromtimestamp(occurrence, timezone.utc).isoformat()
    if provider == "grok":
        payload = {"hookEventName": event, "sessionId": session, "workspaceRoot": "/work/demo"}
    else:
        name = CURSOR_EVENTS.get(event, event) if provider == "cursor" else event
        payload = {"hook_event_name": name, "session_id": session, "cwd": "/work/demo"}
    return Frame(provider, {**payload, **fields}, stamp)


def generate(seed, count):
    randomizer = random.Random(seed)
    wall, monotonic = START, 1000.0
    sessions = []
    ended = set()
    workers = {}
    sent = []
    for _ in range(count):
        op, = randomizer.choices(tuple(OPS), weights=tuple(OPS.values()))
        delay = randomizer.choice((0.001, 0.05, 0.5, 2, 7, 31))
        wall += delay
        monotonic += delay
        frames = []

        if op == "new" or not sessions:
            provider = randomizer.choice(PROVIDERS)
            session = f"s{len(sessions)}"
            sessions.append((provider, session))
            op = "new"
        else:
            active = [key for key in sessions if key not in ended]
            provider, session = randomizer.choice(active or sessions)

        def emit(event, **fields):
            frames.append(hook_frame(provider, session, event, wall, **fields))

        if op == "new":
            emit("SessionStart", source="startup")
        elif op == "prompt":
            emit("UserPromptSubmit", prompt="Continue the example")
        elif op in {"pretool", "posttool", "toolfail"}:
            event = {"pretool": "PreToolUse", "posttool": "PostToolUse", "toolfail": "PostToolUseFailure"}[op]
            emit(event, tool_name="Read", tool_input={"path": f"example-{randomizer.randrange(3)}.txt"})
        elif op == "ask":
            fields = {"request_id": f"request:{randomizer.randrange(20)}"}
            if provider in {"gemini", "grok"}:
                kind = "ToolPermission" if provider == "gemini" else "permission_prompt"
                emit("Notification", notification_type=kind, **fields)
            else:
                emit("PermissionRequest", **fields)
        elif op == "notify_ask":
            emit("Notification", notification_type=randomizer.choice(("permission_prompt", "input_required")))
        elif op == "stop":
            emit("Stop")
        elif op == "stopfail":
            emit("StopFailure", error=randomizer.choice(("server_error", "rate_limit", "cancelled", None)))
        elif op == "interrupt":
            emit("StopCancelled" if provider == "grok" else "Interrupt")
        elif op == "denied":
            emit("PermissionDenied", request_id=f"request:{randomizer.randrange(20)}")
        elif op == "end":
            ended.add((provider, session))
            emit("SessionEnd")
        elif op == "compact":
            if provider == "devin":
                emit("PostCompaction")
            else:
                emit("PreCompact")
                if provider == "claude":
                    emit("SessionStart", source="compact")
                if provider != "cursor":
                    emit("PostCompact")
        elif op == "resume":
            ended.discard((provider, session))
            emit("SessionStart", source="resume")
        elif op == "sub_start":
            worker = f"worker-{randomizer.randrange(10**6)}"
            workers.setdefault((provider, session), []).append(worker)
            emit("SubagentStart", agent_id=worker)
        elif op in {"sub_tool", "sub_stop", "sub_ask"}:
            children = workers.get((provider, session), [])
            if children:
                worker = randomizer.choice(children)
                event = {"sub_tool": "PreToolUse", "sub_stop": "SubagentStop", "sub_ask": "PermissionRequest"}[op]
                emit(event, agent_id=worker, request_id=f"request:{worker}")
                if op == "sub_stop":
                    children.remove(worker)
        elif op == "dup" and sent:
            frames.append(replace(randomizer.choice(sent[-5:]), duplicate=True))
        elif op == "reorder":
            newer = hook_frame(provider, session, "PostToolUse", wall + 0.3, tool_name="Read")
            emit("PreToolUse", tool_name="Read")
            frames.insert(0, newer)
            wall += 0.3
            monotonic += 0.3
        elif op == "unknown":
            # A missing identity takes the same ingest path as an unknown hook.
            session = randomizer.choice((None, f"ghost-{randomizer.randrange(100)}"))
            emit(randomizer.choice(("PostToolUse", "Stop", "PermissionRequest")))
        elif op == "after_end" and ended:
            provider, session = randomizer.choice([key for key in sessions if key in ended])
            emit(randomizer.choice(("PostToolUse", "Stop", "Notification")), notification_type="idle_prompt")
        elif op == "sleep":
            delay = randomizer.choice((3600.0, 7200.0, 36000.0))
            wall += delay
            monotonic += delay
        elif op == "midnight":
            wall = (int(wall // 86400) + 1) * 86400 - 0.5
        elif op == "walljump":
            wall += randomizer.choice((-30.0, -3600.0, 120.0))
        sent.extend(frame for frame in frames if not frame.duplicate)
        yield Step(wall, monotonic, tuple(frames))


def replay(run, steps):
    seen_frames = set()
    seen_events = set()
    last_modes = {}
    held = set()
    announced = set()
    completed_since_work = set()
    settings = AgentMonitorSettings()
    for step in steps:
        run.wall, run.monotonic = step.wall, step.monotonic
        for frame in step.frames:
            before = run.monitor.operator_state.generation
            outcome = run.send(frame.provider, frame.payload, stamp=frame.stamp)
            if frame.duplicate and frame.identity in seen_frames:
                assert outcome is HookProcessingOutcome.DUPLICATE, "identical hook replay accepted"
                assert run.monitor.operator_state.generation == before, "identical hook replay changed the state"
            if outcome is HookProcessingOutcome.WRITTEN:
                seen_frames.add(frame.identity)

        snapshot = run.monitor.snapshot()
        rows = (*snapshot.statuses, *snapshot.stale_statuses)
        assert len(rows) == len({row.agent_id for row in rows}), "duplicate session rows"
        assert all(row.age_seconds(run.now) >= 0 for row in rows), "negative row age"
        state = snapshot.operator_state
        assert len(state.works) <= MAX_CANONICAL_WORKS, "unbounded work retention"
        live = {
            request.key for request in state.requests
            if request.phase in ASK_PHASES and request.next_actor is NextActor.USER
        }
        waiting = {row.work_key for row in rows if row.mode is AgentMode.WAITING_FOR_INPUT}
        assert {key.work_key for key in live} <= waiting, "open request missing from waiting rows"
        attention = regate_actionable_attention(project_attention(snapshot, settings), frozenset(live))
        assert all(
            row.request_key is None or row.request_key in live for row in attention.actionable_attention
        ), "closed request appeared in needs you"

        for event in snapshot.operator_events:
            assert event.key not in seen_events, "operator event emitted twice"
            seen_events.add(event.key)
            if event.kind is TransitionKind.BECAME_ACTIVE:
                completed_since_work.discard(event.subject_key)
        completion = detect_completion_batch(last_modes, rows, run.now, held=held)
        for row in completion.statuses:
            assert not row.is_subagent, "worker announced its own completion"
            assert row.work_key not in completed_since_work, "completion repeated without new work"
            completed_since_work.add(row.work_key)
            key = (row.agent_id, row.updated_at)
            assert key not in announced, "completion timestamp announced twice"
            announced.add(key)
        for status in detect_attention_transitions(last_modes, rows, run.now):
            assert not status.is_subagent, "worker announced its own attention transition"
            if status.mode is AgentMode.BLOCKED_ERROR:
                assert status.event_name not in {"PermissionDenied", "Interrupt", "StopCancelled"}, "cancel announced as failure"
        last_modes = {key: row.mode for key, row in canonical_current_statuses(rows).items()}


def check_seed(root, seed, count):
    steps = tuple(generate(seed, count))

    def run_trace(trace):
        with TemporaryDirectory(dir=root) as directory:
            with HookSequence(directory) as run:
                replay(run, trace)

    try:
        run_trace(steps)
    except Exception as error:
        failure_type = type(error)
        failure_message = str(error).split("\n", 1)[0]

        def reproduces(trace):
            try:
                run_trace(trace)
            except Exception as candidate:
                return type(candidate) is failure_type and str(candidate).split("\n", 1)[0] == failure_message
            return False
        reduced = shrink(steps, reproduces)
        pytest.fail(f"seed {seed}: {error}\n{json.dumps([asdict(step) for step in reduced], indent=2)}")


def test_generated_hooks_smoke(tmp_path):
    check_seed(tmp_path, 12, 30)


@pytest.mark.full_suite
@pytest.mark.parametrize("seed", SEEDS)
def test_generated_hook_sequences(tmp_path, seed):
    check_seed(tmp_path, seed, 150)
