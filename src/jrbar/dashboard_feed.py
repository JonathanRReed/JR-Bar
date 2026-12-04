"""The content-free projection for JR-Fleet."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Final

from .activity_ledger import ActivityKind
from .core_projection import usage_document
from .core_usage_samples import linear_rate
from .provider_ids import provider_display_name
from .session_usage import window_span

MAX_BUNDLE_BYTES: Final = 128 * 1024
REFRESH_SECONDS: Final = 15
STALE_SECONDS: Final = 45
HISTORY_REFRESH_SECONDS: Final = 300
HISTORY_DAYS: Final = 84
START_DAYS: Final = 28

_IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,255}")
_ENERGY_FIELDS = ("total_percent", "heaviest", "window_seconds", "sampled_at")
_COUNT_FIELDS = ("needs_you", "active", "ready", "failed", "total")
_SESSION_FIELDS = ("provider", "kind", "lifecycle", "next_actor", "started_at",
                   "last_activity_at", "phase", "ask_kind")
_TOKEN_FIELDS = ("input", "cached_input", "output")
_ERROR_CODES = {
    "needs_sign_in": "sign_in_expired", "credentials_missing": "sign_in_expired",
    "authentication_required": "sign_in_expired", "token_refresh_failed": "sign_in_expired",
    "browser_token_unavailable": "sign_in_expired", "unauthorized": "sign_in_expired",
    "rate_limited": "rate_limited", "rate_limit": "rate_limited",
    "needs_consent": "consent_missing", "usage_consent_required": "consent_missing",
    "browser_consent_required": "consent_missing", "consent_required": "consent_missing",
    "usage_connection_required": "consent_missing", "claude_keychain_access_lost": "consent_missing",
    "network_unavailable": "network", "network_error": "network",
}


def empty_bundle() -> dict:
    return {
        "schema": 1,
        "generated_at": None,
        "stale_after": None,
        "stale": True,
        "truncated": False,
        "aggregate": {"mode": "idle", **dict.fromkeys(_COUNT_FIELDS, 0)},
        "sessions": [],
        "energy": dict.fromkeys(_ENERGY_FIELDS),
        "usage": {"providers": []},
        "history": {"days": [], "hours": [0] * 24, "streak": {"current": 0, "best": 0}},
        "recent": [],
    }


class DashboardCache:
    """One bundle and at most one queued or running build."""

    def __init__(self, *, clock=time.time, monotonic=time.monotonic):
        self._clock = clock
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._mode = None
        self._generation = 0
        self._bundle = None
        self._pending = False
        self._next_attempt = float("-inf")

    def _invalidate(self, mode):
        self._mode = mode
        self._generation += 1
        self._bundle = None
        self._next_attempt = float("-inf")

    def invalidate(self, mode):
        with self._lock:
            if mode != self._mode:
                self._invalidate(mode)

    def read(self, privacy, enqueue, build) -> dict:
        with self._lock:
            mode = privacy()
            if mode != self._mode:
                self._invalidate(mode)
            now = self._monotonic()
            if not self._pending and now >= self._next_attempt:
                generation = self._generation
                self._next_attempt = now + REFRESH_SECONDS
                self._pending = enqueue(lambda: self._refresh(privacy, build, mode, generation))
            if self._bundle is None:
                return empty_bundle()
            return {**self._bundle, "stale": self._clock() >= self._bundle["stale_after"]}

    def _refresh(self, privacy, build, mode, generation):
        try:
            with self._lock:
                if generation != self._generation or privacy() != mode:
                    return
                self._next_attempt = self._monotonic() + REFRESH_SECONDS
            generated_at = self._clock()
            bundle = build(mode)
            bundle.update(generated_at=generated_at, stale_after=generated_at + STALE_SECONDS, stale=False)
            cap_bundle(bundle)
            with self._lock:
                if generation == self._generation and privacy() == mode:
                    self._bundle = bundle
        finally:
            with self._lock:
                self._pending = False


def _wire_size(value):
    return len(json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")))


def cap_bundle(bundle: dict) -> None:
    size = _wire_size(bundle)
    if size < MAX_BUNDLE_BYTES:
        return
    bundle["truncated"] = True
    for rows in (bundle["recent"], bundle["sessions"], bundle["usage"]["providers"], bundle["history"]["days"]):
        while rows and size >= MAX_BUNDLE_BYTES:
            removed = rows.pop()
            size -= _wire_size(removed) + bool(rows)  # Include the separating comma.
    if size >= MAX_BUNDLE_BYTES:
        raise ValueError("dashboard envelope exceeds its size limit")


def quota_projection(samples, *, used, reset, now, opened=None):
    if used is None or (reset is not None and reset <= now):
        return None, None
    fit = linear_rate(
        [sample for sample in samples if sample.at <= now and (opened is None or sample.at >= opened)],
        now=now,
    )
    if fit is None or fit[0] <= 0:
        return None, None
    rate = fit[0]
    empty_at = now + (100 - used) * 3600 / rate
    if reset is not None and empty_at >= reset:
        empty_at = None
    return rate, empty_at


def usage_error_reason(state, reason):
    if state in ("ready", "disabled", "unsupported"):
        return None
    return _ERROR_CODES.get(state) or _ERROR_CODES.get(reason) or "other"


def capture_usage_samples(usage, sample_buffer):
    return {
        (source.identity, lane.lane_id): sample_buffer.samples(
            source.provider_id, lane.lane_id, source.source_instance_id,
            account_discriminator=source.account_discriminator,
        )
        for source in getattr(usage, "snapshots", ())
        for lane in source.lanes
    }


def usage_projection(usage, samples, *, now: float) -> dict:
    projected = usage_document(usage, now=now) or {}
    providers = []
    for snapshot, row in zip(getattr(usage, "snapshots", ()), projected.get("providers", ()), strict=True):
        state = row["state"]
        windows = []
        for window in row["windows"]:
            used = window["used_pct"]
            reset = window["resets_at"]
            rate = empty_at = None
            if state == "ready" and window["bindable"]:
                span = window_span(window["id"], window["name"])
                rate, empty_at = quota_projection(
                    samples.get((snapshot.identity, window["id"]), ()), used=used, reset=reset, now=now,
                    opened=reset - span if reset is not None and span is not None else None,
                )
            windows.append({
                "name": _plain_text(window["name"]) or window["id"],
                "used_pct": used, "resets_at": reset, "burn_per_hour": rate, "projected_empty_at": empty_at,
            })
        providers.append({
            "id": row["id"], "instance": row["instance"], "state": state, "reason": row["reason"],
            "windows": windows, "credits_remaining": row["credits_remaining"],
            "last_success_at": row["read_at"] if state == "ready" or snapshot.read_at is not None else None,
            "last_error_reason": usage_error_reason(state, row["reason"]),
        })
    return {"providers": providers}


def _plain_text(value):
    if isinstance(value, str) and value.isprintable() and "/" not in value and "\\" not in value:
        return value[:96] or None
    return None


def _identifier(value):
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else None


def _session_id(value: str) -> str:
    return _identifier(value) or "opaque:" + hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()


def _label(provider, project=None):
    label = f"{provider_display_name(provider)} session"
    return f"{label} in {project}" if project else label


def build_bundle(privacy, state, energy, session_usage, usage, entries, history) -> dict:
    bundle = empty_bundle()
    aggregate = state.get("aggregate") or {}
    for key, default in bundle["aggregate"].items():
        bundle["aggregate"][key] = aggregate.get(key, default)
    for key in _ENERGY_FIELDS:
        bundle["energy"][key] = energy.get(key)
    bundle["energy"]["heaviest"] = (
        _session_id(energy["heaviest"]) if privacy != "counts_only" and energy.get("heaviest") else None
    )
    bundle["usage"] = usage
    bundle["history"] = history
    if privacy == "counts_only":
        return bundle
    titles = privacy == "full"
    cpu = {row["session"]: row["cpu_percent"] for row in energy.get("sessions", ())}
    labels = {}
    for row in state.get("sessions", ()):
        identifier = row["id"]
        measured = session_usage.get(identifier, {})
        tokens = measured.get("tokens", {})
        provider = _identifier(row["provider"]) or "unknown"
        session = {
            **{key: row.get(key) for key in _SESSION_FIELDS},
            "provider": provider,
            "id": _session_id(identifier),
            "t3_thread_id": _identifier(row.get("t3_thread_id")),
            "model": _identifier(measured.get("model")) or _identifier((row.get("claude_activity") or {}).get("model")),
            "cpu_percent": cpu.get(identifier),
            "context_tokens": measured.get("context_tokens"),
            "context_window": measured.get("context_window"),
            "tokens": {key: tokens.get(key) for key in _TOKEN_FIELDS},
            "estimated_cost_usd": measured.get("estimated_cost_usd"),
        }
        if titles:
            project = _plain_text(row.get("project"))
            label = _label(provider, project)
            session.update(project=project, label=label)
            labels[identifier] = label
        bundle["sessions"].append(session)
    for entry in entries[:50]:
        provider = _identifier(entry.provider) or "unknown"
        row = {"at": entry.occurred_at_epoch, "kind": entry.kind.value, "provider": provider,
               "duration": entry.duration_seconds}
        if titles:
            row["label"] = labels.get(entry.subject_id) or _label(provider)
        bundle["recent"].append(row)
    return bundle


def graph_day_usage(document) -> dict:
    graph = document["graph"]
    heatmap = graph["heatmap"]
    costs = {series["provider_id"]: series["values"] for series in graph["series"]}
    usage = {}
    for provider, row in heatmap["providers"].items():
        values = costs.get(provider, ())
        for index, cell in enumerate(row["cells"]):
            if not cell["tokens"]:
                continue
            cost = values[index] if index < len(values) else -1
            usage[cell["day"], provider] = (cell["tokens"], round(cost, 4) if cost >= 0 else None)
    return usage


def build_history(entries, usage, starts, *, now: float) -> dict:
    today = datetime.fromtimestamp(now).date()
    first_day = (today - timedelta(days=HISTORY_DAYS - 1)).isoformat()
    last_day = today.isoformat()
    completions = defaultdict(set)
    for entry in entries:
        if entry.kind is not ActivityKind.COMPLETED or entry.occurred_at_epoch > now:
            continue
        day = datetime.fromtimestamp(entry.occurred_at_epoch).date().isoformat()
        if first_day <= day <= last_day:
            provider = _identifier(entry.provider) or "unknown"
            completions[day, provider].add(entry.subject_id or entry.identity)
    observed = {key for key in usage if first_day <= key[0] <= last_day} | completions.keys()
    days = []
    for day, provider in sorted(observed, key=lambda key: (key[0], key[1]), reverse=True):
        tokens, cost = usage.get((day, provider), (None, None))
        days.append({"date": day, "provider": provider, "sessions_completed": len(completions.get((day, provider), ())),
                     "tokens": tokens, "cost_usd": cost})
    hours = [0] * 24
    first_start_day = today - timedelta(days=START_DAYS - 1)
    for start in starts:
        if not 0 < start <= now:
            continue
        stamp = datetime.fromtimestamp(start)
        if first_start_day <= stamp.date():
            hours[stamp.hour] += 1
    completed_days = {day for day, _ in completions}
    run = best = 0
    for offset in range(HISTORY_DAYS - 1, -1, -1):
        day = (today - timedelta(days=offset)).isoformat()
        if offset == 0 and day not in completed_days:
            break
        run = run + 1 if day in completed_days else 0
        best = max(best, run)
    return {"days": days, "hours": hours, "streak": {"current": run, "best": best}}


class DashboardHistory:
    """The slower inputs shared by successive dashboard bundles."""

    def __init__(self, *, monotonic: Callable[[], float] = time.monotonic):
        self._monotonic = monotonic
        self._next_read = float("-inf")
        self._usage_enabled = None
        self._starts = {}
        self._usage = {}

    def read(self, entries, current_starts, *, now, usage_enabled, load_starts, load_usage):
        if self._usage_enabled != usage_enabled:
            self._usage_enabled = usage_enabled
            self._usage = {}
            self._next_read = float("-inf")
        monotonic = self._monotonic()
        if monotonic >= self._next_read:
            self._next_read = monotonic + HISTORY_REFRESH_SECONDS
            self._starts = load_starts()
            if usage_enabled:
                usage = load_usage()
                if usage is not None:
                    self._usage = usage
        starts = {**current_starts, **self._starts}
        return build_history(entries, self._usage, starts.values(), now=now)


def read_history_usage(settings, t3_policy):
    from .providers import HOOK_PROVIDERS
    from .t3_compat import T3ReadOnlyPolicy
    from .usage_graph_worker import usage_graph_document
    from .usage_index_worker import UsageIndexUnavailable, graph_document, in_process

    options = {"days": 90, "metric": "cost", "provider_ids": HOOK_PROVIDERS,
               "t3_policy": t3_policy if isinstance(t3_policy, T3ReadOnlyPolicy) else None}
    if in_process():
        document = usage_graph_document(settings, indexed_only=True, **options)
    else:
        try:
            document = graph_document(settings, interactive=lambda: False, **options)
        except UsageIndexUnavailable:
            return None
    return graph_day_usage(document)
