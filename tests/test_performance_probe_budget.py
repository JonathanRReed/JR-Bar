import pytest

from scripts.verify_performance_budget import validate_app_feed, validate_daemon_probe


def daemon_receipt():
    return {
        "workload_valid": True, "duration_seconds": 60, "cpu_percent": 1.2,
        "rss_max_mb": 80, "loop_over_250ms": 0,
        "wakeups_per_minute": {"interrupt_wakeups": 1500},
        "startup_disk_bytes_written": 12_288,
        "startup_fixture": "empty-synthetic-home",
        "disk_bytes_written_per_minute": 500_000,
        "workload": "idle", "messages_per_minute": {"state_delta": 2},
    }


def test_daemon_probe_headroom_is_separate_from_release_budgets():
    receipt = daemon_receipt()
    assert validate_daemon_probe(receipt) == ()
    receipt.update(cpu_percent=6, rss_max_mb=201, loop_over_250ms=1)
    assert len(validate_daemon_probe(receipt)) == 3


@pytest.mark.parametrize("field,value", [
    ("workload_valid", False), ("tracing", True), ("profiling", True),
    ("duration_seconds", 30), ("wakeups_per_minute", {"interrupt_wakeups": 10001}),
    ("startup_disk_bytes_written", 256 * 1024 + 1),
    ("startup_fixture", "existing-home"),
    ("disk_bytes_written_per_minute", 2 * 1024 * 1024 + 1),
    ("messages_per_minute", {"state_delta": 9}),
])
def test_daemon_rejects_invalid_or_busy_idle_receipts(field, value):
    assert validate_daemon_probe({**daemon_receipt(), field: value})


def test_app_idle_checks_the_same_publication_budget():
    receipt = {**daemon_receipt(), "workload": "app-idle"}
    assert validate_daemon_probe(receipt) == ()
    assert validate_daemon_probe({**receipt, "messages_per_minute": {"state_delta": 9}})


def test_hook_burst_disk_budget_scales_with_the_session_count():
    receipt = {**daemon_receipt(), "workload": "hook-bursts", "sessions": 3}
    assert not validate_daemon_probe({**receipt, "disk_bytes_written_per_minute": 6 * 1024 * 1024})
    assert validate_daemon_probe({**receipt, "disk_bytes_written_per_minute": 6 * 1024 * 1024 + 1})


def test_fresh_socket_probe_counts_have_disk_headroom():
    receipt = {
        **daemon_receipt(), "workload": "hook-bursts", "sessions": 3,
        "startup_disk_bytes_written": 12_288, "disk_bytes_written_per_minute": 5_107_712,
    }
    assert validate_daemon_probe(receipt) == ()


def test_real_shaped_budget_checks_fixed_work_independently_of_host_load():
    receipt = {
        **daemon_receipt(), "workload": "real-shaped-counted", "cpu_percent": 80,
        "loop_over_250ms": 50, "wakeups_per_minute": {"interrupt_wakeups": 130_000},
        "work": {"transcript_updates": 12, "transcript_opens": 12, "transcript_bytes_read": 581_652,
                 "record_digest": "d75c66e6bc0a3d33f0521a5f71b265f341b48b0e92014e9df1a0775071e1b077",
                 "state_builds": 6, "full_encodes": 6, "refreshes": 6, "process_table_reads": 1},
    }
    assert validate_daemon_probe(receipt) == ()
    work = receipt["work"]
    for field in ("state_builds", "full_encodes", "refreshes", "process_table_reads", "transcript_opens"):
        assert validate_daemon_probe({**receipt, "work": {**work, field: work[field] + 1}})
    assert validate_daemon_probe({**receipt, "work": {**work, "transcript_bytes_read": 10 * 1024 * 1024 + 1}})
    assert validate_daemon_probe({**receipt, "work": {**work, "transcript_opens": 432,
                                                       "transcript_bytes_read": 288_659_940}})
    assert validate_daemon_probe({**receipt, "work": {**work, "transcript_updates": 0}})
    for field in ("state_builds", "full_encodes", "refreshes", "process_table_reads"):
        assert validate_daemon_probe({**receipt, "work": {**work, field: 0}})
    assert validate_daemon_probe({**receipt, "work": {**work, "record_digest": "0" * 64}})


def test_daemon_probe_waits_for_applied_transcripts_at_each_boundary():
    from scripts.daemon_probe_workload import ReplayProgress

    replay = ReplayProgress()
    assert not replay.wait_through(10, timeout=0)
    replay.observe(10)
    assert replay.wait_through(10, timeout=0)
    initial_advances = replay.advances
    replay.observe(10)
    replay.observe(9)
    assert replay.advances == initial_advances
    assert not replay.wait_through(12, timeout=0)
    replay.observe(12)
    assert replay.wait_through(12, timeout=0)
    assert replay.advances == initial_advances + 1


@pytest.mark.parametrize("value", [True, float("nan"), -1, "1"])
def test_daemon_rejects_invalid_numbers(value):
    with pytest.raises(ValueError):
        validate_daemon_probe({**daemon_receipt(), "cpu_percent": value})


def test_app_feed_checks_work_done_cpu_and_retained_allocations():
    receipt = {"messages": 10000, "cpu_seconds": 2, "blocks_delta": -10, "bytes_delta": 1000}
    assert validate_app_feed(receipt) == ()
    assert validate_app_feed({**receipt, "messages": 0})
    assert validate_app_feed({**receipt, "cpu_seconds": 31})
    assert validate_app_feed({**receipt, "blocks_delta": 1001})
    assert validate_app_feed({**receipt, "bytes_delta": 2000001})
    with pytest.raises(ValueError):
        validate_app_feed({**receipt, "cpu_seconds": float("nan")})


def test_single_socket_byte_budget_rejects_main_and_the_per_hook_rename():
    receipt = {**daemon_receipt(), "disk_fixture": "single-hook-socket",
               "hooks": 300, "file_write_bytes": 162_383, "checkpoint_replacements": 3,
               "file_write_calls": 303, "fsyncs": 300}
    assert validate_daemon_probe(receipt) == ()
    assert validate_daemon_probe({**receipt, "file_write_bytes": 970_229})
    assert validate_daemon_probe({**receipt, "file_write_bytes": 981_006, "checkpoint_replacements": 300})
    assert validate_daemon_probe({**receipt, "checkpoint_replacements": 5})


@pytest.mark.parametrize(("field", "operation"), [("file_write_calls", "write"), ("fsyncs", "fsync")])
def test_single_socket_call_budget_rejects_an_extra_call_per_hook(field, operation):
    receipt = {
        **daemon_receipt(), "disk_fixture": "single-hook-socket", "hooks": 300,
        "file_write_bytes": 194_283, "checkpoint_replacements": 4, "file_write_calls": 304, "fsyncs": 300,
    }
    assert validate_daemon_probe(receipt) == ()
    receipt[field] += receipt["hooks"]
    assert validate_daemon_probe(receipt) == (f"single-hook traffic exceeds 315 {operation} calls",)


def test_dirty_startup_byte_budget_covers_a_real_backlog():
    receipt = {**daemon_receipt(), "disk_fixture": "dirty-history-startup",
               "recovered_rows": 120_000, "kernel_bytes": 12 * 1024 * 1024}
    assert validate_daemon_probe(receipt) == ()
    assert validate_daemon_probe({**receipt, "kernel_bytes": 1_212_182_528})
    assert validate_daemon_probe({**receipt, "recovered_rows": 0})
