"""Check that CI's Swift test parts together ran every test exactly once.

CI splits the Swift tests over several machines (.github/workflows/tests.yml).
`count` reads the test logs of one part and prints the part and how many tests
ran. `check` takes the list `swift test list` made from the same build. Every
test on it must be chosen by exactly one part, and every part must have run
exactly the tests it chooses.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

_RUN = re.compile(r"Test run with (\d+) tests?(?: in \d+ suites?)? passed")

PLANNING = "ScreenBarPlanQueueTests|ScreenBarAsynchronousPlanningTests"
# The filters of tests.yml, which tests/test_workflow_contract.py compares.
# Each part lists its test runs as (filter, skip).
PARTS: dict[str, list[tuple[str, str]]] = {
    "app A-L": [(r"^JRBarAppTests\.[A-L]", "")],
    "app M-N": [(r"^JRBarAppTests\.[MN]", "")],
    "app O-Q": [(r"^JRBarAppTests\.[O-Q]", "")],
    "rest": [(PLANNING, ""), ("", rf"^JRBarAppTests\.[A-Q]|{PLANNING}")],
}


def count(logs: Iterable[str]) -> int:
    """Tests that ran, summed over the logs. Each log must hold one passed test run."""
    total = 0
    for log in logs:
        found = _RUN.findall(log)
        if len(found) != 1:
            raise SystemExit(f"expected one passed test run in the log, found {len(found)}")
        total += int(found[0])
    return total


def _chosen_by(test: str, parts: Mapping[str, list[tuple[str, str]]]) -> list[str]:
    """The parts that run this test, one entry for each time it runs."""
    return [
        part
        for part, runs in parts.items()
        for choose, skip in runs
        if re.search(choose, test) and not (skip and re.search(skip, test))
    ]


def check(listed: str, ran: Mapping[str, int], parts: Mapping[str, list[tuple[str, str]]] = PARTS) -> str:
    tests = {line.strip() for line in listed.splitlines() if line.strip()}
    if not tests:
        raise SystemExit("the test list is empty")
    expected = dict.fromkeys(parts, 0)
    problems: set[str] = set()
    for test in tests:
        chosen = _chosen_by(test, parts)
        if len(chosen) != 1:
            suite = test.split("/", 1)[0]
            problems.add(f"{suite}: " + (f"runs more than once ({', '.join(chosen)})" if chosen else "no part runs it"))
        for part in chosen:
            expected[part] += 1
    if ran.keys() != expected.keys():
        problems.add(f"expected counts from {', '.join(sorted(expected))}; got {', '.join(sorted(ran)) or 'none'}")
    for part in expected.keys() & ran.keys():
        if ran[part] != expected[part]:
            problems.add(f"{part}: ran {ran[part]} tests, but it should run {expected[part]}")
    if problems:
        raise SystemExit("\n".join(sorted(problems)))
    suites = {test.split("/", 1)[0] for test in tests if "/" in test}
    return f"All {len(tests)} tests in {len(suites)} suites ran exactly once, in {len(expected)} parts."


def _counts(files: list[str]) -> dict[str, int]:
    ran: dict[str, int] = {}
    for file in files:
        part, _, number = _read(file).strip().partition("\t")
        if part in ran:
            raise SystemExit(f"two counts for the part {part}")
        ran[part] = int(number)
    return ran


def _read(name: str) -> str:
    return Path(name).read_text(encoding="utf-8")


def main(argv: list[str]) -> None:
    if argv[:1] == ["count"] and len(argv) > 2:
        print(f"{argv[1]}\t{count(map(_read, argv[2:]))}")
    elif argv[:1] == ["check"] and len(argv) > 2:
        print(check(_read(argv[1]), _counts(argv[2:])))
    else:
        raise SystemExit("usage: swift_test_parts.py count PART LOG... | check LIST COUNT...")


if __name__ == "__main__":
    main(sys.argv[1:])
