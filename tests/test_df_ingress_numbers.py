import json

import pytest

from jrbar.hook_ingress_protocol import (
    _LENGTHS,
    _MAGIC,
    HOOK_INGRESS_PROTOCOL_VERSION,
    HookIngressRequest,
    _decode_hook_ingress_request,
)
from jrbar.hook_pending import request_from_pending_line

HUGE = 10**400


@pytest.mark.parametrize("field", ["ppid_start", "ppid", "decide_ms", "version"])
def test_huge_ingress_numbers_are_refused(field):
    header = {
        "version": HOOK_INGRESS_PROTOCOL_VERSION,
        "provider": "claude",
        "log_path": "/logs/test.jsonl",
        "ppid": 10,
        field: HUGE,
    }
    encoded = json.dumps(header).encode()
    body = b"{}"
    frame = _MAGIC + _LENGTHS.pack(len(encoded), len(body)) + encoded + body
    request, reason, provider = _decode_hook_ingress_request(frame)
    assert request is None
    assert provider == "claude"
    assert reason == {"ppid": "bad_request", "decide_ms": "bad_request", "version": "wrong_version"}.get(
        field, "bad_fields"
    )


@pytest.mark.parametrize("field", ["ppid_start", "queued_at_epoch"])
def test_request_constructor_refuses_an_unrepresentable_epoch(field):
    with pytest.raises(ValueError, match="invalid hook ingress request"):
        HookIngressRequest("claude", "/logs/test.jsonl", "{}", **{field: HUGE})


def test_spool_reader_keeps_a_stop_without_an_unrepresentable_ppid_start():
    payload = '{"hook_event_name":"Stop","session_id":"s1"}'
    request = request_from_pending_line(json.dumps({
        "provider": "claude", "payload": payload, "ppid": 10, "ppid_start": HUGE
    }))
    assert request.payload_text == payload
    assert request.ppid is request.ppid_start is None
