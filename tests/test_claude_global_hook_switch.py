from __future__ import annotations

import json
import sys
from pathlib import Path

import jrbar.install as install

FOREIGN = {"type": "command", "command": "/opt/example-tool/bin/on-stop --synthetic"}


def _settings(tmp_path: Path, *, disabled: bool) -> tuple[Path, Path]:
    """A synthetic ~/.claude/settings.json inside tmp_path, never the real one."""
    config = tmp_path / ".claude" / "settings.json"
    config.parent.mkdir(mode=0o700)
    document: dict = {"hooks": {"Stop": [{"matcher": "*", "hooks": [FOREIGN]}]}}
    if disabled:
        document["disableAllHooks"] = True
    config.write_text(json.dumps(document))
    config.chmod(0o600)
    return config, tmp_path / "state" / "claude.jsonl"


def _install(config: Path, log: Path) -> install.InstallResult:
    return install.install_claude_hooks(log, config, python_executable=sys.executable)


def _commands(document: dict, event: str) -> list[str]:
    return [hook["command"] for entry in document["hooks"].get(event, []) for hook in entry["hooks"]]


def test_install_leaves_claudes_global_hook_switch_as_the_person_set_it(tmp_path: Path) -> None:
    # Someone turned every Claude hook off on purpose; another tool's Stop hook is in the file.
    config, log = _settings(tmp_path, disabled=True)
    result = _install(config, log)
    after = json.loads(config.read_text())

    assert after.get("disableAllHooks") is True, (
        "an explicit install switched Claude's global disableAllHooks off, re-enabling "
        "every hook in the file without asking"
    )
    # The foreign hook is untouched, and JR-Bar's own entries are written, so they start
    # working when the person turns hooks back on in Claude.
    assert FOREIGN["command"] in _commands(after, "Stop")
    assert any(str(log) in command for command in _commands(after, "Stop"))
    # The install says JR-Bar's hooks will not run yet (the app shows "warning").
    assert result.to_dict()["warning"], "the reply does not say Claude's hooks are globally off"


def test_install_with_hooks_on_has_no_warning(tmp_path: Path) -> None:
    config, log = _settings(tmp_path, disabled=False)
    result = _install(config, log)
    after = json.loads(config.read_text())
    assert "disableAllHooks" not in after
    assert any(str(log) in command for command in _commands(after, "Stop"))
    assert result.to_dict()["warning"] == ""
