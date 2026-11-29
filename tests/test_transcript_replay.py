import json
from collections import deque
from types import SimpleNamespace

import pytest

from jrbar import _status_bar_production as production
from jrbar.core_server import CoreServer, _Client
from jrbar.transcript_runtime import TranscriptFallbackBatch


@pytest.fixture
def replay_rig(monkeypatch):
    controller = production.JRStatusBarController()
    queued = deque()
    ingested = []
    refreshes = []
    clock = [0.0]
    edge = []
    controller.transcript_monitor = object()
    controller.transcript_watermark = 0
    controller.transcript_fallback_signature = "prior scan"
    controller._runtime_started = True

    def ingest(record):
        clock[0] += 0.002
        ingested.append(record.value)
        if record.value == "ask":
            edge.append("ask")

    controller.monitor = SimpleNamespace(ingest_record=ingest, current_statuses_by_key=lambda: {})
    monkeypatch.setattr(production.time, "thread_time", lambda: clock[0])
    monkeypatch.setattr(controller, "_event_refresh_edge", lambda: tuple(edge))
    monkeypatch.setattr(controller, "schedule_event_refresh", lambda *, urgent: refreshes.append(urgent))
    monkeypatch.setattr(
        controller, "performSelector_withObject_afterDelay_",
        lambda selector, payload, delay: queued.append(
            lambda: getattr(controller, selector.replace(":", "_"))(payload)
        ),
    )
    return controller, queued, ingested, refreshes, clock


def batch(controller, generation, signature, *values):
    records = tuple(SimpleNamespace(logged_at=1, value=value) for value in values)
    return TranscriptFallbackBatch(generation, id(controller.transcript_monitor), signature, records)


def test_cold_batch_yields_to_first_state_and_publishes_an_ask(replay_rig):
    controller, queued, ingested, refreshes, clock = replay_rig
    values = ("start", "ask", *range(1498))
    controller.applyTranscriptFallbackBatch_(batch(controller, 1, "cold", *values))

    # The next callback can answer a client and process a hook while the
    # transcript still has work to do. The injected clock charges 2 ms per row.
    assert clock[0] <= 0.008
    assert len(ingested) == 3
    assert refreshes == [True]
    assert controller.transcript_fallback_signature == "prior scan"
    frames = []
    server = CoreServer(
        dispatch=lambda *_: {},
        initial_documents=lambda: [{"t": "state", "sessions": list(ingested)}],
    )
    server._greet(_Client(SimpleNamespace(sendall=frames.append), 1))
    first_state = next(json.loads(frame) for frame in frames if frame.startswith(b'{"t":"state",'))
    first_state_at = clock[0]
    ingested.append("live hook")
    while queued:
        queued.popleft()()

    assert first_state["sessions"] == ["start", "ask", 0]
    assert first_state_at == pytest.approx(0.006)
    assert ingested == [*values[:3], "live hook", *values[3:]]
    assert controller.transcript_watermark == 1
    assert controller.transcript_fallback_signature == "cold"


def test_newer_batch_waits_and_provider_switch_discards_old_continuation(replay_rig):
    controller, queued, ingested, _, _ = replay_rig
    controller.applyTranscriptFallbackBatch_(batch(controller, 1, "first", *range(12)))
    newer = batch(controller, 2, "newer", "same timestamp")
    controller.applyTranscriptFallbackBatch_(newer)
    assert controller.transcript_fallback_signature == "prior scan"
    while queued:
        queued.popleft()()
    assert ingested == list(range(12))
    assert controller.transcript_fallback_signature == "newer"

    # A reload resets its own watermark. A queued old continuation must
    # neither ingest into the replacement nor publish the old signature.
    controller.transcript_watermark = 0
    controller.applyTranscriptFallbackBatch_(batch(controller, 3, "old provider", *range(12)))
    before_switch = list(ingested)
    controller.transcript_monitor = object()
    controller.transcript_watermark = 0
    controller.applyTranscriptFallbackBatch_(batch(controller, 1, "replacement", "replacement"))
    while queued:
        queued.popleft()()
    assert ingested == [*before_switch, "replacement"]
    assert controller.transcript_fallback_signature == "replacement"
