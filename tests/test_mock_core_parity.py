"""The mock daemon (`app/scripts/mock-core.py`) speaks the same expanded
contract the Swift app was built against: session dismissal, history
watermarks, scene packs, detected-agent metadata and the serve token.
These tests load the script in-process and drive its command handler the
way the socket loop does.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MOCK_PATH = ROOT / "app" / "scripts" / "mock-core.py"


@pytest.fixture(scope="module")
def mock_module():
    spec = importlib.util.spec_from_file_location("mock_core_under_test", MOCK_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def world(mock_module):
    return mock_module.World(step_seconds=0.01, loop=False)


def _call(world, name, args=None):
    return world.handle_command({"name": name, "args": args or {}, "id": "t-1"})


def _error(reply) -> dict:
    assert reply["ok"] is False
    return reply["error"]


def test_settings_paths_use_a_synthetic_home(mock_module):
    path = mock_module.default_settings_document()["cloud_ingest_token_path"]
    synthetic = path == "/synthetic/jrbar-proof/.local/state/jrbar/cloud-ingest.token"
    assert synthetic


def test_session_paths_use_a_synthetic_home(world):
    paths = [session["cwd"] for session in world.sessions.values()]
    synthetic = bool(paths) and all(path.startswith("/synthetic/jrbar-proof/") for path in paths)
    assert synthetic


def test_session_usage_speaks_the_daemons_document(world) -> None:
    """X15: the mock's ``session_usage`` carries the daemon's keys, with one
    session that has ``window_tokens`` and one whose figure is null, so the
    app's Agent Overview window share is exercised both ways."""
    from jrbar import session_usage

    daemon_keys = set(
        session_usage.usage_document(
            "claude", session_usage._FileUsage(provider="claude", device=1, inode=1), since=0.0
        )
    )
    claude = next(sid for sid, s in world.sessions.items() if s["provider"] == "claude" and s["kind"] == "main")
    codex = next(sid for sid, s in world.sessions.items() if s["provider"] == "codex")
    gemini = next(sid for sid, s in world.sessions.items() if s["provider"] == "gemini")
    reply = _call(world, "session_usage", {"ids": [claude, codex, gemini, "remote:studio:claude:x"], "since": 0})
    assert reply["ok"] is True
    result = reply["result"]
    assert set(result["sessions"][claude]) == daemon_keys
    assert set(result["sessions"][codex]) == daemon_keys
    assert result["sessions"][claude]["window_tokens"] == 340_000
    assert result["sessions"][codex]["window_tokens"] is None
    assert result["gaps"] == {gemini: "unsupported_provider", "remote:studio:claude:x": "remote"}
    assert _error(_call(world, "session_usage", {"ids": []}))["code"] == "invalid_value"


# --- the mock's side of the app handshake (docs/CORE-PROTOCOL.md, "Who may send what") ---

_SECRET = bytes(range(32))


def test_the_mocks_proof_and_open_list_match_the_daemons(mock_module) -> None:
    from jrbar import core_auth

    assert mock_module.auth_proof(_SECRET, "a" * 32) == core_auth.auth_proof(_SECRET, "a" * 32)
    daemon_open = {
        name for name, kind in core_auth.COMMAND_PRIVILEGE.items()
        if kind == "open" and name not in ("set_setting", "reset_settings")
    }
    assert set(mock_module.MOCK_OPEN_COMMANDS) == daemon_open


def test_the_mock_dashboard_matches_the_daemons_cold_reply(mock_module) -> None:
    from jrbar.dashboard_feed import empty_bundle

    world = mock_module.World(step_seconds=0.01, loop=False)
    reply = world.handle_command({"name": "dashboard_feed", "id": "fixture"})
    assert reply["ok"] and reply["result"] == empty_bundle()
