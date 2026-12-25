"""The check that CI's Swift test parts together run every test exactly once."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import swift_test_parts as parts

_LISTED = """\
JRBarAppTests.AgentTests/first()
JRBarAppTests.AgentTests/second()
JRBarAppTests.MenuBarTests/third()
JRBarAppTests.PaletteTests/fourth()
JRBarAppTests.ScreenBarPlanQueueTests/fifth()
JRBarAppTests.freeFunction()
JRBarCoreTests.AlertTests/sixth()
"""
_RAN = {"app A-L": 2, "app M-N": 1, "app O-Q": 1, "rest": 3}


def test_count_reads_passed_runs_with_and_without_known_issues() -> None:
    planning = "\u2714 Test run with 11 tests in 2 suites passed after 1.358 seconds.\n"
    rest = "\u2501 Test run with 1 test in 1 suite passed after 5.0 seconds with 2 known issues.\n"

    assert parts.count([planning, rest]) == 12
    assert parts.count(["\u2714 Test run with 3 tests passed after 0.1 seconds.\n"]) == 3


@pytest.mark.parametrize(
    "log",
    ["Building for debugging...\n", "\u2718 Test run with 3 tests in 1 suite failed after 1.0 seconds with 1 issue.\n"],
    ids=["unfinished", "failed"],
)
def test_count_refuses_a_log_without_a_passed_run(log: str) -> None:
    with pytest.raises(SystemExit, match="found 0"):
        parts.count([log])


def test_check_accepts_parts_that_run_everything_once() -> None:
    assert parts.check(_LISTED, _RAN) == "All 7 tests in 5 suites ran exactly once, in 4 parts."


def test_a_suite_with_any_name_lands_in_exactly_one_part() -> None:
    names = [chr(letter) for letter in (*range(ord("A"), ord("Z") + 1), *range(ord("a"), ord("z") + 1))] + ["_", "É"]
    for module in ("JRBarAppTests", "JRBarCoreTests", "JRBarNewTests"):
        for name in names:
            assert len(parts._chosen_by(f"{module}.{name}Tests/works()", parts.PARTS)) == 1


def test_check_names_a_suite_that_no_part_runs() -> None:
    """The total still adds up here, so only the names can show the gap."""
    split = {part: runs for part, runs in parts.PARTS.items() if part != "app M-N"}
    ran = {"app A-L": 2, "app O-Q": 2, "rest": 3}
    assert sum(ran.values()) == sum(_RAN.values())
    with pytest.raises(SystemExit, match=r"JRBarAppTests\.MenuBarTests: no part runs it"):
        parts.check(_LISTED, ran, split)


def test_check_names_a_suite_that_two_parts_run() -> None:
    split = {**parts.PARTS, "app M-N": [(r"^JRBarAppTests\.[L-P]", "")]}
    with pytest.raises(SystemExit, match=r"JRBarAppTests\.PaletteTests: runs more than once \(app M-N, app O-Q\)"):
        parts.check(_LISTED, _RAN, split)


def test_check_refuses_a_missed_test_that_another_part_makes_up_for() -> None:
    with pytest.raises(SystemExit, match="app A-L: ran 1 tests, but it should run 2"):
        parts.check(_LISTED, {**_RAN, "app A-L": 1, "rest": 4})


def test_check_refuses_a_missing_part() -> None:
    with pytest.raises(SystemExit, match="got app A-L, app M-N, app O-Q"):
        parts.check(_LISTED, {part: ran for part, ran in _RAN.items() if part != "rest"})


def test_check_refuses_an_empty_list() -> None:
    with pytest.raises(SystemExit, match="empty"):
        parts.check("\n", _RAN)


def test_the_commands_pass_counts_from_the_parts_to_the_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    listed = tmp_path / "list.txt"
    listed.write_text(_LISTED, encoding="utf-8")
    files = []
    for part, ran in _RAN.items():
        log = tmp_path / "tests.log"
        log.write_text(f"\u2714 Test run with {ran} tests in 1 suite passed after 1.0 seconds.\n", encoding="utf-8")
        parts.main(["count", part, str(log)])
        files.append(tmp_path / f"{part}.txt")
        files[-1].write_text(capsys.readouterr().out, encoding="utf-8")

    parts.main(["check", str(listed), *map(str, files)])
    assert "All 7 tests" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="two counts for the part rest"):
        parts.main(["check", str(listed), *map(str, files), str(files[-1])])
