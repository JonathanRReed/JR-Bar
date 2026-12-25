"""A station builds what the worktree holds now, and never touches the worktree."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import swift_station as station

_SCRIPTS = Path(station.__file__).parent
_SETTINGS = {"path": "/station/app", "swift": "6.3.3"}

#: Stands in for `swift`: notes the call and leaves a product, like a build.
_FAKE_SWIFT = """#!/bin/sh
[ "$1" = --version ] && { echo "${FAKE_SWIFT_VERSION:-6.3.3}"; exit 0; }
mkdir -p .build && echo "$PWD: $*$SWIFTPM_BUILD_DIR" >> .build/calls && exit "${FAKE_SWIFT_STATUS:-0}"
"""


def _git(root: Path, *command: str) -> None:
    subprocess.run(["git", *command], cwd=root, check=True, capture_output=True)


@pytest.fixture
def worktree(tmp_path: Path) -> Path:
    root = tmp_path / "worktree"
    (root / "app" / "Sources").mkdir(parents=True)
    (root / "scripts").mkdir()
    for name in ("swift_station.py", "swift_build_cache.py"):
        shutil.copy(_SCRIPTS / name, root / "scripts" / name)
    (root / "app" / "Package.swift").write_text("// package\n", encoding="utf-8")
    (root / "app" / "Sources" / "One.swift").write_text("let one = 1\n", encoding="utf-8")
    (root / "app" / "Sources" / "Two.swift").write_text("let two = 2\n", encoding="utf-8")
    (root / ".gitignore").write_text("*.log\n.build/\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    return root


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    folder = tmp_path / "stations" / "0"
    folder.mkdir(parents=True)
    return folder


def _snapshot(root: Path) -> dict[str, tuple[int, int, bytes]]:
    """Every file with its time and content; git's own folder too."""
    return {
        str(file.relative_to(root)): (file.lstat().st_mtime_ns, file.lstat().st_mode, file.read_bytes())
        for file in sorted(root.rglob("*")) if file.is_file()
    }


def _run(worktree: Path, tmp_path: Path, *command: str, **extra: str) -> subprocess.CompletedProcess[str]:
    tools = tmp_path / "tools"
    if not tools.exists():
        tools.mkdir()
        for name, text in {"swift": _FAKE_SWIFT, "xcrun": "#!/bin/sh\necho 26\n",
                           "xcode-select": "#!/bin/sh\necho /Xcode\n"}.items():
            (tools / name).write_text(text, encoding="utf-8")
            (tools / name).chmod(0o755)
    environment = {
        "PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(tmp_path / "home"),
        "JRBAR_STATIONS_DIR": str(tmp_path / "stations"), **extra,
    }
    return subprocess.run(
        [sys.executable, str(worktree / "scripts" / "swift_station.py"), *command],
        env=environment, capture_output=True, text=True, timeout=60,
    )


def test_a_run_builds_in_the_station_and_leaves_the_worktree_as_it_was(worktree: Path, tmp_path: Path) -> None:
    before = _snapshot(worktree)

    result = _run(worktree, tmp_path, "test", "--filter", "SomeSuite", SWIFTPM_BUILD_DIR=str(worktree / "out"))

    assert result.returncode == 0, result.stderr
    app = tmp_path / "stations" / "0" / "app"
    assert (app / ".build" / "calls").read_text(encoding="utf-8") == f"{app.resolve()}: test --filter SomeSuite\n"
    assert _snapshot(worktree) == before


def test_the_status_of_swift_is_passed_on(worktree: Path, tmp_path: Path) -> None:
    assert _run(worktree, tmp_path, "test", FAKE_SWIFT_STATUS="3").returncode == 3


def test_another_compiler_builds_from_nothing_and_the_same_one_does_not(worktree: Path, tmp_path: Path) -> None:
    calls = tmp_path / "stations" / "0" / "app" / ".build" / "calls"
    _run(worktree, tmp_path, "build")
    assert "from nothing" not in _run(worktree, tmp_path, "build").stderr
    assert len(calls.read_text(encoding="utf-8").splitlines()) == 2

    result = _run(worktree, tmp_path, "build", FAKE_SWIFT_VERSION="6.4")

    assert "building from nothing, because these differ: swift" in result.stderr
    assert len(calls.read_text(encoding="utf-8").splitlines()) == 1


@pytest.mark.parametrize("command", [
    (), ("run",), ("package", "clean"), ("build", "--scratch-path", "x"), ("build", "--package-path=x"),
    ("test", "--skip-build"),
])
def test_what_would_use_another_folder_or_another_worktrees_build_is_refused(
    worktree: Path, tmp_path: Path, command: tuple[str, ...],
) -> None:
    assert _run(worktree, tmp_path, *command).returncode != 0
    assert not (tmp_path / "stations").exists()


@pytest.mark.parametrize("name", ["app", "APP/New", "stations"])
def test_a_station_folder_inside_the_worktree_is_refused(worktree: Path, tmp_path: Path, name: str) -> None:
    result = _run(worktree, tmp_path, "build", JRBAR_STATIONS_DIR=str(worktree / name))
    assert result.returncode != 0 and "outside this worktree" in result.stderr


def test_a_folder_with_something_else_in_it_is_refused(worktree: Path, tmp_path: Path) -> None:
    draft = tmp_path / "mine" / "0" / "draft.txt"
    draft.parent.mkdir(parents=True)
    draft.touch()
    for command in ("build", "clear"):
        _run(worktree, tmp_path, command, JRBAR_STATIONS_DIR=str(tmp_path / "mine"))
        assert [file.name for file in (tmp_path / "mine").rglob("*")] == ["0", "draft.txt"]


def test_a_package_that_is_a_link_is_refused(worktree: Path, tmp_path: Path) -> None:
    _run(worktree, tmp_path, "build")
    other = tmp_path / "other"
    (worktree / "app").rename(other)
    (other / ".build").mkdir()
    (worktree / "app").symlink_to(other)
    result = _run(worktree, tmp_path, "build")
    assert result.returncode != 0 and "app/ is a link" in result.stderr
    assert list((other / ".build").iterdir()) == []


@pytest.mark.parametrize(("name", "value"), [
    ("JRBAR_STATIONS", "two"), ("JRBAR_STATIONS", "inf"), ("JRBAR_STATIONS_GB", "nan"), ("JRBAR_STATIONS_GB", "-1"),
])
def test_a_setting_that_is_no_size_is_refused(worktree: Path, tmp_path: Path, name: str, value: str) -> None:
    result = _run(worktree, tmp_path, "build", **{name: value})
    assert result.stderr == f"{name} must be a number above 0\n"


def test_clear_deletes_the_stations_and_says_so(worktree: Path, tmp_path: Path) -> None:
    assert "no stations" in _run(worktree, tmp_path, "clear").stdout
    assert _run(worktree, tmp_path, "build", JRBAR_STATIONS="", JRBAR_STATIONS_GB="").returncode == 0
    assert "Freed" in _run(worktree, tmp_path, "clear").stdout
    assert not (tmp_path / "stations" / "0").exists()


def test_only_what_differs_is_copied(worktree: Path, tree: Path) -> None:
    station.mirror(worktree, tree)
    two = tree / "app" / "Sources" / "Two.swift"
    os.utime(two, ns=(1, 1))
    # Same length and an old time: only the content tells it apart.
    one = worktree / "app" / "Sources" / "One.swift"
    one.write_text("let one = 9\n", encoding="utf-8")
    os.utime(one, ns=(1, 1))

    assert station.mirror(worktree, tree) == (1, 0)

    copy = tree / "app" / "Sources" / "One.swift"
    assert copy.read_text(encoding="utf-8") == "let one = 9\n"
    assert copy.stat().st_mtime_ns > 1, "Swift must see it as changed"
    assert two.stat().st_mtime_ns == 1, "Swift must see it as unchanged"


def test_new_deleted_and_ignored_files(worktree: Path, tree: Path) -> None:
    station.mirror(worktree, tree)
    build = tree / "app" / ".build" / "product"
    build.parent.mkdir()
    build.touch()
    (worktree / "app" / "Sources" / "New.swift").write_text("let new = 3\n", encoding="utf-8")
    (worktree / "app" / "Sources" / "Two.swift").unlink()
    (worktree / "run.log").touch()

    assert station.mirror(worktree, tree) == (1, 1)

    assert (tree / "app" / "Sources" / "New.swift").exists()
    assert not (tree / "app" / "Sources" / "Two.swift").exists()
    assert not (tree / "run.log").exists()
    assert build.exists()


def test_a_file_that_became_executable_is_copied(worktree: Path, tree: Path) -> None:
    station.mirror(worktree, tree)
    (worktree / "app" / "Package.swift").chmod(0o755)
    assert station.mirror(worktree, tree) == (1, 0)


def test_a_link_from_an_earlier_branch_never_leads_a_copy_back(worktree: Path, tree: Path) -> None:
    """One branch links a folder, the next has a real one in its place."""
    target = worktree / "app" / "Sources"
    (worktree / "linked").symlink_to(target)
    station.mirror(worktree, tree)
    assert (tree / "linked").is_symlink()
    (worktree / "linked").unlink()
    (worktree / "linked").mkdir()
    (worktree / "linked" / "One.swift").write_text("let other = 1\n", encoding="utf-8")

    station.mirror(worktree, tree)

    assert (target / "One.swift").read_text(encoding="utf-8") == "let one = 1\n"
    assert (tree / "linked" / "One.swift").read_text(encoding="utf-8") == "let other = 1\n"


def test_a_folder_that_became_a_file(worktree: Path, tree: Path) -> None:
    (worktree / "thing").mkdir()
    (worktree / "thing" / "a").touch()
    station.mirror(worktree, tree)
    shutil.rmtree(worktree / "thing")
    (worktree / "thing").write_text("now a file\n", encoding="utf-8")
    station.mirror(worktree, tree)
    assert (tree / "thing").read_text(encoding="utf-8") == "now a file\n"


def test_a_folder_that_moved_and_left_a_link(worktree: Path, tree: Path) -> None:
    """Git still lists the old names, and they can be read through the link."""
    station.mirror(worktree, tree)
    (worktree / "app" / "Sources").rename(worktree / "app" / "Moved")
    (worktree / "app" / "Sources").symlink_to("Moved")
    station.mirror(worktree, tree)
    assert (tree / "app" / "Sources").is_symlink()
    assert (tree / "app" / "Moved" / "One.swift").is_file()
    assert station.mirror(worktree, tree) == (0, 0)


def test_a_deleted_folder_leaves_no_empty_one(worktree: Path, tree: Path) -> None:
    fixtures = worktree / "app" / "Fixtures" / "deep"
    fixtures.mkdir(parents=True)
    (fixtures / "a").touch()
    station.mirror(worktree, tree)
    shutil.rmtree(worktree / "app" / "Fixtures")
    station.mirror(worktree, tree)
    assert not (tree / "app" / "Fixtures").exists()


@pytest.mark.parametrize("name", ["accent-é.txt", "return\r.txt", "line\n.txt", "-dash 'quote'.txt"])
def test_odd_file_names_are_copied(worktree: Path, tree: Path, name: str) -> None:
    (worktree / name).touch()
    station.mirror(worktree, tree)
    assert (tree / name).exists()
    assert station.mirror(worktree, tree) == (0, 0)


def test_a_build_folder_that_is_a_link_is_not_copied(worktree: Path, tree: Path, tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()
    (worktree / "app" / ".build").symlink_to(tmp_path / "elsewhere")
    station.mirror(worktree, tree)
    assert not (tree / "app" / ".build").is_symlink()


@pytest.mark.parametrize(("notes", "reason"), [
    (None, "it has no usable notes"),
    ("not json", "it has no usable notes"),
    (json.dumps({"settings": {**_SETTINGS, "path": "/moved/app"}, "used": 5}), "these differ: path"),
    (json.dumps({"settings": _SETTINGS, "used": 11}), "this machine's clock is behind its last run"),
    (json.dumps({"settings": _SETTINGS, "used": 5}), None),
])
def test_a_stale_build_is_thrown_away(tmp_path: Path, notes: str | None, reason: str | None) -> None:
    (tmp_path / ".build").mkdir()
    file = tmp_path / "notes.json"
    if notes:
        file.write_text(notes, encoding="utf-8")
    assert station.drop_stale_build(tmp_path, file, _SETTINGS, now=10) == reason
    assert (tmp_path / ".build").exists() == (reason is None)


@pytest.fixture
def three(tmp_path: Path) -> Path:
    """Stations 0, 1 and 2 of about 100 kB; 1 was used longest ago."""
    for number, used in ((0, 20), (1, 10), (2, 30)):
        (tmp_path / str(number)).mkdir()
        (tmp_path / str(number) / "product").write_bytes(os.urandom(100_000))
        (tmp_path / f"{number}.lock").touch()
        (tmp_path / f"{number}.json").write_text(json.dumps({"settings": {}, "used": used}), encoding="utf-8")
    return tmp_path


def _left(base: Path) -> list[str]:
    return sorted(path.name for path in base.iterdir() if path.is_dir())


def test_the_size_limit_deletes_the_station_used_longest_ago(three: Path) -> None:
    assert station.trim(three, 1_000_000) == []
    assert station.trim(three, 250_000) == [1]
    assert _left(three) == ["0", "2"]
    assert station.trim(three, 0) == [0, 2]


def test_a_killed_delete_leaves_nothing_that_is_trusted(three: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def killed(*_: object, **__: object) -> None:
        raise KeyboardInterrupt
    monkeypatch.setattr(station.shutil, "rmtree", killed)
    with pytest.raises(KeyboardInterrupt):
        station.clear(three)
    assert not (three / "0.json").exists()


def test_a_killed_fresh_start_leaves_nothing_that_is_trusted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def killed(*_: object, **__: object) -> None:
        raise KeyboardInterrupt
    (tmp_path / ".build").mkdir()
    notes = tmp_path / "notes.json"
    notes.write_text(json.dumps({"settings": _SETTINGS, "used": 5}), encoding="utf-8")
    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(station.shutil, "rmtree", killed)
        station.drop_stale_build(tmp_path, notes, {**_SETTINGS, "swift": "6.4"}, now=10)
    assert station.drop_stale_build(tmp_path, notes, _SETTINGS, now=10) == "it has no usable notes"


def test_a_station_that_could_not_be_deleted_is_not_called_deleted(
    three: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(station.shutil, "rmtree", lambda *_, **__: None)
    assert station.trim(three, 0) == []
    assert station.clear(three) == f"Freed 0.0 GB in {three}. Not deleted, in use or protected: 0, 1, 2."


def test_a_station_in_use_is_neither_trimmed_nor_cleared(three: Path) -> None:
    with open(three / "1.lock", "w", encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert station.trim(three, 250_000) == [0]
        assert "in use or protected: 1." in station.clear(three)
        assert _left(three) == ["1"]
        number, lock = station.take(three, 2)
        lock.close()
        assert number == 0
    station.clear(three)
    assert _left(three) == []


def test_clear_leaves_what_it_did_not_make(three: Path) -> None:
    (three / "mine").mkdir()
    station.clear(three)
    assert _left(three) == ["mine"]
