"""The agent-rule lints catch each seeded violation and let the clean form
through. The tree itself is scanned once, by the fast gate's "Agent rules"
step, not again here."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import check_commit_messages
from scripts.check_agent_rules import ALLOWED, COVERS, RUN_LOOP_REVIEWED, check_text
from scripts.check_commit_messages import subject_problem

ROOT = Path(__file__).resolve().parents[1]
CODEX_TEST = "tests/test_codex_hook_trust.py"
HOME = "/" + "Users/"  # split so this file's own text is not a seeded case


_SEEDED = [
    ("tests/test_x.py", f'COMMAND = "{HOME}realowner/project/.venv/bin/python"', "personal-home"),
    ("app/Tests/JRBarCoreTests/XTests.swift", f'let cwd = "{HOME}realowner/Downloads"', "personal-home"),
    ("tests/fixtures/x.json", '{"cwd": "/' + 'home/realowner/src"}', "personal-home"),
    ("scripts/reset.sh", "defaults write com.apple.dock autohide -bool true", "apple-prefs-write"),
    ("scripts/reset.sh", "defaults -currentHost delete com.apple.controlcenter", "apple-prefs-write"),
    ("Makefile", "\tdefaults import com.apple.MenuBar prefs.plist", "apple-prefs-write"),
    ("app/Tests/JRBarAppTests/XTests.swift",
     'UserDefaults(suiteName: "com.apple.dock")?.set(true, forKey: "autohide")', "apple-prefs-write"),
    ("scripts/probe.py", 'CFPreferencesSetAppValue("autohide", True, "com.apple.dock")', "apple-prefs-write"),
    ("scripts/reset.sh", 'defaults write "com.apple.dock" autohide -bool true', "apple-prefs-write"),
    ("scripts/probe.py", 'subprocess.run(["defaults", "write", "com.apple.dock", "autohide"])', "apple-prefs-write"),
    ("app/Tests/JRBarAppTests/XTests.swift",
     'UserDefaults.standard.setPersistentDomain(prefs, forName: "com.apple.dock")', "apple-prefs-write"),
    ("scripts/probe.py", "Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)", "posted-input"),
    ("tests/test_x.py", "CGWarpMouseCursorPosition((10, 10))", "posted-input"),
    ("scripts/probe.py", "import pyautogui", "posted-input"),
    ("scripts/click.sh", "cliclick c:10,10", "posted-input"),
    ("scripts/click.sh", 'osascript -e \'tell application "System Events" to keystroke "q"\'', "posted-input"),
    ("app/Tests/JRBarAppTests/XTests.swift", "event.post(tap: .cghidEventTap)", "posted-input"),
    ("scripts/probe.py", "Quartz.CGEventTapPostEvent(proxy, event)", "posted-input"),
    ("scripts/probe.py", 'subprocess.run(["cliclick", "c:10,10"])', "posted-input"),
    ("src/jrbar/usage_cli.py", 'bar = "\u2588" * filled + "\u2591" * empty', "block-meter"),
    ("examples/xbar/jrbar.5s.py", 'print("Claude \u2588\u2588\u2588\u2591\u2591 60%")', "block-meter"),
    ("src/jrbar/usage_cli.py", 'bar = "\\u2588\\u2588\\u2591"', "block-meter"),  # escapes in source
    ("src/jrbar/usage_cli.py", 'bar = "\\u2588" * filled', "block-meter"),
    ("app/Tests/JRBarAppTests/ClockTests.swift", "RunLoop.main.run(until: Date().addingTimeInterval(1))",
     "test-run-loop"),
    ("app/Tests/JRBarAppTests/ClockTests.swift", "Timer.scheduledTimer(withTimeInterval: 1, repeats: false) { _ in }",
     "test-run-loop"),
    ("app/Tests/JRBarAppTests/ClockTests.swift", "RunLoop.main.add(timer, forMode: .common)", "test-run-loop"),
    ("app/Tests/JRBarAppTests/ClockTests.swift", "CFRunLoopRunInMode(.defaultMode, 1, false)", "test-run-loop"),
    ("app/Tests/JRBarAppTests/NewRenderProofTests.swift", "RunLoop.main.run(until: Date())", "test-run-loop"),
]


@pytest.mark.parametrize(("path", "text", "rule"), _SEEDED)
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
    ("app/Tests/JRBarAppTests/AquariumRenderProofTests.swift", "RunLoop.main.run(until: Date())"),  # reviewed
    ("app/Tests/JRBarAppTests/ClockTests.swift", "clock.advance(by: 1)"),
    ("app/Tests/JRBarAppTests/ClockTests.swift", "// never Timer.scheduledTimer here; crank the clock"),
    ("scripts/reset.sh", "# do not run: defaults write com.apple.dock autohide"),
    ("scripts/reset.sh", "defaults read com.apple.dock autohide"),
    ("src/jrbar/usage_cli.py", 'line = f"Claude  {percent}% used, resets in {minutes} min"'),
    ("examples/xbar/jrbar.5s.py", 'print("\u25a0 Claude  \u25a1 Codex")'),  # a one-glyph legend
    ("src/jrbar/x.py", 'FRAME = "\u2554\u2550\u2557"'),  # box drawing is not a meter
    ("examples/fixtures/meter.txt", "\u2588\u2588\u2591"),  # a fixture
])
def test_the_clean_form_passes(path: str, text: str) -> None:
    assert check_text(path, text) == []


def test_every_exception_names_its_reason() -> None:
    """An empty list is fine; a reason is at least six different words."""
    assert all(len(set(reason.lower().split())) >= 6 for _, reason in ALLOWED.values())


def test_the_codex_exception_covers_only_its_own_lines() -> None:
    reviewed = (ROOT / CODEX_TEST).read_text(encoding="utf-8")
    assert check_text(CODEX_TEST, reviewed) == []
    second = reviewed + f'\nOTHER = "{HOME}realowner/elsewhere"\n'
    assert [v.rule for v in check_text(CODEX_TEST, second)] == ["personal-home"]
    edited = reviewed.replace("hook_entry.py", "hook_main.py")
    assert [v.rule for v in check_text(CODEX_TEST, edited)] == ["personal-home"]


def test_a_reviewed_run_loop_file_may_not_grow() -> None:
    path = "app/Tests/JRBarAppTests/UsagePolishTests.swift"
    allowed = RUN_LOOP_REVIEWED[path]
    assert check_text(path, "RunLoop.main.run(until: Date())\n" * allowed) == []
    grown = check_text(path, "RunLoop.main.run(until: Date())\n" * (allowed + 1))
    assert [v.rule for v in grown] == ["test-run-loop"] * (allowed + 1)


def test_every_rule_says_what_it_matches() -> None:
    seeded = {rule for _, _, rule in _SEEDED}
    assert seeded == set(COVERS)


@pytest.mark.parametrize("subject", [
    "usage: a broken source names its fix",
    "menu bar: the mark is the default",
    "palette, buddy: toy verbs in the palette",
    "tests: two delivery test locals are not named like C functions, for Swift 6.3.3",
    'Revert "usage: a broken source names its fix"',  # as Git writes it
])
def test_a_commit_subject_in_the_house_format_passes(subject: str) -> None:
    assert subject_problem(subject) is None


@pytest.mark.parametrize("subject", [
    "Fix the thing",
    "Usage: capitalised area",
    "usage:no space",
    "usage - wrong separator",
    "a really long area that is clearly a whole sentence with no colon at all: x",
    "usage : space before the colon",
    "123: a number is not an area",
    "usage: ...",
    "fixup! usage: a broken source names its fix",
    "squash! usage: a broken source names its fix",
    "CI: capitalised area",
])
def test_a_commit_subject_out_of_format_fails(subject: str) -> None:
    assert subject_problem(subject) is not None


def _git(cwd: Path, *arguments: str) -> str:
    return subprocess.run(["git", *arguments], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def pushed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """An origin with a good main commit and a branch whose commit is out of
    format, as CI sees it: a detached clone with no local main."""
    for key in ("JRBAR_COMMIT_RANGE", "CI"):
        monkeypatch.delenv(key, raising=False)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Synthetic")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "synthetic@example.invalid")
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "core: a good start")
    base = _git(origin, "rev-parse", "HEAD")
    _git(origin, "switch", "-q", "-c", "feature")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "Fix the thing")
    head = _git(origin, "rev-parse", "HEAD")
    _git(origin, "switch", "-q", "main")
    full = tmp_path / "full"
    _git(tmp_path, "clone", "-q", "--no-checkout", origin.as_uri(), str(full))
    _git(full, "checkout", "-q", "--detach", head)
    _git(full, "branch", "-q", "-D", "main")
    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth", "1", "--branch", "feature", origin.as_uri(), str(shallow))
    _git(shallow, "checkout", "-q", "--detach")
    _git(shallow, "branch", "-q", "-D", "feature")
    _git(shallow, "update-ref", "-d", "refs/remotes/origin/feature")
    return {"base": base, "head": head, "full": full, "shallow": shallow}


def test_ci_rejects_a_bad_subject_in_the_range_it_is_given(pushed, monkeypatch) -> None:
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("JRBAR_COMMIT_RANGE", f"{pushed['base']}..{pushed['head']}")
    assert check_commit_messages.main(["--root", str(pushed["full"])]) == 1


def test_ci_with_no_range_compares_with_origin_main(pushed, monkeypatch) -> None:
    monkeypatch.setenv("CI", "true")
    assert check_commit_messages.main(["--root", str(pushed["full"])]) == 1


def test_a_shallow_checkout_fails_in_ci_and_skips_locally(pushed, monkeypatch) -> None:
    assert check_commit_messages.main(["--root", str(pushed["shallow"])]) == 0
    monkeypatch.setenv("CI", "true")
    assert check_commit_messages.main(["--root", str(pushed["shallow"])]) == 1


def test_a_range_git_cannot_resolve_fails(pushed, monkeypatch) -> None:
    monkeypatch.setenv("JRBAR_COMMIT_RANGE", f"{pushed['base']}..{pushed['head']}")
    with pytest.raises(SystemExit, match=r"cannot resolve|missing"):
        check_commit_messages.main(["--root", str(pushed["shallow"])])


def test_the_ci_fast_job_hands_the_check_its_history_and_range() -> None:
    workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    fast_job = workflow.split("\n  security:", 1)[1].split("\n  macos:", 1)[0]
    assert "fetch-depth: 0" in fast_job
    assert "JRBAR_COMMIT_RANGE:" in fast_job
