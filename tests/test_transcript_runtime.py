import threading
import weakref
from dataclasses import dataclass
from datetime import datetime, timezone

import pytest

from jrbar.transcript_runtime import (
    MAX_TRANSCRIPT_BATCH_RECORDS,
    TRANSCRIPT_REASON_INVALID_MONITOR,
    TranscriptFallbackService,
)


@dataclass(frozen=True)
class _Record:
    logged_at: datetime
    value: int


class _Monitor:
    def __init__(self, signature, records, release=None) -> None:
        self.signature = signature
        self.records = records
        self.release = release
        self.thread_names = []

    def input_signature(self):
        self.thread_names.append(threading.current_thread().name)
        if self.release is not None:
            self.release.wait(1.0)
        return self.signature

    def iter_records(self):
        self.thread_names.append(threading.current_thread().name)
        return iter(self.records)


def _record(value: int) -> _Record:
    return _Record(datetime.fromtimestamp(value, timezone.utc), value)


def test_callback_that_closes_service_retires_other_callbacks() -> None:
    class DeferredService(TranscriptFallbackService):
        def _start_locked(self, request):
            self._in_flight = request

    later_calls = []
    service = DeferredService()
    monitor = _Monitor("changed", [_record(1)])
    service.request(monitor, known_signature=None, callback=lambda _batch: service.close())
    service.request(monitor, known_signature=None, callback=later_calls.append)
    service._run(service._in_flight)
    assert later_calls == []


def test_scan_runs_off_caller_and_sorts_records__and_2_more() -> None:
    # --- scenario: scan_runs_off_caller_and_sorts_records
    completed = threading.Event()
    batches = []
    monitor = _Monitor("changed", [_record(3), _record(1), _record(2)])
    service = TranscriptFallbackService()

    service.request(
        monitor,
        known_signature="old",
        callback=lambda batch: (batches.append(batch), completed.set()),
    )

    assert completed.wait(1.0)
    assert tuple(record.value for record in batches[0].records) == (1, 2, 3)
    assert all(name == "JRBarTranscriptFallback" for name in monitor.thread_names)

    # --- scenario: unchanged_signature_skips_record_iteration
    completed = threading.Event()
    monitor = _Monitor("same", [_record(1)])
    service = TranscriptFallbackService()
    batches = []

    service.request(
        monitor,
        known_signature="same",
        callback=lambda batch: (batches.append(batch), completed.set()),
    )

    assert completed.wait(1.0)
    assert batches[0].records == ()
    assert monitor.thread_names == ["JRBarTranscriptFallback"]

    # --- scenario: inflight_requests_collapse_to_the_latest_monitor
    release = threading.Event()
    completed = threading.Event()
    first = _Monitor("first", [_record(1)], release=release)
    middle = _Monitor("middle", [_record(2)])
    latest = _Monitor("latest", [_record(3)])
    batches = []
    service = TranscriptFallbackService()

    service.request(first, known_signature=None, callback=batches.append)
    service.request(middle, known_signature=None, callback=batches.append)
    service.request(
        latest,
        known_signature=None,
        callback=lambda batch: (batches.append(batch), completed.set()),
    )
    release.set()

    assert completed.wait(1.0)
    assert [batch.signature for batch in batches] == ["latest"]
    assert middle.thread_names == []



def test_batch_is_bounded_to_the_newest_records__and_1_more() -> None:
    # --- scenario: batch_is_bounded_to_the_newest_records
    completed = threading.Event()
    records = [_record(index) for index in range(MAX_TRANSCRIPT_BATCH_RECORDS + 10)]
    monitor = _Monitor("changed", records)
    batches = []
    service = TranscriptFallbackService()

    service.request(
        monitor,
        known_signature=None,
        callback=lambda batch: (batches.append(batch), completed.set()),
    )

    assert completed.wait(1.0)
    assert len(batches[0].records) == MAX_TRANSCRIPT_BATCH_RECORDS
    assert batches[0].records[0].value == 10

    # --- scenario: invalid_monitor_fails_with_a_closed_reason_code
    completed = threading.Event()
    batches = []
    service = TranscriptFallbackService()

    service.request(
        object(),
        known_signature=None,
        callback=lambda batch: (batches.append(batch), completed.set()),
    )

    assert completed.wait(1.0)
    assert batches[0].reason == TRANSCRIPT_REASON_INVALID_MONITOR


def test_successive_transcript_scans_use_one_worker(monkeypatch):
    completed = threading.Event()
    workers = []
    monitor = _Monitor("changed", [_record(1)])
    signature = monitor.input_signature

    def observe():
        workers.append(threading.current_thread())
        return signature()

    monkeypatch.setattr(monitor, "input_signature", observe)
    service = TranscriptFallbackService()
    try:
        for _ in range(4):
            completed.clear()
            service.request(monitor, known_signature=None, callback=lambda _: completed.set())
            assert completed.wait(1.0)
    finally:
        service.close()
    assert len(workers) == 4
    assert len(set(workers)) == 1


def test_idle_transcript_worker_releases_its_completed_request(monkeypatch):
    idle = threading.Event()
    service = TranscriptFallbackService()
    wait = service._condition.wait

    def observed_wait(timeout=None):
        idle.set()
        return wait(timeout)

    monitor = _Monitor("changed", [_record(1)])
    owner = _Monitor("callback owner", [])
    monitor_ref = weakref.ref(monitor)
    owner_ref = weakref.ref(owner)
    monkeypatch.setattr(service._condition, "wait", observed_wait)
    try:
        service.request(monitor, known_signature=None, callback=lambda _, held=owner: held)
        del monitor, owner
        assert idle.wait(5)
        assert monitor_ref() is None
        assert owner_ref() is None
    finally:
        service.close()


@pytest.mark.parametrize("already_queued", [False, True])
def test_transcript_worker_recovers_after_a_fatal_callback(monkeypatch, already_queued):
    service = TranscriptFallbackService()
    ended = threading.Event()
    delivered = threading.Event()
    monkeypatch.setattr(threading, "excepthook", lambda _: ended.set())

    def submit_next():
        service.request(_Monitor("next", [_record(2)]), known_signature=None, callback=lambda _: delivered.set())

    def stop_worker(_):
        if already_queued:
            submit_next()
        raise SystemExit("fixture")

    try:
        service.request(_Monitor("first", [_record(1)]), known_signature=None, callback=stop_worker)
        assert ended.wait(5)
        if not already_queued:
            submit_next()
        assert delivered.wait(5)
    finally:
        service.close()



def test_routine_scans_rest_and_the_newest_waits_while_a_forced_one_does_not(monkeypatch) -> None:
    """Every refresh asks for a scan. With many agents writing they took half the daemon's work."""
    from jrbar import transcript_runtime

    now, spent = [100.0], [0.0]

    class Clock:
        monotonic = staticmethod(lambda: now[0])

        @staticmethod
        def thread_time():
            spent[0] += 0.02
            return spent[0]

    monkeypatch.setattr(transcript_runtime, "time", Clock)
    service = TranscriptFallbackService(rests=True, clock=Clock.monotonic)
    seen: list[str] = []

    def ask(name, *, known="old", force=False):
        done = threading.Event()
        service.request(_Monitor(name, []), known_signature=known, force=force,
                        callback=lambda batch: (seen.append(batch.signature), done.set()))
        return done

    assert ask("cold", known=None).wait(5.0)
    # 20 ms of scanning buys half a second of rest.
    waiting = ask("one")
    with service._condition:
        assert service._condition.wait_for(lambda: service._rest_until == pytest.approx(100.5), 5.0)
    ask("two")
    assert not waiting.is_set() and seen == ["cold"]
    assert ask("forced", force=True).wait(5.0)
    assert seen == ["cold", "forced"]
    now[0] += 0.6
    assert ask("three").wait(5.0)
    assert seen == ["cold", "forced", "three"]
    service.close()
