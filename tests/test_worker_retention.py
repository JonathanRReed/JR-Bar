from __future__ import annotations

import threading
import weakref
from types import SimpleNamespace

import pytest

from jrbar import core_server, daemon_loop
from jrbar.hook_ingress import HookIngressService
from jrbar.hook_ingress_protocol import HookIngressRequest
from jrbar.persistence_writer import SerialPersistenceWriter
from jrbar.runtime_scheduler import LatestWinsWorker, RuntimeWorkCommand, RuntimeWorkerDomain
from jrbar.webhook_delivery import WebhookDeliveryService


class Value(list):
    pass


def observe_wait(monkeypatch, condition):
    idle = threading.Event()
    wait = condition.wait

    def observed(timeout=None):
        idle.set()
        return wait(timeout)

    monkeypatch.setattr(condition, "wait", observed)
    return idle


@pytest.mark.parametrize("kind", ["runtime", "persistence", "ingress"])
def test_worker_releases_delivered_result_before_waiting(monkeypatch, tmp_path, kind):
    results = []

    def run(*_):
        value = Value()
        results.append(weakref.ref(value))
        return value

    if kind == "runtime":
        worker = LatestWinsWorker(
            RuntimeWorkerDomain.HARDWARE_WRITE, executor=run, result_handler=lambda *_: None,
            dispatch_main=lambda drain: drain(), monotonic=lambda: 1,
        )
        command = RuntimeWorkCommand(RuntimeWorkerDomain.HARDWARE_WRITE, "fixture", 1, 10, None)
        arguments = (command,)
    elif kind == "persistence":
        worker = SerialPersistenceWriter()
        arguments = ("fixture", run)
    else:
        worker = HookIngressService(process=run, socket_path=tmp_path / "hooks.sock")
        request = HookIngressRequest("claude", str(tmp_path / "claude.jsonl"), '{"session_id":"fixture"}')
        arguments = (request,)

    idle = observe_wait(monkeypatch, worker._condition)
    try:
        worker.submit(*arguments)
        assert idle.wait(5)
        assert len(results) == 1 and results[0]() is None
    finally:
        worker.close(timeout_seconds=5)


@pytest.mark.parametrize("kind", ["frame", "command", "scan"])
def test_core_worker_releases_delivered_objects_before_waiting(monkeypatch, kind):
    value = Value()
    ref = weakref.ref(value)
    server = core_server.CoreServer(dispatch=lambda *_: {}, initial_documents=lambda: [])
    server._running = True
    if kind == "frame":
        condition = server._flush_condition
        server.publish_state({"synthetic": value})
        run = server._flush_loop
    else:
        condition = server._slow_condition
        lane = core_server._SCAN_LANE
        if kind == "command":
            server._slow_queues[lane].append((SimpleNamespace(alive=True), "test", "report", {"synthetic": value}))
            monkeypatch.setattr(server, "_send_reply", lambda *_: None)
        else:
            server._background_scan = lambda held=value: len(held)

        def run():
            server._slow_lane_loop(server._slow_generation, lane)

    idle = observe_wait(monkeypatch, condition)
    thread = threading.Thread(target=run, daemon=True)
    del value
    thread.start()
    try:
        assert idle.wait(5)
        assert ref() is None
    finally:
        with condition:
            server._running = False
            condition.notify_all()
        thread.join(timeout=5)


@pytest.mark.parametrize("source", ["post", "timer"])
def test_daemon_loop_releases_completed_callback_before_waiting(monkeypatch, source):
    loop = daemon_loop.DaemonLoop()
    loop.delegate = SimpleNamespace(applicationDidFinishLaunching_=lambda _: None,
                                    applicationWillTerminate_=lambda _: None, use_=lambda _: None)
    idle = observe_wait(monkeypatch, loop.condition)
    value = Value()
    ref = weakref.ref(value)
    if source == "post":
        loop.post(lambda held=value: len(held))
    else:
        timer = daemon_loop.Timer(0, loop.delegate, "use:", value, False)
        loop.add_timer(timer)
        del timer
    del value
    thread = threading.Thread(target=loop.run, daemon=True)
    thread.start()
    try:
        assert idle.wait(5)
        assert ref() is None
    finally:
        loop.terminate_(None)
        thread.join(timeout=5)


def test_webhook_worker_releases_callback_when_idle(monkeypatch):
    service = WebhookDeliveryService()
    idle = observe_wait(monkeypatch, service._condition)
    owner = Value()
    ref = weakref.ref(owner)
    try:
        # Decline the job before endpoint validation or delivery.
        assert service.submit("https://example.invalid/", {}, authorize=lambda: False,
                              callback=lambda _, held=owner: len(held)) is None
        del owner
        assert idle.wait(5)
        assert ref() is None
    finally:
        service.close()
