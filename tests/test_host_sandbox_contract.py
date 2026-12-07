from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

import jrbar.integration_settings
import jrbar.settings
from jrbar import device_writer


def test_collection_time_environment_is_not_the_real_home__and_1_more() -> None:
    # --- scenario: collection_time_environment_is_not_the_real_home
    home = Path(os.environ["HOME"])
    assert home.name == "home"
    assert home.parent.name.startswith("jrbar-pytest-")
    assert os.environ["JRBAR_TESTING"] == "1"
    assert Path(os.environ["XDG_CONFIG_HOME"]).is_relative_to(home.parent)
    assert Path(os.environ["XDG_STATE_HOME"]).is_relative_to(home.parent)
    assert Path(os.environ["XDG_CACHE_HOME"]).is_relative_to(home.parent)

    # --- scenario: test_volume_root_is_not_real_volumes
    root = Path(os.environ["JRBAR_TEST_VOLUME_ROOT"])
    assert root != Path("/Volumes")
    assert root.name == "Volumes"
    assert root.is_dir()


_LAUNCHCTL_MUTATIONS = ("bootstrap", "bootout", "kickstart", "enable", "disable", "remove", "submit")

# Guard canaries name paths that do not exist, so a guard that stopped working
# fails with FileNotFoundError and touches nothing. Never the real device
# volumes (AGENTS.md).
_CANARY_LAUNCHCTL = "/nonexistent-jrbar-canary/launchctl"
_CANARY_VOLUME = Path("/Volumes/jrbar-guard-canary")


def test_conftest_guards_survive_monkeypatch_undo(monkeypatch, tmp_path) -> None:
    # A merged test resets between scenarios with monkeypatch.undo(). That must
    # revert the test's own patches and leave the sandbox guards standing.
    monkeypatch.undo()

    for operation in _LAUNCHCTL_MUTATIONS:
        with pytest.raises(AssertionError, match="live launchctl mutation"):
            subprocess.run([_CANARY_LAUNCHCTL, operation, "gui/0/jrbar.pytest-canary"])
    with pytest.raises(FileNotFoundError):
        subprocess.run([_CANARY_LAUNCHCTL, "print", "gui/0/jrbar.pytest-canary"])

    led_file = _CANARY_VOLUME / "LEDS.LED"
    with pytest.raises(AssertionError, match="mounted hardware path"):
        led_file.write_text("x")
    with pytest.raises(AssertionError, match="mounted hardware path"):
        led_file.write_bytes(b"x")
    with pytest.raises(AssertionError, match="mounted hardware path"):
        led_file.touch()
    with pytest.raises(AssertionError, match="mounted hardware path"):
        led_file.replace(tmp_path / "x")

    with pytest.raises(AssertionError, match="LED program write"):
        device_writer.write_led_program("off", device_path=_CANARY_VOLUME, dry_run=True)

    isolated_settings = tmp_path / "pytest-sidepulse-settings.json"
    assert jrbar.settings.default_settings_path() == isolated_settings
    integrations = jrbar.integration_settings.default_integration_settings_path()
    assert integrations.parent.name.startswith("jrbar-config")
    assert integrations.parent != tmp_path
