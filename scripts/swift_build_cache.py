"""Let a CI run continue from the Swift build of an earlier run.

SwiftPM compares file times, and a fresh checkout gives every file a new one,
so a restored `.build` would be compiled again from the start.

`key` prints what a build depends on besides the sources, as a short hash. The
values themselves go to the log.
`record` notes the content and time of every source file, before the build.
`restore` runs after `.build` came back from the cache. A file with the same
content gets its recorded time back. A changed or new file is marked as
changed now, so it can never look older than the build. If the checkout path
or the settings differ, `.build` is deleted and the build starts from nothing:
tests find sources through `#filePath`, which is compiled in. The same happens
if this machine's clock is behind the saved build.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOTES = "source-times.json"


def settings(package: Path) -> dict[str, str]:
    """Everything outside the sources that changes what the compiler makes."""

    def tool(*command: str) -> str:
        return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()

    return {
        "path": str(package.resolve()),
        "manifest": hashlib.sha256((package / "Package.swift").read_bytes()).hexdigest(),
        "swift": tool("swift", "--version"),
        "xcode": tool("xcode-select", "-p"),
        "sdk": tool("xcrun", "--sdk", "macosx", "--show-sdk-build-version"),
        # Package.swift reads the first two; the image holds the system headers.
        **{name: os.environ.get(name, "") for name in (
            "DEVELOPER_DIR", "JRBAR_SPARKLE_FRAMEWORK_DIR", "ImageVersion", "SWIFT_BUILD_FLAGS",
        )},
    }


def key(values: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:20]


def _sources(package: Path) -> dict[str, Path]:
    listed = subprocess.run(["git", "ls-files", "-z", "."], cwd=package, capture_output=True, text=True, check=True)
    files = {name: package / name for name in listed.stdout.split("\0") if name}
    return {name: file for name, file in files.items() if file.is_file() and not file.is_symlink()}


def _content(file: Path) -> str:
    executable = "x" if file.stat().st_mode & 0o100 else "-"
    return executable + hashlib.sha256(file.read_bytes()).hexdigest()


def record(package: Path, values: dict[str, str]) -> int:
    files = {name: [_content(file), file.stat().st_mtime_ns] for name, file in _sources(package).items()}
    build = package / ".build"
    build.mkdir(exist_ok=True)
    (build / NOTES).write_text(json.dumps({"settings": values, "files": files}), encoding="utf-8")
    return len(files)


def _newest(build: Path) -> int:
    """Swift takes a module older than the last build as unchanged, so what
    this machine compiles must be newer than everything in the saved build."""
    return max(os.lstat(os.path.join(folder, name)).st_mtime_ns for folder, _, names in os.walk(build) for name in names)


def restore(package: Path, values: dict[str, str]) -> str:
    build = package / ".build"
    try:
        notes = json.loads((build / NOTES).read_text(encoding="utf-8"))
        before, known = dict(notes["settings"]), dict(notes["files"])
    except (OSError, ValueError, KeyError, TypeError):
        before, known = None, {}
    now = time.time_ns()
    if before != values or _newest(build) >= now:
        reason = "no usable build was restored"
        if before == values:
            reason = "this machine's clock is behind the saved build"
        elif before is not None:
            reason = "these differ: " + ", ".join(sorted(k for k in values | before if values.get(k) != before.get(k)))
        if build.exists():
            shutil.rmtree(build)
        return f"Building from nothing, because {reason}."

    changed = []
    sources = _sources(package)
    for name, file in sources.items():
        content, recorded = known.get(name, (None, None))
        same = content == _content(file)
        os.utime(file, ns=(now, recorded if same else now))
        if not same:
            changed.append(name)
    gone = sorted(known.keys() - sources.keys())
    return "\n".join([
        f"Continuing an earlier build: {len(sources) - len(changed)} files unchanged, "
        f"{len(changed)} changed or new, {len(gone)} deleted.",
        *(f"  changed: {name}" for name in sorted(changed)[:40]),
        *(f"  deleted: {name}" for name in gone[:40]),
    ])


def main(argv: list[str]) -> None:
    package = ROOT / "app"
    if argv == ["key"]:
        values = settings(package)
        print(json.dumps(values, indent=2), file=sys.stderr)
        print(key(values))
    elif argv == ["record"]:
        print(f"Recorded {record(package, settings(package))} source files.")
    elif argv == ["restore"]:
        print(restore(package, settings(package)))
    else:
        raise SystemExit("usage: swift_build_cache.py key | record | restore")


if __name__ == "__main__":
    main(sys.argv[1:])
