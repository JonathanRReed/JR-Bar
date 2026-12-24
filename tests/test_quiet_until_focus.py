"""Quiet that ends with a Focus: every way it can end, and that it always does."""
from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from jrbar import core_power, core_runtime, focus_sync
from jrbar.core_projection import focus_document
from jrbar.dnd_controller import DndController
from jrbar.dnd_policy import DndMode, DndOverride, DndSource, parse_dnd_settings, serialize_dnd_settings
from jrbar.focus_hold import FOCUS_HOLD_SECONDS, FOCUS_UNREADABLE_SECONDS
from jrbar.focus_status import FocusActivity, FocusAuthorization, FocusStatusObservation
from jrbar.settings import AgentMonitorSettings, SettingsWriteRefusedError
from tests.test_core_runtime import headless  # noqa: F401
from tests.test_dnd_controller import NOW, UTC, _FocusClient, _TimerFactory

SLEEP, WORK, HOUR = "com.example.focus.sleep", "com.example.focus.work", 3600.0
BLOCKED = "blocked"


class Mac:
    """A clock, the Focuses that are on, and a daemon that can restart."""

    def __init__(self, *, names: bool = True, follow: bool = False, on=(), **settings) -> None:
        self.now, self.on, self.over = NOW, on, set()
        self.settings = AgentMonitorSettings(
            focus_named_rules_enabled=names, focus_sync_enabled=follow, **settings
        )
        self.refuse_saves = False
        self.public = _FocusClient()
        self.app_says: bool | None = None
        self.restart()

    def restart(self) -> None:
        self.daemon = DndController(
            settings_getter=lambda: self.settings,
            settings_setter=lambda candidate: setattr(self, "settings", candidate),
            settings_saver=self._save,
            focus_client=self.public,
            named_focus_reader=self._active,
            focus_over_reader=lambda focus, _since: bool(self.over) if focus is None else focus in self.over,
            observes_focus=lambda: self.settings.focus_sync_enabled,
            wall_clock=lambda: self.now,
            timezone_getter=lambda _now: UTC,
            timer_factory=_TimerFactory(),
            recovery_timer_factory=_TimerFactory(),
            on_projection=lambda _projection: None,
        )
        self.daemon._presence = SimpleNamespace(
            focus_hint=lambda _now: self.app_says, away=lambda _now: False,
            call_active=lambda _now: False, meeting_active=lambda _now: False,
        )
        self.daemon.start()

    def _save(self, _candidate) -> None:
        if self.refuse_saves:
            raise SettingsWriteRefusedError("refused")

    def _active(self):
        if self.on == BLOCKED:
            raise focus_sync.FocusSyncUnavailableError("no access")
        return list(self.on)

    def step(self, seconds: float = 15.0, **changes) -> None:
        for key, value in changes.items():
            setattr(self, key, value)
        self.now += seconds
        self.daemon.refresh()

    @property
    def quiet(self) -> bool:
        return DndSource.MANUAL in self.daemon.projection.active_sources


# Each path: the Focuses on at the start, then (seconds, changes, still quiet?).
PATHS = {
    "on, then off": ((SLEEP,), [(HOUR, {}, True), (15, {"on": ()}, False)]),
    "not on yet, then on, then off": (
        (), [(HOUR, {}, True), (15, {"on": (SLEEP,)}, True), (HOUR, {}, True), (15, {"on": ()}, False)]),
    "another Focus first": ((WORK,), [(15, {"on": ()}, True), (15, {"on": (SLEEP,)}, True), (15, {"on": ()}, False)]),
    "straight to another Focus": ((SLEEP,), [(15, {"on": (WORK,)}, False)]),
    "never starts": ((), [(FOCUS_HOLD_SECONDS - 60, {}, True), (61, {}, False)]),
    "never ends": ((SLEEP,), [(FOCUS_HOLD_SECONDS - 60, {}, True), (61, {}, False)]),
    "starts late and gets its own twelve hours": (
        (), [(11 * HOUR, {"on": (SLEEP,)}, True), (8 * HOUR, {}, True), (15, {"on": ()}, False)]),
    "deleted while waiting": ((), [(15, {}, True), (15, {"over": {SLEEP}}, False)]),
    "deleted while on": ((SLEEP,), [(15, {"on": (), "over": {SLEEP}}, False)]),
    "ended while the Mac slept": ((SLEEP,), [(8 * HOUR, {"on": ()}, False)]),
    "came and went while the Mac slept": ((), [(8 * HOUR, {"over": {SLEEP}}, False)]),
    "access lost": (
        (SLEEP,), [(15, {"on": BLOCKED}, True), (FOCUS_UNREADABLE_SECONDS - 1, {}, True), (1, {}, False)]),
    "a passing read error": ((SLEEP,), [(15, {"on": BLOCKED}, True), (15, {"on": (SLEEP,)}, True), (300, {}, True)]),
}


@pytest.mark.parametrize("restarts", [False, True], ids=["running", "restarted at every step"])
@pytest.mark.parametrize("path", PATHS)
def test_quiet_follows_its_focus_and_always_ends(path: str, restarts: bool) -> None:
    on, steps = PATHS[path]
    if restarts and path == "access lost":
        pytest.skip("the two minutes start again with the daemon")
    mac = Mac(on=on)
    assert mac.daemon.quiet_until_focus(DndMode.DARK, SLEEP, "Sleep").applied
    assert mac.quiet and mac.daemon.projection.lights_off
    for seconds, changes, still_quiet in steps:
        for key, value in changes.items():
            setattr(mac, key, value)
        if restarts:
            mac.now += seconds
            mac.settings = _through_disk(mac.settings)
            mac.restart()
        else:
            mac.step(seconds)
        assert mac.quiet is still_quiet, (path, seconds, changes)
    if not still_quiet:
        assert mac.daemon.focus_hold is None
        mac.step(on=(SLEEP,), over=set())
        assert not mac.quiet, "an ended quiet never comes back"


def _through_disk(settings: AgentMonitorSettings) -> AgentMonitorSettings:
    parsed = parse_dnd_settings(json.loads(json.dumps(serialize_dnd_settings(settings.dnd_settings()))))
    assert parsed.refusals == ()
    return settings.with_dnd_override(parsed.override)


@pytest.mark.parametrize("reader", ["names", "app", "public"])
def test_any_focus_ends_when_none_is_on(reader: str) -> None:
    mac = Mac(names=reader == "names")

    def focus(on: bool) -> None:
        if reader == "names":
            mac.on = (WORK,) if on else ()
        elif reader == "app":
            mac.app_says = on
        else:
            mac.public.observation = FocusStatusObservation(
                FocusAuthorization.AUTHORIZED, FocusActivity.ACTIVE if on else FocusActivity.INACTIVE)

    focus(False)
    mac.daemon.quiet_until_focus(DndMode.DARK, "any", None)
    mac.step()
    assert mac.quiet and not mac.daemon.focus_hold.focus_started
    focus(True)
    mac.step()
    assert mac.quiet and mac.daemon.focus_hold.focus_started
    focus(False)
    mac.step()
    assert not mac.quiet


def test_quiet_ends_even_when_the_settings_file_refuses_the_change() -> None:
    mac = Mac(on=(SLEEP,))
    mac.daemon.quiet_until_focus(DndMode.DARK, SLEEP, "Sleep")
    mac.refuse_saves = True
    mac.step(on=())
    assert not mac.quiet and mac.daemon.focus_hold is None
    mac.step()
    assert not mac.quiet


def test_another_quiet_survives_and_turning_off_is_one_step() -> None:
    mac = Mac(on=(SLEEP,), follow=True, dnd_schedule_enabled=True,
              dnd_schedule_start_minutes=0, dnd_schedule_end_minutes=23 * 60 + 59)
    mac.daemon.quiet_until_focus(DndMode.DARK, SLEEP, "Sleep")
    mac.step(on=())
    assert not mac.quiet
    assert DndSource.SCHEDULE in mac.daemon.projection.active_sources
    mac.daemon.quiet_until_focus(DndMode.DARK, SLEEP, "Sleep")
    mac.daemon.set_override(None)
    mac.step(on=(SLEEP,))
    assert not mac.quiet


def test_a_timed_quiet_ignores_every_focus() -> None:
    mac = Mac(on=(SLEEP,))
    mac.daemon.set_override(DndOverride.for_mode(DndMode.DARK, created_epoch=NOW, until_epoch=NOW + HOUR))
    mac.step(on=(), over={SLEEP})
    assert mac.quiet


def test_names_that_are_not_allowed_are_never_read() -> None:
    mac = Mac(names=False, on=(SLEEP,))
    mac._active = pytest.fail
    mac.restart()
    mac.daemon.quiet_until_focus(DndMode.DARK, "any", None)
    assert mac.daemon.focus_hold is not None


def _focus_files(tmp_path, monkeypatch, *, ended=(), modes=((SLEEP, "Sleep"), (WORK, "Work"))) -> None:
    assertions, roster = tmp_path / "Assertions.json", tmp_path / "ModeConfigurations.json"
    assertions.write_text(json.dumps({"data": [{"storeInvalidationRecords": [
        {"invalidationDateTimestamp": at - 978_307_200.0,
         "invalidationAssertion": {"assertionDetails": {"assertionDetailsModeIdentifier": focus}}}
        for focus, at in ended]}]}))
    roster.write_text(json.dumps({"data": [{"modeConfigurations": {
        focus: {"mode": {"modeIdentifier": focus, "name": name}} for focus, name in modes}}]}))
    monkeypatch.setattr(focus_sync, "ASSERTIONS_PATH", assertions)
    monkeypatch.setattr(focus_sync, "MODE_CONFIGURATIONS_PATH", roster)


def test_a_focus_is_over_once_it_ended_later_or_was_deleted(tmp_path, monkeypatch) -> None:
    _focus_files(tmp_path, monkeypatch, ended=((SLEEP, NOW + 60),))
    assert focus_sync.focus_is_over(SLEEP, NOW)
    assert focus_sync.focus_is_over(None, NOW)
    assert not focus_sync.focus_is_over(SLEEP, NOW + 61)
    assert not focus_sync.focus_is_over(WORK, NOW)
    assert focus_sync.focus_is_over("com.example.focus.gone", NOW)


class _Core(SimpleNamespace):
    def _finish_dnd_change(self, result, *, success_message):
        self.message = success_message
        return result.applied

    def _core_publish_state(self):
        pass


def test_the_command_takes_a_name_and_the_state_says_what_it_waits_for(tmp_path, monkeypatch) -> None:
    _focus_files(tmp_path, monkeypatch)
    mac = Mac()
    core = _Core(dnd_controller=mac.daemon, settings=mac.settings)
    reply = core_runtime._cmd_quiet(core, {"mode": "dark", "until_focus": "work"})
    assert reply == {"until": NOW + FOCUS_HOLD_SECONDS, "mode": "dark",
                     "until_focus": {"id": WORK, "name": "Work", "started": False}}
    assert core.message == "Quiet until Work ends."
    document = focus_document(mac.daemon.projection, override_until=mac.settings.dnd_override_until_epoch,
                              until_focus=mac.daemon.focus_hold)
    assert document["until_focus"] == reply["until_focus"]
    assert document["until"] == reply["until"]
    assert focus_document(mac.daemon.projection)["until_focus"] is None


@pytest.mark.parametrize("wanted, names, code", [
    ("Reading", True, "not_found"), ("Work", False, "unsupported"), (7, True, "invalid_args"), ("", True, "invalid_args"),
])
def test_a_focus_it_cannot_find_changes_nothing(tmp_path, monkeypatch, wanted, names, code) -> None:
    _focus_files(tmp_path, monkeypatch)
    mac = Mac(names=names)
    core = _Core(dnd_controller=mac.daemon, settings=mac.settings)
    with pytest.raises(core_runtime.CommandError) as refused:
        core_runtime._cmd_quiet(core, {"mode": "dark", "until_focus": wanted})
    assert refused.value.code == code
    assert not mac.quiet


def test_the_focus_files_are_watched_only_while_a_quiet_waits_on_one(
    headless, tmp_path, monkeypatch,  # noqa: F811
) -> None:
    """A change to the files moves quiet on at once, not on the next refresh."""
    from jrbar import settings_watch

    _focus_files(tmp_path, monkeypatch)
    on: list[str] = [SLEEP]
    watchers: list = []

    class Watcher:
        def __init__(self, paths, on_change) -> None:
            self.paths, self.on_change, self.closed = paths, on_change, False
            watchers.append(self)

        def changed(self) -> bool:
            return True

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(settings_watch, "SettingsWatcher", Watcher)
    dnd = headless.dnd_controller
    dnd._timer_factory = lambda _delay, _callback: SimpleNamespace(start=lambda: None, cancel=lambda: None)
    dnd._named_focus_reader = lambda: list(on)
    headless.performSelectorOnMainThread_withObject_waitUntilDone_ = (
        lambda selector, payload, _wait: getattr(headless, selector.replace(":", "_"))(payload)
    )
    headless.settings = replace(headless.settings, focus_named_rules_enabled=True)
    dnd.start()
    assert watchers == []
    core_runtime._cmd_quiet(headless, {"mode": "dark", "until_focus": "Sleep"})
    assert [watcher.paths for watcher in watchers] == [
        (focus_sync.ASSERTIONS_PATH, focus_sync.MODE_CONFIGURATIONS_PATH)
    ]
    on.clear()
    watchers[0].on_change()
    assert dnd.focus_hold is None and not dnd.projection.lights_off
    assert watchers[0].closed and len(watchers) == 1


@pytest.mark.parametrize("waiting", [True, False])
def test_the_apps_focus_reading_is_kept_while_a_quiet_waits_on_it(waiting: bool) -> None:
    """With Follow Focus and presence off, the reading is still this quiet's."""
    from jrbar.presence import PresenceFacts

    seen: list = []
    controller = SimpleNamespace(
        settings=SimpleNamespace(presence_enabled=False, focus_sync_enabled=False),
        dnd_controller=SimpleNamespace(set_presence=seen.append, focus_hold=object() if waiting else None),
    )
    core_power._apply_presence(controller, PresenceFacts(received_at=0.0, focus=True))
    assert [facts.focus for facts in seen if facts] == ([True] if waiting else [])
