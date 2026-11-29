from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from jrbar import core_runtime, core_usage_history, token_history_index, usage_graph_worker, usage_index_worker

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def history_fixture(monkeypatch, tmp_path):
    for variable in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(token_history_index, "_ENABLED", True)
    now = datetime.now(timezone.utc)
    extra = tmp_path / "extra"
    for index, folder in enumerate((tmp_path / ".claude", extra)):
        projects = folder / "projects" / "synthetic"
        projects.mkdir(parents=True)
        payload = {"type": "assistant", "timestamp": now.isoformat(),
                   "sessionId": f"synthetic-{index}",
                   "message": {"id": f"synthetic-{index}", "model": "claude-sonnet-4-5",
                               "usage": {"input_tokens": 100, "output_tokens": 20}}}
        (projects / "session.jsonl").write_text(json.dumps(payload) + "\n")
    settings = SimpleNamespace(
        token_history_enabled=True, usage_graph_days=30, usage_display_mode="tokens",
        usage_graph_providers=("claude",), provider_extra_homes={"claude": (str(extra),)},
    )
    from jrbar.provider_homes import scan_extra_homes

    override = scan_extra_homes.set(settings.provider_extra_homes)
    try:
        yield settings, now
    finally:
        scan_extra_homes.reset(override)
        path = tmp_path / "state" / "jrbar" / "token-history.sqlite3"
        index = token_history_index._INDEXES.pop(str(path), None)
        if index is not None:
            index.close()


def test_disposable_index_matches_in_process_buckets_and_includes_extra_home(history_fixture, monkeypatch):
    settings, now = history_fixture
    projected = usage_index_worker.history_document(settings, "claude", 30, now=now.timestamp())
    assert projected["reading_files"] == 0
    assert projected["records"] == 2
    assert projected["days"][-1]["tokens_in"] == 200
    records = core_usage_history.scan_provider_records("claude", days=30)
    assert projected == core_usage_history.usage_history_document(
        records, provider="claude", range_name="30d", now=now.timestamp(),
    )

    options = {"days": 30, "metric": "tokens", "provider_ids": ["claude"], "t3_policy": None}
    child_graph = usage_index_worker.graph_document(settings, **options)
    monkeypatch.setattr(usage_graph_worker, "_usage_doc_cache_read", lambda: {})
    monkeypatch.setattr(usage_graph_worker, "_usage_doc_cache_store", lambda *_: None)
    same_process = usage_graph_worker.usage_graph_document(settings, indexed_only=True, **options)
    assert child_graph == json.loads(json.dumps(same_process))
    assert sum(child_graph["graph"]["series"][0]["values"]) >= 200


def test_bundle_entry_script_accepts_the_worker_command(history_fixture):
    settings, now = history_fixture
    request = {"job": "history", "provider": "claude", "days": 30, "now": now.timestamp(),
               "parent": os.getpid(), "extra_homes": settings.provider_extra_homes}
    completed = subprocess.run(
        [sys.executable, str(ROOT / "packaging" / "jrbar_entry.py"), "usage-index"],
        input=json.dumps(request), text=True, capture_output=True, timeout=25,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["document"]["records"] == 2


def test_frozen_parent_reexecutes_the_helper_and_env_can_roll_back(monkeypatch):
    requests = []
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delenv(usage_index_worker.IN_PROCESS_ENV, raising=False)

    def run(command, **options):
        requests.append(command)
        return SimpleNamespace(returncode=0, stdout=b'{"document":{"graph": {}}}')

    monkeypatch.setattr(subprocess, "run", run)
    settings = SimpleNamespace(token_history_enabled=True)
    assert core_runtime._cmd_usage_graph(SimpleNamespace(settings=settings), {}) == {"graph": {}}
    assert requests == [[sys.executable, "usage-index"]]
    monkeypatch.setenv(usage_index_worker.IN_PROCESS_ENV, "1")
    assert usage_index_worker.in_process()
