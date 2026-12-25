"""Single-worker, deduplicated and bounded transcript fallback scanning."""

from __future__ import annotations

import heapq
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from operator import attrgetter

MAX_TRANSCRIPT_BATCH_RECORDS = 4_000
MAX_TRANSCRIPT_SCAN_RECORDS = 100_000
MAX_TRANSCRIPT_CALLBACKS = 16
#: With many agents writing, a scan follows every refresh. It may take this
#: share of the time at most, and waits no longer than this for it.
TRANSCRIPT_SCAN_SHARE = 0.04
TRANSCRIPT_REST_MAX_SECONDS = 1.0
TRANSCRIPT_REASON_SCAN_FAILED = "transcript_scan_failed"
TRANSCRIPT_REASON_INVALID_MONITOR = "transcript_monitor_invalid"
TRANSCRIPT_REASON_SCAN_BUDGET = "transcript_scan_budget_exceeded"

TranscriptSessionKey = tuple[str, str | None]
TranscriptRecordKey = tuple[tuple[str, str], TranscriptSessionKey, bytes]


@dataclass(frozen=True, slots=True)
class TranscriptObservation:
    record: object
    key: TranscriptRecordKey | None


@dataclass(frozen=True, slots=True)
class TranscriptFallbackBatch:
    generation: int
    monitor_identity: int
    signature: object | None
    records: tuple[object, ...]
    reason: str | None = None
    progress: tuple[TranscriptRecordKey | None, ...] | None = None
    settlements: tuple[object, ...] = ()

    @property
    def accepted(self) -> bool:
        return self.reason is None


@dataclass(slots=True)
class TranscriptReplay:
    batch: TranscriptFallbackBatch
    source: object
    cutoff: datetime | None
    index: int = 0
    failure_logged: bool = False
    pending_watermark: datetime | None = None
    pending_edge: tuple | None = None


@dataclass(frozen=True, slots=True)
class _Request:
    generation: int
    monitor: object
    known_signature: object | None
    callbacks: tuple[Callable[[TranscriptFallbackBatch], None], ...]
    force: bool
    cutoff: datetime | None

    @property
    def key(self) -> tuple[int, object | None, bool, datetime | None]:
        return (id(self.monitor), self.known_signature, self.force, self.cutoff)

    def with_callback(
        self,
        callback: Callable[[TranscriptFallbackBatch], None],
    ) -> _Request:
        if callback in self.callbacks:
            return self
        callbacks = (*self.callbacks[-(MAX_TRANSCRIPT_CALLBACKS - 1) :], callback)
        return replace(self, callbacks=callbacks)


class TranscriptFallbackService:
    def __init__(
        self,
        *,
        maximum_records: int = MAX_TRANSCRIPT_BATCH_RECORDS,
        maximum_scanned_records: int = MAX_TRANSCRIPT_SCAN_RECORDS,
        rests: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._rests = rests
        self._clock = clock
        self._rest_until = 0.0
        self._maximum_records = max(1, int(maximum_records))
        self._maximum_scanned_records = max(
            self._maximum_records,
            int(maximum_scanned_records),
        )
        self._condition = threading.Condition()
        self._worker: threading.Thread | None = None
        self._generation = 0
        self._closed = False
        self._in_flight: _Request | None = None
        self._pending: _Request | None = None

    def request(
        self,
        monitor: object,
        *,
        known_signature: object | None,
        callback: Callable[[TranscriptFallbackBatch], None],
        force: bool = False,
        cutoff: datetime | None = None,
    ) -> int | None:
        if not callable(callback):
            raise ValueError("transcript callback must be callable")
        with self._condition:
            if self._closed:
                return None
            key = (id(monitor), known_signature, bool(force), cutoff)
            if self._in_flight is not None and self._in_flight.key == key:
                self._in_flight = self._in_flight.with_callback(callback)
                return self._in_flight.generation
            if self._pending is not None and self._pending.key == key:
                self._pending = self._pending.with_callback(callback)
                return self._pending.generation
            self._generation += 1
            request = _Request(
                self._generation,
                monitor,
                known_signature,
                (callback,),
                bool(force),
                cutoff,
            )
            if self._in_flight is None:
                self._start_locked(request)
            else:
                self._pending = request
                self._condition.notify()
            return request.generation

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._generation += 1
            self._pending = None
            if self._in_flight is not None:
                self._in_flight = replace(self._in_flight, callbacks=())
            self._condition.notify()

    def _start_locked(self, request: _Request) -> None:
        self._in_flight = request
        if self._worker is None:
            worker = threading.Thread(target=self._work, name="JRBarTranscriptFallback", daemon=True)
            try:
                worker.start()
            except Exception:
                self._in_flight = None
                raise
            self._worker = worker
        self._condition.notify()

    def _work(self) -> None:
        try:
            while True:
                with self._condition:
                    self._condition.wait_for(lambda: self._closed or self._in_flight is not None)
                    self._rest_locked()
                    if self._closed:
                        return
                    request = self._in_flight
                began = time.thread_time()
                try:
                    self._run(request)
                finally:
                    del request
                    if self._rests:
                        cost = time.thread_time() - began
                        self._rest_until = self._clock() + min(
                            TRANSCRIPT_REST_MAX_SECONDS, cost / TRANSCRIPT_SCAN_SHARE)
        finally:
            with self._condition:
                self._worker = None
                if self._closed:
                    self._in_flight = None
                elif self._in_flight is not None:
                    self._start_locked(self._in_flight)

    def _rest_locked(self) -> None:
        """Wait out the last scan's rest. A first or forced scan never waits,
        and the newest request takes the place of the one that waited."""
        while not self._closed:
            request = self._in_flight
            left = self._rest_until - self._clock()
            if request is None or left <= 0 or request.force or request.known_signature is None:
                return
            if self._pending is not None:
                self._in_flight, self._pending = self._pending, None
                continue
            self._condition.wait(left)

    def _latest_records(self, records, cutoff: datetime | None) -> tuple[object, ...]:
        scanned = 0

        def bounded_records():
            nonlocal scanned
            for record in records:
                scanned += 1
                if scanned > self._maximum_scanned_records:
                    raise OverflowError
                if cutoff is None or record.logged_at > cutoff:
                    yield record

        return self._ordered_batch(bounded_records())

    def _ordered_batch(self, records, *, key=attrgetter("logged_at")) -> tuple[object, ...]:
        latest = heapq.nlargest(
            self._maximum_records,
            records,
            key=key,
        )
        latest.sort(key=key)
        return tuple(latest)

    def _scan(self, request: _Request) -> TranscriptFallbackBatch:
        monitor = request.monitor
        signature_reader = getattr(monitor, "input_signature", None)
        record_reader = getattr(monitor, "iter_records", None)
        if not callable(signature_reader) or not callable(record_reader):
            return TranscriptFallbackBatch(
                request.generation,
                id(monitor),
                None,
                (),
                TRANSCRIPT_REASON_INVALID_MONITOR,
            )
        settlements = ()
        try:
            read_settlements = getattr(monitor, "iter_targeted_settlements", None)
            if read_settlements is not None:
                settlements = tuple(read_settlements())
            signature = signature_reader()
            replay_reader = getattr(monitor, "iter_transcript_replay_records", None)
            progress = None
            pending = getattr(monitor, "transcript_replay_pending", None)
            if (not request.force and signature == request.known_signature
                    and not (callable(pending) and pending())):
                records = ()
            elif callable(replay_reader):
                cold = request.known_signature is None
                cutoff = request.cutoff if cold else None
                scanned_keys: set[TranscriptRecordKey] = set()

                def observations():
                    for item in replay_reader(signature, self._maximum_scanned_records):
                        if cold and item.key is not None:
                            scanned_keys.add(item.key)
                        if cutoff is None or item.record.logged_at > cutoff:
                            yield item

                latest = self._ordered_batch(observations(), key=attrgetter("record.logged_at"))
                if scanned_keys:
                    # Exclude history before the seeded watermark or outside
                    # the initial batch. Later scans accept late arrivals.
                    for key in scanned_keys.difference(item.key for item in latest):
                        monitor.acknowledge_transcript_record(key)
                records = tuple(item.record for item in latest)
                progress = tuple(item.key for item in latest)
            else:
                records = self._latest_records(record_reader(), request.cutoff)
        except OverflowError:
            return TranscriptFallbackBatch(
                request.generation,
                id(monitor),
                None,
                (),
                TRANSCRIPT_REASON_SCAN_BUDGET,
                settlements=settlements,
            )
        except Exception:
            return TranscriptFallbackBatch(
                request.generation,
                id(monitor),
                None,
                (),
                TRANSCRIPT_REASON_SCAN_FAILED,
                settlements=settlements,
            )
        return TranscriptFallbackBatch(
            request.generation,
            id(monitor),
            signature,
            records,
            progress=progress,
            settlements=settlements,
        )

    def _run(self, request: _Request) -> None:
        try:
            batch = self._scan(request)
        except BaseException:
            # A scanner abort must release the job and leave its caller
            # free to request another scan.
            batch = TranscriptFallbackBatch(
                request.generation, id(request.monitor), None, (), TRANSCRIPT_REASON_SCAN_FAILED,
            )
        callbacks: tuple[Callable[[TranscriptFallbackBatch], None], ...] = ()
        with self._condition:
            current = self._in_flight
            superseded = self._pending is not None
            if current is not None and current.generation == request.generation:
                callbacks = (
                    current.callbacks
                    if not self._closed and not superseded
                    else ()
                )
                self._in_flight = None
            if not self._closed and self._pending is not None:
                next_request = self._pending
                self._pending = None
                self._start_locked(next_request)
        # Identical refresh requests share one scan. A genuinely newer request
        # supersedes the old result before it can reach the controller.
        for callback in callbacks:
            with self._condition:
                if self._closed or request.generation != self._generation:
                    break
            try:
                callback(batch)
            except Exception:
                pass
