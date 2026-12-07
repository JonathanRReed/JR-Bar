"""Remaining-percent history for EVERY provider, not just the two local ones.

The token/cost/sessions graph can only show claude and codex because only
they leave local transcript records. Every other provider answers a single
point-in-time question -- "what percent is left right now" -- so the only
way to chart them is to remember those answers. This module is that memory:
a private index of (provider, source instance, lane, remaining_percent,
observed_at) samples, deduplicated at the exact account source so an all-day
session adds dozens of points, not thousands, plus the projection that turns
the file into the same graph-model shape the settings chart already draws.
"""

from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from . import audit
from .persistence_writer import (
    BatchablePersistenceOperation,
    PersistenceDisposition,
    PersistenceOutcome,
    PersistenceReceipt,
)
from .private_io import (
    append_private_text,
    atomic_private_write,
    read_private_bytes_with_identity,
    read_private_text,
    unlink_private_file_if_unchanged,
)
from .provider_feature_settings import ProviderInstanceRetentionProjection
from .providers import default_state_dir

PERCENT_HISTORY_FILE_NAME = "usage-percent-history.sqlite3"
#: A lane's sample is worth writing when its value moved at least this
#: much, or this much time passed -- whichever comes first.
PERCENT_RECORD_MIN_DELTA = 1.0
PERCENT_RECORD_MIN_SECONDS = 1800.0


def default_percent_history_path(home: Path | None = None) -> Path:
    return default_state_dir(home) / PERCENT_HISTORY_FILE_NAME


def _valid_epoch(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return value >= 0 and math.isfinite(value)
    except OverflowError:
        return False


def filter_new_observations(
    last_recorded: dict[tuple[str, str, str], tuple[float, float]],
    observations: list[tuple[str, str, str, float]],
    *,
    now_epoch: float,
) -> tuple[list[dict], dict[tuple[str, str, str], tuple[float, float]]]:
    """(records worth appending, updated last-recorded map).

    ``last_recorded`` maps (provider_id, source_instance_id, lane_id) to
    (percent, epoch) and lives on the controller so dedupe never rereads
    the file.
    """
    updated = dict(last_recorded)
    fresh: list[dict] = []
    if not _valid_epoch(now_epoch):
        return fresh, updated
    for provider_id, source_instance_id, lane_id, remaining_percent in observations:
        if not provider_id or not source_instance_id or not lane_id:
            continue
        try:
            value = float(remaining_percent)
        except (TypeError, ValueError):
            continue
        if not (0.0 <= value <= 100.0):
            continue
        key = (provider_id, source_instance_id, lane_id)
        previous = updated.get(key)
        if previous is not None:
            prior_value, prior_epoch = previous
            if (
                abs(value - prior_value) < PERCENT_RECORD_MIN_DELTA
                and now_epoch - prior_epoch < PERCENT_RECORD_MIN_SECONDS
            ):
                continue
        updated[key] = (value, now_epoch)
        fresh.append(
            {
                "provider_id": provider_id,
                "source_instance_id": source_instance_id,
                "lane_id": lane_id,
                "remaining_percent": round(value, 2),
                "observed_at_epoch": round(float(now_epoch), 3),
            }
        )
    return fresh, updated


def _retention_by_identity(
    projection: ProviderInstanceRetentionProjection,
) -> dict[tuple[str, str], int]:
    if type(projection) is not ProviderInstanceRetentionProjection:
        raise TypeError("expected ProviderInstanceRetentionProjection")
    return {policy.identity: policy.retention_days for policy in projection.providers}


def _retention_signature(
    projection: ProviderInstanceRetentionProjection,
) -> tuple[tuple[str, str, int], ...]:
    return tuple(
        sorted(
            (policy.provider_id, policy.source_instance_id, policy.retention_days)
            for policy in projection.providers
        )
    )


def _history_record(
    provider_id: str,
    source_instance_id: str,
    lane_id: str,
    percent: float,
    epoch: float,
) -> dict:
    return {
        "provider_id": provider_id,
        "source_instance_id": source_instance_id,
        "lane_id": lane_id,
        "remaining_percent": round(percent, 2),
        "observed_at_epoch": round(epoch, 3),
    }


def _serialize_history(records: list[dict]) -> str:
    return "".join(
        json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n"
        for record in records
    )


def _retained_history_records(
    history_text: str,
    projection: ProviderInstanceRetentionProjection,
    *,
    now_epoch: float,
) -> list[dict]:
    retention_by_identity = _retention_by_identity(projection)
    retained: list[dict] = []
    for provider_id, source_instance_id, lane_id, percent, epoch in _parse_history_lines(
        history_text
    ):
        retention_days = retention_by_identity.get((provider_id, source_instance_id), 0)
        if retention_days == 0:
            continue
        if epoch < now_epoch - retention_days * 86_400.0:
            continue
        retained.append(
            _history_record(
                provider_id,
                source_instance_id,
                lane_id,
                percent,
                epoch,
            )
        )
    return retained


def _append_history_rows(path: Path, text: str) -> None:
    try:
        tail, _ = read_private_bytes_with_identity(path, max_bytes=1, tail=True)
    except FileNotFoundError:
        tail = b""
    append_private_text(path, ("\n" if tail and tail != b"\n" else "") + text)


def append_percent_observations(
    path: Path,
    records: list[dict],
    *,
    retention_projection: ProviderInstanceRetentionProjection | None = None,
    now_epoch: float | None = None,
    prune_existing: bool = True,
) -> int:
    """Persist pre-filtered records and enforce exact-instance retention."""
    if path.suffix == ".sqlite3":
        return _append_indexed_observations(
            path, records, retention_projection=retention_projection, now_epoch=now_epoch,
            prune_existing=prune_existing,
        )
    if retention_projection is None:
        if not records:
            return 0
        text = _serialize_history(records)
        _append_history_rows(path, text)
        audit.compact_jsonl_file(path)
        return len(records)

    current_epoch = time.time() if now_epoch is None else float(now_epoch)
    if not prune_existing:
        retained_new = _retained_history_records(
            _serialize_history(records), retention_projection, now_epoch=current_epoch,
        )
        if retained_new:
            _append_history_rows(path, _serialize_history(retained_new))
            audit.compact_jsonl_file(path)
        return len(retained_new)
    try:
        existing = read_private_text(path, errors="replace")
        existed = True
    except FileNotFoundError:
        existing = ""
        existed = False
    text = "".join(
        json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n"
        for record in records
    )
    retained_existing = _serialize_history(_retained_history_records(
        existing, retention_projection, now_epoch=current_epoch,
    ))
    retained_new = _serialize_history(_retained_history_records(
        text, retention_projection, now_epoch=current_epoch,
    ))
    if not existed and not retained_new:
        return 0
    # Retention normally removes nothing. Append only the new rows instead
    # of rewriting months of history for each one-percent change. A policy
    # change, expiry or legacy row still compacts the file immediately.
    if retained_existing != existing:
        atomic_private_write(path, retained_existing + retained_new)
    elif retained_new:
        _append_history_rows(path, retained_new)
    else:
        return 0
    audit.compact_jsonl_file(path)
    eligible_identities = {
        policy.identity
        for policy in retention_projection.providers
        if policy.retention_days > 0
    }
    return sum(
        1
        for record in records
        if (record.get("provider_id"), record.get("source_instance_id", "default"))
        in eligible_identities
    )


def _append_indexed_observations(path, records, *, retention_projection, now_epoch, prune_existing) -> int:
    from .percent_history_store import write_rows

    legacy = path.with_suffix(".jsonl")
    try:
        old_stat = legacy.lstat()
        payload, old_identity = read_private_bytes_with_identity(
            legacy, max_bytes=2 * audit.TRIM_THRESHOLD_BYTES,
        )
    except FileNotFoundError:
        payload, old_identity, old_stat = b"", None, None
    now = time.time() if now_epoch is None else float(now_epoch)
    cutoffs = None if retention_projection is None else {
        identity: now - retention_days * 86_400.0
        for identity, retention_days in _retention_by_identity(retention_projection).items()
        if retention_days > 0
    }

    def eligible(text):
        return [row for row in _parse_history_lines(text)
                if cutoffs is None or (row[:2] in cutoffs and row[4] >= cutoffs[row[:2]])]

    fresh = eligible(_serialize_history(records))
    migrated = eligible(payload.decode("utf-8", errors="replace"))
    if not fresh and old_identity is None and not path.exists():
        return 0
    write_rows(
        path, migrated + fresh,
        cutoffs=cutoffs if prune_existing else None,
        cap=audit.TRIM_THRESHOLD_BYTES // 80,
    )
    if old_identity is not None:
        try:
            current = legacy.lstat()
            if (current.st_size, current.st_mtime_ns) == (old_stat.st_size, old_stat.st_mtime_ns):
                unlink_private_file_if_unchanged(legacy, expected_identity=old_identity)
        except FileNotFoundError:
            pass  # Another completed migration already removed this source.
    return len(fresh)


def _parse_history_lines(text: str) -> list[tuple[str, str, str, float, float]]:
    parsed: list[tuple[str, str, str, float, float]] = []
    for line in text.splitlines():
        try:
            payload = json.loads(line)
        except (TypeError, ValueError):
            continue
        if type(payload) is not dict:
            continue
        provider_id = payload.get("provider_id")
        source_instance_id = payload.get("source_instance_id", "default")
        lane_id = payload.get("lane_id")
        percent = payload.get("remaining_percent")
        epoch = payload.get("observed_at_epoch")
        if (
            type(provider_id) is not str
            or not provider_id
            or type(source_instance_id) is not str
            or not source_instance_id
            or type(lane_id) is not str
            or not lane_id
            or type(percent) not in (int, float)
            or type(epoch) not in (int, float)
            or not (0.0 <= percent <= 100.0)
            or not _valid_epoch(epoch)
        ):
            continue
        parsed.append(
            (
                provider_id,
                source_instance_id,
                lane_id,
                float(percent),
                float(epoch),
            )
        )
    return parsed


def percent_graph_model(
    history_text: str,
    *,
    days: int,
    provider_ids: tuple[str, ...],
    now: datetime | None = None,
    period_label: str | None = None,
) -> dict:
    """The settings chart's model shape, from percent history.

    One value per exact provider instance per local calendar day: the day's
    WORST (minimum) remaining percent across that instance's lanes -- the
    number that answers "how squeezed did I get". Days with no sample carry
    the previous known value forward so the line stays readable; days before
    the first sample remain gaps.
    """
    return _percent_graph_rows(
        _parse_history_lines(history_text), days=days, provider_ids=provider_ids, now=now, period_label=period_label,
    )


def _percent_graph_rows(rows, *, days, provider_ids, now, period_label):
    current = now or datetime.now()
    day_keys = [
        (current - timedelta(days=offset)).date().isoformat()
        for offset in range(days - 1, -1, -1)
    ]
    label_stride = max(1, days // 6)
    labels = tuple(
        day[5:].replace("-", "/") if index % label_stride == 0 else ""
        for index, day in enumerate(day_keys)
    )
    worst_by_identity_day: dict[tuple[str, str], dict[str, float]] = {}
    for provider_id, source_instance_id, _lane_id, percent, epoch in rows:
        if provider_id not in provider_ids:
            continue
        try:
            day = datetime.fromtimestamp(epoch).date().isoformat()
        except (OverflowError, OSError, ValueError):
            continue
        identity = (provider_id, source_instance_id)
        per_day = worst_by_identity_day.setdefault(identity, {})
        existing = per_day.get(day)
        if existing is None or percent < existing:
            per_day[day] = percent
    series = []
    for provider_id in provider_ids:
        identities = sorted(
            (
                identity
                for identity in worst_by_identity_day
                if identity[0] == provider_id
            ),
            key=lambda identity: (identity[1] != "default", identity[1]),
        )
        for identity in identities:
            _provider_id, source_instance_id = identity
            per_day = worst_by_identity_day[identity]
            values: list[float] = []
            prior_day = max((day for day in per_day if day_keys and day < day_keys[0]), default=None)
            carried: float | None = per_day[prior_day] if prior_day is not None else None
            for day in day_keys:
                observed = per_day.get(day)
                if observed is not None:
                    carried = observed
                values.append(carried if carried is not None else -1.0)
            if all(value < 0.0 for value in values):
                continue
            # Days BEFORE the first sample stay negative: the chart renders
            # them as a gap. They used to be backfilled with the first known
            # reading, which drew a fabricated flat line across every day
            # before history began (noticeable on 90/365 ranges -- history
            # starts 2026-08-21).
            label = (
                provider_id
                if source_instance_id == "default"
                else f"{provider_id} · {source_instance_id}"
            )
            series.append(
                {
                    "provider_id": provider_id,
                    "source_instance_id": source_instance_id,
                    "identity": identity,
                    "label": label,
                    "values": tuple(values),
                }
            )
    return {
        "days": days,
        "period_label": period_label or f"Last {days} days",
        "metric": "percent",
        "labels": labels,
        "series": tuple(series),
        "scale_max": 100.0,
    }


@dataclass(frozen=True, slots=True)
class _PendingPercentWrite:
    records: tuple[dict, ...]
    retention_signature: tuple[tuple[str, str, int], ...] | None


def _controller_retention_projection(
    controller,
    explicit: ProviderInstanceRetentionProjection | None,
) -> ProviderInstanceRetentionProjection | None:
    if explicit is not None:
        if type(explicit) is not ProviderInstanceRetentionProjection:
            raise TypeError("expected ProviderInstanceRetentionProjection")
        return explicit
    direct = getattr(controller, "_jrbar_provider_instance_retention", None)
    if type(direct) is ProviderInstanceRetentionProjection:
        return direct
    policies = getattr(controller, "_jrbar_provider_instance_policies", None)
    projected = getattr(policies, "retention", None)
    return (
        projected
        if type(projected) is ProviderInstanceRetentionProjection
        else None
    )


def _is_live_reading(snapshot) -> bool:
    state = getattr(snapshot, "state", None)
    return state is None or getattr(state, "value", state) == "ready"


@dataclass(frozen=True, slots=True)
class _PercentBatchItem:
    path: Path
    records: tuple[dict, ...]
    retention: ProviderInstanceRetentionProjection | None
    epoch: float


def _write_percent_batch(items: tuple[_PercentBatchItem, ...]) -> tuple[int, ...]:
    first = items[0]
    if first.retention is None:
        count = append_percent_observations(first.path, [row for item in items for row in item.records])
    else:
        count = append_percent_observations(
            first.path, [row for item in items for row in item.records],
            retention_projection=first.retention,
            now_epoch=first.epoch, prune_existing=False,
        )
    if len(items) == 1:
        return (count,)
    return tuple(len(item.records) for item in items)


def record_state_observations(
    controller,
    snapshots,
    *,
    writer,
    retention_projection: ProviderInstanceRetentionProjection | None = None,
) -> bool | None:
    """Queue fresh usage percents on the shared serial persistence writer.

    The controller carries the last-recorded map so dedupe never rereads
    the file. A refused write does not advance that map, so the observation
    remains eligible for a later retry.
    """
    retention = _controller_retention_projection(controller, retention_projection)
    retention_by_identity = (
        _retention_by_identity(retention) if retention is not None else None
    )
    observations = [
        (
            snapshot.provider_id,
            getattr(snapshot, "source_instance_id", "default"),
            lane.lane_id,
            lane.remaining_percent,
        )
        for snapshot in snapshots
        # A stale snapshot carries numbers read earlier; stamping them now
        # would record an observation nobody made.
        if _is_live_reading(snapshot)
        for lane in snapshot.lanes
        if lane.remaining_percent is not None
        and (
            retention_by_identity is None
            or retention_by_identity.get(
                (
                    snapshot.provider_id,
                    getattr(snapshot, "source_instance_id", "default"),
                ),
                0,
            )
            > 0
        )
    ]
    signature = _retention_signature(retention) if retention is not None else None
    if not observations and signature is None:
        return None
    lock = getattr(controller, "_jrbar_percent_history_lock", None)
    if lock is None:
        lock = threading.Lock()
        controller._jrbar_percent_history_lock = lock
    with lock:
        committed = dict(
            getattr(controller, "_jrbar_percent_history_last", {})
        )
        pending = dict(
            getattr(controller, "_jrbar_percent_history_pending", {})
        )
        planned = dict(committed)
        for pending_write in pending.values():
            for record in pending_write.records:
                planned[
                    (
                        record["provider_id"],
                        record["source_instance_id"],
                        record["lane_id"],
                    )
                ] = (
                    record["remaining_percent"],
                    record["observed_at_epoch"],
                )
        pending_signatures = {
            pending_write.retention_signature for pending_write in pending.values()
        }
        committed_signature = getattr(
            controller,
            "_jrbar_percent_history_retention_signature",
            None,
        )
        observed_epoch = time.time()
        last_retention_epoch = getattr(
            controller, "_jrbar_percent_history_retention_epoch", 0.0
        )
        needs_retention = (
            signature is not None
            and (
                signature != committed_signature
                or observed_epoch - last_retention_epoch >= PERCENT_RECORD_MIN_SECONDS
            )
            and signature not in pending_signatures
        )
        fresh, _updated = filter_new_observations(
            planned,
            observations,
            now_epoch=observed_epoch,
        )
        if not fresh and not needs_retention:
            return None
        records = tuple(fresh)
        token = object()
        pending[token] = _PendingPercentWrite(records, signature)
        controller._jrbar_percent_history_pending = pending

    def _complete(receipt: PersistenceReceipt) -> None:
        with lock:
            current_pending = dict(
                getattr(controller, "_jrbar_percent_history_pending", {})
            )
            completed = current_pending.pop(token, None)
            if completed is None:
                return
            controller._jrbar_percent_history_pending = current_pending
            if receipt.outcome is PersistenceOutcome.SUCCEEDED:
                committed_now = dict(
                    getattr(controller, "_jrbar_percent_history_last", {})
                )
                if retention is not None:
                    retention_now = _retention_by_identity(retention)
                    committed_now = {
                        key: value
                        for key, value in committed_now.items()
                        if retention_now.get(key[:2], 0) > 0
                        and value[1]
                        >= observed_epoch - retention_now[key[:2]] * 86_400.0
                    }
                    if needs_retention:
                        controller._jrbar_percent_history_retention_signature = (
                            completed.retention_signature
                        )
                        controller._jrbar_percent_history_retention_epoch = observed_epoch
                for record in completed.records:
                    committed_now[
                        (
                            record["provider_id"],
                            record["source_instance_id"],
                            record["lane_id"],
                        )
                    ] = (
                        record["remaining_percent"],
                        record["observed_at_epoch"],
                    )
                controller._jrbar_percent_history_last = committed_now

    path = default_percent_history_path()

    def _persist() -> int:
        if retention is None:
            return append_percent_observations(path, list(records))
        return append_percent_observations(
            path,
            list(records),
            retention_projection=retention,
            now_epoch=observed_epoch,
            prune_existing=needs_retention,
        )

    operation = _persist
    if path.suffix == ".sqlite3" and not needs_retention:
        # Each row was recorded at its item's epoch. Keep groups within a
        # UTC day so the first item's cutoff cannot exclude any row eligible
        # under the same policy, even if the wall clock steps.
        operation = BatchablePersistenceOperation(
            (path, signature, int(observed_epoch // 86_400)),
            _PercentBatchItem(path, records, retention, observed_epoch),
            _write_percent_batch,
        )
    try:
        disposition = writer.submit(
            "usage-percent-history",
            operation,
            receipt_handler=_complete,
        )
    except Exception:
        with lock:
            current_pending = dict(
                getattr(controller, "_jrbar_percent_history_pending", {})
            )
            current_pending.pop(token, None)
            controller._jrbar_percent_history_pending = current_pending
        return False
    if disposition in {
        PersistenceDisposition.REFUSED_FULL,
        PersistenceDisposition.REFUSED_CLOSED,
    }:
        with lock:
            current_pending = dict(
                getattr(controller, "_jrbar_percent_history_pending", {})
            )
            current_pending.pop(token, None)
            controller._jrbar_percent_history_pending = current_pending
        return False
    return True


def shared_percent_graph_model(
    *,
    days: int,
    period_label: str,
    now: datetime | None = None,
) -> dict:
    """percent_graph_model over the default store, for the full registry.

    The full registry, not the curated token pair: percent is the one
    metric every provider can answer, and the curation default of
    ("claude", "codex") is exactly why the chart looked like a
    two-provider app. Providers with no history contribute no line.
    """
    from .provider_usage_platform import provider_descriptors

    path = default_percent_history_path()
    rows = None
    if path.suffix == ".sqlite3":
        from .percent_history_store import read_rows

        rows = read_rows(path)
        path = path.with_suffix(".jsonl")
    if rows is None:
        try:
            rows = _parse_history_lines(read_private_text(path, tighten=False))
        except FileNotFoundError:
            rows = []
    return _percent_graph_rows(
        rows,
        days=days,
        provider_ids=tuple(
            descriptor.provider_id for descriptor in provider_descriptors()
        ),
        now=now,
        period_label=period_label,
    )


__all__ = [
    "append_percent_observations",
    "default_percent_history_path",
    "filter_new_observations",
    "percent_graph_model",
    "shared_percent_graph_model",
]
