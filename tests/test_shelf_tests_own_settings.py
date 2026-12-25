"""Swift tests give each shelf tray its own settings."""

from __future__ import annotations

from pathlib import Path

SWIFT_TESTS = Path(__file__).resolve().parents[1] / "app" / "Tests"


def test_no_swift_test_opens_a_tray_on_the_shared_settings() -> None:
    """`ShelfTrayModel()` reads `UserDefaults.standard`, where it finds the
    files another test left, and macOS can make them stay (see
    `makeTestDefaults()`). `makeTestTray()` starts empty."""
    shared = [
        f"{file.relative_to(SWIFT_TESTS)}:{number}"
        for file in sorted(SWIFT_TESTS.rglob("*.swift"))
        for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1)
        if "ShelfTrayModel()" in line
    ]
    assert not shared, f"use makeTestTray(): {', '.join(shared)}"
