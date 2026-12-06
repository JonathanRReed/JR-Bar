"""The checks that replaced the agent rules in prose: each catches a seeded
violation, lets the clean form through, and the tree is clean."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.check_agent_rules import ALLOWED, check, check_text
from scripts.check_commit_messages import subject_problem

ROOT = Path(__file__).resolve().parents[1]
HOME = "/" + "Users/"  # split so this file's own text is not a seeded case


@pytest.mark.parametrize(("path", "text", "rule"), [
    ("tests/test_x.py", f'COMMAND = "{HOME}realowner/project/.venv/bin/python"', "personal-home"),
    ("app/Tests/JRBarCoreTests/XTests.swift", f'let cwd = "{HOME}realowner/Downloads"', "personal-home"),
    ("tests/fixtures/x.json", '{"cwd": "/' + 'home/realowner/src"}', "personal-home"),
    ("scripts/reset.sh", "defaults write com.apple.dock autohide -bool true", "apple-prefs-write"),
    ("scripts/reset.sh", "defaults -currentHost delete com.apple.controlcenter", "apple-prefs-write"),
    ("Makefile", "\tdefaults import com.apple.MenuBar prefs.plist", "apple-prefs-write"),
    ("app/Tests/JRBarAppTests/XTests.swift",
     'UserDefaults(suiteName: "com.apple.dock")?.set(true, forKey: "autohide")', "apple-prefs-write"),
    ("scripts/probe.py", 'CFPreferencesSetAppValue("autohide", True, "com.apple.dock")', "apple-prefs-write"),
    ("scripts/probe.py", "Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)", "posted-input"),
    ("tests/test_x.py", "CGWarpMouseCursorPosition((10, 10))", "posted-input"),
    ("scripts/probe.py", "import pyautogui", "posted-input"),
    ("scripts/click.sh", "cliclick c:10,10", "posted-input"),
    ("scripts/click.sh", 'osascript -e \'tell application "System Events" to keystroke "q"\'', "posted-input"),
    ("app/Tests/JRBarAppTests/XTests.swift", "event.post(tap: .cghidEventTap)", "posted-input"),
    ("src/jrbar/usage_cli.py", 'bar = "\u2588" * filled + "\u2591" * empty', "block-meter"),
    ("examples/xbar/jrbar.5s.py", 'print("Claude \u2588\u2588\u2588\u2591\u2591 60%")', "block-meter"),
    ("app/Tests/JRBarAppTests/ClockTests.swift", "RunLoop.main.run(until: Date().addingTimeInterval(1))",
     "test-run-loop"),
    ("app/Tests/JRBarAppTests/ClockTests.swift", "Timer.scheduledTimer(withTimeInterval: 1, repeats: false) { _ in }",
     "test-run-loop"),
])
def test_a_seeded_violation_fails(path: str, text: str, rule: str) -> None:
    assert [violation.rule for violation in check_text(path, text)] == [rule]


@pytest.mark.parametrize(("path", "text"), [
    ("tests/test_x.py", f'cwd = "{HOME}someone/project"'),
    ("tests/test_x.py", f'cwd = "{HOME}me/Downloads/JR-Bar"'),
    ("src/jrbar/x.py", f'HOME = "{HOME}realowner"'),  # product code is not a test
    ("app/Sources/JRBarCore/SystemToggles.swift", "defaults write com.apple.dock autohide"),  # a person's click
    ("app/Tests/JRBarAppTests/DockTests.swift", 'UserDefaults(suiteName: "com.apple.dock")?.bool(forKey: "x")'),
    ("tests/test_deck.py", "monkeypatch.setattr(Quartz, 'CGEventPostToPid', lambda pid, event: None)"),
    ("tests/test_deck.py", "CGEventPostToPid=lambda pid, event: posted.append((pid, event)),"),
    ("app/Tests/JRBarAppTests/AskTests.swift", '#expect(line == "remembering a rule is never a keystroke")'),
    ("app/Tests/JRBarAppTests/AquariumRenderProofTests.swift", "RunLoop.main.run(until: Date())"),
    ("app/Tests/JRBarAppTests/ClockTests.swift", "clock.advance(by: 1)"),
    ("src/jrbar/usage_cli.py", 'line = f"Claude  {percent}% used, resets in {minutes} min"'),
])
def test_the_clean_form_passes(path: str, text: str) -> None:
    assert check_text(path, text) == []


def test_every_exception_names_its_reason() -> None:
    assert ALLOWED, "an empty exception list needs no reasons"
    assert all(len(reason.split()) >= 6 for reason in ALLOWED.values())


def test_the_tree_is_clean() -> None:
    assert [str(violation) for violation in check(ROOT)] == []


@pytest.mark.parametrize("subject", [
    "usage: a broken source names its fix",
    "menu bar: the mark is the default",
    "palette, buddy: toy verbs in the palette",
    "tests: two delivery test locals are not named like C functions, for Swift 6.3.3",
])
def test_a_commit_subject_in_the_house_format_passes(subject: str) -> None:
    assert subject_problem(subject) is None


@pytest.mark.parametrize("subject", [
    "Fix the thing",
    "Usage: capitalised area",
    "usage:no space",
    "usage - wrong separator",
    "a really long area that is clearly a whole sentence with no colon at all: x",
])
def test_a_commit_subject_out_of_format_fails(subject: str) -> None:
    assert subject_problem(subject) is not None
