from __future__ import annotations

from jrbar.device_identity import (
    DeviceHardwareFacts,
    DeviceKind,
    derive_device_identity,
    normalize_device_label,
)


def facts(**changes) -> DeviceHardwareFacts:
    values = dict(
        mount_path="/Volumes/SidePulse",
        product_name="SidePulse Dot",
        volume_uuid="A1B2-C3D4",
        disk_identifier="disk4s1",
        serial_number=None,
        connected=True,
    )
    values.update(changes)
    return DeviceHardwareFacts(**values)


def test_serial_number_is_the_strongest_stable_identity__and_2_more() -> None:
    # --- scenario: serial_number_is_the_strongest_stable_identity
    identity = derive_device_identity(facts(serial_number="SERIAL-123"))
    assert identity.kind is DeviceKind.DOT
    assert identity.key.startswith("sidepulse:dot:serial:")
    assert "SERIAL-123" not in identity.key

    # --- scenario: volume_uuid_survives_mount_path_change
    first = derive_device_identity(facts(mount_path="/Volumes/SidePulse"))
    second = derive_device_identity(
        facts(mount_path="/Volumes/SidePulse 1", disk_identifier="disk9s1")
    )
    assert first.key == second.key

    # --- scenario: disk_identifier_is_used_when_uuid_is_unavailable
    identity = derive_device_identity(facts(volume_uuid=None))
    assert identity.key.startswith("sidepulse:dot:disk:")


def test_virtual_screen_bar_has_one_fixed_identity__and_2_more() -> None:
    # --- scenario: virtual_screen_bar_has_one_fixed_identity
    identity = derive_device_identity(
        facts(
            mount_path="screen-bar",
            product_name="Screen Bar",
            volume_uuid=None,
            disk_identifier=None,
            serial_number=None,
        )
    )
    assert identity.kind is DeviceKind.SCREEN_BAR
    assert identity.key == "sidepulse:screen-bar"

    # --- scenario: ephemeral_and_non_sidepulse_mounts_are_rejected
    assert derive_device_identity(
        facts(mount_path="/var/folders/x/SidePulseDot")
    ) is None
    assert derive_device_identity(
        facts(mount_path="/Volumes/Backup", product_name="Backup")
    ) is None

    # --- scenario: device_labels_never_repeat_the_product_suffix
    assert normalize_device_label("SidePulse Dot Dot", DeviceKind.DOT) == "SidePulse Dot"
    assert normalize_device_label("SidePulse Pro Pro", DeviceKind.PRO) == "SidePulse Pro"
    assert normalize_device_label("SidePulse", DeviceKind.DOT) == "SidePulse Dot"
