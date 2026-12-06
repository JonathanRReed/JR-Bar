import json
from datetime import datetime, timezone

import pytest

from jrbar.hook import HookProcessingOutcome, process_hook_payload
from jrbar.models import parse_datetime
from jrbar.providers import parse_log_line


@pytest.mark.parametrize("timestamp", ["0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00"])
@pytest.mark.parametrize("field", ["logged_at", "timestamp"])
def test_a_hook_timestamp_outside_utc_range_is_refused(tmp_path, timestamp, field):
    payload = {"hook_event_name": "Stop", "session_id": "s1", field: timestamp}
    assert parse_log_line("claude", json.dumps(payload)) is None
    # The live boundary and the legacy log parser use the same timestamp check.
    log = tmp_path / "hook.jsonl"
    if field == "logged_at":
        assert process_hook_payload("claude", log, json.dumps(payload)) is HookProcessingOutcome.IGNORED
        assert not log.exists()


def test_out_of_range_datetime_uses_the_shared_parser_fallback():
    fallback = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert parse_datetime("0001-01-01T00:00:00+05:00", fallback) == fallback
