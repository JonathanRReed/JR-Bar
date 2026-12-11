"""Owner-private persistence for native provider usage snapshots."""

from __future__ import annotations

import fcntl
import json
import math
import os
from pathlib import Path

from .provider_usage_platform import (
    DEFAULT_SOURCE_INSTANCE_ID,
    ProviderSourceState,
    ProviderUsageSnapshot,
    UsageLane,
    is_invented_antigravity_reading,
)
from .provider_usage_runtime import ProviderUsageState

PROVIDER_USAGE_STORE_SCHEMA_VERSION = 3
MAX_STORE_BYTES = 2 * 1024 * 1024
#: Snapshots read back from the file: every provider, every configured
#: instance and the hub's accounts (``cliproxy_hub.MAX_ACCOUNTS``), with room
#: to spare. The file's byte budget is what really bounds a save.
MAX_RESTORED_SNAPSHOTS = 64


def default_provider_usage_state_path(home: Path | None = None) -> Path:
    base = Path.home() if home is None else Path(home)
    return base / ".local" / "state" / "jrbar" / "provider-usage.json"


def _lane_document(lane: UsageLane) -> dict[str, object]:
    return {
        "provider_id": lane.provider_id,
        "lane_id": lane.lane_id,
        "label": lane.label,
        "remaining_percent": lane.remaining_percent,
        "reset_at": lane.reset_at,
        "scope": lane.scope,
        "model": lane.model,
        "feature": lane.feature,
        "bindable": lane.bindable,
        "source_id": lane.source_id,
        # Optional on read: an older file or peer has no window, and an
        # older reader ignores the key.
        **({"window_minutes": lane.window_minutes} if lane.window_minutes is not None else {}),
    }


def _snapshot_document(snapshot: ProviderUsageSnapshot) -> dict[str, object]:
    return {
        "provider_id": snapshot.provider_id,
        "account_label": snapshot.account_label,
        "account_plan": snapshot.account_plan,
        "observed_at": snapshot.observed_at,
        "state": snapshot.state.value,
        "reason_code": snapshot.reason_code,
        "action_label": snapshot.action_label,
        "lanes": [_lane_document(lane) for lane in snapshot.lanes],
        "input_tokens": snapshot.input_tokens,
        "cached_input_tokens": snapshot.cached_input_tokens,
        "output_tokens": snapshot.output_tokens,
        "model_count": snapshot.model_count,
        "estimated_cost_usd": snapshot.estimated_cost_usd,
        "cache_savings_usd": snapshot.cache_savings_usd,
        "credits_remaining": snapshot.credits_remaining,
        "incident": snapshot.incident,
        "source_instance_id": snapshot.source_instance_id,
        "reset_credits": snapshot.reset_credits,
        "account_discriminator": snapshot.account_discriminator,
        # Optional on read and not a schema bump: a file with no key loads as
        # "read at observed_at", and an older build ignores the key.
        "read_at": snapshot.read_at,
        "token_history_state": snapshot.token_history_state,
    }


def _read_document(target: Path) -> dict:
    from .private_io import read_private_text

    document = json.loads(read_private_text(target, max_bytes=MAX_STORE_BYTES))
    return document if isinstance(document, dict) else {}


def save_provider_usage_state(
    state: ProviderUsageState,
    path: Path | None = None,
) -> Path:
    if type(state) is not ProviderUsageState:
        raise ValueError("invalid provider usage state")
    if state.refreshing:
        raise ValueError("refreshing provider usage state cannot be persisted")
    document = {
        "schema_version": PROVIDER_USAGE_STORE_SCHEMA_VERSION,
        "refreshed_at": state.refreshed_at,
        "next_refresh_at": state.next_refresh_at,
        "snapshots": [_snapshot_document(snapshot) for snapshot in state.snapshots],
    }
    text = json.dumps(document, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    if len(text.encode("utf-8")) > MAX_STORE_BYTES:
        raise ValueError("provider usage state exceeds storage budget")
    target = default_provider_usage_state_path() if path is None else Path(path)
    from .private_io import atomic_private_write

    lock_fd = None
    try:
        if target.parent.is_dir():
            lock_fd = os.open(target.parent, os.O_RDONLY)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
    except OSError:
        if lock_fd is not None:
            os.close(lock_fd)
            lock_fd = None
    try:
        try:
            stored_version = _read_document(target).get("schema_version")
        except (FileNotFoundError, UnicodeError, ValueError, RecursionError):
            stored_version = None
        if type(stored_version) is int and stored_version > PROVIDER_USAGE_STORE_SCHEMA_VERSION:
            return target
        atomic_private_write(target, text)
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)
    return target


def _lane(value: object) -> UsageLane | None:
    if not isinstance(value, dict):
        return None
    try:
        return UsageLane(
            provider_id=value.get("provider_id"),
            lane_id=value.get("lane_id"),
            label=value.get("label"),
            remaining_percent=value.get("remaining_percent"),
            reset_at=value.get("reset_at"),
            scope=value.get("scope"),
            model=value.get("model"),
            feature=value.get("feature"),
            bindable=value.get("bindable"),
            source_id=value.get("source_id"),
            window_minutes=value.get("window_minutes"),
        )
    except (OverflowError, TypeError, ValueError):
        return None


def _snapshot(value: object) -> ProviderUsageSnapshot | None:
    if not isinstance(value, dict):
        return None
    raw_lanes = value.get("lanes")
    lanes = []
    if isinstance(raw_lanes, list):
        for raw_lane in raw_lanes[:64]:
            lane = _lane(raw_lane)
            if lane is not None:
                lanes.append(lane)
    try:
        state = ProviderSourceState(value.get("state"))
        label = value.get("account_label")
        legacy_id = value.get("account_id")
        legacy_codex = value.get("provider_id") == "codex" and isinstance(legacy_id, str) and bool(legacy_id)
        if legacy_codex:
            if label == legacy_id:
                label = None
            # Older snapshots could assign indexed windows to the wrong account.
            lanes = []
            state = ProviderSourceState.UNAVAILABLE
        return ProviderUsageSnapshot(
            provider_id=value.get("provider_id"),
            account_label=label,
            account_plan=value.get("account_plan"),
            observed_at=value.get("observed_at"),
            state=state,
            reason_code="waiting_for_first_reading" if legacy_codex else value.get("reason_code"),
            action_label="Retry" if legacy_codex else value.get("action_label"),
            lanes=tuple(lanes),
            input_tokens=value.get("input_tokens", 0),
            cached_input_tokens=value.get("cached_input_tokens", 0),
            output_tokens=value.get("output_tokens", 0),
            model_count=value.get("model_count", 0),
            estimated_cost_usd=value.get("estimated_cost_usd"),
            cache_savings_usd=value.get("cache_savings_usd"),
            credits_remaining=value.get("credits_remaining"),
            incident=value.get("incident"),
            source_instance_id=value.get("source_instance_id", DEFAULT_SOURCE_INSTANCE_ID),
            reset_credits=None if legacy_codex else _reset_credits(value.get("reset_credits")),
            account_discriminator=value.get("account_discriminator"),
            read_at=_read_at(value.get("read_at")),
            token_history_state=value.get("token_history_state"),
        )
    except (OverflowError, TypeError, ValueError):
        return None


def _reset_credits(value: object) -> int | None:
    """An older file has no count, and a bad one is dropped, never fatal."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10_000:
        return value
    return None


def _read_at(value: object) -> float | None:
    """An older file has no read time, and a bad one is dropped, never fatal."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number >= 0.0 else None


def load_provider_usage_state(
    path: Path | None = None,
) -> ProviderUsageState:
    target = default_provider_usage_state_path() if path is None else Path(path)
    try:
        document = _read_document(target)
    except (FileNotFoundError, OSError, UnicodeError, ValueError, RecursionError):
        return ProviderUsageState((), None, None, False)
    version = document.get("schema_version")
    if type(version) is not int or version < 1:
        return ProviderUsageState((), None, None, False)
    snapshots = []
    purged = False
    raw_snapshots = document.get("snapshots")
    if isinstance(raw_snapshots, list):
        for raw_snapshot in raw_snapshots[:MAX_RESTORED_SNAPSHOTS]:
            snapshot = _snapshot(raw_snapshot)
            if snapshot is not None and is_invented_antigravity_reading(snapshot):
                # Every reader of the saved file drops it here, not only the
                # daemon on restore: the CLIs, the sync and the endpoint read
                # the file without the daemon and would show or send it until
                # the daemon next saved.
                purged = True
                continue
            if snapshot is not None and snapshot.identity not in {
                existing.identity for existing in snapshots
            }:
                snapshots.append(snapshot)
    refreshed_at = _read_at(document.get("refreshed_at"))
    next_refresh_at = _read_at(document.get("next_refresh_at"))
    return ProviderUsageState(
        tuple(snapshots),
        refreshed_at,
        # A dropped reading is a gap the next refresh should fill, not wait out.
        None if purged else next_refresh_at,
        False,
    )


__all__ = [
    "MAX_STORE_BYTES",
    "PROVIDER_USAGE_STORE_SCHEMA_VERSION",
    "default_provider_usage_state_path",
    "load_provider_usage_state",
    "save_provider_usage_state",
]
