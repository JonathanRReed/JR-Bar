#!/usr/bin/env python3
"""The repository rules a coding agent used to be told in prose, as checks.

Each rule names the files it reads and fails with the line that breaks it:

- ``personal-home``: a test or fixture names a home folder that is not one
  of the synthetic names below. Tests use made-up people, never the owner's
  real paths.
- ``apple-prefs-write``: a script, test or build file writes the Dock, menu
  bar or Control Center preferences. The app's own Dock controls do this on
  a person's click; nothing a developer or an agent runs may.
- ``posted-input``: a script or test posts a key or a click or moves the
  pointer (the app's sources have the same rule in
  ``check_design_tokens.py``).
- ``block-meter``: the daemon, the CLI, the shim or an example draws a meter
  out of block characters. Numbers and words, never meters (the app's
  Swift has the same rule in ``check_design_tokens.py``).
- ``test-run-loop``: a Swift behaviour test spins the main run loop or
  schedules a Timer. Swift Testing suites crank time by hand; render proofs,
  which wait for real frames, are exempt.

    scripts/check_agent_rules.py            report and exit 1 on a violation
    scripts/check_agent_rules.py --root DIR
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]

#: Home-folder names tests may use. A new synthetic name is added here, in
#: review; a real one never is.
SYNTHETIC_HOMES = frozenset({
    "...", "alice", "bob", "example", "j", "jo", "jr", "jsmith", "jsmith2", "me", "person",
    "private", "private-company", "private-user", "runner", "someone", "synthetic", "test",
    "tester", "user", "x",
})
_HOME = re.compile(r"/(?:Users|home)/([A-Za-z0-9._-]+|\.\.\.)")

_APPLE_PREFS = r"com\.apple\.(?:dock|MenuBar|menuextra|controlcenter|systemuiserver)\b"
APPLE_PREFS_WRITE = re.compile(
    r"\bdefaults\s+(?:-currentHost\s+)?(?:write|delete|import|rename)\s+" + _APPLE_PREFS
    + r"|\bCFPreferencesSet\w*\([^\n]*" + _APPLE_PREFS
    + r"|suiteName:\s*\"" + _APPLE_PREFS[:-2] + r"\"\)?[^\n]*\.(?:set|removeObject)\("
)
POSTED_INPUT = re.compile(
    r"\b(?:CGEventPost\w*|CGWarpMouseCursorPosition|CGDisplayMoveCursorToPoint|postToPid)\s*\("
    r"|\b(?:import|from)\s+(?:pyautogui|pynput)\b|\bcliclick\s"
    r"|\.post\(tap:"
    r"|System Events\"?[^\n]*\b(?:keystroke|key code|click)\b"
)
BLOCK_METER = re.compile(r"[\u2580-\u259f\u25a0\u25a1\u25b0\u25b1]+")
TEST_RUN_LOOP = re.compile(r"\bTimer\.(?:scheduledTimer|publish)\b|\bRunLoop\.(?:main|current)\.run\b")

#: Files that define or test these patterns, so they hold them on purpose.
_DEFINITIONS = frozenset({
    "scripts/check_agent_rules.py", "tests/test_agent_rules_guard.py",
    "scripts/check_design_tokens.py", "tests/test_design_token_guard.py",
})
#: Reviewed exceptions: (path, rule) and why the rule does not apply there.
ALLOWED = {
    ("tests/test_codex_hook_trust.py", "personal-home"):
        "Codex-written hook digests cover this exact command string, so it cannot be made synthetic",
}
#: Behaviour suites that drained the run loop before this check existed.
#: Shrink this list; do not grow it.
RUN_LOOP_GRANDFATHERED = frozenset({
    "app/Tests/JRBarAppTests/AgentUtilitySnapshotTests.swift",
    "app/Tests/JRBarAppTests/UsagePolishTests.swift",
})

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
    return (violation.path, violation.rule) not in ALLOWED


def tracked_files(root: Path) -> list[str]:
    completed = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
    return [raw.decode() for raw in completed.stdout.split(b"\0") if raw]


def _lines(pattern: re.Pattern[str], text: str):
    for number, line in enumerate(text.splitlines(), start=1):
        match = pattern.search(line)
        if match:
            yield number, line, match


def check_text(path: str, text: str) -> list[Violation]:
    """Every violation in one file, given its repository-relative path."""
    found: list[Violation] = []
    if path in _DEFINITIONS:
        return found
    if path.startswith(_TEST_TREES):
        for number, line in enumerate(text.splitlines(), start=1):
            for match in _HOME.finditer(line):
                if match.group(1) not in SYNTHETIC_HOMES:
                    found.append(Violation("personal-home", path, number, line))
                    break
    if path.startswith(_TOOL_TREES) or path == "Makefile":
        for number, line, _ in _lines(APPLE_PREFS_WRITE, text):
            found.append(Violation("apple-prefs-write", path, number, line))
        for number, line, _ in _lines(POSTED_INPUT, text):
            found.append(Violation("posted-input", path, number, line))
    if path.startswith(_TEXT_TREES):
        for number, line, _ in _lines(BLOCK_METER, text):
            found.append(Violation("block-meter", path, number, line))
    if path.startswith("app/Tests/") and path.endswith(".swift"):
        name = PurePosixPath(path).name
        if "RenderProof" not in name and path not in RUN_LOOP_GRANDFATHERED:
            for number, line, _ in _lines(TEST_RUN_LOOP, text):
                found.append(Violation("test-run-loop", path, number, line))
    return [violation for violation in found if _allowed(violation)]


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
        print(f"{len(violations)} agent-rule violation(s); see scripts/check_agent_rules.py", file=sys.stderr)
        return 1
    print("agent rules: clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
