"""The title, project and folder of a recorded session, looked up when asked.

The outcome store holds only a digest of each session id. This module hashes
the session ids JR-Bar can see now and keeps those that match, so a name is
never written with an outcome. It never looks inside a session's own folder,
which macOS may protect: a project is read from the folder's path. The places
it looks, in order:

- the sessions in the last published ``state``;
- the History list;
- JR-Bar's own record of agent processes, which outlives a session by a week;
- the names and first lines of the Claude and Codex transcripts on this Mac,
  and the last lines of a Claude one for its title.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from .collector import codex_session_titles, read_recent_lines
from .core_projection import PROVIDER_LABELS, human_session_title
from .process_registry import load_record, registry_dir
from .project_names import project_name
from .provider_homes import configured_extra_homes
from .session_timeline import transcript_roots

MAX_TITLE: Final = 96
MAX_PROJECT: Final = 80
#: Transcript names looked through at once, newest folders first for Codex.
MAX_TRANSCRIPTS: Final = 20_000
#: Session ids kept in memory before the lookup starts over.
MAX_REMEMBERED: Final = 10_000
_HEAD_LINES: Final = 40
_HEAD_BYTES: Final = 256 * 1024
_TAIL_LINES: Final = 200
_TAIL_BYTES: Final = 128 * 1024
_UUID: Final = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")


@dataclass(slots=True)
class SessionFacts:
    """What is known now about one recorded session."""

    title: str | None = None
    project: str | None = None
    folder: str | None = None
    started_at: float | None = None
    #: The session's id while it is in ``state``.
    live_id: str | None = None


def session_digest(session_id: str) -> str:
    """How the outcome store names a session."""
    return hashlib.sha256(json.dumps(("session", session_id), separators=(",", ":")).encode()).hexdigest()


def _own_title(label: object, provider: str) -> str | None:
    """``label`` unless JR-Bar made it up for a session without a title."""
    title = human_session_title(label if isinstance(label, str) else None, provider)
    made_up = PROVIDER_LABELS.get(provider, provider.title()) + " session"
    if title is None or title == made_up or title.startswith((made_up + " in ", made_up + " · ")):
        return None
    return title[:MAX_TITLE]


def _transcripts(home: Path | None) -> Iterator[tuple[str, str]]:
    """``(session id, path)`` of each Claude and Codex transcript, by name only.

    A session with a copy in a second home is the first home's.
    """
    homes = [(rank, provider, depth, root) for provider, depth in (("claude", 1), ("codex", 3))
             for rank, root in enumerate(transcript_roots(provider, home))]
    earlier: set[str] = set()
    # Both first homes come before any other, so a large extra home never
    # uses up the caller's limit for them.
    for _rank, provider, depth, root in sorted(homes, key=lambda found: found[0]):
        here: set[str] = set()
        folders = [(str(root), 0)]
        while folders:
            folder, level = folders.pop()
            try:
                with os.scandir(folder) as listed:
                    entries = sorted(listed, key=lambda entry: entry.name)
            except OSError:
                continue
            for entry in entries:
                if level < depth:
                    if entry.is_dir(follow_symlinks=False):
                        folders.append((entry.path, level + 1))
                elif entry.name.endswith(".jsonl"):
                    uuid = entry.name[:-6][-36:]
                    session = f"{provider}:session:{uuid}"
                    if _UUID.match(uuid) and session not in earlier:
                        here.add(session)
                        yield session, entry.path
        earlier |= here


def _first_folder(path: str) -> str | None:
    """The working folder the first lines of a transcript name."""
    try:
        with open(path, encoding="utf-8", errors="replace") as transcript:
            for _ in range(_HEAD_LINES):
                line = transcript.readline(_HEAD_BYTES)
                if not line:
                    return None
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                payload = row.get("payload") if isinstance(row, dict) else None
                for holder in (row, payload):
                    cwd = holder.get("cwd") if isinstance(holder, dict) else None
                    if isinstance(cwd, str) and cwd.startswith("/"):
                        return cwd
    except OSError:
        pass
    return None


def _claude_title(path: str) -> str | None:
    """The title a Claude transcript last gave its session."""
    try:
        lines = read_recent_lines(Path(path), _TAIL_LINES, max_bytes=_TAIL_BYTES)
    except OSError:
        return None
    for line in reversed(lines):
        if '-title"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        for kind, name in (("custom-title", "customTitle"), ("ai-title", "aiTitle")):
            if isinstance(row, dict) and row.get("type") == kind:
                return _own_title(row.get(name), "claude")
    return None


class SessionLookup:
    """Finds recorded sessions. It remembers ids and paths, never on disk."""

    def __init__(self, state_dir: Path, *, home: Path | None = None) -> None:
        self._state_dir = state_dir
        self._home = home
        self._ids: dict[str, str] = {}
        self._paths: dict[str, str | None] = {}
        self._extra_homes: Mapping[str, tuple[str, ...]] | None = None

    def find(
        self, wanted: Collection[str], *, roster: Iterable[object] = (), history: Iterable[object] = (),
    ) -> dict[str, SessionFacts]:
        """What is known about each of ``wanted``, by session digest."""
        found = {digest: SessionFacts() for digest in wanted}
        extra_homes = None if self._home is not None else configured_extra_homes()
        if len(self._ids) > MAX_REMEMBERED or extra_homes != self._extra_homes:
            self._ids, self._paths, self._extra_homes = {}, {}, extra_homes
        named: dict[str, object] = {}
        for row in roster:
            if not isinstance(row, Mapping) or type(row.get("id")) is not str:
                continue
            facts = self._known(found, row["id"])
            if facts is None:
                continue
            facts.live_id, facts.title = row["id"], _own_title(row.get("label"), str(row.get("provider") or ""))
            facts.folder, facts.project = _text(row.get("cwd")), _text(row.get("project"))
            facts.started_at = _number(row.get("started_at"))
        for row in history:
            if isinstance(row, Mapping) and type(row.get("session")) is str and self._known(found, row["session"]):
                named.setdefault(row["session"], row.get("label"))
        if found.keys() - self._ids.keys():
            for session in self._recorded_processes():
                self._known(found, session)
        self._name(found, named)
        if any(facts.folder is None or facts.title is None
               for digest, facts in found.items() if digest not in self._paths):
            self._find_transcripts(found)
            self._name(found, named)  # A transcript can be the first to show a session's id.
        for digest, facts in found.items():
            path = self._paths.get(digest)
            if path is not None:
                facts.folder = facts.folder or _first_folder(path)
                if facts.title is None and self._ids[digest].startswith("claude:"):
                    facts.title = _claude_title(path)
            facts.project = (facts.project or project_name(facts.folder) or "")[:MAX_PROJECT] or None
        return found

    def _known(self, found: dict[str, SessionFacts], session: str) -> SessionFacts | None:
        digest = session_digest(session)
        facts = found.get(digest)
        if facts is not None:
            self._ids[digest] = session
        return facts

    def _name(self, found: dict[str, SessionFacts], named: Mapping[str, object]) -> None:
        """Fill in what JR-Bar's own records and Codex's list of titles say."""
        codex = codex_session_titles(None if self._home is None else self._home / ".codex" / "session_index.jsonl")
        for digest, facts in found.items():
            session = self._ids.get(digest, "")
            provider, name = _parts(session)
            record = load_record(provider, name, state_dir=self._state_dir) if name else None
            if record is not None:
                facts.folder = facts.folder or (record.cwd if record.cwd != "/" else None)
                facts.started_at = facts.started_at or record.started_at_epoch
            for label in (codex.get(name) if provider == "codex" else None, named.get(session)):
                facts.title = facts.title or _own_title(label, provider)

    def _recorded_processes(self) -> Iterator[str]:
        try:
            for record in registry_dir(self._state_dir).glob("*/*.json"):
                yield f"{record.parent.name}:session:{record.stem}"
        except OSError:
            return

    def _find_transcripts(self, found: dict[str, SessionFacts]) -> None:
        # A session without a transcript is remembered too, so the next
        # decision does not list every transcript again.
        self._paths = {**dict.fromkeys(found), **self._paths}
        for count, (session, path) in enumerate(_transcripts(self._home)):
            if count >= MAX_TRANSCRIPTS:
                break
            if self._known(found, session) is not None:
                self._paths[session_digest(session)] = path


def _parts(session: str) -> tuple[str, str]:
    """The provider and the provider's own id in ``provider:session:id``."""
    provider, _, rest = session.partition(":")
    return provider, rest.partition(":")[2]


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _number(value: Any) -> float | None:
    return float(value) if type(value) in (int, float) else None
