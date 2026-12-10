"""Strict private persistence for the bounded recent-activity ledger.

Deliberately NOT a delivery ledger, and the reasoning is worth keeping:

``delivery_ledger`` (deleted 2026-08-26; production never constructed one)
answered "have we already delivered this cue?" -- write-once dedup state
whose whole value was that it was never trimmed by time, because evicting an
old receipt makes a stale notification fire again. This ledger is the
opposite: a bounded display feed that MUST evict by age. If a delivery
ledger ever returns, it stays a separate document for exactly that reason.

This ledger answers "what did I miss?". It is a time-ordered display feed
that MUST be trimmed by time, that must carry the session's display name to
be readable at all, and that has no transitions -- an entry is an immutable
historical fact. Putting both in one document means one of them trims the
other: dropping the oldest row to make room for a new completion would
silently re-arm a notification that had already fired.

So: a separate document, the same disciplines -- exact-field strict decode,
typed restore health, ``atomic_private_write``, and a hard byte cap.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from .activity_ledger import (
    MAX_ACTIVITY_ENTRIES,
    MAX_ACTIVITY_LEDGER_BYTES,
    ActivityEntry,
    ActivityKind,
    ActivityLedger,
    ActivityRestoreHealth,
    ActivityValidationError,
    activity_entry_to_payload,
    bounded_activity_entries,
)
from .private_io import atomic_private_write, decode_strict_json, read_private_text
from .provider_ids import is_retired_provider
from .providers import default_state_dir

ACTIVITY_LEDGER_NAME: Final = "activity-ledger.json"
# Version 2 adds ``duration_seconds`` to every entry. A version-1 document
# still loads -- its rows simply carry no measured span -- while anything
# newer is refused as unsupported rather than guessed at.
_STORE_VERSION: Final = 2
_MAX_STORE_BYTES: Final = MAX_ACTIVITY_LEDGER_BYTES
_DOCUMENT_FIELDS: Final = frozenset({"entries", "last_seen_epoch", "version"})
_ENTRY_FIELDS_V1: Final = frozenset(
    {"detail", "kind", "label", "occurred_at_epoch", "provider", "subject_id"}
)
_ENTRY_FIELDS: Final = _ENTRY_FIELDS_V1 | {"duration_seconds"}


class _CorruptActivityStore(ValueError):
    pass


class _UnsupportedActivityStore(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ActivityLedgerRestore:
    ledger: ActivityLedger
    health: ActivityRestoreHealth

    def __post_init__(self) -> None:
        if not (
            type(self.ledger) is ActivityLedger
            and type(self.health) is ActivityRestoreHealth
        ):
            raise ActivityValidationError("invalid activity ledger restore")


def default_activity_ledger_path(home: Path | None = None) -> Path:
    return default_state_dir(home) / ACTIVITY_LEDGER_NAME


def load_activity_ledger(path: Path) -> ActivityLedgerRestore:
    """Load the ledger, returning typed degraded health instead of raising.

    A ledger that cannot be read must never take the status bar with it: the
    worst honest outcome is an empty "Since you left" section, and that is
    what every failure path here produces.
    """
    try:
        raw = read_private_text(Path(path), max_bytes=_MAX_STORE_BYTES)
        document = decode_strict_json(raw, _CorruptActivityStore)
        ledger = _ledger_from_document(document)
    except FileNotFoundError:
        return _degraded_restore(ActivityRestoreHealth.MISSING)
    except _UnsupportedActivityStore:
        return _degraded_restore(ActivityRestoreHealth.UNSUPPORTED)
    except OSError:
        return _degraded_restore(ActivityRestoreHealth.UNAVAILABLE)
    except (OverflowError, RecursionError, TypeError, UnicodeError, ValueError):
        return _degraded_restore(ActivityRestoreHealth.CORRUPT)
    return ActivityLedgerRestore(ledger, ActivityRestoreHealth.HEALTHY)


def save_activity_ledger(path: Path, ledger: ActivityLedger) -> None:
    """Atomically save one bounded activity document.

    The entry bound is re-applied here rather than trusted: this is the last
    place before bytes hit the disk, and a caller that hand-built a ledger
    must not be able to write a file the loader would then reject as corrupt.
    """
    if type(ledger) is not ActivityLedger:
        raise ActivityValidationError("invalid activity ledger")
    bounded = ActivityLedger(
        bounded_activity_entries(ledger.entries),
        ledger.last_seen_epoch,
    )
    encoded = _encode_document(bounded)
    if len(encoded.encode("utf-8")) > _MAX_STORE_BYTES:
        # Unreachable while bounded_activity_entries holds, so it is an
        # assertion about that invariant rather than a runtime path: refuse
        # rather than write a file the loader will call corrupt.
        raise ActivityValidationError("activity ledger store exceeds maximum size")
    # Small, and the only record of what the person has seen: flush to the drive.
    atomic_private_write(Path(path), encoded, full_sync=True)


def _encode_document(ledger: ActivityLedger) -> str:
    document = {
        "version": _STORE_VERSION,
        "last_seen_epoch": float(ledger.last_seen_epoch),
        "entries": [activity_entry_to_payload(entry, include_private_identity=True) for entry in ledger.entries],
    }
    return (
        json.dumps(
            document,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        + "\n"
    )


def _degraded_restore(health: ActivityRestoreHealth) -> ActivityLedgerRestore:
    return ActivityLedgerRestore(ActivityLedger(), health)


def _has_exact_fields(value: object, fields: frozenset[str]) -> bool:
    return type(value) is dict and frozenset(value) == fields


def _ledger_from_document(document: object) -> ActivityLedger:
    if not _has_exact_fields(document, _DOCUMENT_FIELDS):
        raise _CorruptActivityStore
    version = document["version"]
    if type(version) is not int:
        raise _CorruptActivityStore
    if version not in (1, _STORE_VERSION):
        raise _UnsupportedActivityStore
    entry_fields = _ENTRY_FIELDS if version == _STORE_VERSION else _ENTRY_FIELDS_V1
    entries = document["entries"]
    if type(entries) is not list or len(entries) > MAX_ACTIVITY_ENTRIES:
        raise _CorruptActivityStore
    last_seen = document["last_seen_epoch"]
    if type(last_seen) not in {int, float} or isinstance(last_seen, bool):
        raise _CorruptActivityStore
    try:
        return ActivityLedger(
            tuple(
                _entry_from_payload(item, entry_fields)
                for item in entries
                if not (type(item) is dict and is_retired_provider(item.get("provider")))
            ),
            float(last_seen),
        )
    except (TypeError, ValueError) as error:
        raise _CorruptActivityStore from error


def _entry_from_payload(payload: object, fields: frozenset[str]) -> ActivityEntry:
    optional = {"source_instance_id", "instance_label", "completion_id"}
    if not (type(payload) is dict and fields <= frozenset(payload)
            and frozenset(payload) <= fields | optional):
        raise _CorruptActivityStore
    kind = payload["kind"]
    subject_id = payload["subject_id"]
    detail = payload["detail"]
    # Older documents never wrote the field; a missing span backfills to
    # None, which the protocol already renders as "no measured duration".
    duration = payload.get("duration_seconds")
    if not (
        type(kind) is str
        and (subject_id is None or type(subject_id) is str)
        and (detail is None or type(detail) is str)
        and (
            duration is None
            or (type(duration) in {int, float} and not isinstance(duration, bool))
        )
    ):
        raise _CorruptActivityStore
    return ActivityEntry(
        ActivityKind(kind),
        payload["occurred_at_epoch"],
        payload["label"],
        payload["provider"],
        subject_id,
        detail,
        duration,
        source_instance_id=payload.get("source_instance_id"),
        instance_label=payload.get("instance_label"),
        completion_id=payload.get("completion_id"),
    )


__all__ = [
    "ACTIVITY_LEDGER_NAME",
    "ActivityLedgerRestore",
    "default_activity_ledger_path",
    "load_activity_ledger",
    "save_activity_ledger",
]
