"""Old Gemini settings and state can coexist with supported providers."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from jrbar.activity_ledger import ActivityRestoreHealth
from jrbar.activity_ledger_store import load_activity_ledger
from jrbar.private_io import atomic_private_write
from jrbar.provider_usage_settings import load_provider_usage_settings
from jrbar.provider_usage_store import load_provider_usage_state
from jrbar.settings import load_settings_document
from jrbar.token_history_index import TokenHistoryIndex


def test_legacy_settings_ignore_gemini(tmp_path):
    path = tmp_path / "settings.json"
    atomic_private_write(path, """{
      "settings_schema_version": 2,
      "transcript_monitoring": {"gemini": true, "pi": true},
      "providers": {"gemini": {"enabled": true}},
      "usage_graph_providers": ["gemini", "antigravity"]
    }""")
    loaded = load_settings_document(path)

    assert not loaded.compatibility.read_only
    assert loaded.settings.transcript_enabled("pi")
    assert loaded.settings.usage_graph_providers == ("antigravity",)
    assert "gemini" not in loaded.settings.to_dict()["transcript_monitoring"]


def test_legacy_usage_preferences_ignore_gemini(tmp_path):
    path = tmp_path / "provider-usage-settings.json"
    atomic_private_write(path, """{
      "settings_schema_version": 3,
      "providers": [
        {"provider_id": "gemini", "enabled": true},
        {"provider_id": "antigravity", "enabled": false}
      ]
    }""")
    loaded = load_provider_usage_settings(path)

    assert not loaded.read_only
    assert not loaded.settings.preference("antigravity").enabled
    assert "gemini" not in {row.provider_id for row in loaded.settings.providers}


def test_legacy_quota_cache_ignores_gemini(tmp_path):
    path = tmp_path / "provider-usage.json"
    atomic_private_write(path, """{
      "schema_version": 3,
      "refreshed_at": 1787000000,
      "snapshots": [
        {"provider_id": "gemini", "observed_at": 1787000000, "state": "unavailable"},
        {"provider_id": "antigravity", "observed_at": 1787000000, "state": "ready",
         "lanes": [{"provider_id": "antigravity", "lane_id": "gemini-weekly",
                    "label": "Gemini Weekly", "scope": "gemini", "bindable": true,
                    "remaining_percent": 45, "source_id": "antigravity-app"}]}
      ]
    }""")
    state = load_provider_usage_state(path)

    assert [row.provider_id for row in state.snapshots] == ["antigravity"]
    assert state.snapshots[0].lanes[0].lane_id == "gemini-weekly"


def test_legacy_activity_ledger_ignores_gemini(tmp_path):
    path = tmp_path / "activity-ledger.json"
    atomic_private_write(path, """{
      "version": 2, "last_seen_epoch": 1787000000, "entries": [
        {"provider": "gemini", "kind": "completed", "label": "Old work",
         "detail": null, "duration_seconds": null, "subject_id": "gemini:demo",
         "occurred_at_epoch": 1787000001},
        {"provider": "codex", "kind": "completed", "label": "Current work",
         "detail": null, "duration_seconds": null, "subject_id": "codex:demo",
         "occurred_at_epoch": 1787000002}
      ]
    }""")
    restored = load_activity_ledger(path)

    assert restored.health is ActivityRestoreHealth.HEALTHY
    assert [entry.provider for entry in restored.ledger.entries] == ["codex"]


def test_legacy_token_history_tables_are_ignored(tmp_path):
    path = tmp_path / "token-history.sqlite3"
    claude_root = tmp_path / "claude"
    claude_root.mkdir()
    transcript = claude_root / "session.jsonl"
    transcript.write_text(json.dumps({
        "type": "assistant",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "message": {"id": "example", "model": "claude-sonnet-4-5", "usage": {"input_tokens": 10}},
    }) + "\n")
    roots = {"claude": (claude_root,)}
    with closing(TokenHistoryIndex(path, background_build=False)) as original:
        assert original.scan(roots).input_tokens == 10
    with closing(sqlite3.connect(path)) as db:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS gemini_progress (file INTEGER PRIMARY KEY, resume TEXT)")
            db.execute("""CREATE TABLE IF NOT EXISTS gemini_stage (
                file INTEGER, dedupe BLOB, record TEXT, PRIMARY KEY(file,dedupe)) WITHOUT ROWID""")
            db.execute("INSERT INTO gemini_progress VALUES (1, '{}')")
    with closing(TokenHistoryIndex(path, background_build=False)) as index:
        totals = index.scan({**roots, "gemini": (tmp_path / "gemini",)})

    assert totals.input_tokens == 10
    assert set(totals.source_coverage) == {"claude"}
