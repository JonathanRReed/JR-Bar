"""Usage window samples and the pace forecast behind ``usage.providers[].forecast``.

The provider usage store keeps one snapshot per provider: the latest
reading, no history. A pace needs history, so the daemon keeps a small
rolling buffer of ``(at, used_pct)`` per provider window here, persisted
to ``~/.local/state/jrbar/usage-samples.json`` so a restart does not
forget the last hour. The forecast is the CodexBar reading: a straight
line through the recent samples, where it crosses 100 %, and whether
that comes before the window's reset.

This is the only forecast. The app, the quota alert, the dashboard feed
and ``jrbar usage`` show what it says and never fit a line of their own.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from .state_paths import default_state_dir

SAMPLES_SCHEMA: Final = 1
SAMPLES_FILE_NAME: Final = "usage-samples.json"
#: Samples kept per provider window. At the usage refresh cadence (every
#: few minutes, plus a heartbeat) that is a few hours of history.
SAMPLE_LIMIT: Final = 48
#: A sample is kept when the percentage moved, or this long after the
#: last one so a quiet window still shows as "nothing burning".
HEARTBEAT_SECONDS: Final = 5 * 60
#: The fit runs over the samples of the last 90 minutes ...
LOOKBACK_SECONDS: Final = 90 * 60
#: ... and needs at least 30 minutes between its first and last sample.
MIN_SPAN_SECONDS: Final = 30 * 60
#: Below this many percent per hour nothing is burning.
IDLE_RATE_PCT_PER_HOUR: Final = 0.05
#: A window this full is exhausted, whatever the pace says.
EXHAUSTED_PCT: Final = 99.5
#: ``on`` pace: the projected exhaustion lands within this fraction of the
#: time left until the reset, either side of it.
ON_PACE_MARGIN: Final = 0.10
#: Windows kept. A hub account that went away leaves its windows behind; past
#: this the ones sampled longest ago go, so the file stays inside the read cap.
MAX_WINDOWS: Final = 200
#: Between saves of the buffer while samples keep arriving.
SAVE_INTERVAL_SECONDS: Final = 60.0
#: Heartbeats land every five minutes while the source delivers; a tail
#: older than this means the readings stopped, and a line fitted to stale
#: history is not a pace.
STALE_SAMPLE_SECONDS: Final = 15 * 60
#: A sample this far in the future means the clock moved backwards; it
#: poisons the fit, so it is dropped and the forecast is guarded.
FUTURE_TOLERANCE_SECONDS: Final = 60.0

PACE_AHEAD: Final = "ahead"
PACE_ON: Final = "on"
PACE_UNDER: Final = "under"
PACE_EXHAUSTED: Final = "exhausted"
#: The window is measured but the evidence cannot carry a pace. The
#: forecast is a real object, not a null: ``reason`` says exactly which
#: guard fired (T28).
PACE_GUARDED: Final = "guarded"
#: The recent pace would run the window out, but none of this Mac's agents
#: is working on it: it stays where it is until one starts.
PACE_HOLDING: Final = "holding"

GUARD_INSUFFICIENT_SAMPLES: Final = "insufficient_samples"
GUARD_INSUFFICIENT_SPAN: Final = "insufficient_span"
GUARD_RESET_BOUNDARY: Final = "reset_boundary"
GUARD_STALE_SAMPLES: Final = "stale_samples"
GUARD_CLOCK_REGRESSED: Final = "clock_regressed"


def default_usage_samples_path(home: Path | None = None) -> Path:
    return default_state_dir(home) / SAMPLES_FILE_NAME


@dataclass(frozen=True, slots=True)
class UsageSample:
    at: float
    used_pct: float


def _key(
    provider: str, window_id: str, instance: str | None = None,
    account_discriminator: str | None = None,
) -> str:
    # The default instance keeps the key older builds saved; any other
    # instance of the provider (a second account, a hub account) is its own
    # window, so two accounts never read as one window being reset.
    scope = provider if instance in (None, "", "default") else f"{provider}:{instance}"
    if account_discriminator:
        identity = json.dumps([instance or "default", account_discriminator], separators=(",", ":"))
        digest = hashlib.sha256(identity.encode()).hexdigest()
        scope = f"{provider}:account-v1-{digest}"
    return f"{scope}|{str(window_id).lower()}"


@dataclass(frozen=True, slots=True)
class _FitGuard:
    """Why a measured window has no pace (T28): the reason, how many
    samples were usable, and their spread. A forecast carries this
    instead of a number it cannot defend."""

    reason: str
    samples: int
    span_seconds: float


def _fit(
    samples: list[UsageSample], *, now: float, opened_at: float | None = None,
) -> tuple[float, int] | _FitGuard:
    recent = [sample for sample in samples if now - sample.at <= LOOKBACK_SECONDS]
    saw_reset = False
    if opened_at is not None:
        # Spending from the window before this one, seen across a reset the
        # Mac slept through. An empty window's readings are kept: some
        # providers open one only at its first use.
        current = [s for s in recent if s.at >= opened_at or s.used_pct <= 1.0]
        saw_reset = len(current) != len(recent)
        recent = current
    # A clock jump backwards leaves future-dated samples: dropping them is
    # honest, and when that empties the window the guard says why.
    clock_regressed = False
    usable = [sample for sample in recent if sample.at <= now + FUTURE_TOLERANCE_SECONDS]
    if len(usable) != len(recent):
        clock_regressed = True
        recent = usable
    for index in range(len(recent) - 1, 0, -1):
        if recent[index].used_pct < recent[index - 1].used_pct - 1.0:
            recent = recent[index:]
            saw_reset = True
            break
    if not recent:
        return _FitGuard(
            GUARD_CLOCK_REGRESSED if clock_regressed else GUARD_INSUFFICIENT_SAMPLES,
            0,
            0.0,
        )
    if now - recent[-1].at > STALE_SAMPLE_SECONDS:
        return _FitGuard(GUARD_STALE_SAMPLES, len(recent), recent[-1].at - recent[0].at)
    if len(recent) < 2:
        return _FitGuard(
            # A reset just truncated the history: the honest reason is the
            # boundary, not a generic sample shortage.
            GUARD_RESET_BOUNDARY if saw_reset else (
                GUARD_CLOCK_REGRESSED if clock_regressed else GUARD_INSUFFICIENT_SAMPLES
            ),
            len(recent),
            0.0,
        )
    span = recent[-1].at - recent[0].at
    if span < MIN_SPAN_SECONDS:
        return _FitGuard(
            GUARD_RESET_BOUNDARY if saw_reset else GUARD_INSUFFICIENT_SPAN,
            len(recent),
            span,
        )
    mean_t = sum(sample.at for sample in recent) / len(recent)
    mean_p = sum(sample.used_pct for sample in recent) / len(recent)
    numerator = sum((sample.at - mean_t) * (sample.used_pct - mean_p) for sample in recent)
    denominator = sum((sample.at - mean_t) ** 2 for sample in recent)
    if denominator <= 0:
        return _FitGuard(GUARD_INSUFFICIENT_SPAN, len(recent), span)
    return max(0.0, numerator / denominator * 3600.0), len(recent)


def linear_rate(samples: list[UsageSample], *, now: float) -> tuple[float, int] | None:
    """Percent per hour from a least-squares line through the samples of
    the last ``LOOKBACK_SECONDS``, after the last reset (a drop of more
    than a point). None with less than ``MIN_SPAN_SECONDS`` of spread.
    Returns ``(rate, samples_used)``; the rate is never negative."""
    fit = _fit(samples, now=now)
    return fit if isinstance(fit, tuple) else None


def forecast_window(
    samples: list[UsageSample],
    *,
    window_id: str | None,
    used_pct: float | None,
    resets_at: float | None,
    now: float,
    opened_at: float | None = None,
    working: int | None = None,
    live: bool = True,
) -> dict[str, Any] | None:
    """The ``forecast`` block for one window, or None when it has no
    reading or its reset has passed.

    ``exhausts_at`` is a date only when the window runs out before its
    reset, so a reader shows it without judging it again.

    ``pace``: ``exhausted`` at or above 99.5 % used; ``under`` when
    nothing is burning or the reset comes first by a clear margin; ``on``
    when the projected exhaustion lands within 10 % of the time left
    until the reset; ``ahead`` when it comes before that. Without a
    known reset, a window heading for 100 % is ``ahead``. ``holding``
    replaces a run-out while ``working``, the agents spending this window
    here, is zero; None means nobody counted. ``live`` is False for a
    retained reading, which carries no pace.
    """
    if used_pct is None or (resets_at is not None and resets_at <= now):
        return None
    used = max(0.0, min(100.0, float(used_pct)))
    base: dict[str, Any] = {
        "window_id": window_id,
        "remaining_pct": round(100.0 - used, 1),
        "exhausts_at": None,
        "pace": None,
        "rate_pct_per_hour": None,
        "samples": 0,
        "reason": None,
    }
    if working is not None:
        base["working"] = working
    if not live:
        return {**base, "pace": PACE_GUARDED, "reason": GUARD_STALE_SAMPLES, "span_seconds": 0.0}
    if used >= EXHAUSTED_PCT:
        return {**base, "exhausts_at": _to_the_minute(now), "pace": PACE_EXHAUSTED}
    fit = _fit(samples, now=now, opened_at=opened_at)
    if isinstance(fit, _FitGuard):
        # T28: a measured window whose evidence cannot carry a pace is a
        # guarded forecast with the reason, never a fabricated date.
        return {
            **base,
            "pace": PACE_GUARDED,
            "reason": fit.reason,
            "samples": fit.samples,
            "span_seconds": round(fit.span_seconds, 1),
        }
    rate, used_samples = fit
    base["rate_pct_per_hour"] = round(rate, 3)
    base["samples"] = used_samples
    if rate <= IDLE_RATE_PCT_PER_HOUR:
        return {**base, "pace": PACE_UNDER}
    exhausts_at = now + (100.0 - used) / rate * 3600.0
    if resets_at is None:
        pace = PACE_AHEAD
    else:
        margin = ON_PACE_MARGIN * max(0.0, float(resets_at) - now)
        if exhausts_at < float(resets_at) - margin:
            pace = PACE_AHEAD
        elif exhausts_at <= float(resets_at) + margin:
            pace = PACE_ON
        else:
            pace = PACE_UNDER
    if resets_at is not None and exhausts_at >= float(resets_at):
        return {**base, "pace": pace}
    if working == 0:
        return {**base, "pace": PACE_HOLDING}
    return {**base, "exhausts_at": _to_the_minute(exhausts_at), "pace": pace}


def _to_the_minute(epoch_seconds: float) -> float:
    """The line through the samples slides ``exhausts_at`` forward with
    every build; to the minute, it changes at most once a minute."""
    return float(round(float(epoch_seconds) / 60.0) * 60)


class UsageSampleBuffer:
    """Per provider window, the last ``SAMPLE_LIMIT`` observations."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._table: dict[str, list[UsageSample]] = {}
        self._dirty = False
        self._saved_at = 0.0

    def record(
        self,
        provider: str,
        window_id: str,
        used_pct: float,
        *,
        at: float,
        instance: str | None = None,
        account_discriminator: str | None = None,
    ) -> bool:
        key = _key(provider, window_id, instance, account_discriminator)
        samples = self._table.setdefault(key, [])
        used = max(0.0, min(100.0, float(used_pct)))
        if samples:
            last = samples[-1]
            if at < last.at:
                return False
            if last.used_pct == used and at - last.at < HEARTBEAT_SECONDS:
                return False
        samples.append(UsageSample(at=float(at), used_pct=used))
        if len(samples) > SAMPLE_LIMIT:
            del samples[: len(samples) - SAMPLE_LIMIT]
        if len(self._table) > MAX_WINDOWS:
            self._drop_oldest_windows()
        self._dirty = True
        return True

    def _drop_oldest_windows(self) -> None:
        """Forget the windows nothing has sampled for the longest."""
        ranked = sorted(
            self._table,
            key=lambda key: self._table[key][-1].at if self._table[key] else float("-inf"),
        )
        for key in ranked[: len(self._table) - MAX_WINDOWS]:
            del self._table[key]

    def record_state(self, usage_state: object, *, now: float) -> int:
        """Every lane of every live snapshot in a ``ProviderUsageState``.

        Only a ``ready`` snapshot is a reading taken now. A stale one carries
        numbers read earlier, and sampling them at ``now`` would make a window
        that stopped answering look like one that is quietly holding still.
        """
        recorded = 0
        for snapshot in getattr(usage_state, "snapshots", ()) or ():
            provider = getattr(snapshot, "provider_id", None)
            if not isinstance(provider, str):
                continue
            state = getattr(snapshot, "state", None)
            if state is not None and getattr(state, "value", state) != "ready":
                continue
            instance = getattr(snapshot, "source_instance_id", None)
            account = getattr(snapshot, "account_discriminator", None)
            for lane in getattr(snapshot, "lanes", ()) or ():
                lane_id = getattr(lane, "lane_id", None)
                remaining = getattr(lane, "remaining_percent", None)
                if not isinstance(lane_id, str) or remaining is None:
                    continue
                try:
                    used = 100.0 - float(remaining)
                except (TypeError, ValueError):
                    continue
                if self.record(provider, lane_id, used, at=now, instance=instance,
                               account_discriminator=account):
                    recorded += 1
        return recorded

    def samples(
        self, provider: str, window_id: str, instance: str | None = None,
        *, account_discriminator: str | None = None,
    ) -> list[UsageSample]:
        return list(self._table.get(_key(provider, window_id, instance, account_discriminator), ()))

    def forecast(
        self,
        snapshot: object,
        lane: object,
        *,
        now: float,
        working: Mapping[str, int] | None = None,
        live: bool = True,
        as_of: float | None = None,
    ) -> dict[str, Any] | None:
        """One lane's forecast at ``now``, or what it was at ``as_of``.

        ``working`` counts this Mac's working agents by provider. A hub
        account is spent by whoever uses the proxy, so they never hold it.
        """
        from .provider_usage_platform import lane_window_minutes

        provider = getattr(snapshot, "provider_id", "unknown")
        instance = getattr(snapshot, "source_instance_id", None)
        window_id = getattr(lane, "lane_id", None)
        remaining = getattr(lane, "remaining_percent", None)
        resets_at = getattr(lane, "reset_at", None)
        minutes = lane_window_minutes(lane)
        samples = self.samples(
            provider, window_id, instance,
            account_discriminator=getattr(snapshot, "account_discriminator", None),
        ) if window_id else []
        if as_of is not None:
            samples = [sample for sample in samples if sample.at <= as_of]
            now = as_of
        count = None if working is None or str(instance or "").startswith("cliproxy:") else working.get(provider, 0)
        return forecast_window(
            samples,
            window_id=window_id,
            used_pct=None if remaining is None else round(100.0 - float(remaining), 1),
            resets_at=resets_at,
            now=now,
            opened_at=resets_at - minutes * 60.0 if resets_at is not None and minutes is not None else None,
            working=count,
            live=live,
        )

    @property
    def is_empty(self) -> bool:
        return not any(self._table.values())

    def to_document(self) -> dict[str, Any]:
        return {
            "schema": SAMPLES_SCHEMA,
            "windows": {
                key: [[round(sample.at, 1), round(sample.used_pct, 2)] for sample in samples]
                for key, samples in sorted(self._table.items())
                if samples
            },
        }

    @classmethod
    def from_document(cls, document: object, *, path: Path | None = None) -> UsageSampleBuffer:
        buffer = cls(path)
        windows = document.get("windows") if isinstance(document, dict) else None
        if isinstance(document, dict) and document.get("schema") == SAMPLES_SCHEMA and isinstance(windows, dict):
            for key, rows in windows.items():
                if not isinstance(key, str) or "|" not in key or not isinstance(rows, list):
                    continue
                samples: list[UsageSample] = []
                for row in rows[-SAMPLE_LIMIT:]:
                    try:
                        at, used = float(row[0]), float(row[1])
                    except (TypeError, ValueError, IndexError, KeyError):
                        continue
                    if not (math.isfinite(at) and math.isfinite(used)):
                        continue
                    if samples and at < samples[-1].at:
                        continue
                    samples.append(UsageSample(at=at, used_pct=max(0.0, min(100.0, used))))
                if samples:
                    buffer._table[key] = samples
        return buffer

    @classmethod
    def load(cls, path: Path | None = None) -> UsageSampleBuffer:
        target = path if path is not None else default_usage_samples_path()
        try:
            from .private_io import read_private_text

            document = json.loads(read_private_text(target, max_bytes=256 * 1024))
        except (OSError, UnicodeError, ValueError, RecursionError):
            return cls(target)
        buffer = cls.from_document(document, path=target)
        if len(buffer._table) > MAX_WINDOWS:
            buffer._drop_oldest_windows()
        return buffer

    def save(self, *, now: float | None = None) -> bool:
        if self.path is None:
            return False
        from .private_io import atomic_private_write

        atomic_private_write(
            self.path, json.dumps(self.to_document(), separators=(",", ":")) + "\n",
            reuse_snapshot_blocks=True,
        )
        self._dirty = False
        self._saved_at = time.monotonic() if now is None else now
        return True

    def save_if_due(self, *, now: float | None = None) -> bool:
        """Save when something changed and the last save is old enough."""
        current = time.monotonic() if now is None else now
        if not self._dirty or current - self._saved_at < SAVE_INTERVAL_SECONDS:
            return False
        return self.save(now=current)


__all__ = [
    "EXHAUSTED_PCT",
    "FUTURE_TOLERANCE_SECONDS",
    "GUARD_CLOCK_REGRESSED",
    "GUARD_INSUFFICIENT_SAMPLES",
    "GUARD_INSUFFICIENT_SPAN",
    "GUARD_RESET_BOUNDARY",
    "GUARD_STALE_SAMPLES",
    "HEARTBEAT_SECONDS",
    "IDLE_RATE_PCT_PER_HOUR",
    "LOOKBACK_SECONDS",
    "MAX_WINDOWS",
    "MIN_SPAN_SECONDS",
    "ON_PACE_MARGIN",
    "PACE_AHEAD",
    "PACE_EXHAUSTED",
    "PACE_GUARDED",
    "PACE_HOLDING",
    "PACE_ON",
    "PACE_UNDER",
    "SAMPLE_LIMIT",
    "STALE_SAMPLE_SECONDS",
    "UsageSample",
    "UsageSampleBuffer",
    "default_usage_samples_path",
    "forecast_window",
    "linear_rate",
]
