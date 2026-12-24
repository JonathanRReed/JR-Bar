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


def _worktree_owner(path: str) -> tuple[str, bool] | None:
    """The folder a worktree's own path says it belongs to, and whether that
    is the repository. T3 Code's layout holds only the repository's name, so
    there it is the folder all of that repository's worktrees share."""
    parts = os.path.normpath(path).split("/")
    for index in range(2, len(parts) - 1):
        if parts[index] == ".worktrees":
            return "/".join(parts[:index]), True
        if parts[index + 1] == "worktrees" and len(parts) > index + 2:
            if parts[index] == ".claude":
                return "/".join(parts[:index]), True
            if parts[index] == ".t3" and len(parts) > index + 3:
                return "/".join(parts[:index + 3]), False
    return None


def _t3_name(folder: str) -> str | None:
    """The repository name in a folder ``_worktree_owner`` read from T3 Code's layout."""
    parts = folder.split("/")
    return parts[-1] if parts[-3:-1] == [".t3", "worktrees"] else None


def project_labels(folders, home: str | None = None) -> dict[str, str]:
    """A short name for every stored project folder. Two projects never share
    one: a folder's parents are added until it differs from all the others.
    Worktrees known only by T3 Code's layout take the name of the one project
    called that."""
    home = home or os.path.expanduser("~")
    folders = set(folders)
    named: dict[str, list[str]] = {}
    for folder in folders:
        if _t3_name(folder) is None:
            named.setdefault(os.path.basename(folder), []).append(folder)
    owners = {}
    for folder in folders:
        name = _t3_name(folder)
        same = named.get(name, ()) if name else ()
        owners[folder] = same[0] if len(same) == 1 else folder
    parts = {
        folder: ("~" + folder[len(home):] if folder.startswith(home + "/") else folder).split("/")
        for folder in set(owners.values()) if folder != home
    }
    labels, left, length = {home: "Home folder"}, set(parts), 1
    while left:
        tails: dict[str, list[str]] = {}
        for folder, words in parts.items():
            tails.setdefault("/".join(words[-length:]), []).append(folder)
        for tail, same in tails.items():
            if len(same) == 1 and same[0] in left:
                labels[same[0]] = tail or "/"
                left.discard(same[0])
        length += 1
    return {folder: labels[owner] for folder, owner in owners.items()}


@lru_cache(maxsize=512)
def project_folder(cwd: str, *, home: str | None = None, fs=os) -> str | None:
    """The folder that identifies the project ``cwd`` belongs to: its main
    repository, whichever worktree or subfolder it is, or the folder itself
    outside git. None when the folder cannot be read or is a temporary root.
    A worktree that is gone still counts under the owner its path names.

    Indexing asks this about every past session, so a guarded folder is never
    touched: the recorded path is returned as it is.
    """
    if is_temp_root(cwd) or not os.path.isabs(cwd):
        return None
    home = home or os.path.expanduser("~")
    owner = _worktree_owner(cwd)
    if _guarded(cwd, home):
        return owner[0] if owner else cwd
    folder = _git_folder(cwd, home, fs)
    if owner is None or (folder is not None and folder[1]):
        return folder[0] if folder else None
    return project_folder(owner[0], home=home, fs=fs) if owner[1] else owner[0]


def _git_folder(cwd: str, home: str, fs) -> tuple[str, bool] | None:
    """``cwd``'s main repository, or itself, and whether git said so. None
    when it cannot be read."""
    try:
        folder, guarded = _real_path(cwd, home, fs)
        if guarded:
            return folder, False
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
                return root, True
            if stat.S_ISREG(mode):
                descriptor = fs.open(git, os.O_RDONLY | os.O_NOFOLLOW)
                try:
                    pointer = os.read(descriptor, 4096).decode().strip()
                finally:
                    os.close(descriptor)
                if pointer.startswith("gitdir: "):
                    return _main_repository(root, pointer[8:], home, fs), True
        except (OSError, ValueError):
            pass
        if root == "/":
            return folder, False
        root = os.path.dirname(root)
