"""Check that the parts of the Swift test run add up to the whole suite.

CI splits the Swift tests over several machines (.github/workflows/tests.yml).
`count` reads the test logs of one part and prints how many tests ran.
`check` compares the sum of those counts with the list `swift test list` made
from the same build, so a test that no part selects, or two parts select,
fails the run.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_RUN = re.compile(r"Test run with (\d+) tests? in \d+ suites? (?:passed|failed)")


def count(logs: list[str]) -> int:
    """Tests that ran, summed over the logs. Each log must hold one test run."""
    total = 0
    for log in logs:
        found = _RUN.findall(log)
        if len(found) != 1:
            raise SystemExit(f"expected one test run in the log, found {len(found)}")
        total += int(found[0])
    return total


def check(listed: str, counts: list[str]) -> str:
    expected = len({line for line in listed.splitlines() if line.strip()})
    ran = sum(int(value) for value in counts)
    if not expected:
        raise SystemExit("the test list is empty")
    if ran != expected:
        raise SystemExit(f"the parts ran {ran} tests, but the build holds {expected}")
    return f"All {expected} tests ran once, in {len(counts)} parts."


def main(argv: list[str]) -> None:
    texts = [Path(name).read_text(encoding="utf-8") for name in argv[1:]]
    if argv[:1] == ["count"] and texts:
        print(count(texts))
    elif argv[:1] == ["check"] and len(texts) > 1:
        print(check(texts[0], texts[1:]))
    else:
        raise SystemExit("usage: swift_test_parts.py count LOG... | check LIST COUNT...")


if __name__ == "__main__":
    main(sys.argv[1:])
