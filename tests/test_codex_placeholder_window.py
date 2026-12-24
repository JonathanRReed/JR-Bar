"""Codex answers "0% used" for a window nobody has started.

Until the first turn there is no window to report, so Codex sends 0% with a
reset one whole window from now. That is a placeholder, not a reading: the
card says there is no reading yet, or keeps the last one marked stale, and
nothing that acts on quota may use the made-up number.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from jrbar.provider_usage_parsers import parse_codex_usage
from jrbar.provider_usage_platform import (
    CODEX_PLACEHOLDER_REASON,
    ProviderSourceState,
    most_constrained_lane,
    without_codex_placeholder,
)
from jrbar.provider_usage_qol import detect_reset_events
from jrbar.provider_usage_runtime import (
    LOCAL_ACCOUNT_PROBES,
    ProviderUsageService,
    ProviderUsageState,
)
from jrbar.provider_usage_settings import default_provider_usage_settings

T0 = 1_790_000_000.0
HOUR = 3600.0
FIVE_HOURS = 5 * HOUR
WEEK = 7 * 24 * HOUR


@pytest.fixture(autouse=True)
def fake_keychain_fingerprint(monkeypatch):
    monkeypatch.setattr("jrbar.provider_reconnect.keychain_fingerprint", lambda *a, **kw: ())


def window(label, used, reset_at, seconds):
    return {
        "label": label,
        "used_percent": used,
        "window_minutes": seconds / 60,
        "resets_at": reset_at,
        "source_id": "codex-app-server",
    }


def reading(now, *windows):
    return replace(
        parse_codex_usage(windows=windows, observed_at=now),
        account_discriminator="codex-account-fixture",
    )


class Codex:
    """The usage service with one scripted Codex source and a hand clock."""

    def __init__(self, tmp_path, *, restored=None, source_instance_id="default"):
        self.now = T0
        self.windows = ()
        self.instance = source_instance_id
        settings = default_provider_usage_settings()
        hub = source_instance_id != "default"
        self.service = ProviderUsageService(
            settings_loader=lambda: settings,
            collectors={} if hub else {"codex": lambda *_args: self._answer()},
            extra_source=(lambda _now, *, force: (self._answer(),)) if hub else None,
            credentials=object(),
            home=tmp_path,
            clock=lambda: self.now,
            state_loader=None if restored is None else lambda: restored,
            incident_lookup=lambda *_args: None,
        )

    def _answer(self):
        return replace(reading(self.now, *self.windows), source_instance_id=self.instance)

    def read(self, now, *windows):
        self.now, self.windows = now, windows
        state = self.service.refresh_now(force=True)
        return next(
            item for item in state.snapshots
            if item.identity == ("codex", self.instance)
        )


def remaining(snapshot):
    return {lane.lane_id: lane.remaining_percent for lane in snapshot.lanes}


@pytest.fixture(params=["default", "cliproxy-fixture"])
def codex(request, tmp_path):
    source = Codex(tmp_path, source_instance_id=request.param)
    yield source
    source.service.close()


def test_a_window_nobody_started_is_not_known_yet(codex) -> None:
    shown = codex.read(
        T0,
        window("primary", 0, T0 + FIVE_HOURS, FIVE_HOURS),
        window("secondary", 40, T0 + 2 * 24 * HOUR, WEEK),
    )
    assert shown.state is ProviderSourceState.READY
    assert remaining(shown) == {"five-hour": None, "weekly": 60.0}
    # The lights and the forecast bind to the tightest measured lane.
    assert most_constrained_lane(shown).lane_id == "weekly"

    # The placeholder's reset slides along with the clock and stays unknown.
    later = codex.read(
        T0 + HOUR,
        window("primary", 0, T0 + HOUR + FIVE_HOURS - 30, FIVE_HOURS),
        window("secondary", 40, T0 + 2 * 24 * HOUR, WEEK),
    )
    assert remaining(later)["five-hour"] is None


def test_a_real_zero_percent_is_still_zero_percent(codex) -> None:
    # This window has a start: its reset does not move away with the clock.
    shown = codex.read(T0, window("primary", 0, T0 + FIVE_HOURS - 600, FIVE_HOURS))
    assert remaining(shown) == {"five-hour": 100.0}
    assert shown.state is ProviderSourceState.READY


def test_the_last_reading_stays_and_is_marked_stale(codex) -> None:
    codex.read(
        T0,
        window("primary", 70, T0 + 3 * HOUR, FIVE_HOURS),
        window("secondary", 40, T0 + 2 * 24 * HOUR, WEEK),
    )
    shown = codex.read(
        T0 + 600,
        window("primary", 0, T0 + 600 + FIVE_HOURS, FIVE_HOURS),
        window("secondary", 41, T0 + 2 * 24 * HOUR, WEEK),
    )
    assert shown.state is ProviderSourceState.STALE
    assert shown.reason_code == CODEX_PLACEHOLDER_REASON
    assert remaining(shown) == {"five-hour": 30.0, "weekly": 59.0}
    assert shown.effective_read_at == T0

    # The next stated number is a reading again.
    back = codex.read(T0 + 1200, window("primary", 71, T0 + 3 * HOUR, FIVE_HOURS))
    assert back.state is ProviderSourceState.READY
    assert remaining(back) == {"five-hour": 29.0}


def test_a_window_that_ran_out_its_time_really_is_empty(codex) -> None:
    codex.read(T0, window("primary", 70, T0 + HOUR, FIVE_HOURS))
    for now in (T0 + HOUR + 60, T0 + 2 * HOUR, T0 + 30 * HOUR):
        shown = codex.read(now, window("primary", 0, now + FIVE_HOURS, FIVE_HOURS))
        assert remaining(shown) == {"five-hour": 100.0}
        assert shown.state is ProviderSourceState.READY


def test_a_placeholder_saved_by_an_older_version_does_not_come_back(
    tmp_path, monkeypatch,
) -> None:
    monkeypatch.setitem(
        LOCAL_ACCOUNT_PROBES,
        "codex", lambda *_args: "codex-account-fixture",
    )
    saved = reading(T0, window("primary", 0, T0 + FIVE_HOURS, FIVE_HOURS))
    source = Codex(tmp_path, restored=ProviderUsageState((saved,), T0, None, False))
    restored = source.service.snapshot().by_provider("codex")
    assert remaining(restored) == {"five-hour": None}
    now = T0 + 60
    shown = source.read(now, window("primary", 0, now + FIVE_HOURS, FIVE_HOURS))
    assert remaining(shown) == {"five-hour": None}
    source.service.close()


def test_an_early_weekly_reset_is_seen_once_the_new_week_has_started(codex) -> None:
    scheduled = T0 + 3 * 24 * HOUR
    codex.read(T0, window("secondary", 12, scheduled, WEEK))
    held = codex.read(T0 + 600, window("secondary", 0, T0 + 600 + WEEK, WEEK))
    started = codex.read(T0 + 1200, window("secondary", 1, T0 + 900 + WEEK, WEEK))
    events = detect_reset_events((held,), (started,), seen_event_ids=frozenset())
    assert [event.lane_id for event in events] == ["weekly"]


def test_other_providers_keep_their_stated_zero() -> None:
    codex = reading(T0, window("primary", 0, T0 + FIVE_HOURS, FIVE_HOURS))
    lanes = tuple(replace(lane, provider_id="claude") for lane in codex.lanes)
    claude = replace(codex, provider_id="claude", lanes=lanes)
    assert without_codex_placeholder(claude, None) is claude
