from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from jrbar import battery, core_server, hook_ingress, hook_pending, lid_sleep, percent_history_store
from jrbar import usage_graph_worker as ugw
from jrbar.provider_usage_runtime import ProviderUsageService
from jrbar.token_history_index import TokenHistoryIndex


def test_desktop_mac_no_battery_skips_ioreg_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    from jrbar import native_battery

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(native_battery, "smart_battery_properties", lambda: {})
    called = False

    def fail_run(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("ioreg must not be spawned when IOKit confirms no battery")

    monkeypatch.setattr(subprocess, "run", fail_run)
    snap = battery.read_battery_snapshot()
    assert not called
    assert snap.battery_present is False


def test_lid_watchdog_script_retries_when_pmset_fails(tmp_path: Path) -> None:
    renewal = tmp_path / "lid-hold-renewal"
    pidfile = tmp_path / "lid-hold-watchdog.pid"
    script = lid_sleep.watchdog_script(renewal, pidfile)
    assert "if /usr/bin/sudo -n /usr/bin/pmset -a disablesleep 0 2>/dev/null; then" in script


def test_core_server_partial_start_rolls_back_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sock_path = tmp_path / "core.sock"
    server = core_server.CoreServer(
        dispatch=lambda _name, _args: {},
        initial_documents=lambda: (),
        socket_path=sock_path,
    )
    original_start = threading.Thread.start
    calls = 0

    def fail_second_thread(self: threading.Thread) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("can't start new thread")
        original_start(self)

    monkeypatch.setattr(threading.Thread, "start", fail_second_thread)
    with pytest.raises(RuntimeError, match="can't start new thread"):
        server.start()
    assert not sock_path.exists()
    assert not server.running


def test_provider_usage_runtime_clears_refreshing_on_uncaught_worker_error(tmp_path: Path) -> None:
    from jrbar.provider_usage_settings import default_provider_usage_settings

    runtime = ProviderUsageService(
        settings_loader=default_provider_usage_settings,
        credentials=object(),
        home=tmp_path,
        collectors={},
    )
    calls = 0

    def flaky_run_refresh(**_kwargs):
        nonlocal calls
        calls += 1
        raise RecursionError("synthetic nested json")

    runtime._run_refresh = flaky_run_refresh  # type: ignore[method-assign]
    runtime.request(callback=lambda _state: None, force=True)
    for worker in list(runtime._workers):
        worker.join(timeout=2.0)
    assert not runtime.snapshot().refreshing
    runtime.close()


def test_opencode_scan_closes_connection_and_reports_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "opencode.db"
    db.write_bytes(b"not a sqlite database")
    failures = 0

    def report() -> None:
        nonlocal failures
        failures += 1

    rows = ugw._scan_opencode_records(db, 0.0, failure_reporter=report)
    assert rows == []
    assert failures == 1


def test_opencode_corpus_fingerprint_includes_wal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "opencode.db"
    wal = tmp_path / "opencode.db-wal"
    db.write_bytes(b"db")
    monkeypatch.setattr(ugw, "opencode_data_root", lambda: tmp_path)
    snap = ugw._UsageGraphSettingsSnapshot(
        usage_graph_days=7,
        usage_display_mode="tokens",
        usage_graph_providers=("opencode",),
    )
    fp1 = ugw._corpus_fingerprint(snap, t3_policy=None)
    wal.write_bytes(b"wal-bytes")
    fp2 = ugw._corpus_fingerprint(snap, t3_policy=None)
    assert fp1["opencode"] != fp2["opencode"]


def test_transient_pending_spool_read_error_marks_file_retryable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pending = tmp_path / "codex.pending.jsonl"
    pending.write_text('{"provider":"codex","payload":"{}"}\n', encoding="utf-8")
    drainer = hook_pending._PendingDrain(
        submit=lambda _req: None,
        state_dir=tmp_path,
        log_path_for=lambda p: str(tmp_path / f"{p}.jsonl"),
        log=lambda _msg: None,
    )
    monkeypatch.setattr(hook_pending, "_settle", lambda _path: True)

    def boom(_path: Path, _limit: int):
        raise OSError("transient read error")

    monkeypatch.setattr(hook_pending, "_read_newest", boom)
    opened = drainer._open(pending)
    assert opened is None
    orphans = hook_pending.orphaned_drain_files(tmp_path)
    assert len(orphans) == 1
    assert orphans[0].name.startswith("codex.pending.jsonl")


def test_hook_ingress_shutdown_timeout_spools_unstarted_hooks(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()

    def slow_handler(req: hook_ingress.HookIngressRequest) -> None:
        if req.provider == "claude":
            started.set()
            release.wait(timeout=2.0)

    service = hook_ingress.HookIngressService(
        process=slow_handler,
        socket_path=tmp_path / "hook-ingress.sock",
    )
    req1 = hook_ingress.HookIngressRequest(
        provider="claude",
        log_path=str(tmp_path / "claude.jsonl"),
        payload_text='{"hook_event_name":"PreToolUse"}',
    )
    req2 = hook_ingress.HookIngressRequest(
        provider="codex",
        log_path=str(tmp_path / "codex.jsonl"),
        payload_text='{"hook_event_name":"Stop"}',
    )
    assert service.submit(req1) is not None
    assert started.wait(timeout=2.0)
    assert service.submit(req2) is not None
    try:
        drained = service.close(timeout_seconds=0.0)
        assert not drained
    finally:
        release.set()
    orphans = hook_pending.orphaned_drain_files(tmp_path)
    assert len(orphans) == 1
    assert "Stop" in orphans[0].read_text(encoding="utf-8")


def test_stalled_token_history_child_times_out_and_reaps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    index = TokenHistoryIndex(tmp_path / "token-history.sqlite3")

    class FakeStdout:
        def fileno(self) -> int:
            return -1

        def close(self) -> None:
            pass

    class FakeChild:
        def __init__(self) -> None:
            self.stdout = FakeStdout()
            self.stopped = False

        def poll(self):
            return None

    fake = FakeChild()
    index.child = fake
    index.child_deadline = 100.0
    stopped = []
    monkeypatch.setattr(index, "_stop_child", lambda: (stopped.append(True), setattr(index, "child", None)))
    monkeypatch.setattr("jrbar.token_history_index.time.monotonic", lambda: 101.0)
    monkeypatch.setattr("jrbar.token_history_index.os.read", lambda _fd, _n: (_ for _ in ()).throw(BlockingIOError()))

    assert index._poll_child() is False
    assert stopped == [True]
    assert index.error == "timeout"


def test_percent_history_store_uses_incremental_auto_vacuum(tmp_path: Path) -> None:
    db_path = tmp_path / "usage-percent-history.sqlite3"
    percent_history_store.write_rows(
        db_path,
        [("codex", "default", "weekly", 80.0, 1000.0)],
        cutoffs=None,
        cap=100,
    )
    with sqlite3.connect(db_path) as db:
        assert db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2


def test_package_macos_artifact_preserves_existing_pkg_on_failure(tmp_path: Path) -> None:
    import scripts.package_macos_artifact as pma

    app = tmp_path / "JR-Bar.app"
    app.mkdir()
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    existing = tmp_path / "JR-Bar-0.13.0.pkg"
    existing.write_bytes(b"valid-previous-pkg")
    fake_tool = tmp_path / "fake-tool"
    fake_tool.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    fake_tool.chmod(0o755)
    req = pma.PackageRequest(
        app_path=app,
        scripts_dir=scripts_dir,
        component_pkg=tmp_path / "comp.pkg",
        output_pkg=existing,
        identifier="com.jonathanreed.jrbar",
        version="0.13.0",
        installer_sign_identity=None,
        toolchain=pma.PackageToolchain(pkgbuild=fake_tool, productbuild=fake_tool, pkgutil=fake_tool),
    )
    with pytest.raises(pma.PackageAssemblyError):
        pma.assemble_package(req)
    assert existing.read_bytes() == b"valid-previous-pkg"
