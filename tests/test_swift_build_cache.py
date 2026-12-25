"""Continuing an earlier Swift build must never hide a changed file."""

from __future__ import annotations

import os
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from scripts import swift_build_cache as cache

_BUILD_TIME = 1_700_000_000_000_000_000
_SETTINGS = {"path": "/work/app", "swift": "6.3.3"}


@pytest.fixture
def package(tmp_path: Path) -> Path:
    """A package as it was built and recorded, then checked out again."""
    root = tmp_path / "app"
    root.mkdir()
    for name in ("Same.swift", "Edited.swift", "Deleted.swift", "Script.sh"):
        (root / name).write_text(f"let name = \"{name}\"\n", encoding="utf-8")
        os.utime(root / name, ns=(_BUILD_TIME, _BUILD_TIME))
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    assert cache.record(root, _SETTINGS) == 4
    for file in root.glob("*.s*"):
        os.utime(file)
    return root


def _time(file: Path) -> int:
    return file.stat().st_mtime_ns


def test_only_unchanged_files_get_their_old_time_back(package: Path) -> None:
    (package / "Deleted.swift").unlink()
    (package / "New.swift").write_text("let new = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "New.swift"], cwd=package, check=True)
    edited = package / "Edited.swift"
    edited.write_text("let name = \"Edited.Swift\"\n", encoding="utf-8")

    report = cache.restore(package, _SETTINGS)

    assert _time(package / "Same.swift") == _BUILD_TIME
    assert _time(edited) > _BUILD_TIME
    assert _time(package / "New.swift") > _BUILD_TIME
    assert "2 files unchanged, 2 changed or new, 1 deleted" in report
    assert "changed: Edited.swift" in report and "deleted: Deleted.swift" in report


@pytest.mark.parametrize("old", [_BUILD_TIME, _BUILD_TIME - 10**9], ids=["recorded time", "older"])
def test_a_changed_file_with_an_old_time_still_counts_as_changed(package: Path, old: int) -> None:
    """Same length and an old time: only the content tells it apart."""
    edited = package / "Edited.swift"
    size = edited.stat().st_size
    edited.write_text("let name = \"Edited.sWift\"\n", encoding="utf-8")
    assert edited.stat().st_size == size
    os.utime(edited, ns=(old, old))

    cache.restore(package, _SETTINGS)

    assert _time(edited) > _BUILD_TIME


def test_a_file_that_became_executable_counts_as_changed(package: Path) -> None:
    (package / "Script.sh").chmod(0o755)
    cache.restore(package, _SETTINGS)
    assert _time(package / "Script.sh") > _BUILD_TIME


@pytest.mark.parametrize("name", ["path", "swift", "JRBAR_SPARKLE_FRAMEWORK_DIR"])
def test_another_path_or_setting_builds_from_nothing(package: Path, name: str) -> None:
    report = cache.restore(package, {**_SETTINGS, name: "other"})
    assert report == f"Building from nothing, because these differ: {name}."
    assert not (package / ".build").exists()
    assert _time(package / "Same.swift") > _BUILD_TIME


def test_a_build_from_the_future_is_thrown_away(package: Path) -> None:
    """Swift skips what looks older than the last build. With a clock behind
    the saved build, freshly compiled modules would look like that."""
    module = package / ".build" / "debug" / "Core.swiftmodule"
    module.parent.mkdir()
    module.touch()
    ahead = time.time_ns() + 60 * 10**9
    os.utime(module, ns=(ahead, ahead))

    report = cache.restore(package, _SETTINGS)

    assert report == "Building from nothing, because this machine's clock is behind the saved build."
    assert not (package / ".build").exists()
    assert _time(package / "Same.swift") > _BUILD_TIME


@pytest.mark.parametrize(
    "notes",
    [None, "", "{}", "null", "[]", '{"settings": [1], "files": {}}', '{"settings": {}, "files": null}'],
    ids=["missing", "empty", "incomplete", "null", "list", "settings no object", "files no object"],
)
def test_a_build_without_usable_notes_is_thrown_away(package: Path, notes: str | None) -> None:
    if notes is None:
        (package / ".build" / cache.NOTES).unlink()
    else:
        (package / ".build" / cache.NOTES).write_text(notes, encoding="utf-8")
    assert "no usable build was restored" in cache.restore(package, _SETTINGS)
    assert not (package / ".build").exists()


def test_the_key_follows_every_setting() -> None:
    assert cache.key(_SETTINGS) == cache.key(dict(reversed(_SETTINGS.items())))
    assert cache.key(_SETTINGS) != cache.key({**_SETTINGS, "swift": "6.4.0"})


@pytest.fixture
def real_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., dict[str, str]]:
    """What `settings` says about a package, with the tools' answers fixed."""
    package = tmp_path / "app"
    package.mkdir()

    def read(manifest: str = "// one\n", tools: str = "", **environment: str) -> dict[str, str]:
        (package / "Package.swift").write_text(manifest, encoding="utf-8")
        monkeypatch.setattr(cache.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(
            command, 0, stdout=" ".join(command) + (" changed" if tools and tools in command else "")))
        with monkeypatch.context() as patch:
            for name in _ENVIRONMENT:
                patch.setenv(name, environment.get(name, "usual"))
            return cache.settings(package)

    return read


_ENVIRONMENT = ("DEVELOPER_DIR", "JRBAR_SPARKLE_FRAMEWORK_DIR", "ImageVersion", "SWIFT_BUILD_FLAGS")


@pytest.mark.parametrize(("setting", "change"), [
    ("manifest", {"manifest": "// two\n"}),
    ("swift", {"tools": "swift"}),
    ("xcode", {"tools": "xcode-select"}),
    ("sdk", {"tools": "xcrun"}),
    *((name, {name: "other"}) for name in _ENVIRONMENT),
])
def test_everything_that_changes_the_compiler_output_is_in_the_key(
    real_settings: Callable[..., dict[str, str]], setting: str, change: dict[str, str],
) -> None:
    """Forced past a changed flag, a build kept a stale test file."""
    usual, changed = real_settings(), real_settings(**change)
    assert {name for name in usual if usual[name] != changed[name]} == {setting}
    assert cache.key(usual) != cache.key(changed)


def test_the_key_holds_the_path_and_every_variable_the_manifest_reads(
    real_settings: Callable[..., dict[str, str]], tmp_path: Path,
) -> None:
    held = real_settings()
    assert held["path"] == str((tmp_path / "app").resolve())
    manifest = (cache.ROOT / "app" / "Package.swift").read_text(encoding="utf-8")
    read = set(re.findall(r'environment\["([^"]+)"\]', manifest))
    # A new way to read the environment needs a look at the key as well.
    assert manifest.count("environment") == len(re.findall(r'environment\["', manifest))
    assert read and read <= held.keys()
