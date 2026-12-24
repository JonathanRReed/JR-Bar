"""What local git shows about the folder a session ran in.

One question: which commits were made in this folder during the session, and
are they on the main branch? The folder's own HEAD log answers the first part,
so work done in another checkout or pulled in from elsewhere is not counted. A
commit somebody else made in the same folder at that time is. This is
evidence for the person to read, and nothing decides an outcome from it.

Every call only reads. It takes no lock, runs no hook, filter or signature
check, and asks for nothing over the network. A git call stops after two
seconds. A folder macOS protects can hold its first read until the person
answers, so only the review's own threads may call this.
"""

from __future__ import annotations

import os
import stat
import subprocess
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Final

GIT_TIMEOUT_SECONDS: Final = 2.0
#: The newest HEAD log entries and main branch commits one answer looks at.
MAX_ENTRIES: Final = 2000
#: The real binaries. ``/usr/bin/git`` is a shim that opens an install dialog
#: on a Mac without the command line tools.
GIT_PATHS: Final = (
    "/Library/Developer/CommandLineTools/usr/bin/git",
    "/Applications/Xcode.app/Contents/Developer/usr/bin/git",
    "/opt/homebrew/bin/git",
    "/usr/local/bin/git",
)
_MAIN_NAMES: Final = ("main", "master")
_COMMIT_ACTIONS: Final = ("commit", "cherry-pick")
#: A HEAD log time is a whole second.
_ROUNDING: Final = 1.0


class _NotRead(Exception):
    """Git gave no answer in time, or refused."""


def _run_git(folder: str, *args: str) -> str:
    git = next((path for path in GIT_PATHS if os.access(path, os.X_OK)), None)
    if git is None:
        raise _NotRead
    environment = {
        "PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LC_ALL": "C",
        "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1",
    }
    try:
        done = subprocess.run(
            [git, "--no-pager", "-c", "core.fsmonitor=false", "-c", "log.showSignature=false", "-C", folder, *args],
            env=environment, stdin=subprocess.DEVNULL, capture_output=True, timeout=GIT_TIMEOUT_SECONDS, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise _NotRead from None
    return done.stdout.decode("utf-8", errors="replace")


def _why_not(folder: str) -> str | None:
    """The status of a folder git cannot be asked about, or None.

    Git calls a repository it may not read "not a git repository", so this
    reads one itself first. macOS may hold any of these reads while it asks
    the person for access, and refuses with a PermissionError.
    """
    try:
        os.scandir(folder).close()
    except PermissionError:
        return "no_access"
    except (FileNotFoundError, NotADirectoryError):
        return "no_folder"
    except OSError:
        return "unknown"
    try:
        for root in (folder, *map(str, Path(folder).parents)):
            repository = os.path.join(root, ".git")
            try:
                mode = os.stat(repository).st_mode
            except FileNotFoundError:
                continue
            if stat.S_ISREG(mode):  # A worktree's file names the real folder.
                with open(repository, encoding="utf-8", errors="replace") as pointer:
                    repository = os.path.join(root, pointer.read(4096).strip().removeprefix("gitdir: "))
            with open(os.path.join(repository, "HEAD"), "rb"):
                return None
        return "no_repository"
    except PermissionError:
        return "no_access"
    except OSError:
        return "unknown"


def _records(text: str) -> Iterable[list[str]]:
    return (line.split("\0") for line in text.splitlines() if line)


def _commits_made(log: str, start: float, end: float) -> dict[str, tuple[str, ...]]:
    """The commits made in the folder from ``start`` to ``end``: id to authorship.

    An amended commit replaces the one it amended. Rebases, merges, pulls and
    checkouts also move HEAD, and none of them is a new commit.
    """
    made: dict[str, tuple[str, ...]] = {}
    previous = ""
    for commit, selector, action, *authorship in reversed(list(_records(log))):
        at = selector.rpartition("{")[2].rstrip("}")
        if at.isdigit() and start - _ROUNDING <= int(at) <= end + _ROUNDING:
            if action.startswith("commit (amend)"):
                made.pop(previous, None)
            if (action.partition(":")[0].partition(" ")[0] in _COMMIT_ACTIONS
                    and not action.startswith("commit (merge)")):
                made[commit] = tuple(authorship)
        previous = commit
    return made


def _main_branch(git: Callable[..., str], folder: str) -> tuple[str, list[str]] | None:
    """The main branch's name and the refs that hold it, here and on origin."""
    listed = git(folder, "for-each-ref", "--format=%(refname)%00%(symref)", "refs/remotes/origin/HEAD",
                 *(f"refs/{where}/{name}" for where in ("heads", "remotes/origin") for name in _MAIN_NAMES))
    refs = dict(_records(listed))
    default = refs.pop("refs/remotes/origin/HEAD", "").removeprefix("refs/remotes/origin/")
    name = default or next((name for name in _MAIN_NAMES if any(ref.endswith("/" + name) for ref in refs)), None)
    if name is None:
        return None
    return name, [f"refs/heads/{name}", f"refs/remotes/origin/{name}"]


def commit_evidence(
    folder: str | None, start: float | None, end: float, *, git: Callable[..., str] = _run_git,
) -> dict[str, Any]:
    """``{status, commits, on_main, main}`` for one session's folder and time.

    ``status`` is ``ready``, ``no_folder`` when the folder is unknown or gone,
    ``no_access`` when it or its repository may not be read,
    ``no_repository`` when git does not track it, or ``unknown`` when the
    start is not known or git gave no answer. The counts are null unless it is
    ``ready``. ``on_main`` and ``main`` are also null when the main branch
    could not be found or read. A rebased or cherry-picked copy counts as on
    main. A squashed one does not, because nothing in it names the commit.
    """
    answer: dict[str, Any] = {"status": "ready", "commits": None, "on_main": None, "main": None}
    status = _why_not(folder) if folder else "no_folder"
    if status is not None:
        return {**answer, "status": status}
    if start is None:
        return {**answer, "status": "unknown"}
    try:
        log = git(folder, "log", "--walk-reflogs", f"--max-count={MAX_ENTRIES}", "--date=unix",
                  "--format=%H%x00%gd%x00%gs%x00%at%x00%ae%x00%s", "HEAD", "--")
    except _NotRead:
        return {**answer, "status": "unknown"}
    made = _commits_made(log, start, end)
    answer["commits"] = len(made)
    if not made:
        return answer
    try:
        main = _main_branch(git, folder)
        if main is None:
            return answer
        since = min(int(authorship[0]) for authorship in made.values())
        landed = list(_records(git(
            folder, "log", "--ignore-missing", f"--since=@{since - 1}", f"--max-count={MAX_ENTRIES}",
            "--format=%H%x00%at%x00%ae%x00%s", *main[1], "--")))
    except (_NotRead, ValueError):
        return answer
    commits, authored = {row[0] for row in landed}, {tuple(row[1:]) for row in landed}
    on_main = sum(commit in commits or authorship in authored for commit, authorship in made.items())
    if on_main < len(made) and len(landed) >= MAX_ENTRIES:
        return answer  # The rest may be on main, further back than this looked.
    return {**answer, "on_main": on_main, "main": main[0]}
