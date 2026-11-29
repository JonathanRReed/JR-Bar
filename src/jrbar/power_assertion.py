"""One bounded caffeinate process for the daemon's power holds."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol


class PowerProcess(Protocol):
    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float) -> int: ...


class PowerProcessStopError(RuntimeError):
    pass


def stop_power_process(process: PowerProcess) -> None:
    failure = None
    try:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=1)
    except Exception as exc:
        failure = exc
        try:
            process.kill()
            process.wait(timeout=1)
        except Exception as exc:
            failure = exc
    try:
        if process.poll() is not None:
            return
    except Exception as exc:
        failure = exc
    raise PowerProcessStopError(str(failure) if failure is not None else "process is still running")


@dataclass(frozen=True, slots=True)
class _Request:
    command: tuple[str, ...]
    spawn: Callable[..., PowerProcess]
    display: bool


class CaffeinateHold:
    """The run loop applies each policy's request to the same child.

    Both daemon callers request the same bounded computer assertions.
    A display request adds the display flag while either policy needs it.
    """

    def __init__(self) -> None:
        self._requests: dict[str, _Request] = {}
        self._process: PowerProcess | None = None
        self._command: tuple[str, ...] | None = None

    def process_for(self, owner: str) -> PowerProcess | None:
        return self._process if owner in self._requests else None

    def display_for(self, owner: str) -> bool:
        return self._requests[owner].display

    def request(
        self, owner: str, command: Sequence[str], spawn: Callable[..., PowerProcess], *, display: bool
    ) -> None:
        self._apply({**self._requests, owner: _Request(tuple(command), spawn, display)})

    def release(self, owner: str) -> None:
        if owner in self._requests:
            self._apply({key: request for key, request in self._requests.items() if key != owner})

    def _apply(self, requests: dict[str, _Request]) -> None:
        target = max(requests.values(), key=lambda request: request.display, default=None)
        command = target.command if target is not None else None
        process = self._process
        if process is not None and command == self._command and process.poll() is None:
            self._requests = requests
            return
        if process is not None:
            stop_power_process(process)
            self._process = None
        self._requests = requests
        self._command = command
        if target is not None:
            self._process = target.spawn(
                list(target.command), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
