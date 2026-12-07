import json
from datetime import datetime, timezone

import pytest

from jrbar.hook import HookProcessingOutcome, process_hook_payload
from jrbar.models import parse_datetime
from jrbar.providers import parse_log_line


@pytest.mark.parametrize("timestamp", ["0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00"])
@pytest.mark.parametrize("field", ["logged_at", "timestamp"])
def test_a_hook_timestamp_outside_utc_range_uses_the_receipt_stamp(tmp_path, monkeypatch, timestamp, field):
    payload = {"hook_event_name": "Stop", "session_id": "s1", field: timestamp}
    assert parse_log_line("claude", json.dumps(payload)) is None
    monkeypatch.setattr("jrbar.hook.hook_logged_at", lambda: "2026-12-06T12:00:00Z")
    log = tmp_path / "hook.jsonl"
    assert process_hook_payload("claude", log, json.dumps(payload)) is HookProcessingOutcome.WRITTEN
    assert json.loads(log.read_text())["occurred_at_epoch"] == datetime(2026, 12, 6, 12, tzinfo=timezone.utc).timestamp()


def test_legacy_hook_with_invalid_log_time_keeps_its_valid_event_epoch():
    stamp = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
    payload = {
        "hook_event_name": "Stop", "session_id": "s1", "logged_at": "bad",
        "occurred_at_epoch": stamp.timestamp(),
    }
    assert parse_log_line("claude", json.dumps(payload)).logged_at == stamp


def test_legacy_hook_falls_back_to_timestamp_when_logged_at_is_invalid():
    stamp = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
    payload = {
        "hook_event_name": "Stop", "session_id": "s1", "logged_at": "bad",
        "timestamp": stamp.isoformat(),
    }
    assert parse_log_line("claude", json.dumps(payload)).logged_at == stamp


def test_out_of_range_datetime_uses_the_shared_parser_fallback():
    fallback = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert parse_datetime("0001-01-01T00:00:00+05:00", fallback) == fallback
