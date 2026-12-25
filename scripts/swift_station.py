#!/usr/bin/env python3
"""Build or test the Swift package in a warm folder that outlives a worktree.

A new worktree has no `.build`, so its first `swift build` compiles the whole
app and its tests. A station is a copy of the repository in the user's cache
folder that keeps its `.build`. Before each run it is made equal to this
worktree: only files whose content differs are copied in, and files this
worktree doesn't have are removed. Swift then compiles what those files touch.
The command itself never writes to the worktree. The products stay in the
station, so package and sign from `app/` as before.

    scripts/swift_station.py build --build-tests
    scripts/swift_station.py test --filter SomeSuite
    scripts/swift_station.py clear       delete every station not in use

The build folder is deleted and made again when it can't be trusted: another
compiler, Xcode, SDK or build setting, or a clock that is behind the last
run. After each run the stations used longest ago are deleted until all of
them together fit in the size limit.

    JRBAR_STATIONS       how many runs may go at the same time (2)
    JRBAR_STATIONS_GB    how much the stations may keep between runs (12)
    JRBAR_STATIONS_DIR   where they are (~/Library/Caches/jrbar-swift-stations)
"""

from __future__ import annotations

import fcntl
import filecmp
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterable
from pathlib import Path
from typing import TextIO

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if __name__ == "__main__":
    # The next import would otherwise leave a `__pycache__` in the worktree.
    sys.dont_write_bytecode = True

from scripts.swift_build_cache import settings  # noqa: E402

#: The first three would point Swift at a folder outside the station. The last
#: would test what is in the station already, maybe another worktree's code.
REFUSED = ("--package-path", "--scratch-path", "--build-path", "--skip-build")
#: Says a folder was made here, so what is in it may be deleted.
MARKER = "made-by-swift-station"


def wanted(root: Path) -> set[str]:
    """Tracked files and new ones git doesn't ignore, as they are on disk now."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root, capture_output=True, check=True,
    ).stdout.split(b"\0")
    names = {os.fsdecode(name) for name in listed if name}
    # Git still lists the files of a folder that was replaced by a link.
    linked = {folder for folder in _folders(names) if (root / folder).is_symlink()}
    return {
        name for name in names
        if Path(name).parts[:2] != ("app", ".build")
        and linked.isdisjoint(_folders([name]))
        and ((root / name).is_symlink() or (root / name).is_file())
    }


def _folders(names: Iterable[str]) -> set[str]:
    return {str(folder) for name in names for folder in Path(name).parents} - {"."}


def _same(source: Path, copy: Path) -> bool:
    if source.is_symlink() or copy.is_symlink():
        return source.is_symlink() and copy.is_symlink() and os.readlink(source) == os.readlink(copy)
    return (
        copy.is_file()
        and source.stat().st_mode & 0o777 == copy.stat().st_mode & 0o777
        and filecmp.cmp(source, copy, shallow=False)
    )


def mirror(root: Path, tree: Path) -> tuple[int, int]:
    """Make `tree` equal to `root` and say how many entries were copied and removed.

    Removing comes first: a link left by another branch could otherwise lead a
    copy out of the station.
    """
    names = wanted(root)
    needed = _folders(names) | {"app"}
    removed = 0
    for folder, folders, files in os.walk(tree):
        here = Path(folder).relative_to(tree)
        for name in list(folders):
            entry = here / name
            if entry == Path("app/.build"):
                folders.remove(name)
            elif (tree / entry).is_symlink():
                folders.remove(name)
                files.append(name)
            elif str(entry) not in needed:
                folders.remove(name)
                shutil.rmtree(tree / entry)
                removed += 1
        for name in files:
            if str(here / name) not in names:
                (tree / here / name).unlink()
                removed += 1
    copied = 0
    for name in sorted(names):
        source, copy = root / name, tree / name
        if _same(source, copy):
            continue
        copy.unlink(missing_ok=True)
        copy.parent.mkdir(parents=True, exist_ok=True)
        # The copy gets the time of copying, so Swift sees it as changed.
        shutil.copyfile(source, copy, follow_symlinks=False)
        if not source.is_symlink():
            shutil.copymode(source, copy)
        copied += 1
    return copied, removed


def drop_stale_build(package: Path, notes: Path, values: dict[str, str], now: float) -> str | None:
    """Delete a build folder that can't be trusted and say why. Swift itself
    handles changed sources and a changed Package.swift."""
    build = package / ".build"
    if not build.exists():
        return None
    try:
        before = json.loads(notes.read_text(encoding="utf-8"))
        known, used = dict(before["settings"]), float(before["used"])
    except (OSError, ValueError, KeyError, TypeError):
        reason = "it has no usable notes"
    else:
        differ = sorted(name for name in values | known if values.get(name) != known.get(name))
        if differ:
            reason = "these differ: " + ", ".join(differ)
        elif used > now:
            reason = "this machine's clock is behind its last run"
        else:
            return None
    # The notes go first: without them, what a killed delete leaves is not trusted.
    notes.unlink(missing_ok=True)
    shutil.rmtree(build)
    return reason


def _lock(base: Path, number: int, *, wait: bool = False) -> TextIO | None:
    handle = open(base / f"{number}.lock", "w", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BlockingIOError:
        handle.close()
        return None
    return handle


def take(base: Path, count: int) -> tuple[int, TextIO]:
    """The first free station, or a wait for one of them."""
    for number in range(count):
        if lock := _lock(base, number):
            return number, lock
    number = os.getpid() % count
    print(f"[swift station] all {count} are in use, waiting for number {number}", file=sys.stderr, flush=True)
    lock = _lock(base, number, wait=True)
    assert lock is not None
    return number, lock


def _numbers(base: Path) -> list[int]:
    """Stations that hold something. A lock file outlives its station."""
    locks = (file.stem for file in base.glob("*.lock"))
    return sorted(int(name) for name in locks if name.isdigit() and (base / name).is_dir())


def _size(folder: Path) -> int:
    total = 0
    for here, _, names in os.walk(folder):
        for name in names:
            try:
                total += os.lstat(os.path.join(here, name)).st_blocks * 512
            except FileNotFoundError:  # a build is running there
                continue
    return total


def _used(base: Path, number: int) -> float:
    try:
        return float(json.loads((base / f"{number}.json").read_text(encoding="utf-8"))["used"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0


def _delete(base: Path, number: int) -> bool:
    # The notes go first, as in `drop_stale_build`.
    (base / f"{number}.json").unlink(missing_ok=True)
    shutil.rmtree(base / str(number), ignore_errors=True)
    return not (base / str(number)).exists()


def trim(base: Path, limit: float) -> list[int]:
    """Delete stations, the one used longest ago first, until the rest fit."""
    sizes = {number: _size(base / str(number)) for number in _numbers(base)}
    deleted = []
    for number in sorted(sizes, key=lambda number: _used(base, number)):
        if sum(sizes.values()) <= limit:
            break
        if lock := _lock(base, number):
            with lock:
                if _delete(base, number):
                    del sizes[number]
                    deleted.append(number)
    return deleted


def clear(base: Path) -> str:
    freed, kept = 0, []
    for number in _numbers(base):
        if lock := _lock(base, number):
            with lock:
                size = _size(base / str(number))
                if _delete(base, number):
                    freed += size
                    continue
        kept.append(str(number))
    left = f" Not deleted, in use or protected: {', '.join(kept)}." if kept else ""
    return f"Freed {freed / 1e9:.1f} GB in {base}.{left}"


def prepare(base: Path) -> None:
    """Make the folder for the stations. One that holds something else is
    refused, because a station deletes what it doesn't know."""
    if any(folder.exists() and folder.samefile(ROOT) for folder in (base, *base.parents)):
        raise SystemExit("JRBAR_STATIONS_DIR must be outside this worktree")
    base.mkdir(parents=True, exist_ok=True)
    if not (base / MARKER).exists():
        # The marker is always made first, so look again: another run may just have made it.
        if any(base.iterdir()) and not (base / MARKER).exists():
            raise SystemExit(f"{base} holds something else; JRBAR_STATIONS_DIR needs a folder of its own")
        (base / MARKER).touch()


def run(root: Path, base: Path, command: list[str], *, count: int, limit: float) -> int:
    if (root / "app").is_symlink():
        raise SystemExit("app/ is a link here, so Swift would build outside the station")
    number, lock = take(base, count)
    with lock:
        tree, notes = base / str(number), base / f"{number}.json"
        package = tree / "app"
        started = time.monotonic()
        tree.mkdir(exist_ok=True)
        copied, removed = mirror(root, tree)
        values = settings(package)
        del values["manifest"]
        stale = drop_stale_build(package, notes, values, time.time())
        if stale:
            print(f"[swift station {number}] building from nothing, because {stale}", file=sys.stderr)
        print(
            f"[swift station {number}] {copied} files copied in, {removed} removed, "
            f"{time.monotonic() - started:.1f} s", file=sys.stderr, flush=True,
        )
        notes.write_text(json.dumps({"settings": values, "used": time.time()}), encoding="utf-8")
        # Swift holds the lock too, so killing this script can't free a station that is still building.
        environment = {name: value for name, value in os.environ.items() if name != "SWIFTPM_BUILD_DIR"}
        status = subprocess.run(
            ["swift", *command], cwd=package, env=environment, pass_fds=(lock.fileno(),),
        ).returncode
        notes.write_text(json.dumps({"settings": values, "used": time.time()}), encoding="utf-8")
    for deleted in trim(base, limit):
        print(f"[swift station {deleted}] deleted, over the limit of {limit / 1e9:g} GB", file=sys.stderr)
    return status


def _setting(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name) or default)
    except ValueError:
        value = 0
    if not 0 < value < float("inf"):  # also refuses nan
        raise SystemExit(f"{name} must be a number above 0")
    return value


def main(argv: list[str]) -> int:
    base = Path(os.environ.get("JRBAR_STATIONS_DIR") or "~/Library/Caches/jrbar-swift-stations").expanduser().resolve()
    if argv == ["clear"]:
        print(clear(base) if (base / MARKER).exists() else f"There are no stations in {base}.")
        return 0
    if not argv or argv[0] not in ("build", "test"):
        raise SystemExit("usage: swift_station.py build|test [swift options] | clear")
    if refused := [option for option in argv if option.split("=")[0] in REFUSED]:
        raise SystemExit(f"a station can't take {', '.join(refused)}")
    count, limit = max(1, int(_setting("JRBAR_STATIONS", 2))), _setting("JRBAR_STATIONS_GB", 12) * 1e9
    prepare(base)
    return run(ROOT, base, argv, count=count, limit=limit)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
