"""The check that CI's Swift test parts add up to the whole suite."""

from __future__ import annotations

import pytest

from scripts import swift_test_parts as parts

_LISTED = "A.One/first()\nA.One/second()\nB.Two/third()\n"


def test_count_reads_passed_runs_with_and_without_known_issues() -> None:
    planning = "\u2714 Test run with 11 tests in 2 suites passed after 1.358 seconds.\n"
    rest = "\u2501 Test run with 1 test in 1 suite passed after 5.0 seconds with 2 known issues.\n"

    assert parts.count([planning, rest]) == 12
    assert parts.count(["\u2714 Test run with 3 tests passed after 0.1 seconds.\n"]) == 3


def test_count_refuses_a_log_without_a_finished_run() -> None:
    with pytest.raises(SystemExit, match="found 0"):
        parts.count(["Building for debugging...\n"])


def test_check_accepts_parts_that_add_up() -> None:
    assert parts.check(_LISTED, 2, ["2\n", "1\n"]) == "All 3 tests ran once, in 2 parts."


@pytest.mark.parametrize("counts", [["1", "1"], ["2", "2"]], ids=["missed", "ran twice"])
def test_check_refuses_a_missed_or_repeated_test(counts: list[str]) -> None:
    with pytest.raises(SystemExit, match="but the build holds 3"):
        parts.check(_LISTED, 2, counts)


def test_check_refuses_a_missing_part() -> None:
    with pytest.raises(SystemExit, match="from 3 parts, found 2"):
        parts.check(_LISTED, 3, ["2", "1"])


def test_check_refuses_an_empty_list() -> None:
    with pytest.raises(SystemExit, match="empty"):
        parts.check("\n", 1, ["0"])
