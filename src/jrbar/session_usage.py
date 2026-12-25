"""Per-session model, tokens, cost and context for the panel and Overview.

``usage_stats`` already reads every assistant line's model and token
counts, but it is built to total a corpus, not to name a run: records are
keyed by the transcript's physical file (``claude:<dev>:<ino>``) and Codex
thread ids are HMAC'd under a per-cache secret, so nothing downstream can
say "this session used 1.2M tokens on Opus". This module answers exactly
that question for the handful of sessions a surface is showing, by reading
each session's own transcript -- the same file ``session_timeline`` finds.

Reads are incremental: transcripts only append, so each file keeps the
byte offset it was parsed to and the next request reads only what was
written since (a working session's file grows every few seconds). A file
that shrank or was replaced (a different inode) is re-read from the start.
The per-file state is a small LRU; losing it costs one re-read, never a
wrong number.

Reads are also bounded, because the daemon runs one client's commands in
order: a panel Approve sent behind this request waits for it. A file is
read a line at a time (never the whole unread region at once), each file
has its own lock so the module lock is held only to find the entry, and a
request stops reading after ``SESSION_USAGE_REPLY_BUDGET_SECONDS``. An id
whose file has not caught up comes back as a ``reading`` gap, never as
partial totals, and the saved offset lets the next request carry on. A
lookup that finds no transcript is remembered for a minute, so a row
whose file is gone is not searched for on every request.

Counting follows ``usage_stats``: Claude repeats a message's ``usage`` once
per content block and again in resumed files, so the first sighting of a
message id wins; Codex ``token_count`` rows carry a per-turn delta
(``last_token_usage``) or, on older rollouts, only the cumulative total the
delta is derived from. Codex reports cache reads and writes as subsets of
``input_tokens``; the canonical tuple here is ordinary input, cache reads,
cache writes and output, so the four parts sum to what was actually sent
and received.

Cost is the same local estimate the Usage Center shows
(``core_usage_history.quote_cost``): list prices from the versioned table,
a stand-in rate marked ``cost_estimated`` for a model with no row, and no
dollars at all for a provider without a table. Context is the size of the
newest main-chain turn's prompt; Codex states its window
(``model_context_window``), Claude does not, so a Claude window is
``inferred`` from the price table's entry for that exact model, or from a
larger prompt the transcript shows fitting. A model the table does not name
has no window, and no percentage. A session held to 200K by
``CLAUDE_CODE_DISABLE_1M_CONTEXT`` or a gateway leaves no mark in its
transcript, so it reads against the model's full window.

``window_tokens`` is the session's share of its provider's quota window in
tokens: what it spent since that provider's primary usage window opened
(``resets_at`` minus the window's length, the window the Usage Center's
card leads with). The Agent Overview divides it by every session's figure
for the same provider and shows the share marked derived. It is null when
the provider reports no window, the session has no token timeline, or only
a tail was read that starts inside the window.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from .session_timeline import SUPPORTED_PROVIDERS, find_transcript

SESSION_USAGE_SCHEMA: Final = 1
#: One request names at most this many sessions -- a panel's worth, and a
#: bound on how many transcripts a single socket reply may open.
SESSION_USAGE_MAX_IDS: Final = 64
#: A transcript larger than this is read from its tail only, and the reply
#: says so (``partial``); the head of a run that long is mostly cache
#: reads already priced into the turns that follow.
SESSION_USAGE_MAX_BYTES: Final = 64 * 1024 * 1024
#: How long one request may spend reading before it answers: every other
#: read-lane read queues behind it on the daemon's one read-lane worker
#: (core_server.py), and usage_history holds itself to 2 s for the same
#: reason.
SESSION_USAGE_REPLY_BUDGET_SECONDS: Final = 1.5
#: Per-file state kept between requests (offset, totals, turns).
_CACHE_MAX_FILES: Final = 64
#: Transcript lookups kept, found or not: the Overview asks about 48 rows,
#: and session_timeline's own path cache holds only a handful.
_LOOKUP_MAX: Final = 256
#: A lookup that found nothing is trusted this long. A session that has
#: not written its first turn yet is found on the first ask after it has.
_MISS_TTL_SECONDS: Final = 60.0
#: ... or this many times as long as the search took, when that is longer. An
#: extra home on a dead network share takes many seconds to answer nothing,
#: and asking it again for the same ids each minute left no time for the rest.
_MISS_TTL_PER_SEARCH_SECOND: Final = 20.0
#: A line longer than this is skipped, never held whole. No line carrying
#: usage comes near it; a pasted image or a huge tool result can.
_MAX_LINE_BYTES: Final = 16 * 1024 * 1024
#: The read size while skipping past such a line or a tail's cut line.
_SKIP_CHUNK: Final = 1024 * 1024
#: Turns kept per file for ``tokens_since`` -- a very long run keeps its
#: newest turns, which are the ones a quota window asks about.
_MAX_TURNS: Final = 20_000
#: Claude message ids remembered per file for the first-sighting rule. The
#: memory is least-recently-seen: a message's repeated content-block lines
#: sit next to each other, so a full memory still catches them by forgetting
#: the oldest ids, where refusing new ones would count every later repeat.
_MAX_SEEN_IDS: Final = 50_000

#: The long-context window a transcript proves it is using by showing a
#: prompt larger than its model starts with (Opus 4.6 on ``[1m]``).
CLAUDE_LONG_CONTEXT: Final = 1_000_000

_USAGE_MARKER: Final = '"usage"'
_CODEX_MARKERS: Final = ('"token_count"', '"turn_context"')
#: The same markers as bytes: a line is decoded only when it can matter.
_CLAUDE_BYTE_MARKERS: Final = (b'"usage"',)
_CODEX_BYTE_MARKERS: Final = (b'"token_count"', b'"turn_context"')


@dataclass(slots=True)
class _FileUsage:
    provider: str
    device: int
    inode: int
    offset: int = 0
    partial: bool = False
    #: model -> [input, cached_input, cache_creation, output]
    models: dict[str, list[int]] = field(default_factory=dict)
    #: model -> how many of its cache_creation tokens were one-hour writes,
    #: which bill at a higher rate. Counted inside ``models``, never added.
    one_hour_writes: dict[str, int] = field(default_factory=dict)
    #: model -> [input, cached_input, cache_creation, output] of the requests
    #: over OpenAI's 272K prompt line, counted inside ``models``. Decided per
    #: request as it is read; a session's sum cannot say which were long.
    long_context: dict[str, list[int]] = field(default_factory=dict)
    last_model: str | None = None
    #: (epoch, tokens) per counted assistant turn, oldest first.
    turns: list[tuple[float, int]] = field(default_factory=list)
    context_tokens: int | None = None
    context_window: int | None = None
    #: The model of the newest main-chain turn, and its largest prompt so far.
    context_model: str | None = None
    max_context: int = 0
    first_at: float | None = None
    last_at: float | None = None
    seen_ids: OrderedDict[str, None] = field(default_factory=OrderedDict)
    #: Codex: the previous cumulative total, for rollouts without deltas.
    codex_previous: tuple[int, int, int, int] | None = None
    codex_model: str | None = None
    malformed: int = 0
    #: Held while this file is read or its document built; ``_lock`` only
    #: guards the table, so two files are read at once without waiting.
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)


_lock = threading.Lock()
_files: OrderedDict[str, _FileUsage] = OrderedDict()
_lookup_lock = threading.Lock()
#: (provider, session, cwd, home) -> (path, monotonic time of the search, how
#: long it took). A found path is kept while it is still a file; a miss for
#: ``_MISS_TTL_SECONDS``, or longer after a slow search.
_lookups: OrderedDict[tuple[str, str, str | None, str | None], tuple[Path | None, float, float]] = OrderedDict()


def reset_cache() -> None:
    """Forget every file's state and lookup (tests; a daemon never needs to)."""
    with _lock:
        _files.clear()
    with _lookup_lock:
        _lookups.clear()


def _epoch(value: object) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


_MAX_TOKEN_COUNT: Final = 2**53


def _count(mapping: object, key: str) -> int:
    if not isinstance(mapping, dict):
        return 0
    value = mapping.get(key)
    if type(value) is int:
        return value if 0 <= value <= _MAX_TOKEN_COUNT else 0
    if isinstance(value, bool) or not isinstance(value, float):
        return 0
    if not math.isfinite(value) or not 0 <= value <= _MAX_TOKEN_COUNT:
        return 0
    return int(value)


def _record(state: _FileUsage, model: str, parts: tuple[int, int, int, int], at: float | None) -> None:
    total = sum(parts)
    if total <= 0:
        return
    bucket = state.models.setdefault(model, [0, 0, 0, 0])
    for index, value in enumerate(parts):
        bucket[index] += value
    from .usage_stats import is_long_context_request

    if is_long_context_request(state.provider, model, parts[0] + parts[1] + parts[2]):
        long_bucket = state.long_context.setdefault(model, [0, 0, 0, 0])
        for index, value in enumerate(parts):
            long_bucket[index] += value
    state.last_model = model
    if at is not None:
        state.turns.append((at, total))
        if len(state.turns) > _MAX_TURNS:
            del state.turns[: len(state.turns) - _MAX_TURNS]
        state.first_at = at if state.first_at is None else min(state.first_at, at)
        state.last_at = at if state.last_at is None else max(state.last_at, at)


def _claude_line(state: _FileUsage, line: str) -> None:
    if _USAGE_MARKER not in line:
        return
    try:
        row = json.loads(line)
    except (json.JSONDecodeError, RecursionError, ValueError):
        state.malformed += 1
        return
    if not isinstance(row, dict) or row.get("type") != "assistant":
        return
    message = row.get("message")
    if not isinstance(message, dict):
        return
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return
    message_id = message.get("id")
    if isinstance(message_id, str) and message_id:
        if message_id in state.seen_ids:
            state.seen_ids.move_to_end(message_id)
            return
        state.seen_ids[message_id] = None
        if len(state.seen_ids) > _MAX_SEEN_IDS:
            state.seen_ids.popitem(last=False)
    else:
        # No id means no safe dedupe (usage_stats skips these too).
        return
    model = message.get("model")
    model = model.strip() if isinstance(model, str) and model.strip() else "unknown"
    parts = (
        _count(usage, "input_tokens"),
        _count(usage, "cache_read_input_tokens"),
        _count(usage, "cache_creation_input_tokens"),
        _count(usage, "output_tokens"),
    )
    # A `<synthetic>` placeholder carries zero usage and is dropped by the
    # zero-total guard in `_record`, so it never becomes "the model".
    _record(state, model, parts, _epoch(row.get("timestamp")))
    if sum(parts) > 0:
        from .usage_stats import one_hour_cache_writes

        one_hour = one_hour_cache_writes(usage, parts[2])
        if one_hour:
            state.one_hour_writes[model] = state.one_hour_writes.get(model, 0) + one_hour
    if sum(parts) > 0 and not row.get("isSidechain"):
        # The prompt this turn sent: everything it read, cached or not. A
        # sub-agent's sidechain turn has its own, smaller context.
        prompt = parts[0] + parts[1] + parts[2]
        state.context_tokens = prompt
        if state.context_model != model:
            state.context_model, state.max_context = model, 0
        state.max_context = max(state.max_context, prompt)


def _codex_line(state: _FileUsage, line: str) -> None:
    if not any(marker in line for marker in _CODEX_MARKERS):
        return
    try:
        row = json.loads(line)
    except (json.JSONDecodeError, RecursionError, ValueError):
        state.malformed += 1
        return
    if not isinstance(row, dict):
        return
    payload = row.get("payload")
    if not isinstance(payload, dict):
        return
    if row.get("type") == "turn_context" or payload.get("type") == "turn_context":
        model = payload.get("model")
        if isinstance(model, str) and 0 < len(model.strip()) <= 128:
            state.codex_model = model.strip()
        return
    if payload.get("type") != "token_count":
        return
    info = payload.get("info")
    if not isinstance(info, dict):
        return
    window = info.get("model_context_window")
    if isinstance(window, (int, float)) and not isinstance(window, bool) and window > 0:
        state.context_window = int(window)
    totals = info.get("total_token_usage")
    last = info.get("last_token_usage")
    keys = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")
    cumulative = tuple(_count(totals, key) for key in keys) if isinstance(totals, dict) else None
    if cumulative is not None and cumulative == state.codex_previous:
        # A repeated cumulative row (Codex re-emits it on resume and after
        # a rate-limit refresh) is the same turn again, not new work.
        return
    if isinstance(last, dict):
        delta = tuple(_count(last, key) for key in keys)
        # The newest turn's prompt, cache included.
        state.context_tokens = delta[0]
        state.max_context = max(state.max_context, delta[0])
    elif cumulative is not None:
        previous = state.codex_previous or (0, 0, 0, 0)
        delta = tuple(max(0, now - before) for now, before in zip(cumulative, previous))
    else:
        return
    if cumulative is not None:
        state.codex_previous = cumulative
    inp, cached, written, out = delta
    parts = (max(0, inp - cached - written), cached, written, out)
    _record(state, state.codex_model or "codex", parts, _epoch(row.get("timestamp")))


def _skip_line(handle: Any) -> bool:
    """Read past the rest of the current line; False at EOF without one."""
    while True:
        chunk = handle.readline(_SKIP_CHUNK)
        if not chunk:
            return False
        if chunk.endswith(b"\n"):
            return True


def _read_lines(
    path: Path,
    state: _FileUsage,
    size: int,
    *,
    deadline: float,
    clock: Callable[[], float],
) -> bool:
    """Parse the complete lines between ``state.offset`` and ``size``.

    One line at a time: a first read of a long run is tens of megabytes,
    and holding it as bytes, then text, then a list of lines put half a
    gigabyte into the daemon for one request. Markers are checked on the
    raw bytes, so only a line that can carry usage is decoded and parsed.
    ``state.offset`` advances per complete line, so a read the deadline
    cuts short resumes exactly where it stopped. True when nothing
    complete is left below ``size``; an ``OSError`` propagates.
    """
    parse = _claude_line if state.provider == "claude" else _codex_line
    markers = _CLAUDE_BYTE_MARKERS if state.provider == "claude" else _CODEX_BYTE_MARKERS
    with path.open("rb") as handle:
        if state.offset == 0 and size > SESSION_USAGE_MAX_BYTES:
            handle.seek(size - SESSION_USAGE_MAX_BYTES)
            state.partial = True
            # Landed mid-line: the first partial line belongs to the skipped head.
            _skip_line(handle)
            state.offset = handle.tell()
        else:
            handle.seek(state.offset)
        while state.offset < size:
            line = handle.readline(_MAX_LINE_BYTES)
            if not line.endswith(b"\n"):
                if len(line) < _MAX_LINE_BYTES or not _skip_line(handle):
                    # A partial trailing line waits for its newline.
                    return True
                state.malformed += 1
                state.offset = handle.tell()
            else:
                state.offset += len(line)
                if any(marker in line for marker in markers):
                    parse(state, line.decode("utf-8", errors="replace"))
            if clock() >= deadline:
                return state.offset >= size
    return True


def _entry(provider: str, path: Path, info: Any) -> _FileUsage:
    """The file's state, reset when it is a different or shorter file."""
    key = str(path)
    with _lock:
        state = _files.get(key)
        if (
            state is None
            or state.provider != provider
            or state.device != info.st_dev
            or state.inode != info.st_ino
            or info.st_size < state.offset
        ):
            state = _FileUsage(provider=provider, device=info.st_dev, inode=info.st_ino)
            _files[key] = state
        _files.move_to_end(key)
        while len(_files) > _CACHE_MAX_FILES:
            _files.popitem(last=False)
        return state


def _read_session(
    provider: str,
    path: Path,
    *,
    since: float | None,
    deadline: float,
    clock: Callable[[], float],
    window_opened: float | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """(document, None) once the file is read up to its size, else a gap.

    The size is the one seen when this request reached the file: bytes
    written after that are the next request's. A file the deadline stops
    short of answers ``reading``, never a partial total.
    """
    try:
        info = path.stat()
    except OSError:
        return None, "transcript_unreadable"
    state = _entry(provider, path, info)
    # Another client reading the same file holds its lock; wait for it
    # only as long as this reply's budget allows.
    if not state.lock.acquire(timeout=max(0.0, min(deadline - clock(), threading.TIMEOUT_MAX))):
        return None, "reading"
    try:
        if info.st_size > state.offset:
            if clock() >= deadline:
                return None, "reading"
            try:
                caught_up = _read_lines(path, state, info.st_size, deadline=deadline, clock=clock)
            except OSError:
                return None, "transcript_unreadable"
            if not caught_up:
                return None, "reading"
        return usage_document(provider, state, since=since, window_opened=window_opened), None
    finally:
        state.lock.release()


def _locate(
    provider: str,
    session_id: str | None,
    *,
    cwd: str | None,
    home: Path | None,
    may_search: bool,
) -> tuple[Path | None, str | None]:
    """(path, None), or (None, gap) from the lookup cache or a fresh search.

    A search looks in every project folder when the cwd's own does not hold
    the file, and through all of Codex's sessions, so a result is kept
    either way. ``may_search`` is False once the reply budget is spent: an id
    nothing is known about then answers ``reading`` and is looked up by
    the next request.
    """
    key = (provider, (session_id or "").strip(), cwd, str(home) if home is not None else None)
    now = time.monotonic()
    with _lookup_lock:
        cached = _lookups.get(key)
        if cached is not None:
            _lookups.move_to_end(key)
    if cached is not None:
        path, missed_at, took = cached
        if path is None and now - missed_at < max(_MISS_TTL_SECONDS, _MISS_TTL_PER_SEARCH_SECOND * took):
            return None, "transcript_not_found"
        if path is not None and os.path.isfile(path):  # False, not an error, when its home cannot be read.
            return path, None
    if not may_search:
        return None, "reading"
    found = find_transcript(provider, session_id, cwd=cwd, home=home)
    searched = time.monotonic()
    with _lookup_lock:
        _lookups[key] = (found, searched, searched - now)
        _lookups.move_to_end(key)
        while len(_lookups) > _LOOKUP_MAX:
            _lookups.popitem(last=False)
    if found is None:
        return None, "transcript_not_found"
    return found, None


def _cost(
    provider: str,
    models: dict[str, list[int]],
    one_hour_writes: dict[str, int] | None = None,
    long_context: dict[str, list[int]] | None = None,
) -> tuple[float | None, bool, list[str]]:
    """(dollars, any stand-in rate, models with no price) for one run."""
    from .core_usage_history import default_codex_model, price_quote, quote_cost
    from .usage_stats import ONE_HOUR_WRITE_SUFFIX

    codex_default = default_codex_model() if provider == "codex" else None
    total = 0.0
    priced = False
    estimated = False
    unpriced: list[str] = []
    for model, (inp, cached, written, out) in models.items():
        quote = price_quote(provider, model, codex_default_model=codex_default)
        if quote is None:
            unpriced.append(model)
            continue
        priced = True
        estimated = estimated or quote.estimated
        hour = min(written, (one_hour_writes or {}).get(model, 0))
        total += quote_cost(provider, quote, inp, cached, written - hour, out)
        long_parts = (long_context or {}).get(model)
        if long_parts:
            # The requests over the 272K line pay the long-context uplift on
            # top of what they already cost at the standard rate.
            total += quote_cost(provider, quote, *long_parts, long_context=True) - quote_cost(
                provider, quote, *long_parts
            )
        if hour:
            # The same table row, billed at the one-hour write rate.
            hour_quote = price_quote(provider, model + ONE_HOUR_WRITE_SUFFIX, codex_default_model=codex_default)
            total += quote_cost(provider, hour_quote, 0, 0, hour, 0)
    return (round(total, 4) if priced else None), estimated, sorted(unpriced)


def _context_window(state: _FileUsage) -> tuple[int | None, str | None]:
    if state.context_window:
        return state.context_window, "reported"
    if state.provider == "claude" and state.context_tokens is not None:
        from .usage_stats import context_window_for_model

        window = context_window_for_model(state.context_model or "")
        if window is not None:
            return (CLAUDE_LONG_CONTEXT if state.max_context > window else window), "inferred"
    return None, None


#: A usage window's length in seconds, by its id or name: the app's
#: ``UsageWindowLabel.windowSpan``, so both count back from a reset alike.
_WINDOW_SPANS: Final = {
    **dict.fromkeys(("5h", "five_hour", "5_hour", "fivehour", "five_hours", "5_hours", "5hr", "5hrs"), 5 * 3600),
    **dict.fromkeys(("7d", "seven_day", "7_day", "sevenday", "seven_days", "7_days", "weekly", "week"), 7 * 86400),
    **dict.fromkeys(("daily", "day", "24h", "1d", "one_day"), 86400),
    **dict.fromkeys(("monthly", "month", "30d"), 30 * 86400),
}


def window_span(*names: object) -> float | None:
    """Seconds in the window an id or name ("5h", "seven_day", "Weekly")
    stands for; None for one that names no length."""
    for name in names:
        key = str(name or "").strip().lower().replace("-", "_").replace(" ", "_")
        if key in _WINDOW_SPANS:
            return float(_WINDOW_SPANS[key])
    return None


def window_openings(usage_state: object) -> dict[str, float]:
    """Provider id -> when its primary usage window opened (epoch).

    The primary window is the one the Usage Center's card leads with
    (``core_projection.primary_window``: the 5h one when reported, else the
    first), on this Mac's own account (the ``default`` instance; a
    CLIProxyAPI account is someone else's quota). A window with no reset
    time, or a name that says no length, opens nothing.
    """
    from .core_projection import epoch, primary_window, usage_window_name

    openings: dict[str, float] = {}
    for snapshot in getattr(usage_state, "snapshots", ()) or ():
        provider = getattr(snapshot, "provider_id", None)
        instance = getattr(snapshot, "source_instance_id", "default") or "default"
        if not isinstance(provider, str) or instance != "default" or provider in openings:
            continue
        windows = [
            {
                "id": getattr(lane, "lane_id", None),
                "name": usage_window_name(
                    getattr(lane, "lane_id", None), getattr(lane, "label", None), getattr(lane, "model", None)
                ),
                "resets_at": epoch(getattr(lane, "reset_at", None)),
            }
            for lane in getattr(snapshot, "lanes", ()) or ()
        ]
        primary = primary_window(windows)
        if primary is None or primary["resets_at"] is None:
            continue
        span = window_span(primary["id"], primary["name"])
        if span is not None:
            openings[provider] = float(primary["resets_at"]) - span
    return openings


def _window_tokens(state: _FileUsage, opened: float | None) -> int | None:
    """Tokens from the turns at or after ``opened``; None with no window, no
    turns, or a read that cannot see back to where the window opened (a
    tail read, or a timeline cut to its newest turns, starting inside it)."""
    if opened is None or not state.turns:
        return None
    cut = state.partial or len(state.turns) >= _MAX_TURNS
    if cut and state.turns[0][0] > opened:
        return None
    return sum(tokens for at, tokens in state.turns if at >= opened)


def usage_document(
    provider: str,
    state: _FileUsage,
    *,
    since: float | None = None,
    window_opened: float | None = None,
) -> dict[str, Any]:
    """One session's usage as the wire carries it."""
    inp = sum(parts[0] for parts in state.models.values())
    cached = sum(parts[1] for parts in state.models.values())
    written = sum(parts[2] for parts in state.models.values())
    out = sum(parts[3] for parts in state.models.values())
    cost, estimated, unpriced = _cost(provider, state.models, state.one_hour_writes, state.long_context)
    window, window_source = _context_window(state)
    document: dict[str, Any] = {
        "provider": provider,
        "model": state.last_model,
        "models": {
            model: sum(parts) for model, parts in sorted(
                state.models.items(), key=lambda item: -sum(item[1])
            )
        },
        "tokens": {
            "input": inp,
            "cached_input": cached,
            "cache_creation": written,
            "output": out,
        },
        "processed_tokens": inp + cached + written + out,
        "turns": len(state.turns),
        "estimated_cost_usd": cost,
        "cost_estimated": estimated,
        "unpriced_models": unpriced,
        "context_tokens": state.context_tokens,
        "context_window": window,
        "context_window_source": window_source,
        "first_at": state.first_at,
        "last_at": state.last_at,
        "partial": state.partial,
        "window_tokens": _window_tokens(state, window_opened),
    }
    if since is not None:
        document["tokens_since"] = sum(tokens for at, tokens in state.turns if at >= since)
    return document


def session_usage(
    provider: str,
    session_id: str | None,
    *,
    cwd: str | None = None,
    since: float | None = None,
    home: Path | None = None,
    deadline: float = math.inf,
    clock: Callable[[], float] = time.monotonic,
    window_opened: float | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """(document, None) for a readable transcript, else (None, gap).

    ``deadline`` is on ``clock``; without one the file is read to its end.
    ``window_opened`` (epoch) is when the provider's primary usage window
    opened, for ``window_tokens``.
    """
    if provider not in SUPPORTED_PROVIDERS:
        return None, "unsupported_provider"
    path, gap = _locate(provider, session_id, cwd=cwd, home=home, may_search=clock() < deadline)
    if path is None:
        return None, gap
    return _read_session(
        provider, path, since=since, deadline=deadline, clock=clock, window_opened=window_opened
    )


def session_usage_document(
    requests: list[tuple[str, str | None, str | None, str | None]],
    *,
    since: float | None = None,
    home: Path | None = None,
    budget: float = SESSION_USAGE_REPLY_BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    window_opened: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """The ``session_usage`` reply for ``(id, provider, session, cwd)`` rows.

    Every id lands in exactly one of ``sessions`` (its usage) or ``gaps``
    (why there is none), so a surface can tell "not read yet" from "no
    transcript" from "this provider keeps none" without guessing. The
    ``budget`` is shared by the whole request and checked between lines
    and between files; ids it did not reach answer ``reading``.
    ``window_opened`` maps a provider to when its primary usage window
    opened (``window_openings``), for each session's ``window_tokens``.
    """
    from . import usage_stats

    deadline = clock() + budget
    sessions: dict[str, Any] = {}
    gaps: dict[str, str] = {}
    for agent_id, provider, session_id, cwd in requests[:SESSION_USAGE_MAX_IDS]:
        if not provider:
            gaps[agent_id] = "not_found"
            continue
        document, gap = session_usage(
            provider, session_id, cwd=cwd, since=since, home=home,
            deadline=deadline, clock=clock,
            window_opened=(window_opened or {}).get(provider),
        )
        if document is None:
            gaps[agent_id] = gap or "transcript_not_found"
        else:
            sessions[agent_id] = document
    return {
        "schema": SESSION_USAGE_SCHEMA,
        "sessions": sessions,
        "gaps": gaps,
        "since": since,
        "pricing": {
            "as_of": usage_stats.PRICING_TABLE_AS_OF,
            "table_version": usage_stats.PRICING_TABLE_VERSION,
            "semantics": "api_equivalent_estimate",
        },
    }


def cache_size() -> int:
    with _lock:
        return len(_files)
