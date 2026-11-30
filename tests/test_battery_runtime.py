import subprocess
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from jrbar.battery import (
    BATTERY_MODEL_TIMEOUT_SECONDS,
    BATTERY_READ_TIMEOUT_SECONDS,
    BatterySnapshot,
    default_full_charge_watts,
    read_battery_snapshot,
)
from jrbar.battery_runtime import (
    BATTERY_REASON_TIMED_OUT,
    BatteryObservation,
    BatteryObservationService,
)


def test_battery_refresh_depends_on_reading_and_freshness(monkeypatch):
    from jrbar import _status_bar_production as production

    controller = production.JRStatusBarController()
    controller._runtime_started = True
    refreshes = []
    controller.schedule_event_refresh = lambda: refreshes.append(True)
    now = [5.0]
    monkeypatch.setattr(production.time, "monotonic", lambda: now[0])
    observation = BatteryObservation(BatterySnapshot(percent=30), 5.0, 5.0, None, False)
    controller.applyBatteryObservation_(observation)
    for tick in range(6, 16):
        now[0] = float(tick)
        controller.applyBatteryObservation_(replace(observation, observed_at=now[0], attempted_at=now[0]))
    assert len(refreshes) == 1
    assert controller._production_battery_observation.observed_at == 15.0

    now[0] = 200.0
    controller.applyBatteryObservation_(replace(observation, observed_at=now[0], attempted_at=now[0]))
    assert len(refreshes) == 2
    controller.applyBatteryObservation_(replace(observation, snapshot=BatterySnapshot(percent=29)))
    assert len(refreshes) == 3


def test_darwin_battery_snapshot_uses_the_registry_properties(monkeypatch):
    from jrbar import battery, native_battery

    props = {"CurrentCapacity": 64, "Voltage": 12000, "Amperage": -650, "BatteryInstalled": True}
    monkeypatch.setattr(battery.sys, "platform", "darwin")
    monkeypatch.setattr(native_battery, "smart_battery_properties", lambda: props)
    monkeypatch.setattr(battery, "trusted_system_tool", lambda name: pytest.fail(f"unexpected tool: {name}"))
    monkeypatch.setattr(battery, "default_full_charge_watts", lambda: 100.0)

    expected = replace(battery.snapshot_from_ioreg_props(props), full_charge_watts=70.0)
    assert read_battery_snapshot(full_charge_watts=70.0) == expected


@pytest.fixture(autouse=True)
def _stub_apple_tool_identity(monkeypatch):
    # The subprocess is injected below. Tool validation has its own tests;
    # portable timeout tests must not require an installed macOS binary.
    monkeypatch.setattr("jrbar.battery.trusted_system_tool", lambda name: Path("/usr/bin") / name)


def test_battery_reader_has_a_strict_subprocess_timeout__and_2_more() -> None:
    # --- scenario: battery_reader_has_a_strict_subprocess_timeout
    calls = []

    def runner(*args, **kwargs):
        calls.append((args, kwargs))
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    try:
        read_battery_snapshot(runner=runner)
    except subprocess.TimeoutExpired:
        pass

    assert calls[0][1]["timeout"] == BATTERY_READ_TIMEOUT_SECONDS

    # --- scenario: hardware_model_probes_are_also_strictly_bounded
    calls = []

    def runner(*args, **kwargs):
        calls.append((args, kwargs))
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    default_full_charge_watts.cache_clear()
    assert default_full_charge_watts(runner=runner) == 100.0
    assert len(calls) == 2
    assert all(
        kwargs["timeout"] == BATTERY_MODEL_TIMEOUT_SECONDS
        for _args, kwargs in calls
    )

    # --- scenario: request_returns_immediately_and_installs_result_asynchronously
    release = threading.Event()
    completed = threading.Event()
    snapshot = BatterySnapshot(percent=64)

    def reader(**_kwargs):
        release.wait(1.0)
        return snapshot

    service = BatteryObservationService(reader=reader, minimum_interval=30.0)
    initial = service.request(
        full_charge_watts=None,
        callback=lambda _observation: completed.set(),
    )

    assert initial.snapshot is None
    assert initial.in_flight is True
    release.set()
    assert completed.wait(1.0)
    assert service.observation().snapshot == snapshot



def test_timeout_preserves_last_known_good_snapshot__and_1_more() -> None:
    # --- scenario: timeout_preserves_last_known_good_snapshot
    calls = 0
    completed = threading.Event()
    first = BatterySnapshot(percent=72)

    def reader(**_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return first
        raise subprocess.TimeoutExpired(["ioreg"], 2.0)

    service = BatteryObservationService(reader=reader, minimum_interval=0.1)
    service.request(
        full_charge_watts=None,
        callback=lambda _observation: completed.set(),
        force=True,
    )
    assert completed.wait(1.0)

    completed.clear()
    service.request(
        full_charge_watts=None,
        callback=lambda _observation: completed.set(),
        force=True,
    )
    assert completed.wait(1.0)

    observation = service.observation()
    assert observation.snapshot == first
    assert observation.reason == BATTERY_REASON_TIMED_OUT

    # --- scenario: pending_requests_coalesce_to_the_latest_parameters
    first_release = threading.Event()
    latest_complete = threading.Event()
    calls = []

    def reader(*, full_charge_watts=None):
        calls.append(full_charge_watts)
        if len(calls) == 1:
            first_release.wait(1.0)
        return BatterySnapshot(
            percent=50,
            full_charge_watts=full_charge_watts or 100.0,
        )

    service = BatteryObservationService(reader=reader, minimum_interval=30.0)
    service.request(full_charge_watts=90.0, force=True)
    service.request(full_charge_watts=100.0, force=True)
    service.request(
        full_charge_watts=140.0,
        callback=lambda _observation: latest_complete.set(),
        force=True,
    )

    first_release.set()
    assert latest_complete.wait(1.0)
    assert calls == [90.0, 140.0]
    assert service.observation().snapshot.full_charge_watts == 140.0

