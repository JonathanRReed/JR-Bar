"""Project usage in a disposable child instead of retaining its scan heap."""

from __future__ import annotations

import json
import os
import selectors
import signal
import subprocess
import sys
import threading
import time
from contextvars import copy_context
from dataclasses import asdict
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from .env import env_value

IN_PROCESS_ENV = "JRBAR_USAGE_INDEX_IN_PROCESS"
WORKER_STALL_SECONDS = 30.0
#: How long a chart request waits for the check of its saved answer. It takes
#: about 0.1 s over 10,000 transcripts.
SAVED_CHECK_SECONDS = 2.0
WORKER_MAX_SECONDS = 300.0
MAX_REQUEST_BYTES = 128 * 1024
MAX_REPLY_BYTES = 4 * 1024 * 1024
_PROGRESS = b"\x1e"


class UsageIndexUnavailable(RuntimeError):
    pass


def in_process() -> bool:
    return env_value(IN_PROCESS_ENV) == "1"


class _WorkerStalled(UsageIndexUnavailable):
    pass


def _read_worker(child, request: bytes, promote, *, clock=time.monotonic, end_by=None) -> bytes:
    """Exchange a bounded request and reply, with a deadline renewed by work."""
    reply = bytearray()
    started = clock()
    end_by = started + WORKER_MAX_SECONDS if end_by is None else end_by
    deadline = started + WORKER_STALL_SECONDS
    with selectors.DefaultSelector() as selector:
        for pipe, event in ((child.stdin, selectors.EVENT_WRITE), (child.stdout, selectors.EVENT_READ),
                            (child.stderr, selectors.EVENT_READ)):
            os.set_blocking(pipe.fileno(), False)
            selector.register(pipe, event)
        while selector.get_map():
            now = clock()
            if now >= end_by:
                raise UsageIndexUnavailable("Usage index worker exceeded its time limit")
            remaining = min(end_by, deadline) - now
            if remaining <= 0:
                raise _WorkerStalled("Usage index worker stopped making progress")
            for key, _ in selector.select(remaining):
                pipe = key.fileobj
                try:
                    if pipe is child.stdin:
                        request = request[os.write(key.fd, request):]
                        if not request:
                            selector.unregister(pipe)
                            pipe.close()
                        continue
                    payload = os.read(key.fd, 65_536)
                except BlockingIOError:
                    continue
                if not payload:
                    selector.unregister(pipe)
                elif pipe is child.stdout:
                    reply.extend(payload)
                    if len(reply) > MAX_REPLY_BYTES:
                        raise UsageIndexUnavailable("Usage index worker exceeded its reply budget")
                    deadline = clock() + WORKER_STALL_SECONDS
                elif _PROGRESS in payload:
                    deadline = clock() + WORKER_STALL_SECONDS
                    if promote is not None and promote():
                        child.send_signal(signal.SIGUSR2)
                        promote = None
    try:
        if child.wait(timeout=max(0.0, min(end_by, deadline) - clock())) != 0:
            raise UsageIndexUnavailable("Usage index worker failed")
    except subprocess.TimeoutExpired as error:
        if clock() >= end_by:
            raise UsageIndexUnavailable("Usage index worker exceeded its time limit") from error
        raise _WorkerStalled("Usage index worker did not exit") from error
    return bytes(reply)


def _worker_attempt(command, environment, request: bytes, promote, *, end_by: float) -> bytes:
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=environment) as child:
        try:
            return _read_worker(child, request, promote, end_by=end_by)
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()


def _run(job, settings, *, interactive=lambda: True) -> dict:
    from .provider_homes import configured_extra_homes

    document = {**job, "parent": os.getpid(), "extra_homes": configured_extra_homes(settings)}
    command = [sys.executable]
    environment = os.environ.copy()
    if not getattr(sys, "frozen", False):
        command.extend(("-m", "jrbar"))
        environment["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent) + os.pathsep + environment.get("PYTHONPATH", "")
    command.append("usage-index")
    end_by = time.monotonic() + WORKER_MAX_SECONDS
    try:
        # A replacement opens the same incremental index. Committed rows and
        # file offsets survive, and SQLite rolls back only the unfinished write.
        for attempt in range(2):
            if time.monotonic() >= end_by:
                raise UsageIndexUnavailable("Usage index worker exceeded its time limit")
            foreground = interactive()
            request = json.dumps({**document, "interactive": foreground}, allow_nan=False).encode()
            if len(request) > MAX_REQUEST_BYTES:
                raise ValueError("usage index request is too large")
            try:
                payload = _worker_attempt(
                    command, environment, request, None if foreground else interactive, end_by=end_by
                )
                break
            except _WorkerStalled:
                if attempt == 1:
                    raise
        reply = json.loads(payload)
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise UsageIndexUnavailable("Usage index worker unavailable") from error
    if not isinstance(reply, dict):
        raise UsageIndexUnavailable("Usage index worker returned an invalid reply")
    if isinstance(reply.get("invalid_args"), str):
        raise ValueError(reply["invalid_args"])
    if not isinstance(reply.get("document"), dict):
        raise UsageIndexUnavailable("Usage index worker omitted its document")
    return reply["document"]


def history_document(settings, provider, days, *, now=None, interactive=lambda: True) -> dict:
    return _run({"job": "history", "provider": provider, "days": days, "now": now}, settings,
                interactive=interactive)


_saved_check = threading.Lock()


def _saved_graph_document(settings, **request) -> dict | None:
    """The saved chart if nothing it counts has changed, else ``None``.

    The check looks at every history file. A folder that never answers (a dead
    network share) must not hold the lane this request is on, so the check has
    its own thread and a time limit. While one check is stuck, no other starts.
    """
    from .provider_homes import configured_extra_homes, scan_extra_homes
    from .usage_graph_worker import cached_usage_graph_document

    if not _saved_check.acquire(blocking=False):
        return None
    found: list[dict | None] = []

    def check() -> None:
        try:
            scan_extra_homes.set(configured_extra_homes(settings))
            found.append(cached_usage_graph_document(settings, **request))
        finally:
            _saved_check.release()

    thread = threading.Thread(target=copy_context().run, args=(check,), name="usage-saved-check", daemon=True)
    try:
        thread.start()
    except RuntimeError:  # no thread to be had: the worker answers
        _saved_check.release()
        return None
    thread.join(SAVED_CHECK_SECONDS)
    return found[0] if found else None


def graph_document(settings, *, days, metric, provider_ids, t3_policy, interactive=lambda: True) -> dict:
    cached = _saved_graph_document(settings, days=days, metric=metric, provider_ids=provider_ids, t3_policy=t3_policy)
    if cached is not None:
        return cached
    defaults = {"usage_graph_days": 7, "usage_display_mode": "tokens", "usage_graph_providers": ()}
    choices = {key: getattr(settings, key, default) for key, default in defaults.items()}
    return _run(
        {"job": "graph", "settings": choices, "days": days,
         "metric": metric, "providers": provider_ids,
         "t3_policy": asdict(t3_policy) if t3_policy is not None else None},
        settings, interactive=interactive,
    )


def report_document(settings, first, last, by) -> dict:
    return _run({"job": "report", "from": first.isoformat(), "to": last.isoformat(), "by": by}, settings)


def _work(request: dict) -> dict:
    if request["job"] == "history":
        from .core_usage_history import RANGE_DAYS, default_codex_model, scan_provider_pass, usage_history_document

        provider, days = request["provider"], request["days"]
        range_name = next((key for key, value in RANGE_DAYS.items() if value == days), None)
        if range_name is None:
            raise ValueError("range must be one of 7d, 30d, 90d or 365d")
        result = scan_provider_pass(provider, days=days)
        document = usage_history_document(
            result.records, provider=provider, range_name=range_name, now=request["now"],
            codex_default_model=default_codex_model(),
        )
        document["reading_files"] = result.reading_files
        return document

    if request["job"] == "report":
        from .usage_report import read_usage_report

        return read_usage_report(date.fromisoformat(request["from"]), date.fromisoformat(request["to"]), request["by"])

    from .t3_compat import T3ReadOnlyPolicy
    from .usage_graph_worker import usage_graph_document

    if request["job"] != "graph":
        raise ValueError("unknown usage index job")
    policy = request.get("t3_policy")
    return usage_graph_document(
        SimpleNamespace(**request["settings"], token_history_enabled=True), days=request["days"],
        metric=request["metric"], provider_ids=request["providers"],
        t3_policy=T3ReadOnlyPolicy(**policy) if policy is not None else None, indexed_only=True,
    )


def main() -> int:
    from . import token_history_index
    from .provider_homes import normalized_extra_homes, scan_extra_homes
    from .token_history_build import history_worker_qos

    incoming = sys.stdin if sys.stdin is not None else os.fdopen(0, encoding="utf-8", closefd=False)
    outgoing = sys.stdout if sys.stdout is not None else os.fdopen(1, "w", encoding="utf-8", closefd=False)
    source = incoming.read(MAX_REQUEST_BYTES + 1)
    if len(source) > MAX_REQUEST_BYTES:
        return 2
    request = json.loads(source)
    if not isinstance(request, dict) or request.get("parent") != os.getppid() or os.getppid() == 1:
        return 2
    token_history_index.worker_parent_pid = request["parent"]
    scan_extra_homes.set(normalized_extra_homes(request.get("extra_homes")))
    foreground = request.get("interactive") is True
    history_worker_qos(interactive=foreground)
    if not foreground:
        signal.signal(signal.SIGUSR2, lambda *_: history_worker_qos(interactive=True))
    reported_at = float("-inf")

    def progress(_row=None):
        nonlocal reported_at
        now = time.monotonic()
        if now - reported_at >= 1:
            os.write(2, _PROGRESS)
            reported_at = now

    progress()
    token_history_index.worker_progress = progress
    try:
        reply = {"document": _work(request)}
    except ValueError as error:
        reply = {"invalid_args": str(error)}
    encoded = json.dumps(reply, allow_nan=False, ensure_ascii=True, separators=(",", ":"))
    if len(encoded) > MAX_REPLY_BYTES:
        return 2
    outgoing.write(encoded)
    outgoing.flush()
    return 0
