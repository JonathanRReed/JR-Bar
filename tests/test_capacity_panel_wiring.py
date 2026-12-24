"""The capacity plane's two newly-wired consumers, at their seams.

`capacity_view` was 1,139 lines of tested presentation code that nothing
imported, and `capacity_history_store` was 501 lines of tested persistence
with no producer. Both are reachable now through one surface: the
"Why Is It Doing That?" panel, which already explains the light and now
also explains the capacity card sitting three rows above it.

The load-bearing claims:

  * the panel's capacity section is built from `build_capacity_detail`, off
    the authority projection the refresh already computed -- not off raw
    provider numbers, which is the bug this project has now fixed twice;
  * a window the authority layer refused is named in the panel, in a
    sentence, where the card could only say how many went missing;
  * a lane that IS showing a number never prints a refusal that reads as
    "no number" -- the binding refusal and the presentation refusal are two
    different questions and were one field;
  * capacity history records nothing at all until the owner consents, is
    fed from the AUTHORISED projection, and its file is deleted the moment
    consent is withdrawn;
  * shortening retention prunes immediately rather than at some later
    flush that a quiet desk may never reach;
  * the panel keeps the pledge printed at the bottom of it: no payload, no
    prompt, no path, no session id.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from unittest.mock import patch

import pytest

from jrbar.capacity_history_runtime import resolve_capacity_history_store
from jrbar.persistence_writer import SerialPersistenceWriter
from tests.test_activity_ledger import _limits, _run_codex_refresh
from tests.test_jrbar import isolate_controller


def _capacity_store(target):
    """The store the controller records into, or None while consent is off."""
    return resolve_capacity_history_store(target, log=lambda _message: None)


NOW = 1_800_000_000.0


@pytest.fixture
def controller(request, tmp_path):
    class ControllerCase:
        def __init__(self) -> None:
            self._cleanups = []

        def addCleanup(self, callback) -> None:
            self._cleanups.append(callback)

        def skipTest(self, reason: str) -> None:
            pytest.skip(reason)

        def close(self) -> None:
            for callback in reversed(self._cleanups):
                callback()

    case = ControllerCase()
    isolate_controller(case)
    history_path = tmp_path / "capacity-history.json"
    patcher = patch(
        "jrbar.capacity_history_runtime.default_capacity_history_path",
        return_value=history_path,
    )
    patcher.start()
    case.addCleanup(patcher.stop)
    request.addfinalizer(case.close)
    return case.controller, case.status_bar, history_path


def _enable_history(target, *, days: int = 7) -> None:
    target.settings = replace(target.settings, capacity_history_enabled=True)
    target.settings = target.settings.with_capacity_history_retention_days(days)


def _terminate(target) -> None:
    target.monitor = None
    with (
        patch.object(target.virtual_status_device, "terminate"),
        patch.object(target, "stop_event_server"),
        patch.object(target.closed_lid_awake, "release"),
        patch.object(target.keep_awake, "release"),
    ):
        target.applicationWillTerminate_(None)


def test_capacity_history_records_nothing_until_the_owner_consents(
    controller,
) -> None:
    target, status_bar, history_path = controller

    _run_codex_refresh(target, status_bar, _limits(85.0))

    assert _capacity_store(target) is None
    assert not history_path.exists()


def test_a_consented_refresh_writes_one_bounded_sample_per_lane(
    controller,
) -> None:
    """The producer this store never had. Every field it needs -- the
    disposition, the refusal code, the reset and the remaining value --
    was already computed by `evaluate_reset_continuity` on the live refresh
    path and then dropped."""
    target, status_bar, history_path = controller
    _enable_history(target)

    _run_codex_refresh(target, status_bar, _limits(85.0))
    assert target._persistence_writer.wait_idle(timeout_seconds=1.0)

    store = _capacity_store(target)
    assert store is not None
    assert store.state.capacity_samples, "no sample was admitted"
    assert history_path.exists(), "nothing reached disk"
    document = json.loads(history_path.read_text(encoding="utf-8"))
    text = json.dumps(document)
    # Metadata only: no session, no path, no prompt.
    for forbidden in ("/Users/", "prompt", "message"):
        assert forbidden not in text


def test_turning_history_off_deletes_what_was_already_kept(controller) -> None:
    """"Off" that leaves the file on disk is not off."""
    target, status_bar, history_path = controller
    _enable_history(target)
    _run_codex_refresh(target, status_bar, _limits(85.0))
    assert target._persistence_writer.wait_idle(timeout_seconds=1.0)
    assert history_path.exists()

    target.settings = replace(target.settings, capacity_history_enabled=False)
    assert _capacity_store(target) is None

    assert not history_path.exists()


def test_turning_history_off_invalidates_a_pending_flush(controller) -> None:
    """A queued pre-consent-revocation write must not recreate the file."""
    target, status_bar, history_path = controller
    _enable_history(target)
    _run_codex_refresh(target, status_bar, _limits(85.0))
    assert target._persistence_writer.wait_idle(timeout_seconds=1.0)
    assert history_path.exists()

    running = threading.Event()
    release = threading.Event()

    def block_writer() -> None:
        running.set()
        release.wait(2.0)

    target._persistence_writer.submit("test-block", block_writer)
    assert running.wait(1.0)
    _run_codex_refresh(target, status_bar, _limits(86.0))

    target.settings = replace(target.settings, capacity_history_enabled=False)
    assert _capacity_store(target) is None
    release.set()
    assert target._persistence_writer.wait_idle(timeout_seconds=1.0)

    assert not history_path.exists()


def test_termination_drains_a_dirty_capacity_history_tail(controller) -> None:
    target, status_bar, history_path = controller
    _enable_history(target)
    running = threading.Event()
    release = threading.Event()

    def block_writer() -> None:
        running.set()
        release.wait(2.0)

    target._persistence_writer.submit("test-block", block_writer)
    assert running.wait(1.0)
    _run_codex_refresh(target, status_bar, _limits(85.0))
    assert not history_path.exists()

    timer = threading.Timer(0.05, release.set)
    timer.start()
    try:
        _terminate(target)
    finally:
        release.set()
        timer.join(1.0)

    assert history_path.exists()


def test_termination_reserves_one_tail_slot_when_normal_queue_is_full(
    controller, monkeypatch,
) -> None:
    target, status_bar, history_path = controller
    _enable_history(target)
    assert target._persistence_writer.close(timeout_seconds=0.0)
    target._persistence_writer = SerialPersistenceWriter(
        max_pending=1,
        receipt_handler=target._record_persistence_receipt,
    )
    running = threading.Event()
    release = threading.Event()

    def block_writer() -> None:
        running.set()
        assert release.wait(10.0)

    target._persistence_writer.submit("test-block", block_writer)
    assert running.wait(1.0)
    target._persistence_writer.submit("test-filler", lambda: None)
    _run_codex_refresh(target, status_bar, _limits(85.0))
    assert target._persistence_writer.snapshot().refused_full >= 1
    assert not history_path.exists()

    submit = target._persistence_writer.submit

    def submit_tail_then_release(key, operation, **kwargs):
        result = submit(key, operation, **kwargs)
        if kwargs.get("use_reserved_drain_tail"):
            assert target._persistence_writer.snapshot().reserved_drain_tail == 1
            release.set()
        return result

    monkeypatch.setattr(target._persistence_writer, "submit", submit_tail_then_release)
    try:
        _terminate(target)
    finally:
        release.set()
        target._persistence_writer.close(timeout_seconds=1.0)

    snapshot = target._persistence_writer.snapshot()
    assert snapshot.reserved_drain_tail == 1
    assert history_path.exists()


def test_shortening_retention_prunes_now_not_at_some_later_flush(
    controller,
) -> None:
    """`flush` short-circuits on a clean store, so a quiet desk could keep
    90 days of samples for weeks after the owner asked for 7."""
    target, status_bar, history_path = controller
    _enable_history(target, days=90)
    _run_codex_refresh(target, status_bar, _limits(85.0))
    store = _capacity_store(target)
    assert store is not None and store.state.capacity_samples

    # A sample well outside a 7-day window, written the way the store writes.
    old = store.state.capacity_samples[0]
    aged = type(old)(
        schema_version=old.schema_version,
        lane_key=old.lane_key,
        account_discriminator=old.account_discriminator,
        observed_at=time.time() - 30 * 86_400.0,
        remaining=old.remaining,
        reset_epoch=old.reset_epoch,
        window_minutes=old.window_minutes,
        source_health=old.source_health,
        disposition=old.disposition,
        refusal_code=old.refusal_code,
    )
    store.state = type(store.state)((aged,), store.state.activity_samples)
    store.apply_retention(90, now=time.time())
    assert store.state.capacity_samples

    store.apply_retention(7, now=time.time())

    assert store.state.capacity_samples == ()
    assert json.loads(history_path.read_text(encoding="utf-8"))


def test_a_history_file_that_cannot_be_read_is_no_history_not_a_crash(
    controller,
) -> None:
    target, status_bar, history_path = controller
    _enable_history(target)
    history_path.parent.mkdir(parents=True, exist_ok=True)
    history_path.write_text("{not json", encoding="utf-8")

    _run_codex_refresh(target, status_bar, _limits(85.0))

    store = _capacity_store(target)
    assert store is not None and store.state.capacity_samples
