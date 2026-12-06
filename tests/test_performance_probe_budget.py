import pytest

from scripts.verify_performance_budget import validate_app_feed, validate_daemon_probe


def daemon_receipt():
    return {
        "workload_valid": True, "duration_seconds": 60, "cpu_percent": 1.2,
        "rss_max_mb": 80, "loop_over_250ms": 0,
        "wakeups_per_minute": {"interrupt_wakeups": 1500},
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
    ("messages_per_minute", {"state_delta": 9}),
])
def test_daemon_rejects_invalid_or_busy_idle_receipts(field, value):
    assert validate_daemon_probe({**daemon_receipt(), field: value})


def test_app_idle_checks_the_same_publication_budget():
    receipt = {**daemon_receipt(), "workload": "app-idle"}
    assert validate_daemon_probe(receipt) == ()
    assert validate_daemon_probe({**receipt, "messages_per_minute": {"state_delta": 9}})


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
