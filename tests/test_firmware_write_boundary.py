from pathlib import Path

import pytest

from jrbar import firmware_validation
from jrbar.device_writer import DeviceWriteError, write_led_program


def test_firmware_rejection_occurs_before_any_device_file_is_created(
    tmp_path: Path,
    monkeypatch,
) -> None:
    def reject(_program: str, *, led_count: int) -> None:
        del led_count
        raise firmware_validation.FirmwareValidationError("rejected")

    monkeypatch.setattr(firmware_validation, "require_firmware_program", reject)

    with pytest.raises(DeviceWriteError, match="rejected"):
        write_led_program("#00E5FF 1s pulse\nrepeat", device_path=tmp_path)

    assert not (tmp_path / "LEDS.LED").exists()
