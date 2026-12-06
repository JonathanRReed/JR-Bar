import json
import random

import pytest

from jrbar.hook_ingress_protocol import (
    _LENGTHS,
    _MAGIC,
    HOOK_INGRESS_PROTOCOL_VERSION,
    _decode_hook_ingress_request,
    encode_hook_ingress_request,
)

VALUES = (None, True, 0, 1, -1, 2, 2**31, 2**63, 10**400, -10**400, 1.5, 1e308, "x", "", [], {})


def make_frame(randomizer, case):
    document = {
        "version": HOOK_INGRESS_PROTOCOL_VERSION,
        "provider": randomizer.choice(("claude", "codex", "grok")),
        "log_path": "/logs/example.jsonl",
    }
    for field in ("ppid", "ppid_start", "decide_ms", "kind"):
        if randomizer.random() < 0.55:
            document[field] = randomizer.choice(VALUES)
    if case % 5 == 0:
        document[randomizer.choice(("version", "provider", "log_path", "extra"))] = randomizer.choice(VALUES)
    header = json.dumps(document).encode()
    if case % 19 == 0:
        header = b"[" * 1500 + b"]" * 1500
    body = randomizer.choice((b"{}", b'{"hook_event_name":"Stop"}', b"\xff", b"a" * 3000))
    header_size = randomizer.choice((0, len(header) + 1, 2**32 - 1)) if case % 7 == 0 else len(header)
    framed = _MAGIC + _LENGTHS.pack(header_size, len(body)) + header + body
    return framed[:randomizer.randrange(len(framed))] if case % 11 == 0 else framed


@pytest.mark.parametrize("seed", (1, 23, 97))
def test_ingress_frame_decoder_accepts_or_refuses_every_frame(seed):
    randomizer = random.Random(seed)
    for case in range(96):
        framed = make_frame(randomizer, case)
        try:
            request, reason, _provider = _decode_hook_ingress_request(framed)
            if request is None:
                assert reason
            else:
                assert reason is None
                assert _decode_hook_ingress_request(encode_hook_ingress_request(request))[0] == request
        except Exception as error:
            pytest.fail(f"seed {seed}, case {case}: {error}\nframe: {framed[:300]!r}")
