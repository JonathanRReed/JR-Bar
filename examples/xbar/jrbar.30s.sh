#!/bin/bash
# <xbar.title>JR-Bar</xbar.title>
# <xbar.desc>Your coding agents and their quota, from JR-Bar's local same-UID socket.</xbar.desc>
# <xbar.author>JR-Bar</xbar.author>
# <xbar.dependencies>JR-Bar running locally</xbar.dependencies>
#
# An xbar (and SwiftBar) plugin that reads JR-Bar's same-UID Unix socket
# (~/.local/state/jrbar/core.sock) every 30 seconds. It never reads
# serve-token, never sends a bearer token over loopback TCP, and never uses
# HTTP proxies. Read only; it shows numbers and words, no meters.

exec "${JRBAR_PYTHON:-/usr/bin/python3}" - <<'PY'
import json
import os
import re
import socket
import stat
import sys
import time

_ESCAPE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[ -/]*[@-~]")
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f|]+")


def clean(value: object) -> str:
    text = _ESCAPE.sub("", "" if value is None else str(value))
    return _CTRL.sub(" ", text).strip()


def offline() -> None:
    print("JR ·")
    print("---")
    print("JR-Bar is not answering on its local socket | color=gray")
    print("Open JR-Bar so its background service is running | color=gray")
    sys.exit(0)


def verified_socket_path() -> str | None:
    raw = os.environ.get("JRBAR_CORE_SOCKET") or os.path.join(
        os.path.expanduser("~"), ".local", "state", "jrbar", "core.sock"
    )
    path = os.path.abspath(raw)
    parent = os.path.dirname(path)
    uid = os.getuid()
    try:
        parent_info = os.lstat(parent)
        sock_info = os.lstat(path)
    except OSError:
        return None
    if (
        not stat.S_ISDIR(parent_info.st_mode)
        or parent_info.st_uid != uid
        or (parent_info.st_mode & 0o022) != 0
    ):
        return None
    if (
        not stat.S_ISSOCK(sock_info.st_mode)
        or sock_info.st_uid != uid
        or (sock_info.st_mode & 0o022) != 0
    ):
        return None
    return path


def read_state(sock_path: str) -> dict | None:
    deadline = time.monotonic() + 3.0
    buf = bytearray()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(3.0)
            conn.connect(sock_path)
            while True:
                while b"\n" in buf:
                    line, _, rest = bytes(buf).partition(b"\n")
                    buf = bytearray(rest)
                    try:
                        frame = json.loads(line.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        continue
                    if isinstance(frame, dict) and frame.get("t") == "state":
                        return frame
                if len(buf) > (1 << 20):
                    return None
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                conn.settimeout(left)
                chunk = conn.recv(65536)
                if not chunk:
                    return None
                buf.extend(chunk)
    except OSError:
        return None


sock_path = verified_socket_path()
state = read_state(sock_path) if sock_path else None
if not isinstance(state, dict):
    offline()

aggregate = state.get("aggregate") if isinstance(state.get("aggregate"), dict) else {}
active = int(aggregate.get("active") or 0)
waiting = int(aggregate.get("needs_you") or 0)
failed = int(aggregate.get("failed") or 0)
parts = ["JR"]
if waiting > 0:
    parts.append(f"{waiting} waiting")
if active > 0:
    parts.append(f"{active} working")
if failed > 0:
    parts.append(f"{failed} failed")
print(" ".join(parts) if len(parts) > 1 else "JR idle")
print("---")

now = time.time()
usage = state.get("usage") if isinstance(state.get("usage"), dict) else {}
providers = usage.get("providers") if isinstance(usage.get("providers"), list) else []
for row in providers:
    if not isinstance(row, dict):
        continue
    provider = clean(row.get("id"))
    if not provider:
        continue
    constrained = row.get("constrained") if isinstance(row.get("constrained"), dict) else None
    used = constrained.get("used_pct") if constrained else None
    resets_at = constrained.get("resets_at") if constrained else None
    if isinstance(used, (int, float)) and not isinstance(used, bool):
        left = max(0.0, min(100.0, 100.0 - float(used)))
        line = f"{provider} {left:.0f}% left"
    else:
        status_word = clean(str(row.get("state") or "").replace("_", " "))
        line = f"{provider} {status_word}".rstrip()
    if isinstance(resets_at, (int, float)) and not isinstance(resets_at, bool):
        minutes = int((float(resets_at) - now) // 60)
        if minutes >= 1440:
            line += f" · resets in {minutes // 1440}d"
        elif minutes >= 60:
            line += f" · resets in {minutes // 60}h {minutes % 60}m"
        elif minutes >= 0:
            line += f" · resets in {minutes}m"
    print(line)

print("---")
print("Open JR-Bar's Usage Center | href=jrbar://usage")
PY
