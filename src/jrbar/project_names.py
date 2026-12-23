"""Repository names shared by collection and projection."""
import errno
import os
import re
import stat
from functools import lru_cache
from pathlib import Path

#: The Mac's temporary roots and their canonical aliases. A session started
#: in one is in no project: the per-user root's last folder is the letter
#: "T", which read as a project's name. A folder beneath one keeps its name.
_TEMP_ROOT = re.compile(r"(?:/private)?(?:/var/folders/[^/]+/[^/]+/T|/tmp|/var/tmp)")


def is_temp_root(cwd: str | None) -> bool:
    """Whether `cwd` is a temporary root itself, not a folder inside one."""
    return bool(_TEMP_ROOT.fullmatch(str(cwd or "").strip().rstrip("/")))


def project_name(cwd: str | None, *, common_dir: str | None = None) -> str | None:
    """Fold known worktree layouts, or a proven git common directory."""
    if common_dir:
        root = Path(common_dir).parent
        return root.name or None
    parts = str(cwd or "").strip().rstrip("/").split("/")
    for index, part in enumerate(parts):
        if part == ".t3" and parts[index + 1:index + 2] == ["worktrees"] and len(parts) > index + 2:
            return parts[index + 2]
        if part == ".worktrees" and index:
            return parts[index - 1]
        if part == ".claude" and parts[index + 1:index + 2] == ["worktrees"] and index:
            return parts[index - 1]
    if is_temp_root(cwd):
        return None
    tail = parts[-1]
    return tail if tail and not re.fullmatch(r"t3-.*|[0-9a-fA-F]{8,}", tail) else None


@lru_cache(maxsize=512)
def repository_project(cwd: str | None) -> str | None:
    """Resolve git metadata during collection, never while projecting views."""
    if not cwd:
        return None
    path = Path(cwd)
    for root in (path, *path.parents):
        git = root / ".git"
        try:
            if git.is_dir():
                return project_name(str(root))
            if git.is_file():
                with git.open() as stream:
                    pointer = stream.read(4096).strip()
                if pointer.startswith("gitdir: "):
                    directory = (root / pointer[8:]).resolve()
                    try:
                        with (directory / "commondir").open() as stream:
                            common = stream.read(4096).strip()
                    except FileNotFoundError:
                        return project_name(str(root))
                    return project_name(cwd, common_dir=str((directory / common).resolve()))
        except OSError:
            continue
    return project_name(cwd)


#: Folders whose first touch can make macOS ask the person for access, or
#: wait on a network volume. iCloud Drive and cloud folders are in Library.
_GUARDED_HOME = ("Desktop", "Documents", "Downloads", "Library")


def _guarded(path: str, home: str) -> bool:
    """Whether ``path`` is in such a folder, by its text alone."""
    text = "/" + os.path.normpath(path).lstrip("/").casefold()
    text = text.removeprefix("/system/volumes/data") + "/"
    places = ("/Volumes", "/Network", *(f"{home}/{name}" for name in _GUARDED_HOME))
    return any(text.startswith(place.casefold() + "/") for place in places)


def _real_path(path: str, home: str, fs) -> tuple[str, bool]:
    """``path`` with its links followed one at a time, and whether it leads
    into a guarded folder. The walk stops at the door of one, where
    ``Path.resolve`` would go in. Raises OSError when it leads nowhere."""
    real, parts, links = "/", path.split("/")[::-1], 0
    while parts:
        part = parts.pop()
        if part in ("", "."):
            continue
        if part == "..":
            real = os.path.dirname(real)
            continue
        step = os.path.join(real, part)
        if _guarded(step, home):
            return os.path.normpath("/".join((step, *reversed(parts)))), True
        if step != home and stat.S_ISLNK(fs.lstat(step).st_mode):
            links += 1
            if links > 40:
                raise OSError(errno.ELOOP, "too many links")
            target = fs.readlink(step)
            parts.extend(reversed(target.split("/")))
            step = "/" if target.startswith("/") else real
        real = step
    return real, False


def _main_repository(root: str, pointer: str, home: str, fs) -> str:
    """The main repository of the checkout ``root``, from its ``.git`` file.
    Git keeps a linked worktree at ``<common>/worktrees/<name>``, so the text
    is enough and the repository itself is never opened."""
    worktrees, _name = os.path.split(os.path.normpath(os.path.join(root, pointer)))
    common, kind = os.path.split(worktrees)
    if kind != "worktrees":
        return root
    main = os.path.dirname(common) if os.path.basename(common) == ".git" else common
    try:
        return _real_path(main, home, fs)[0]
    except OSError:
        return main


@lru_cache(maxsize=512)
def project_folder(cwd: str, *, home: str | None = None, fs=os) -> str | None:
    """The folder that identifies the project ``cwd`` belongs to: its main
    repository, whichever worktree or subfolder it is, or the folder itself
    outside git. None when the folder cannot be read or is a temporary root.

    Indexing asks this about every past session, so a guarded folder is never
    touched: the recorded path is returned as it is.
    """
    if is_temp_root(cwd) or not os.path.isabs(cwd):
        return None
    home = home or os.path.expanduser("~")
    if _guarded(cwd, home):
        return cwd
    try:
        folder, guarded = _real_path(cwd, home, fs)
        if guarded:
            return folder
        if not stat.S_ISDIR(fs.lstat(folder).st_mode) or not fs.access(folder, os.R_OK | os.X_OK):
            return None
    except (OSError, ValueError):
        return None
    root = folder
    while True:
        try:
            git, guarded = _real_path(os.path.join(root, ".git"), home, fs)
            mode = None if guarded else fs.lstat(git).st_mode
            if mode is None or stat.S_ISDIR(mode):
                return root
            if stat.S_ISREG(mode):
                descriptor = fs.open(git, os.O_RDONLY | os.O_NOFOLLOW)
                try:
                    pointer = os.read(descriptor, 4096).decode().strip()
                finally:
                    os.close(descriptor)
                if pointer.startswith("gitdir: "):
                    return _main_repository(root, pointer[8:], home, fs)
        except (OSError, ValueError):
            pass
        if root == "/":
            return folder
        root = os.path.dirname(root)
