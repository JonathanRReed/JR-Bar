from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .battery import (
    BatteryLedController,
    format_watts,
    parse_full_watts,
    read_battery_snapshot,
    render_battery_snapshot,
)
from .collector import AgentMonitor, SourceSpec, default_sources, with_quiet_subagents
from .demo_sandbox import available_scenarios, build_demo_run
from .device_writer import DEFAULT_FILE_NAME, DeviceWriteError, write_led_program
from .doctor import (
    PUBLIC_COLLECTION_ERROR_MESSAGE,
    DoctorExportError,
    collect_diagnostics,
    core_doctor_document,
    encode_diagnostic_result,
    render_diagnostic_result,
    render_performance_section,
    render_row_checks,
    write_diagnostic_export,
)
from .env import SERVE_ACCESS_TOKEN_ENV
from .hook import hook_log_main
from .hook_client import hook_client_main
from .install import (
    HookVerificationError,
    InstallResult,
    _regular_config_has_no_markers,
    hook_command_arguments,
    install_note,
    install_provider_hooks,
    uninstall_provider_hooks,
)
from .led_status import AgentLedController, LedStatusWrite
from .lid_sleep import (
    install_sleep_helper,
    sleep_helper_install_command,
    sleep_helper_installed,
    uninstall_sleep_helper,
)
from .models import AgentStatus
from .product_identity import PRODUCT_DISPLAY_NAME
from .providers import (
    HOOK_PROVIDERS,
    default_log_path,
    provider_spec,
)
from .settings import (
    LED_DISPLAY_BATTERY,
    LED_DISPLAY_CHOICES,
    load_settings,
    save_settings,
)
from .state_paths import default_state_dir
from .trusted_tools import trusted_system_tool
from .watch_run import WatchRunPlanError, execute_watch_run, plan_watch_run


class _StoreAndRequestSdEjectGuard(argparse.Action):
    """Treat existing guard configuration flags as an explicit install request."""

    def __call__(self, parser, namespace, values, option_string=None) -> None:
        setattr(namespace, self.dest, values)
        namespace.sd_eject_guard = True


def main(argv: list[str] | None = None, *, prog: str = "agent-monitor") -> int:
    parser = build_parser(prog=prog)
    args = parser.parse_args(argv)
    return args.func(args)


def jrbar_main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["agent-monitor"]:
        return main(args[1:], prog="jrbar agent-monitor")

    parser = build_jrbar_parser()
    if not args:
        parser.print_help()
        return 0

    parsed = parser.parse_args(args)
    return parsed.func(parsed)


def build_jrbar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jrbar",
        description=f"{PRODUCT_DISPLAY_NAME} command line tools.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    doctor = subparsers.add_parser(
        "doctor",
        help=f"Show privacy-safe local {PRODUCT_DISPLAY_NAME} diagnostics.",
    )
    add_doctor_arguments(doctor)
    doctor.set_defaults(func=cmd_doctor)
    serve_parser = subparsers.add_parser(
        "serve",
        help="Serve redacted agent + quota state on loopback (Stream Deck, scripts).",
    )
    add_serve_arguments(serve_parser)
    serve_parser.set_defaults(func=cmd_serve)
    subparsers.add_parser(
        "agent-monitor",
        help="Install hooks and show live AI agent statuses.",
    )
    add_watch_run_parser(subparsers)
    add_demo_parser(subparsers)
    add_effects_parser(subparsers)
    setup = subparsers.add_parser(
        "setup",
        help="Install agent hooks, and the SD eject guard when asked for.",
    )
    setup.add_argument(
        "provider",
        choices=("all", *HOOK_PROVIDERS),
        nargs="?",
        default="all",
        help="Agent hooks to install. Default: all.",
    )
    setup.add_argument("--log-dir", type=Path, help="Directory for provider JSONL files.")
    add_provider_log_arguments(setup)
    setup.add_argument("--dry-run", action="store_true", help="Show what would change.")
    setup.add_argument(
        "--sd-eject-guard",
        action="store_true",
        help="Install JR-Bar SD Eject Guard for a physical LED bar.",
    )
    setup.add_argument(
        "--sd-eject-guard-scope",
        choices=("auto", "system", "user"),
        default="auto",
        action=_StoreAndRequestSdEjectGuard,
        help="Install the SD eject guard as a system service when possible, or as a user agent.",
    )
    setup.add_argument(
        "--sd-eject-guard-volume-uuid",
        action=_StoreAndRequestSdEjectGuard,
        help="Exact SidePulse volume UUID to protect. Without it the guard is installed disabled.",
    )
    setup.add_argument(
        "--no-sd-eject-guard",
        action="store_true",
        help="Skip the SD eject guard (needs clang; only useful with the LED bar).",
    )
    setup.set_defaults(func=cmd_jrbar_setup)

    write = subparsers.add_parser(
        "write",
        help=f"Write an LED program to {DEFAULT_FILE_NAME} on a mounted SidePulse Pro or SidePulse Dot device.",
    )
    write.add_argument("text", help=r"LED program text. Backslash escapes like \n are decoded.")
    write.add_argument(
        "--device",
        type=Path,
        help="Mounted device folder or LED program file path. Defaults to auto-detecting /Volumes.",
    )
    write.add_argument(
        "--file-name",
        default=DEFAULT_FILE_NAME,
        help=f"Target file name when --device is a folder. Default: {DEFAULT_FILE_NAME}.",
    )
    write.add_argument("--dry-run", action="store_true", help="Show the target without writing.")
    write.set_defaults(func=cmd_jrbar_write)

    add_jrbar_status_bar_parser(subparsers)
    add_jrbar_sdejectguard_parser(subparsers)
    add_jrbar_battery_parser(subparsers)
    add_jrbar_firmware_parser(subparsers)
    add_jrbar_core_parser(subparsers)
    add_jrbar_hooks_parser(subparsers)
    for name, summary in {
        "status": "Read the monitor's current state.",
        "quiet": "Pause or quiet alerts.",
        "snooze": "Snooze agent alerts.",
        "set": "Write a monitor setting.",
        "get": "Read a monitor setting.",
        "confetti": "Ask for a burst of confetti.",
        "toggle": "Flip or set an app toggle.",
        "awake": "Keep the Mac awake.",
        "deepwork": "Start or stop a Deep Work session.",
        "open": "Open a JR-Bar window.",
        "usage": "View provider usage.",
        "usage-hooks": "Manage local usage collection.",
        "report": "Report tokens and estimated cost by project, model, provider or day.",
        "outcomes": "Report which finished agent work you kept.",
        "providers": "Manage provider usage sources.",
        "integrations": "Manage app integrations.",
    }.items():
        routed = subparsers.add_parser(name, help=summary)
        routed.add_argument("remaining", nargs=argparse.REMAINDER)
        routed.set_defaults(func=_run_routed_jrbar_command)
    return parser


def _run_routed_jrbar_command(args: argparse.Namespace) -> int:
    from .cli_entry import jrbar_main

    return jrbar_main([args.command, *args.remaining])


def add_jrbar_firmware_parser(subparsers: argparse._SubParsersAction) -> None:
    firmware = subparsers.add_parser(
        "firmware",
        help="Show which firmware each connected SidePulse runs, and update it.",
    )
    commands = firmware.add_subparsers(dest="firmware_command", required=True)
    version = commands.add_parser("version", help="Show the firmware release of connected devices (read-only).")
    version.add_argument("--device", type=Path, help="Mounted SidePulse drive. Default: every mounted one.")
    version.add_argument("--json", action="store_true", help="Print one document per device.")
    version.set_defaults(func=cmd_jrbar_firmware_version)
    upgrade = commands.add_parser(
        "upgrade",
        help="Update a SidePulse's firmware. Downloads the package once, only when you run this.",
    )
    upgrade.add_argument(
        "--device",
        help="Which device: its serial, drive name or drive path. Default: the one with an update.",
    )
    upgrade.add_argument(
        "--from",
        dest="package",
        type=Path,
        help="Use a package zip you already have instead of downloading it (checked the same way).",
    )
    upgrade.add_argument("--yes", action="store_true", help="Go ahead without asking.")
    upgrade.set_defaults(func=cmd_jrbar_firmware_upgrade)


def cmd_jrbar_firmware_version(args: argparse.Namespace) -> int:
    from .device_firmware import run_version_command

    return run_version_command(args.device, as_json=args.json)


def cmd_jrbar_firmware_upgrade(args: argparse.Namespace) -> int:
    from .firmware_cli import run_from_args

    return run_from_args(args.device, args.package, args.yes)


def add_jrbar_core_parser(subparsers: argparse._SubParsersAction) -> None:
    core = subparsers.add_parser(
        "core",
        help=f"Run the headless {PRODUCT_DISPLAY_NAME} core daemon (protocol 1 on core.sock).",
    )
    core.add_argument("--socket", default=None, help="Core socket path (default: ~/.local/state/jrbar/core.sock).")
    core.set_defaults(func=cmd_jrbar_core)


def add_jrbar_hooks_parser(subparsers: argparse._SubParsersAction) -> None:
    hooks = subparsers.add_parser("hooks", help="Inspect the provider hook commands on this Mac.")
    hooks_subparsers = hooks.add_subparsers(dest="hooks_command", required=True)
    doctor = hooks_subparsers.add_parser(
        "doctor",
        help="Show which command each provider's hook runs, the shim, sockets and queued payloads.",
    )
    doctor.add_argument("--json", action="store_true", help="Print the report as JSON.")
    doctor.set_defaults(func=cmd_jrbar_hooks_doctor)


def cmd_jrbar_core(args: argparse.Namespace) -> int:
    from .core_runtime import run_core

    argv = ["--socket", args.socket] if args.socket else []
    return run_core(argv)


def cmd_jrbar_hooks_doctor(args: argparse.Namespace) -> int:
    from .hook_doctor import hook_doctor_report, render_hook_doctor

    report = hook_doctor_report()
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(render_hook_doctor(report))
    return 0


def add_jrbar_status_bar_parser(subparsers: argparse._SubParsersAction) -> None:
    # The verb keeps its name for the sleep helper, which the Swift app's
    # Setup and Settings print as `status-bar install-sleep-helper`. The
    # Python menu bar it used to start is retired; `stop` stays, unlisted,
    # for scripts that still stop it: it only unloads that old LaunchAgent.
    sleep_helper_commands = (
        "install-sleep-helper",
        "uninstall-sleep-helper",
        "sleep-helper-status",
    )
    status_bar = subparsers.add_parser(
        "status-bar",
        help="Install, remove or check the closed-lid sleep helper.",
    )
    status_bar.add_argument(
        "status_bar_command",
        choices=(*sleep_helper_commands, "stop"),
        metavar="{" + ",".join(sleep_helper_commands) + "}",
        help="Manage the closed-lid sleep helper.",
    )
    status_bar.add_argument(
        "--dry-run",
        action="store_true",
        help="Show sleep-helper changes without writing them.",
    )
    status_bar.set_defaults(func=cmd_jrbar_status_bar)


def add_jrbar_sdejectguard_parser(subparsers: argparse._SubParsersAction) -> None:
    guard = subparsers.add_parser(
        "sdejectguard",
        help="Start, stop, uninstall, or inspect JR-Bar SD Eject Guard.",
    )
    guard_subparsers = guard.add_subparsers(dest="sdejectguard_command", required=True)

    start = guard_subparsers.add_parser("start", help="Install and start JR-Bar SD Eject Guard.")
    add_sdejectguard_scope_arg(start)
    start.add_argument("--dry-run", action="store_true", help="Show what would change.")
    start.add_argument(
        "-it",
        "--interactive",
        action="store_true",
        help="Run the guard in this terminal instead of launchd.",
    )
    start.add_argument(
        "--volume-uuid",
        required=True,
        help="Exact SidePulse volume UUID to protect.",
    )
    start.set_defaults(func=cmd_jrbar_sdejectguard_start)

    stop = guard_subparsers.add_parser("stop", help="Stop JR-Bar SD Eject Guard.")
    add_sdejectguard_scope_arg(stop)
    stop.add_argument("--dry-run", action="store_true", help="Show what would stop.")
    stop.set_defaults(func=cmd_jrbar_sdejectguard_stop)

    uninstall = guard_subparsers.add_parser("uninstall", help="Remove JR-Bar SD Eject Guard.")
    add_sdejectguard_scope_arg(uninstall)
    uninstall.add_argument("--dry-run", action="store_true", help="Show what would be removed.")
    uninstall.set_defaults(func=cmd_jrbar_sdejectguard_uninstall)

    logs = guard_subparsers.add_parser("logs", help="Show JR-Bar SD Eject Guard logs.")
    add_sdejectguard_scope_arg(logs)
    logs.add_argument("--lines", type=int, default=80, help="Lines to show per log file.")
    logs.add_argument("-f", "--follow", action="store_true", help="Follow existing log files.")
    logs.set_defaults(func=cmd_jrbar_sdejectguard_logs)


def add_sdejectguard_scope_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--scope",
        choices=("auto", "system", "user"),
        default="auto",
        help="Use system scope when possible, or target one scope explicitly.",
    )


def add_jrbar_battery_parser(subparsers: argparse._SubParsersAction) -> None:
    battery = subparsers.add_parser(
        "battery",
        help="Show or mirror Mac battery state to SidePulse Pro/SidePulse Dot LEDs.",
    )
    battery_subparsers = battery.add_subparsers(dest="battery_command", required=True)

    status = battery_subparsers.add_parser("status", help="Show current Mac battery state.")
    status.add_argument("--json", action="store_true", help="Print machine-readable JSON.")
    status.add_argument(
        "--full-watts",
        help="Full-speed charger wattage baseline, or 'auto'. Defaults to saved settings.",
    )
    status.set_defaults(func=cmd_jrbar_battery_status)

    leds = battery_subparsers.add_parser("leds", help="Mirror Mac battery state to LEDs.")
    leds.add_argument("--interval", type=float, default=1.0, help="Refresh interval in seconds.")
    leds.add_argument(
        "--device",
        type=Path,
        help="Mounted device folder or LED program file path. Defaults to auto-detecting /Volumes.",
    )
    leds.add_argument(
        "--file-name",
        default=DEFAULT_FILE_NAME,
        help=f"Target file name when --device is a folder. Default: {DEFAULT_FILE_NAME}.",
    )
    leds.add_argument("--dry-run", action="store_true", help="Show writes without touching the device.")
    leds.add_argument("--once", action="store_true", help="Write the current battery state once and exit.")
    leds.add_argument(
        "--full-watts",
        help="Full-speed charger wattage baseline, or 'auto'. Defaults to saved settings.",
    )
    leds.set_defaults(func=cmd_jrbar_battery_leds)

    configure = battery_subparsers.add_parser("configure", help="Save battery LED settings.")
    configure.add_argument("--display", choices=LED_DISPLAY_CHOICES, help="Status-bar LED display source.")
    configure.add_argument(
        "--full-watts",
        help="Full-speed charger wattage baseline, or 'auto' to use laptop defaults.",
    )
    configure.add_argument(
        "--show-on-power-change",
        choices=("yes", "no"),
        help="Briefly show battery LEDs when power is plugged/unplugged.",
    )
    configure.add_argument(
        "--power-change-preview-seconds",
        type=float,
        help="Seconds to show battery LEDs after plug/unplug.",
    )
    configure.set_defaults(func=cmd_jrbar_battery_configure)


def cmd_jrbar_write(args: argparse.Namespace) -> int:
    try:
        target = write_led_program(
            args.text,
            device_path=args.device,
            file_name=args.file_name,
            dry_run=args.dry_run,
            preserve_existing_inode=not args.dry_run,
        )
    except DeviceWriteError as exc:
        print(f"jrbar write: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"jrbar write: {exc}", file=sys.stderr)
        return 1

    action = "would write" if args.dry_run else "wrote"
    print(f"{action}: {target}")
    return 0


def cmd_jrbar_battery_status(args: argparse.Namespace) -> int:
    try:
        snapshot = read_battery_snapshot(full_charge_watts=full_watts_from_args(args))
    except Exception as exc:
        print(f"jrbar battery status: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(snapshot.to_dict(), indent=2))
    else:
        print(render_battery_snapshot(snapshot))
    return 0


def cmd_jrbar_battery_leds(args: argparse.Namespace) -> int:
    leds = BatteryLedController(
        device_path=args.device,
        file_name=args.file_name,
        dry_run=args.dry_run,
    )
    full_watts = full_watts_from_args(args)

    try:
        while True:
            snapshot = read_battery_snapshot(full_charge_watts=full_watts)
            result = leds.sync_snapshot(snapshot)
            if result.changed or result.error or args.once:
                print(render_battery_led_result(result, snapshot, dry_run=args.dry_run))
                sys.stdout.flush()

            if args.once:
                return 2 if result.error else 0

            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print(f"jrbar battery leds: {exc}", file=sys.stderr)
        return 1


def cmd_jrbar_battery_configure(args: argparse.Namespace) -> int:
    settings = load_settings()
    try:
        if args.display is not None:
            settings = settings.with_led_display(args.display)
        if args.full_watts is not None:
            settings = settings.with_battery_full_charge_watts(parse_full_watts(args.full_watts))
        if args.show_on_power_change is not None:
            settings = settings.with_battery_power_change_preview(
                enabled=args.show_on_power_change == "yes",
            )
        if args.power_change_preview_seconds is not None:
            settings = settings.with_battery_power_change_preview(
                seconds=args.power_change_preview_seconds,
            )
        target = save_settings(settings)
    except Exception as exc:
        print(f"jrbar battery configure: {exc}", file=sys.stderr)
        return 1

    full_watts = (
        "auto"
        if settings.battery_full_charge_watts is None
        else format_watts(settings.battery_full_charge_watts)
    )
    preview = "on" if settings.battery_show_on_power_change else "off"
    print(f"settings: {target}")
    print(f"  led display: {settings.led_display}")
    print(f"  full charge watts: {full_watts}")
    print(
        "  power-change preview: "
        f"{preview} ({settings.battery_power_change_preview_seconds:g}s)"
    )
    if settings.led_display == LED_DISPLAY_BATTERY:
        print("  status bar LEDs will show battery.")
    return 0


def cmd_jrbar_status_bar(args: argparse.Namespace) -> int:
    if args.status_bar_command == "install-sleep-helper":
        return cmd_jrbar_sleep_helper_install(args)
    if args.status_bar_command == "uninstall-sleep-helper":
        return cmd_jrbar_sleep_helper_uninstall(args)
    if args.status_bar_command == "sleep-helper-status":
        return cmd_jrbar_sleep_helper_status(args)
    return cmd_jrbar_status_bar_stop(args)


def cmd_jrbar_status_bar_stop(args: argparse.Namespace) -> int:
    from .status_bar_launch import remove_retired_launch_agents

    removed = remove_retired_launch_agents()
    for path in removed:
        print(f"status-bar: removed the retired LaunchAgent {path}")
    if not removed:
        print("status-bar: no retired LaunchAgent is installed")
    return 0


def cmd_jrbar_sleep_helper_install(args: argparse.Namespace) -> int:
    try:
        result = install_sleep_helper(dry_run=args.dry_run)
    except (PermissionError, OSError, subprocess.CalledProcessError, ValueError) as exc:
        print(f"sleep-helper: {exc}", file=sys.stderr)
        return 1

    action = "would install" if result.dry_run and result.changed else "installed"
    if not result.changed:
        action = "already installed"
    print(f"sleep-helper: {action}")
    print(f"  user: {result.user}")
    print(f"  sudoers: {result.path}")
    return 0


def cmd_jrbar_sleep_helper_uninstall(args: argparse.Namespace) -> int:
    try:
        result = uninstall_sleep_helper(dry_run=args.dry_run)
    except (PermissionError, OSError) as exc:
        print(f"sleep-helper: {exc}", file=sys.stderr)
        return 1

    action = "would remove" if result.dry_run and result.changed else "removed"
    if not result.changed:
        action = "not installed"
    print(f"sleep-helper: {action}")
    print(f"  sudoers: {result.path}")
    return 0


def cmd_jrbar_sleep_helper_status(_args: argparse.Namespace) -> int:
    installed = sleep_helper_installed()
    print(f"sleep-helper: {'installed' if installed else 'not installed'}")
    if not installed:
        print(f"  install: {sleep_helper_install_command()}")
    return 0


def cmd_jrbar_sdejectguard_start(args: argparse.Namespace) -> int:
    from .sd_eject_guard_launch import (
        SD_EJECT_GUARD_DISPLAY_NAME,
        SdEjectGuardInstallError,
        install_sd_eject_guard,
        run_sd_eject_guard_interactive,
    )

    try:
        if args.interactive:
            if args.dry_run:
                print(f"{SD_EJECT_GUARD_DISPLAY_NAME}: would run interactively ({args.scope})")
                return 0
            return run_sd_eject_guard_interactive(
                scope=args.scope,
                volume_uuid=args.volume_uuid,
            )

        result = install_sd_eject_guard(
            scope=args.scope,
            dry_run=args.dry_run,
            volume_uuid=args.volume_uuid,
        )
    except (SdEjectGuardInstallError, OSError, subprocess.CalledProcessError) as exc:
        print(f"{SD_EJECT_GUARD_DISPLAY_NAME}: {exc}", file=sys.stderr)
        return 1

    print_sd_eject_guard_result(result)
    return 0


def cmd_jrbar_sdejectguard_stop(args: argparse.Namespace) -> int:
    from .sd_eject_guard_launch import (
        SD_EJECT_GUARD_DISPLAY_NAME,
        SdEjectGuardInstallError,
        stop_sd_eject_guard,
    )

    try:
        results = stop_sd_eject_guard(scope=args.scope, dry_run=args.dry_run)
    except (SdEjectGuardInstallError, OSError, subprocess.CalledProcessError) as exc:
        print(f"{SD_EJECT_GUARD_DISPLAY_NAME}: {exc}", file=sys.stderr)
        return 1

    for result in results:
        if result.skipped:
            action = f"skipped ({result.skipped})"
        elif result.stopped:
            action = "would stop" if args.dry_run else "stopped"
        else:
            action = "not installed"
        print(f"{SD_EJECT_GUARD_DISPLAY_NAME}: {action} ({result.scope})")
        print(f"  plist: {result.plist_path}")
    return 0


def cmd_jrbar_sdejectguard_uninstall(args: argparse.Namespace) -> int:
    from .sd_eject_guard_launch import (
        SD_EJECT_GUARD_DISPLAY_NAME,
        SdEjectGuardInstallError,
        uninstall_sd_eject_guard,
    )

    try:
        results = uninstall_sd_eject_guard(scope=args.scope, dry_run=args.dry_run)
    except (SdEjectGuardInstallError, OSError, subprocess.CalledProcessError) as exc:
        print(f"{SD_EJECT_GUARD_DISPLAY_NAME}: {exc}", file=sys.stderr)
        return 1

    for result in results:
        if result.skipped:
            action = f"skipped ({result.skipped})"
        elif result.removed_paths:
            action = "would uninstall" if result.dry_run else "uninstalled"
        else:
            action = "not installed"
        print(f"{SD_EJECT_GUARD_DISPLAY_NAME}: {action} ({result.scope})")
        print(f"  plist: {result.plist_path}")
        for path in result.removed_paths:
            print(f"  removed: {path}")
    return 0


def cmd_jrbar_sdejectguard_logs(args: argparse.Namespace) -> int:
    from .sd_eject_guard_launch import log_paths_for_requested_scope, read_log_tail

    try:
        paths = log_paths_for_requested_scope(args.scope)
    except Exception as exc:
        print(f"JR-Bar SD Eject Guard logs: {exc}", file=sys.stderr)
        return 1

    existing_paths = [path for path in paths if path.exists()]
    if args.follow:
        if not existing_paths:
            for path in paths:
                print(f"{path}: missing")
            return 1
        try:
            return subprocess.run(
                [
                    str(trusted_system_tool("tail")),
                    "-n",
                    str(args.lines),
                    "-f",
                    *(str(path) for path in existing_paths),
                ],
                check=False,
            ).returncode
        except KeyboardInterrupt:
            return 130

    for path in paths:
        print(f"==> {path} <==")
        if not path.exists():
            print("(missing)")
            continue
        text = read_log_tail(path, args.lines)
        print(text if text else "(empty)")
    return 0


def cmd_jrbar_setup(args: argparse.Namespace) -> int:
    # First: bring settings, ledgers and history forward from a SidePulse
    # install so the hook installers below already see the current paths.
    from .migration import migrate_from_sidepulse

    migration = migrate_from_sidepulse(dry_run=args.dry_run)
    for line in migration.summary_lines():
        print(line)

    failures: list[str] = []
    results = install_hook_results(args, failures=failures)
    print_install_results(results, dry_run=args.dry_run)
    setup_exit = max(install_exit_code(args, results, failures), int(bool(migration.errors)))

    # The eject guard is best-effort: it needs clang (Xcode Command Line
    # Tools), and a fresh Mac without them must still come out of setup
    # with its hooks installed. The app is the Swift JR-Bar.app, which
    # asks to be a login item; setup installs no LaunchAgent.
    if args.no_sd_eject_guard or not args.sd_eject_guard:
        return setup_exit

    from .sd_eject_guard_launch import (
        SD_EJECT_GUARD_DISPLAY_NAME,
        SdEjectGuardInstallError,
        install_sd_eject_guard,
    )

    try:
        guard_result = install_sd_eject_guard(
            scope=args.sd_eject_guard_scope,
            dry_run=args.dry_run,
            volume_uuid=args.sd_eject_guard_volume_uuid,
        )
    except (SdEjectGuardInstallError, OSError, subprocess.CalledProcessError) as exc:
        print(f"{SD_EJECT_GUARD_DISPLAY_NAME}: {exc}", file=sys.stderr)
        print(
            f"{SD_EJECT_GUARD_DISPLAY_NAME}: skipped (it protects the "
            "LED bar's SD card during ejects; install Xcode Command "
            "Line Tools and re-run `jrbar setup --sd-eject-guard` "
            "with your selected guard options to add it).",
            file=sys.stderr,
        )
        return setup_exit
    print_sd_eject_guard_result(guard_result)
    return setup_exit


def print_sd_eject_guard_result(result) -> None:
    from .sd_eject_guard_launch import SD_EJECT_GUARD_DISPLAY_NAME

    if result.dry_run:
        action = "would install and start" if result.changed else "would start (already configured)"
    else:
        action = "installed" if result.changed else "already installed"
        if result.started:
            action += " and started"
    print(f"{SD_EJECT_GUARD_DISPLAY_NAME}: {action} ({result.scope})")
    print(f"  plist: {result.plist_path}")
    print(f"  binary: {result.binary_path}")
    if result.cleanup_removed:
        print(f"  removed other scope: {result.cleanup_removed}")
    if result.cleanup_skipped:
        print(f"  cleanup skipped: {result.cleanup_skipped}")
    for path in getattr(result, "legacy_removed", ()):
        print(f"  removed legacy helper: {path}")


def build_parser(prog: str = "agent-monitor") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            f"Collect and aggregate local AI agent statuses for {PRODUCT_DISPLAY_NAME}."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor = subparsers.add_parser(
        "doctor",
        help=f"Show privacy-safe local {PRODUCT_DISPLAY_NAME} diagnostics.",
    )
    add_doctor_arguments(doctor)
    doctor.set_defaults(func=cmd_doctor)

    monitor_serve = subparsers.add_parser(
        "serve",
        help="Serve redacted agent + quota state on loopback (Stream Deck, scripts).",
    )
    add_serve_arguments(monitor_serve)
    monitor_serve.set_defaults(func=cmd_serve)

    status = subparsers.add_parser("status", help="Show current aggregate status once.")
    add_status_args(status)
    status.set_defaults(func=cmd_status)

    add_live_parser(subparsers, "live", "Show live statuses in the terminal.")
    add_live_parser(subparsers, "watch", "Alias for live.")
    add_watch_run_parser(subparsers)
    add_demo_parser(subparsers)

    leds = subparsers.add_parser("leds", help="Mirror aggregate agent status to SidePulse Pro/SidePulse Dot LEDs.")
    add_status_args(leds, include_json=False)
    leds.add_argument("--interval", type=float, default=1.0, help="Refresh interval in seconds.")
    leds.add_argument(
        "--device",
        type=Path,
        help="Mounted device folder or LED program file path. Defaults to auto-detecting /Volumes.",
    )
    leds.add_argument(
        "--file-name",
        default=DEFAULT_FILE_NAME,
        help=f"Target file name when --device is a folder. Default: {DEFAULT_FILE_NAME}.",
    )
    leds.add_argument("--dry-run", action="store_true", help="Show writes without touching the device.")
    leds.add_argument("--once", action="store_true", help="Write the current status once and exit.")
    leds.set_defaults(func=cmd_leds)

    install = subparsers.add_parser("install", help="Install selected agent-monitor hooks.")
    install.add_argument("provider", choices=("all", *HOOK_PROVIDERS), nargs="?", default="all")
    install.add_argument("--log-dir", type=Path, help="Directory for provider JSONL files.")
    add_provider_log_arguments(install)
    install.add_argument("--dry-run", action="store_true", help="Show what would change.")
    install.set_defaults(func=cmd_install)

    uninstall = subparsers.add_parser("uninstall", help="Remove selected agent-monitor hooks.")
    uninstall.add_argument("provider", choices=("all", *HOOK_PROVIDERS), nargs="?", default="all")
    add_provider_log_arguments(uninstall)
    uninstall.add_argument("--dry-run", action="store_true", help="Show what would change.")
    uninstall.add_argument("--purge-backups", action="store_true", help="Remove config backups created by JR-Bar.")
    uninstall.set_defaults(func=cmd_uninstall)

    hook_log = subparsers.add_parser("hook-log", help="Internal hook logging entry point.")
    hook_log.add_argument("--provider", choices=HOOK_PROVIDERS, required=True)
    hook_log.add_argument("--log", type=Path, required=True)
    hook_log.set_defaults(func=cmd_hook_log)

    hook_client = subparsers.add_parser(
        "hook-client",
        help="Internal bounded hook-ingress entry point.",
    )
    hook_client.add_argument("--provider", choices=HOOK_PROVIDERS, required=True)
    hook_client.add_argument("--log", type=Path, required=True)
    hook_client.set_defaults(func=cmd_hook_client)

    return parser


def add_live_parser(
    subparsers: argparse._SubParsersAction,
    name: str,
    help_text: str,
) -> None:
    live = subparsers.add_parser(name, help=help_text)
    add_status_args(live, include_json=False)
    live.add_argument("--interval", type=float, default=1.0, help="Refresh interval in seconds.")
    live.add_argument(
        "--recent-seconds",
        type=float,
        default=3600.0,
        help="Only show agents updated within this many seconds unless --all is set.",
    )
    live.add_argument("--no-color", action="store_true", help="Disable ANSI color output.")
    live.set_defaults(func=cmd_watch)


def add_watch_run_parser(subparsers: argparse._SubParsersAction) -> None:
    watch_run = subparsers.add_parser(
        "watch-run",
        help="Observe one Claude invocation without changing its saved configuration.",
    )
    watch_run.add_argument(
        "provider",
        choices=("claude",),
        help="Native provider to observe. Claude is the first supported provider.",
    )
    watch_run.add_argument(
        "provider_command",
        nargs=argparse.REMAINDER,
        help="Provider command after --, for example: -- claude -p 'task'.",
    )
    watch_run.set_defaults(func=cmd_watch_run)


def add_demo_parser(subparsers: argparse._SubParsersAction) -> None:
    demo = subparsers.add_parser(
        "demo",
        help="Run a deterministic, no-I/O JR-Bar preview scenario.",
    )
    demo.add_argument(
        "scenario",
        choices=available_scenarios(),
        nargs="?",
        default="overview",
        help="Synthetic scenario to preview. Default: overview.",
    )
    demo.add_argument("--seed", type=int, default=0, help="Deterministic fixture seed.")
    demo.add_argument(
        "--max-events",
        type=int,
        default=128,
        help="Maximum synthetic events, from 1 to 128.",
    )
    demo.add_argument("--json", action="store_true", help="Print a machine-readable summary.")
    demo.set_defaults(func=cmd_demo)


def add_status_args(parser: argparse.ArgumentParser, include_json: bool = True) -> None:
    if include_json:
        parser.add_argument("--json", action="store_true", help="Print machine-readable JSON.")
    parser.add_argument("--all", action="store_true", help="Include stale statuses in table output.")
    parser.add_argument("--stale-after", type=float, default=3600.0, help="Seconds before a status is stale.")
    parser.add_argument(
        "--tool-running-timeout",
        type=float,
        default=0.0,
        help="Seconds before an unmatched Tool Running event is treated as stale; 0 disables this.",
    )
    parser.add_argument("--max-lines", type=int, default=5000, help="Recent JSONL lines to scan per source.")
    add_provider_log_arguments(parser)


def add_provider_log_arguments(parser: argparse.ArgumentParser) -> None:
    for provider in HOOK_PROVIDERS:
        parser.add_argument(
            f"--{provider}-log",
            type=Path,
            help=f"{provider_spec(provider).label} JSONL log path.",
        )


def add_doctor_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON.")
    parser.add_argument(
        "--export",
        type=Path,
        help="Save one bounded private JSON diagnostic file.",
    )
    parser.add_argument(
        "--socket",
        type=Path,
        default=None,
        help="Also query the core daemon at this socket for its performance section (default: the standard core.sock).",
    )


def _loopback_port(text: str) -> int:
    try:
        port = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a port number: {text!r}") from None
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"{port} is not a port; use 0-65535")
    return port


def add_serve_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--port",
        type=_loopback_port,
        default=8737,
        help="Loopback port, 0-65535 (default 8737).",
    )
    parser.add_argument(
        "--allow-anonymous-status",
        action="store_true",
        help="Allow unauthenticated loopback status reads for legacy clients.",
    )
    parser.add_argument(
        "--allow-answers",
        action="store_true",
        help=(
            "Also serve /asks.json and POST /answer through the running monitor "
            "(token required; they act only while serve_answer_enabled is on)."
        ),
    )


def add_effects_parser(subparsers) -> None:
    effects = subparsers.add_parser(
        "effects",
        help="Manage data-only effect and Scene packs, gallery rows, and history.",
    )
    actions = effects.add_subparsers(dest="action", required=True)

    def common(command: argparse.ArgumentParser) -> None:
        command.add_argument(
            "--store-dir",
            type=Path,
            help="Use an explicit private pack store directory.",
        )
        command.add_argument(
            "--json",
            action="store_true",
            help="Print machine-readable JSON.",
        )
        command.set_defaults(func=cmd_effects)

    install = actions.add_parser("install", help="Install a validated effect pack.")
    install.add_argument("source", type=Path)
    common(install)

    update = actions.add_parser("update", help="Update an installed effect pack.")
    update.add_argument("source", type=Path)
    common(update)

    remove = actions.add_parser("remove", help="Remove an installed effect pack.")
    remove.add_argument("pack_id")
    common(remove)

    duplicate = actions.add_parser(
        "duplicate",
        help="Copy an installed effect pack under a new identity.",
    )
    duplicate.add_argument("pack_id")
    duplicate.add_argument("new_pack_id")
    duplicate.add_argument("new_name")
    common(duplicate)

    rename = actions.add_parser(
        "rename",
        help="Rename an installed effect pack and its identity.",
    )
    rename.add_argument("pack_id")
    rename.add_argument("new_pack_id")
    rename.add_argument("new_name")
    common(rename)

    list_parser = actions.add_parser("list", help="List installed effect packs.")
    common(list_parser)

    inspect = actions.add_parser("inspect", help="Inspect one installed effect pack.")
    inspect.add_argument("pack_id")
    common(inspect)

    export = actions.add_parser("export", help="Export one installed effect pack.")
    export.add_argument("pack_id")
    export.add_argument("target", type=Path, nargs="?")
    common(export)

    gallery = actions.add_parser("gallery", help="Browse installed or built-in effects.")
    gallery.add_argument("--builtin", action="store_true")
    gallery.add_argument("--query", default="")
    common(gallery)

    history = actions.add_parser("history", help="Show content-free effect history.")
    history.add_argument("--history-path", type=Path)
    common(history)

    scene_install = actions.add_parser(
        "scene-install",
        help="Install a validated data-only Scene pack.",
    )
    scene_install.add_argument("source", type=Path)
    common(scene_install)

    scene_update = actions.add_parser(
        "scene-update",
        help="Update an installed Scene pack.",
    )
    scene_update.add_argument("source", type=Path)
    common(scene_update)

    scene_remove = actions.add_parser(
        "scene-remove",
        help="Remove an installed Scene pack.",
    )
    scene_remove.add_argument("pack_id")
    common(scene_remove)

    scene_list = actions.add_parser(
        "scene-list",
        help="List installed Scene packs.",
    )
    common(scene_list)

    scene_inspect = actions.add_parser(
        "scene-inspect",
        help="Inspect one installed Scene pack.",
    )
    scene_inspect.add_argument("pack_id")
    common(scene_inspect)

    scene_export = actions.add_parser(
        "scene-export",
        help="Export one installed Scene pack.",
    )
    scene_export.add_argument("pack_id")
    scene_export.add_argument("target", type=Path, nargs="?")
    common(scene_export)

    scene_preview = actions.add_parser(
        "scene-preview",
        help="Validate and preview a Scene pack without importing it.",
    )
    scene_preview.add_argument("source", type=Path)
    common(scene_preview)


def cmd_serve(args: argparse.Namespace) -> int:
    from .serve import serve

    allow_anonymous_status = bool(getattr(args, "allow_anonymous_status", False))
    raw_status_token = os.environ.get(SERVE_ACCESS_TOKEN_ENV)
    if not allow_anonymous_status and not raw_status_token:
        print(
            f"jrbar serve: {SERVE_ACCESS_TOKEN_ENV} is required unless "
            "--allow-anonymous-status is set",
            file=sys.stderr,
        )
        return 2
    answers = None
    if getattr(args, "allow_answers", False):
        from .cli_control import default_socket_path
        from .serve_answers import CoreSocketAnswers, ServeAnswerRefused

        answers = CoreSocketAnswers(default_socket_path())
        try:
            enabled = answers.enabled()
        except ServeAnswerRefused as refusal:
            print(
                f"jrbar serve: warning: {refusal.message}; status is still served.",
                file=sys.stderr,
            )
        else:
            if not enabled:
                print(
                    "jrbar serve: warning: answering is off; status is still served. "
                    "Check consent in Settings > Lights > Stream Deck",
                    file=sys.stderr,
                )
    try:
        serve(
            port=int(getattr(args, "port", 8737)),
            status_access_token=(
                raw_status_token.encode("utf-8") if raw_status_token else None
            ),
            allow_anonymous_status=allow_anonymous_status,
            answers=answers,
        )
    except ValueError as error:
        hint = (
            f" ({SERVE_ACCESS_TOKEN_ENV} must be at least 24 characters)"
            if "access token" in str(error)
            else ""
        )
        print(f"jrbar serve: invalid serve configuration{hint}", file=sys.stderr)
        return 2
    except OSError as error:
        port = getattr(args, "port", 8737)
        print(
            f"jrbar serve: cannot listen on port {port} ({error.strerror or error}); "
            "stop whatever holds it or pick another with --port",
            file=sys.stderr,
        )
        return 1
    return 0


def cmd_effects(args: argparse.Namespace) -> int:
    from .effect_cli import dispatch_effect_command

    return dispatch_effect_command(args)


def cmd_doctor(args: argparse.Namespace) -> int:
    try:
        result = collect_diagnostics()
    except Exception:
        print(
            f"jrbar doctor: {PUBLIC_COLLECTION_ERROR_MESSAGE}",
            file=sys.stderr,
        )
        return 1

    # A running core daemon adds its own self-report (timings, CPU, frame
    # counts). Absent or unreachable, the local probes stand alone.
    daemon = None
    socket_path = getattr(args, "socket", None)
    try:
        daemon = core_doctor_document(socket_path)
    except Exception:
        daemon = None

    try:
        if args.json:
            document = json.loads(encode_diagnostic_result(result))
            if isinstance(daemon, dict):
                document["daemon"] = {
                    "pid": daemon.get("pid"),
                    "uptime_seconds": daemon.get("uptime_seconds"),
                    "performance": daemon.get("performance"),
                    "row_checks": daemon.get("row_checks"),
                }
            output = json.dumps(document, allow_nan=False, ensure_ascii=True, sort_keys=True) + "\n"
        else:
            output = render_diagnostic_result(result) + "\n"
            if isinstance(daemon, dict) and isinstance(daemon.get("performance"), dict):
                output += "\n" + render_performance_section(daemon["performance"]) + "\n"
            if isinstance(daemon, dict) and isinstance(daemon.get("row_checks"), dict):
                output += "\n" + render_row_checks(daemon["row_checks"]) + "\n"
    except Exception:
        print(
            f"jrbar doctor: {PUBLIC_COLLECTION_ERROR_MESSAGE}",
            file=sys.stderr,
        )
        return 1
    sys.stdout.write(output)

    if args.export is not None:
        try:
            write_diagnostic_export(args.export, result)
        except DoctorExportError as error:
            print(f"jrbar doctor: {error.public_message}", file=sys.stderr)
            return 1
        print("diagnostic export: saved")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    monitor = monitor_from_args(args)
    snapshot = current_snapshot(monitor)
    if args.json:
        print(json.dumps(snapshot.to_dict(), indent=2))
    else:
        print(render_snapshot(snapshot, include_stale=args.all))
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    monitor = monitor_from_args(args)
    color = should_use_color(args.no_color)
    try:
        if sys.stdout.isatty():
            print("\033[?25l", end="")
        while True:
            snapshot = current_snapshot(monitor)
            print("\033[2J\033[H", end="")
            print(
                render_watch_dashboard(
                    snapshot,
                    interval=args.interval,
                    recent_seconds=args.recent_seconds,
                    include_stale=args.all,
                    color=color,
                )
            )
            sys.stdout.flush()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0
    finally:
        if sys.stdout.isatty():
            print("\033[?25h", end="")


def cmd_watch_run(args: argparse.Namespace) -> int:
    command = tuple(args.provider_command)
    if command[:1] == ("--",):
        command = command[1:]
    if not command:
        command = (args.provider,)
    observer = hook_command_arguments(
        args.provider,
        default_log_path(args.provider),
    )
    try:
        plan = plan_watch_run(
            args.provider,
            command,
            observer_command=observer,
        )
        result = execute_watch_run(plan)
    except WatchRunPlanError as error:
        print(f"watch-run: refused ({error.refusal.value})", file=sys.stderr)
        return 2
    except OSError:
        print("watch-run: provider invocation could not be started", file=sys.stderr)
        return 127
    return result.exit_code


def cmd_demo(args: argparse.Namespace) -> int:
    try:
        run = build_demo_run(
            args.scenario,
            seed=args.seed,
            max_events=args.max_events,
        )
    except (TypeError, ValueError) as error:
        print(f"demo: {error}", file=sys.stderr)
        return 2
    final = run.final_snapshot
    render = final.to_render_input()
    payload = {
        "scenario": run.scenario.value,
        "seed": run.seed,
        "event_count": len(run.events),
        "event_kinds": [event.kind for event in run.events],
        "snapshot_count": len(run.snapshots),
        "safety": run.safety.as_dict(),
        "final": {
            "at": final.at.isoformat(),
            "agents": list(final.to_projection_rows()),
            "quota_count": len(final.quotas),
            "device_count": len(final.devices),
            "remote_machine_count": len(final.machines),
            "dnd": final.dnd,
            "low_power": final.low_power,
            "light": {
                "mode": render.light_mode,
                "pattern": render.pattern,
                "color": render.color,
                "brightness": render.brightness,
            },
        },
    }
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True, default=str))
        return 0
    print(f"JR-Bar demo: {run.scenario.value}")
    print(
        f"  {len(run.events)} events, {len(final.agents)} agents, "
        f"{len(final.devices)} devices, {len(final.machines)} remote machines"
    )
    print(
        f"  light: {render.light_mode} / {render.pattern} / "
        f"{render.brightness}%"
    )
    print("  safety: no hooks, credentials, network, filesystem, or hardware access")
    return 0


def cmd_leds(args: argparse.Namespace) -> int:
    monitor = monitor_from_args(args)
    leds = AgentLedController(
        device_path=args.device,
        file_name=args.file_name,
        dry_run=args.dry_run,
    )

    try:
        while True:
            snapshot = current_snapshot(monitor)
            result = leds.sync_mode(snapshot.aggregate.mode)
            if result.changed or result.error or args.once:
                print(render_led_sync_result(result, snapshot, dry_run=args.dry_run))
                sys.stdout.flush()

            if args.once:
                return 2 if result.error else 0

            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


def cmd_install(args: argparse.Namespace) -> int:
    failures: list[str] = []
    results = install_hook_results(args, failures=failures)
    print_install_results(results, dry_run=args.dry_run)
    return install_exit_code(args, results, failures)


def install_exit_code(args: argparse.Namespace, results, failures: list[str]) -> int:
    """1 when what was asked for did not happen: the one provider named, or
    every provider of ``all``. A partial ``all`` stays 0 (it installed what it
    could and said what it skipped), since a Mac rarely has every agent."""
    if not failures:
        return 0
    return 1 if args.provider != "all" or not results else 0


def selected_hook_providers(provider: str) -> tuple[str, ...]:
    return HOOK_PROVIDERS if provider == "all" else (provider,)


def install_hook_results(args: argparse.Namespace, failures: list[str] | None = None):
    providers = selected_hook_providers(args.provider)
    results = []
    for provider in providers:
        log_path = install_log_path(provider, args)
        try:
            results.append(
                install_provider_hooks(
                    provider, log_path=log_path, dry_run=args.dry_run,
                    state_dir=default_state_dir(),
                )
            )
        except HookVerificationError as exc:
            # Refused, not failed: nothing was written. Say so and keep
            # going -- one broken interpreter must not hide the other
            # providers' outcomes.
            print(f"{provider}: {exc}")
            if failures is not None:
                failures.append(provider)
        except Exception as exc:
            # A config JR-Bar will not touch (a symlink, a file another
            # tool owns) or cannot read raises here. It is one provider's
            # problem: say so and let the rest install.
            print(f"{provider}: skipped ({_failure_reason(exc)})", file=sys.stderr)
            print_install_failure_hint(provider, exc)
            if failures is not None:
                failures.append(provider)
    return results


def print_install_results(results, *, dry_run: bool) -> None:
    for result in results:
        action = "would update" if dry_run and result.changed else "updated"
        if not result.changed:
            action = "already configured"
        print(f"{result.provider}: {action}")
        print(f"  config: {result.config_path}")
        print(f"  log: {result.log_path}")
        if result.backup_path:
            print(f"  backup: {result.backup_path}")
        note = "" if dry_run else install_note(result)
        if note:
            print(f"  {note}")
        # Claude's disableAllHooks stays as the person set it, so say when it
        # keeps every hook, JR-Bar's included, from running.
        if getattr(result, "claude_hooks_disabled", False):
            print(f"  {result.public_warning}")


def cmd_uninstall(args: argparse.Namespace) -> int:
    providers = selected_hook_providers(args.provider)
    outcomes: list[tuple[str, InstallResult | Exception]] = []
    for provider in providers:
        log_path = uninstall_log_path(provider, args)
        try:
            outcomes.append((provider, uninstall_provider_hooks(
                provider, log_path=log_path, dry_run=args.dry_run,
                state_dir=default_state_dir(),
            )))
        except Exception as exc:
            # One config JR-Bar refuses to edit (a dotfiles symlink) or
            # cannot read (a commented JSON file) must not hide the other
            # providers. Waive a refusal when the file carries no hook marker.
            clean = _config_names_no_jrbar(provider) if isinstance(exc, (OSError, ValueError)) else None
            if clean is not None:
                outcomes.append((provider, InstallResult(
                    provider, clean, log_path or default_state_dir() / f"{provider}.jsonl",
                    False, None, args.dry_run,
                )))
            else:
                outcomes.append((provider, exc))

    failed = False
    for provider, outcome in outcomes:
        if isinstance(outcome, Exception):
            failed = True
            print_uninstall_failure(provider, outcome)
            continue
        action = "would remove" if args.dry_run and outcome.changed else "removed"
        if not outcome.changed:
            action = "already uninstalled"
        print(f"{outcome.provider}: {action}")
        print(f"  config: {outcome.config_path}")
        print(f"  log: {outcome.log_path}")
        if outcome.backup_path:
            print(f"  backup: {outcome.backup_path}")
        if args.purge_backups:
            from .install import purge_config_backups

            try:
                backups = purge_config_backups(outcome.config_path, dry_run=args.dry_run)
            except OSError as exc:
                print(f"{provider}: could not purge backups for {outcome.config_path} ({exc})", file=sys.stderr)
                failed = True
            else:
                for path in backups:
                    print(f"  {'would remove' if args.dry_run else 'removed'} backup: {path}")
    if args.provider == "all" and not failed and not args.dry_run:
        # Every hook that ran the launcher is gone; the launcher goes too.
        from .install import remove_stable_hook_shim

        remove_stable_hook_shim()
    return 1 if failed else 0


# Executables, module names and provider plugin identifiers written by JR-Bar.
_JRBAR_MARKERS = (
    "jrbar-hook", "sidepulse-hook", "jrbar.", "sidepulse.hook_", "sidepulse_cli.hook_",
    "agent_monitor.hook_", "hook_entry.py", "hook_client.py", "agent-monitor hook-",
    "sidepulse hook-", "jrbar-core", "jr-bar.app/contents/", "jrbar-status",
)


def _config_names_no_jrbar(provider: str) -> Path | None:
    """The provider's config path when it can be read as it is -- through a
    dotfiles symlink, comments and all -- and nothing in it names JR-Bar;
    None otherwise. A read only: nothing is created, tightened or written."""
    try:
        config = provider_spec(provider).config_path(None)
    except Exception:
        return None
    if _regular_config_has_no_markers(config, _JRBAR_MARKERS):
        return config
    return None


def _failure_reason(exc: Exception) -> str:
    return f"{type(exc).__name__}: {str(exc)[:500]}"


def print_install_failure_hint(provider: str, exc: Exception) -> None:
    """The config JR-Bar left alone and what would make it installable."""
    try:
        config = provider_spec(provider).config_path(None)
    except Exception:
        config = None
    if config is not None:
        print(f"  config: {config}", file=sys.stderr)
    if isinstance(exc, OSError) and "refusing" in str(exc):
        hint = (
            "JR-Bar does not edit a symlinked or shared-writable config; "
            "make it a plain file you own, then run this again."
        )
    elif isinstance(exc, ValueError):
        hint = (
            "JR-Bar could not read this config as plain JSON; fix or remove "
            "the broken part, then run this again."
        )
    else:
        hint = "Fix the problem above, then run this again."
    print(f"  {hint}", file=sys.stderr)


def print_uninstall_failure(provider: str, exc: Exception) -> None:
    """Name the provider, the reason and the config, on stderr.

    Never worded as a removal: the person is about to delete the app, and
    a hook left behind points into it."""
    print(f"{provider}: could not remove hooks ({_failure_reason(exc)})", file=sys.stderr)
    try:
        config = provider_spec(provider).config_path(None)
    except Exception:
        config = None
    if config is not None:
        print(f"  config: {config}", file=sys.stderr)
    if isinstance(exc, OSError) and "refusing" in str(exc):
        hint = (
            "JR-Bar does not edit a symlinked or shared-writable config; "
            "remove its entries by hand."
        )
    elif isinstance(exc, ValueError):
        hint = (
            "JR-Bar could not parse this config; "
            "remove its entries by hand."
        )
    else:
        hint = "Fix the problem above, or remove its entries by hand, then run this again."
    print(f"  {hint}", file=sys.stderr)


def cmd_hook_log(args: argparse.Namespace) -> int:
    return hook_log_main(args.provider, args.log)


def cmd_hook_client(args: argparse.Namespace) -> int:
    return hook_client_main(args.provider, args.log)


def monitor_from_args(args: argparse.Namespace) -> AgentMonitor:
    if any(getattr(args, f"{provider}_log", None) for provider in HOOK_PROVIDERS):
        fallback_sources = default_sources()
        sources = []
        for provider in HOOK_PROVIDERS:
            explicit = getattr(args, f"{provider}_log", None)
            if explicit:
                sources.append(SourceSpec(provider, explicit.expanduser()))
            else:
                sources.extend(source for source in fallback_sources if source.provider == provider)
    else:
        sources = list(default_sources())

    return AgentMonitor(
        sources=sources,
        stale_after_seconds=args.stale_after,
        tool_running_timeout_seconds=args.tool_running_timeout,
        max_lines_per_source=args.max_lines,
    )


def current_snapshot(monitor: AgentMonitor):
    """One snapshot whose aggregate a quiet sub-agent's wait cannot set,
    unless sub-agent asks are on."""
    snapshot = monitor.snapshot()
    if load_settings().subagent_asks_alert:
        return snapshot
    return with_quiet_subagents(snapshot)


def install_log_path(provider: str, args: argparse.Namespace) -> Path:
    explicit = getattr(args, f"{provider}_log", None)
    if explicit:
        return explicit.expanduser()
    log_dir = getattr(args, "log_dir", None)
    if log_dir:
        return log_dir.expanduser() / f"{provider}.jsonl"
    return default_log_path(provider)


def uninstall_log_path(provider: str, args: argparse.Namespace) -> Path | None:
    explicit = getattr(args, f"{provider}_log", None)
    return explicit.expanduser() if explicit else None


def full_watts_from_args(args: argparse.Namespace) -> float | None:
    if getattr(args, "full_watts", None) is not None:
        return parse_full_watts(args.full_watts)
    return load_settings().battery_full_charge_watts


def render_snapshot(snapshot, include_stale: bool = False) -> str:
    lines = []
    aggregate = snapshot.aggregate
    lines.append(
        f"Aggregate: {aggregate.mode_label} "
        f"({aggregate.active_count} active, {aggregate.stale_count} stale)"
    )
    if aggregate.representative:
        lines.append(f"Reason: {describe_status(aggregate.representative, snapshot.collected_at)}")
    lines.append("")
    lines.append("Sources:")
    for source in snapshot.sources:
        marker = "ok" if source.path.exists() else "missing"
        lines.append(f"  {source.provider}: {source.path} [{marker}]")

    statuses = list(snapshot.statuses)
    if include_stale:
        statuses.extend(snapshot.stale_statuses)

    lines.append("")
    lines.append("Agents:")
    if not statuses:
        lines.append("  none")
    else:
        for status in statuses:
            lines.append(f"  {describe_status(status, snapshot.collected_at)}")
    return "\n".join(lines)


def render_watch_dashboard(
    snapshot,
    interval: float,
    recent_seconds: float,
    include_stale: bool = False,
    color: bool = False,
) -> str:
    width = max(80, shutil.get_terminal_size((120, 24)).columns)
    statuses = visible_watch_statuses(snapshot, recent_seconds, include_stale)
    aggregate = snapshot.aggregate
    timestamp = snapshot.collected_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    title = colorize("Agent Monitor", "1", color)
    aggregate_text = colorize(aggregate.mode_label, mode_color(aggregate.mode), color)
    recent_text = "all known agents" if include_stale else f"last {format_duration(recent_seconds)}"

    lines = [
        f"{title}  aggregate={aggregate_text}  agents={len(statuses)}  updated={timestamp}",
        f"refresh={interval:g}s  showing={recent_text}  active={aggregate.active_count}  stale={aggregate.stale_count}  quit=Ctrl-C",
        "=" * min(width, 120),
    ]

    if aggregate.representative:
        lines.append(
            "reason: "
            + colorize(
                describe_status(aggregate.representative, snapshot.collected_at),
                mode_color(aggregate.representative.mode),
                color,
            )
        )
    else:
        lines.append("reason: no recent agent status")

    lines.extend(["", "Sources"])
    for source in snapshot.sources:
        ok = source.path.exists()
        marker = colorize("OK", "32", color) if ok else colorize("MISS", "31", color)
        lines.append(f"  {marker:<4} {source.provider:<7} {source.path}")

    lines.extend(["", "Recently Active Agents"])
    if not statuses:
        lines.append("  none")
        return "\n".join(lines)

    table_width = min(width, 140)
    fixed_width = 9 + 22 + 18 + 20 + 8 + 18 + 16 + 18
    cwd_width = max(18, table_width - fixed_width)
    widths = [9, 22, 18, 20, 8, 18, 16, cwd_width]
    headers = ["Provider", "Agent", "Origin", "Mode", "Age", "Event", "Tool", "Cwd"]
    lines.append(table_separator(widths))
    lines.append(table_row(headers, widths))
    lines.append(table_separator(widths))
    for status in statuses:
        age = format_duration(status.age_seconds(snapshot.collected_at))
        row = [
            status.provider,
            status.display_name,
            status.origin or "-",
            status.mode_label,
            age,
            status.event_name,
            status.tool_name or "-",
            status.cwd or "-",
        ]
        lines.append(table_row(row, widths, mode_index=3, mode=status.mode, color=color))
    lines.append(table_separator(widths))
    return "\n".join(lines)


def visible_watch_statuses(snapshot, recent_seconds: float, include_stale: bool) -> list[AgentStatus]:
    statuses = list(snapshot.statuses)
    if include_stale:
        statuses.extend(snapshot.stale_statuses)
        return sorted(statuses, key=lambda status: (status.priority, -status.updated_at.timestamp()))

    if recent_seconds > 0:
        statuses = [
            status
            for status in statuses
            if status.age_seconds(snapshot.collected_at) <= recent_seconds
        ]

    return sorted(statuses, key=lambda status: (status.priority, -status.updated_at.timestamp()))


def describe_status(status: AgentStatus, now) -> str:
    age = int(status.age_seconds(now))
    stale = " stale" if status.stale else ""
    origin = f" origin={status.origin}" if status.origin else ""
    tool = f" tool={status.tool_name}" if status.tool_name else ""
    cwd = f" cwd={status.cwd}" if status.cwd else ""
    return (
        f"{status.display_name}: {status.mode_label}"
        f" event={status.event_name}{origin}{tool} age={age}s{stale}{cwd}"
    )


def render_led_sync_result(result: LedStatusWrite, snapshot, dry_run: bool = False) -> str:
    if result.error:
        return f"LEDs: {result.label} error={result.error}"

    action = "would write" if dry_run else "wrote"
    target = result.target if result.target is not None else "-"
    lines = [
        (
            f"LEDs: {action} {result.label} to {target} "
            f"(aggregate={snapshot.aggregate.mode_label}, active={snapshot.aggregate.active_count})"
        )
    ]
    if dry_run and result.program:
        lines.append(result.program)
    return "\n".join(lines)


def render_battery_led_result(result, snapshot, dry_run: bool = False) -> str:
    if result.error:
        return f"Battery LEDs: error={result.error}"

    action = "would write" if dry_run else "wrote"
    target = result.target if result.target is not None else "-"
    lines = [
        (
            f"Battery LEDs: {action} {snapshot.percent}% "
            f"({format_watts(snapshot.adapter_power)}/"
            f"{format_watts(snapshot.full_charge_watts)}, "
            f"{snapshot.charge_speed_ratio() * 100:.0f}% speed) to {target}"
        )
    ]
    if dry_run and result.program:
        lines.append(result.program)
    return "\n".join(lines)


def table_separator(widths: list[int]) -> str:
    return "+" + "+".join("-" * (width + 2) for width in widths) + "+"


def table_row(
    cells: list[str],
    widths: list[int],
    mode_index: int | None = None,
    mode=None,
    color: bool = False,
) -> str:
    padded = []
    for index, (cell, width) in enumerate(zip(cells, widths)):
        text = truncate(str(cell), width).ljust(width)
        if mode_index is not None and index == mode_index and mode is not None:
            text = colorize(text, mode_color(mode), color)
        padded.append(f" {text} ")
    return "|" + "|".join(padded) + "|"


def truncate(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    if width <= 1:
        return text[:width]
    return text[: width - 1] + "."


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m{rest:02d}s"
    hours, minutes = divmod(minutes, 60)
    # A whole hour drops its zeros, the app's rule (duration_words).
    return f"{hours}h" if minutes == 0 else f"{hours}h{minutes:02d}m"


def should_use_color(no_color: bool) -> bool:
    return (
        not no_color
        and "NO_COLOR" not in os.environ
        and sys.stdout.isatty()
    )


def colorize(text: str, code: str, enabled: bool) -> str:
    if not enabled:
        return text
    return f"\033[{code}m{text}\033[0m"


def mode_color(mode) -> str:
    return {
        "blocked_error": "31;1",
        "waiting_for_input": "33;1",
        "tool_running": "36;1",
        "long_task_progress": "35;1",
        "working": "34;1",
        "completed": "32;1",
        "idle_ready": "37",
    }.get(getattr(mode, "value", str(mode)), "37")
