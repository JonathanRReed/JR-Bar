from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest

from jrbar.install import (
    install_claude_hooks,
    install_codex_hooks,
    install_openclaw_hooks,
    install_provider_hooks,
    uninstall_provider_hooks,
)

MAX_CONFIG_BYTES = 1024 * 1024


def _private_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.parent.chmod(0o700)
    path.chmod(0o600)


def _private_log(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    path.write_text("")
    path.chmod(0o600)


def _assert_no_installer_scratch(root: Path) -> None:
    assert list(root.rglob("*.tmp")) == []


@pytest.mark.parametrize("uninstall", [False, True], ids=["install", "uninstall"])
def test_hook_edits_refuse_read_only_configs(tmp_path: Path, uninstall: bool) -> None:
    config = tmp_path / "claude/settings.json"
    log = tmp_path / "state/claude.jsonl"
    _private_file(config, '{"theme":"dark"}')
    if uninstall:
        install_claude_hooks(log, config, python_executable="python3")
    before = config.read_bytes()
    config.chmod(0o444)

    with pytest.raises(PermissionError, match=r"read-only.*settings\.json"):
        if uninstall:
            uninstall_provider_hooks("claude", config_path=config, log_path=log)
        else:
            install_claude_hooks(log, config, python_executable="python3")

    assert config.read_bytes() == before
    assert stat.S_IMODE(config.stat().st_mode) == 0o444


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS config metadata")
def test_hook_edits_preserve_config_mode_owner_and_extended_attributes(tmp_path: Path) -> None:
    config = tmp_path / "claude/settings.json"
    log = tmp_path / "state/claude.jsonl"
    original = '{"theme":"dark"}'
    _private_file(config, original)
    config.chmod(0o640)
    attribute = "com.example.fixture"
    subprocess.run(["/usr/bin/xattr", "-w", attribute, "present", str(config)], check=True)
    before = config.stat()

    assert install_claude_hooks(log, config, python_executable="python3").changed
    for phase in ("installed", "uninstalled"):
        if phase == "uninstalled":
            assert uninstall_provider_hooks("claude", config_path=config, log_path=log).changed
        info = config.stat()
        assert (info.st_mode, info.st_uid, info.st_gid) == (before.st_mode, before.st_uid, before.st_gid)
        assert subprocess.check_output(["/usr/bin/xattr", "-p", attribute, str(config)]) == b"present\n"
    assert config.read_text() == original


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS ACL metadata staging")
def test_hook_edits_stage_acl_protected_config_in_private_dir_and_copy_acl_before_fchmod(
    tmp_path: Path, monkeypatch
) -> None:
    import ctypes

    parent = tmp_path / "claude"
    parent.mkdir(mode=0o755)
    parent.chmod(0o755)
    config = parent / "settings.json"
    log = tmp_path / "state/claude.jsonl"
    original = '{"theme":"dark"}'
    config.write_text(original)
    config.chmod(0o644)
    subprocess.run(["/bin/chmod", "+a", "user:nobody deny read", str(config)], check=True)
    subprocess.run(["/usr/bin/xattr", "-w", "com.example.acl-stage", "yes", str(config)], check=True)

    events: list[tuple[str, int]] = []
    real_fchmod = os.fchmod
    real_cdll = ctypes.CDLL
    seen_stage_modes: list[int] = []

    def tracking_fchmod(fd: int, mode: int) -> None:
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode) and mode == 0o644:
            events.append(("fchmod", mode))
            for entry in parent.iterdir():
                if entry.name.endswith(".stage") and entry.is_dir():
                    seen_stage_modes.append(stat.S_IMODE(entry.lstat().st_mode))
        real_fchmod(fd, mode)

    def tracking_cdll(name, *args, **kwargs):
        lib = real_cdll(name, *args, **kwargs)
        real_fcopyfile = lib.fcopyfile

        class _Proxy:
            def __getattr__(self, item):
                if item == "fcopyfile":
                    def _call(src_fd, dst_fd, state, flags):
                        events.append(("fcopyfile", stat.S_IMODE(os.fstat(dst_fd).st_mode)))
                        return real_fcopyfile(src_fd, dst_fd, state, flags)
                    return _call
                return getattr(lib, item)

        return _Proxy()

    monkeypatch.setattr(os, "fchmod", tracking_fchmod)
    monkeypatch.setattr(ctypes, "CDLL", tracking_cdll)

    assert install_claude_hooks(log, config, python_executable="python3").changed
    assert events == [("fcopyfile", 0o600), ("fchmod", 0o644)]
    assert seen_stage_modes == [0o700]
    assert stat.S_IMODE(config.stat().st_mode) == 0o644
    # By number: with names, ``ls`` asks macOS who that is, and on a busy Mac
    # the answer can be missing. This is the fixed id of the ``nobody`` account.
    listed = subprocess.check_output(["/bin/ls", "-len", str(config)], text=True)
    assert "FFFFEEEE-DDDD-CCCC-BBBB-AAAAFFFFFFFE deny read" in listed
    assert subprocess.check_output(["/usr/bin/xattr", "-p", "com.example.acl-stage", str(config)]) == b"yes\n"
    assert not any(entry.name.endswith((".stage", ".tmp")) for entry in parent.iterdir())


@pytest.mark.parametrize("replace", [False, True], ids=["in-place", "rename"])
def test_hook_install_preserves_an_editor_save_during_scratch_sync(tmp_path: Path, monkeypatch, replace: bool) -> None:
    config = tmp_path / "claude/settings.json"
    log = tmp_path / "state/claude.jsonl"
    _private_file(config, '{"theme":"dark"}')
    replacement = '{"theme":"changed during sync"}'
    real_fsync = os.fsync
    saved = False

    def save_while_syncing(descriptor: int) -> None:
        nonlocal saved
        real_fsync(descriptor)
        opened = os.fstat(descriptor)
        if saved or not any(opened.st_ino == path.stat().st_ino for path in config.parent.glob("settings.json.*.tmp")):
            return
        saved = True
        if replace:
            editor = config.with_name("editor-save")
            _private_file(editor, replacement)
            editor.replace(config)
        else:
            config.write_text(replacement)

    monkeypatch.setattr(os, "fsync", save_while_syncing)
    with pytest.raises(OSError, match="changed during transaction"):
        install_claude_hooks(log, config, python_executable="python3")
    assert saved
    assert config.read_text() == replacement
    _assert_no_installer_scratch(tmp_path)


@pytest.mark.parametrize("original", [
    '["features"]\nfoo = true\n',
    '[ features ]\nhooks = false\n',
    'features = { hooks = false }\nmodel = "fixture"\n',
    'features = { other = true }\nmodel = "fixture"\n',
    'features.hooks = false\nmodel = "fixture"\n',
    'features.other = true\nmodel = "fixture"\n',
    "[ 'features' ] # people can quote table names\n'hooks' = false # keep my note\n",
    '[features]\n"hooks" = false # keep my note\n',
])
def test_codex_accepts_valid_feature_spellings_and_keeps_the_original_bytes(tmp_path: Path, original: str) -> None:
    config = tmp_path / "codex/config.toml"
    log = tmp_path / "state/codex.jsonl"
    _private_file(config, original)
    parsed = tomllib.loads(original)
    assert install_codex_hooks(log, config).changed
    assert tomllib.loads(config.read_text())["features"] == {**parsed["features"], "hooks": True}
    assert uninstall_provider_hooks("codex", config_path=config, log_path=log).changed
    assert config.read_bytes() == original.encode()


@pytest.mark.parametrize("original", ["[features]", "[features]\nfoo = true"])
def test_codex_install_keeps_unterminated_features_table_valid(tmp_path: Path, original: str) -> None:
    config = tmp_path / "codex" / "config.toml"
    log = tmp_path / "state" / "codex.jsonl"
    _private_file(config, original)

    assert install_codex_hooks(log, config).changed

    installed = tomllib.loads(config.read_text())
    assert installed["features"] == {**tomllib.loads(original)["features"], "hooks": True}


@pytest.mark.parametrize(
    ("provider", "event"),
    [("claude", "PreToolUse"), ("grok", "PreToolUse"), ("devin", "PreToolUse")],
)
def test_shared_json_hook_edits_keep_unknown_entries_and_utf8(
    tmp_path: Path, provider: str, event: str
) -> None:
    config = tmp_path / provider / "settings.json"
    log = tmp_path / "state" / f"{provider}.jsonl"
    entries = [{"matcher": "Bash", "command": "echo café"}, {"hooks": []}, "custom", {"hooks": [17]}]
    original = {"label": "café 🚀", "hooks": {event: entries}}
    _private_file(config, json.dumps(original, ensure_ascii=False, indent=2) + "\n")

    assert install_provider_hooks(provider, config_path=config, log_path=log).changed
    installed = config.read_text()
    assert ("café 🚀" in installed, json.loads(installed)["hooks"][event][:-1]) == (True, entries)

    assert uninstall_provider_hooks(provider, config_path=config, log_path=log).changed
    assert json.loads(config.read_text()) == original
    assert "café 🚀" in config.read_text()


@pytest.mark.parametrize("jrbar_first", [False, True])
def test_codex_uninstall_keeps_foreign_hooks_and_only_their_trust(tmp_path: Path, jrbar_first: bool) -> None:
    from jrbar.codex_hook_trust import hook_state_key, trusted_hashes_for_config
    from jrbar.install import uninstall_codex_hooks, update_codex_trusted_hashes

    config = tmp_path / "codex" / "config.toml"
    old_log = tmp_path / "old" / "codex.jsonl"
    foreign = f'[[hooks.Stop.hooks]]\ncommand = "echo {old_log}"\n'
    owned = f'[[hooks.Stop.hooks]]\ncommand = "/fixture/jrbar-hook --provider codex --log {old_log}"\n'
    text = "[features]\nhooks = true\n\n[[hooks.Stop]]\n"
    text += owned + foreign if jrbar_first else foreign + owned
    old_foreign_key = hook_state_key(config, "Stop", 0, int(jrbar_first))
    new_foreign_key = hook_state_key(config, "Stop", 0, 0)
    hashes = trusted_hashes_for_config(text, config, is_ours=lambda _command: True)
    _private_file(config, update_codex_trusted_hashes(text, hashes))

    assert uninstall_codex_hooks(tmp_path / "new" / "codex.jsonl", config).changed

    installed = tomllib.loads(config.read_text())
    assert installed["hooks"]["Stop"] == [{"hooks": [{"command": f"echo {old_log}"}]}]
    assert installed["hooks"]["state"] == {new_foreign_key: {"trusted_hash": hashes[old_foreign_key]}}


def test_updating_codex_trust_keeps_an_unterminated_state_table_valid() -> None:
    from jrbar.install import update_codex_trusted_hashes

    original = '[hooks.state]\n[hooks.state."fixture:stop:0:0"]'
    updated = update_codex_trusted_hashes(original, {"fixture:stop:0:0": "sha256:fixture"})
    assert tomllib.loads(updated)["hooks"]["state"]["fixture:stop:0:0"]["trusted_hash"] == "sha256:fixture"


def test_codex_edits_tables_without_changing_markers_inside_user_text(tmp_path: Path) -> None:
    config = tmp_path / "codex/config.toml"
    log = tmp_path / "state/codex.jsonl"
    original = (
        "instructions = '''\n"
        "# >>> jrbar hooks >>>\n"
        "[[hooks.Stop]]\n[[hooks.Stop.hooks]]\n"
        'command = "/fixture/jrbar-hook --provider codex"\n'
        "[features]\n"
        "# <<< jrbar hooks <<<\n"
        "'''\n\n"
        "[features] # my flags\n"
        "sample = true\n"
    )
    _private_file(config, original)
    expected = tomllib.loads(original)

    assert install_codex_hooks(log, config).changed
    installed = tomllib.loads(config.read_text())
    assert installed["instructions"] == expected["instructions"]
    assert installed["features"] == {"sample": True, "hooks": True}

    assert uninstall_provider_hooks("codex", config_path=config, log_path=log).changed
    assert config.read_bytes() == original.encode()


@pytest.mark.parametrize("value", ["enabled", "{command: 'echo keep me'}", "true"])
def test_hermes_install_refuses_to_replace_an_unknown_event_value(tmp_path: Path, value: str) -> None:
    from jrbar.install import install_hermes_hooks

    config = tmp_path / "hermes" / "config.yaml"
    log = tmp_path / "state" / "hermes.jsonl"
    original = f"hooks:\n  pre_tool_call: {value}\n"
    _private_file(config, original)

    with pytest.raises(ValueError, match=r"hooks\.pre_tool_call"):
        install_hermes_hooks(log, config)

    assert config.read_text() == original
    assert not log.exists()


@pytest.mark.parametrize("in_place", [False, True])
def test_hook_uninstall_refuses_a_config_changed_after_reading(tmp_path, monkeypatch, in_place) -> None:
    from jrbar import install

    config = tmp_path / "claude" / "settings.json"
    log = tmp_path / "state" / "claude.jsonl"
    _private_file(config, '{"ui":"before"}')
    install_claude_hooks(log, config)
    changed_by_user = b'{"ui":"concurrent edit"}'
    remove = install.remove_claude_hooks_for_log

    def edit_during_remove(entries, target_log):
        if in_place:
            config.write_bytes(changed_by_user)
        else:
            outside = config.with_name("write-by-editor")
            outside.write_bytes(changed_by_user)
            outside.chmod(0o600)
            outside.replace(config)
        return remove(entries, target_log)

    monkeypatch.setattr(install, "remove_claude_hooks_for_log", edit_during_remove)
    with pytest.raises(OSError, match="changed"):
        uninstall_provider_hooks("claude", config_path=config, log_path=log)

    assert config.read_bytes() == changed_by_user


@pytest.mark.parametrize(
    ("stage", "patch_target"),
    (
        ("create scratch", "jrbar.private_io.os.open"),
        ("write", "jrbar.private_io._write_all"),
        ("fsync", "jrbar.private_io.os.fsync"),
        ("replace", "jrbar.private_io._replace_private_leaf"),
        ("directory fsync", "jrbar.install._fsync_provider_parent"),
    ),
)
def test_claude_install_failure_before_commit_preserves_original_config(
    tmp_path: Path,
    stage: str,
    patch_target: str,
) -> None:
    """Deleting rollback or reordering a write would expose a partial install."""
    config = tmp_path / "claude" / "settings.json"
    log = tmp_path / "state" / "claude.jsonl"
    original = '{\n  "permissions": {"allow": ["Bash(date)"]}\n}\n'
    _private_file(config, original)
    _private_log(log)

    if stage == "create scratch":
        real_open = os.open

        def fail_scratch(path, flags, mode=0o777, *, dir_fd=None):
            if str(path).startswith("settings.json.") and str(path).endswith(".tmp"):
                raise OSError(stage)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        effect = fail_scratch
    elif stage == "write":
        from jrbar.private_io import _write_all as real_write_all

        def fail_config_write(descriptor: int, data: bytes):
            if b'"hooks"' in data:
                raise OSError(stage)
            return real_write_all(descriptor, data)

        effect = fail_config_write
    elif stage == "fsync":
        real_fsync = os.fsync

        def fail_config_fsync(descriptor: int):
            info = os.fstat(descriptor)
            if stat.S_ISREG(info.st_mode) and info.st_size > len(original):
                raise OSError(stage)
            return real_fsync(descriptor)

        effect = fail_config_fsync
    elif stage == "replace":
        from jrbar.private_io import _replace_private_leaf as real_replace

        def fail_config_replace(scratch_name: str, target_name: str, parent_descriptor: int):
            if target_name == config.name:
                raise OSError(stage)
            return real_replace(scratch_name, target_name, parent_descriptor)

        effect = fail_config_replace
    else:
        effect = OSError(stage)

    patch_options = {"create": True} if patch_target.startswith("jrbar.install") else {}
    with (
        patch(patch_target, side_effect=effect, **patch_options),
        pytest.raises(OSError, match=stage),
    ):
        install_claude_hooks(log, config, python_executable="python3")

    assert config.read_text() == original
    assert log.read_text() == ""
    assert list(config.parent.glob(f"{config.name}.bak.*")) == []
    _assert_no_installer_scratch(tmp_path)


def test_codex_trust_refresh_failure_rolls_back_only_this_provider__and_1_more(tmp_path: Path) -> None:
    # --- scenario: codex_trust_refresh_failure_rolls_back_only_this_provider
    """Publishing hooks before trust refresh must not leave an untrusted partial config."""
    config = tmp_path / "codex" / "config.toml"
    log = tmp_path / "state" / "codex.jsonl"
    sibling = tmp_path / "claude" / "settings.json"
    original = "# user comment\n[features]\njs_repl = false\n"
    sibling_original = '{"unrelated": true}\n'
    _private_file(config, original)
    _private_file(sibling, sibling_original)
    _private_log(log)

    # The refresh only reaches Codex when a Codex binary exists; without
    # one it is CLI_NOT_FOUND and never raises. Name one, or this passes
    # only on a Mac that happens to have Codex installed (CI has none).
    with (
        patch("jrbar.install.should_refresh_codex_hook_trust", return_value=True),
        patch("jrbar.install.local_codex_hook_hashes", return_value={}),
        patch("jrbar.install.codex_cli_path", return_value=Path("/usr/bin/codex")),
        patch("jrbar.install.resolve_codex_hook_hashes", side_effect=OSError("trust refresh")),
        pytest.raises(OSError, match="trust refresh"),
    ):
        install_codex_hooks(log, config, python_executable="python3")

    assert config.read_text() == original
    assert sibling.read_text() == sibling_original
    assert log.read_text() == ""
    _assert_no_installer_scratch(tmp_path)

    # --- scenario: claude_post_verify_failure_rolls_back_config_and_preserves_log
    """Removing post-verify or rollback would report or retain an unverified install."""
    config = tmp_path / "claude" / "settings.json"
    log = tmp_path / "state" / "claude.jsonl"
    original = '{"permissions": {"allow": ["Bash(date)"]}}\n'
    _private_file(config, original)
    _private_log(log)

    with (
        patch(
            "jrbar.install._verify_provider_install",
            side_effect=OSError("post-verify"),
            create=True,
        ),
        pytest.raises(OSError, match="post-verify"),
    ):
        install_claude_hooks(log, config, python_executable="python3")

    assert config.read_text() == original
    assert log.read_text() == ""
    _assert_no_installer_scratch(tmp_path)



def test_rollback_failure_is_reported_without_overwriting_replacement(tmp_path: Path) -> None:
    """A rollback must never clobber a leaf another actor replaced after publish."""
    config = tmp_path / "claude" / "settings.json"
    log = tmp_path / "state" / "claude.jsonl"
    original = '{"permissions": {"allow": ["Bash(date)"]}}\n'
    replacement = '{"replacement": true}\n'
    _private_file(config, original)
    _private_log(log)

    def replace_before_verification(*_args, **_kwargs):
        config.unlink()
        config.write_text(replacement)
        config.chmod(0o600)
        raise OSError("post-verify")

    with (
        patch(
            "jrbar.install._verify_provider_install",
            side_effect=replace_before_verification,
            create=True,
        ),
        pytest.raises(OSError, match="rollback failed"),
    ):
        install_claude_hooks(log, config, python_executable="python3")

    assert config.read_text() == replacement
    assert log.read_text() == ""
    _assert_no_installer_scratch(tmp_path)


@pytest.mark.parametrize(
    "mutation",
    (
        "symlink",
        "hardlink",
        "non_owner",
        "permissive_file",
        "permissive_parent",
        "oversize",
        "duplicate_key",
        "unexpected_schema",
    ),
)
def test_json_installer_validate_stage_refuses_unsafe_config_without_mutation(
    tmp_path: Path,
    mutation: str,
) -> None:
    """Weakening config validation would let unsafe or ambiguous input be rewritten."""
    config = tmp_path / "claude" / "settings.json"
    log = tmp_path / "state" / "claude.jsonl"
    _private_file(config, '{"permissions": {"allow": ["Bash(date)"]}}\n')
    _private_log(log)
    outside = tmp_path / "outside.json"
    outside.write_text("outside stays")

    if mutation == "symlink":
        config.unlink()
        config.symlink_to(outside)
    elif mutation == "hardlink":
        config.unlink()
        os.link(outside, config)
    elif mutation == "non_owner":
        real_lstat = Path.lstat

        def wrong_owner(path: Path):
            info = real_lstat(path)
            if Path(path) == config:
                values = list(info)
                values[4] = os.getuid() + 1
                return os.stat_result(values)
            return info

        context = patch.object(Path, "lstat", autospec=True, side_effect=wrong_owner)
    elif mutation == "permissive_file":
        config.chmod(0o666)
    elif mutation == "permissive_parent":
        config.parent.chmod(0o777)
    elif mutation == "oversize":
        config.write_bytes(b" " * (MAX_CONFIG_BYTES + 1))
    elif mutation == "duplicate_key":
        config.write_text('{"hooks": {}, "hooks": {}}\n')
    else:
        config.write_text('[]\n')

    original = config.lstat()
    original_bytes = None if config.is_symlink() else config.read_bytes()
    context = context if mutation == "non_owner" else patch("jrbar.install._NOOP", create=True)
    with context, pytest.raises((OSError, ValueError, json.JSONDecodeError)):
        install_claude_hooks(log, config, python_executable="python3")

    current = config.lstat()
    assert (current.st_dev, current.st_ino) == (original.st_dev, original.st_ino)
    if original_bytes is not None:
        assert config.read_bytes() == original_bytes
    assert outside.read_text() == "outside stays"
    assert log.read_text() == ""


def test_config_growth_during_bounded_read_is_refused_before_mutation(tmp_path: Path) -> None:
    """Removing the growth cap would allow an attacker-expanded config to be installed."""
    config = tmp_path / "claude" / "settings.json"
    log = tmp_path / "state" / "claude.jsonl"
    _private_file(config, "{}\n")
    _private_log(log)
    real_read = os.read
    grew = False

    def grow_then_read(descriptor: int, size: int) -> bytes:
        nonlocal grew
        if not grew:
            with config.open("ab") as stream:
                stream.write(b" " * (MAX_CONFIG_BYTES + 1))
            grew = True
        return real_read(descriptor, size)

    with (
        patch("jrbar.private_io.os.read", side_effect=grow_then_read),
        pytest.raises(OSError, match="maximum size"),
    ):
        install_claude_hooks(log, config, python_executable="python3")

    assert log.read_text() == ""


def test_parent_swap_after_publish_is_rolled_back_through_the_held_parent(
    tmp_path: Path,
) -> None:
    """Path-based rollback after a parent swap would miss or overwrite the wrong leaf."""
    parent = tmp_path / "claude"
    held_parent = tmp_path / "claude-held"
    outside = tmp_path / "outside"
    config = parent / "settings.json"
    log = tmp_path / "state" / "claude.jsonl"
    original = '{"permissions": {"allow": ["Bash(date)"]}}\n'
    _private_file(config, original)
    _private_log(log)
    outside.mkdir(mode=0o700)
    swapped = False

    def swap_before_directory_fsync(*_args) -> None:
        nonlocal swapped
        if not swapped:
            parent.rename(held_parent)
            parent.symlink_to(outside, target_is_directory=True)
            swapped = True
        raise OSError("parent swap")

    with (
        patch(
            "jrbar.install._fsync_provider_parent",
            side_effect=swap_before_directory_fsync,
            create=True,
        ),
        pytest.raises(OSError, match="parent swap"),
    ):
        install_claude_hooks(log, config, python_executable="python3")

    assert (held_parent / config.name).read_text() == original
    assert list(outside.iterdir()) == []
    assert parent.is_symlink()


def test_openclaw_late_write_failure_rolls_back_all_provider_owned_files__and_1_more(tmp_path: Path) -> None:
    # --- scenario: openclaw_late_write_failure_rolls_back_all_provider_owned_files
    """Treating coordinated OpenClaw leaves independently would retain a partial provider install."""
    config = tmp_path / "openclaw" / "openclaw.json"
    log = tmp_path / "state" / "openclaw.jsonl"
    hook_dir = config.parent / "hooks" / "sidepulse-status"
    handler = hook_dir / "handler.ts"
    hook_md = hook_dir / "HOOK.md"
    original = '{"gateway": {"port": 18789}, "unrelated": true}\n'
    _private_file(config, original)
    _private_log(log)

    from jrbar.private_io import _write_all as real_write_all

    def fail_hook_md(descriptor: int, data: bytes):
        if b"# JR-Bar Status" in data:
            raise OSError("late write")
        return real_write_all(descriptor, data)

    with (
        patch("jrbar.private_io._write_all", side_effect=fail_hook_md),
        pytest.raises(OSError, match="late write"),
    ):
        install_openclaw_hooks(log, config, python_executable="python3")

    assert config.read_text() == original
    assert not handler.exists()
    assert not hook_md.exists()
    assert log.read_text() == ""
    _assert_no_installer_scratch(tmp_path)

    # --- scenario: provider_install_failure_does_not_mutate_sibling_provider
    """Sharing one install transaction across providers would couple their mutations."""
    claude_config = tmp_path / "claude" / "settings.json"
    codex_config = tmp_path / "codex" / "config.toml"
    claude_log = tmp_path / "state" / "claude.jsonl"
    original_codex = "# sibling provider remains byte-identical\n"
    _private_file(claude_config, '{"hooks": {}, "hooks": {}}\n')
    _private_file(codex_config, original_codex)
    _private_log(claude_log)

    with pytest.raises(ValueError, match="duplicate"):
        # sys.executable, not "python3": the registration gate probe-runs
        # the command first, and the system python3 (no sidepulse) is now
        # correctly refused before validation ever sees the config.
        install_provider_hooks(
            "claude",
            log_path=claude_log,
            config_path=claude_config,
            python_executable=sys.executable,
        )

    assert codex_config.read_text() == original_codex



def test_provider_edit_receipts_do_not_accumulate_after_config_changes(tmp_path: Path, monkeypatch) -> None:
    from jrbar.state_paths import default_state_dir

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    config = tmp_path / "claude/settings.json"
    log = tmp_path / "state/claude.jsonl"
    _private_log(log)
    for revision in range(8):
        original = json.dumps({"private": f"fixture-private-{revision}"}, indent=2) + "\n"
        _private_file(config, original)
        install_claude_hooks(log, config, python_executable="python3")

    assert list(config.parent.glob(f"{config.name}.bak.*")) == []
    receipts = list((default_state_dir() / "hook-edits").glob("*.json"))
    assert len(receipts) == 1
    assert "fixture-private" not in receipts[0].read_text()
    assert uninstall_provider_hooks("claude", config_path=config, log_path=log).changed
    assert config.read_text() == original
    assert not receipts[0].exists()


@pytest.mark.parametrize(
    ("provider", "filename", "original"),
    (
        ("codex", "config.toml", "# preserve codex comment\n"),
        ("claude", "settings.json", '{"unrelated": true}\n'),
        ("grok", "jrbar.json", '{"unrelated": true}\n'),
        ("devin", "hooks.json", '{"unrelated": true}\n'),
        ("cursor", "hooks.json", '{"unrelated": true}\n'),
        ("hermes", "config.yaml", "# preserve hermes comment\nunrelated: true\n"),
        ("openclaw", "openclaw.json", '{"unrelated": true}\n'),
        ("opencode", "jrbar.js", None),
    ),
)
def test_each_provider_post_verify_failure_rolls_back_only_its_owned_files(
    tmp_path: Path,
    provider: str,
    filename: str,
    original: str | None,
) -> None:
    """Bypassing the transaction in any provider would leave its partial install."""
    target = tmp_path / provider / filename
    log = tmp_path / "state" / f"{provider}.jsonl"
    if original is not None:
        _private_file(target, original)
    _private_log(log)
    kwargs = {
        "log_path": log,
        "python_executable": sys.executable,
        "plugin_path" if provider == "opencode" else "config_path": target,
    }

    with (
        patch("jrbar.install._verify_provider_install", side_effect=OSError("post-verify")),
        pytest.raises(OSError, match="post-verify"),
    ):
        install_provider_hooks(provider, **kwargs)

    if original is None:
        assert not target.exists()
    else:
        assert target.read_text() == original
    if provider == "openclaw":
        assert not (target.parent / "hooks" / "sidepulse-status").exists()
    assert log.read_text() == ""


def test_purge_leaves_handmade_provider_backups_alone(tmp_path: Path) -> None:
    from jrbar.install import purge_config_backups

    config = tmp_path / "settings.json"
    _private_file(config, "{}")
    manual = config.with_name(f"{config.name}.bak.before-experiment")
    manual.write_text("hand-made copy")
    generated = config.with_name(f"{config.name}.bak.20260101T000000.000000Z.1.2." + "a" * 32)
    generated.write_text("previous installer copy")

    assert purge_config_backups(config) == [generated]
    assert manual.read_text() == "hand-made copy"
    assert not generated.exists()


def test_codex_removes_old_shim_after_log_moves_but_keeps_user_pipeline(tmp_path: Path) -> None:
    from jrbar.install import uninstall_codex_hooks

    path = tmp_path / "config.toml"
    owned = "/fixture/bin/jrbar-hook --provider codex --log /fixture/old.jsonl"
    pipeline = f"{owned} && echo own-hook"
    start = '[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ncommand = '
    _private_file(path, f'{start}{owned!r}\n{start}{pipeline!r}\n')

    assert uninstall_codex_hooks(config_path=path, log_path=tmp_path / "new.jsonl").changed
    hooks = tomllib.loads(path.read_text())["hooks"]["Stop"]
    assert [group["hooks"][0]["command"] for group in hooks] == [pipeline]


def test_codex_uninstall_removes_its_trust_at_the_old_index(tmp_path: Path) -> None:
    from jrbar.codex_hook_trust import trusted_hashes_for_config
    from jrbar.install import uninstall_codex_hooks, update_codex_trusted_hashes

    path = tmp_path / "config.toml"
    start = '[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ncommand = '
    kept = f"{start}'echo keep-me'\n"
    removed = f"{start}'echo removed-before-uninstall'\n"
    owned = f"{start}'/fixture/bin/jrbar-hook --provider codex --log /fixture/old.jsonl'\n"
    hashes = trusted_hashes_for_config(kept + removed + owned, path, is_ours=lambda command: "jrbar-hook" in command)
    config = update_codex_trusted_hashes(kept + removed + owned, hashes)
    _private_file(path, config.replace(removed, ""))

    assert uninstall_codex_hooks(config_path=path, log_path=tmp_path / "new.jsonl").changed
    assert tomllib.loads(path.read_text())["hooks"] == tomllib.loads(kept)["hooks"]
