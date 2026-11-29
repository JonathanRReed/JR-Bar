"""Project usage in a disposable child instead of retaining its scan heap."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

from .env import env_value

IN_PROCESS_ENV = "JRBAR_USAGE_INDEX_IN_PROCESS"
WORKER_TIMEOUT_SECONDS = 30.0
MAX_REQUEST_BYTES = 128 * 1024
MAX_REPLY_BYTES = 4 * 1024 * 1024


class UsageIndexUnavailable(RuntimeError):
    pass


def in_process() -> bool:
    return env_value(IN_PROCESS_ENV) == "1"


def _run(job, settings) -> dict:
    from .provider_homes import configured_extra_homes

    document = {**job, "parent": os.getpid(), "extra_homes": configured_extra_homes(settings)}
    request = json.dumps(document, allow_nan=False).encode()
    if len(request) > MAX_REQUEST_BYTES:
        raise ValueError("usage index request is too large")
    command = [sys.executable]
    environment = os.environ.copy()
    if not getattr(sys, "frozen", False):
        command.extend(("-m", "jrbar"))
        environment["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent) + os.pathsep + environment.get("PYTHONPATH", "")
    command.append("usage-index")
    try:
        result = subprocess.run(
            command, input=request, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=WORKER_TIMEOUT_SECONDS, check=False, env=environment,
        )
        if result.returncode != 0 or len(result.stdout) > MAX_REPLY_BYTES:
            raise UsageIndexUnavailable("Usage index worker failed")
        reply = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise UsageIndexUnavailable("Usage index worker unavailable") from error
    if not isinstance(reply, dict):
        raise UsageIndexUnavailable("Usage index worker returned an invalid reply")
    if isinstance(reply.get("invalid_args"), str):
        raise ValueError(reply["invalid_args"])
    if not isinstance(reply.get("document"), dict):
        raise UsageIndexUnavailable("Usage index worker omitted its document")
    return reply["document"]


def history_document(settings, provider, days, *, now=None) -> dict:
    return _run({"job": "history", "provider": provider, "days": days, "now": now}, settings)


def graph_document(settings, *, days, metric, provider_ids, t3_policy) -> dict:
    defaults = {"usage_graph_days": 7, "usage_display_mode": "tokens", "usage_graph_providers": ()}
    choices = {key: getattr(settings, key, default) for key, default in defaults.items()}
    return _run(
        {"job": "graph", "settings": choices, "days": days,
         "metric": metric, "providers": provider_ids,
         "t3_policy": asdict(t3_policy) if t3_policy is not None else None},
        settings,
    )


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
    from .token_history_build import utility_qos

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
    utility_qos()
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
