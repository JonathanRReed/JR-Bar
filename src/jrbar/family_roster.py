"""The live roster, recomputed only for the sessions something touched.

A family is a session with everything that can change its rows: its workers,
its overlays, the rows other sources hold for it and the links between them.
Each family's rows come from the same functions as the full rebuild, run on
that family alone, so the two can differ only if a change is missed.

A family is computed again when, and only when:

* one of its inputs is a different object than last time. Work, overlays,
  requests and supplemental rows are immutable, so comparing identities finds
  every change, whoever made it;
* one of its time limits passed (``_next_deadline``), or the clock went back;
* the process check answers differently for one of its working rows;
* the person dismissed an ask or undid that;
* its names can be mapped through a table outside these inputs
  (``_ALIASED_PROVIDERS``).

Names are the one thing families share: two unnamed sessions in one project
are told apart by their start time. ``rows`` settles that at the end.

A row nothing changed is the same object as last time. Later stages rely on it.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import cache
from types import SimpleNamespace
from typing import Any

from .agent_groups import LINEAGE_CLOCK_SKEW_SECONDS, LINEAGE_MAX_AGE_SECONDS
from .delegation import DELEGATION_CHILD_FRESH_SECONDS
from .freshness import FUTURE_CLOCK_SKEW_SECONDS
from .models import AgentStatus
from .provider_ids import canonical_work_id

# Rows of these providers resolve against each other, not only against their
# own parent: a Grok session can turn out to be a worker, and a Devin worker
# with no parent belongs to the one Devin session that is running.
_ONE_FAMILY_PROVIDERS = frozenset({"devin", "grok", "hermes", "openclaw"})
# Their ids are also mapped through process-wide alias tables.
_ALIASED_PROVIDERS = frozenset({"hermes", "openclaw"})
# Recompute a little on either side of a limit, so rounding cannot skip it.
_DEADLINE_SLACK = 0.001


def _token(agent_id: str) -> str:
    """What two ids must share to be the same session, worker or not."""
    provider, _, rest = canonical_work_id(agent_id).partition(":")
    return provider if provider in _ONE_FAMILY_PROVIDERS else f"{provider}:{rest.partition(':')[2]}"


def _work_token(key) -> str:
    return _token(f"{key.source_key.provider_id}:session:{key.work_id.value}")


def _link_tokens(status: AgentStatus) -> set[str]:
    named = {name for link in status.parent_links for name in (link.child, link.parent) if name}
    return {_token(name) for name in named}


def _status_tokens(status: AgentStatus) -> set[str]:
    tokens = _link_tokens(status) | {_token(status.agent_id)}
    if status.parent_agent_id:
        tokens.add(_token(status.parent_agent_id))
    return tokens


def _epoch(stamp: datetime) -> float:
    return (stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp).timestamp()


@dataclass(eq=False, slots=True)
class _Family:
    tokens: set[str]
    works: dict[Any, Any] = field(default_factory=dict)
    overlays: dict[Any, Any] = field(default_factory=dict)
    supplemental: dict[int, AgentStatus] = field(default_factory=dict)
    rows: tuple[AgentStatus, ...] = ()
    names: dict[str, str] = field(default_factory=dict)
    dated: dict[str, Callable[[], str]] = field(default_factory=dict)
    vouched: tuple[tuple[AgentStatus, bool], ...] = ()
    deadline: float = math.inf

    @property
    def aliased(self) -> bool:
        return not _ALIASED_PROVIDERS.isdisjoint(self.tokens)


@dataclass(frozen=True, slots=True)
class RosterInputs:
    """Everything a roster is computed from, read at one moment."""

    works: Mapping
    requests: Mapping
    overlays: Mapping
    supplemental: tuple[AgentStatus, ...]
    dismissed: frozenset
    now: datetime


class FamilyRoster:
    """``select``, ``project`` and ``compute`` are the full rebuild's own steps."""

    def __init__(self, *, select, project, compute, windows: tuple[float, ...],
                 session_is_live: Callable[[AgentStatus], bool]) -> None:
        self._select = select
        self._project = project
        self._compute = compute
        self._session_is_live = session_is_live
        limits = {float(window) for window in windows if window is not None and window >= 0}
        limits.update((DELEGATION_CHILD_FRESH_SECONDS, LINEAGE_MAX_AGE_SECONDS,
                       -FUTURE_CLOCK_SKEW_SECONDS, -LINEAGE_CLOCK_SKEW_SECONDS))
        self._limits = tuple(sorted(limits))
        self.clear()

    def clear(self, adopt: tuple[AgentStatus, ...] = ()) -> None:
        """Forget everything. Rows equal to ``adopt`` come back as those objects."""
        self._by_token: dict[str, _Family] = {}
        self._listed: list[_Family] | None = None
        self._works: Mapping = {}
        self._overlays: Mapping = {}
        self._requests: Mapping = {}
        self._supplemental: tuple[AgentStatus, ...] = ()
        self._dismissed: frozenset = frozenset()
        self._now = -math.inf
        self._deadline = math.inf
        self._adopt = {row.agent_id: row for row in adopt}
        # Renamed and demoted copies, each beside the row it was made from:
        # those the last pass used, and those this one has used so far.
        self._last_copies: dict[tuple[int, object], tuple[AgentStatus, AgentStatus]] = {}
        self._copies: dict[tuple[int, object], tuple[AgentStatus, AgentStatus]] = {}
        self.recomputed = 0

    # -- membership ------------------------------------------------------

    def _join(self, tokens: set[str], dirty: dict[int, _Family]) -> _Family:
        """The one family these ids belong to. Families only ever join: one
        larger than it needs to be gives the same rows, and ``clear`` starts
        them over."""
        found = {id(family): family for token in tokens if (family := self._by_token.get(token)) is not None}
        if not found:
            family = _Family(set())
        else:
            family = max(found.values(), key=lambda item: len(item.tokens))
            for other in found.values():
                if other is family:
                    continue
                family.tokens |= other.tokens
                family.works.update(other.works)
                family.overlays.update(other.overlays)
                family.supplemental.update(other.supplemental)
                family.rows += other.rows
                self._by_token.update(dict.fromkeys(other.tokens, family))
                self._listed = None
                dirty.pop(id(other), None)
                dirty[id(family)] = family
        for token in tokens - family.tokens:
            family.tokens.add(token)
            self._by_token[token] = family
            self._listed = None
        return family

    def _take_changes(self, inputs: RosterInputs) -> dict[int, _Family]:
        dirty: dict[int, _Family] = {}

        def touch(family: _Family) -> None:
            dirty[id(family)] = family

        # A family is found through its ids, so take what is gone first.
        gone, came = _moved(self._works, inputs.works)
        for key, _ in gone:
            family = self._by_token[_work_token(key)]
            del family.works[key]
            touch(family)
        for _, work in came:
            tokens = {_work_token(work.key)}
            if work.parent_key is not None:
                tokens.add(_work_token(work.parent_key))
            family = self._join(tokens, dirty)
            family.works[work.key] = work
            touch(family)
        self._works = inputs.works

        gone, came = _moved(self._overlays, inputs.overlays)
        for key, _ in gone:
            family = self._by_token[_work_token(key)]
            del family.overlays[key]
            touch(family)
        for key, overlay in came:
            family = self._join({_work_token(key), *_status_tokens(overlay.status)}, dirty)
            family.overlays[key] = overlay
            touch(family)
        self._overlays = inputs.overlays

        gone, came = _moved(self._requests, inputs.requests)
        for _, request in (*gone, *came):
            family = self._by_token.get(_work_token(request.key.work_key))
            if family is not None:
                touch(family)
        self._requests = inputs.requests

        rows = inputs.supplemental
        if len(rows) == len(self._supplemental):
            for index, (row, old) in enumerate(zip(rows, self._supplemental, strict=True)):
                if row is not old:
                    family = self._by_token[_token(old.agent_id)]
                    del family.supplemental[index]
                    touch(family)
                    family = self._join(_status_tokens(row), dirty)
                    family.supplemental[index] = row
                    touch(family)
        else:
            before = {id(family): (family, family.supplemental) for family in self._by_token.values()
                      if family.supplemental}
            for family, _ in before.values():
                family.supplemental = {}
            for index, row in enumerate(rows):
                self._join(_status_tokens(row), dirty).supplemental[index] = row
            for family in self._families():
                _, old = before.get(id(family), (family, {}))
                new = family.supplemental
                if len(old) != len(new) or any(old[was] is not new[now] for was, now in zip(sorted(old), sorted(new), strict=True)):
                    touch(family)
        self._supplemental = rows
        return dirty

    # -- rows ------------------------------------------------------------

    def rows(self, inputs: RosterInputs) -> tuple[AgentStatus, ...]:
        """Every row of the roster, in agent id order and with its final name."""
        now = inputs.now.timestamp()
        dirty = self._take_changes(inputs)
        everything = self._families()
        if inputs.dismissed != self._dismissed or now < self._now:
            dirty = {id(family): family for family in everything}
        else:
            due = now >= self._deadline - _DEADLINE_SLACK
            for family in everything:
                if (due and now >= family.deadline - _DEADLINE_SLACK) or family.aliased or any(
                    self._session_is_live(row) is not live for row, live in family.vouched
                ):
                    dirty[id(family)] = family
        self._dismissed = inputs.dismissed
        self._now = now
        for family in dirty.values():
            self._recompute(family, inputs, now)
        self.recomputed += len(dirty)
        if dirty:
            self._drop_empty(dirty)
            everything = self._families()
        self._adopt = {}
        self._deadline = min((family.deadline for family in everything), default=math.inf)

        self._last_copies, self._copies = self._copies, {}
        named = [family for family in everything if family.names]
        counts = Counter(name for family in named for name in family.names.values())
        rows = []
        for family in named:
            for row in family.rows:
                name = family.names[row.agent_id]
                if counts[name] > 1 and row.agent_id in family.dated:
                    name = family.dated[row.agent_id]()
                rows.append(row if row.display_name == name else self._copy(row, name, display_name=name))
        rows.sort(key=_by_agent_id)
        return tuple(rows)

    def demoted(self, row: AgentStatus) -> AgentStatus:
        """This quiet row as it reads beside a running one."""
        return self._copy(row, None, stale=True)

    def _copy(self, row: AgentStatus, reason: object, **changes) -> AgentStatus:
        slot = id(row), reason
        kept = self._last_copies.get(slot)
        if kept is None or kept[0] is not row:
            kept = row, replace(row, **changes)
        self._copies[slot] = kept
        return kept[1]

    def _families(self) -> list[_Family]:
        if self._listed is None:
            self._listed = list({id(family): family for family in self._by_token.values()}.values())
        return self._listed

    def _drop_empty(self, dirty: dict[int, _Family]) -> None:
        for family in dirty.values():
            if not (family.works or family.overlays or family.supplemental):
                for token in family.tokens:
                    del self._by_token[token]
                self._listed = None

    def _recompute(self, family: _Family, inputs: RosterInputs, now: float) -> None:
        from .operator_state import _work_sort_key

        works = tuple(family.works[key] for key in sorted(family.works, key=_work_sort_key))
        supplemental = tuple(family.supplemental[index] for index in sorted(family.supplemental))
        kept_works, kept_rows = self._select(
            SimpleNamespace(works=works, works_by_key=family.works), family.overlays, supplemental, inputs.now)
        vouched: list[tuple[AgentStatus, bool]] = []

        def session_is_live(row: AgentStatus) -> bool:
            live = self._session_is_live(row)
            vouched.append((row, live))
            return live

        names: dict[str, str] = {}
        dated: dict[str, Callable[[], str]] = {}

        def name(rows, **options) -> dict[str, str]:
            from .core_projection import session_name_parts

            base, distinct = session_name_parts(rows, **options)
            names.update(base)
            dated.update((agent_id, cache(render)) for agent_id, render in distinct.items())
            return base

        rows = self._compute(
            self._project(kept_works, family.overlays, inputs.requests), kept_rows, inputs,
            session_is_live=session_is_live, name_rows=name,
        ) if kept_works or kept_rows else ()
        before = {row.agent_id: row for row in family.rows} or self._adopt
        family.rows = tuple(old if (old := before.get(row.agent_id)) == row else row for row in rows)
        family.names, family.dated = names, dated
        family.vouched = tuple(vouched)
        family.deadline = self._next_deadline(works, family, supplemental, now)

    def _next_deadline(self, works, family: _Family, supplemental, now: float) -> float:
        """When the passing of time alone could next change this family.

        Every rule that reads the clock compares it with one of these stamps
        plus one of ``_limits``. A new timed rule belongs in one of the two."""
        stamps = {work.observed_at_epoch for work in works}
        stamps.update(work.watermark.occurred_at_epoch for work in works)
        for row in (*supplemental, *(overlay.status for overlay in family.overlays.values())):
            stamps.add(_epoch(row.updated_at))
            stamps.update(link.observed_at for link in row.parent_links)
        return min((stamp + limit for stamp in stamps for limit in self._limits
                    if stamp + limit >= now - _DEADLINE_SLACK), default=math.inf)


def _moved(before: Mapping, after: Mapping) -> tuple[list[tuple[Any, Any]], list[tuple[Any, Any]]]:
    """The entries that left and the ones that came. A replaced object is both."""
    if len(before) == len(after):
        pairs = [(old, new) for old, new in zip(before.items(), after.items(), strict=True)
                 if old[1] is not new[1] or old[0] is not new[0]]
        if len(pairs) <= 8:
            return [old for old, _ in pairs], [new for _, new in pairs]
    was = dict(zip(map(id, before.values()), before.items(), strict=True))
    now = dict(zip(map(id, after.values()), after.items(), strict=True))
    return [was[found] for found in was.keys() - now.keys()], [now[found] for found in now.keys() - was.keys()]


def _by_agent_id(row: AgentStatus) -> str:
    return row.agent_id


def roster_differences(reference: tuple[AgentStatus, ...], rows: tuple[AgentStatus, ...]) -> Counter[str]:
    """How often each field differs between two rosters: names and counts only."""
    wanted = {row.agent_id: row for row in reference}
    found = {row.agent_id: row for row in rows}
    differences = Counter({"missing_row": len(wanted.keys() - found.keys()),
                           "extra_row": len(found.keys() - wanted.keys())})
    for agent_id in wanted.keys() & found.keys():
        # Every field, also those ``AgentStatus`` leaves out of its equality.
        left, right = wanted[agent_id], found[agent_id]
        differences.update(name for name in AgentStatus.__dataclass_fields__
                           if getattr(left, name) != getattr(right, name))
    if not +differences and [*wanted] != [*found]:
        differences["order"] = 1
    return +differences
