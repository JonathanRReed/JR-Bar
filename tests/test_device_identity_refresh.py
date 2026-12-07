from dataclasses import replace
from types import SimpleNamespace

from jrbar.core_runtime import device_transitions
from jrbar.daemon_controller import StatusBarController, StatusBarDevice


def test_serial_discovery_keeps_both_led_controllers_and_emits_no_events(tmp_path, capsys):
    devices = []
    serials = []
    for name, identifier, display in (
        ("SidePulse", "sidepulse:pro:serial:fixture1", "SidePulse"),
        ("PulseDot", "sidepulse:dot:serial:fixture2", "SidePulse Dot"),
    ):
        root = tmp_path / name
        root.mkdir()
        device = StatusBarDevice(str(root), name, root, root / "LEDS.LED", True, "agent")
        devices.append(device)
        serials.append(replace(device, device_id=identifier, name=display))

    reset = []
    agent = {device.device_id: object() for device in devices}
    battery = {device.device_id: object() for device in devices}
    expected_agent = dict(zip((device.device_id for device in serials), agent.values()))
    expected_battery = dict(zip((device.device_id for device in serials), battery.values()))
    target = SimpleNamespace(
        last_connected_device_signature=None,
        status_bar_devices=lambda: devices,
        reset_led_controllers_for_device=reset.append,
        agent_led_controllers_by_device=agent,
        battery_led_controllers_by_device=battery,
        last_led_display_kind_by_device={},
        device_errors={},
    )
    target.rekey_led_controllers_for_device = lambda old, new: StatusBarController.rekey_led_controllers_for_device(target, old, new)
    observe = StatusBarController.observe_connected_devices
    observe(target)
    previous, _events = device_transitions(None, devices)

    devices[:] = serials
    assert not observe(target)
    assert reset == []
    assert agent == expected_agent
    assert battery == expected_battery
    assert capsys.readouterr().out == ""
    previous, events = device_transitions(previous, devices)
    assert events == []

    assert device_transitions(previous, devices[:1])[1] == [
        ("device_disconnected", "SidePulse Dot", serials[1].device_id),
    ]
