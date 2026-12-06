#!/usr/bin/env python3
"""Check Swift casts at recognizable settings and decoding boundaries."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

CAST = re.compile(r"\b(Int|Int32|pid_t)\s*\(\s*(?!\s)(?!\w+\s*:)")
BOUNDARY = re.compile(
    r"\b(?:decode(?:IfPresent)?|doubleValue|double|floatValue|float)\b"
    r"|\b(?:decoded|settings|thresholds|sessionPID)\b"
    r"|\b(?:kCGWindowOwnerPID|ownerPID|pbi_ppid)\b"
)
FLOAT_BINDING = re.compile(
    r"\b(?:let|var)\s+(\w+)(?::\s*(?:Double|Float|TimeInterval)\??)?\s*=[^\n]*"
    r"(?:\bdecode(?:IfPresent)?\s*\(\s*(?:Double|Float)\.self"
    r"|\.double(?:Value|\s*\()|\.float(?:Value|\s*\())"
)


def arguments(source: str, start: int) -> str:
    depth = 1
    for end in range(start, len(source)):
        if source[end] == "(":
            depth += 1
        elif source[end] == ")":
            depth -= 1
            if depth == 0:
                return source[start:end]
    return ""


def violations(source: str) -> list[tuple[int, str]]:
    problems = []
    lines = source.splitlines()
    for line_number, line in enumerate(lines, start=1):
        code = line.split("//", 1)[0]
        for match in CAST.finditer(code):
            argument = arguments(code, match.end())
            if BOUNDARY.search(argument):
                problems.append((line_number, match[1]))
                break
            # Track simple local aliases immediately above a cast. Swift's
            # own compiler handles types and scopes beyond these patterns.
            prior = "\n".join(lines[max(0, line_number - 12) : line_number])
            if any(re.search(rf"\b{re.escape(name)}\b", argument)
                   for name in FLOAT_BINDING.findall(prior)):
                problems.append((line_number, match[1]))
                break
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    root = parser.parse_args().root
    failed = False
    for path in sorted((root / "app" / "Sources").rglob("*.swift")):
        for line, cast in violations(path.read_text(encoding="utf-8")):
            print(f"{path.relative_to(root)}:{line}: use a checked {cast} conversion for outside data")
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
