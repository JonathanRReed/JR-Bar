from __future__ import annotations

import json
import os
import socket
import stat
import struct
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from jrbar import hook_client
from jrbar.hook_ingress import (
    HookIngressOutcome,
    HookIngressReceipt,
    HookIngressService,
    _replay_arguments,
)
from jrbar.hook_ingress_protocol import (
    HOOK_DECISION_WAIT_MS,
    HookIngressDisposition,
    HookIngressRequest,
    encode_hook_ingress_request,
    submit_hook_ingress,
)


def _request(name: str) -> HookIngressRequest:
    return HookIngressRequest(
        "claude",
        "/tmp/state/claude.jsonl",
        json.dumps({"hook_event_name": "PreToolUse", "session_id": name}),
    )


def test_only_live_decision_frames_get_replay_admission() -> None:
    request = replace(_request("ordered"), received_at_epoch=1_790_000_000.25)
    ordinary = _replay_arguments(request)
    decision = _replay_arguments(replace(request, decide_ms=HOOK_DECISION_WAIT_MS))
    assert ordinary["logged_at"] == decision["logged_at"]
    assert ordinary["_recent_replay"] is False
    assert decision["_recent_replay"] is True


def test_fifo_preserves_acceptance_order_with_one_worker__and_2_more() -> None:
    # --- scenario: fifo_preserves_acceptance_order_with_one_worker
    first_started = threading.Event()
    release_first = threading.Event()
    completed: list[str] = []
    worker_ids: set[int] = set()

    def process(request: HookIngressRequest) -> str:
        name = json.loads(request.payload_text)["session_id"]
        worker_ids.add(threading.get_ident())
        if name == "first":
            first_started.set()
            assert release_first.wait(1.0)
        completed.append(name)
        return name

    service = HookIngressService(process=process, maximum_accepted=4)
    assert service.submit(_request("first")) is HookIngressDisposition.ACCEPTED
    assert first_started.wait(1.0)
    assert service.submit(_request("second")) is HookIngressDisposition.ACCEPTED
    assert service.submit(_request("third")) is HookIngressDisposition.ACCEPTED

    release_first.set()
    assert service.wait_idle(timeout_seconds=1.0)

    assert completed == ["first", "second", "third"]
    assert len(worker_ids) == 1
    assert service.close(timeout_seconds=1.0)

    # --- scenario: bound_counts_running_plus_pending_and_records_full_refusal
    started = threading.Event()
    release = threading.Event()
    receipts: list[HookIngressReceipt] = []

    def process(_request_value: HookIngressRequest) -> None:
        started.set()
        assert release.wait(1.0)

    service = HookIngressService(
        process=process,
        maximum_accepted=2,
        receipt_handler=receipts.append,
        rejection_recorder=receipts.append,
    )
    assert service.submit(_request("first")) is HookIngressDisposition.ACCEPTED
    assert started.wait(1.0)
    assert service.submit(_request("second")) is HookIngressDisposition.ACCEPTED
    assert service.submit(_request("third")) is HookIngressDisposition.REFUSED_FULL

    snapshot = service.snapshot()
    assert snapshot.running
    assert snapshot.pending_count == 1
    assert snapshot.accepted_outstanding == 2
    assert snapshot.refused_full == 1
    refusal = next(receipt for receipt in receipts if receipt.outcome is HookIngressOutcome.REFUSED_FULL)
    assert "third" not in repr(refusal)

    release.set()
    assert service.close(timeout_seconds=1.0)

    # --- scenario: processing_failure_has_content_free_receipt_and_does_not_stop_fifo
    completed: list[str] = []
    receipts: list[HookIngressReceipt] = []

    def process(request: HookIngressRequest) -> None:
        name = json.loads(request.payload_text)["session_id"]
        if name == "fail-private-session":
            raise RuntimeError("private failure detail")
        completed.append(name)

    service = HookIngressService(
        process=process,
        receipt_handler=receipts.append,
        rejection_recorder=receipts.append,
    )
    service.submit(_request("fail-private-session"))
    service.submit(_request("after"))

    assert service.wait_idle(timeout_seconds=1.0)

    assert completed == ["after"]
    failed = next(receipt for receipt in receipts if receipt.outcome is HookIngressOutcome.FAILED)
    assert failed.error_code == "processing_failed"
    assert "private" not in repr(failed)
    assert service.snapshot().failed == 1
    assert service.close(timeout_seconds=1.0)



def test_close_drains_every_accepted_request_and_then_refuses_new_work__and_2_more() -> None:
    # --- scenario: close_drains_every_accepted_request_and_then_refuses_new_work
    completed: list[str] = []
    service = HookIngressService(
        process=lambda request: completed.append(json.loads(request.payload_text)["session_id"]),
    )
    for name in ("one", "two", "three"):
        assert service.submit(_request(name)) is HookIngressDisposition.ACCEPTED

    assert service.close(timeout_seconds=1.0)

    assert completed == ["one", "two", "three"]
    assert service.submit(_request("late")) is HookIngressDisposition.REFUSED_CLOSED
    snapshot = service.snapshot()
    assert not snapshot.accepting
    assert not snapshot.running
    assert snapshot.pending_count == 0
    assert not snapshot.thread_alive

    # --- scenario: close_timeout_records_running_and_pending_as_not_drained
    started = threading.Event()
    release = threading.Event()
    receipts: list[HookIngressReceipt] = []

    def process(_request_value: HookIngressRequest) -> None:
        started.set()
        release.wait(2.0)

    service = HookIngressService(
        process=process,
        maximum_accepted=3,
        receipt_handler=receipts.append,
        rejection_recorder=receipts.append,
    )
    service.submit(_request("running-private"))
    assert started.wait(1.0)
    service.submit(_request("pending-private"))

    assert not service.close(timeout_seconds=0.01)

    timed_out = [
        receipt
        for receipt in receipts
        if receipt.outcome is HookIngressOutcome.REJECTED_SHUTDOWN_TIMEOUT
    ]
    assert [receipt.sequence for receipt in timed_out] == [1, 2]
    assert "private" not in repr(timed_out)
    assert service.snapshot().shutdown_timeout == 2

    release.set()
    assert service.wait_stopped(timeout_seconds=1.0)

    # --- scenario: rejection_recorder_failure_never_breaks_admission_contract
    started = threading.Event()
    release = threading.Event()
    service = HookIngressService(
        process=lambda _request_value: (started.set(), release.wait(1.0)),
        maximum_accepted=1,
        rejection_recorder=lambda _receipt: (_ for _ in ()).throw(OSError("private")),
    )
    assert service.submit(_request("first")) is HookIngressDisposition.ACCEPTED
    assert started.wait(1.0)

    assert service.submit(_request("second")) is HookIngressDisposition.REFUSED_FULL

    release.set()
    assert service.close(timeout_seconds=1.0)



def test_socket_admits_on_private_same_uid_path_and_processes_request__and_2_more() -> None:
    # --- scenario: socket_admits_on_private_same_uid_path_and_processes_request
    with tempfile.TemporaryDirectory(prefix="jrbar-hi-", dir="/tmp") as directory:
        socket_path = Path(directory) / "hook-ingress.sock"
        completed = threading.Event()
        seen: list[HookIngressRequest] = []
        service = HookIngressService(
            process=lambda request: (seen.append(request), completed.set()),
            socket_path=socket_path,
        )
        assert service.start() == socket_path
        try:
            mode = stat.S_IMODE(socket_path.lstat().st_mode)
            assert mode == 0o600
            assert socket_path.lstat().st_uid == os.geteuid()

            assert (
                submit_hook_ingress(
                    _request("socket"),
                    socket_path=socket_path,
                    timeout_seconds=0.5,
                )
                is HookIngressDisposition.ACCEPTED
            )
            assert completed.wait(1.0)
            assert seen == [_request("socket")]
        finally:
            assert service.close(timeout_seconds=1.0)
        assert not socket_path.exists()

    # --- scenario: lost_ack_after_acceptance_falls_back_through_dedupe
    ack_started = threading.Event()
    release_ack = threading.Event()

    class SlowAckIngress(HookIngressService):
        @staticmethod
        def _send_response(connection, disposition) -> None:
            ack_started.set()
            assert release_ack.wait(1.0)
            HookIngressService._send_response(connection, disposition)

    with tempfile.TemporaryDirectory(prefix="jrbar-hi-", dir="/tmp") as directory:
        socket_path = Path(directory) / "hook-ingress.sock"
        completed = threading.Event()
        processed: list[HookIngressRequest] = []
        fallback: list[object] = []
        disposition: list[HookIngressDisposition] = []

        def submit_slow_ack(
            request: HookIngressRequest,
        ) -> HookIngressDisposition:
            result = submit_hook_ingress(
                request,
                socket_path=socket_path,
                timeout_seconds=0.02,
            )
            disposition.append(result)
            return result

        service = SlowAckIngress(
            process=lambda request: (processed.append(request), completed.set()),
            socket_path=socket_path,
        )
        service.start()
        try:
            assert (
                hook_client.run_hook_client(
                    "claude",
                    Path("/tmp/state/claude.jsonl"),
                    _request("slow-ack").payload_text,
                    submit=submit_slow_ack,
                    fallback=lambda *_args: fallback.append(object()),
                )
                == 0
            )
            assert disposition == [HookIngressDisposition.SUBMISSION_AMBIGUOUS]
            assert ack_started.wait(1.0)
            # The ingress DID accept it and will still process it; the
            # client cannot observe that, so it also runs the synchronous
            # fallback -- the dedupe-checked write path makes the double
            # delivery a suppressed duplicate rather than a double record.
            assert len(fallback) == 1
            release_ack.set()
            assert completed.wait(1.0)
            assert len(processed) == 1
            assert service.snapshot().accepted == 1
        finally:
            assert service.close(timeout_seconds=1.0)

    # --- scenario: a_trickling_connection_never_serializes_later_hooks
    """One read-to-EOF client used to hold the sole ingress slot for as
    long as it kept the stream alive; each connection now gets its own
    bounded worker, so a peer that never finishes cannot starve hooks."""
    with tempfile.TemporaryDirectory(prefix="jrbar-hi-", dir="/tmp") as directory:
        socket_path = Path(directory) / "hook-ingress.sock"
        completed = threading.Event()
        service = HookIngressService(
            process=lambda _request_value: completed.set(),
            socket_path=socket_path,
        )
        service.start()
        try:
            trickler = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            trickler.connect(str(socket_path))
            # A stream that starts but never finishes: the old code read
            # it to EOF on the accept thread and nothing else was served.
            trickler.sendall(b"J")
            try:
                assert (
                    submit_hook_ingress(
                        _request("concurrent"),
                        socket_path=socket_path,
                        timeout_seconds=0.5,
                    )
                    is HookIngressDisposition.ACCEPTED
                )
                assert completed.wait(1.0)
            finally:
                trickler.close()
        finally:
            assert service.close(timeout_seconds=1.0)



def test_trickling_connection_dies_at_the_whole_connection_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keeping each recv under the per-read timeout must NOT keep a
    connection alive forever: the deadline covers the whole connection."""
    monkeypatch.setattr(
        "jrbar.hook_ingress.HOOK_INGRESS_CONNECTION_DEADLINE_SECONDS", 0.4
    )
    with tempfile.TemporaryDirectory(prefix="jrbar-hi-", dir="/tmp") as directory:
        socket_path = Path(directory) / "hook-ingress.sock"
        service = HookIngressService(
            process=lambda _request_value: None,
            socket_path=socket_path,
        )
        service.start()
        try:
            trickler = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            trickler.settimeout(0.2)
            trickler.connect(str(socket_path))
            closed = False
            start = time.monotonic()
            # Drip one byte faster than the per-recv timeout so the ONLY
            # thing that can cut this connection is the whole-connection
            # deadline. The recv timeout doubles as the pacing: every
            # iteration waits ~0.1s while the server still holds us.
            while time.monotonic() - start < 3.0:
                try:
                    trickler.sendall(b"x")
                except OSError:
                    closed = True
                    break
                try:
                    if trickler.recv(1) == b"":
                        closed = True
                        break
                except TimeoutError:
                    pass
            assert closed, "a trickling connection outlived its deadline"
            trickler.close()
        finally:
            assert service.close(timeout_seconds=1.0)


def test_socket_rejects_cross_uid_peer_as_ambiguous_without_processing() -> None:
    with tempfile.TemporaryDirectory(prefix="jrbar-hi-", dir="/tmp") as directory:
        socket_path = Path(directory) / "hook-ingress.sock"
        seen: list[HookIngressRequest] = []
        service = HookIngressService(
            process=seen.append,
            socket_path=socket_path,
            peer_uid_reader=lambda _connection: os.geteuid() + 1,
        )
        service.start()
        try:
            assert (
                submit_hook_ingress(
                    _request("foreign"),
                    socket_path=socket_path,
                    timeout_seconds=0.2,
                )
                is HookIngressDisposition.SUBMISSION_AMBIGUOUS
            )
            assert service.close(timeout_seconds=1.0)
            assert seen == []
        finally:
            service.close(timeout_seconds=1.0)


def test_default_rejection_record_contains_no_payload_or_path(
    tmp_path: Path,
) -> None:
    rejection_path = tmp_path / "rejections.jsonl"
    started = threading.Event()
    release = threading.Event()
    service = HookIngressService(
        process=lambda _request_value: (started.set(), release.wait(1.0)),
        maximum_accepted=1,
        rejection_path=rejection_path,
    )
    service.submit(_request("running"))
    assert started.wait(1.0)
    assert service.submit(_request("private-payload")) is HookIngressDisposition.REFUSED_FULL

    stored = rejection_path.read_text()
    document = json.loads(stored)
    assert document["reason"] == HookIngressOutcome.REFUSED_FULL.value
    assert document["provider"] == "claude"
    assert frozenset(document) == {
        "recorded_at",
        "provider",
        "reason",
        "sequence",
        "version",
    }
    assert "private-payload" not in stored
    assert "/tmp/state" not in stored

    release.set()
    assert service.close(timeout_seconds=1.0)


def test_direct_and_queued_paths_write_the_same_minimized_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jrbar.hook import process_hook_payload

    # This contract compares the durable minimized records. Refresh delivery
    # is covered by the app-owned handler tests below and must not make this
    # byte-equivalence check depend on whichever installed app owns the live
    # event socket while the source suite runs.
    monkeypatch.setattr("jrbar.hook.send_refresh_hint", lambda *_args, **_kwargs: False)

    payload = json.dumps(
        {
            "hook_event_name": "PermissionRequest",
            "session_id": "same-session",
            "request_id": "same-request",
            "logged_at": "2026-08-29T12:00:00Z",
            "prompt": "private prompt",
            "tool_input": {"command": "private command"},
        }
    )
    direct = tmp_path / "direct.jsonl"
    queued = tmp_path / "queued.jsonl"
    assert process_hook_payload("claude", direct, payload) is not None
    service = HookIngressService()
    assert (
        service.submit(HookIngressRequest("claude", str(queued), payload))
        is HookIngressDisposition.ACCEPTED
    )
    assert service.close(timeout_seconds=1.0)

    assert direct.read_bytes() == queued.read_bytes()
    stored = direct.read_text()
    assert "private prompt" not in stored
    assert "private command" not in stored


def test_close_waits_until_app_owned_refresh_handler_finishes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jrbar.hook import process_hook_payload

    timeout = 5.0
    payload = json.dumps(
        {
            "hook_event_name": "PermissionRequest",
            "session_id": "shutdown-tail",
            "request_id": "permission:shutdown-tail",
            "logged_at": "2026-08-29T12:00:00Z",
            "agent_origin": "Fixture",
        }
    )
    log_path = tmp_path / "claude.jsonl"
    refresh_started = threading.Event()
    release_refresh = threading.Event()
    refresh_finished = threading.Event()

    def apply_refresh(_hint: object) -> None:
        refresh_started.set()
        assert release_refresh.wait(timeout)
        refresh_finished.set()

    def process(request: HookIngressRequest) -> object:
        return process_hook_payload(
            request.provider,
            Path(request.log_path),
            request.payload_text,
            refresh_hint_handler=apply_refresh,
        )

    service = HookIngressService(process=process, monotonic=lambda: 0.0)
    try:
        assert (
            service.submit(HookIngressRequest("claude", str(log_path), payload))
            is HookIngressDisposition.ACCEPTED
        )
        assert refresh_started.wait(timeout)
        worker = service._worker
        assert worker is not None
        join_worker = worker.join

        def release_and_join(timeout: float) -> None:
            # Keep the refresh in flight until close reaches the worker join.
            release_refresh.set()
            join_worker(timeout=timeout)

        monkeypatch.setattr(worker, "join", release_and_join)
        assert service.close(timeout_seconds=timeout)
        assert refresh_finished.is_set()
        assert log_path.is_file()
    finally:
        release_refresh.set()
        service.close(timeout_seconds=timeout)


def test_waits_reject_invalid_timeouts() -> None:
    for timeout in [-1, float("nan"), True, None]:
        service = HookIngressService(process=lambda _request_value: None)
        with pytest.raises(ValueError, match="invalid hook ingress timeout"):
            service.wait_idle(timeout_seconds=timeout)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="invalid hook ingress timeout"):
            service.close(timeout_seconds=timeout)  # type: ignore[arg-type]


def test_the_queue_holds_128_hooks_and_16_mb_of_payloads__and_1_more() -> None:
    # --- scenario: the default bound is 128 outstanding and 16 MB of payload
    """32 filled in ten seconds of parallel agents (2026-09-22) and every
    refusal past it was lost. The count bound is 128 now, and the payload
    bytes it holds are bounded too, so 128 large payloads cannot pile up."""
    from jrbar.hook_ingress import (
        MAX_HOOK_INGRESS_ACCEPTED,
        MAX_HOOK_INGRESS_OUTSTANDING_BYTES,
    )

    assert MAX_HOOK_INGRESS_ACCEPTED == 128
    assert MAX_HOOK_INGRESS_OUTSTANDING_BYTES == 16 * 1024 * 1024
    release = threading.Event()
    started = threading.Event()

    def process(_request_value: HookIngressRequest) -> None:
        started.set()
        assert release.wait(5.0)

    service = HookIngressService(process=process, rejection_recorder=lambda _receipt: None)
    try:
        dispositions = [service.submit(_request(f"s{index}")) for index in range(129)]
        assert dispositions[:128] == [HookIngressDisposition.ACCEPTED] * 128
        assert dispositions[128] is HookIngressDisposition.REFUSED_FULL
    finally:
        release.set()
        assert service.close(timeout_seconds=5.0)

    release.clear()
    big = "x" * 400
    service = HookIngressService(
        process=process,
        maximum_outstanding_bytes=1000,
        rejection_recorder=lambda _receipt: None,
    )

    def large(name: str) -> HookIngressRequest:
        return HookIngressRequest(
            "claude",
            "/tmp/state/claude.jsonl",
            json.dumps({"hook_event_name": "PreToolUse", "session_id": name, "body": big}),
        )

    try:
        assert service.submit(large("one")) is HookIngressDisposition.ACCEPTED
        assert started.wait(1.0)
        assert service.submit(large("two")) is HookIngressDisposition.ACCEPTED
        assert service.submit(large("three")) is HookIngressDisposition.REFUSED_FULL
        # A small one still fits under the byte bound.
        assert service.submit(_request("small")) is HookIngressDisposition.ACCEPTED
    finally:
        release.set()
        assert service.close(timeout_seconds=5.0)


    # --- scenario: the spool is drained as soon as a queue that refused is empty
    release.clear()
    cleared: list[int] = []
    told = threading.Event()
    sentinel = threading.Event()

    def process_until_sentinel(request: HookIngressRequest) -> None:
        if json.loads(request.payload_text)["session_id"] == "sentinel":
            sentinel.set()
        else:
            assert release.wait(5.0)

    def backlog_cleared() -> None:
        cleared.append(service.snapshot().pending_count)
        told.set()

    service = HookIngressService(
        process=process_until_sentinel,
        maximum_accepted=2,
        rejection_recorder=lambda _receipt: None,
        backlog_cleared=backlog_cleared,
    )
    try:
        assert service.submit(_request("first")) is HookIngressDisposition.ACCEPTED
        assert service.submit(_request("second")) is HookIngressDisposition.ACCEPTED
        assert service.submit(_request("third")) is HookIngressDisposition.REFUSED_FULL
        assert cleared == []
        release.set()
        assert told.wait(5.0)
        # Once, with nothing left queued ahead of the spooled payload.
        assert cleared == [0]
        # A queue that refused nothing since it was last empty says nothing:
        # the sentinel runs only after "fourth" has been checked.
        assert service.submit(_request("fourth")) is HookIngressDisposition.ACCEPTED
        assert service.submit(_request("sentinel")) is HookIngressDisposition.ACCEPTED
        assert sentinel.wait(5.0)
        assert cleared == [0]
    finally:
        assert service.close(timeout_seconds=5.0)


def test_a_connection_past_every_worker_slot_is_answered_refused_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With every connection slot held the accept loop used to close the
    socket without a word; the C shim read that EOF as delivered and
    spooled nothing, so a burst of parallel hooks lost the ones past the
    slots. It now answers refused_full. The frame is never read, so the
    answer may land before the send does; it is readable either way."""
    monkeypatch.setattr("jrbar.hook_ingress.MAX_HOOK_INGRESS_CONNECTIONS", 1)
    with tempfile.TemporaryDirectory(prefix="jrbar-hi-", dir="/tmp") as directory:
        socket_path = Path(directory) / "hook-ingress.sock"
        processed: list[HookIngressRequest] = []
        service = HookIngressService(
            process=processed.append,
            socket_path=socket_path,
            rejection_path=Path(directory) / "rejections.jsonl",
            backlog_cleared=lambda: None,
        )
        service.start()
        try:
            # Accepts are served in order, so this one holds the only slot
            # before the next connection is looked at.
            holder = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            holder.connect(str(socket_path))
            holder.sendall(b"J")
            try:
                late = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                late.settimeout(1.0)
                late.connect(str(socket_path))
                try:
                    try:
                        late.sendall(encode_hook_ingress_request(_request("past-the-slots")))
                    except OSError:
                        pass  # closed before the send: the shim spools on that too
                    assert late.recv(64) == b"refused_full\n"
                finally:
                    late.close()
                snapshot = service.snapshot()
                assert snapshot.refused_full == 1
                assert snapshot.submitted == 1
                assert processed == []
            finally:
                holder.close()
        finally:
            assert service.close(timeout_seconds=1.0)


def test_a_connection_still_unread_at_shutdown_is_answered_refused_closed(tmp_path: Path) -> None:
    """At shutdown a connection waiting for a reader used to be closed
    without a word, which the C shim reads as delivered: that hook was lost
    instead of spooled. It now hears refused_closed. A connection a reader
    already took is that reader's to answer, so shutdown says nothing to it."""
    service = HookIngressService(
        process=lambda _request_value: None,
        rejection_path=tmp_path / "rejections.jsonl",
        backlog_cleared=lambda: None,
    )
    waiting_server, waiting_client = socket.socketpair()
    reading_server, reading_client = socket.socketpair()
    try:
        waiting_client.settimeout(1.0)
        reading_client.settimeout(1.0)
        waiting_client.sendall(encode_hook_ingress_request(_request("never-read")))
        with service._server_lock:
            service._server_running = True
            service._connections.update({waiting_server, reading_server})
            service._pending_connections.append(waiting_server)
        assert service._stop_server(time.monotonic() + 1.0)
        assert waiting_client.recv(64) == b"refused_closed\n"
        assert reading_client.recv(64) == b""
        snapshot = service.snapshot()
        assert snapshot.refused_closed == 1 and snapshot.submitted == 1
    finally:
        for end in (waiting_server, waiting_client, reading_server, reading_client):
            end.close()


def test_sequential_connections_reuse_one_reader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with tempfile.TemporaryDirectory(prefix="jrb-reuse-", dir="/tmp") as directory:
        served = []
        reader_idle = threading.Event()
        service = HookIngressService(process=lambda _: None, socket_path=Path(directory) / "hooks.sock",
                                     rejection_path=tmp_path / "rejections.jsonl")
        original = service._handle_connection
        wait_for_work = service._readers_ready.wait

        def handle(connection):
            served.append(threading.current_thread())
            return original(connection)

        def wait_for_connection(timeout: float | None = None) -> bool:
            # The reply can reach the client before the reader returns its slot.
            reader_idle.set()
            return wait_for_work(timeout)

        monkeypatch.setattr(service, "_handle_connection", handle)
        monkeypatch.setattr(service._readers_ready, "wait", wait_for_connection)
        service.start()
        try:
            for index in range(12):
                reader_idle.clear()
                # This is about who serves it, not the client's 30 ms deadline.
                assert submit_hook_ingress(_request(f"fixture-{index}"), socket_path=service.socket_path,
                                           timeout_seconds=1.0) is HookIngressDisposition.ACCEPTED
                assert reader_idle.wait(timeout=3.0)
            assert len(served) == 12 and len(set(served)) == 1
        finally:
            assert service.close(timeout_seconds=3)
        assert not served[0].is_alive()


def _probe_service(tmp_path: Path) -> tuple[HookIngressService, Path]:
    """A service to drive by hand: nothing listens, so a test calls
    ``_handle_connection`` itself over a socketpair and nothing races."""
    rejection_path = tmp_path / "rejections.jsonl"
    service = HookIngressService(
        process=lambda _request_value: None,
        rejection_path=rejection_path,
        peer_uid_reader=lambda _connection: os.geteuid(),
        backlog_cleared=lambda: None,
    )
    return service, rejection_path


def _serve_one_connection(service: HookIngressService, sent: bytes) -> bytes:
    """Send ``sent`` (then EOF) to the service and return its wire answer."""
    server_end, client = socket.socketpair()
    try:
        client.settimeout(1.0)
        if sent:
            client.sendall(sent)
        client.shutdown(socket.SHUT_WR)
        assert service._handle_connection(server_end) is None
        return client.recv(64)
    finally:
        client.close()
        server_end.close()


def test_a_connection_that_closes_without_a_byte_is_not_a_rejection(
    tmp_path: Path,
) -> None:
    """`jrbar hooks doctor` (and the daemon's own hooks_doctor command, which
    Settings > Agents runs each time it shows) connects to the ingress socket
    and closes. That is a liveness probe, not a refused frame: it must not
    count as refused_invalid or add a line to the rejection log."""
    service, rejection_path = _probe_service(tmp_path)
    try:
        # The wire answer is unchanged, so a bare EOF is never read as delivered.
        assert _serve_one_connection(service, b"") == b"refused_invalid\n"
        snapshot = service.snapshot()
        assert snapshot.refused_invalid == 0
        assert snapshot.submitted == 0
        assert not rejection_path.exists()

        # Positive control: a truncated frame that did send bytes still counts.
        truncated = encode_hook_ingress_request(_request("x"))[:-1]
        assert _serve_one_connection(service, truncated) == b"refused_invalid\n"
        snapshot = service.snapshot()
        assert snapshot.refused_invalid == 1
        assert snapshot.submitted == 1
        lines = rejection_path.read_text().splitlines()
        assert len(lines) == 1
        document = json.loads(lines[0])
        assert document["reason"] == "refused_invalid"
        assert document["detail"] == "cut_short"
        assert document["provider"] == "claude"
        assert document["bytes"] == len(truncated)
        assert frozenset(document) == {
            "recorded_at",
            "provider",
            "reason",
            "detail",
            "bytes",
            "sequence",
            "version",
        }

        # Only the empty connection changed: a bare header is still refused.
        assert _serve_one_connection(service, b"JRBARHOOK\x01") == b"refused_invalid\n"
        assert service.snapshot().refused_invalid == 2
    finally:
        assert service.close(timeout_seconds=1.0)


def test_an_oversize_frame_is_still_counted_and_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("jrbar.hook_ingress.MAX_HOOK_INGRESS_WIRE_BYTES", 8)
    service, rejection_path = _probe_service(tmp_path)
    try:
        assert _serve_one_connection(service, b"x" * 16) == b"refused_invalid\n"
        assert service.snapshot().refused_invalid == 1
        assert len(rejection_path.read_text().splitlines()) == 1
    finally:
        assert service.close(timeout_seconds=1.0)


def _hand_built_frame(payload: str, **header_fields: object) -> bytes:
    """A frame with the length fields computed for what it carries."""
    header = json.dumps(
        {"version": 1, "provider": "claude", "log_path": "/tmp/state/claude.jsonl", **header_fields},
        separators=(",", ":"),
    ).encode()
    body = payload.encode()
    return b"JRBARHOOK\x01" + struct.pack("!II", len(header), len(body)) + header + body


def test_a_hook_whose_agent_already_exited_is_delivered_without_its_ppid(
    tmp_path: Path,
) -> None:
    """The agent is gone when the shim reads its parent, so getppid() is 1.
    That is often the very SessionEnd that says the session ended. It used
    to be refused as invalid, and the shim does not spool that, so the event
    was lost and the session ran on until the liveness sweep."""
    seen: list[HookIngressRequest] = []
    processed = threading.Event()

    def process(request: HookIngressRequest) -> None:
        seen.append(request)
        processed.set()

    rejection_path = tmp_path / "rejections.jsonl"
    service = HookIngressService(
        process=process,
        rejection_path=rejection_path,
        peer_uid_reader=lambda _connection: os.geteuid(),
        backlog_cleared=lambda: None,
    )
    payload = json.dumps({"hook_event_name": "SessionEnd", "session_id": "orphaned-session"})
    try:
        frame = _hand_built_frame(payload, ppid=1, ppid_start=1788982000.5)
        assert _serve_one_connection(service, frame) == b"accepted\n"
        assert processed.wait(1.0)
        assert service.wait_idle(timeout_seconds=1.0)

        assert len(seen) == 1
        assert seen[0].ppid is None and seen[0].ppid_start is None
        assert seen[0].payload_text == payload
        snapshot = service.snapshot()
        assert snapshot.accepted == 1
        assert snapshot.refused_invalid == 0
        assert not rejection_path.exists()
    finally:
        assert service.close(timeout_seconds=1.0)


def test_a_peer_cannot_aim_the_app_owned_processor_at_a_file_outside_the_state_directory(
    tmp_path: Path, monkeypatch
) -> None:
    """The wire names a log path. Anything but a log directly in the state
    directory is a file some other tool owns, and the hook line, the chmod
    and the compaction that follow would land on it."""
    from jrbar import hook
    from jrbar.hook_ingress import AppOwnedHookIngressProcessor

    state = tmp_path / "state"
    state.mkdir()
    seen: list[Path] = []
    monkeypatch.setattr(
        hook,
        "process_hook_payload",
        lambda provider, log_path, payload, **kwargs: seen.append(Path(log_path)),
    )
    processor = AppOwnedHookIngressProcessor(lambda _hint: None, confine_to=state)

    for requested in (
        tmp_path / "victim" / "notes.txt",
        state / ".." / "victim" / "notes.txt",
        state / "sub" / "claude.jsonl",
        state / "claude.txt",
        Path("/etc/hosts"),
    ):
        processor(HookIngressRequest("claude", str(requested), "{}"))
    processor(HookIngressRequest("claude", str(state / "claude.jsonl"), "{}"))
    processor(HookIngressRequest("codex", str(state / "codex.jsonl"), "{}"))

    managed = state / "claude.jsonl"
    assert seen == [managed] * 5 + [managed, state / "codex.jsonl"]


def test_a_cut_short_frame_wakes_the_spool_drain(tmp_path: Path) -> None:
    """A hook that ran out of time mid-send queues its event on disk. The
    daemon drains the queue at once instead of at the next 30 s pass, so the
    lights do not trail a large tool call. A frame refused for any other
    reason was never queued and wakes nothing."""
    woken: list[str] = []
    service = HookIngressService(
        process=lambda _request_value: None,
        rejection_path=tmp_path / "rejections.jsonl",
        peer_uid_reader=lambda _connection: os.geteuid(),
        backlog_cleared=lambda: woken.append("drain"),
    )
    try:
        whole = encode_hook_ingress_request(_request("x" * 2000))
        assert _serve_one_connection(service, whole + b"x") == b"refused_invalid\n"
        assert woken == []
        assert _serve_one_connection(service, whole[:1024]) == b"refused_invalid\n"
        assert woken == ["drain"]
    finally:
        assert service.close(timeout_seconds=1.0)


def test_a_permission_request_leaves_its_preview_on_the_way_in(monkeypatch: pytest.MonkeyPatch) -> None:
    from jrbar import answer_decisions

    previews = answer_decisions.AskPreviews()
    monkeypatch.setattr(answer_decisions, "_DEFAULT_PREVIEWS", previews)
    payload = json.dumps({"hook_event_name": "PermissionRequest", "session_id": "synthetic", "tool_name": "Bash",
                          "tool_input": {"command": "echo synthetic"}})
    with tempfile.TemporaryDirectory(prefix="jrbar-hi-", dir="/tmp") as directory:
        socket_path = Path(directory) / "hook-ingress.sock"
        service = HookIngressService(process=lambda _request: None, socket_path=socket_path)
        service.start()
        try:
            request = HookIngressRequest("claude", "/tmp/state/claude.jsonl", payload)
            submit_hook_ingress(request, socket_path=socket_path, timeout_seconds=1.0)
        finally:
            assert service.close(timeout_seconds=10.0)
    request_id = answer_decisions.permission_facts("claude", payload).request_id
    assert previews.lookup("claude", request_id)[0] == "echo synthetic"
