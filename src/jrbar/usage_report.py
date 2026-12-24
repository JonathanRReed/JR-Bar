"""``usage_report``: what the work cost, by project, model, provider or day.

It cuts the rows ``usage_history`` counts, from the same token index, a second
way. Nothing is stored. docs/CORE-PROTOCOL.md, "Usage report", has the rules.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from . import usage_stats
from .core_usage_history import (
    DATABASE_HISTORY_SCANNERS,
    HISTORY_PROVIDERS,
    UsageHistoryScanError,
    default_codex_model,
    price_quote,
    quote_cost,
    quote_write_rate,
)
from .project_names import project_labels

REPORT_VERSION: Final = 1
GROUPS: Final = ("project", "model", "provider", "day")
DEFAULT_DAYS: Final = 30
#: The index keeps two days more, so the first day of a year is whole.
MAX_DAYS_BACK: Final = 366


def report_days(first: object, last: object, today: date) -> tuple[date, date]:
    """The two days a request names, or the last 30. ValueError says what is wrong."""

    def day(value: object, name: str, fallback: date) -> date:
        if value is None:
            return fallback
        try:
            return datetime.strptime(value, "%Y-%m-%d").date()  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a date like 2026-12-31") from None

    end = day(last, "to", today)
    start = day(first, "from", min(end, today) - timedelta(days=DEFAULT_DAYS - 1))
    if end < start:
        raise ValueError("to is before from")
    if (today - start).days > MAX_DAYS_BACK:
        raise ValueError(f"from can be at most {MAX_DAYS_BACK} days back: JR-Bar keeps a year of token history")
    return start, end


def _amounts() -> dict[str, int]:
    return {"tokens_in": 0, "tokens_out": 0, "cache_read": 0, "micros": 0, "estimated_tokens": 0, "unpriced_tokens": 0}


def _published(amounts: dict[str, int], agents: int) -> dict[str, Any]:
    counts = dict(amounts)
    # Six decimals: the published dollars still add up exactly.
    cost = counts.pop("micros") / 1_000_000
    tokens = amounts["tokens_in"] + amounts["tokens_out"] + amounts["cache_read"]
    return {"tokens": tokens, **counts, "cost_usd": cost, "agents": agents}


def usage_report_document(
    records: Iterable[tuple],
    projects: Mapping[str, str],
    *,
    first: date,
    last: date,
    by: str,
    codex_default_model: str | None = None,
    home: str | None = None,
) -> dict[str, Any]:
    """Group ``usage_stats`` records. ``projects`` is each session's folder."""
    if by not in GROUPS:
        raise ValueError("by must be one of " + ", ".join(GROUPS))
    labels = project_labels(set(projects.values()), home)
    # One cell per day, project, provider and price, whatever ``by`` is, so
    # every grouping adds up the same rounded dollars.
    cells: dict[tuple, tuple[list[int], set[str]]] = {}
    hour, day = None, ""
    start, end = first.isoformat(), last.isoformat()
    for record in records:
        provider, session, model, epoch, inp, cached, created, out, _dedupe = record
        if epoch != hour:
            hour, day = epoch, datetime.fromtimestamp(epoch).date().isoformat()
        if not start <= day <= end or not inp + cached + created + out:
            continue
        long_context = getattr(record, "long_context", None)
        if long_context is None:
            long_context = usage_stats.is_long_context_request(provider, model, inp + cached + created)
        folder = projects.get(session)
        project = None if folder is None else labels[folder]
        counts, sessions = cells.setdefault((day, project, provider, model, long_context), ([0, 0, 0, 0], set()))
        for index, count in enumerate((inp, cached, created, out)):
            counts[index] += count
        sessions.add(session)

    quotes = {
        (provider, model): price_quote(provider, model, codex_default_model=codex_default_model)
        for _day, _project, provider, model, _long in cells
    }
    write_rates = {key: quote_write_rate(key[0], quote) for key, quote in quotes.items() if quote is not None}
    rows: dict[object, dict[str, int]] = {}
    agents: dict[object, set[tuple[str, str]]] = {}
    everyone: set[tuple[str, str]] = set()
    total = _amounts()
    for (day, project, provider, model, long_context), ((inp, cached, created, out), sessions) in cells.items():
        quote = quotes[provider, model]
        tokens = inp + cached + created + out
        cost = quote_cost(provider, quote, inp, cached, created, out,
                          write_rate=write_rates.get((provider, model)), long_context=long_context)
        cell = {
            "tokens_in": inp + created, "tokens_out": out, "cache_read": cached, "micros": round(cost * 1_000_000),
            "estimated_tokens": tokens if quote is not None and quote.estimated else 0,
            "unpriced_tokens": tokens if quote is None else 0,
        }
        name = {"day": day, "project": project, "provider": provider}.get(by, usage_stats.base_model_key(model))
        for amounts in (rows.setdefault(name, _amounts()), total):
            for key, count in cell.items():
                amounts[key] += count
        for group in (agents.setdefault(name, set()), everyone):
            group.update((provider, session) for session in sessions)

    published = [
        {
            "name": name, **_published(amounts, len(agents[name])),
            "cost_share_pct": round(100 * amounts["micros"] / total["micros"], 1) if total["micros"] else None,
        }
        for name, amounts in rows.items()
    ]
    if by == "day":
        published.sort(key=lambda row: row["name"])
    else:
        published.sort(key=lambda row: (row["name"] is None, -row["cost_usd"], -row["tokens"], row["name"] or ""))
    stand_ins = {
        (usage_stats.base_model_key(model), quote.priced_as)
        for (_provider, model), quote in quotes.items() if quote is not None and quote.estimated
    }
    return {
        "version": REPORT_VERSION,
        "from": start,
        "to": end,
        "timezone": str(datetime.now().astimezone().tzinfo),
        "by": by,
        "prices_as_of": usage_stats.PRICING_TABLE_AS_OF,
        "price_table_version": usage_stats.PRICING_TABLE_VERSION,
        "rows": published,
        "total": _published(total, len(everyone)),
        "estimated_models": [
            {"model": model, "priced_as": priced_as}
            for model, priced_as in sorted(stand_ins, key=lambda pair: (pair[0], pair[1] or ""))
        ],
        "unpriced_models": sorted({
            usage_stats.base_model_key(model) for (_provider, model), quote in quotes.items() if quote is None
        }),
        "reading_files": 0,
        "unread_files": 0,
        "unread_providers": [],
    }


def read_usage_report(first: date, last: date, by: str, *, home: Path | None = None) -> dict[str, Any]:
    """The report from the token index, after one bounded pass over changed files."""
    from .provider_homes import scan_usage_all_homes
    from .token_history_index import history_path, shared_index

    since = datetime.combine(first, datetime.min.time()).timestamp()
    totals = scan_usage_all_homes(
        None, aggregate=True, since_epoch=since, home=home,
        provider_ids=tuple(provider for provider in HISTORY_PROVIDERS if provider not in DATABASE_HISTORY_SCANNERS),
        budget=usage_stats.ScanBudget(usage_stats.USAGE_PASS_BUDGET_SECONDS),
    )
    coverage = [c for c in totals.source_coverage.values() if c.status != usage_stats.UsageSourceStatus.MISSING]
    failed = sorted(c.provider_id for c in coverage if c.status == usage_stats.UsageSourceStatus.FAILED)
    if failed and len(failed) == len(coverage):
        raise UsageHistoryScanError()
    records = list(totals.records)
    for scan in DATABASE_HISTORY_SCANNERS.values():
        records.extend(scan(home, since))
    document = usage_report_document(
        records, shared_index(history_path(home)).session_projects(), first=first, last=last, by=by,
        codex_default_model=default_codex_model(home), home=str(home) if home is not None else None,
    )
    document["reading_files"] = sum(c.pending_files for c in coverage)
    document["unread_files"] = sum(c.unreadable_files + c.oversized_files + c.truncated_files for c in coverage)
    document["unread_providers"] = failed
    return document
