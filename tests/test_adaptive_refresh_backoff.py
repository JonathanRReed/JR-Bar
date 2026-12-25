"""A source that stays broken the same way is asked less and less often.

A provider with no quota source (Cursor without an imported browser session,
a missing API key) can only be fixed by the person, and
their fix asks for a refresh itself. Asking every two minutes meanwhile kept
every other provider's collector (a spawned CLI, a keychain read, a network
call) running on that same two-minute beat for as long as the Mac was awake.
"""

from __future__ import annotations

import itertools
from dataclasses import replace

from jrbar import adaptive_refresh
from jrbar.provider_usage_runtime import ProviderUsageService
from jrbar.provider_usage_settings import default_provider_usage_settings
from tests.test_adaptive_refresh_acceptance import _usage_snapshot

QUICK = adaptive_refresh.DEGRADED_INTERVAL_SECONDS
SETTLED = adaptive_refresh.DEGRADED_SETTLED_INTERVAL_SECONDS


def test_the_quick_retry_covers_the_first_minutes_and_only_then_widens() -> None:
    steps = [
        (None, QUICK),
        (0.0, QUICK),
        (599.0, QUICK),
        (601.0, 300.0),
        (3599.0, 300.0),
        (3601.0, SETTLED),
        (86_400.0, SETTLED),
    ]
    for degraded_for, expected in steps:
        plan = adaptive_refresh.plan_adaptive_refresh_cadence(
            (_usage_snapshot(state="source_not_found"),),
            observed_at=10_000.0,
            degraded_for_seconds=degraded_for,
        )
        assert plan.interval_seconds == expected, degraded_for
        assert plan.reason is adaptive_refresh.AdaptiveRefreshReason.DEGRADED_SOURCE


def test_a_wider_degraded_interval_never_beats_a_nearer_attention_signal() -> None:
    ambient = adaptive_refresh.plan_adaptive_refresh_cadence(
        (_usage_snapshot(state="source_not_found"),),
        observed_at=10_000.0,
        ambient_usage_visible=True,
        degraded_for_seconds=7200.0,
    )
    assert ambient.interval_seconds == adaptive_refresh.AMBIENT_VISIBLE_CEILING_SECONDS
    assert ambient.reason is adaptive_refresh.AdaptiveRefreshReason.AMBIENT_USAGE

    recent_menu = adaptive_refresh.plan_adaptive_refresh_cadence(
        (_usage_snapshot(state="source_not_found"),),
        observed_at=10_000.0,
        menu_last_opened_at=9_990.0,
        degraded_for_seconds=7200.0,
    )
    assert recent_menu.interval_seconds == 120.0
    assert recent_menu.reason is adaptive_refresh.AdaptiveRefreshReason.RECENT_MENU

    resetting = adaptive_refresh.plan_adaptive_refresh_cadence(
        (_usage_snapshot(state="source_not_found", reset_at=10_120.0),),
        observed_at=10_000.0,
        degraded_for_seconds=7200.0,
    )
    assert resetting.interval_seconds == 120.0
    assert resetting.reason is adaptive_refresh.AdaptiveRefreshReason.RESET_WATCH


def test_the_signature_names_what_is_degraded_and_how() -> None:
    healthy = _usage_snapshot()
    missing = _usage_snapshot(state="source_not_found")
    signed_out = _usage_snapshot(state="needs_sign_in")

    assert adaptive_refresh.degraded_signature((healthy,)) == frozenset()
    assert adaptive_refresh.degraded_signature((healthy, missing)) == adaptive_refresh.degraded_signature((missing,))
    assert adaptive_refresh.degraded_signature((missing,)) != adaptive_refresh.degraded_signature((signed_out,))
    other_reason = replace(missing, reason_code="another_reason")
    assert adaptive_refresh.degraded_signature((missing,)) != adaptive_refresh.degraded_signature((other_reason,))


def _service(tmp_path, clock, snapshot_for_state):
    return ProviderUsageService(
        settings_loader=default_provider_usage_settings,
        credentials=object(),
        home=tmp_path,
        clock=lambda: clock[0],
        collectors={"codex": lambda _preference, _home, now, _credentials: replace(snapshot_for_state[0], observed_at=now)},
    )


def test_a_service_widens_its_schedule_while_a_source_stays_broken_and_starts_over_when_it_changes(tmp_path) -> None:
    clock = [10_000.0]
    snapshot = [_usage_snapshot(state="source_not_found")]
    service = _service(tmp_path, clock, snapshot)

    first = service.refresh_now(providers=("codex",))
    assert first.next_refresh_at == 10_000.0 + QUICK

    clock[0] = 10_000.0 + 400.0
    second = service.refresh_now(providers=("codex",))
    assert second.next_refresh_at == clock[0] + QUICK

    clock[0] = 10_000.0 + 700.0
    third = service.refresh_now(providers=("codex",))
    assert third.next_refresh_at == clock[0] + 300.0

    clock[0] = 10_000.0 + 4000.0
    fourth = service.refresh_now(providers=("codex",))
    assert fourth.next_refresh_at == clock[0] + SETTLED
    assert service.cadence_plan().reason is adaptive_refresh.AdaptiveRefreshReason.DEGRADED_SOURCE

    # The same provider now fails a different way: that is news, so the quick
    # retry comes back.
    snapshot[0] = _usage_snapshot(state="needs_sign_in")
    clock[0] += 60.0
    changed = service.refresh_now(providers=("codex",))
    assert changed.next_refresh_at == clock[0] + QUICK

    # Fixed (the person's fix forces a refresh): the ordinary idle schedule.
    snapshot[0] = _usage_snapshot()
    clock[0] += 60.0
    healthy = service.refresh_now(providers=("codex",), force=True)
    assert healthy.next_refresh_at == clock[0] + adaptive_refresh.IDLE_INTERVAL_SECONDS
    service.close()


def test_the_slowest_degraded_pace_keeps_the_usage_pace_samples_fresh() -> None:
    from jrbar.core_usage_samples import STALE_SAMPLE_SECONDS

    assert SETTLED < STALE_SAMPLE_SECONDS


class _FakeTimer:
    def __init__(self, delay: float, callback, now: float) -> None:
        self.fire_at = now + delay
        self.delay = delay
        self.callback = callback
        self.cancelled = False

    def start(self) -> None:
        pass

    def cancel(self) -> None:
        self.cancelled = True


def _ready_snapshot(provider_id: str, now: float, *, reset_at: float | None = None):
    from jrbar.provider_usage_platform import (
        ProviderSourceState,
        ProviderUsageSnapshot,
        UsageLane,
    )

    lane = UsageLane(
        provider_id=provider_id,
        lane_id="weekly",
        label="Weekly",
        remaining_percent=60.0,
        reset_at=reset_at,
        scope="all",
        model=None,
        feature=None,
        bindable=True,
        source_id="fixture",
    )
    return ProviderUsageSnapshot(
        provider_id=provider_id,
        account_label="acct",
        account_discriminator=f"{provider_id}-acct",
        observed_at=now,
        state=ProviderSourceState.READY,
        reason_code=None,
        action_label=None,
        lanes=(lane,),
        input_tokens=0,
        cached_input_tokens=0,
        output_tokens=0,
        model_count=0,
        estimated_cost_usd=None,
        cache_savings_usd=None,
        credits_remaining=None,
        incident=None,
    )


def _failed_snapshot(provider_id: str, now: float, *, state: str, reason: str = "fixture"):
    from jrbar.provider_usage_platform import ProviderSourceState, ProviderUsageSnapshot

    return ProviderUsageSnapshot(
        provider_id=provider_id,
        account_label=None,
        account_discriminator=f"{provider_id}-acct",
        observed_at=now,
        state=ProviderSourceState(state),
        reason_code=reason,
        action_label="Retry",
        lanes=(),
        input_tokens=0,
        cached_input_tokens=0,
        output_tokens=0,
        model_count=0,
        estimated_cost_usd=None,
        cache_savings_usd=None,
        credits_remaining=None,
        incident=None,
    )


def _simulate_day(
    tmp_path,
    monkeypatch,
    behavior,
    *,
    providers=("codex", "claude", "cursor", "grok"),
    initial_enabled=None,
    sleep_window=None,
    on_step=None,
    use_periodic_ticks: bool = False,
    extra_source=None,
):
    import threading

    from jrbar import provider_usage_runtime

    day = 86_400.0
    t0 = 1_700_000_000.0
    monkeypatch.setattr(provider_usage_runtime, "_machine_is_constrained", lambda: False)
    monkeypatch.setattr(provider_usage_runtime, "credential_fingerprint", lambda *_args, **_kw: None)

    enabled = set(providers if initial_enabled is None else initial_enabled)
    base = default_provider_usage_settings()
    settings_box = [
        replace(
            base,
            providers=tuple(
                replace(pref, enabled=(pref.provider_id in enabled))
                for pref in base.providers
            ),
        )
    ]
    clock = [t0]
    calls: dict[str, list[float]] = {pid: [] for pid in providers}
    timers: list[_FakeTimer] = []

    def make_collector(pid: str):
        def collect(_pref, _home, now, _cred):
            calls[pid].append(now - t0)
            return behavior(pid, now - t0, now)

        return collect

    service = ProviderUsageService(
        settings_loader=lambda: settings_box[0],
        credentials=object(),
        home=tmp_path,
        collectors={pid: make_collector(pid) for pid in providers},
        clock=lambda: clock[0],
        timer_factory=lambda delay, cb: (timers.append(_FakeTimer(delay, cb, clock[0])) or timers[-1]),
        incident_lookup=lambda *_args: None,
        partial_publish_after_seconds=None,
        extra_source=extra_source,
    )
    done = threading.Event()

    def do_request(*, providers=None, force: bool = False):
        done.clear()
        state = service.request(callback=lambda _s: done.set(), providers=providers, force=force)
        if state.refreshing:
            assert done.wait(timeout=5.0)
        return service.snapshot()

    try:
        do_request()
        while clock[0] < t0 + day:
            if on_step is not None:
                on_step(clock[0] - t0, service, settings_box, do_request)
            active = [t for t in timers if not t.cancelled]
            next_timer = min((t.fire_at for t in active), default=t0 + day + 1.0)
            nxt = min(next_timer, clock[0] + 60.0) if use_periodic_ticks else next_timer
            if sleep_window is not None:
                s_start, s_end = t0 + sleep_window[0], t0 + sleep_window[1]
                if clock[0] < s_start <= nxt:
                    nxt = s_start
                elif s_start <= clock[0] < s_end:
                    clock[0] = s_end
                    do_request()
                    continue
            if nxt > t0 + day:
                break
            clock[0] = nxt
            if use_periodic_ticks:
                do_request()
            else:
                for timer in list(timers):
                    if not timer.cancelled and timer.fire_at <= clock[0]:
                        timer.cancelled = True
                        done.clear()
                        timer.callback()
                        if service.snapshot().refreshing:
                            assert done.wait(timeout=5.0)
        return calls, service.snapshot()
    finally:
        service.close()


def test_one_failing_provider_does_not_accelerate_healthy_providers(tmp_path, monkeypatch) -> None:
    healthy_calls, _ = _simulate_day(
        tmp_path / "all_ok", monkeypatch,
        lambda pid, _t, now: _ready_snapshot(pid, now),
    )
    assert {pid: len(ts) for pid, ts in healthy_calls.items()} == {
        "codex": 49, "claude": 49, "cursor": 49, "grok": 49,
    }

    for mode, state, expected_failing in (
        ("snf", "source_not_found", 154),
        ("err", "error", 27),
        ("auth", "needs_sign_in", 24),
    ):
        calls, _ = _simulate_day(
            tmp_path / mode, monkeypatch,
            lambda pid, _t, now, s=state: (
                _failed_snapshot(pid, now, state=s) if pid == "cursor" else _ready_snapshot(pid, now)
            ),
            use_periodic_ticks=(mode == "snf"),
        )
        for healthy in ("codex", "claude", "grok"):
            assert calls[healthy] == healthy_calls[healthy], (mode, healthy)
        assert len(calls["cursor"]) == expected_failing, mode


def test_all_failing_and_recovery_keep_expected_retry_cadence(tmp_path, monkeypatch) -> None:
    all_snf, _ = _simulate_day(
        tmp_path / "all_snf", monkeypatch,
        lambda pid, _t, now: _failed_snapshot(pid, now, state="source_not_found"),
    )
    assert {pid: len(ts) for pid, ts in all_snf.items()} == {
        "codex": 154, "claude": 154, "cursor": 154, "grok": 154,
    }

    recovered, final_state = _simulate_day(
        tmp_path / "recover", monkeypatch,
        lambda pid, t, now: (
            _failed_snapshot(pid, now, state="source_not_found")
            if pid == "cursor" and t < 4 * 3600
            else _ready_snapshot(pid, now)
        ),
    )
    assert {pid: len(ts) for pid, ts in recovered.items()} == {
        "codex": 49, "claude": 49, "cursor": 74, "grok": 49,
    }
    assert final_state.by_provider("cursor").state.value == "ready"


def test_network_outage_keeps_last_good_reading_stale_and_recovers(tmp_path, monkeypatch) -> None:
    from jrbar.provider_usage_platform import ProviderSourceState

    seen_stale: list[ProviderSourceState] = []

    def on_step(t, service, _settings_box, _do_request):
        if 2 * 3600 <= t < 4 * 3600 and not seen_stale:
            snap = service.snapshot().by_provider("codex")
            if snap.state is ProviderSourceState.STALE:
                assert snap.lanes and snap.lanes[0].remaining_percent == 60.0
                seen_stale.append(snap.state)

    calls, final_state = _simulate_day(
        tmp_path / "outage_lkg", monkeypatch,
        lambda pid, t, now: (
            _failed_snapshot(pid, now, state="error", reason="network_unavailable")
            if 2 * 3600 <= t < 4 * 3600
            else _ready_snapshot(pid, now)
        ),
        on_step=on_step,
    )
    assert seen_stale == [ProviderSourceState.STALE]
    assert all(final_state.by_provider(p).state is ProviderSourceState.READY for p in calls)
    assert {pid: len(ts) for pid, ts in calls.items()} == {
        "codex": 48, "claude": 48, "cursor": 48, "grok": 48,
    }


def test_sleep_for_six_hours_keeps_healthy_schedule_isolated(tmp_path, monkeypatch) -> None:
    all_ok, _ = _simulate_day(
        tmp_path / "sleep_ok", monkeypatch,
        lambda pid, _t, now: _ready_snapshot(pid, now),
        sleep_window=(4 * 3600, 10 * 3600),
    )
    one_fail, _ = _simulate_day(
        tmp_path / "sleep_fail", monkeypatch,
        lambda pid, _t, now: (
            _failed_snapshot(pid, now, state="source_not_found")
            if pid == "cursor"
            else _ready_snapshot(pid, now)
        ),
        sleep_window=(4 * 3600, 10 * 3600),
    )
    for healthy in ("codex", "claude", "grok"):
        assert one_fail[healthy] == all_ok[healthy]
        assert len(one_fail[healthy]) == 38
    assert len(one_fail["cursor"]) == 119


def test_switching_a_provider_off_or_on_during_retry_keeps_healthy_cadence(tmp_path, monkeypatch) -> None:
    toggled_off = [False]

    def disable_cursor(t, service, settings_box, do_request):
        if not toggled_off[0] and t >= 4 * 3600:
            toggled_off[0] = True
            settings_box[0] = replace(
                settings_box[0],
                providers=tuple(
                    replace(pref, enabled=False) if pref.provider_id == "cursor" else pref
                    for pref in settings_box[0].providers
                ),
            )
            service.note_settings_updated(settings_box[0])
            do_request(providers=("cursor",), force=True)

    off_calls, off_state = _simulate_day(
        tmp_path / "toggle_off", monkeypatch,
        lambda pid, _t, now: (
            _failed_snapshot(pid, now, state="source_not_found")
            if pid == "cursor"
            else _ready_snapshot(pid, now)
        ),
        on_step=disable_cursor,
    )
    assert {pid: len(ts) for pid, ts in off_calls.items()} == {
        "codex": 49, "claude": 49, "cursor": 34, "grok": 49,
    }
    assert off_state.by_provider("cursor").state.value == "disabled"

    toggled_on = [False]

    def enable_cursor(t, service, settings_box, do_request):
        if not toggled_on[0] and t >= 4 * 3600:
            toggled_on[0] = True
            settings_box[0] = replace(
                settings_box[0],
                providers=tuple(
                    replace(pref, enabled=(pref.provider_id in {"codex", "claude", "cursor", "grok"}))
                    for pref in settings_box[0].providers
                ),
            )
            service.note_settings_updated(settings_box[0])
            do_request(providers=("cursor",), force=True)

    on_calls, _ = _simulate_day(
        tmp_path / "toggle_on", monkeypatch,
        lambda pid, _t, now: (
            _failed_snapshot(pid, now, state="source_not_found")
            if pid == "cursor"
            else _ready_snapshot(pid, now)
        ),
        initial_enabled=("codex", "claude", "grok"),
        on_step=enable_cursor,
    )
    assert {pid: len(ts) for pid, ts in on_calls.items()} == {
        "codex": 49, "claude": 49, "cursor": 130, "grok": 49,
    }


def test_manual_refresh_asks_every_provider_and_attention_still_shortens_healthy(tmp_path, monkeypatch) -> None:
    import threading

    from jrbar import provider_usage_runtime

    monkeypatch.setattr(provider_usage_runtime, "_machine_is_constrained", lambda: False)
    monkeypatch.setattr(provider_usage_runtime, "credential_fingerprint", lambda *_args, **_kw: None)
    clock = [10_000.0]
    asked: list[tuple[str, float]] = []
    base = default_provider_usage_settings()
    settings = replace(
        base,
        providers=tuple(
            replace(pref, enabled=(pref.provider_id in {"codex", "cursor"}))
            for pref in base.providers
        ),
    )

    def collect_codex(_pref, _home, now, _cred):
        asked.append(("codex", now))
        return _ready_snapshot("codex", now)

    def collect_cursor(_pref, _home, now, _cred):
        asked.append(("cursor", now))
        return _failed_snapshot("cursor", now, state="source_not_found")

    service = ProviderUsageService(
        settings_loader=lambda: settings,
        credentials=object(),
        home=tmp_path,
        collectors={"codex": collect_codex, "cursor": collect_cursor},
        clock=lambda: clock[0],
        timer_factory=lambda delay, cb: _FakeTimer(delay, cb, clock[0]),
        incident_lookup=lambda *_args: None,
        partial_publish_after_seconds=None,
    )
    done = threading.Event()

    def run(*, force: bool = False):
        done.clear()
        state = service.request(callback=lambda _s: done.set(), force=force)
        if state.refreshing:
            assert done.wait(timeout=5.0)

    try:
        run()
        assert asked == [("codex", 10_000.0), ("cursor", 10_000.0)]
        asked.clear()

        # Scheduled retry at +120s asks only the failing provider.
        clock[0] = 10_120.0
        run()
        assert asked == [("cursor", 10_120.0)]
        asked.clear()

        # Manual refresh (force=True) still asks everyone immediately.
        clock[0] = 10_150.0
        run(force=True)
        assert set(asked) == {("codex", 10_150.0), ("cursor", 10_150.0)}
        asked.clear()

        # Opening the menu pulls the healthy provider forward to +120s too.
        clock[0] = 10_160.0
        service.note_menu_opened(now=10_160.0)
        clock[0] = 10_280.0
        run()
        assert set(asked) == {("codex", 10_280.0), ("cursor", 10_280.0)}
    finally:
        service.close()


def test_a_provider_that_fails_behind_its_last_number_keeps_the_quick_retry(tmp_path, monkeypatch) -> None:
    """Its card reads stale, not broken, so the retry must not follow the card."""
    def one_timeout(pid, t, now):
        if pid == "grok":
            return _failed_snapshot(pid, now, state="source_not_found")
        if pid == "codex" and 7_190 <= t < 7_260:
            return _failed_snapshot(pid, now, state="unavailable", reason="response_timed_out")
        return _ready_snapshot(pid, now)

    calls, _ = _simulate_day(tmp_path, monkeypatch, one_timeout)
    failed_at = next(t for t in calls["codex"] if 7_190 <= t < 7_260)
    assert calls["codex"][calls["codex"].index(failed_at) + 1] - failed_at == SETTLED
    assert failed_at + SETTLED not in calls["claude"]


def test_hub_accounts_are_looked_at_on_every_scheduled_pass(tmp_path, monkeypatch) -> None:
    """The hub reader keeps its own shortest wait; a broken provider that has
    drifted away from the others must not stop it being asked."""
    hub: list[float] = []

    def extra(now, force=False):
        hub.append(now)
        return (replace(_ready_snapshot("antigravity", now), source_instance_id="cliproxy:aaaaaaaaaaaa"),)

    calls, _ = _simulate_day(
        tmp_path, monkeypatch,
        lambda pid, _t, now: (
            _failed_snapshot(pid, now, state="source_not_found") if pid == "cursor" else _ready_snapshot(pid, now)
        ),
        providers=("antigravity", "cursor"), extra_source=extra,
    )
    assert len(calls["antigravity"]) == 49
    assert len(hub) >= len(calls["cursor"]) == 154
    assert max(later - earlier for earlier, later in itertools.pairwise(hub)) <= SETTLED


def test_a_provider_switched_off_in_the_file_soon_reads_as_off(tmp_path, monkeypatch) -> None:
    changed_at: list[float] = []
    shown_at: list[float] = []

    def edit_the_file(t, service, settings_box, _do_request):
        if not changed_at and t >= 3_600:
            changed_at.append(t)
            settings_box[0] = replace(settings_box[0], providers=tuple(
                replace(pref, enabled=False) if pref.provider_id == "codex" else pref
                for pref in settings_box[0].providers
            ))
        if not shown_at and service.snapshot().by_provider("codex").state.value == "disabled":
            shown_at.append(t)

    calls, _ = _simulate_day(
        tmp_path, monkeypatch,
        lambda pid, _t, now: (
            _failed_snapshot(pid, now, state="source_not_found") if pid == "cursor" else _ready_snapshot(pid, now)
        ),
        on_step=edit_the_file,
    )
    assert shown_at and shown_at[0] - changed_at[0] <= 2 * SETTLED
    assert max(calls["codex"]) <= changed_at[0]


def test_the_updated_time_follows_the_oldest_healthy_reading(tmp_path, monkeypatch) -> None:
    ages: set[float] = set()

    def look(_t, service, _settings_box, _do_request):
        state = service.snapshot()
        healthy = [state.by_provider(pid).observed_at for pid in ("codex", "claude", "grok")]
        assert state.refreshed_at == min(healthy)
        ages.add(max(state.by_provider("cursor").observed_at - state.refreshed_at, 0.0))

    _simulate_day(
        tmp_path, monkeypatch,
        lambda pid, _t, now: (
            _failed_snapshot(pid, now, state="source_not_found") if pid == "cursor" else _ready_snapshot(pid, now)
        ),
        on_step=look,
    )
    assert max(ages) >= SETTLED


def test_after_a_restart_a_scoped_refresh_leaves_no_provider_waiting(tmp_path, monkeypatch) -> None:
    import threading

    from jrbar import provider_usage_runtime

    monkeypatch.setattr(provider_usage_runtime, "_machine_is_constrained", lambda: False)
    monkeypatch.setattr(provider_usage_runtime, "credential_fingerprint", lambda *_args, **_kw: None)
    base = default_provider_usage_settings()
    settings = replace(base, providers=tuple(
        replace(pref, enabled=pref.provider_id in {"codex", "cursor"}) for pref in base.providers
    ))
    clock = [10_030.0]
    asked: list[str] = []

    def collector(pid):
        def collect(_pref, _home, now, _cred):
            asked.append(pid)
            return _ready_snapshot(pid, now) if pid == "codex" else _failed_snapshot(pid, now, state="source_not_found")
        return collect

    saved = provider_usage_runtime.ProviderUsageState(
        snapshots=(_ready_snapshot("codex", 10_000.0), _failed_snapshot("cursor", 10_000.0, state="source_not_found")),
        refreshed_at=10_000.0, next_refresh_at=10_120.0, refreshing=False,
    )
    service = ProviderUsageService(
        settings_loader=lambda: settings, credentials=object(), home=tmp_path,
        collectors={pid: collector(pid) for pid in ("codex", "cursor")},
        clock=lambda: clock[0], timer_factory=lambda delay, cb: _FakeTimer(delay, cb, clock[0]),
        incident_lookup=lambda *_args: None, partial_publish_after_seconds=None, state_loader=lambda: saved,
    )
    done = threading.Event()
    try:
        service.request(callback=lambda _s: done.set(), providers=("codex",), force=True)
        assert done.wait(timeout=5.0)
        assert asked == ["codex"]
        assert service.snapshot().next_refresh_at <= 10_120.0
    finally:
        service.close()
