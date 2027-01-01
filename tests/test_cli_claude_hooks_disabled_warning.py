"""CLI install output says when Claude's disableAllHooks keeps every hook off."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from jrbar import cli_entry
from jrbar.install import CLAUDE_HOOKS_DISABLED_WARNING


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    place = tmp_path / "home"
    place.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(place))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return place


def _claude_settings(home: Path, *, disabled: bool) -> Path:
    """A synthetic ~/.claude/settings.json, never the real one."""
    config = home / ".claude" / "settings.json"
    config.parent.mkdir(mode=0o700)
    document: dict = {"hooks": {}}
    if disabled:
        document["disableAllHooks"] = True
    config.write_text(json.dumps(document))
    config.chmod(0o600)
    return config


def _run(command: str, *extra: str) -> int:
    guard = ["--no-sd-eject-guard"] if command == "setup" else []
    return cli_entry.jrbar_main((["agent-monitor"] if command == "install" else []) + [command, "claude", *guard, *extra])


@pytest.mark.parametrize("command", ["install", "setup"])
@pytest.mark.parametrize("extra", [(), ("--dry-run",)])
def test_cli_says_claudes_hooks_are_globally_off(
    home: Path, capsys: pytest.CaptureFixture[str], command: str, extra: tuple[str, ...]
) -> None:
    _claude_settings(home, disabled=True)
    _run(command, *extra)
    out = capsys.readouterr().out
    assert "claude: " in out
    assert CLAUDE_HOOKS_DISABLED_WARNING in out, (
        f"`jrbar {command} claude {' '.join(extra)}` did not say Claude's hooks are globally off:\n{out}"
    )


def test_cli_still_says_so_when_the_hooks_are_already_configured(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _claude_settings(home, disabled=True)
    _run("install")
    capsys.readouterr()
    _run("install")
    out = capsys.readouterr().out
    assert "claude: already configured" in out
    assert CLAUDE_HOOKS_DISABLED_WARNING in out


def test_cli_install_keeps_the_switch_on_and_is_quiet_when_hooks_are_on(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _claude_settings(home, disabled=True)
    _run("install")
    assert json.loads(config.read_text()).get("disableAllHooks") is True

    config.write_text(json.dumps({"hooks": {}}))
    capsys.readouterr()
    _run("install")
    out = capsys.readouterr().out
    assert "claude: " in out
    assert CLAUDE_HOOKS_DISABLED_WARNING not in out
    assert "disableAllHooks" not in json.loads(config.read_text())
