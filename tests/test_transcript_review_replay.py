"""Synthetic replay at the controller, History and alert routing boundaries."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from test_transcript_scan_consistency import Replay, append, header, identity, line, record, sources_for, stamp, touch

from jrbar import collector, daemon_controller
from jrbar.activity_ledger import ActivityLedger
from jrbar.core_projection import history_rows
from jrbar.models import AgentMode

PROVIDERS = ("claude", "codex", "pi", "gemini")


class ObservedReplay(Replay):
    def __init__(self, root, provider, monkeypatch):
        sources, (self.path, _) = sources_for(root, provider)
        super().__init__(root, sources, cap=8 * 1024**2)
        self.wall = 20
        self.applied = []
        self.alerts = []
        self.views = {}
        self.controller.activity_ledger = ActivityLedger()
        self.controller.activity_ledger_path = None
        self.controller._activity_ledger_loaded = True
        self.controller._activity_ledger_revision = 0
        self.controller._session_active_since = {}
        self.controller.last_agent_modes = {}
        self.controller.settings = SimpleNamespace(
            ntfy_enabled=True, completion_notification_enabled=True,
            completion_sweep_enabled=False, colors=None,
        )
        self.controller.webhook_event_enabled = lambda name: name == "ask_opened"
        self.controller.post_webhook = lambda payload: self.alerts.append(payload)
        self.controller.post_phone_alert = lambda kind, provider: self.alerts.append((kind, provider))
        self.controller.post_completion_notification = lambda status: self.alerts.append(
            ("completion", status.provider, status.session_id, status.updated_at.isoformat()))
        ingest = self.live.ingest_record

        def apply(event):
            self.applied.append((event.session_id, event.event_name, event.logged_at.isoformat(), event.message))
            return ingest(event)

        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat(stamp(self.wall)).astimezone(tz or timezone.utc)

        self.live.ingest_record = apply
        monkeypatch.setattr(daemon_controller, "datetime", FrozenDateTime)
        monkeypatch.setattr(daemon_controller, "log_status_bar", lambda *_: None)
        monkeypatch.setattr(collector, "time", SimpleNamespace(monotonic=lambda: self.wall))

    def flush(self, label, offset):
        touch(self.scanner.sources[0].path, offset)
        self.wall = offset + 1
        self.applied.clear()
        batch = self.scan()
        assert batch.accepted, batch.reason
        snapshot = self.live.snapshot()
        statuses = tuple(row for row in (*snapshot.statuses, *snapshot.stale_statuses)
                         if row.session_id == identity(1))
        self.controller.track_completions(statuses, operator_events=snapshot.operator_events)

        def row(status):
            return (status.session_id, status.mode.value, status.updated_at.isoformat(), status.event_name)

        self.views[label] = {
            "asks": [row(status) for status in statuses if status.mode is AgentMode.WAITING_FOR_INPUT],
            "completions": [row(status) for status in statuses if status.mode is AgentMode.COMPLETED],
            "history": history_rows(self.controller.activity_ledger),
            "alerts": self.alerts.copy(),
        }
        return tuple(name for session, name, *_ in self.applied if session == identity(1))

def untimed(raw):
    value = json.loads(raw)
    del value["timestamp"]
    return line(value)


def tool_result(provider):
    if provider == "claude":
        return line({"type": "user", "cwd": "/synthetic", "sourceToolAssistantUUID": "call-1",
                     "message": {"content": [{"type": "tool_result", "tool_use_id": "call-1", "content": "ok"}]}})
    if provider == "codex":
        return line({"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": "call-1", "output": "ok"}})
    if provider == "pi":
        return line({"type": "message", "message": {"role": "toolResult", "toolName": "Read",
                     "toolCallId": "call-1", "content": "ok"}})
    return line({"$patch": {"id": "message-1", "toolCalls": [{"id": "call-1", "result": [{"text": "ok"}]}]}})


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("kind", ("empty-assistant", "tool-result"))
def test_identical_rows_and_earlier_copy_removed(tmp_path, monkeypatch, provider, kind):
    replay = ObservedReplay(tmp_path, provider, monkeypatch)
    path = replay.path
    prelude = header(provider, 1) + record(provider, 10)
    path.write_bytes(prelude)
    touch(path, 10)
    replay.flush("prompt", 10)
    empty = untimed(record(provider, 20, ending=True, text=""))
    duplicate = empty if kind == "empty-assistant" else tool_result(provider)
    expected = "Stop" if kind == "empty-assistant" else "PostToolUse"
    if kind == "tool-result" and provider == "gemini":
        expected = None  # JR-Bar ignores Gemini's standalone result patch.

    append(path, duplicate, 20)
    first = replay.flush("first", 20)
    next_turn = record(provider, 25, text="Continue with the next turn.")
    append(path, next_turn, 25)
    replay.flush("next prompt", 25)
    append(path, duplicate, 30)
    second = replay.flush("second", 30)
    path.write_bytes(prelude + next_turn + duplicate)
    touch(path, 31)
    removed = replay.flush("earlier copy removed", 31)
    if hasattr(replay.scanner, "iter_transcript_replay_records"):
        assert first == second == ((expected,) if expected else ())
        assert not removed
        if kind == "empty-assistant":
            assert len([row for row in replay.views["earlier copy removed"]["history"]
                        if row["kind"] == "completed"]) == 2


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("kind", ("empty-assistant", "tool-result"))
def test_new_identical_row_written_as_old_copy_is_removed(tmp_path, monkeypatch, provider, kind):
    replay = ObservedReplay(tmp_path, provider, monkeypatch)
    path = replay.path
    prelude = header(provider, 1) + record(provider, 10)
    path.write_bytes(prelude)
    touch(path, 10)
    replay.flush("prompt", 10)
    duplicate = (untimed(record(provider, 20, ending=True, text="")) if kind == "empty-assistant"
                 else tool_result(provider))
    append(path, duplicate, 20)
    replay.flush("first", 20)
    next_turn = record(provider, 30, text="Continue with the next turn.")
    question = record(provider, 40, ending=True, text="Which option should I use?")
    append(path, next_turn + question, 40)
    replay.flush("ask", 40)
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT
    # The distinct ignored row ensures this is a shorter rewrite even if the
    # provider's prompt and question sizes change.
    pad = line({"padding": "x" * 128})
    prior = path.read_bytes()
    path.write_bytes(prelude + duplicate + pad + next_turn + question)
    touch(path, 41)
    replay.flush("padding", 41)
    path.write_bytes(prelude + next_turn + question + duplicate)
    assert path.stat().st_size < len(prior) + len(pad)
    touch(path, 43)
    applied = replay.flush("rewrite delivers second copy", 43)
    if kind == "tool-result" and provider == "gemini":
        assert not applied  # Gemini result patches produce no fallback event.
        return
    expected = "Stop" if kind == "empty-assistant" else "PostToolUse"
    if hasattr(replay.scanner, "iter_transcript_replay_records"):
        assert expected in applied


@pytest.mark.parametrize("provider", PROVIDERS)
def test_rewrite_matches_identical_replies_within_their_turn(tmp_path, monkeypatch, provider):
    replay = ObservedReplay(tmp_path, provider, monkeypatch)
    path = replay.path
    prelude = header(provider, 1) + record(provider, 10)
    empty = untimed(record(provider, 20, ending=True, text=""))
    if provider == "gemini":
        message = json.loads(empty)
        del message["id"]
        empty = line({"$push": {"messages": message}})
    ignored = line({"ignore": "context"})
    next_turn = record(provider, 30) + record(provider, 40, ending=True, text="Which option should I use?")
    path.write_bytes(prelude + empty + ignored * 4)
    touch(path, 20)
    replay.flush("first reply", 20)
    append(path, next_turn, 40)
    replay.flush("ask", 40)
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT
    alerts_before_reply = len(replay.alerts)

    path.write_bytes(prelude + next_turn + empty + ignored * 3)
    touch(path, 43)
    assert replay.flush("rewritten reply", 43) == ("Stop",)
    assert replay.mode(1) is AgentMode.COMPLETED
    completions = [alert for alert in replay.alerts[alerts_before_reply:]
                   if isinstance(alert, tuple) and alert[0] == "completion"]
    assert len(completions) == 1


@pytest.mark.parametrize("provider", PROVIDERS)
def test_edit_parity(tmp_path, monkeypatch, provider):
    replay = ObservedReplay(tmp_path, provider, monkeypatch)
    path = replay.path
    prelude = header(provider, 1)
    first = record(provider, 10)
    path.write_bytes(prelude + first)
    touch(path, 10)
    replay.flush("prompt", 10)

    question = record(provider, 20, ending=True, text="Which option should I use?")
    append(path, question, 20)
    replay.flush("ask", 20)
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT

    # Same inode and a shorter file, with a new prompt after the cut.
    previous = path.stat()
    payload = prelude + record(provider, 30, text="First option.")
    assert len(payload) < previous.st_size
    path.write_bytes(payload)
    assert path.stat().st_ino == previous.st_ino
    touch(path, 30)
    replay.flush("truncation", 30)
    assert replay.mode(1) is AgentMode.WORKING

    replacement = path.with_suffix(".new")
    payload += record(provider, 40, ending=True)
    replacement.write_bytes(payload)
    replacement.replace(path)
    assert path.stat().st_ino != previous.st_ino
    touch(path, 40)
    replay.flush("same-path replacement", 40)
    assert replay.mode(1) is AgentMode.COMPLETED

    # Keep the archived inode discoverable beside a new active file.
    archived = path.with_name(f"archive-{path.name}")
    inode = path.stat().st_ino
    path.rename(archived)
    path.write_bytes(prelude + record(provider, 50) + record(
        provider, 51, ending=True, text="Can you approve this next step?"))
    assert archived.stat().st_ino == inode != path.stat().st_ino
    touch(path, 51)
    replay.flush("active-file rotation", 51)
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT

    append(path, record(provider, 60, text="Approved."), 60)
    replay.flush("answer", 60)
    append(path, record(provider, 70, ending=True), 70)
    replay.flush("completion", 70)
    assert replay.mode(1) is AgentMode.COMPLETED
    replay.flush("quiet", 71)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_append_delivers_an_identical_stop_after_earlier_copy_leaves_tail(tmp_path, monkeypatch, provider):
    replay = ObservedReplay(tmp_path, provider, monkeypatch)
    path = replay.path
    prelude = header(provider, 1)
    if prelude:
        value = json.loads(prelude)
        value.pop("timestamp", None)
        value.pop("startTime", None)
        prelude = line(value)
    path.write_bytes(prelude + record(provider, 10))
    touch(path, 10)
    replay.flush("prompt", 10)
    duplicate = untimed(record(provider, 20, ending=True, text=""))
    append(path, duplicate, 20)
    replay.flush("first stop", 20)
    append(path, record(provider, 30) + record(provider, 40, ending=True,
           text="Which option should I use?"), 40)
    replay.flush("ask", 40)
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT

    alerts_before_stop = len(replay.alerts)
    append(path, line({"ignore": "context"}) * 501 + duplicate, 43)
    events = replay.flush("new stop after earlier copy left the window", 43)
    assert "Stop" in events
    assert replay.mode(1) is AgentMode.COMPLETED
    completions = [alert for alert in replay.alerts[alerts_before_stop:]
                   if isinstance(alert, tuple) and alert[0] == "completion"]
    assert len(completions) == 1


def identified(provider, raw):
    row = json.loads(raw)
    if provider == "claude":
        row["uuid"] = "provider-reply-id"
    elif provider == "codex":
        row["payload"]["id"] = "provider-reply-id"
    else:
        row["id"] = "provider-reply-id"
    return row


@pytest.mark.parametrize("provider", PROVIDERS)
def test_compaction_keeps_provider_row_identity_after_reserializing(tmp_path, monkeypatch, provider):
    replay = ObservedReplay(tmp_path, provider, monkeypatch)
    path = replay.path
    stop = identified(provider, untimed(record(provider, 20, ending=True, text="Which option should I use?")))
    before = header(provider, 1) + record(provider, 10)
    path.write_bytes(before + line(stop))
    touch(path, 20)
    replay.flush("original ask", 20)
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT

    answer = record(provider, 30, text="Use the first option.")
    append(path, answer, 30)
    replay.flush("answer", 30)
    reformatted = json.dumps(stop, sort_keys=True).encode() + b"\n"
    if provider == "gemini":
        reformatted = line({"$set": {"messages": [stop, json.loads(answer)]}})
        answer = b""
    path.write_bytes(before + reformatted + answer)
    touch(path, 40)

    assert not replay.flush("compacted", 40)
    assert replay.mode(1) is AgentMode.WORKING


@pytest.mark.parametrize("provider", PROVIDERS)
def test_rewrite_delivers_a_question_under_the_same_row_id(tmp_path, monkeypatch, provider):
    replay = ObservedReplay(tmp_path, provider, monkeypatch)
    path = replay.path
    before = header(provider, 1) + record(provider, 10)
    stop = identified(provider, record(provider, 20, ending=True))
    path.write_bytes(before + line(stop) + line({"padding": "x" * 256}))
    touch(path, 20)
    replay.flush("completion", 20)
    assert replay.mode(1) is AgentMode.COMPLETED
    previous = path.stat()

    question = identified(provider, record(provider, 40, ending=True, text="Which option should I use?"))
    path.write_bytes(before + line(question))
    assert path.stat().st_ino == previous.st_ino
    assert path.stat().st_size < previous.st_size
    touch(path, 40)
    assert replay.flush("rewritten question", 40) == ("Stop",)
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT

    path.write_bytes(before + json.dumps(question, sort_keys=True).encode() + b"\n")
    touch(path, 42)
    assert not replay.flush("reserialized question", 42)
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT
