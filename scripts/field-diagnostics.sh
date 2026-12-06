#!/bin/sh
# A small shell diagnostic for when the bundled CLI cannot run.
set -u

section() { printf '\n== %s\n' "$1"; }

echo "JR-Bar field diagnostics"
section "system"
/usr/bin/sw_vers 2>/dev/null || echo "macOS version unavailable"
/usr/bin/uname -m

section "install"
for location in user system; do
    case "$location" in
        user) app="$HOME/Applications/JR-Bar.app" ;;
        system) app="/Applications/JR-Bar.app" ;;
    esac
    if [ -d "$app" ]; then
        echo "app: $location Applications/JR-Bar.app"
    fi
done
for label in com.jonathanreed.jrbar.core com.jonathanreed.jrbar.ui; do
    if [ -f "$HOME/Library/LaunchAgents/$label.plist" ]; then
        echo "$label: plist present"
    fi
done

section "state files"
state="${JRBAR_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/jrbar}"
for name in core.sock hook-ingress.sock core-crash.log hook-ingress-rejections.jsonl; do
    if [ -e "$state/$name" ]; then
        printf '%s: %s\n' "$name" "$(/usr/bin/stat -f '%z bytes' "$state/$name" 2>/dev/null || echo present)"
    else
        echo "$name: missing"
    fi
done

section "hooks"
for provider in claude codex; do
    case "$provider" in
        claude) config="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/settings.json" ;;
        codex) config="${CODEX_HOME:-$HOME/.codex}/config.toml" ;;
    esac
    if [ -f "$config" ]; then
        echo "$provider config: present"
    else
        echo "$provider config: missing"
    fi
done

section "devices"
volume_root=${JRBAR_TEST_VOLUME_ROOT:-${SIDEPULSE_TEST_VOLUME_ROOT:-/Volumes}}
count=0
for volume in "$volume_root"/SidePulse* "$volume_root"/PulseDot*; do
    if [ -d "$volume" ]; then count=$((count + 1)); fi
done
echo "SidePulse volumes mounted: $count"
echo "For full diagnostics, run jrbar doctor --json."
