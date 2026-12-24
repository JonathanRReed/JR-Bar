"""The uninstaller finds the app and the `jrbar` link where installs put them.

Installs go to ~/Applications and ~/.local/bin/jrbar, but the script used
to look only at /Applications and /usr/local/bin, so it missed both. The
dry run prints every step without sudo, which is what these tests read.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "uninstall-macos.sh"


def _fake_app(parent: Path, marker: Path | None = None) -> Path:
    app = parent / "JR-Bar.app"
    core = app / "Contents" / "Helpers" / "jrbar-core.app" / "Contents" / "MacOS" / "jrbar-core"
    core.parent.mkdir(parents=True)
    action = f"printf executed > '{marker}'" if marker is not None else "exit 0"
    core.write_text(f"#!/bin/sh\n{action}\n", encoding="utf-8")
    core.chmod(0o755)
    (app / "Contents" / "MacOS").mkdir(parents=True)
    return app


def _dry_run(home: Path, *extra: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(home),
        "JRBAR_HOME": str(home),
        # The script resolves this built-in macOS account with id. The
        # explicit temporary home above is the only home the dry run reads.
        "JRBAR_USER": "nobody",
        "JRBAR_RECEIPT_DIR": str(home / "receipts"),
        **(env_extra or {}),
    }
    return subprocess.run(
        ["/bin/bash", str(SCRIPT), "--dry-run", *extra],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_the_script_parses() -> None:
    result = subprocess.run(["/bin/bash", "-n", str(SCRIPT)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_a_real_run_still_insists_on_sudo(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("running as root")
    env = {"PATH": "/usr/bin:/bin", "JRBAR_HOME": str(tmp_path), "JRBAR_USER": "nobody"}
    result = subprocess.run(
        ["/bin/bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30, check=False
    )
    assert result.returncode == 2
    assert "sudo" in result.stderr


def test_dry_run_finds_the_home_install_and_removes_only_jrbar_links(tmp_path: Path) -> None:
    home = tmp_path / "home"
    app = _fake_app(home / "Applications")
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    ours = bin_dir / "jrbar"
    ours.symlink_to(app / "Contents" / "Helpers" / "jrbar-core.app" / "Contents" / "MacOS" / "jrbar-core")

    result = _dry_run(home)

    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert f"JR-Bar.app: {app}" in out
    assert f"would run: /bin/rm -f {ours}" in out
    assert f"would run: /bin/rm -rf {app}" in out
    assert "agent-monitor uninstall all" in out
    assert "Dry run: nothing was removed" in out
    # Nothing was actually touched.
    assert ours.is_symlink() and app.is_dir()


def test_dry_run_leaves_someone_elses_jrbar_alone(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _fake_app(home / "Applications")
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    other = bin_dir / "jrbar"
    other.symlink_to("/opt/homebrew/bin/something-else")

    result = _dry_run(home)

    assert result.returncode == 0, result.stderr
    assert f"Left existing {other} unchanged because JR-Bar does not own it." in result.stdout
    assert f"/bin/rm -f {other}" not in result.stdout


def test_a_link_into_a_moved_or_dev_bundle_counts_as_ours(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _fake_app(home / "Applications")
    link = tmp_path / "jrbar"
    link.symlink_to("/Volumes/Old/JR-Bar-dev.app/Contents/Helpers/jrbar-core.app/Contents/MacOS/jrbar-core")

    result = _dry_run(home, env_extra={"JRBAR_CLI_LINK": str(link)})

    assert result.returncode == 0, result.stderr
    assert f"would run: /bin/rm -f {link}" in result.stdout


def test_keep_app_and_purge_state(tmp_path: Path) -> None:
    home = tmp_path / "home"
    app = _fake_app(home / "Applications")

    result = _dry_run(home, "--keep-app", "--purge-state")

    assert result.returncode == 0, result.stderr
    assert f"/bin/rm -rf {app}" not in result.stdout
    assert f"{home}/.local/state/jrbar" in result.stdout


def test_without_a_home_install_it_falls_back_to_applications(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()

    result = _dry_run(home)

    assert result.returncode == 0, result.stderr
    assert "JR-Bar.app: /Applications/JR-Bar.app" in result.stdout


def test_claude_codes_status_line_is_put_back_before_the_app_goes(tmp_path: Path) -> None:
    """The status line points at a shim inside the bundle; deleting the app
    first would leave Claude Code running a missing program."""
    home = tmp_path / "home"
    app = _fake_app(home / "Applications")

    result = _dry_run(home)

    assert result.returncode == 0, result.stderr
    out = result.stdout
    statusline = out.index("agent-monitor uninstall claude-statusline")
    assert statusline < out.index("agent-monitor uninstall all") < out.index(f"/bin/rm -rf {app}")


def test_dry_run_never_executes_the_user_writable_helper(tmp_path: Path) -> None:
    home = tmp_path / "home"
    marker = tmp_path / "helper-executed"
    _fake_app(home / "Applications", marker)

    result = _dry_run(home)

    assert result.returncode == 0, result.stderr
    assert not marker.exists()
    assert "launchctl asuser" in result.stdout
    assert "status-bar uninstall-sleep-helper" not in result.stdout
    assert "sdejectguard uninstall --scope system" not in result.stdout


def test_even_dry_run_rejects_an_app_path_outside_supported_locations(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    unsafe = _fake_app(tmp_path / "other")

    result = _dry_run(home, env_extra={"JRBAR_APP_PATH": str(unsafe)})

    assert result.returncode == 2
    assert "Refusing unsafe JR-Bar application path" in result.stderr
    assert unsafe.is_dir()


@dataclass
class _RealFlow:
    result: subprocess.CompletedProcess
    helper_log: Path
    command_log: Path
    app: Path
    fixed_paths: dict[str, Path]
    fixed_directories: dict[str, Path]


def _real_flow(
    tmp_path: Path, *, fail_on: tuple[str, ...] = (), args: tuple[str, ...] = (),
    home_name: str = "fixture-home", trashed: bool = False, agent_jobs: bool = False,
    env_extra: dict[str, str] | None = None, switch_note: bool = False, put_back: bool = True,
) -> _RealFlow:
    """Run the script for real against stand-in tools, all inside tmp_path.

    ``fail_on`` lists helper command lines (as the fake core sees "$*") for
    which the fake core exits 1.
    """
    home = tmp_path / home_name
    helper_log = tmp_path / "helper.log"
    app = _fake_app(home / "Applications")
    core = app / "Contents" / "Helpers" / "jrbar-core.app" / "Contents" / "MacOS" / "jrbar-core"
    arms = "|".join(f'"{line}"' for line in fail_on)
    failure = (
        f'case "$*" in {arms}) echo "fake core: refusing a config" >&2; exit 1 ;; esac\n'
        if fail_on
        else ""
    )
    core.write_text(
        f"#!/bin/sh\nprintf '%s:%s\\n' \"${{FAKE_EFFECTIVE_USER:-unset}}\" \"$*\" >> '{helper_log}'\n{failure}",
        encoding="utf-8",
    )
    core.chmod(0o755)
    login_log = tmp_path / "commands.log"
    app_binary = app / "Contents" / "MacOS" / "JR-Bar"
    app_binary.write_text(
        f"#!/bin/sh\nprintf 'login-item %s\\n' \"$JRBAR_LOGIN_ITEM\" >> '{login_log}'\n",
        encoding="utf-8",
    )
    app_binary.chmod(0o755)
    if trashed:
        trash = home / ".Trash"
        trash.mkdir()
        app.rename(trash / app.name)
    bin_home = home / ".local/bin"
    bin_home.mkdir(parents=True)
    (bin_home / "jrbar").symlink_to(core)
    note = home / ".local/state/jrbar/menubar-switches.json"
    if switch_note:
        note.parent.mkdir(parents=True)
        note.write_text('{"version":1,"apps":{"net.example.chat":"off"}}')
    if agent_jobs:
        agents = home / "Library/LaunchAgents"
        agents.mkdir(parents=True)
        for label in ("com.jonathanreed.jrbar.core", "com.jonathanreed.jrbar.ui",
                      "com.jonathanreed.jrbar.sdejectguard", "io.sidepulse.sdejectguard"):
            (agents / f"{label}.plist").write_text("fixture")

    system_root = tmp_path / "system"
    fixed_paths = {
        "/etc/sudoers.d/jrbar-disablesleep": system_root / "etc/sudoers.d/jrbar-disablesleep",
        "/etc/sudoers.d/sidepulse-disablesleep": system_root / "etc/sudoers.d/sidepulse-disablesleep",
        "/Library/LaunchDaemons/com.jonathanreed.jrbar.sdejectguard.plist": system_root
        / "Library/LaunchDaemons/com.jonathanreed.jrbar.sdejectguard.plist",
        "/Library/LaunchDaemons/io.sidepulse.sdejectguard.plist": system_root
        / "Library/LaunchDaemons/io.sidepulse.sdejectguard.plist",
        "/Library/Application Support/JR-Bar/sd-eject-guard/JR-Bar SD Eject Guard": system_root
        / "Library/Application Support/JR-Bar/sd-eject-guard/JR-Bar SD Eject Guard",
        "/Library/Application Support/JR-Bar/sd-eject-guard/SidePulse Pro Eject Prevention": system_root
        / "Library/Application Support/JR-Bar/sd-eject-guard/SidePulse Pro Eject Prevention",
        "/Library/Application Support/JR-Bar/sd-eject-guard/sd_eject_guard": system_root
        / "Library/Application Support/JR-Bar/sd-eject-guard/sd_eject_guard",
        "/Library/Application Support/SidePulse/sd-eject-guard/JR-Bar SD Eject Guard": system_root
        / "Library/Application Support/SidePulse/sd-eject-guard/JR-Bar SD Eject Guard",
        "/Library/Application Support/SidePulse/sd-eject-guard/SidePulse Pro Eject Prevention": system_root
        / "Library/Application Support/SidePulse/sd-eject-guard/SidePulse Pro Eject Prevention",
        "/Library/Application Support/SidePulse/sd-eject-guard/sd_eject_guard": system_root
        / "Library/Application Support/SidePulse/sd-eject-guard/sd_eject_guard",
        "/var/db/jrbar": system_root / "var/db/jrbar",
        "/var/db/sidepulse": system_root / "var/db/sidepulse",
    }
    fixed_directories = {
        "/Library/Application Support/JR-Bar/sd-eject-guard": system_root
        / "Library/Application Support/JR-Bar/sd-eject-guard",
        "/Library/Application Support/SidePulse/sd-eject-guard": system_root
        / "Library/Application Support/SidePulse/sd-eject-guard",
    }
    for path in fixed_paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix or path.name in {"jrbar-disablesleep", "sidepulse-disablesleep"}:
            path.write_text("owned", encoding="utf-8")
        else:
            path.mkdir(exist_ok=True)

    bin_dir = tmp_path / "bin"
    command_log = tmp_path / "commands.log"

    def tool(name: str, body: str) -> Path:
        path = bin_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    fake_id = tool(
        "id",
        'if [ "$1" = -u ] && [ "$#" -eq 1 ]; then echo 0; else echo 501; fi',
    )
    fake_dscl = tool("dscl", f"printf '%s\\n' 'NFSHomeDirectory: {home}'")
    fake_rm = tool("rm", f"printf 'rm %s\\n' \"$*\" >> '{command_log}'")
    fake_rmdir = tool("rmdir", f"printf 'rmdir %s\\n' \"$*\" >> '{command_log}'")
    fake_pkgutil = tool("pkgutil", "exit 1")
    fake_pkill = tool("pkill", f"printf 'pkill %s\\n' \"$*\" >> '{command_log}'")
    fake_pgrep = tool("pgrep", "exit 1")
    clear = f"/bin/unlink '{note}'" if put_back else ":"
    fake_open = tool(
        "open", f"printf 'open as %s: %s\\n' \"$FAKE_EFFECTIVE_USER\" \"$*\" >> '{command_log}'\n{clear}")
    fake_pmset = tool("pmset", f"printf 'pmset %s\\n' \"$*\" >> '{command_log}'")
    seen = tmp_path / "security-seen"
    seen.mkdir()
    fake_security = tool(
        "security",
        f"""
if [ "$1" = dump-keychain ]; then
    cat <<'DUMP'
    "svce"<blob>="com.jonathanreed.jrbar.settings-seal"
    "svce"<blob>="com.jonathanreed.jrbar.provider.openai"
    "svce"<blob>="io.sidepulse.provider.openai"
    "svce"<blob>="com.example.somebody-elses-item"
DUMP
    exit 0
fi
if [ "$1" = delete-generic-password ]; then
    marker='{seen}/'"$3"
    if [ -e "$marker" ]; then exit 44; fi
    : > "$marker"
    printf 'security delete %s\\n' "$3" >> '{command_log}'
    exit 0
fi
exit 1
""",
    )
    fake_sudo = tool(
        "sudo",
        """
selected_user=missing
while [ "$#" -gt 0 ]; do
    case "$1" in
        -H) shift ;;
        -u) selected_user="$2"; shift 2 ;;
        *) break ;;
    esac
done
FAKE_EFFECTIVE_USER="$selected_user" exec "$@"
""",
    )
    fake_launchctl = tool(
        "launchctl",
        f"""
if [ "$1" = asuser ]; then
    shift 2
    exec "$@"
fi
printf 'launchctl %s\\n' "$*" >> '{command_log}'
exit 0
""",
    )

    copied = tmp_path / "uninstall-macos.sh"
    text = SCRIPT.read_text(encoding="utf-8")
    text = text.replace(":-/Applications}", f":-{tmp_path / 'system-apps'}}}")
    replacements = {
        "/usr/bin/id": str(fake_id),
        "/usr/bin/dscl": str(fake_dscl),
        "/bin/launchctl": str(fake_launchctl),
        "/usr/bin/sudo": str(fake_sudo),
        "/bin/rm": str(fake_rm),
        "/bin/rmdir": str(fake_rmdir),
        "/usr/sbin/pkgutil": str(fake_pkgutil),
        "/usr/bin/pkill": str(fake_pkill),
        "/usr/bin/pgrep": str(fake_pgrep),
        "/usr/bin/pmset": str(fake_pmset),
        "/usr/bin/open": str(fake_open),
        "/usr/bin/security": str(fake_security),
    }
    tool_placeholders: dict[str, str] = {}
    for index, source in enumerate(sorted(replacements, key=len, reverse=True)):
        placeholder = f"__JRBAR_TEST_TOOL_{index}__"
        text = text.replace(source, placeholder)
        tool_placeholders[placeholder] = replacements[source]
    for placeholder, target in tool_placeholders.items():
        text = text.replace(placeholder, target)
    path_replacements = {**fixed_paths, **fixed_directories}
    placeholders: dict[str, str] = {}
    for index, source in enumerate(sorted(path_replacements, key=len, reverse=True)):
        placeholder = f"__JRBAR_TEST_PATH_{index}__"
        text = text.replace(source, placeholder)
        placeholders[placeholder] = str(path_replacements[source])
    for placeholder, target in placeholders.items():
        text = text.replace(placeholder, target)
    copied.write_text(text, encoding="utf-8")
    copied.chmod(0o755)

    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "unused-root-home"),
        "JRBAR_USER": "fixture",
        "FAKE_EFFECTIVE_USER": "root",
        **(env_extra or {}),
    }
    result = subprocess.run(
        ["/bin/bash", str(copied), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    return _RealFlow(
        result=result,
        helper_log=helper_log,
        command_log=command_log,
        app=app,
        fixed_paths=fixed_paths,
        fixed_directories=fixed_directories,
    )


def test_real_flow_never_runs_the_user_writable_helper_for_root_cleanup(tmp_path: Path) -> None:
    flow = _real_flow(tmp_path)
    result = flow.result
    helper_log = flow.helper_log
    command_log = flow.command_log
    fixed_paths = flow.fixed_paths
    fixed_directories = flow.fixed_directories

    assert result.returncode == 0, result.stderr
    helper_calls = helper_log.read_text(encoding="utf-8").splitlines()
    assert helper_calls == [
        "fixture:agent-monitor uninstall claude-statusline",
        "fixture:agent-monitor uninstall all",
        "fixture:sdejectguard uninstall --scope user",
    ]
    assert all(not call.startswith("root:") for call in helper_calls)
    commands = command_log.read_text(encoding="utf-8")
    for target in fixed_paths.values():
        assert str(target) in commands
    for target in fixed_directories.values():
        assert f"rmdir {target}" in commands
    assert "status-bar uninstall-sleep-helper" not in commands
    assert "sdejectguard uninstall --scope system" not in commands


def test_uninstall_cleans_agents_links_and_state_after_app_was_trashed(tmp_path: Path) -> None:
    custom_state = tmp_path / "custom state"
    flow = _real_flow(
        tmp_path, args=("--purge-state",), home_name="fixture home", trashed=True, agent_jobs=True,
        env_extra={"XDG_STATE_HOME": str(custom_state)},
    )
    result = flow.result
    assert result.returncode == 1
    assert "bundled daemon is missing" in result.stderr
    assert "hook cleanup" in result.stderr
    assert not flow.helper_log.exists()
    commands = _command_log_text(flow)
    home = flow.app.parent.parent
    for label in ("com.jonathanreed.jrbar.core", "com.jonathanreed.jrbar.ui",
                  "com.jonathanreed.jrbar.sdejectguard", "io.sidepulse.sdejectguard"):
        plist = home / "Library/LaunchAgents" / f"{label}.plist"
        assert f"launchctl bootout gui/501 {plist}" in commands
    assert f"rm -f {home / '.local/bin/jrbar'}" in commands
    assert str(custom_state / "jrbar") in commands
    for path in ("Preferences/com.jonathanreed.jrbar.plist", "Logs/JR-Bar", "HTTPStorages/com.jonathanreed.jrbar"):
        assert str(home / "Library" / path) in commands


def test_purging_state_still_removes_hooks_with_an_older_helper(tmp_path: Path) -> None:
    flow = _real_flow(
        tmp_path, args=("--purge-state",), fail_on=("agent-monitor uninstall all --purge-backups",),
    )
    calls = flow.helper_log.read_text().splitlines()
    assert "fixture:agent-monitor uninstall all" in calls
    assert "fixture:agent-monitor uninstall all --purge-backups" not in calls
    assert "config backups" in flow.result.stderr
    assert flow.result.returncode == 1


def _command_log_text(flow: _RealFlow) -> str:
    return flow.command_log.read_text(encoding="utf-8") if flow.command_log.exists() else ""


def _assert_uninstall_continued(
    flow: _RealFlow, *, step: str, keep_app: bool = True, purge_state: bool = False,
) -> None:
    result = flow.result
    assert result.returncode == 1, result.stderr
    assert step in result.stderr
    commands = _command_log_text(flow)
    assert (f"rm -rf {flow.app}" not in commands) == keep_app
    if not purge_state:
        assert ".local/state/jrbar" not in commands
        assert str(flow.app.parent.parent / "Library/Application Support/JR-Bar") not in commands
    for target in flow.fixed_paths.values():
        assert str(target) in commands
    for target in flow.fixed_directories.values():
        assert f"rmdir {target}" in commands
    assert "JR-Bar integrations removed" not in result.stdout


def test_failed_hook_uninstall_reports_failure_after_other_cleanup(tmp_path: Path) -> None:
    flow = _real_flow(tmp_path, fail_on=("agent-monitor uninstall all",))

    _assert_uninstall_continued(flow, step="agent-monitor uninstall all")
    # The other hook steps still ran, so everything removable is removed.
    assert flow.helper_log.read_text(encoding="utf-8").splitlines() == [
        "fixture:agent-monitor uninstall claude-statusline",
        "fixture:agent-monitor uninstall all",
        "fixture:sdejectguard uninstall --scope user",
    ]
    assert "remaining JR-Bar entries" in flow.result.stderr


def test_failed_statusline_restore_keeps_the_app(tmp_path: Path) -> None:
    flow = _real_flow(tmp_path, fail_on=("agent-monitor uninstall claude-statusline",))

    _assert_uninstall_continued(flow, step="agent-monitor uninstall claude-statusline")
    assert flow.helper_log.read_text(encoding="utf-8").splitlines() == [
        "fixture:agent-monitor uninstall claude-statusline",
        "fixture:agent-monitor uninstall all",
        "fixture:sdejectguard uninstall --scope user",
    ]


def test_a_failed_user_guard_removal_allows_other_cleanup(tmp_path: Path) -> None:
    flow = _real_flow(tmp_path, fail_on=("sdejectguard uninstall --scope user",))

    _assert_uninstall_continued(flow, step="sdejectguard uninstall --scope user", keep_app=False)


def test_every_failed_hook_step_is_named(tmp_path: Path) -> None:
    flow = _real_flow(
        tmp_path,
        fail_on=("agent-monitor uninstall claude-statusline", "agent-monitor uninstall all"),
    )

    _assert_uninstall_continued(flow, step="agent-monitor uninstall claude-statusline")
    assert "agent-monitor uninstall all" in flow.result.stderr
    assert "sdejectguard" not in flow.result.stderr


def test_uninstall_keeps_the_helpers_until_config_cleanup_succeeds(tmp_path: Path) -> None:
    flow = _real_flow(tmp_path, args=("--purge-state",), fail_on=("agent-monitor uninstall all",))

    _assert_uninstall_continued(flow, step="agent-monitor uninstall all", purge_state=True)
    assert ".local/share/jrbar" not in _command_log_text(flow)
    assert "kept the app and helper" in flow.result.stderr


def test_uninstall_can_remove_the_app_if_the_person_accepts_leftover_hooks(tmp_path: Path) -> None:
    flow = _real_flow(tmp_path, args=("--force-remove-app",), fail_on=("agent-monitor uninstall all",))

    _assert_uninstall_continued(flow, step="agent-monitor uninstall all", keep_app=False)
    assert "kept the app" not in flow.result.stderr


def test_a_dry_run_is_not_stopped_by_the_hook_guard(tmp_path: Path) -> None:
    """The guard changes nothing in a dry run: every step is still printed
    and the exit is 0, because a dry run runs no helper."""
    home = tmp_path / "home"
    _fake_app(home / "Applications")

    result = _dry_run(home)

    assert result.returncode == 0, result.stderr
    assert "was kept" not in result.stderr
    assert "Dry run: nothing was removed" in result.stdout


def test_an_app_that_must_be_killed_cannot_be_opened_again_by_its_daemon(tmp_path: Path) -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    start = text.index("quit_process() {")
    function = text[start:text.index("\n}\n", start) + 3]
    for tool, stand_in in {"/usr/bin/pkill": "killed", "/usr/bin/pgrep": "true", "/bin/sleep": "true"}.items():
        function = function.replace(tool, stand_in)
    # The kills throw their output away, so the stand-in writes to a file.
    log = tmp_path / "killed"
    prelude = f'DRY_RUN=0; TARGET_UID=501; act() {{ "$@"; }}; killed() {{ echo "$*" >> "{log}"; }}\n'
    subprocess.run(["/bin/bash", "-c", prelude + function + "quit_process JR-Bar"], check=True)
    assert log.read_text().splitlines() == [
        "-TERM -U 501 -x JR-Bar", "-KILL -U 501 -x jrbar-core", "-KILL -U 501 -x JR-Bar",
    ]


def test_menu_bar_apps_a_crash_left_off_are_put_back_before_the_app_goes(tmp_path: Path) -> None:
    flow = _real_flow(tmp_path, switch_note=True)
    assert flow.result.returncode == 0, flow.result.stderr
    commands = flow.command_log.read_text().splitlines()
    opened = next(i for i, line in enumerate(commands) if line.startswith("open "))
    assert commands[opened].startswith("open as fixture: -n -W --env JRBAR_MENU_BAR_SWITCHES=restore ")
    assert commands[opened].endswith(str(flow.app))
    quit_app = next(i for i, line in enumerate(commands) if line.startswith("pkill") and line.endswith("JR-Bar"))
    removed = next(i for i, line in enumerate(commands) if line.startswith("rm") and str(flow.app) in line)
    assert quit_app < opened < removed
    assert "off the menu bar" not in flow.result.stderr


def test_menu_bar_apps_that_stay_off_are_said(tmp_path: Path) -> None:
    kept = _real_flow(tmp_path / "kept", switch_note=True, put_back=False)
    assert "Turn them on in System Settings > Menu Bar" in kept.result.stderr
    gone = _real_flow(tmp_path / "gone", switch_note=True, trashed=True)
    assert "open " not in gone.command_log.read_text()
    assert "Turn them on in System Settings > Menu Bar" in gone.result.stderr


def test_without_a_note_the_menu_bar_step_does_not_run(tmp_path: Path) -> None:
    flow = _real_flow(tmp_path)
    assert "JRBAR_MENU_BAR_SWITCHES" not in flow.command_log.read_text()


def test_the_running_app_is_quit_and_sleep_is_put_back_before_the_rule_goes(tmp_path: Path) -> None:
    flow = _real_flow(tmp_path)

    assert flow.result.returncode == 0, flow.result.stderr
    commands = _command_log_text(flow).splitlines()
    quits = [i for i, line in enumerate(commands) if line.startswith("pkill -TERM")]
    assert len(quits) == 2
    assert any(" -x JR-Bar" in commands[i] for i in quits)
    assert any(" -x jrbar-core" in commands[i] for i in quits)
    pmset = commands.index("pmset -a disablesleep 0")
    sudoers = next(i for i, line in enumerate(commands) if line.startswith("rm") and "jrbar-disablesleep" in line)
    login_item = commands.index("login-item off")
    app_removed = commands.index(f"rm -rf {flow.app}")
    hooks_done = len(flow.helper_log.read_text(encoding="utf-8").splitlines())
    assert hooks_done == 3
    # Quit first, then sleep back on while the rule still exists, then the login
    # item while the bundle still exists, and the app last.
    assert max(quits) < pmset < sudoers
    assert login_item < app_removed


def test_keychain_items_are_left_alone_without_the_purge_flag(tmp_path: Path) -> None:
    flow = _real_flow(tmp_path)

    assert flow.result.returncode == 0, flow.result.stderr
    assert "security delete" not in _command_log_text(flow)


def test_the_purge_flag_deletes_only_jrbars_own_keychain_items(tmp_path: Path) -> None:
    flow = _real_flow(tmp_path, args=("--purge-keychain",))

    assert flow.result.returncode == 0, flow.result.stderr
    deleted = [
        line for line in _command_log_text(flow).splitlines() if line.startswith("security delete")
    ]
    assert sorted(deleted) == [
        "security delete com.jonathanreed.jrbar.provider.openai",
        "security delete com.jonathanreed.jrbar.settings-seal",
        "security delete io.sidepulse.provider.openai",
    ]


def test_a_kept_app_keeps_its_login_item(tmp_path: Path) -> None:
    flow = _real_flow(tmp_path, args=("--keep-app",))

    assert flow.result.returncode == 0, flow.result.stderr
    assert "login-item" not in _command_log_text(flow)
    assert f"rm -rf {flow.app}" not in _command_log_text(flow)


def test_a_dry_run_names_every_copy_of_the_app_and_each_new_step(tmp_path: Path) -> None:
    home = tmp_path / "home"
    mine = _fake_app(home / "Applications")
    system = _fake_app(tmp_path / "system-apps")

    result = _dry_run(
        home, "--purge-keychain", env_extra={"JRBAR_SYSTEM_APPLICATIONS": str(system.parent)}
    )

    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert f"JR-Bar.app: {mine}" in out and f"JR-Bar.app: {system}" in out
    assert f"would run: /bin/rm -rf {mine}" in out
    assert f"would run: /bin/rm -rf {system}" in out
    assert "would run: /usr/bin/pkill -TERM" in out
    assert "would run: /usr/bin/pmset -a disablesleep 0" in out
    assert "JRBAR_LOGIN_ITEM=off" in out
    assert "delete-generic-password -s com.jonathanreed.jrbar.settings-seal" in out
    assert out.index("/usr/bin/pmset") < out.index("/bin/rm -rf " + str(mine))


def test_a_dry_run_without_the_purge_flag_names_no_keychain_step(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _fake_app(home / "Applications")

    result = _dry_run(home)

    assert result.returncode == 0, result.stderr
    assert "delete-generic-password" not in result.stdout


def test_symlinked_launch_agents_directory_is_not_removed_or_booted_out(tmp_path: Path) -> None:
    victim = tmp_path / "victim-agents"
    victim.mkdir(parents=True)
    victim_plist = victim / "com.jonathanreed.jrbar.core.plist"
    victim_plist.write_text("victim")

    home = tmp_path / "fixture-home"
    (home / "Library").mkdir(parents=True)
    (home / "Library" / "LaunchAgents").symlink_to(victim)

    flow = _real_flow(tmp_path)
    commands = _command_log_text(flow)

    assert flow.result.returncode == 0, flow.result.stderr
    assert victim_plist.exists()
    assert "com.jonathanreed.jrbar.core.plist" not in commands
    assert "launchctl bootout gui/501/com.jonathanreed.jrbar.core" in commands


def test_launch_agent_plist_removal_runs_as_target_user(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _fake_app(home / "Applications")
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    plist = agents / "com.jonathanreed.jrbar.core.plist"
    plist.write_text("fixture")

    result = _dry_run(home)

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    rm_lines = [line for line in lines if str(plist) in line and "/bin/rm -f" in line]
    assert len(rm_lines) == 1
    assert "/bin/launchctl asuser" in rm_lines[0]
    assert "/usr/bin/sudo -H -u nobody" in rm_lines[0]
