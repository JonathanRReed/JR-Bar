"""Installing the Claude statusLine never clobbers someone else's.

All of this runs against a Claude settings file in a temporary folder; the
real ~/.claude is never touched.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from jrbar.claude_statusline_source import (
    StatusLineInstallError,
    install_statusline,
    is_ours,
    uninstall_statusline,
)


@pytest.fixture
def places(tmp_path: Path) -> tuple[Path, Path, Path]:
    settings = tmp_path / "claude" / "settings.json"
    settings.parent.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    shim = tmp_path / "JR-Bar.app" / "Contents" / "Helpers" / "jrbar-hook"
    shim.parent.mkdir(parents=True)
    shim.write_text("#!/bin/sh\n")
    return settings, state, shim


def _read(path: Path) -> dict:
    return json.loads(path.read_text())


def test_a_fresh_install_adds_ours_and_uninstall_removes_it(places) -> None:
    settings, state, shim = places
    settings.write_text(json.dumps({"hooks": {"Stop": []}, "theme": "dark"}))

    result = install_statusline(shim=shim, settings_path=settings, state_dir=state)

    data = _read(settings)
    assert result["changed"] and not result["wrapped"]
    assert is_ours(data["statusLine"])
    assert shlex.split(data["statusLine"]["command"]) == [str(shim), "--statusline"]
    assert data["theme"] == "dark" and data["hooks"] == {"Stop": []}
    # Installing again changes nothing.
    assert install_statusline(shim=shim, settings_path=settings, state_dir=state)["changed"] is False

    undone = uninstall_statusline(settings_path=settings, state_dir=state)

    assert undone == {"changed": True, "restored": False, "settings": str(settings)}
    assert "statusLine" not in _read(settings)
    assert _read(settings)["theme"] == "dark"


def test_an_existing_statusline_is_never_clobbered(places) -> None:
    settings, state, shim = places
    theirs = {"type": "command", "command": "bun x ccusage statusline", "padding": 1}
    settings.write_text(json.dumps({"statusLine": theirs}))
    before = settings.read_text()

    with pytest.raises(StatusLineInstallError, match="--wrap"):
        install_statusline(shim=shim, settings_path=settings, state_dir=state)

    assert settings.read_text() == before


def test_settings_gets_its_own_words_and_a_line_it_cannot_keep_is_refused_before_asking(places, monkeypatch) -> None:
    import jrbar.claude_statusline_source as source
    import jrbar.install as install

    settings, state, shim = places
    monkeypatch.setattr(install, "hook_shim_path", lambda: shim)
    monkeypatch.setattr(source, "claude_settings_path", lambda *_args, **_kwargs: settings)
    monkeypatch.setattr("jrbar.state_paths.default_state_dir", lambda: state)
    applied: list[bool] = []
    monkeypatch.setattr(source, "_apply_source_setting", lambda _controller, value: applied.append(value))

    settings.write_text(json.dumps({"statusLine": {"type": "command", "command": "bun x ccusage statusline"}}))
    asked = source.core_install_command(None, {"wrap": False})
    assert asked["installed"] is False and asked["needs_wrap"] is True
    assert "--wrap" not in asked["message"] and "Run again" not in asked["message"]

    # A status line that isn't a command can't be kept, so the reply is a
    # refusal Settings shows, not a question whose yes would fail.
    settings.write_text(json.dumps({"statusLine": {"type": "static", "text": "hi"}}))
    before = settings.read_text()
    for wrap in (False, True):
        refused = source.core_install_command(None, {"wrap": wrap})
        assert refused["installed"] is False and refused["needs_wrap"] is False
        assert "isn't a command" in refused["message"]
    assert settings.read_text() == before
    assert applied == []


def test_wrap_then_unwrap_restores_it_exactly(places) -> None:
    settings, state, shim = places
    theirs = {"type": "command", "command": "bash ~/.claude/my status.sh", "padding": 1, "refreshInterval": 5}
    settings.write_text(json.dumps({"statusLine": theirs, "model": "opus"}))

    result = install_statusline(shim=shim, settings_path=settings, state_dir=state, wrap=True)

    wrapped = _read(settings)["statusLine"]
    assert result["wrapped"]
    assert shlex.split(wrapped["command"]) == [str(shim), "--statusline", "--then", "bash ~/.claude/my status.sh"]
    assert wrapped["padding"] == 1 and wrapped["refreshInterval"] == 5

    undone = uninstall_statusline(settings_path=settings, state_dir=state)

    assert undone["restored"] is True
    assert _read(settings) == {"statusLine": theirs, "model": "opus"}


def test_unwrap_restores_the_command_without_a_backup(places) -> None:
    settings, state, shim = places
    theirs = {"type": "command", "command": "echo hi"}
    settings.write_text(json.dumps({"statusLine": theirs}))
    install_statusline(shim=shim, settings_path=settings, state_dir=state, wrap=True)
    assert not (state / "claude-statusline-backup.json").exists()

    uninstall_statusline(settings_path=settings, state_dir=state)

    assert _read(settings)["statusLine"] == theirs


def test_uninstall_leaves_someone_elses_statusline_alone(places) -> None:
    settings, state, _shim = places
    theirs = {"type": "command", "command": "starship prompt"}
    settings.write_text(json.dumps({"statusLine": theirs}))

    result = uninstall_statusline(settings_path=settings, state_dir=state)

    assert result["changed"] is False
    assert _read(settings)["statusLine"] == theirs


def test_a_missing_settings_file_is_created_and_a_dry_run_writes_nothing(places) -> None:
    settings, state, shim = places

    dry = install_statusline(shim=shim, settings_path=settings, state_dir=state, dry_run=True)
    assert dry["changed"] and not settings.exists()

    install_statusline(shim=shim, settings_path=settings, state_dir=state)
    assert is_ours(_read(settings)["statusLine"])


def test_the_cli_routes_install_and_refuses_without_wrap(places, monkeypatch, capsys) -> None:
    from jrbar import claude_statusline_source
    from jrbar.cli_entry import jrbar_main

    settings, _state, shim = places
    settings.write_text(json.dumps({"statusLine": {"type": "command", "command": "echo mine"}}))
    monkeypatch.setattr("jrbar.install.hook_shim_path", lambda: shim)
    flips: list[bool] = []
    monkeypatch.setattr(claude_statusline_source, "_set_source_setting", flips.append)

    code = jrbar_main(["agent-monitor", "install", "claude-statusline", "--settings", str(settings)])
    assert code == 1
    assert "--wrap" in capsys.readouterr().err
    assert flips == []

    code = jrbar_main(["agent-monitor", "install", "claude-statusline", "--wrap", "--settings", str(settings)])
    assert code == 0
    assert flips == [True]
    code = jrbar_main(["agent-monitor", "uninstall", "claude-statusline", "--settings", str(settings)])
    assert code == 0
    assert flips == [True, False]
    assert _read(settings)["statusLine"]["command"] == "echo mine"


@pytest.mark.parametrize("verb", ["install", "uninstall"])
def test_cli_respects_live_statusline_refusal(places, monkeypatch, capsys, short_tmp_path, verb) -> None:
    from jrbar.cli_entry import jrbar_main
    from jrbar.settings import default_settings_path
    from tests.test_cli_control import FakeCore

    settings, state, shim = places
    original = b'{"theme":"dark"}'
    if verb == "uninstall":
        original = json.dumps({"statusLine": {"type": "command", "command": f"{shim} --statusline"}}).encode()
    settings.write_bytes(original)
    monkeypatch.setattr("jrbar.install.hook_shim_path", lambda: shim)
    monkeypatch.setattr("jrbar.claude_statusline_source.claude_settings_path", lambda: settings)
    monkeypatch.setattr("jrbar.state_paths.default_state_dir", lambda: state)
    preferences = default_settings_path()
    preferences.parent.mkdir(parents=True, exist_ok=True)
    preferences.write_bytes(b'{"_seal":{"version":1},"claude_statusline_source":false}')
    sealed = preferences.read_bytes()
    socket_path = short_tmp_path / "core.sock"
    monkeypatch.setattr("jrbar.cli_control.default_socket_path", lambda: socket_path)
    refusal = {"ok": False, "error": {"code": "unauthenticated", "message": "Use JR-Bar Settings"}}
    core = FakeCore(socket_path, state={}, settings={}, replies={
        "set_setting": refusal,
        f"claude_statusline_{verb}": refusal,
    })
    try:
        code = jrbar_main(["agent-monitor", verb, "claude-statusline"])
    finally:
        core.close()

    assert code == 1
    assert "Settings" in capsys.readouterr().err
    assert settings.read_bytes() == original
    assert preferences.read_bytes() == sealed


def test_offline_install_leaves_sealed_statusline_settings_alone(places, monkeypatch, capsys) -> None:
    from jrbar.cli_entry import jrbar_main
    from jrbar.settings import default_settings_path

    settings, state, shim = places
    original = b'{"theme":"dark"}'
    settings.write_bytes(original)
    monkeypatch.setattr("jrbar.install.hook_shim_path", lambda: shim)
    monkeypatch.setattr("jrbar.claude_statusline_source.claude_settings_path", lambda: settings)
    monkeypatch.setattr("jrbar.state_paths.default_state_dir", lambda: state)
    monkeypatch.setattr("jrbar.cli_control.default_socket_path", lambda: state / "absent.sock")
    preferences = default_settings_path()
    preferences.parent.mkdir(parents=True, exist_ok=True)
    sealed = b'{"_seal":{"version":1},"claude_statusline_source":false}'
    preferences.write_bytes(sealed)

    assert jrbar_main(["agent-monitor", "install", "claude-statusline"]) == 1
    assert "Settings" in capsys.readouterr().err
    assert settings.read_bytes() == original
    assert preferences.read_bytes() == sealed


def test_statusline_install_preserves_a_concurrent_replacement(places, monkeypatch) -> None:
    from jrbar import claude_statusline_source as source

    settings, state, shim = places
    settings.write_bytes(b'{"theme":"before"}')
    original_builder = source.statusline_command
    changed_by_user = b'{"theme":"concurrent edit"}'

    def edit_during_install(*args, **kwargs):
        staged = settings.with_name("editor-save")
        staged.write_bytes(changed_by_user)
        staged.replace(settings)
        return original_builder(*args, **kwargs)

    monkeypatch.setattr(source, "statusline_command", edit_during_install)
    with pytest.raises(OSError, match="changed"):
        install_statusline(shim=shim, settings_path=settings, state_dir=state)

    assert settings.read_bytes() == changed_by_user
    assert not (state / "claude-statusline-backup.json").exists()


def test_statusline_uninstall_preserves_a_concurrent_replacement(places, monkeypatch) -> None:
    from jrbar import claude_statusline_source as source

    settings, state, shim = places
    settings.write_text('{"theme":"before"}')
    assert install_statusline(shim=shim, settings_path=settings, state_dir=state)["changed"]
    managed = source.is_ours
    edited = b'{"theme":"concurrent edit"}'

    def edit_after_read(entry):
        staged = settings.with_name("editor-save")
        staged.write_bytes(edited)
        staged.replace(settings)
        return managed(entry)

    monkeypatch.setattr(source, "is_ours", edit_after_read)
    with pytest.raises(OSError, match="changed"):
        uninstall_statusline(settings_path=settings, state_dir=state)

    assert settings.read_bytes() == edited


@pytest.mark.parametrize(
    ("argv", "puts_back"),
    [
        (["agent-monitor", "uninstall", "all"], True),
        (["agent-monitor", "uninstall"], True),
        (["agent-monitor", "uninstall", "claude", "--dry-run"], True),
        (["agent-monitor", "uninstall", "--claude-log", "/tmp/x.jsonl", "claude"], True),
        (["agent-monitor", "uninstall", "codex"], False),
    ],
)
def test_uninstalling_claudes_hooks_also_puts_back_its_status_line(
    places, monkeypatch, capsys, argv, puts_back
) -> None:
    """The README's by-hand steps are `uninstall all` and then delete the
    app: the status line must not be left pointing into the deleted app."""
    from jrbar import claude_statusline_source, cli, cli_entry

    settings, state, shim = places
    theirs = {"type": "command", "command": "echo mine"}
    settings.write_text(json.dumps({"statusLine": theirs}))
    install_statusline(shim=shim, settings_path=settings, state_dir=state, wrap=True)
    legacy: list[list[str]] = []
    monkeypatch.setattr(cli, "jrbar_main", lambda args: legacy.append(args) or 0)
    monkeypatch.setattr(claude_statusline_source, "claude_settings_path", lambda *_args, **_kwargs: settings)
    monkeypatch.setattr("jrbar.state_paths.default_state_dir", lambda: state)
    flips: list[bool] = []
    monkeypatch.setattr(claude_statusline_source, "_set_source_setting", flips.append)

    assert cli_entry.jrbar_main(argv) == 0

    assert legacy == [argv], "the hooks are removed as before"
    line = _read(settings)["statusLine"]
    if puts_back and "--dry-run" not in argv:
        assert line == theirs
        assert flips == [False]
        assert "put back your previous statusLine" in capsys.readouterr().out
    else:
        assert is_ours(line)
        assert flips == []


def test_jrbar_main_uninstall_all_still_restores_statusline_and_propagates_failure(
    monkeypatch,
) -> None:
    """One provider that could not be cleaned makes the legacy call return 1.
    The status line is still put back, and the command still exits 1."""
    from jrbar import claude_statusline_source, cli, cli_entry

    restores: list[bool] = []
    monkeypatch.setattr(cli, "jrbar_main", lambda args: 1)
    monkeypatch.setattr(
        claude_statusline_source,
        "uninstall_with_claude_hooks",
        lambda **kwargs: restores.append(kwargs["dry_run"]) or 0,
    )

    assert cli_entry.jrbar_main(["agent-monitor", "uninstall", "all"]) == 1
    assert restores == [False], "the status line restore ran"


def test_jrbar_main_uninstall_all_exits_1_when_only_the_statusline_restore_fails(
    monkeypatch,
) -> None:
    from jrbar import claude_statusline_source, cli, cli_entry

    restores: list[bool] = []
    monkeypatch.setattr(cli, "jrbar_main", lambda args: 0)
    monkeypatch.setattr(
        claude_statusline_source,
        "uninstall_with_claude_hooks",
        lambda **kwargs: restores.append(kwargs["dry_run"]) or 1,
    )

    assert cli_entry.jrbar_main(["agent-monitor", "uninstall", "all", "--dry-run"]) == 1
    assert restores == [True]
