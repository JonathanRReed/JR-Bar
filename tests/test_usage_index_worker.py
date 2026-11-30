from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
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
    assert "\x1e" in completed.stderr
    assert json.loads(completed.stdout)["document"]["records"] == 2


def test_frozen_parent_reexecutes_the_helper_and_env_can_roll_back(monkeypatch):
    requests = []
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delenv(usage_index_worker.IN_PROCESS_ENV, raising=False)

    def run(command, environment, request, promote, *, end_by):
        requests.append(command)
        assert json.loads(request)["interactive"] is True
        assert promote is None
        return b'{"document":{"graph": {}}}'

    monkeypatch.setattr(usage_index_worker, "_worker_attempt", run)
    settings = SimpleNamespace(token_history_enabled=True)
    assert core_runtime._cmd_usage_graph(SimpleNamespace(settings=settings), {}) == {"graph": {}}
    assert requests == [[sys.executable, "usage-index"]]
    monkeypatch.setenv(usage_index_worker.IN_PROCESS_ENV, "1")
    assert usage_index_worker.in_process()


@pytest.mark.parametrize("reports_progress, ceiling", [(False, 300), (True, 300), (True, 50)])
def test_worker_deadline_follows_progress_and_promotes_a_warm_child(monkeypatch, reports_progress, ceiling):
    from jrbar.usage_index_worker import _PROGRESS, _read_worker, _WorkerStalled

    now = [0.0]
    sent = []
    pipes = [SimpleNamespace(fileno=lambda fd=fd: fd, close=lambda: None) for fd in range(3)]
    child = SimpleNamespace(stdin=pipes[0], stdout=pipes[1], stderr=pipes[2],
                            send_signal=sent.append, wait=lambda *, timeout: 0)
    arrivals = iter([(0, 0, b""), (25, 2, _PROGRESS), (49, 2, _PROGRESS),
                     (58, 1, b"{}"), (59, 1, b""), (59, 2, b"")]
                    if reports_progress else [(0, 0, b"")])
    data = [b""]

    class Selector:
        def __enter__(self):
            self.registered = {}
            return self

        def __exit__(self, *_):
            return None

        def register(self, pipe, event):
            self.registered[pipe.fileno()] = pipe

        def unregister(self, pipe):
            del self.registered[pipe.fileno()]

        def get_map(self):
            return self.registered

        def select(self, remaining):
            next_event = next(arrivals, None)
            if next_event is None or next_event[0] > now[0] + remaining:
                now[0] += remaining
                return []
            moment, fd, data[0] = next_event
            assert moment <= now[0] + remaining
            now[0] = moment
            return [(SimpleNamespace(fileobj=self.registered[fd], fd=fd), 0)]

    monkeypatch.setattr(usage_index_worker.selectors, "DefaultSelector", Selector)
    monkeypatch.setattr(os, "set_blocking", lambda *_: None)
    monkeypatch.setattr(os, "write", lambda fd, request: len(request))
    monkeypatch.setattr(os, "read", lambda *_: data[0])
    if ceiling == 50:
        with pytest.raises(usage_index_worker.UsageIndexUnavailable, match="exceeded its time limit"):
            _read_worker(child, b"request", lambda: now[0] >= 25, clock=lambda: now[0], end_by=ceiling)
        assert now[0] == 50 and sent == [signal.SIGUSR2]
    elif reports_progress:
        assert _read_worker(child, b"request", lambda: now[0] >= 25, clock=lambda: now[0]) == b"{}"
        assert now[0] == 59 and sent == [signal.SIGUSR2]
    else:
        with pytest.raises(_WorkerStalled):
            _read_worker(child, b"request", lambda: True, clock=lambda: now[0])
        assert now[0] == 30 and sent == []


def test_stalled_worker_restarts_on_its_committed_index(history_fixture, monkeypatch):
    settings, now = history_fixture
    real = usage_index_worker._worker_attempt
    inputs = []

    def attempt(command, environment, request, promote, *, end_by):
        payload = real(command, environment, request, promote, end_by=end_by)
        inputs.append((request, payload, end_by))
        if len(inputs) == 1:
            # Fault after the child committed its index but before the
            # daemon received a complete reply.
            raise usage_index_worker._WorkerStalled("reply never completed")
        return payload

    monkeypatch.setattr(usage_index_worker, "_worker_attempt", attempt)
    result = usage_index_worker.history_document(settings, "claude", 30, now=now.timestamp())
    assert len(inputs) == 2 and inputs[0] == inputs[1]
    assert result["records"] == 2 and result["days"][-1]["tokens_in"] == 200


def test_request_promotes_its_already_running_warm_scan():
    started = threading.Event()
    resume = threading.Event()
    seen = []
    done = threading.Event()

    def scan(provider, days, interactive):
        seen.append(interactive())
        started.set()
        assert resume.wait(2)
        seen.append(interactive())
        return core_usage_history.ProjectedScan(
            core_usage_history.usage_history_document([], provider=provider, range_name="30d"),
        )

    service = core_usage_history.UsageHistoryService(
        lambda *_: pytest.fail("unprioritized path"), lambda *_, **kwargs: done.set(),
        prioritized_scan=scan,
    )
    try:
        assert service.warm(("claude",)) == {"claude"}
        assert started.wait(2)
        assert service.document("claude", "30d", budget=0)["pending"]
        resume.set()
        assert done.wait(2)
        assert seen == [False, True]
    finally:
        resume.set()
        service.close()
