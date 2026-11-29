"""Capture a Python stack when a serial callback runs past its deadline."""

from __future__ import annotations

import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

THRESHOLD_SECONDS: Final = 0.75
ONGOING_REPORT_SECONDS: Final = 5.0
LOG_EVERY_SECONDS: Final = 30.0
MAX_STACK_FRAMES: Final = 10
MAX_COMPLETED_STALLS: Final = 64


def python_stack_of(thread_id: int | None, *, frames=sys._current_frames) -> str:
    """The innermost Python frames, without reading source files."""
    if thread_id is None:
        return ""
    frame = frames().get(thread_id)
    entries = []
    while frame is not None and len(entries) < MAX_STACK_FRAMES:
        code = frame.f_code
        entries.append(f"{Path(code.co_filename).name}:{frame.f_lineno} {code.co_name}")
        frame = frame.f_back
    return " < ".join(entries)


@dataclass(slots=True)
class _CallbackSpan:
    started: float
    capture: tuple[str, str | None] | None = None
    reported: bool = False


class RunLoopWatchdog:
    def __init__(
        self,
        *,
        log: Callable[[str], None],
        clock: Callable[[], float] = time.monotonic,
        stack: Callable[[], str] | None = None,
        in_flight: Callable[[], str | None] = lambda: None,
        record: Callable[[float], None] | None = None,
        threshold_seconds: float = THRESHOLD_SECONDS,
        ongoing_report_seconds: float = ONGOING_REPORT_SECONDS,
        log_every_seconds: float = LOG_EVERY_SECONDS,
    ) -> None:
        main_id = threading.main_thread().ident
        self._log = log
        self._clock = clock
        self._stack = stack if stack is not None else (lambda: python_stack_of(main_id))
        self._in_flight = in_flight
        self._record = record
        self._threshold = threshold_seconds
        self._ongoing = max(threshold_seconds, ongoing_report_seconds)
        self._log_every = log_every_seconds
        self._condition = threading.Condition()
        self._span: _CallbackSpan | None = None
        self._completed: deque[tuple[float, _CallbackSpan]] = deque(maxlen=MAX_COMPLETED_STALLS)
        self._waiting_indefinitely = False
        self._last_log_at: float | None = None
        self._suppressed = 0
        self.stalls = 0
        self._stopped = False
        self._thread: threading.Thread | None = None

    def arm(self) -> None:
        with self._condition:
            if self._stopped:
                return
            self._span = _CallbackSpan(self._clock())
            # If a short callback ended during a timed wait, its original
            # deadline is earlier than this callback's. Reuse that wake.
            if self._waiting_indefinitely:
                self._condition.notify()

    def finish(self) -> None:
        with self._condition:
            span, self._span = self._span, None
            if span is None:
                return
            elapsed = self._clock() - span.started
            if elapsed >= self._threshold:
                self._completed.append((elapsed, span))
                self._condition.notify()

    def _next_wait_locked(self, now: float) -> float | None:
        if self._completed:
            return 0.0
        span = self._span
        if span is None or span.reported:
            return None
        delay = self._threshold if span.capture is None else self._ongoing
        return max(0.0, span.started + delay - now)

    def next_wait_seconds(self) -> float | None:
        with self._condition:
            return self._next_wait_locked(self._clock())

    def tick(self) -> None:
        """Capture a late callback, then publish observations off the serial loop."""
        ongoing = None
        with self._condition:
            now = self._clock()
            span = self._span
            if span is not None and now >= span.started + self._threshold:
                if span.capture is None:
                    try:
                        span.capture = self._stack(), self._in_flight()
                    except Exception:
                        span.capture = "", None
                if not span.reported and now >= span.started + self._ongoing:
                    span.reported = True
                    ongoing = now - span.started, span.capture
            completed = tuple(self._completed)
            self._completed.clear()
        if ongoing is not None:
            elapsed, capture = ongoing
            self._report(elapsed, capture, ongoing=True)
        for elapsed, span in completed:
            self.stalls += 1
            if self._record is not None:
                try:
                    self._record(elapsed * 1000.0)
                except Exception:
                    pass
            self._report(elapsed, span.capture, ongoing=False)

    def _report(self, seconds: float, capture, *, ongoing: bool) -> None:
        now = self._clock()
        if self._last_log_at is not None and now - self._last_log_at < self._log_every:
            self._suppressed += 1
            return
        stack, command = capture or ("", None)
        parts = [f"core: run loop {'stalled for' if ongoing else 'stalled'} {seconds:.2f}s"]
        if ongoing:
            parts.append("and counting")
        if command:
            parts.append(f"in {command}")
        if self._suppressed:
            parts.append(f"(+{self._suppressed} stalls not logged)")
        line = " ".join(parts)
        if stack:
            line += f": {stack}"
        self._last_log_at = now
        self._suppressed = 0
        try:
            self._log(line)
        except Exception:
            pass

    def start(self) -> None:
        with self._condition:
            if self._thread is not None or self._stopped:
                return
            self._thread = threading.Thread(target=self._run, name="JRBarRunLoopWatchdog", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._condition:
            self._stopped = True
            self._span = None
            self._condition.notify()

    def _run(self) -> None:
        while True:
            with self._condition:
                if self._stopped:
                    return
                delay = self._next_wait_locked(self._clock())
                if delay != 0:
                    self._waiting_indefinitely = delay is None
                    self._condition.wait(delay)
                    self._waiting_indefinitely = False
                    continue
            self.tick()


__all__ = ["RunLoopWatchdog", "python_stack_of"]
