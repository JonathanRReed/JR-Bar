"""A payload past the shim's 1 MiB cap is not dropped silently.

A PostToolUse that carries base64 screenshots, or a PermissionRequest for a very
large Write, used to vanish: the daemon never saw the tool finish or the ask.
The shim now hands the daemon a small record for it instead -- the event, the
session, the tool and ``"payload_truncated": true`` -- found by a single pass
over stdin in fixed-size chunks.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from jrbar import hook_client
from jrbar.hook import _normalized_hook_record, format_hook_payload
from jrbar.hook_doctor import rejected_hook_frames
from jrbar.hook_ingress import AppOwnedHookIngressProcessor, HookIngressService
from jrbar.hook_ingress_protocol import HookIngressRequest
from jrbar.hook_pending import drain_pending_hooks
from jrbar.provider_adapters import normalized_provider_record_from_payload
from jrbar.providers import HOOK_PROVIDERS
from tests.test_hook_shim import _FakeIngress

ROOT = Path(__file__).resolve().parents[1]
MIB = 1024 * 1024
# Bounds a hang, never a slow machine.
HANG_BOUND_SECONDS = 15.0
TRANSCRIPT = "/Users/me/.claude/projects/demo/session-1.jsonl"


@pytest.fixture
def sock_dir(short_tmp_path):
    """AF_UNIX paths are capped at 104 bytes; pytest's tmp_path is too long."""
    path = short_tmp_path
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _compact(document: object) -> str:
    return json.dumps(document, separators=(",", ":"))


def _fingerprint(tool_input: object) -> str:
    """What the shim computes for a call whose input it could not keep: the
    64-bit FNV-1a of the first 64 KiB of the input's JSON text, in 16 hex digits."""
    value = 0xCBF29CE484222325
    for byte in _compact(tool_input).encode()[: 64 * 1024]:
        value = ((value ^ byte) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{value:016x}"


def _post_tool_use(**overrides: object) -> dict[str, object]:
    """Claude Code's PostToolUse for a screenshot tool: small input, giant response."""
    document: dict[str, object] = {
        "session_id": "session-1",
        "transcript_path": TRANSCRIPT,
        "cwd": "/Users/me/demo",
        "permission_mode": "default",
        "hook_event_name": "PostToolUse",
        "tool_name": "mcp__shots__capture",
        "tool_input": {"url": "https://example.test/", "full_page": True},
        "tool_response": {"image": "A" * (MIB + 4096)},
        "tool_use_id": "toolu_01",
    }
    document.update(overrides)
    return document


def _run(shim: Path, state_dir: Path, provider: str, payload: str | bytes, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(shim), "--provider", provider, *extra],
        input=payload if isinstance(payload, bytes) else payload.encode("utf-8"),
        capture_output=True,
        env=dict(os.environ, JRBAR_STATE_DIR=str(state_dir)),
        timeout=HANG_BOUND_SECONDS,
    )


def _delivered(shim: Path, state_dir: Path, provider: str, payload: str | bytes, *extra: str):
    """Run the shim against a fake ingress; the decoded request it received."""
    ingress = _FakeIngress(state_dir)
    try:
        result = _run(shim, state_dir, provider, payload, *extra)
        arrived = ingress.wait_for_request()
    finally:
        ingress.close()
    assert result.returncode == 0
    assert result.stdout == b""
    assert arrived, "nothing reached the ingress"
    request = ingress.requests[0]
    assert request is not None
    return request


def test_an_oversize_post_tool_use_reaches_the_daemon_as_a_metadata_record(shim: Path, sock_dir: Path) -> None:
    payload = _compact({"tool_use_id": "toolu_01", **_post_tool_use()})
    assert len(payload) > MIB
    request = _delivered(shim, sock_dir, "claude", payload)
    assert request.provider == "claude"
    assert request.decide_ms is None
    assert len(request.payload_text) < 4096, "the content was forwarded"
    assert json.loads(request.payload_text) == {
        "hook_event_name": "PostToolUse",
        "session_id": "session-1",
        "tool_name": "mcp__shots__capture",
        "tool_use_id": "toolu_01",
        "transcript_path": TRANSCRIPT,
        # The call's own input, small: it is what names the request this
        # PostToolUse resolves. The giant tool_response is gone.
        "tool_input": {"url": "https://example.test/", "full_page": True},
        "payload_truncated": True,
    }
    assert not (sock_dir / "claude.pending.jsonl").exists()


def test_an_oversize_payload_is_spooled_as_the_metadata_record_when_the_daemon_is_down(
    shim: Path, sock_dir: Path
) -> None:
    before_ms = int(time.time() * 1000)
    assert _run(shim, sock_dir, "claude", _compact(_post_tool_use())).returncode == 0
    after_ms = int(time.time() * 1000)
    rows = [json.loads(line) for line in (sock_dir / "claude.pending.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    assert before_ms <= rows[0]["queued_at_ms"] <= after_ms
    record = json.loads(rows[0]["payload"])
    assert record["hook_event_name"] == "PostToolUse" and record["payload_truncated"] is True
    assert len(rows[0]["payload"]) < 4096


def test_a_large_write_permission_request_is_delivered_without_its_input_and_never_held(
    shim: Path, sock_dir: Path
) -> None:
    """The ask must still reach the daemon, but a request whose input cannot be
    shown is not parked for a verdict: the shim waits for none and prints
    nothing, so the agent's own prompt appears at once."""
    payload = _compact(
        {
            "session_id": "session-2",
            "transcript_path": TRANSCRIPT,
            "hook_event_name": "PermissionRequest",
            "tool_name": "Write",
            "tool_input": {"file_path": "/Users/me/demo/big.txt", "content": "x" * (MIB + 10)},
            "permission_suggestions": [],
        }
    )
    started = time.monotonic()
    request = _delivered(shim, sock_dir, "claude", payload, "--decide")
    assert time.monotonic() - started < 5.0
    assert request.decide_ms is None, "an oversize ask asked the daemon to hold it"
    record = json.loads(request.payload_text)
    assert record == {
        "hook_event_name": "PermissionRequest",
        "session_id": "session-2",
        "tool_name": "Write",
        "transcript_path": TRANSCRIPT,
        # What tells this call from another huge one in the same session.
        "payload_fingerprint": _fingerprint({"file_path": "/Users/me/demo/big.txt", "content": "x" * (MIB + 10)}),
        "payload_truncated": True,
    }


def test_keys_after_the_giant_value_inside_the_head_are_found(shim: Path, sock_dir: Path) -> None:
    payload = _compact(
        {
            "tool_response": {
                "decoy": {
                    "hook_event_name": "Stop",
                    "session_id": "evil",
                    "text": 'quote " brace } bracket ] \\ "session_id":"evil"',
                    "nested": [{"session_id": "evil"}, [[{"tool_name": "Evil"}]]],
                },
                "filler": "A" * (MIB - 8192),
            },
            "hook_event_name": "PostToolUse",
            "tool_name": "Read",
            "session_id": "real",
            "turn_id": "turn-9",
            "agent_id": "agent-3",
            "after": "B" * (MIB // 2),
        }
    )
    assert payload.index('"session_id":"real"') < MIB < len(payload)
    request = _delivered(shim, sock_dir, "codex", payload)
    assert json.loads(request.payload_text) == {
        "hook_event_name": "PostToolUse",
        "session_id": "real",
        "tool_name": "Read",
        "turn_id": "turn-9",
        "agent_id": "agent-3",
        "payload_truncated": True,
    }


def test_a_tool_input_too_large_to_name_the_call_is_left_out(shim: Path, sock_dir: Path) -> None:
    payload = _compact(
        _post_tool_use(tool_input={"command": "echo " + "z" * (80 * 1024)})
    )
    request = _delivered(shim, sock_dir, "claude", payload)
    record = json.loads(request.payload_text)
    assert "tool_input" not in record
    assert record["hook_event_name"] == "PostToolUse" and record["payload_truncated"] is True
    assert record["payload_fingerprint"] == _fingerprint({"command": "echo " + "z" * (80 * 1024)})
    assert len(request.payload_text) < 4096


def _write_ask_or_done(event: str, session: str, content: str, **extra: object) -> str:
    document: dict[str, object] = {
        "session_id": session,
        "hook_event_name": event,
        "tool_name": "Write",
        "tool_input": {"file_path": "/Users/me/demo/big.txt", "content": content},
    }
    document.update(extra)
    return _compact(document)


def test_two_different_huge_calls_in_one_session_carry_different_fingerprints(shim: Path, sock_dir: Path) -> None:
    """Without the input, two huge Writes in one session would be one request."""
    first = _delivered(shim, sock_dir, "claude", _write_ask_or_done("PermissionRequest", "s", "a" * (MIB + 10)))
    (sock_dir / "hook-ingress.sock").unlink()
    second = _delivered(shim, sock_dir, "claude", _write_ask_or_done("PermissionRequest", "s", "b" * (MIB + 10)))
    one = json.loads(first.payload_text)["payload_fingerprint"]
    other = json.loads(second.payload_text)["payload_fingerprint"]
    assert one != other
    for fingerprint in (one, other):
        assert len(fingerprint) == 16 and all(c in "0123456789abcdef" for c in fingerprint)


def test_an_ask_and_its_post_tool_use_carry_the_same_fingerprint_whatever_follows_the_input(
    shim: Path, sock_dir: Path
) -> None:
    """The same call, whose ask and result both went past the cap, names the
    same request: the fingerprint is of the input alone, however far the event
    around it ran and wherever the head ended."""
    content = "c" * (MIB + 10)
    ask = _delivered(shim, sock_dir, "claude", _write_ask_or_done("PermissionRequest", "s", content))
    (sock_dir / "hook-ingress.sock").unlink()
    done = _delivered(
        shim,
        sock_dir,
        "claude",
        _write_ask_or_done("PostToolUse", "s", content, tool_response={"type": "create", "filePath": "x"}),
    )
    assert json.loads(ask.payload_text)["payload_fingerprint"] == json.loads(done.payload_text)["payload_fingerprint"]


def test_an_input_that_was_kept_needs_no_fingerprint_and_a_missing_one_gets_none(shim: Path, sock_dir: Path) -> None:
    kept = _delivered(shim, sock_dir, "claude", _compact(_post_tool_use()))
    assert "payload_fingerprint" not in json.loads(kept.payload_text)
    (sock_dir / "hook-ingress.sock").unlink()
    no_input = _compact(_post_tool_use(tool_input=None))
    no_input = no_input.replace('"tool_input":null,', "")
    assert "tool_input" not in no_input
    record = json.loads(_delivered(shim, sock_dir, "claude", no_input).payload_text)
    assert "tool_input" not in record and "payload_fingerprint" not in record


def test_values_that_could_not_be_copied_safely_are_left_out(shim: Path, sock_dir: Path) -> None:
    """A value that is not plain printable ASCII (an escape, a control byte,
    UTF-8) or is too long is not copied: the record keeps what it can."""
    payload = _compact(_post_tool_use(tool_name="café", turn_id="t\\u0041", agent_id="a" * 300))
    request = _delivered(shim, sock_dir, "claude", payload)
    record = json.loads(request.payload_text)
    assert record["session_id"] == "session-1" and record["hook_event_name"] == "PostToolUse"
    assert "tool_name" not in record and "turn_id" not in record and "agent_id" not in record


def test_a_value_that_is_not_ascii_is_left_out_as_raw_utf8_and_as_no_utf8_at_all(
    shim: Path, sock_dir: Path
) -> None:
    """The record is copied byte for byte, so a value is kept only when every
    byte is printable ASCII: raw UTF-8 (a JSON writer that does not escape it)
    and bytes that are not UTF-8 would otherwise reach the daemon, which
    refuses a frame it cannot decode."""
    raw_utf8 = json.dumps(_post_tool_use(tool_name="caf\u00e9"), separators=(",", ":"), ensure_ascii=False)
    record = json.loads(_delivered(shim, sock_dir, "claude", raw_utf8.encode("utf-8")).payload_text)
    assert "tool_name" not in record
    assert record["session_id"] == "session-1" and record["payload_truncated"] is True
    (sock_dir / "hook-ingress.sock").unlink()

    not_utf8 = _compact(_post_tool_use()).encode("utf-8").replace(b"mcp__shots__capture", b"mcp__\xff\xfe__capture")
    record = json.loads(_delivered(shim, sock_dir, "claude", not_utf8).payload_text)
    assert "tool_name" not in record and record["hook_event_name"] == "PostToolUse"
    (sock_dir / "hook-ingress.sock").unlink()

    raw_session = json.dumps(_post_tool_use(session_id="s\u00e9"), separators=(",", ":"), ensure_ascii=False)
    bad_session = _compact(_post_tool_use()).encode("utf-8").replace(b"session-1", b"sess\xffion")
    for payload in (raw_session.encode("utf-8"), bad_session):
        request = _delivered(shim, sock_dir, "claude", payload)
        assert json.loads(request.payload_text) == {"payload_unreadable": "oversize_identity_unreadable"}
        (sock_dir / "hook-ingress.sock").unlink()


def _payload_of_exactly(size: int) -> bytes:
    """A PostToolUse that is exactly ``size`` bytes, the padding in its response."""
    empty = _compact(_post_tool_use(tool_response={"image": ""})).encode("ascii")
    padded = _compact(_post_tool_use(tool_response={"image": "A" * (size - len(empty))})).encode("ascii")
    assert len(padded) == size
    return padded


@pytest.mark.parametrize("client", ["shim", "python"])
@pytest.mark.parametrize("case", ["at_cap", "past_cap", "incomplete"])
def test_hook_exits_with_an_oversize_pipe_still_open(shim, sock_dir, client, case) -> None:
    payload = _payload_of_exactly(MIB if case == "at_cap" else MIB + 1)
    if case == "incomplete":
        payload = payload[:-1]
    if client == "shim":
        command = [str(shim), "--provider", "claude"]
    else:
        command = [sys.executable, "-c", (
            "import json; from jrbar.hook_client import _read_bounded_payload;"
            " print(json.dumps(_read_bounded_payload('claude')))"
        )]
    with tempfile.TemporaryFile(dir=sock_dir) as stdout, subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=stdout, stderr=subprocess.PIPE,
        env=dict(os.environ, JRBAR_STATE_DIR=str(sock_dir), PYTHONPATH=str(ROOT / "src")),
    ) as process:
        try:
            process.stdin.write(payload)
            process.stdin.flush()
            # The producer stays open until after the hook exits.
            process.wait(timeout=5)
            assert process.returncode == 0, process.stderr.read()
            if client == "python":
                stdout.seek(0)
                received, shortened = json.load(stdout)
                assert shortened == (case != "at_cap")
            else:
                row = json.loads((sock_dir / "claude.pending.jsonl").read_text())
                received = row["payload"]
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
    if case == "at_cap":
        assert received.encode() == payload
    elif case == "past_cap":
        record = json.loads(received)
        assert record["payload_truncated"] is True
        assert record["hook_event_name"] == "PostToolUse" and record["session_id"] == "session-1"
    else:
        assert json.loads(received) == {"payload_unreadable": "oversize_scan_timeout"}
        processor = AppOwnedHookIngressProcessor(lambda _: None, confine_to=sock_dir)
        if client == "shim":
            assert drain_pending_hooks(processor, state_dir=sock_dir) == 1
        else:
            processor(HookIngressRequest("claude", str(sock_dir / "claude.jsonl"), received))
        report = rejected_hook_frames(sock_dir)
        assert report["today"] == 1 and report["newest_detail"] == "oversize_scan_timeout"
        assert not (sock_dir / "claude.jsonl").exists()


def test_a_payload_of_exactly_the_cap_is_kept_whole_and_one_byte_more_becomes_the_record(
    shim: Path, sock_dir: Path
) -> None:
    """The cap is a size the payload may reach, not one it must stay under:
    1 MiB goes through whole, 1 MiB + 1 is cut down."""
    spool = sock_dir / "claude.pending.jsonl"
    whole = _payload_of_exactly(MIB)
    assert _run(shim, sock_dir, "claude", whole).returncode == 0
    rows = [json.loads(line) for line in spool.read_text().splitlines()]
    assert [row["payload"] for row in rows] == [whole.decode("ascii")]
    spool.unlink()

    over = _payload_of_exactly(MIB + 1)
    assert _run(shim, sock_dir, "claude", over).returncode == 0
    rows = [json.loads(line) for line in spool.read_text().splitlines()]
    assert len(rows) == 1
    record = json.loads(rows[0]["payload"])
    assert record["payload_truncated"] is True and len(rows[0]["payload"]) < 4096


@pytest.mark.parametrize("escape_unicode", [False, True])
def test_an_oversize_payload_can_keep_identity_after_the_large_field(
    shim: Path, sock_dir: Path, escape_unicode: bool
) -> None:
    after_the_head = json.dumps({
        "tool_response": {"image": "A" * (MIB + 10), "session_id": "decoy"},
        "hook_event_name": "PostToolUse", "session_id": "s",
        "transcript_path": "/fixture/プロジェクト/café-🚀.jsonl",
    }, ensure_ascii=escape_unicode)
    record = json.loads(_delivered(shim, sock_dir, "claude", after_the_head).payload_text)
    assert record == {
        "hook_event_name": "PostToolUse", "session_id": "s",
        "transcript_path": "/fixture/プロジェクト/café-🚀.jsonl", "payload_truncated": True,
    }


def test_an_oversize_payload_without_a_session_is_counted_after_spool_replay(shim: Path, sock_dir: Path) -> None:
    no_session = '{"hook_event_name":"PostToolUse","nested":{"session_id":"nested"},"blob":"'
    no_session += r'\"session_id\":\"quoted\"' + "A" * (MIB + 10) + '"}'
    result = _run(shim, sock_dir, "claude", no_session)
    assert result.returncode == 0 and result.stdout == b""

    processor = AppOwnedHookIngressProcessor(lambda _: None, confine_to=sock_dir)
    assert drain_pending_hooks(processor, state_dir=sock_dir) == 1
    report = rejected_hook_frames(sock_dir)
    assert report["today"] == 1
    assert report["newest_detail"] == "oversize_identity_unreadable"
    assert not (sock_dir / "claude.jsonl").exists()


def test_oversize_statusline_passes_all_of_stdin_to_the_previous_command(shim: Path, sock_dir: Path) -> None:
    payload = b"x" * (MIB + 200_000)
    result = subprocess.run(
        [str(shim), "--statusline", "--then", "/usr/bin/wc -c"], input=payload,
        capture_output=True, env={**os.environ, "JRBAR_STATE_DIR": str(sock_dir)}, timeout=5,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == str(len(payload)).encode()


def test_metadata_records_keep_each_providers_stdout_contract(shim: Path, sock_dir: Path) -> None:
    """A shorter hook record still gets the normal provider reply."""
    payload = _compact(_post_tool_use())
    ingress = _FakeIngress(sock_dir)
    try:
        for provider in ("gemini", "opencode", "pi"):
            result = _run(shim, sock_dir, provider, payload)
            assert result.returncode == 0
            assert result.stdout == (b"{}\n" if provider == "gemini" else b"")
        assert ingress.wait_for_request()
        assert [request.provider for request in ingress.requests] == ["gemini", "opencode", "pi"]
        assert all(json.loads(request.payload_text)["payload_truncated"] for request in ingress.requests)
    finally:
        ingress.close()
    assert not list(sock_dir.glob("*.pending.jsonl"))
    cursor = _run(shim, sock_dir, "cursor", payload)
    assert cursor.returncode == 0 and cursor.stdout == b"{}\n"


def test_an_oversize_status_line_is_still_answered_with_the_daemons_line_and_sent_nowhere(
    shim: Path, sock_dir: Path
) -> None:
    (sock_dir / "statusline.txt").write_text("JR-Bar · idle\n")
    payload = _compact({"session_id": "s", "hook_event_name": "PostToolUse", "blob": "A" * (MIB + 10)})
    ingress = _FakeIngress(sock_dir)
    try:
        result = subprocess.run(
            [str(shim), "--statusline"],
            input=payload.encode(),
            capture_output=True,
            env=dict(os.environ, JRBAR_STATE_DIR=str(sock_dir)),
            timeout=HANG_BOUND_SECONDS,
        )
        assert not ingress.wait_for_request(0.5)
    finally:
        ingress.close()
    assert result.returncode == 0 and result.stdout == b"JR-Bar \xc2\xb7 idle\n"


def test_the_real_ingress_takes_an_oversize_ask_as_an_ordinary_hook_and_parks_nothing(
    shim: Path, sock_dir: Path
) -> None:
    """End to end against the real service: accepted and queued like any hook,
    never handed to the decision broker, and the shim prints nothing."""

    class _Broker:
        def __init__(self) -> None:
            self.parks = 0

        def park(self, *args: object, **kwargs: object) -> None:
            self.parks += 1

        def observe(self, *args: object, **kwargs: object) -> int:
            return 0

        def release_slot(self, *args: object, **kwargs: object) -> None:
            return None

    seen: list[HookIngressRequest] = []
    broker = _Broker()
    service = HookIngressService(
        process=seen.append,
        socket_path=sock_dir / "hook-ingress.sock",
        rejection_path=sock_dir / "rejections.jsonl",
        decision_broker=broker,
        backlog_cleared=lambda: None,
    )
    service.start()
    payload = _compact(
        {
            "session_id": "session-3",
            "hook_event_name": "PermissionRequest",
            "tool_name": "Write",
            "tool_input": {"file_path": "/Users/me/demo/big.txt", "content": "x" * (MIB + 10)},
        }
    )
    try:
        result = _run(shim, sock_dir, "claude", payload, "--decide")
        assert service.wait_idle(timeout_seconds=HANG_BOUND_SECONDS)
    finally:
        assert service.close(timeout_seconds=2.0)
    assert result.returncode == 0 and result.stdout == b""
    assert broker.parks == 0
    assert len(seen) == 1 and seen[0].decide_ms is None
    assert json.loads(seen[0].payload_text)["payload_truncated"] is True


def test_oversize_payload_preserves_bounded_lineage_fields(shim: Path, sock_dir: Path) -> None:
    lineage = {
        "agent_id": "synthetic-worker",
        "parent_agent_id": "synthetic-parent-agent",
        "parentAgentId": "synthetic-parent-agent",
        "parent_thread_id": "synthetic-parent-thread",
        "parent_session_id": "synthetic-parent-session",
        "callingSessionId": "synthetic-calling-session",
        "callingToolUseId": "synthetic-calling-tool",
    }
    # Metadata precedes the oversized response, as real hook headers do.
    payload = {**lineage, **_post_tool_use()}
    request = _delivered(shim, sock_dir, "claude", _compact(payload))
    assert request is not None
    forwarded = json.loads(request.payload_text)
    kept = set(lineage)
    assert all(forwarded.get(key) == lineage[key] for key in kept)
    assert all(key not in forwarded for key in lineage.keys() - kept)
    assert "tool_response" not in forwarded


def test_cursor_oversize_keeps_explicit_child_and_parent(shim: Path, sock_dir: Path) -> None:
    payload = {"hook_event_name": "subagentStart", "conversation_id": "cursor-parent",
               "subagent_id": "cursor-worker", "parent_conversation_id": "cursor-parent",
               "task": "A" * (MIB + 4096)}
    result = _run(shim, sock_dir, "cursor", _compact(payload))
    assert result.returncode == 0 and result.stdout == b"{}\n"
    queued, = (sock_dir / "cursor.pending.jsonl").read_text().splitlines()
    record = json.loads(json.loads(queued)["payload"])
    assert record["subagent_id"] == "cursor-worker"
    assert record["parent_conversation_id"] == "cursor-parent"
    assert "task" not in record


def test_hermes_oversize_keeps_callback_parent_fields(shim: Path, sock_dir: Path) -> None:
    payload = {"hook_event_name": "subagent_start", "child_session_id": "hermes-session",
               "child_subagent_id": "hermes-worker", "parent_session_id": "hermes-root",
               "parent_subagent_id": "hermes-parent-worker", "child_goal": "A" * (MIB + 4096)}
    record = json.loads(_delivered(shim, sock_dir, "hermes", _compact(payload)).payload_text)
    for key in ('child_session_id', 'child_subagent_id', 'parent_session_id', 'parent_subagent_id'):
        assert record[key] == payload[key]
    assert 'child_goal' not in record


def test_grok_oversize_keeps_child_identity_and_native_aliases(shim: Path, sock_dir: Path) -> None:
    payload = {"hookEventName": "SubagentStart", "sessionId": "grok-root",
               "subagentId": "grok-child", "subagentType": "general-purpose",
               "description": "A" * (MIB + 4096)}
    record = json.loads(_delivered(shim, sock_dir, "grok", _compact(payload)).payload_text)
    assert record['session_id'] == 'grok-root'
    assert record['subagentId'] == 'grok-child'
    assert record['subagentType'] == 'general-purpose'
    assert 'description' not in record


@pytest.fixture(scope="module")
def stdin_accounting(tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("shim-accounting") / "count.dylib"
    subprocess.run(
        ["/usr/bin/clang", "-dynamiclib", "-o", str(output), str(ROOT / "tests/fixtures/hook_stdin_accounting.c")],
        check=True, capture_output=True,
    )
    return output


def _run_large_pipe(shim, sock_dir, stdin_accounting, provider, size, identity, *, identity_first=False):
    # Generate one reusable block. No large temporary files or byte strings.
    fields = _compact(identity).encode()[1:-1]
    prefix = br'{"nested":{"hook_event_name":"Stop","session_id":"decoy"},"blob":"\"session_id\":\"decoy\"'
    if identity_first:
        prefix = b"{" + fields + b"," + prefix[1:]
        suffix = b'"}'
    else:
        suffix = b'",' + fields + b"}"
    complete = threading.Event()

    def write(pipe):
        try:
            with pipe:
                pipe.write(prefix)
                block = b"A" * MIB
                for _ in range(size):
                    pipe.write(block)
                pipe.write(suffix)
        except BrokenPipeError:
            return
        complete.set()

    with subprocess.Popen(
        [str(shim), "--provider", provider], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=dict(os.environ, JRBAR_STATE_DIR=str(sock_dir), DYLD_INSERT_LIBRARIES=str(stdin_accounting)),
    ) as process:
        writer = threading.Thread(target=write, args=(process.stdin,))
        writer.start()
        process.stdin = None
        try:
            _, stderr = process.communicate(timeout=HANG_BOUND_SECONDS)
        finally:
            if process.poll() is None:
                process.kill()
            writer.join(timeout=HANG_BOUND_SECONDS)
        assert process.returncode == 0 and not writer.is_alive()
    assert stderr.startswith(b"stdin_bytes="), stderr
    return int(stderr.split(b"=", 1)[1]), len(prefix) + size * MIB + len(suffix), complete.is_set()


def _provider_identity(provider: str) -> dict:
    if provider == "cursor":
        return {"hook_event_name": "afterShellExecution", "conversation_id": "fixture"}
    if provider == "antigravity":
        return {"hook_event_name": "PostToolUse", "antigravity": {"conversationId": "fixture"}}
    if provider == "grok":
        return {"hookEventName": "PostToolUse", "sessionId": "fixture"}
    if provider == "openclaw":
        return {"hook_event_name": "SessionStart", "session_id": "fixture"}
    return {"hook_event_name": "PostToolUse", "session_id": "fixture"}


@pytest.mark.parametrize("size", [2, 16, 64])
@pytest.mark.parametrize("provider", HOOK_PROVIDERS)
def test_large_pipe_keeps_identity_after_the_result(shim, sock_dir, stdin_accounting, provider, size) -> None:
    processor = AppOwnedHookIngressProcessor(lambda _: None, confine_to=sock_dir)
    service = HookIngressService(
        process=processor, socket_path=sock_dir / "hook-ingress.sock",
        rejection_path=sock_dir / "rejections.jsonl",
    )
    service.start()
    try:
        read, total, complete = _run_large_pipe(shim, sock_dir, stdin_accounting, provider, size, _provider_identity(provider))
        assert complete and read == total
        assert service.wait_idle(timeout_seconds=HANG_BOUND_SECONDS)
    finally:
        assert service.close(timeout_seconds=2)
    # The shim can spend its socket budget and spool under scheduler load.
    drain_pending_hooks(processor, state_dir=sock_dir)
    log_path = sock_dir / f"{provider}.jsonl"
    event = normalized_provider_record_from_payload(json.loads(log_path.read_text()))
    small_event = _normalized_hook_record(provider, format_hook_payload(provider, _compact(_provider_identity(provider))))
    assert event is not None and small_event is not None
    assert event.provider_work_id == small_event.provider_work_id
    assert event.provider_work_id is not None
    assert event.event_name == small_event.event_name


def test_large_pipe_past_the_scan_limit_is_counted(tmp_path, sock_dir, stdin_accounting) -> None:
    # Use a smaller ceiling so this check reaches the byte limit even on a
    # busy host. The open-pipe test covers the independent time limit.
    limit_mib = 4
    shim = tmp_path / "jrbar-hook"
    subprocess.run(
        ["/usr/bin/clang", "-O2", "-std=c11", f"-DMETA_SCAN_BYTES={limit_mib * MIB}",
         "-o", str(shim), str(ROOT / "hook/jrbar-hook.c")],
        capture_output=True, check=True,
    )
    processor = AppOwnedHookIngressProcessor(lambda _: None, confine_to=sock_dir)
    service = HookIngressService(
        process=processor, socket_path=sock_dir / "hook-ingress.sock",
        rejection_path=sock_dir / "rejections.jsonl",
    )
    service.start()
    try:
        read, total, _ = _run_large_pipe(
            shim, sock_dir, stdin_accounting, "claude", limit_mib + 1, _provider_identity("claude"), identity_first=True,
        )
        assert read == limit_mib * MIB + 1 < total
        assert service.wait_idle(timeout_seconds=HANG_BOUND_SECONDS)
    finally:
        assert service.close(timeout_seconds=2)
    drain_pending_hooks(processor, state_dir=sock_dir)
    report = rejected_hook_frames(sock_dir)
    assert report["today"] == 1
    assert report["newest_detail"] == "oversize_scan_limit"
    assert "256 MiB scan limit" in report["sentence"]
    assert not (sock_dir / "claude.jsonl").exists()


def test_large_file_keeps_identity_between_two_large_fields(shim, sock_dir) -> None:
    block = b"A" * MIB
    with (sock_dir / "input").open("w+b") as source:
        source.write(b'{"before":"')
        source.write(block)
        source.write(b'","hook_event_name":"PostToolUse","session_id":"fixture","after":"')
        source.write(block)
        source.write(b'"}')
        source.seek(0)
        subprocess.run(
            [str(shim), "--provider", "claude"], stdin=source, capture_output=True, check=True,
            env=dict(os.environ, JRBAR_STATE_DIR=str(sock_dir)), timeout=HANG_BOUND_SECONDS,
        )
    row = json.loads((sock_dir / "claude.pending.jsonl").read_text())
    assert json.loads(row["payload"]) == {
        "hook_event_name": "PostToolUse", "session_id": "fixture", "payload_truncated": True,
    }


@pytest.mark.parametrize("provider", HOOK_PROVIDERS)
def test_every_provider_delivers_an_oversize_record(shim, sock_dir, monkeypatch, provider) -> None:
    identity = _provider_identity(provider)
    payload = _compact({**identity, "result": "A" * MIB}).encode()
    monkeypatch.setattr(sys, "stdin", type("Input", (), {"buffer": io.BytesIO(payload)})())
    fallback, shortened = hook_client._read_bounded_payload(provider)
    ingress = _FakeIngress(sock_dir)
    try:
        result = _run(shim, sock_dir, provider, payload)
        arrived = ingress.wait_for_request(0.5)
    finally:
        ingress.close()
    assert result.returncode == 0
    assert arrived, "no shortened record reached the daemon"
    assert shortened and fallback is not None
    for record in (json.loads(ingress.requests[0].payload_text), json.loads(fallback)):
        assert record["payload_truncated"] is True
        assert record["hook_event_name"] == next(iter(identity.values()))
        session_key, session_value = list(identity.items())[1]
        if session_key == "sessionId":
            session_key = "session_id"
        assert record[session_key] == session_value


@pytest.mark.parametrize("kind", ["link", "public"])
def test_shim_leaves_an_unsafe_state_directory_alone(shim, sock_dir, kind) -> None:
    target = sock_dir / "real"
    target.mkdir(mode=0o700)
    path = sock_dir / "state"
    if kind == "link":
        path.symlink_to(target, target_is_directory=True)
    else:
        path = target
        target.chmod(0o755)
    result = _run(shim, path, "claude", b'{"hook_event_name":"Stop","session_id":"fixture"}')
    assert result.returncode == 0 and result.stdout == b""
    assert list(target.iterdir()) == []


def test_invalid_utf8_does_not_make_the_spool_unreadable(shim, sock_dir) -> None:
    payload = b'{"hook_event_name":"Stop","session_id":"fixture","text":"\xff"}'
    assert _run(shim, sock_dir, "claude", payload).returncode == 0
    row = json.loads((sock_dir / "claude.pending.jsonl").read_text(encoding="utf-8"))
    assert json.loads(row["payload"])["text"] == "\ufffd"
