from __future__ import annotations

import base64
import hashlib
import json
import stat
import sys
from pathlib import Path

import pytest

from jrbar.install import install_provider_hooks, uninstall_provider_hooks
from jrbar.providers import HOOK_PROVIDERS
from jrbar.state_paths import default_state_dir


@pytest.mark.parametrize("provider", HOOK_PROVIDERS)
@pytest.mark.parametrize("unusual", [False, True], ids=["typical", "unusual"])
def test_provider_round_trip_preserves_config_bytes(tmp_path: Path, provider: str, unusual: bool) -> None:
    dedicated = {
        "kiro": ("jrbar.json", "daily.json", b'{"name":"daily","tools":["read"]}'),
        "pi": ("jrbar.ts", "custom.ts", b"export default function custom() {}\r\n"),
        "opencode": ("jrbar.js", "custom.js", "export default { name: 'café' };\n".encode()),
    }
    if provider in dedicated:
        managed_name, foreign_name, foreign = dedicated[provider]
        config = tmp_path / managed_name
        user_config = tmp_path / foreign_name
        original = foreign if unusual else foreign.rstrip() + b"\n"
        user_config.write_bytes(original)
        keep_visible = original
    else:
        config = user_config = tmp_path / "config.json"
        if provider == "codex":
            config = user_config = tmp_path / "config.toml"
            keep_visible = b"model = 'synthetic'"
            original = keep_visible + (b"\r\n\r\n[features]\r\nfoo = true" if unusual else b"\n")
        elif provider == "hermes":
            config = user_config = tmp_path / "config.yaml"
            keep_visible = b"model: 'synthetic' # keep this comment"
            original = keep_visible + (b"\n\nhooks: {pre_tool_call: []}\n" if unusual else b"\n")
        else:
            keep_visible = ('"label"  : "café\\u0021"'.encode() if unusual else b'"label": "sample"')
            original = b"{\r\n\t" + keep_visible + b"\r\n}\r\n" if unusual else b"{\n  " + keep_visible + b"\n}\n"
        config.write_bytes(original)

    original_mode = 0o640 if unusual else 0o644
    user_config.chmod(original_mode)
    log_dir = tmp_path / "local-state"
    config_kwarg = "plugin_path" if provider == "opencode" else "config_path"
    options = {config_kwarg: config, "log_path": log_dir / f"{provider}.jsonl"}
    installed = install_provider_hooks(provider, **options, python_executable=sys.executable)
    assert installed.changed
    assert keep_visible in user_config.read_bytes()
    assert stat.S_IMODE(user_config.stat().st_mode) == original_mode

    assert uninstall_provider_hooks(provider, **options).changed
    assert user_config.read_bytes() == original
    assert stat.S_IMODE(user_config.stat().st_mode) == original_mode
    if config != user_config:
        assert not config.exists()


def test_hook_install_does_not_keep_a_copy_of_private_settings(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    config = home / ".claude/settings.json"
    config.parent.mkdir()
    private = b"fixture-private-value-should-only-live-in-the-agent-config"
    original = b'{\r\n  "env": {"EXAMPLE_KEY": "' + private + b'"}, "disableAllHooks" : true\r\n}\r\n'
    config.write_bytes(original)
    state = default_state_dir()
    options = {"config_path": config, "log_path": state / "claude.jsonl"}

    assert install_provider_hooks("claude", **options, python_executable=sys.executable).changed
    for path in state.rglob("*"):
        if path.is_file():
            contents = path.read_bytes()
            assert private not in contents, path.name
            if path.parent.name == "hook-originals":
                document = json.loads(contents)
                if "original" in document:
                    assert private not in base64.b64decode(document["original"]), path.name
    assert set(config.parent.iterdir()) == {config}

    assert uninstall_provider_hooks("claude", **options).changed
    assert config.read_bytes() == original
    assert set(config.parent.iterdir()) == {config}


@pytest.mark.parametrize("action", ["upgrade", "uninstall"])
def test_hook_cleanup_removes_old_full_copies(tmp_path, monkeypatch, action) -> None:
    from jrbar.migration import run_startup_migration

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr("jrbar.status_bar_launch.remove_retired_launch_agents", lambda: ())
    config = home / ".claude/settings.json"
    config.parent.mkdir()
    config.write_text('{"env":{"EXAMPLE_KEY":"rotated"}}')
    state = default_state_dir()
    receipt_dir = state / "hook-originals"
    receipt_dir.mkdir(parents=True)
    receipt = receipt_dir / (hashlib.sha256(str(config).encode()).hexdigest() + ".json")
    receipt.write_text(json.dumps({"installed_hash": "fixture", "original": "c3ludGhldGlj"}))
    prior_statusline = state / "claude-statusline-backup.json"
    prior_statusline.write_text('{"version":1,"previous":{"command":"fixture"}}')
    prior_backup = config.with_name(f"{config.name}.bak.20260101T000000.000000Z.1.2." + "a" * 32)
    prior_backup.write_text('{"env":{"EXAMPLE_KEY":"retired-private-value"}}')
    users_backup = config.with_suffix(".json.bak.manual")
    users_backup.write_text("keep")

    if action == "upgrade":
        run_startup_migration()
    else:
        assert not uninstall_provider_hooks("claude", config_path=config, state_dir=state).changed
    assert not receipt.exists()
    assert not prior_statusline.exists()
    assert not prior_backup.exists()
    assert users_backup.read_text() == "keep"


@pytest.mark.parametrize(("provider", "original"), [
    ("cursor", b'{"hooks":{"sessionStart":[{"command":"echo jrbar-hook"}]}}\n'),
    ("openclaw", b'{"hooks":{"internal":{"entries":{"u":{"enabled":true,"note":"echo jrbar-hook"}}}}}\n'),
    ("hermes", b"hooks:\n  on_session_start:\n  - command: echo jrbar-hook"),
])
def test_a_mention_of_the_shim_does_not_mark_the_config_as_managed(tmp_path, provider, original):
    config = tmp_path / ("config.yaml" if provider == "hermes" else "config.json")
    config.write_bytes(original)
    log = tmp_path / f"{provider}.jsonl"

    assert install_provider_hooks(provider, config_path=config, log_path=log, python_executable=sys.executable).changed
    assert b"echo jrbar-hook" in config.read_bytes()
    assert uninstall_provider_hooks(provider, config_path=config, log_path=log).changed

    assert config.read_bytes() == original


def test_json_config_keeps_its_utf8_bom(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    original = b'\xef\xbb\xbf{"theme":"fixture"}\r\n'
    config.write_bytes(original)
    log = tmp_path / "claude.jsonl"

    assert install_provider_hooks("claude", config_path=config, log_path=log).changed
    assert config.read_bytes().startswith(b"\xef\xbb\xbf")
    assert json.loads(config.read_bytes())["theme"] == "fixture"
    assert uninstall_provider_hooks("claude", config_path=config, log_path=log).changed
    assert config.read_bytes() == original
