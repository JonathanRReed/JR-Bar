#!/usr/bin/env python3
"""Check Swift casts at recognizable settings and decoding boundaries."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

CAST = re.compile(r"\b(Int|Int32|pid_t)\s*\(\s*(?!\s)(?!\w+\s*:)")
FLOAT_READ = (
    r"\bdecode(?:IfPresent)?\s*\(\s*(?:Double|Float|TimeInterval)\s*\.\s*self"
    r"|\.\s*(?:double|float)\s*\(|\.\s*(?:doubleValue|floatValue)\b"
)
FLOAT_SOURCE = re.compile(FLOAT_READ)
FLOAT_BINDING = re.compile(
    r"\b(?:let|var)\s+(\w+)(?:\s*:\s*(?:Double|Float|TimeInterval)\b"
    rf"|\s*=\s*(?:try[!?]?\s+)?[\w.]*?(?:{FLOAT_READ}))"
)
NARROW_DECODE = re.compile(r"\bdecode(?:IfPresent)?\s*\(\s*(?:Int|Int64|UInt(?:32|64)?)\s*\.\s*self")
FLOAT_RECEIVER = re.compile(r"\.\s*(?:(?:double|float)\s*\(|(?:doubleValue|floatValue)\b)")
MAPPED_CAST = re.compile(
    r"\s*\??\s*\.\s*(?:map|flatMap|compactMap)\s*\{\s*(?:return\s+)?"
    r"(Int|Int32|pid_t)\s*\(\s*\$0\b"
)
TRIVIA = re.compile(
    r'//[^\n]*|/\*.*?\*/'
    r'|(?P<hash>#+)(?P<raw>"""|").*?(?P=raw)(?P=hash)'
    r'|"""(?:\\.|(?!""").)*"""|"(?:\\.|[^"\\\n])*"',
    re.DOTALL,
)


def closing_paren(source: str, start: int) -> int | None:
    depth = 1
    for end in range(start, len(source)):
        if source[end] == "(":
            depth += 1
        elif source[end] == ")":
            depth -= 1
            if depth == 0:
                return end
    return None


def violations(source: str) -> list[tuple[int, str]]:
    code = TRIVIA.sub(lambda match: re.sub(r"[^\n]", " ", match[0]), source)
    problems = set()
    bindings = list(FLOAT_BINDING.finditer(code))
    for match in CAST.finditer(code):
        end = closing_paren(code, match.end())
        if end is None:
            continue
        argument = code[match.end():end]
        line = code.count("\n", 0, match.start()) + 1
        argument_name = argument.strip()
        if (FLOAT_SOURCE.search(argument)
                or (match[1] != "Int" and NARROW_DECODE.search(argument))
                or any(binding[1] == argument_name and binding.end() < match.start()
                       and code.count("\n", binding.end(), match.start()) < 12 for binding in bindings)):
            problems.add((line, match[1]))
    for receiver in FLOAT_RECEIVER.finditer(code):
        end = receiver.end()
        if receiver[0].endswith("("):
            close = closing_paren(code, end)
            if close is None:
                continue
            end = close + 1
        if match := MAPPED_CAST.match(code, end):
            line = code.count("\n", 0, match.start(1)) + 1
            problems.add((line, match[1]))
    return sorted(problems)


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
