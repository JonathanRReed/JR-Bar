"""Command-line control surface for JR-Bar's native provider platform."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TextIO

from .provider_browser_consent import (
    default_browser_consent_path,
    load_browser_consents,
    save_browser_consents,
)
from .provider_browser_import import import_devin_browser_session
from .provider_credential_store import ProviderCredentialStore
from .provider_instances import ProviderInstanceKey, ProviderInstanceProfile
from .provider_management import (
    BROWSER_CONSENT_SCOPES as _BROWSER_SCOPES,
)
from .provider_management import (
    CREDENTIAL_ACCOUNTS as _CREDENTIAL_ACCOUNTS,
)
from .provider_usage_consent import (
    migrate_usage_consent,
    overlay_usage_off,
    usage_disclosure,
    usage_off_snapshot,
)
from .provider_usage_platform import (
    ProviderSourceState,
    ProviderUsageSnapshot,
    provider_descriptor,
    provider_descriptors,
    provider_status_line,
)
from .provider_usage_runtime import ProviderUsageService, ProviderUsageState
from .provider_usage_settings import (
    ProviderUsageSettingsError,
    default_provider_usage_settings_path,
    load_provider_usage_settings,
    save_provider_usage_settings,
)
from .provider_usage_store import (
    default_provider_usage_state_path,
    load_provider_usage_state,
    save_provider_usage_state,
)
from .wording import quota_used_from_remaining


def _on_off(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized == "on":
        return True
    if normalized == "off":
        return False
    raise argparse.ArgumentTypeError("expected on or off")


def _notify_daemon_usage_refresh(provider: str) -> None:
    """Best-effort nudge: a running daemon re-reads the settings this CLI
    just wrote instead of waiting out its next scheduled refresh. The CLI
    must work with no daemon at all, so every failure mode is silent."""
    import socket as _socket

    try:
        from .core_server import default_core_socket_path, encode_frame

        connection = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        connection.settimeout(0.5)
        try:
            connection.connect(str(default_core_socket_path()))
            connection.sendall(
                encode_frame(
                    {
                        "t": "command",
                        "id": "cli-refresh",
                        "name": "refresh_usage",
                        "args": {"providers": [provider]},
                    }
                )
            )
        finally:
            connection.close()
    except Exception:
        pass


def _usage_consent_is_sealed(settings_target: Path) -> bool:
    """Whether JR-Bar seals the usage switches beside ``settings_target``.

    The app's background service keeps a seal for provider-usage.json in the
    ``settings.json`` next to it (``companion_seal.py``). Once there is one,
    a switch this command turns on is a change made outside the app: the
    service puts the file back and waits for the person to keep it in
    Settings. This command has no key, so it cannot turn a switch on there.
    """
    from .companion_seal import PROVIDER_USAGE, normalize_companion_seals
    from .private_io import read_private_text

    try:
        document = json.loads(
            read_private_text(settings_target.with_name("settings.json"), max_bytes=4 * 1024 * 1024)
        )
    except (OSError, ValueError):
        return False
    if not isinstance(document, dict):
        return False
    return PROVIDER_USAGE in normalize_companion_seals(document.get("companion_seals"))


def _sealed_usage_is_on(settings_target: Path, provider: str) -> bool:
    """Whether the app has ``provider`` on: both the sealed record the
    settings hold and the newest sealed record say so. The file itself can
    say on while a change made here still waits for Keep; the record the
    settings hold is what a restart trusts, and a newer one is what the
    running app took since (a switch turned off, say). This command has no
    key to check the records' signatures, so it only chooses which words to
    print; it grants nothing."""
    from .companion_seal import PROVIDER_USAGE, SNAPSHOT_SUFFIX, normalize_companion_seals
    from .private_io import read_private_text
    from .provider_usage_settings import required_usage_consent_version

    try:
        settings = json.loads(
            read_private_text(settings_target.with_name("settings.json"), max_bytes=4 * 1024 * 1024)
        )
    except (OSError, ValueError):
        return False
    sealed = normalize_companion_seals(settings.get("companion_seals") if isinstance(settings, dict) else None)
    digest = sealed.get(PROVIDER_USAGE)
    if digest is None:
        return False
    try:
        document = json.loads(
            read_private_text(
                settings_target.with_name(settings_target.name + SNAPSHOT_SUFFIX), max_bytes=4 * 1024 * 1024
            )
        )
    except (OSError, ValueError):
        return False
    if not isinstance(document, dict):
        return False
    records = [
        record
        for record in (document.get("records") if isinstance(document.get("records"), list) else [document])
        if isinstance(record, dict)
    ]
    match = next((record for record in reversed(records) if record.get("mac") == digest), None)

    def on(record: dict | None) -> bool:
        projection = record.get("projection") if record is not None else None
        rows = projection.get("rows") if isinstance(projection, dict) else None
        held = rows.get(f"{provider}\x1fdefault") if isinstance(rows, dict) else None
        return (
            isinstance(held, list) and bool(held) and type(held[0]) is int
            and held[0] >= required_usage_consent_version(provider)
        )

    return on(match) and on(records[-1] if records else None)


def _option(value: str) -> tuple[str, str]:
    key, separator, raw = value.partition("=")
    if not separator or not key or len(key) > 64 or len(raw) > 4096:
        raise argparse.ArgumentTypeError("expected key=value")
    return key, raw


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jrbar providers")
    commands = parser.add_subparsers(dest="command", required=True)

    status = commands.add_parser("status", help="Show native provider state")
    status.add_argument("--json", action="store_true")

    for command, summary in (
        ("enable", "Turn a provider on, including its usage read"),
        ("disable", "Turn a provider off and withdraw its usage consent"),
    ):
        item = commands.add_parser(command, help=summary)
        item.add_argument("provider", choices=[row.provider_id for row in provider_descriptors()])

    usage = commands.add_parser(
        "usage",
        help="Turn one provider's usage read on or off; it is off until you do",
    )
    usage.add_argument("provider", choices=[row.provider_id for row in provider_descriptors()])
    usage.add_argument("switch", type=_on_off, metavar="{on,off}")

    configure = commands.add_parser("configure")
    configure.add_argument("provider", choices=[row.provider_id for row in provider_descriptors()])
    configure.add_argument("--browser-sources", type=_on_off)
    configure.add_argument("--reset-celebrations", type=_on_off)
    configure.add_argument("--threshold-remaining", type=float)
    configure.add_argument("--option", action="append", type=_option, default=[])

    refresh = commands.add_parser("refresh")
    refresh.add_argument(
        "provider",
        nargs="?",
        choices=[row.provider_id for row in provider_descriptors()],
    )
    refresh.add_argument("--json", action="store_true")

    credentials = commands.add_parser("credential")
    credential_commands = credentials.add_subparsers(dest="credential_command", required=True)
    credential_set = credential_commands.add_parser("set")
    credential_set.add_argument("provider", choices=sorted(_CREDENTIAL_ACCOUNTS))
    credential_set.add_argument("account")
    credential_set.add_argument("--stdin", action="store_true", required=True)
    credential_remove = credential_commands.add_parser("remove")
    credential_remove.add_argument("provider", choices=sorted(_CREDENTIAL_ACCOUNTS))
    credential_remove.add_argument("account")
    credential_commands.add_parser("list")

    browser = commands.add_parser("browser-consent")
    browser_commands = browser.add_subparsers(dest="browser_command", required=True)
    grant = browser_commands.add_parser("grant")
    grant.add_argument("provider", choices=sorted(_BROWSER_SCOPES))
    grant.add_argument("--browser", required=True)
    grant.add_argument("--profile", required=True)
    grant.add_argument("--source-instance-id", default="default")
    grant.add_argument("--background-repair", action="store_true")
    revoke = browser_commands.add_parser("revoke")
    revoke.add_argument("provider", choices=sorted(_BROWSER_SCOPES))
    revoke.add_argument("--browser", required=True)
    revoke.add_argument("--profile", required=True)
    revoke.add_argument("--source-instance-id", default="default")
    list_consents = browser_commands.add_parser("list")
    list_consents.add_argument("--source-instance-id", default=None)
    import_session = browser_commands.add_parser("import")
    import_session.add_argument("provider", choices=("devin",))
    import_session.add_argument("--browser", required=True)
    import_session.add_argument("--profile", required=True)
    import_session.add_argument("--profile-root", type=Path, required=True)
    import_session.add_argument("--source-instance-id", default="default")

    return parser


def _snapshot_document(snapshot: ProviderUsageSnapshot) -> dict[str, object]:
    return {
        "provider_id": snapshot.provider_id,
        "label": provider_descriptor(snapshot.provider_id).label,
        "account": snapshot.account_label,
        "observed_at": snapshot.observed_at,
        "state": snapshot.state.value,
        "reason": snapshot.reason_code,
        "action": snapshot.action_label,
        "lanes": [
            {
                "id": lane.lane_id,
                "label": lane.label,
                "remaining_percent": lane.remaining_percent,
                "reset_at": lane.reset_at,
                "scope": lane.scope,
                "model": lane.model,
                "feature": lane.feature,
                "bindable": lane.bindable,
                "source": lane.source_id,
            }
            for lane in snapshot.lanes
        ],
        "input_tokens": snapshot.input_tokens,
        "cached_input_tokens": snapshot.cached_input_tokens,
        "output_tokens": snapshot.output_tokens,
        "model_count": snapshot.model_count,
        "estimated_cost_usd": snapshot.estimated_cost_usd,
        "cache_savings_usd": snapshot.cache_savings_usd,
        "credits_remaining": snapshot.credits_remaining,
        "incident": snapshot.incident,
    }


def _state_document(state: ProviderUsageState) -> dict[str, object]:
    return {
        "refreshed_at": state.refreshed_at,
        "next_refresh_at": state.next_refresh_at,
        "refreshing": state.refreshing,
        "providers": [_snapshot_document(snapshot) for snapshot in state.snapshots],
    }


def _print_state(state: ProviderUsageState, *, output: TextIO, as_json: bool) -> None:
    if as_json:
        json.dump(_state_document(state), output, ensure_ascii=False, sort_keys=True)
        output.write("\n")
        return
    if not state.snapshots:
        output.write("Provider usage has not been collected yet. Run `jrbar providers refresh`.\n")
        return
    for snapshot in state.snapshots:
        output.write(provider_status_line(snapshot) + "\n")
        if snapshot.action_label:
            output.write(f"  Action: {snapshot.action_label}\n")
        for lane in snapshot.lanes:
            remaining = (
                "unknown"
                if lane.remaining_percent is None
                else quota_used_from_remaining(lane.remaining_percent)
            )
            output.write(f"  {lane.label}: {remaining}\n")
        token_total = (
            snapshot.input_tokens
            + snapshot.cached_input_tokens
            + snapshot.output_tokens
        )
        if token_total:
            output.write(
                "  Tokens: "
                f"{token_total:,} · {snapshot.model_count} model"
                f"{'s' if snapshot.model_count != 1 else ''}\n"
            )
        if snapshot.estimated_cost_usd is not None:
            output.write(f"  Estimated cost: ${snapshot.estimated_cost_usd:.2f}\n")


def _initial_state(settings, now: float) -> ProviderUsageState:
    snapshots = []
    actions = {
        "codex": "Use Codex once or sign in",
        "claude": "Connect Claude usage",
        "cursor": "Enable Cursor browser access",
        "devin": "Enable Devin browser access",
        "grok": "Run grok login",
        "gemini": "Run gemini once to sign in",
        "antigravity": "Open Antigravity or run agy",
        "opencode": "Run opencode once",
        "openai-api": "Add OpenAI Admin key",
    }
    for preference in settings.providers:
        if preference.enabled and not preference.usage_consented:
            snapshots.append(
                usage_off_snapshot(
                    preference.provider_id,
                    observed_at=now,
                    source_instance_id=preference.source_instance_id,
                )
            )
            continue
        if not preference.enabled:
            state = ProviderSourceState.DISABLED
            reason = None
            action = None
        else:
            state = ProviderSourceState.SOURCE_NOT_FOUND
            reason = "not_collected"
            action = actions.get(preference.provider_id, "Check provider setup")
        snapshots.append(
            ProviderUsageSnapshot(
                provider_id=preference.provider_id,
                account_label=None,
                observed_at=now,
                state=state,
                reason_code=reason,
                action_label=action,
                lanes=(),
                input_tokens=0,
                cached_input_tokens=0,
                output_tokens=0,
                model_count=0,
                estimated_cost_usd=None,
                cache_savings_usd=None,
                credits_remaining=None,
                incident=None,
            )
        )
    return ProviderUsageState(tuple(snapshots), None, None, False)


def _load_state(
    loader: Callable[[], ProviderUsageState] | None,
    *,
    path: Path,
    settings,
    now: float,
) -> ProviderUsageState:
    state = loader() if loader is not None else load_provider_usage_state(path)
    if not state.snapshots:
        return _initial_state(settings, now)
    # A reading that came from a provider the person has not turned on is
    # not shown, whatever an older build left in the file.
    preferences = {item.identity: item for item in settings.providers}
    return replace(
        state,
        snapshots=tuple(
            overlay_usage_off(item, preferences[item.identity])
            if item.identity in preferences
            else item
            for item in state.snapshots
        ),
    )


def main(
    argv: list[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    home: Path | None = None,
    settings_path: Path | None = None,
    consent_path: Path | None = None,
    state_path: Path | None = None,
    credentials=None,
    state_loader: Callable[[], ProviderUsageState] | None = None,
    state_saver: Callable[[ProviderUsageState], object] | None = None,
    service_factory: Callable[..., object] = ProviderUsageService,
    clock: Callable[[], float] = time.time,
) -> int:
    args = build_parser().parse_args(argv)
    input_stream = sys.stdin if stdin is None else stdin
    output = sys.stdout if stdout is None else stdout
    root = Path.home() if home is None else Path(home)
    settings_target = (
        default_provider_usage_settings_path(root)
        if settings_path is None
        else Path(settings_path)
    )
    consent_target = (
        default_browser_consent_path(root)
        if consent_path is None
        else Path(consent_path)
    )
    state_target = (
        default_provider_usage_state_path(root)
        if state_path is None
        else Path(state_path)
    )
    credential_store = credentials or ProviderCredentialStore()
    try:
        # Once per install: what was on and returning usage stays on.
        migrate_usage_consent(
            settings_target,
            state_loader or (lambda: load_provider_usage_state(state_target)),
            log=lambda message: sys.stderr.write(message + "\n"),
        )
    except Exception:
        pass
    loaded_settings = load_provider_usage_settings(settings_target)
    settings = loaded_settings.settings

    if args.command == "status":
        state = _load_state(
            state_loader,
            path=state_target,
            settings=settings,
            now=float(clock()),
        )
        _print_state(state, output=output, as_json=args.json)
        return 0

    if args.command in {"enable", "disable", "usage"}:
        turning_on = (
            args.command == "enable"
            or (args.command == "usage" and args.switch is True)
        )
        label = provider_descriptor(args.provider).label
        # Already on at this build's consent version: nothing to grant, so
        # nothing waits for the app and the saved consent is left as it is.
        sealed = turning_on and _usage_consent_is_sealed(settings_target)
        already_on = (
            turning_on
            and settings.preference(args.provider).usage_consented
            and (not sealed or _sealed_usage_is_on(settings_target, args.provider))
        )
        updated = settings
        if args.command in {"enable", "disable"}:
            updated = updated.with_enabled(args.provider, args.command == "enable")
        if not already_on:
            updated = updated.with_usage_consent(
                args.provider,
                turning_on,
                source="cli",
                at=float(clock()),
            )
        save_provider_usage_settings(updated, settings_target, loaded=loaded_settings)
        if turning_on and not already_on and sealed:
            # Only the app can turn usage on once it protects the switches.
            # What was written here is held for Keep change in Settings.
            output.write(
                f"{label} usage is not on yet. JR-Bar protects this switch, so a change "
                "made outside the app waits for you there.\n"
                f"Open JR-Bar Settings and click Keep change, or turn on {label} in "
                f"Settings > Agents > {label} > Read usage.\n"
            )
            _notify_daemon_usage_refresh(args.provider)
            return 1
        if args.command == "disable":
            output.write(f"{label} disabled. Its usage read is off.\n")
        elif turning_on:
            disclosure = usage_disclosure(args.provider)
            output.write(
                f"{label} usage on. {disclosure.detail}\n"
                "Turn it off any time with "
                f"`jrbar providers usage {args.provider} off`.\n"
            )
        else:
            output.write(
                f"{label} usage off. Nothing is asked of {label} or read from "
                "its sign-in until you turn it back on.\n"
            )
        _notify_daemon_usage_refresh(args.provider)
        return 0

    if args.command == "configure":
        updated = settings
        try:
            if args.browser_sources is not None:
                updated = updated.with_browser_sources(args.provider, args.browser_sources)
            if args.reset_celebrations is not None:
                updated = updated.with_reset_celebrations(
                    args.provider,
                    args.reset_celebrations,
                )
            if args.threshold_remaining is not None:
                updated = updated.with_threshold_remaining(
                    args.provider,
                    args.threshold_remaining,
                )
            for key, value in args.option:
                if key == "go_usage" and (value or "").strip().lower() not in {"on", "off"}:
                    raise ProviderUsageSettingsError("go_usage is on or off")
                updated = updated.with_option(args.provider, key, value)
        except ProviderUsageSettingsError as error:
            output.write(f"Not saved: {error}. Nothing was changed.\n")
            return 2
        save_provider_usage_settings(updated, settings_target, loaded=loaded_settings)
        output.write(f"{provider_descriptor(args.provider).label} settings updated.\n")
        _notify_daemon_usage_refresh(args.provider)
        return 0

    if args.command == "credential":
        accounts = _CREDENTIAL_ACCOUNTS.get(getattr(args, "provider", ""), ())
        account = getattr(args, "account", "")
        if args.credential_command in {"set", "remove"} and account not in accounts:
            output.write("Unsupported credential account.\n")
            return 2
        if args.credential_command == "set":
            secret = input_stream.read()
            credential_store.set(args.provider, account, secret.strip())
            if account == "token":
                # A manually stored credential is the user's own data
                # again: a later consent revoke must not delete it.
                try:
                    from .provider_management import forget_browser_import

                    forget_browser_import(args.provider)
                except Exception:
                    pass
            label = "CLIProxyAPI" if args.provider == "cliproxy" else provider_descriptor(args.provider).label
            output.write(f"{label} credential stored in Keychain.\n")
            return 0
        if args.credential_command == "remove":
            removed = credential_store.delete(args.provider, account)
            output.write("Credential removed.\n" if removed else "Credential was not present.\n")
            return 0
        rows = []
        for provider_id, provider_accounts in _CREDENTIAL_ACCOUNTS.items():
            for provider_account in provider_accounts:
                result = credential_store.get(provider_id, provider_account)
                rows.append(
                    {
                        "provider_id": provider_id,
                        "account": provider_account,
                        "available": bool(result.available),
                    }
                )
        json.dump({"credentials": rows}, output, sort_keys=True)
        output.write("\n")
        return 0

    if args.command == "browser-consent":
        loaded_consents = load_browser_consents(consent_target)
        store = loaded_consents.store
        if args.browser_command == "grant":
            scope = _BROWSER_SCOPES[args.provider]
            updated = store.grant(
                provider_id=args.provider,
                browser=args.browser,
                profile=args.profile,
                domains=scope["domains"],
                fields=scope["fields"],
                background_repair=args.background_repair,
                granted_at=float(clock()),
                source_instance_id=args.source_instance_id,
            )
            save_browser_consents(updated, consent_target, loaded=loaded_consents)
            output.write("Browser consent granted. Import remains a separate action.\n")
            return 0
        if args.browser_command == "revoke":
            updated = store.revoke(
                args.provider,
                args.browser,
                args.profile,
                source_instance_id=args.source_instance_id,
            )
            save_browser_consents(updated, consent_target, loaded=loaded_consents)
            # Imported data is JR-Bar-owned: a revoke removes it only
            # while the stored credential is still the imported one (T26).
            from .provider_management import purge_imported_browser_data

            imported = purge_imported_browser_data(
                args.provider,
                args.source_instance_id,
                credential_store,
            )
            output.write("Browser consent revoked.\n")
            if imported == "removed":
                output.write("Imported credential removed.\n")
            elif imported == "retained":
                output.write("Imported credential could not be removed; delete it manually.\n")
            return 0
        if args.browser_command == "list":
            json.dump(
                {
                    "consents": [
                        {
                            "provider_id": item.provider_id,
                            "source_instance_id": item.source_instance_id,
                            "browser": item.browser,
                            "profile": item.profile,
                            "domains": list(item.domains),
                            "fields": list(item.fields),
                            "background_repair": item.background_repair,
                            "granted_at": item.granted_at,
                        }
                        for item in store.consents
                        if args.source_instance_id is None
                        or item.source_instance_id == args.source_instance_id
                    ]
                },
                output,
                sort_keys=True,
            )
            output.write("\n")
            return 0
        result = import_devin_browser_session(
            browser=args.browser,
            profile=args.profile,
            profile_root=args.profile_root,
            home=root,
            consents=store,
            credentials=credential_store,
            source_instance_id=args.source_instance_id,
        )
        if result.organization:
            try:
                settings.preference("devin", args.source_instance_id)
            except StopIteration:
                settings = settings.with_profile(
                    ProviderInstanceProfile(
                        ProviderInstanceKey("devin", args.source_instance_id),
                        label=(
                            f"{provider_descriptor('devin').label}"
                            f" · {args.source_instance_id}"
                        ),
                    )
                )
            updated_settings = settings.with_option(
                "devin",
                "organization",
                result.organization,
                source_instance_id=args.source_instance_id,
            ).with_browser_sources(
                "devin",
                True,
                source_instance_id=args.source_instance_id,
            )
            save_provider_usage_settings(
                updated_settings,
                settings_target,
                loaded=loaded_settings,
            )
        output.write(
            f"Devin browser import: {result.state.value}"
            + (f" ({result.reason})" if result.reason else "")
            + "\n"
        )
        return 0 if result.state.value == "imported" else 1

    if args.command == "refresh":
        saver = state_saver or (lambda value: save_provider_usage_state(value, state_target))
        service = service_factory(
            settings_loader=lambda: load_provider_usage_settings(settings_target),
            credentials=credential_store,
            home=root,
            state_loader=(state_loader or (lambda: load_provider_usage_state(state_target))),
            state_saver=None,
        )
        try:
            providers = None if args.provider is None else (args.provider,)
            state = service.refresh_now(providers=providers, force=True)
            saver(state)
        finally:
            service.close()
        _print_state(state, output=output, as_json=args.json)
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["build_parser", "main"]
