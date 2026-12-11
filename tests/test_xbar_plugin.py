"""Hermetic tests for examples/xbar/jrbar.30s.sh: same-UID Unix socket, no serve-token over TCP."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "examples" / "xbar" / "jrbar.30s.sh"


def _serve_once(sock_path: Path, state_frame: dict) -> tuple[threading.Thread, threading.Event]:
    ready = threading.Event()

    def run() -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(sock_path))
            os.chmod(sock_path, 0o600)
            server.listen(1)
            server.settimeout(5.0)
            ready.set()
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.sendall((json.dumps({"t": "hello", "v": 1}) + "\n").encode("utf-8"))
                conn.sendall((json.dumps(state_frame) + "\n").encode("utf-8"))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(timeout=3.0)
    return thread, ready


def test_xbar_plugin_reads_same_uid_socket_without_bearer_or_proxy(tmp_path_factory: pytest.TempPathFactory) -> None:
    # macOS limits Unix socket addresses to 104 bytes, including the worker directory.
    tmp_path = tmp_path_factory.mktemp("xbar")
    source = SCRIPT.read_text(encoding="utf-8")
    assert "serve-token" not in source or "never reads" in source
    assert "Authorization:" not in source
    assert "JRBAR_SERVE_URL" not in source
    assert "curl" not in source

    state_dir = tmp_path / ".local" / "state" / "jrbar"
    state_dir.mkdir(parents=True)
    os.chmod(state_dir, 0o700)
    sock_path = state_dir / "core.sock"
    # Synthetic token file must never be needed or transmitted.
    token_file = state_dir / "serve-token"
    token_file.write_text("synthetic-unused-token-0123456789", encoding="utf-8")
    os.chmod(token_file, 0o600)

    state = {
        "t": "state",
        "v": 1,
        "aggregate": {"active": 2, "needs_you": 1, "failed": 0},
        "usage": {
            "providers": [
                {
                    "id": "claude",
                    "state": "ready",
                    "constrained": {"used_pct": 25.0, "resets_at": time.time() + 3600},
                },
                {
                    "id": "codex|href=http://evil.invalid\x1b]52;c;QUFB\x07",
                    "state": "needs_sign_in",
                    "constrained": None,
                },
            ]
        },
    }
    thread, _ = _serve_once(sock_path, state)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "JRBAR_PYTHON": sys.executable,
        "JRBAR_CORE_SOCKET": str(sock_path),
        "http_proxy": "http://proxy.invalid:8080",
        "HTTP_PROXY": "http://proxy.invalid:8080",
    }
    result = subprocess.run(["/bin/bash", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=10)
    thread.join(timeout=3.0)

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "JR 1 waiting 2 working"
    assert any(line.startswith("claude 75% left") for line in lines)
    assert "\x1b" not in result.stdout
    assert "href=http://evil.invalid" in result.stdout and "|href=" not in result.stdout
    assert "synthetic-unused-token" not in result.stdout


def test_xbar_plugin_refuses_symlink_or_world_writable_socket_dir(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    os.chmod(real_dir, 0o700)
    real_sock = real_dir / "core.sock"

    # Symlink to a real socket must be refused.
    link_dir = tmp_path / "link"
    link_dir.mkdir()
    os.chmod(link_dir, 0o700)
    link_sock = link_dir / "core.sock"
    link_sock.symlink_to(real_sock)

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "JRBAR_PYTHON": sys.executable,
        "JRBAR_CORE_SOCKET": str(link_sock),
    }
    result = subprocess.run(["/bin/bash", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=10)
    assert result.returncode == 0
    assert "JR ·" in result.stdout

    # Group/world-writable parent directory must also be refused.
    open_dir = tmp_path / "open"
    open_dir.mkdir()
    os.chmod(open_dir, 0o777)
    open_sock = open_dir / "core.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(open_sock))
        os.chmod(open_sock, 0o600)
        env["JRBAR_CORE_SOCKET"] = str(open_sock)
        result = subprocess.run(["/bin/bash", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=10)
    assert result.returncode == 0
    assert "JR ·" in result.stdout
