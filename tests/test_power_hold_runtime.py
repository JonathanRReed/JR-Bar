from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from jrbar.keep_awake import KeepAwakeController
from jrbar.lid_sleep import ClosedLidAwakeController
from jrbar.models import AgentMode
from jrbar.settings import (
    CLOSED_LID_AWAKE_AGENTS,
    CLOSED_LID_AWAKE_ALWAYS,
    CLOSED_LID_AWAKE_NEVER,
    AgentMonitorSettings,
)
from tests.test_core_runtime import headless  # noqa: F401


class _Process:
    def __init__(self, command: list[str]) -> None:
        self.command = tuple(command)
        self.terminated = False
        self.killed = False

    def poll(self):
        return 0 if self.terminated or self.killed else None

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout=None) -> int:
        return 0

    def kill(self) -> None:
        self.killed = True


class _Factory:
    def __init__(self) -> None:
        self.processes: list[_Process] = []

    def __call__(self, command, **_kwargs) -> _Process:
        process = _Process(list(command))
        self.processes.append(process)
        return process


def _caffeinate_processes(factory: _Factory) -> list[_Process]:
    return [
        process
        for process in factory.processes
        if process.command and process.command[0] == "/usr/bin/caffeinate"
    ]


def test_daemon_power_policies_share_one_bounded_child(headless) -> None:  # noqa: F811
    controller = headless
    ordinary = controller.keep_awake
    lid = controller.closed_lid_awake
    factory = _Factory()
    ordinary.process_factory = lid.process_factory = factory
    lid.set_use_system_disable(False)

    assert ordinary.update(AgentMode.WORKING)
    assert lid.update(CLOSED_LID_AWAKE_ALWAYS, agents_active=False)
    child, = _caffeinate_processes(factory)
    assert child.command[1:4] == ("-ims", "-t", "1800")
    assert child.command[4] == "-w"

    # Either owner can go away. An unchanged command keeps the child.
    ordinary.release()
    assert not ordinary.process_running()
    assert lid.process is child and lid.process_running()
    assert ordinary.update(AgentMode.WORKING)
    assert not lid.update(CLOSED_LID_AWAKE_NEVER, agents_active=False)
    assert ordinary.process is child and ordinary.process_running()

    # A display demand owns the extra assertion only until it ends.
    lid.set_keep_display_awake(True)
    assert lid.update(CLOSED_LID_AWAKE_ALWAYS, agents_active=False)
    display = _caffeinate_processes(factory)[-1]
    assert child.terminated and display.command[1] == "-dims"
    assert not lid.update(CLOSED_LID_AWAKE_NEVER, agents_active=False)
    computer = _caffeinate_processes(factory)[-1]
    assert display.terminated and computer.command[1] == "-ims"

    # The system timeout keeps its old meaning. One update renews both holds.
    assert lid.update(CLOSED_LID_AWAKE_ALWAYS, agents_active=False)
    computer.terminated = True
    assert ordinary.update(AgentMode.WORKING)
    assert lid.update(CLOSED_LID_AWAKE_ALWAYS, agents_active=False)
    assert ordinary.process is lid.process is _caffeinate_processes(factory)[-1]
    assert sum(process.poll() is None for process in _caffeinate_processes(factory)) == 1
    ordinary.release()
    lid.release()
    assert all(process.poll() is not None for process in _caffeinate_processes(factory))


def test_live_agent_hold_replaces_only_the_stale_caffeinate_child() -> None:
    factory = _Factory()
    controller = KeepAwakeController(
        process_factory=factory,
        watch_current_process=False,
    )
    assert controller.update(AgentMode.WORKING)
    first = factory.processes[-1]
    assert first.command == ("/usr/bin/caffeinate", "-ims", "-t", "1800")

    controller.set_keep_display_awake(True)

    assert first.terminated is True
    assert len(factory.processes) == 2
    assert factory.processes[-1].command == (
        "/usr/bin/caffeinate",
        "-dims",
        "-t",
        "1800",
    )
    assert controller.process is factory.processes[-1]


def test_closed_lid_display_change_preserves_helper_and_watchdog__and_1_more(tmp_path: Path,) -> None:
    # --- scenario: closed_lid_display_change_preserves_helper_and_watchdog
    factory = _Factory()
    system_disable_calls: list[bool] = []
    controller = ClosedLidAwakeController(
        process_factory=factory,
        sleep_disabled_reader=lambda: False,
        sleep_disabled_setter=system_disable_calls.append,
        watch_current_process=False,
        use_system_disable=True,
        renewal_path=tmp_path / "renewal",
    )
    assert controller.update(CLOSED_LID_AWAKE_ALWAYS, agents_active=False)
    watchdog = factory.processes[0]
    first = _caffeinate_processes(factory)[0]
    assert first.command[:2] == ("/usr/bin/caffeinate", "-ims")
    assert system_disable_calls == [True]
    assert controller.changed_system_disable is True

    controller.set_keep_display_awake(True)

    caffeinate = _caffeinate_processes(factory)
    assert first.terminated is True
    assert len(caffeinate) == 2
    assert caffeinate[-1].command[:2] == ("/usr/bin/caffeinate", "-dims")
    assert watchdog.terminated is False
    assert controller.watchdog_process is watchdog
    assert controller.renewal_path.is_file()
    assert controller.changed_system_disable is True
    assert controller.last_requested is True
    assert system_disable_calls == [True]

    # --- scenario: disabling_ordinary_agent_hold_does_not_disable_closed_lid_policy
    ordinary = KeepAwakeController(
        process_factory=_Factory(),
        watch_current_process=False,
    )
    ordinary.set_enabled(False)
    assert not ordinary.update(AgentMode.WORKING)
    assert ordinary.holding_requested is True

    closed = ClosedLidAwakeController(
        process_factory=_Factory(),
        watch_current_process=False,
        renewal_path=tmp_path / "renewal",
    )
    assert closed.update(
        CLOSED_LID_AWAKE_AGENTS,
        agents_active=ordinary.holding_requested,
    )
    assert closed.last_policy == CLOSED_LID_AWAKE_AGENTS



def test_battery_release_does_not_rewrite_display_choice__and_1_more() -> None:
    # --- scenario: battery_release_does_not_rewrite_display_choice
    factory = _Factory()
    controller = KeepAwakeController(
        process_factory=factory,
        watch_current_process=False,
    )
    controller.set_keep_display_awake(True)

    assert not controller.update(
        AgentMode.WORKING,
        on_battery=True,
        hold_on_battery=False,
    )
    assert controller.keep_display_awake is True
    assert controller.process is None

    assert controller.update(
        AgentMode.WORKING,
        on_battery=False,
        hold_on_battery=False,
    )
    assert factory.processes[-1].command == (
        "/usr/bin/caffeinate",
        "-dims",
        "-t",
        "1800",
    )

    # --- scenario: status_controller_reads_agent_and_display_choices_each_sync
    from jrbar import status_bar

    calls: list[tuple[str, object]] = []

    class OrdinaryHold:
        last_error = None
        last_status_error = None
        holding_requested = False

        @staticmethod
        def process_running() -> bool:
            return False

        @staticmethod
        def set_enabled(value: bool) -> None:
            calls.append(("agent", value))

        @staticmethod
        def set_keep_display_awake(value: bool) -> None:
            calls.append(("display", value))

        @staticmethod
        def set_grace_seconds(value: float) -> None:
            calls.append(("grace", value))

        @staticmethod
        def update(mode: AgentMode, **_kwargs) -> bool:
            calls.append(("mode", mode))
            return False

    settings = replace(
        AgentMonitorSettings(),
        agent_keep_awake_enabled=False,
        keep_display_awake=True,
    )
    target = SimpleNamespace(
        keep_awake=OrdinaryHold(),
        closed_lid_awake=SimpleNamespace(
            set_keep_display_awake=lambda value: calls.append(("closed-display", value))
        ),
        settings=settings,
        _production_battery_observation=None,
        last_keep_awake_error=None,
        sync_closed_lid_awake=lambda: None,
        leds_enabled=False,
    )

    status_bar.StatusBarController.sync_keep_awake(target, AgentMode.WORKING)

    assert ("agent", False) in calls
    assert ("display", True) in calls
    assert ("closed-display", True) in calls

