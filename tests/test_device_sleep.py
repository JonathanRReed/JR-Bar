"""Device writes around sleep and wake, on a fake volume in a temporary folder.

A write that lands as the SD slot loses power is lost, and the first write
after the wake can then lock up macOS's FAT driver (inteliwear/sidepulse issue
118). The readers here stand in for a drive that is slow to answer after a
wake and for one that never does; both are driven by events, not by sleeping.
"""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from jrbar import device_clock, device_sleep, device_writer
from jrbar.daemon_controller import StatusBarController
from jrbar.device_writer import write_led_program
from jrbar.led_status import AgentLedController, LedDisplayState

STEADY = "#102030"
OTHER = "#302010"


@pytest.fixture
def volume(tmp_path: Path) -> Path:
    root = tmp_path / "SidePulse"
    root.mkdir()
    (root / "STATUS.TXT").write_text("release_version 1.1.0\nserial SPP-000901\nuptime_ms 5\n")
    (root / "LEDS.LED").write_text("off\n")
    return root


def _write(root: Path, program: str = STEADY) -> None:
    write_led_program(program, device_path=root, preserve_existing_inode=True)


def _off_main(work) -> BaseException | None:
    caught: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as error:
            caught.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(10)
    assert not thread.is_alive()
    return caught[0] if caught else None


def test_nothing_is_written_from_the_sleep_notice_to_the_wake_notice(volume: Path) -> None:
    _write(volume)
    device_sleep.note_sleep()
    with pytest.raises(OSError, match="asleep"):
        _write(volume, OTHER)
    assert (volume / "LEDS.LED").read_text() == STEADY
    device_sleep.note_wake()
    assert _off_main(lambda: _write(volume, OTHER)) is None
    assert (volume / "LEDS.LED").read_text() == OTHER


def test_a_missed_wake_notice_does_not_leave_the_lights_dark() -> None:
    device_sleep.note_sleep(clock=lambda: 100.0)
    limit = device_sleep.MISSED_WAKE_SECONDS
    assert device_sleep.asleep(clock=lambda: 100.0 + limit - 1)
    assert not device_sleep.asleep(clock=lambda: 100.0 + limit)
    # The next sleep is a sleep of its own, and holds writes again.
    device_sleep.note_sleep(clock=lambda: 5000.0)
    assert device_sleep.asleep(clock=lambda: 5000.0 + limit - 1)


def test_a_slow_drive_is_written_only_after_it_answers(volume: Path) -> None:
    device_sleep.note_sleep()
    device_sleep.note_wake()
    release = threading.Event()

    def slow(_path: Path) -> None:
        release.wait(10)

    def ask(timeout: float) -> BaseException | None:
        return _off_main(lambda: device_sleep.require_awake(volume, reader=slow, timeout=timeout))

    assert isinstance(ask(0.01), device_sleep.DeviceAsleepError)
    assert not device_sleep.answered(volume)
    release.set()
    for _ in range(100):
        if ask(1.0) is None:
            break
    assert device_sleep.answered(volume)
    _write(volume)
    assert (volume / "LEDS.LED").read_text() == STEADY


def test_a_dead_drive_is_never_written_and_costs_one_thread(volume: Path, monkeypatch) -> None:
    device_sleep.note_sleep()
    device_sleep.note_wake()
    release, asked = threading.Event(), []

    def dead(path: Path) -> None:
        asked.append(path)
        release.wait(10)

    try:
        for _ in range(5):
            error = _off_main(lambda: device_sleep.require_awake(volume, reader=dead, timeout=0.01))
            assert "has not answered" in str(error)
        assert len(asked) == 1
        opened = []
        monkeypatch.setattr(device_writer, "_write_device_file", lambda *a, **k: opened.append(a))
        assert isinstance(_off_main(lambda: _write(volume)), OSError)
        assert opened == []
    finally:
        release.set()


def test_an_answer_from_before_the_next_sleep_does_not_count(volume: Path) -> None:
    device_sleep.note_wake()
    assert _off_main(lambda: device_sleep.require_awake(volume)) is None
    device_sleep.note_sleep()
    device_sleep.note_wake()
    assert not device_sleep.answered(volume)


def test_a_drive_that_fails_the_read_is_not_written(volume: Path) -> None:
    device_sleep.note_wake()

    def broken(_path: Path) -> None:
        raise OSError(5, "Input/output error")

    error = _off_main(lambda: device_sleep.require_awake(volume, reader=broken))
    assert isinstance(error, device_sleep.DeviceAsleepError)


def test_the_main_thread_never_waits_for_a_drive(volume: Path, monkeypatch) -> None:
    waited: list[float] = []
    monkeypatch.setattr(device_clock, "bounded", lambda _key, _work, *, timeout: waited.append(timeout))
    device_sleep.note_wake()
    with pytest.raises(device_sleep.DeviceAsleepError):
        device_sleep.require_awake(volume)
    assert waited == [0.0]


def test_a_read_only_drive_fails_the_write_without_touching_the_directory(volume: Path) -> None:
    (volume / "LEDS.LED").chmod(0o400)
    volume.chmod(0o500)
    device_sleep.note_sleep()
    device_sleep.note_wake()
    try:
        assert isinstance(_off_main(lambda: _write(volume)), PermissionError)
        assert sorted(item.name for item in volume.iterdir()) == ["LEDS.LED", "STATUS.TXT"]
    finally:
        volume.chmod(0o700)


def test_the_controller_holds_writes_for_the_sleep_and_repaints_after_it(volume: Path) -> None:
    led = AgentLedController(device_path=volume / "LEDS.LED")
    led.sync_program(STEADY, LedDisplayState.IDLE)
    shown = led.last_device_bytes
    controller = SimpleNamespace(
        agent_led_controllers_by_device={"synthetic": led},
        _refresh_dnd_environment=lambda _name: None,
        refresh_=lambda _: None,
    )
    StatusBarController.dndWorkspaceWillSleep_(controller, None)
    assert device_sleep.asleep()
    # The last write before the sleep never reached the drive.
    (volume / "LEDS.LED").write_text("off\n")
    StatusBarController.dndWorkspaceDidWake_(controller, None)
    assert not device_sleep.asleep()
    assert _off_main(lambda: led.sync_program(STEADY, LedDisplayState.IDLE)) is None
    assert led.last_error is None
    assert (volume / "LEDS.LED").read_text() == shown


@pytest.mark.parametrize("name", ["LEDS.LED", "INIT.LED"])
def test_a_command_overwrites_the_file_it_finds(volume: Path, name: str) -> None:
    """A new file in the old one's place frees and claims blocks, which is
    what the FAT driver trips over; the same file overwritten does not."""
    from jrbar.animation import burn_power_up_animation, parse_animation
    from jrbar.cli import jrbar_main

    target = volume / name
    target.write_text("off\n")
    before = target.stat().st_ino
    if name == "INIT.LED":
        burn_power_up_animation(
            parse_animation("#102030", led_count=8), device_path=volume, led_count=8, dry_run=False
        )
    else:
        assert jrbar_main(["write", "#102030", "--device", str(volume)]) == 0
    assert target.stat().st_ino == before and "#102030" in target.read_text()
