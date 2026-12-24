#!/bin/bash
set -euo pipefail

# Removes JR-Bar from one user's Mac: the hooks it wrote, its helpers, the
# `jrbar` command-line link, the app, and (with --purge-state) its data.
#
# The app installs to ~/Applications (make clean-install, the default pkg
# choice) or /Applications (sudo installer). Both are probed, in that order.
# The `jrbar` link lives at ~/.local/bin/jrbar (Settings > Shortcuts >
# Command line) or, from older packages, /usr/local/bin/jrbar. A link is
# removed only when it points into a JR-Bar bundle, the same rule the app's
# own Remove button uses; anything else at that path is left alone.
#
# It quits the running app and daemon first, puts the Mac's sleep setting back
# (`pmset disablesleep 0`, while it is still root and before the sudoers rule
# that lets the app do it goes away), and switches the login item off. Saved
# provider keys and the settings seal live in the login Keychain: they are
# deleted only with --purge-keychain.
#
# --dry-run prints every step instead of taking it and needs no sudo. The
# The JRBAR_* path variables below exist only for dry runs and tests. A real
# root run resolves the account home and accepts only the two supported app
# locations.

PACKAGE_ID="com.jonathanreed.jrbar"
LEGACY_PACKAGE_ID="io.sidepulse.app"
AGENT_LABELS="com.jonathanreed.jrbar.core com.jonathanreed.jrbar.ui com.jonathanreed.jrbar.app io.sidepulse.agentstatus com.sidepulse.agentstatus com.jonathanreed.jrbar.sdejectguard io.sidepulse.sdejectguard"
RECEIPT_DIR="/var/db/jrbar"
LEGACY_RECEIPT_DIR="/var/db/sidepulse"
PURGE_STATE=0
PURGE_KEYCHAIN=0
REMOVE_APP=1
FORCE_REMOVE_APP=0
DRY_RUN=0
TARGET_USER="${JRBAR_USER:-${SIDEPULSE_USER:-}}"

usage() {
    cat <<'EOF'
Usage: sudo ./scripts/uninstall-macos.sh [options]

  --user NAME    Remove user-owned JR-Bar integrations for NAME.
  --keep-app     Keep JR-Bar.app (in ~/Applications or /Applications).
  --force-remove-app
                 Remove the app and helper even if config cleanup fails.
  --purge-state  Also remove JR-Bar settings, logs, history, and config backups.
  --purge-keychain
                 Also delete the provider keys and settings seal JR-Bar saved
                 in the login Keychain.
  --dry-run      Print each step instead of taking it (no sudo needed).
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --user)
            shift
            [ "$#" -gt 0 ] || { usage >&2; exit 2; }
            TARGET_USER="$1"
            ;;
        --keep-app) REMOVE_APP=0 ;;
        --force-remove-app) FORCE_REMOVE_APP=1 ;;
        --purge-state) PURGE_STATE=1 ;;
        --purge-keychain) PURGE_KEYCHAIN=1 ;;
        --dry-run) DRY_RUN=1 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

if [ "$DRY_RUN" -eq 0 ] && [ "$(/usr/bin/id -u)" -ne 0 ]; then
    echo "Run the macOS uninstaller with sudo (or add --dry-run to see the steps)." >&2
    exit 2
fi

if [ -z "$TARGET_USER" ]; then
    TARGET_USER="$(/usr/bin/stat -f '%Su' /dev/console)"
fi
if [ -z "$TARGET_USER" ] || [ "$TARGET_USER" = "root" ] || [ "$TARGET_USER" = "loginwindow" ]; then
    echo "Specify the JR-Bar user with --user NAME." >&2
    exit 2
fi

if [ "$DRY_RUN" -eq 0 ] && { \
    [ -n "${JRBAR_HOME:-}" ] || \
    [ -n "${JRBAR_APP_PATH:-${SIDEPULSE_APP_PATH:-}}" ] || \
    [ -n "${JRBAR_SYSTEM_APPLICATIONS:-}" ] || \
    [ -n "${JRBAR_CLI_LINK:-${SIDEPULSE_CLI_LINK:-}}" ] || \
    [ -n "${JRBAR_RECEIPT_DIR:-${SIDEPULSE_RECEIPT_DIR:-}}" ]; }; then
    echo "Path overrides are allowed only with --dry-run." >&2
    exit 2
fi

if [ -n "${JRBAR_HOME:-}" ]; then
    TARGET_HOME="$JRBAR_HOME"
else
    TARGET_HOME="$(/usr/bin/dscl . -read "/Users/$TARGET_USER" NFSHomeDirectory 2>/dev/null | /usr/bin/sed -n 's/^NFSHomeDirectory: //p')"
fi
if [ -z "$TARGET_HOME" ] || [ ! -d "$TARGET_HOME" ] || [ -L "$TARGET_HOME" ]; then
    echo "Could not resolve a safe home directory for $TARGET_USER." >&2
    exit 2
fi
RESOLVED_HOME="$(cd "$TARGET_HOME" && pwd -P)"
if [ "$RESOLVED_HOME" != "$TARGET_HOME" ]; then
    echo "Refusing a home directory that resolves somewhere else: $TARGET_HOME" >&2
    exit 2
fi
TARGET_UID="$(/usr/bin/id -u "$TARGET_USER" 2>/dev/null || echo 0)"
if [ "$TARGET_UID" -eq 0 ]; then
    echo "Could not resolve a non-root user id for $TARGET_USER." >&2
    exit 2
fi
if [ "$DRY_RUN" -eq 1 ]; then
    RECEIPT_DIR="${JRBAR_RECEIPT_DIR:-${SIDEPULSE_RECEIPT_DIR:-$RECEIPT_DIR}}"
fi

# Take a step, or with --dry-run say it.
act() {
    if [ "$DRY_RUN" -eq 1 ]; then
        printf 'would run:'
        printf ' %q' "$@"
        printf '\n'
    else
        "$@"
    fi
}

# Which JR-Bar.app: an explicit path, else every copy there is (the user's
# first, then the system's). With no copy at all, the system path stands in so
# the rest of the script still has something to name. The hooks are taken out
# with the first copy's daemon; every copy is removed at the end.
SYSTEM_APPS="${JRBAR_SYSTEM_APPLICATIONS:-/Applications}"
APP_PATHS=()
if [ -n "${JRBAR_APP_PATH:-${SIDEPULSE_APP_PATH:-}}" ]; then
    APP_PATHS=("${JRBAR_APP_PATH:-$SIDEPULSE_APP_PATH}")
else
    if [ -d "$TARGET_HOME/Applications/JR-Bar.app" ]; then
        APP_PATHS+=("$TARGET_HOME/Applications/JR-Bar.app")
    fi
    if [ -d "$SYSTEM_APPS/JR-Bar.app" ]; then
        APP_PATHS+=("$SYSTEM_APPS/JR-Bar.app")
    fi
    if [ "${#APP_PATHS[@]}" -eq 0 ]; then
        APP_PATHS=("$SYSTEM_APPS/JR-Bar.app")
    fi
fi
for candidate_app in "${APP_PATHS[@]}"; do
    case "$candidate_app" in
        "$TARGET_HOME/Applications/JR-Bar.app"|"$SYSTEM_APPS/JR-Bar.app") ;;
        *) echo "Refusing unsafe JR-Bar application path: $candidate_app" >&2; exit 2 ;;
    esac
    if [ -L "$candidate_app" ]; then
        echo "Refusing symlinked JR-Bar application: $candidate_app" >&2
        exit 2
    fi
    echo "JR-Bar.app: $candidate_app"
done
APP_PATH="${APP_PATHS[0]}"
# The Swift app takes no arguments; the command line is the bundled daemon.
APP_BINARY="$APP_PATH/Contents/MacOS/JR-Bar"
CORE_BINARY="$APP_PATH/Contents/Helpers/jrbar-core.app/Contents/MacOS/jrbar-core"

if [ ! -x "$CORE_BINARY" ]; then
    for candidate_app in "${APP_PATHS[@]}"; do
        candidate_core="$candidate_app/Contents/Helpers/jrbar-core.app/Contents/MacOS/jrbar-core"
        if [ -x "$candidate_core" ]; then
            CORE_BINARY="$candidate_core"
            break
        fi
    done
fi
if [ ! -x "$CORE_BINARY" ] && [ -x "$TARGET_HOME/.local/share/jrbar/venv/bin/jrbar" ]; then
    CORE_BINARY="$TARGET_HOME/.local/share/jrbar/venv/bin/jrbar"
fi

USER_XDG=()
for name in XDG_CONFIG_HOME XDG_STATE_HOME XDG_DATA_HOME XDG_CACHE_HOME; do
    value="${!name-}"
    case "$value" in /*) USER_XDG+=("$name=$value") ;; esac
done
run_as_user() {
    act /bin/launchctl asuser "$TARGET_UID" \
        /usr/bin/sudo -H -u "$TARGET_USER" \
        /usr/bin/env \
            HOME="$TARGET_HOME" \
            USER="$TARGET_USER" \
            LOGNAME="$TARGET_USER" \
            ${USER_XDG[@]+"${USER_XDG[@]}"} \
            "$@"
}

# Quit the running app and daemon first. Left running, the app would write
# its hooks back while they are being taken out, and the daemon would keep the
# lid hold (or a socket) alive under a deleted bundle. SIGTERM lets both shut
# down cleanly; whatever is still there after a few seconds is killed.
quit_process() {
    local name="$1" waited=0
    act /usr/bin/pkill -TERM -U "$TARGET_UID" -x "$name" || true
    if [ "$DRY_RUN" -eq 1 ]; then
        return 0
    fi
    while /usr/bin/pgrep -U "$TARGET_UID" -x "$name" >/dev/null 2>&1; do
        waited=$((waited + 1))
        if [ "$waited" -gt 12 ]; then
            # The daemon opens the app again when it dies without quitting, so
            # it goes before an app that has to be killed.
            /usr/bin/pkill -KILL -U "$TARGET_UID" -x jrbar-core >/dev/null 2>&1 || true
            /usr/bin/pkill -KILL -U "$TARGET_UID" -x "$name" >/dev/null 2>&1 || true
            break
        fi
        /bin/sleep 0.5
    done
}
# Boot the jobs out first so launchd cannot restart them during the quit.
# Refuse symlinked Library or LaunchAgents ancestors and drop privileges to the
# target user before unlinking any user-owned plist.
LAUNCH_AGENTS_DIR="$TARGET_HOME/Library/LaunchAgents"
SAFE_LAUNCH_AGENTS=0
if [ -d "$TARGET_HOME/Library" ] && [ ! -L "$TARGET_HOME/Library" ] \
    && [ -d "$LAUNCH_AGENTS_DIR" ] && [ ! -L "$LAUNCH_AGENTS_DIR" ]; then
    SAFE_LAUNCH_AGENTS=1
fi
for label in $AGENT_LABELS; do
    plist="$LAUNCH_AGENTS_DIR/$label.plist"
    if [ "$SAFE_LAUNCH_AGENTS" -eq 1 ] && { [ -f "$plist" ] || [ -L "$plist" ]; }; then
        if [ "$DRY_RUN" -eq 1 ]; then
            act /bin/launchctl bootout "gui/$TARGET_UID" "$plist"
        else
            /bin/launchctl bootout "gui/$TARGET_UID" "$plist" >/dev/null 2>&1 || true
        fi
        run_as_user /bin/rm -f "$plist"
    elif [ "$DRY_RUN" -eq 0 ]; then
        /bin/launchctl bootout "gui/$TARGET_UID/$label" >/dev/null 2>&1 || true
    fi
done
quit_process "JR-Bar"
quit_process "jrbar-core"
# JR-Bar turns the menu bar apps it hid back on when it quits. A crash or the
# kill above leaves its note of them behind: have the app put them right while
# it is still here. `open` starts it as itself, which is who macOS let use the
# list of switches; it asks for nothing and quits.
SWITCH_STATE="$TARGET_HOME/.local/state"
case "${XDG_STATE_HOME-}" in /*) SWITCH_STATE="$XDG_STATE_HOME" ;; esac
SWITCH_NOTE="$SWITCH_STATE/jrbar/menubar-switches.json"
if [ -f "$SWITCH_NOTE" ]; then
    if [ "$DRY_RUN" -eq 1 ] || [ -d "$APP_PATH" ]; then
        run_as_user /usr/bin/open -n -W --env JRBAR_MENU_BAR_SWITCHES=restore \
            --env "XDG_STATE_HOME=$SWITCH_STATE" "$APP_PATH" || true
    fi
    if [ "$DRY_RUN" -eq 0 ] && [ -f "$SWITCH_NOTE" ]; then
        echo "note: some apps JR-Bar hid may still be off the menu bar. Turn them on in System Settings > Menu Bar." >&2
    fi
fi
# Claude Code's status line points at a shim inside this bundle: put back
# the one the person had (or remove ours) before the bundle goes.
#
# Each step runs even when an earlier one fails, so everything that can be
# removed is. Report unfinished hook cleanup after the other integrations
# are removed.
FAILED_HOOK_STEPS=""
FAILED_OTHER_STEPS=""
BACKUPS_LEFT=0
if [ ! -x "$CORE_BINARY" ]; then
    echo "JR-Bar's bundled daemon is missing. Skipping provider hook cleanup and continuing the uninstall." >&2
    FAILED_HOOK_STEPS="provider hook cleanup"
else
    if ! run_as_user "$CORE_BINARY" agent-monitor uninstall claude-statusline; then
        FAILED_HOOK_STEPS="$FAILED_HOOK_STEPS
  agent-monitor uninstall claude-statusline"
    fi
    HOOK_PURGE=()
    if [ "$PURGE_STATE" -eq 1 ]; then
        if [ "$DRY_RUN" -eq 1 ] || run_as_user "$CORE_BINARY" agent-monitor uninstall --help 2>/dev/null \
            | /usr/bin/grep -q -- '--purge-backups'; then
            HOOK_PURGE=(--purge-backups)
        else
            BACKUPS_LEFT=1
            echo "This JR-Bar helper cannot purge config backups. Continuing provider hook cleanup." >&2
        fi
    fi
    if ! run_as_user "$CORE_BINARY" agent-monitor uninstall all ${HOOK_PURGE[@]+"${HOOK_PURGE[@]}"}; then
        FAILED_HOOK_STEPS="$FAILED_HOOK_STEPS
  agent-monitor uninstall all"
    fi
    if ! run_as_user "$CORE_BINARY" sdejectguard uninstall --scope user; then
        FAILED_OTHER_STEPS="
  sdejectguard uninstall --scope user"
    fi
fi
if [ -n "$FAILED_HOOK_STEPS" ] && [ "$FORCE_REMOVE_APP" -eq 0 ]; then
    REMOVE_APP=0
fi
# Switch the login item off while the bundle is still here (the app answers
# JRBAR_LOGIN_ITEM=off and exits). Only when the app is going: a kept app keeps
# its choice. A failure only means it was never on.
if [ "$REMOVE_APP" -eq 1 ]; then
    for candidate_app in "${APP_PATHS[@]}"; do
        candidate_binary="$candidate_app/Contents/MacOS/JR-Bar"
        if [ "$DRY_RUN" -eq 1 ] || [ -x "$candidate_binary" ]; then
            run_as_user JRBAR_LOGIN_ITEM=off "$candidate_binary" \
                || echo "note: could not switch the login item off; if JR-Bar is still listed, remove it in System Settings > General > Login Items." >&2
        fi
    done
fi

# System cleanup uses fixed reviewed paths. Never execute a binary from the
# target user's writable app bundle as root.
# Put sleep back first: the sudoers rule below is what lets the app clear the
# closed-lid hold, so with it gone a leftover `disablesleep 1` would stay for
# good. This runs as root with a fixed system binary, never from the bundle.
act /usr/bin/pmset -a disablesleep 0 \
    || echo "note: could not reset disablesleep; run 'sudo pmset -a disablesleep 0'." >&2
for sudoers in /etc/sudoers.d/jrbar-disablesleep /etc/sudoers.d/sidepulse-disablesleep; do
    if [ -e "$sudoers" ] || [ -L "$sudoers" ]; then
        act /bin/rm -f "$sudoers"
    fi
done

for plist in \
    "/Library/LaunchDaemons/com.jonathanreed.jrbar.sdejectguard.plist" \
    "/Library/LaunchDaemons/io.sidepulse.sdejectguard.plist"; do
    if [ -e "$plist" ] || [ -L "$plist" ]; then
        if [ "$DRY_RUN" -eq 1 ]; then
            act /bin/launchctl bootout system "$plist"
        else
            /bin/launchctl bootout system "$plist" >/dev/null 2>&1 || true
        fi
        act /bin/rm -f "$plist"
    fi
done
for owned in \
    "/Library/Application Support/JR-Bar/sd-eject-guard/JR-Bar SD Eject Guard" \
    "/Library/Application Support/JR-Bar/sd-eject-guard/SidePulse Pro Eject Prevention" \
    "/Library/Application Support/JR-Bar/sd-eject-guard/sd_eject_guard" \
    "/Library/Application Support/SidePulse/sd-eject-guard/JR-Bar SD Eject Guard" \
    "/Library/Application Support/SidePulse/sd-eject-guard/SidePulse Pro Eject Prevention" \
    "/Library/Application Support/SidePulse/sd-eject-guard/sd_eject_guard"; do
    if [ -e "$owned" ] || [ -L "$owned" ]; then
        act /bin/rm -f "$owned"
    fi
done
for directory in \
    "/Library/Application Support/JR-Bar/sd-eject-guard" \
    "/Library/Application Support/SidePulse/sd-eject-guard"; do
    if [ -d "$directory" ] && [ ! -L "$directory" ]; then
        if [ "$DRY_RUN" -eq 1 ]; then
            act /bin/rmdir "$directory"
        else
            /bin/rmdir "$directory" >/dev/null 2>&1 || true
        fi
    fi
done

# True when a link points into some JR-Bar bundle: this one, a moved one,
# a dev build, or the exact app executable an older package linked.
points_into_jrbar() {
    local destination
    destination="$(/usr/bin/readlink "$1")" || return 1
    case "$destination" in
        "$APP_BINARY") return 0 ;;
        */JR-Bar.app/Contents/*|*/JR-Bar-dev.app/Contents/*) return 0 ;;
        *) return 1 ;;
    esac
}

# The `jrbar` link: the user's ~/.local/bin one (what Settings installs)
# and the /usr/local/bin one older packages wrote, plus the pre-rename name.
if [ -n "${JRBAR_CLI_LINK:-${SIDEPULSE_CLI_LINK:-}}" ]; then
    CLI_LINKS=("${JRBAR_CLI_LINK:-$SIDEPULSE_CLI_LINK}")
else
    CLI_LINKS=("$TARGET_HOME/.local/bin/jrbar" "/usr/local/bin/jrbar")
fi
for link in "${CLI_LINKS[@]}" /usr/local/bin/sidepulse; do
    if [ -L "$link" ] && points_into_jrbar "$link"; then
        act /bin/rm -f "$link"
    elif [ -e "$link" ] || [ -L "$link" ]; then
        echo "Left existing $link unchanged because JR-Bar does not own it."
    fi
done

act /bin/rm -rf "$RECEIPT_DIR" "$LEGACY_RECEIPT_DIR"

purge_state_root() {
    local root="$1"
    if [ -n "$FAILED_HOOK_STEPS" ] && [ "$FORCE_REMOVE_APP" -eq 0 ] && [ -d "$root/hook-edits" ]; then
        echo "Kept $root because it has records needed to undo hook edits." >&2
    else
        run_as_user /bin/rm -rf "$root"
    fi
}

if [ "$PURGE_STATE" -eq 1 ]; then
    run_as_user /bin/rm -rf \
        "$TARGET_HOME/.config/jrbar" \
        "$TARGET_HOME/Library/Application Support/JR-Bar" \
        "$TARGET_HOME/Library/Preferences/com.jonathanreed.jrbar.plist" \
        "$TARGET_HOME/Library/Caches/com.jonathanreed.jrbar" \
        "$TARGET_HOME/Library/Logs/JR-Bar" \
        "$TARGET_HOME/Library/HTTPStorages/com.jonathanreed.jrbar" \
        "$TARGET_HOME/.config/sidepulse" \
        "$TARGET_HOME/.local/state/sidepulse" \
        "$TARGET_HOME/Library/Application Support/SidePulse"
    purge_state_root "$TARGET_HOME/.local/state/jrbar"
    if [ -z "$FAILED_HOOK_STEPS" ] || [ "$FORCE_REMOVE_APP" -eq 1 ]; then
        run_as_user /bin/rm -rf "$TARGET_HOME/.local/share/jrbar" "$TARGET_HOME/.local/share/sidepulse"
    fi
    for assignment in ${USER_XDG[@]+"${USER_XDG[@]}"}; do
        root="${assignment#*=}"
        [ "${root%/}/jrbar" != "$TARGET_HOME/.local/share/jrbar" ] || continue
        if [ "${assignment%%=*}" = XDG_DATA_HOME ] && [ -n "$FAILED_HOOK_STEPS" ] && [ "$FORCE_REMOVE_APP" -eq 0 ]; then
            continue
        fi
        purge_state_root "${root%/}/jrbar"
        run_as_user /bin/rm -rf "${root%/}/sidepulse"
    done
fi

if [ "$PURGE_KEYCHAIN" -eq 1 ]; then
    # Items are found by their service name (JR-Bar's own, and the one used
    # before the rename), so nothing else in the Keychain is touched. Each
    # delete runs as the person, in their session, where the login Keychain is.
    if [ "$DRY_RUN" -eq 1 ]; then
        KEYCHAIN_SERVICES="com.jonathanreed.jrbar.settings-seal com.jonathanreed.jrbar.provider.NAME"
    else
        KEYCHAIN_SERVICES="$(/bin/launchctl asuser "$TARGET_UID" \
            /usr/bin/sudo -H -u "$TARGET_USER" /usr/bin/security dump-keychain 2>/dev/null \
            | /usr/bin/sed -n -E 's/^ *"svce"<blob>="((com\.jonathanreed\.jrbar\.|io\.sidepulse\.provider\.)[^"]*)"$/\1/p' \
            | /usr/bin/sort -u)" || KEYCHAIN_SERVICES=""
    fi
    for service in $KEYCHAIN_SERVICES; do
        if [ "$DRY_RUN" -eq 1 ]; then
            run_as_user /usr/bin/security delete-generic-password -s "$service"
            continue
        fi
        # One delete removes one item, and a service can hold several accounts.
        attempts=0
        while [ "$attempts" -lt 16 ]; do
            attempts=$((attempts + 1))
            if ! run_as_user /usr/bin/security delete-generic-password -s "$service" >/dev/null 2>&1; then
                break
            fi
        done
    done
fi

if [ "$REMOVE_APP" -eq 1 ]; then
    for candidate_app in "${APP_PATHS[@]}"; do
        act /bin/rm -rf "$candidate_app"
    done
fi

# Forget only the exact installer receipt owned by the supported JR-Bar PKG.
# Leaving it behind would make a verified clean reinstall indistinguishable
# from an upgrade at the package database boundary.
for package_id in "$PACKAGE_ID" "$LEGACY_PACKAGE_ID"; do
    if /usr/sbin/pkgutil --pkg-info "$package_id" >/dev/null 2>&1; then
        if [ "$DRY_RUN" -eq 1 ]; then
            act /usr/sbin/pkgutil --forget "$package_id"
        else
            /usr/sbin/pkgutil --forget "$package_id" >/dev/null
        fi
    fi
done

if [ "$DRY_RUN" -eq 1 ]; then
    printf '%s\n' "Dry run: nothing was removed for $TARGET_USER."
elif [ -n "$FAILED_HOOK_STEPS$FAILED_OTHER_STEPS" ]; then
    {
        echo "JR-Bar continued the uninstall for $TARGET_USER. Failed steps:$FAILED_HOOK_STEPS$FAILED_OTHER_STEPS"
        if [ -n "$FAILED_HOOK_STEPS" ]; then
            if [ "$REMOVE_APP" -eq 0 ]; then
                echo "JR-Bar kept the app and helper because an agent config may still use them."
            fi
            echo "Remove any remaining JR-Bar entries from the configs named above, then run the uninstaller again."
        fi
    } >&2
    exit 1
elif [ "$BACKUPS_LEFT" -eq 1 ]; then
    echo "JR-Bar integrations removed for $TARGET_USER. Config backups may remain." >&2
    exit 1
else
    printf '%s\n' "JR-Bar integrations removed for $TARGET_USER."
fi
