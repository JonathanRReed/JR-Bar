"""Repository names shared by collection and projection."""
import os
import re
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


def _checkout(path: Path) -> tuple[Path, Path | None] | None:
    """The git checkout ``path`` is in, and for a linked worktree the git
    directory it shares with its main repository. None outside git."""
    for root in (path, *path.parents):
        git = root / ".git"
        try:
            if git.is_dir():
                return root, None
            if git.is_file():
                with git.open() as stream:
                    pointer = stream.read(4096).strip()
                if pointer.startswith("gitdir: "):
                    directory = (root / pointer[8:]).resolve()
                    try:
                        with (directory / "commondir").open() as stream:
                            common = stream.read(4096).strip()
                    except FileNotFoundError:
                        return root, None
                    return root, (directory / common).resolve()
        except OSError:
            continue
    return None


@lru_cache(maxsize=512)
def repository_project(cwd: str | None) -> str | None:
    """Resolve git metadata during collection, never while projecting views."""
    if not cwd:
        return None
    found = _checkout(Path(cwd))
    if found is None:
        return project_name(cwd)
    root, common = found
    return project_name(cwd, common_dir=str(common)) if common else project_name(str(root))


@lru_cache(maxsize=512)
def project_folder(cwd: str) -> str | None:
    """The folder that identifies the project ``cwd`` belongs to: its main
    repository, whichever worktree or subfolder it is, or the folder itself
    outside git. None when the folder cannot be read or is a temporary root."""
    if is_temp_root(cwd) or not os.path.isabs(cwd):
        return None
    try:
        path = Path(cwd).resolve(strict=True)
        if not path.is_dir() or not os.access(path, os.R_OK | os.X_OK):
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    root, common = _checkout(path) or (path, None)
    if common is not None:
        root = common.parent if common.name == ".git" else common
    return str(root)
