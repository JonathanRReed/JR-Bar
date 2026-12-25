"""Swift tests give each shelf tray its own settings."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SWIFT_TESTS = Path(__file__).resolve().parents[1] / "app" / "Tests"
# `defaults:` is the tray's first argument and falls back to `.standard`.
SHARED = re.compile(
    r"\bShelfTrayModel(?:\.init)?\((?!\s*defaults:)|\bShelfTrayModel(?:\.init)?\(\s*defaults:\s*(?:UserDefaults)?\.standard\b"
)


def shared_trays(text: str) -> list[int]:
    return [text.count("\n", 0, match.start()) + 1 for match in SHARED.finditer(text)]


def test_no_swift_test_opens_a_tray_on_the_shared_settings() -> None:
    """On `UserDefaults.standard` a tray finds the files another test left, and
    macOS can make them stay (see `makeTestDefaults()`)."""
    shared = [
        f"{file.relative_to(SWIFT_TESTS)}:{line}"
        for file in sorted(SWIFT_TESTS.rglob("*.swift"))
        for line in shared_trays(file.read_text(encoding="utf-8"))
    ]
    assert not shared, f"use makeTestTray() or makeTestDefaults(): {', '.join(shared)}"


@pytest.mark.parametrize(
    ("call", "found"),
    [
        ("ShelfTrayModel()", True),
        ("ShelfTrayModel(metadata: .withoutDeadline())", True),
        ("ShelfTrayModel(\n    metadata: .withoutDeadline())", True),
        ("ShelfTrayModel(defaults: .standard)", True),
        ("ShelfTrayModel(\n    defaults: UserDefaults.standard)", True),
        ("ShelfTrayModel(defaults: defaults)", False),
        ("ShelfTrayModel(\n    defaults: makeTestDefaults())", False),
    ],
)
def test_the_check_knows_a_shared_tray(call: str, found: bool) -> None:
    assert bool(shared_trays(call)) is found
