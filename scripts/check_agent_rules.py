#!/usr/bin/env python3
"""Repository rules a machine can check, as lexical tripwires.

Each rule reads single lines of tracked text and matches literal spellings,
so it catches the common way to break a rule, not every way. ``COVERS``
says what each one matches; a failure prints that too. Comment-only lines
are skipped, so a comment may name what it warns against.

- ``personal-home``: a test or fixture names a home folder that is not one
  of the synthetic names below.
- ``apple-prefs-write``: a script, test or build file writes the Dock, menu
  bar or Control Center preferences. The app's own Dock controls do this on
  a person's click; nothing a developer or an agent runs may.
- ``posted-input``: a script or test posts a key or a click or moves the
  pointer (the app's sources have the same rule in
  ``check_design_tokens.py``).
- ``block-meter``: the daemon, the CLI, the shim or an example draws a meter
  out of block characters (the app's Swift has the same rule in
  ``check_design_tokens.py``).
- ``test-run-loop``: a Swift test spins the main run loop or puts a Timer on
  it. Behaviour suites crank time by hand; the files in ``RUN_LOOP_REVIEWED``
  may keep the number of occurrences reviewed there, and no more.

    scripts/check_agent_rules.py            report and exit 1 on a violation
    scripts/check_agent_rules.py --root DIR
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: What each rule matches, printed with its failures.
COVERS = {
    "personal-home": "a /Users/<name> or /home/<name> path in tests/ or app/Tests/ whose <name> is not in "
                     "SYNTHETIC_HOMES",
    "apple-prefs-write": "`defaults write|delete|import|rename` on com.apple.dock, MenuBar, menuextra, controlcenter "
                         "or systemuiserver (bare, quoted, or as a subprocess argument list), CFPreferencesSet*, "
                         "a UserDefaults suite .set/.removeObject, or set/removePersistentDomain on those names",
    "posted-input": "a call to CGEventPost*, CGEventTapPostEvent, CGPost*Event, CGWarpMouseCursorPosition, "
                    "CGDisplayMoveCursorToPoint, postToPid or .post(tap:; pyautogui or pynput imports; cliclick "
                    "(command or argument list); a one-line System Events keystroke, key code or click",
    "block-meter": "two or more block or segment glyphs in a row (U+2580-259F, U+25A0/A1/B0/B1), the same as "
                   "\\u escapes, or one glyph repeated with *; fixtures are exempt",
    "test-run-loop": "Timer.scheduledTimer, Timer.publish, RunLoop.main/current .run or .add, or CFRunLoopRun* "
                     "in app/Tests Swift, beyond the counts in RUN_LOOP_REVIEWED",
}

#: Home-folder names tests may use. A new synthetic name is added here, in
#: review; a real one never is.
SYNTHETIC_HOMES = frozenset({
    "...", "alice", "bob", "example", "j", "jo", "jr", "jsmith", "jsmith2", "me", "person",
    "private", "private-company", "private-user", "runner", "someone", "synthetic", "test",
    "tester", "user", "x",
})
_HOME = re.compile(r"/(?:Users|home)/([A-Za-z0-9._-]+|\.\.\.)")

_APPLE_DOMAIN = r"com\.apple\.(?:dock|MenuBar|menuextra|controlcenter|systemuiserver)\b"
_Q = r"[\"']"
_ARG = _Q + r"\s*,\s*" + _Q  # the gap between two items of an argument list
APPLE_PREFS_WRITE = re.compile(
    r"\bdefaults\s+(?:-currentHost\s+)?(?:write|delete|import|rename)\s+" + _Q + r"?" + _APPLE_DOMAIN
    + r"|" + _Q + r"defaults" + _ARG + r"(?:-currentHost" + _ARG + r")?(?:write|delete|import|rename)"
    + _ARG + _APPLE_DOMAIN
    + r"|\bCFPreferencesSet\w*\([^\n]*" + _APPLE_DOMAIN
    + r"|suiteName:\s*\"" + _APPLE_DOMAIN + r"\"\)?[^\n]*\.(?:set|removeObject)\("
    + r"|\b(?:setPersistentDomain|removePersistentDomain)\([^\n]*" + _APPLE_DOMAIN
)
POSTED_INPUT = re.compile(
    r"\b(?:CGEventPost\w*|CGEventTapPostEvent|CGPost\w*Event|CGWarpMouseCursorPosition"
    r"|CGDisplayMoveCursorToPoint|postToPid)\s*\("
    r"|\b(?:import|from)\s+(?:pyautogui|pynput)\b"
    r"|\bcliclick\s|" + _Q + r"cliclick" + _Q
    + r"|\.post\(tap:"
    r"|System Events\"?[^\n]*\b(?:keystroke|key code|click)\b"
)
_GLYPH = "[▀-▟■□▰▱]"
_ESCAPE = r"\\u(?:25[89][0-9a-fA-F]|25[aA][01]|25[bB][01])"
BLOCK_METER = re.compile(
    _GLYPH + "{2,}" + "|" + _GLYPH + _Q + r"\s*\*|\*\s*" + _Q + _GLYPH
    + "|(?:" + _ESCAPE + "){2,}|" + _ESCAPE + _Q + r"\s*\*|\*\s*" + _Q + _ESCAPE
)
TEST_RUN_LOOP = re.compile(
    r"\bTimer\.(?:scheduledTimer|publish)\b|\bRunLoop\.(?:main|current)\.(?:run|add)\b|\bCFRunLoopRun\w*\("
)
_COMMENT = re.compile(r"^\s*(?:#|//|/?\*)")

#: Files that define or test these patterns, so they hold them on purpose.
_DEFINITIONS = frozenset({
    "scripts/check_agent_rules.py", "tests/test_agent_rules_guard.py",
    "scripts/check_design_tokens.py", "tests/test_design_token_guard.py",
})
#: Reviewed exceptions: (path, rule) -> the sha256 of each exact, stripped
#: line the rule may meet there, and why. Any other line in the file is
#: still checked. An empty dict is fine.
ALLOWED: dict[tuple[str, str], tuple[frozenset[str], str]] = {
    ("tests/test_codex_hook_trust.py", "personal-home"): (
        frozenset({  # the three lines of COMMAND
            "c009461019dc7e33ee90ede2c664dc17c24ce5936d736d3dc8db1a6e240e392a",
            "3713d90817c7d3045094c4f959af67dd946af56870b75b7bc7220b2ad581c74c",
            "d5f699fbb19799a3a2b2eab64430c9ad1b0eac842d67b16a51d410b3df4b1d8f",
        }),
        "digests Codex itself wrote cover this exact command string, home folder included",
    ),
}
#: Swift test files that touch the run loop, and how many lines they may.
#: Render proofs wait for real frames; the others predate this check or
#: only register a timer they never wait on. Shrink these; do not grow them.
RUN_LOOP_REVIEWED: dict[str, int] = {
    "app/Tests/JRBarAppTests/AquariumMotionRenderProofTests.swift": 1,
    "app/Tests/JRBarAppTests/AquariumRenderProofTests.swift": 1,
    "app/Tests/JRBarAppTests/FirmwareRenderProofTests.swift": 1,
    "app/Tests/JRBarAppTests/LEDMotionRenderProofTests.swift": 1,
    "app/Tests/JRBarAppTests/NotchSurfaceRenderProofTests.swift": 1,
    "app/Tests/JRBarAppTests/OverviewConsistencyRenderProofTests.swift": 1,
    "app/Tests/JRBarAppTests/RoomElsewhereRenderProofTests.swift": 1,
    "app/Tests/JRBarAppTests/SettingsRenderProofTests.swift": 3,
    "app/Tests/JRBarAppTests/SignInUpdateRenderProofTests.swift": 1,
    "app/Tests/JRBarAppTests/U5RenderProofTests.swift": 1,
    "app/Tests/JRBarAppTests/AgentUtilitySnapshotTests.swift": 3,
    "app/Tests/JRBarAppTests/UsagePolishTests.swift": 1,
    "app/Tests/JRBarAppTests/FeatureLifecycleTests.swift": 1,  # adds a timer it never waits on
    "app/Tests/JRBarAppTests/SettingsNavigationReleaseTests.swift": 1,  # flushes window updates
}

_TEST_TREES = ("tests/", "app/Tests/")
_TOOL_TREES = ("scripts/", "tests/", "app/Tests/", "app/scripts/", "packaging/", "hook/", "Makefile")
_TEXT_TREES = ("src/", "scripts/", "hook/", "examples/")
_SKIP_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".gz", ".pkg", ".dmg", ".woff2", ".ttf")


@dataclass(frozen=True, slots=True)
class Violation:
    rule: str
    path: str
    line: int
    text: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}: {self.text.strip()[:160]}"


def _allowed(violation: Violation) -> bool:
    exception = ALLOWED.get((violation.path, violation.rule))
    if exception is None:
        return False
    return hashlib.sha256(violation.text.strip().encode()).hexdigest() in exception[0]


def tracked_files(root: Path) -> list[str]:
    completed = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
    return [raw.decode() for raw in completed.stdout.split(b"\0") if raw]


def _lines(pattern: re.Pattern[str], text: str):
    for number, line in enumerate(text.splitlines(), start=1):
        if not _COMMENT.match(line) and pattern.search(line):
            yield number, line


def check_text(path: str, text: str) -> list[Violation]:
    """Every violation in one file, given its repository-relative path."""
    found: list[Violation] = []
    if path in _DEFINITIONS:
        return found
    if path.startswith(_TEST_TREES):
        for number, line in enumerate(text.splitlines(), start=1):
            if any(match.group(1) not in SYNTHETIC_HOMES for match in _HOME.finditer(line)):
                found.append(Violation("personal-home", path, number, line))
    if path.startswith(_TOOL_TREES) or path == "Makefile":
        found += [Violation("apple-prefs-write", path, n, line) for n, line in _lines(APPLE_PREFS_WRITE, text)]
        found += [Violation("posted-input", path, n, line) for n, line in _lines(POSTED_INPUT, text)]
    if path.startswith(_TEXT_TREES) and "/fixtures/" not in path:
        found += [Violation("block-meter", path, n, line) for n, line in _lines(BLOCK_METER, text)]
    if path.startswith("app/Tests/") and path.endswith(".swift"):
        spins = [Violation("test-run-loop", path, n, line) for n, line in _lines(TEST_RUN_LOOP, text)]
        if len(spins) > RUN_LOOP_REVIEWED.get(path, 0):
            found += spins
    return [violation for violation in found if not _allowed(violation)]


def check(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path in tracked_files(root):
        if path.endswith(_SKIP_SUFFIXES) or not path.startswith((*_TEST_TREES, *_TOOL_TREES, *_TEXT_TREES)):
            continue
        file = root / path
        if not file.is_file():
            continue
        found.extend(check_text(path, file.read_text(encoding="utf-8", errors="replace")))
    return found


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT)
    options = parser.parse_args(arguments)
    violations = check(options.root.resolve())
    for violation in violations:
        print(violation, file=sys.stderr)
    if violations:
        for rule in sorted({violation.rule for violation in violations}):
            print(f"{rule} matches {COVERS[rule]}.", file=sys.stderr)
        print(f"{len(violations)} agent-rule violation(s); see scripts/check_agent_rules.py", file=sys.stderr)
        return 1
    print("agent rules: clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
