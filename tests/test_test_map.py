"""`make fast` picks the tests that enter the code a change touched."""

from __future__ import annotations

import gzip
import json
import subprocess
from pathlib import Path

import pytest

from scripts import test_map

SOURCE = '''LIMIT = 3


def allowed(count):
    """Whether one more fits."""
    return count < LIMIT


def label(count):
    return f"{count} left"


class Queue:
    def add(self, item):
        self.items.append(item)
'''
TESTS = "def test_allowed(): pass\ndef test_label(): pass\ndef test_add(): pass\ndef test_everything(): pass\n"


@pytest.fixture
def repo(tmp_path) -> Path:
    for name, text in {"src/jrbar/queue.py": SOURCE, "tests/test_queue.py": TESTS, "tests/helper.py": "x = 1\n",
                       "tests/test_doc.py": "import helper\nPAGE = 'GUIDE.md'\n", "docs/GUIDE.md": "one\n"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    for command in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
        subprocess.run(["git", *command], cwd=tmp_path, check=True, timeout=30)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True).stdout.strip()
    tests = [[f"tests/test_queue.py::test_{name}", cost] for name, cost in
             (("allowed", 0.1), ("label", 0.1), ("add", 0.1), ("everything", 9.0))]
    covers = {"allowed": 0b1001, "label": 0b1010, "Queue.add": 0b1100}  # bit n is TESTS[n]
    body = {"commit": head, "tests": tests, "covers": {f"src/jrbar/queue.py::{k}": format(v, "x") for k, v in covers.items()}}
    test_map.map_path(tmp_path).write_bytes(gzip.compress(json.dumps(body).encode()))
    return tmp_path


def _edit(repo: Path, old: str, new: str) -> None:
    path = repo / "src/jrbar/queue.py"
    path.write_text(path.read_text().replace(old, new))


def _names(pick: test_map.Pick) -> set[str]:
    return {test.split("::")[-1] for test in pick.tests}


def test_a_changed_function_picks_its_own_tests_the_narrow_ones_first(repo) -> None:
    _edit(repo, "count < LIMIT", "count <= LIMIT")
    assert _names(test_map.pick(repo)) == {"test_allowed", "test_everything"}
    # Over the budget, the wide slow test is left out, and the answer says so.
    short = test_map.pick(repo, budget=1.0)
    assert _names(short) == {"test_allowed"}
    assert any("1 more tests" in note for note in short.notes)


def test_a_changed_constant_picks_the_tests_of_the_functions_that_use_it(repo) -> None:
    _edit(repo, "LIMIT = 3", "LIMIT = 4")
    assert "test_allowed" in _names(test_map.pick(repo))
    assert "test_label" not in _names(test_map.pick(repo))


def test_a_changed_local_picks_only_its_own_method(repo) -> None:
    _edit(repo, "self.items.append(item)", "count = item\n        self.items.append(count)")
    assert _names(test_map.pick(repo)) == {"test_add", "test_everything"}


def test_comments_and_docstrings_pick_nothing(repo) -> None:
    _edit(repo, '"""Whether one more fits."""', '"""Reworded."""  # and a comment')
    assert test_map.pick(repo).tests == ()


def test_new_code_no_test_has_entered_is_named(repo) -> None:
    _edit(repo, "class Queue:", "def fresh():\n    return 1\n\n\nclass Queue:")
    assert any("queue.py:fresh" in note for note in test_map.pick(repo).notes)


@pytest.mark.parametrize("name,expected", [
    ("tests/test_queue.py", {"tests/test_queue.py"}), ("tests/helper.py", {"tests/test_doc.py"}),
    ("docs/GUIDE.md", {"tests/test_doc.py"}),
])
def test_a_changed_test_helper_or_document_picks_the_files_that_use_it(repo, name, expected) -> None:
    (repo / name).write_text((repo / name).read_text() + "\n")
    assert set(test_map.pick(repo).tests) == expected


def test_without_a_map_there_is_no_pick(repo) -> None:
    test_map.map_path(repo).write_bytes(b"not a map")
    assert test_map.pick(repo) is None


def test_the_recorder_notes_what_each_test_enters_and_joins_cases(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(test_map.Recorder, "TOOL", 3)  # `make test-full` records this test too, in the usual slot
    recorder = test_map.Recorder(tmp_path / "part")
    recorder.start()
    try:
        for case in ("a", "b"):
            with recorder.test(f"tests/test_x.py::test_y[{case}]"):
                test_map.changed_functions("", "") if case == "a" else test_map.choose({}, [], [], 1.0)
    finally:
        recorder.stop()
    (test, (_seconds, functions)), = json.loads((tmp_path / "part").read_text()).items()
    assert test == "tests/test_x.py::test_y"
    assert {"scripts/test_map.py::changed_functions", "scripts/test_map.py::choose"} <= set(functions)
