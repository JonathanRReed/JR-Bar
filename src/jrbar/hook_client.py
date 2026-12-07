"""Thin hook admission entry point with a synchronous fail-open fallback."""

from __future__ import annotations

import json
import os
import re
import select
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final

from .hook_ingress_protocol import (
    HOOK_DECISION_ADMISSION_SECONDS,
    HOOK_DECISION_WAIT_MS,
    MAX_HOOK_INGRESS_PAYLOAD_BYTES,
    OVERSIZE_IDENTITY_UNREADABLE_RECORD,
    OVERSIZE_SCAN_LIMIT_RECORD,
    OVERSIZE_SCAN_TIMEOUT_RECORD,
    HookIngressDisposition,
    HookIngressRequest,
    submit_hook_ingress,
    submit_hook_ingress_for_decision,
)

# Admission never proven: the payload may not have reached the daemon.
_UNPROVEN_DISPOSITIONS = frozenset(
    {HookIngressDisposition.UNAVAILABLE, HookIngressDisposition.SUBMISSION_AMBIGUOUS}
)
# A daemon that heard the payload and could not take it: its queue was
# full, or it was shutting down. It never processes a payload it refused.
_REFUSED_FOR_LATER = frozenset(
    {HookIngressDisposition.REFUSED_FULL, HookIngressDisposition.REFUSED_CLOSED}
)


def _synchronous_fallback(provider: str, log_path: Path, payload_text: str) -> None:
    from .hook import process_hook_payload

    process_hook_payload(provider, log_path, payload_text)


def _spool(provider: str, log_path: Path, payload_text: str) -> None:
    """Queue a refused payload where the compiled shim queues it; the
    daemon drains ``<provider>.pending.jsonl`` behind what its queue still
    holds (hook_pending). A spool that cannot be written falls back to
    processing it here: late and out of order beats lost."""
    from .hook_pending import spool_pending_hook

    if not spool_pending_hook(provider, payload_text):
        _synchronous_fallback(provider, log_path, payload_text)


def run_hook_client(
    provider: str,
    log_path: Path,
    payload_text: str,
    *,
    submit: Callable[[HookIngressRequest], HookIngressDisposition] = submit_hook_ingress,
    fallback: Callable[[str, Path, str], object] = _synchronous_fallback,
    spool: Callable[[str, Path, str], object] = _spool,
) -> int:
    try:
        request = HookIngressRequest(provider, str(Path(log_path).expanduser()), payload_text)
    except (TypeError, ValueError):
        return 0

    # Only the hook process can see which agent spawned it. Register that
    # process before handing the payload to the app, so the app can later
    # notice the agent is gone even when no hook ever says so.
    try:
        from .process_registry import note_hook_payload

        note_hook_payload(provider, payload_text)
    except Exception:
        pass

    try:
        disposition = submit(request)
        # UNAVAILABLE means the payload never left this process.
        # SUBMISSION_AMBIGUOUS means the ack was lost after connect: the
        # ingress MAY have queued it, but "maybe" is not a delivery
        # guarantee for a turn boundary. Falling back re-processes the
        # same payload through the dedupe-checked path, so the worst case
        # is a suppressed duplicate -- the other direction is a silent
        # drop, which is the failure this file exists to prevent.
        if disposition in _UNPROVEN_DISPOSITIONS:
            fallback(provider, Path(log_path).expanduser(), payload_text)
        # A refusal is never processed here, where it would land ahead of
        # everything the full queue still holds: it is spooled, and the
        # drain replays it behind them once the queue is empty.
        elif disposition in _REFUSED_FOR_LATER:
            spool(provider, Path(log_path).expanduser(), payload_text)
    except Exception:
        try:
            fallback(provider, Path(log_path).expanduser(), payload_text)
        except Exception:
            pass
    return 0


def run_decide_hook_client(
    provider: str,
    log_path: Path,
    payload_text: str,
    *,
    submit: Callable[
        [HookIngressRequest], tuple[HookIngressDisposition, str | None]
    ] = submit_hook_ingress_for_decision,
    fallback: Callable[[str, Path, str], object] = _synchronous_fallback,
    spool: Callable[[str, Path, str], object] = _spool,
) -> str | None:
    """``run_hook_client`` for the decide lane: the verdict line to print,
    or ``None`` for "print nothing" (the agent's own prompt carries on).

    The same admission, fallback and spool as every other hook; the only
    addition is that an accepted frame waits for the daemon's verdict, as
    the compiled shim's ``--decide`` does (hook/jrbar-hook.c). A daemon that
    is down gets the payload through the synchronous fallback, and one that
    refused it through the spool; neither gets a verdict: nothing can be
    decided without it.
    """
    try:
        request = HookIngressRequest(
            provider,
            str(Path(log_path).expanduser()),
            payload_text,
            decide_ms=HOOK_DECISION_WAIT_MS,
        )
    except (TypeError, ValueError):
        return None
    try:
        from .process_registry import note_hook_payload

        note_hook_payload(provider, payload_text)
    except Exception:
        pass
    try:
        disposition, verdict = submit(request)
    except Exception:
        disposition, verdict = HookIngressDisposition.UNAVAILABLE, None
    if disposition in _UNPROVEN_DISPOSITIONS:
        try:
            fallback(provider, Path(log_path).expanduser(), payload_text)
        except Exception:
            pass
        return None
    if disposition in _REFUSED_FOR_LATER:
        try:
            spool(provider, Path(log_path).expanduser(), payload_text)
        except Exception:
            pass
        return None
    return verdict if disposition is HookIngressDisposition.ACCEPTED else None


# ---- A payload past MAX_HOOK_INGRESS_PAYLOAD_BYTES --------------------------
#
# The same small record the compiled shim sends in its place
# (hook/jrbar-hook.c, ``build_metadata``). The scan walks the top-level object
# in bounded memory and steps over every
# value it does not want, so a key spelled inside a tool's output is never
# taken for a top-level one. Values are bounded and copied verbatim. Transcript
# paths also accept UTF-8; the call's own ``tool_input`` is kept when it is a
# whole object of at most ``_RECORD_INPUT_BYTES``, and otherwise a 64-bit
# FNV-1a fingerprint of its first ``_RECORD_INPUT_BYTES`` names the call. Keep
# the two in step: tests/test_hook_client_oversize.py feeds both the same
# payloads and compares what they make.

_RECORD_SCAN_BYTES: Final = 256 * 1024 * 1024
_RECORD_VALUE_BYTES: Final = 256
_RECORD_PATH_BYTES: Final = 1024
_RECORD_INPUT_BYTES: Final = 64 * 1024
_RECORD_BYTES: Final = _RECORD_INPUT_BYTES + 8192
# In the order they are written; the first two are required.
_RECORD_KEYS: Final = (
    (b"hook_event_name", _RECORD_VALUE_BYTES),
    (b"session_id", _RECORD_VALUE_BYTES),
    (b"tool_name", _RECORD_VALUE_BYTES),
    (b"tool_use_id", _RECORD_VALUE_BYTES),
    (b"toolUseId", _RECORD_VALUE_BYTES),
    (b"turn_id", _RECORD_VALUE_BYTES),
    (b"work_id", _RECORD_VALUE_BYTES),
    (b"request_id", _RECORD_VALUE_BYTES),
    (b"requestId", _RECORD_VALUE_BYTES),
    (b"permission_request_id", _RECORD_VALUE_BYTES),
    (b"permissionRequestId", _RECORD_VALUE_BYTES),
    (b"elicitation_id", _RECORD_VALUE_BYTES),
    (b"agent_id", _RECORD_VALUE_BYTES),
    (b"parent_agent_id", _RECORD_VALUE_BYTES),
    (b"parentAgentId", _RECORD_VALUE_BYTES),
    (b"parent_thread_id", _RECORD_VALUE_BYTES),
    (b"parent_session_id", _RECORD_VALUE_BYTES),
    (b"subagent_id", _RECORD_VALUE_BYTES),
    (b"parent_conversation_id", _RECORD_VALUE_BYTES),
    (b"child_session_id", _RECORD_VALUE_BYTES),
    (b"child_subagent_id", _RECORD_VALUE_BYTES),
    (b"parent_subagent_id", _RECORD_VALUE_BYTES),
    (b"subagentId", _RECORD_VALUE_BYTES),
    (b"subagentType", _RECORD_VALUE_BYTES),
    (b"callingSessionId", _RECORD_VALUE_BYTES),
    (b"callingToolUseId", _RECORD_VALUE_BYTES),
    (b"transcript_path", _RECORD_PATH_BYTES),
)
_WHITESPACE: Final = b" \t\n\r"
_STRING_EDGE: Final = re.compile(rb'["\\]')
_STRUCTURE: Final = re.compile(rb'["{}\[\]]')
_SCALAR_END: Final = re.compile(rb"[,}\] \t\n\r]")
_PLAIN_ASCII: Final = re.compile(rb"[\x20-\x5b\x5d-\x7e]+")
_FNV_OFFSET: Final = 0xCBF29CE484222325
_FNV_PRIME: Final = 0x100000001B3


class _MetadataInput:
    def __init__(self, data: bytes, read_more: Callable[[], bytes]) -> None:
        self.data = data
        self.read_more = read_more
        self.pos = 0
        self.done = False
        self.complete = False

    def peek(self) -> int:
        if not self.done and self.pos == len(self.data):
            self.data = self.read_more()
            self.pos = 0
            self.done = not self.data
        return -1 if self.done else self.data[self.pos]

    def nonspace(self) -> int:
        while (value := self.peek()) >= 0 and value in _WHITESPACE:
            self.pos += 1
        return value

    def value(self, cap: int) -> tuple[bytes, bool]:
        first = self.peek()
        if first < 0:
            return b"", False
        quoted = first == 0x22
        depth = int(first in (0x7B, 0x5B))
        token = bytearray()

        def consume(end: int) -> None:
            # Keep one extra byte to distinguish an exact fit from truncation.
            room = cap + 1 - len(token)
            if room > 0:
                token.extend(self.data[self.pos : min(end, self.pos + room)])
            self.pos = end

        consume(self.pos + 1)
        while self.peek() >= 0:
            pattern = _STRING_EDGE if quoted else _STRUCTURE if depth else _SCALAR_END
            match = pattern.search(self.data, self.pos)
            if match is None:
                consume(len(self.data))
                continue
            if not quoted and not depth:
                consume(match.start())
                return bytes(token), True
            mark = self.data[match.start()]
            consume(match.end())
            if quoted:
                if mark == 0x5C:
                    if self.peek() < 0:
                        break
                    consume(self.pos + 1)
                else:
                    quoted = False
                    if depth == 0:
                        return bytes(token), True
            elif mark == 0x22:
                quoted = True
            elif mark in (0x7B, 0x5B):
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    return bytes(token), True
        return bytes(token), False


def _fnv1a64(data: bytes) -> int:
    value = _FNV_OFFSET
    for byte in data:
        value = ((value ^ byte) * _FNV_PRIME) & 0xFFFFFFFFFFFFFFFF
    return value


def _valid_transcript_path(value: bytes) -> bool:
    try:
        path = json.loads(b'"' + value + b'"')
        path.encode("utf-8")
    except (ValueError, UnicodeError):
        return False
    return all(0x20 <= ord(char) != 0x7F for char in path)


def _metadata_members(source: _MetadataInput):
    """Yield each object key with the input positioned at its value."""
    if source.nonspace() != ord("{"):
        raise ValueError("expected metadata object")
    source.pos += 1
    while source.nonspace() != ord("}"):
        if source.peek() != ord('"'):
            raise ValueError("expected metadata key")
        token, complete = source.value(63)
        if not complete or source.nonspace() != ord(":"):
            raise ValueError("incomplete metadata key")
        source.pos += 1
        source.nonspace()
        yield token[1:-1] if len(token) <= 63 else b""
        separator = source.nonspace()
        if separator == ord(","):
            source.pos += 1
        elif separator != ord("}"):
            raise ValueError("incomplete metadata object")
    source.pos += 1


def oversize_payload_record(
    head: bytes, provider: str = "", *, read_more: Callable[[], bytes] = bytes
) -> str | None:
    """Keep the top-level identity and bounded tool metadata of an oversized hook."""
    return _metadata_record(_MetadataInput(head, read_more), provider)


def _metadata_record(source: _MetadataInput, provider: str) -> str | None:
    kept: list[bytes | None] = [None] * len(_RECORD_KEYS)
    seen = [False] * len(_RECORD_KEYS)
    tool_input: bytes | None = None
    fingerprint: int | None = None
    aliases = {
        b"hookEventName": b"hook_event_name",
        b"event_name": b"hook_event_name",
        b"eventName": b"hook_event_name",
        b"sessionId": b"session_id",
        b"conversation_id": b"session_id",
    }
    slots = {key: (index, cap) for index, (key, cap) in enumerate(_RECORD_KEYS)}

    def collect(antigravity: bool = False) -> None:
        nonlocal tool_input, fingerprint
        input_seen = False
        for key in _metadata_members(source):
            first = source.peek()
            if not antigravity and key == b"tool_input" and not input_seen and first == ord("{"):
                token, complete = source.value(_RECORD_INPUT_BYTES)
                if complete and len(token) <= _RECORD_INPUT_BYTES:
                    tool_input = token
                else:
                    fingerprint = _fnv1a64(token[:_RECORD_INPUT_BYTES])
            elif not antigravity and key == b"antigravity" and provider == "antigravity" and first == ord("{"):
                collect(antigravity=True)
            else:
                entry = slots.get(aliases.get(key, key))
                if antigravity:
                    entry = slots[b"session_id"] if key == b"conversationId" else None
                elif provider == "antigravity" and entry and entry[0] == 1:
                    entry = None
                token, complete = source.value(entry[1] + 2 if entry else 0)
                if complete and entry is not None:
                    slot, cap = entry
                    value = token[1:-1] if first == ord('"') else b""
                    if slot == 1 and provider == "cursor" and seen[slot] and kept[slot] != value:
                        raise ValueError("conflicting conversation IDs")
                    if not seen[slot] and 0 < len(value) <= cap:
                        if _PLAIN_ASCII.fullmatch(value) or (
                            key == b"transcript_path" and _valid_transcript_path(value)
                        ):
                            kept[slot] = value
                    seen[slot] = True
            input_seen = input_seen or key == b"tool_input"

    try:
        collect()
    except (OSError, ValueError):
        return None
    source.complete = True
    if kept[1] is None:
        kept[1] = kept[[name for name, _ in _RECORD_KEYS].index(b"child_session_id")]
    if kept[0] is None or kept[1] is None:
        return None
    members = []
    for (name, _), value in zip(_RECORD_KEYS, kept):
        if value is None:
            continue
        if name == b"session_id" and provider == "antigravity":
            members.append(b'"antigravity":{"conversationId":"%b"}' % value)
        else:
            if name == b"session_id" and provider == "cursor":
                name = b"conversation_id"
            members.append(b'"%b":"%b"' % (name, value))
    record = b"{" + b",".join(members)
    if tool_input is not None:
        record += b',"tool_input":' + tool_input
    if fingerprint is not None:
        record += b',"payload_fingerprint":"%016x"' % fingerprint
    record += b',"payload_truncated":true}'
    if len(record) >= _RECORD_BYTES:
        return None
    try:
        return record.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return None


def _read_bounded_payload(provider: str = "") -> tuple[str | None, bool]:
    """The hook's stdin as text, and whether that text is the record standing
    in for a payload past the cap (``None`` when there is nothing to send).

    Larger payloads are scanned in small chunks for the record."""
    cap = MAX_HOOK_INGRESS_PAYLOAD_BYTES
    try:
        stream = sys.stdin.buffer
        read = getattr(stream, "read1", stream.read)
        pipe = None
        try:
            fd = stream.fileno()
            mode = os.fstat(fd).st_mode
            if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode):
                pipe = fd
        except (AttributeError, OSError):
            pass
        if pipe is None:
            payload = stream.read(cap)
        else:
            # read1 does not prefetch bytes beyond the requested size.
            head = bytearray()
            while len(head) < cap and (chunk := read(cap - len(head))):
                head.extend(chunk)
            payload = bytes(head)
    except (AttributeError, OSError):
        return None, False
    if len(payload) == cap:
        from .providers import HOOK_PROVIDERS

        if provider not in HOOK_PROVIDERS:
            return None, False
        bytes_left = _RECORD_SCAN_BYTES - len(payload)
        hit_limit = False
        timed_out = False
        deadline = time.monotonic() + HOOK_DECISION_ADMISSION_SECONDS if pipe is not None else None

        def read_more() -> bytes:
            nonlocal bytes_left, hit_limit, timed_out
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([pipe], [], [], remaining)[0]:
                    timed_out = True
                    return b""
            if not bytes_left:
                hit_limit = bool(read(1))
                return b""
            chunk = read(min(bytes_left, 65536))
            bytes_left -= len(chunk)
            return chunk

        source = _MetadataInput(payload, read_more)
        record = _metadata_record(source, provider)
        if timed_out:
            return OVERSIZE_SCAN_TIMEOUT_RECORD, True
        if hit_limit:
            return OVERSIZE_SCAN_LIMIT_RECORD, True
        if not source.complete or source.data is not payload:
            return record or OVERSIZE_IDENTITY_UNREADABLE_RECORD, True
    try:
        return payload.decode("utf-8", errors="strict"), False
    except UnicodeDecodeError:
        return None, False


def hook_client_main(provider: str, log_path: Path, *, decide: bool = False) -> int:
    try:
        payload_text, is_record = _read_bounded_payload(provider)
        if payload_text is None:
            return 0
        # A record stands in for an ask whose input cannot be shown, so it is
        # never held for a verdict: it goes as an ordinary hook and nothing
        # is printed (hook/jrbar-hook.c does the same).
        if decide and not is_record:
            verdict = run_decide_hook_client(provider, Path(log_path).expanduser(), payload_text)
            if verdict is not None:
                try:
                    sys.stdout.write(verdict + "\n")
                    sys.stdout.flush()
                except Exception:
                    pass
            return 0
        return run_hook_client(provider, Path(log_path).expanduser(), payload_text)
    finally:
        # Cursor and Gemini CLI read a hook's stdout as its JSON verdict;
        # "{}" is the documented no-op.
        if provider in ("cursor", "gemini"):
            try:
                sys.stdout.write("{}\n")
                sys.stdout.flush()
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        provider = args[args.index("--provider") + 1]
        log_path = Path(args[args.index("--log") + 1]).expanduser()
    except (ValueError, IndexError):
        return 0

    return hook_client_main(provider, log_path, decide="--decide" in args)


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "hook_client_main",
    "main",
    "oversize_payload_record",
    "run_decide_hook_client",
    "run_hook_client",
]
