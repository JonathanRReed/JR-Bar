"""Today's Claude usage, computed the way T3 Code does it.

A faithful port of t3code's usage pipeline (apps/server/src/usage/*
@ 5a84614), because they measurably do this best:

- **Substring gate before json.loads** (`mightCarryUsage`): a cheap
  ``'"usage"' in line`` check skips roughly half the lines and is worth
  about an order of magnitude on the parse path.
- **Global first-seen dedupe** (`dedupeKey`): Claude Code repeats the
  full ``usage`` object once per content block and again in resumed /
  forked session files -- summing naively overcounts ~2.4x. Every
  record carries the assistant message id; the aggregator keeps the
  first sighting across ALL files.
- **Per-file (size, mtime) parse cache, persisted** (`usageScanCache`):
  transcripts are append-only, so a file whose size and mtime match the
  cache is not even opened. Their measurement: a cold 30-day scan ~3.5s
  vs ~11ms warm. Serialization is positional arrays with interned
  session/model string tables -- the difference between a cache
  measured in tens of megabytes and one under a few.
- **Corrupt cache decodes to empty**: one cold scan, never a broken
  surface.
- **cacheSavingsUsd**: what prompt caching saved (cached reads billed
  at a tenth of the uncached rate) -- the stat people actually love.

Costs are local estimates under an explicitly versioned table. Unknown
models remain activity but are excluded from the estimate and reduce pricing
coverage instead of silently inheriting another model's price.
"""

from __future__ import annotations

import contextlib
import hashlib
import heapq
import hmac
import itertools
import json
import math
import os
import re
import secrets
import stat
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import BinaryIO, NamedTuple

from .capacity_sources import (
    EvidenceMetricKind,
    SupportedCapacityEvidence,
    SupportedLaneEvidence,
)
from .capacity_types import (
    ObservationState,
    QuotaEffect,
    ResetState,
    SourceHealthKind,
    SourceKey,
)
from .private_io import atomic_private_write, ensure_private_directory, read_private_text
from .providers import NegotiatedProviderSource, negotiated_provider_sources
from .reset_policy import parse_reset_epoch
from .usage_file_index import UsageFileIndex
from .usage_heatmap import build_usage_heatmap

# 8: the cache carries ``daily``, the 30-day card's per-day totals, and every
# scan reads at least the card's 30 days whatever window its caller asked for.
# 9: a Claude record keeps the exact model name, not a price-row marker.
CACHE_VERSION = 9
# 5: records carry the turn_context model instead of the literal ``codex``.
# 6: compaction requests the cumulative counter never added are records too.
CODEX_CACHE_SEMANTICS_VERSION = 6
# The byte budget below is the real bound; this one only stops the candidate
# list itself from growing without limit. At 4096 it bound FIRST on the owner's
# corpus -- 5,605 transcripts across ~/.claude and ~/.codex -- so ~1,500 files
# were re-read on every scan cycle no matter how much budget was left. A file
# with nothing inside the window costs ~320 bytes to remember, so 8192 of them
# is 2.6MB of an 8MB budget.
USAGE_CACHE_MAX_FILES = 8192
# Per-source cap on files a scan reads. When a corpus is larger the NEWEST
# files by mtime are kept: ~/.codex/sessions is date-partitioned and walked
# in path order, so keeping the first N dropped exactly the current days
# (5,540 rollouts against a 4,096 cap left every usage_history range from
# 7d up empty for the last nine days).
USAGE_INVENTORY_MAX_FILES = 8192
# A transcript of any ordinary size is streamed, never skipped: it is read in
# bounded pieces and remembered by byte offset, so a multi-gigabyte rollout is
# read once and then only for what was appended. This ceiling exists only for a
# pathological file (a sparse or runaway one) and is counted in the source's
# coverage as ``oversized_files``.
USAGE_FILE_SANITY_BYTES = 8 * 1024 * 1024 * 1024
# The most one JSONL line may hold while it is parsed. It bounds the memory a
# single hostile record can make json.loads allocate (the bytes, their decoded
# copy and the parsed objects are all alive at once). A line over it is skipped
# as one unparseable record and counted in ``malformed_lines``; the rest of the
# transcript still counts. Real provider records are far smaller.
USAGE_RECORD_MAX_BYTES = 16 * 1024 * 1024
# A ``compacted`` item holds the whole replaced history, often several MiB, and
# the one thing a scan needs from it is its id. Past this size such a line is
# never decoded: its start and its end are read instead.
USAGE_STUB_LINE_BYTES = 1024 * 1024
# Bytes before a resume offset that are hashed and remembered, so an append-only
# transcript is only continued when its already-read part is the same bytes.
USAGE_PREFIX_CHECK_BYTES = 4096
# How long one scan pass may work before it stops on a line boundary, saves
# where it got to and leaves the rest for the next pass.
USAGE_PASS_BUDGET_SECONDS = 2.0

# The scan cache is an accelerator, never the source of truth: the transcripts
# on disk are. So it is allowed to forget. Three bounds keep it from becoming
# the largest thing this process owns (measured at 18.2 MB / 211k records
# before these landed, which is most of the app's resident memory):
#
#   1. Retention -- records older than the widest window the UI can currently
#      ask for are dropped on write. Widening the graph range costs one cold
#      rescan, once, instead of every process paying for a year of history.
#   2. A byte budget on write, so a pathological corpus cannot outgrow the cap
#      between retention passes.
#   3. A byte ceiling on read, so an oversized cache written by any other
#      version degrades to a cold scan instead of being parsed into memory.
USAGE_CACHE_MAX_BYTES = 8 * 1024 * 1024
USAGE_CACHE_RETENTION_HEADROOM_SECONDS = 3 * 24 * 60 * 60
# The Claude and Codex token cards total the last 30 days: today and the 29
# local days before it. Every scan reads at least that far back, so the cache
# can always vouch for the card, whatever range the graph asked for.
USAGE_CARD_DAYS = 30
# ``daily`` is bounded on its own: at most this many distinct model keys across
# the window (a hostile rollout can name a new model on every turn), and a
# whole ``daily`` document no larger than this. Past either, it is left out and
# the card says nothing rather than total what it could not hold.
USAGE_CARD_MAX_MODELS = 256
USAGE_CARD_MAX_BYTES = 512 * 1024
_CARD_DAYS_SCHEMA = 1
#: The largest count a card day can hold (2**53: exact as a float and as the
#: Swift side's Double). A figure beyond it is a damaged file, not a month.
_CARD_COUNT_LIMIT = 2**53
# Conservative per-record cost: a serialized record plus its amortized share of
# the interning tables. Measured at ~80 bytes/record; budgeted at 110 so the
# estimate overshoots and the cap binds early rather than late.
_CACHE_BYTES_PER_RECORD = 110
_CACHE_BYTES_PER_ENTRY = 320

# The dedupe table was the single largest line item in the cache: one 64-char
# HMAC per usage event, ~99k of them. 128 bits is still absurd headroom for a
# per-machine table this size (birthday collision odds ~1e-29), and it is an
# HMAC under a per-cache secret, so truncation costs no forgery resistance.
DEDUPE_DIGEST_HEX_CHARS = 32
USAGE_MARKER = '"usage"'
CODEX_MARKER = '"token_count"'
PRICING_TABLE_VERSION = "jrbar-rates-v6"
PRICING_TABLE_AS_OF = "2026-12-23"


# (input $/MTok, output $/MTok) by model-id substring, first match wins,
# so the most specific markers come first. Cache reads bill at 0.1x input
# unless CACHE_READ_RATE_OVERRIDES says otherwise; cache writes at 1.25x.
# Rates checked 2026-12-23 against platform.claude.com/docs/en/about-claude/pricing:
# Fable 5.2 / Mythos 5.2 $8/$40 (cache read 0.025x, $0.20); Fable 5.1 /
# Mythos 5.1 $10/$50 (cache read 0.025x); Fable 5 / Mythos 5 $10/$50; Opus
# 5.5 and 5.6 $4/$20 (cache read 0.05x); Opus 4.5-4.8 and Opus 5 $5/$25;
# Opus 4 / 4.1 $15/$75; Sonnet 5, 5.5 and 5.6 $2/$10 (5.5 and 5.6 cache read
# 0.05x, $0.10); Sonnet 4-4.6 $3/$15; Haiku 5.5 $0.10/$0.50 up to a 100,000-token
# prompt and five times that over it (LONG_CONTEXT_RULES); Haiku 4.5 $1/$5;
# Haiku 3.5 $0.80/$4.
MODEL_PRICING: tuple[tuple[str, float, float], ...] = (
    ("fable-5-2", 8.0, 40.0),
    ("fable-5.2", 8.0, 40.0),
    ("mythos-5-2", 8.0, 40.0),
    ("mythos-5.2", 8.0, 40.0),
    ("fable", 10.0, 50.0),
    ("mythos", 10.0, 50.0),
    ("opus-5-6", 4.0, 20.0),
    ("opus-5.6", 4.0, 20.0),
    ("opus-5-5", 4.0, 20.0),
    ("opus-5.5", 4.0, 20.0),
    ("opus-4-5", 5.0, 25.0),
    ("opus-4-6", 5.0, 25.0),
    ("opus-4-7", 5.0, 25.0),
    ("opus-4-8", 5.0, 25.0),
    ("opus-4.5", 5.0, 25.0),
    ("opus-4.6", 5.0, 25.0),
    ("opus-4.7", 5.0, 25.0),
    ("opus-4.8", 5.0, 25.0),
    # Opus 4 and 4.1 (retired) keep the old $15/$75; anything else
    # named opus is the current $5/$25 generation.
    ("opus-4", 15.0, 75.0),
    ("opus", 5.0, 25.0),
    ("sonnet-5-6", 2.0, 10.0),
    ("sonnet-5.6", 2.0, 10.0),
    ("sonnet-5-5", 2.0, 10.0),
    ("sonnet-5.5", 2.0, 10.0),
    ("sonnet-5", 2.0, 10.0),
    ("sonnet-4", 3.0, 15.0),
    ("sonnet", 2.0, 10.0),
    # Haiku 3.5's real ids are claude-3-5-haiku-*; the "haiku-3" marker
    # only catches the rare "haiku-3..." spelling.
    ("3-5-haiku", 0.80, 4.0),
    ("3.5-haiku", 0.80, 4.0),
    ("haiku-3", 0.80, 4.0),
    ("haiku-5-5", 0.10, 0.50),
    ("haiku-5.5", 0.10, 0.50),
    ("haiku", 1.0, 5.0),
)
# Per-marker cache-read multipliers where a model departs from 0.1x.
# Fable and Mythos 5.1 and 5.2 read cache at 0.025x base input ($0.25 and
# $0.20/MTok); Opus and Sonnet 5.5 and 5.6 at 0.05x ($0.20 and $0.10); GPT-6.1
# Sol and Terra, GPT-6.2 and GPT-6.3 at 0.05x; a model with no row here uses
# 0.1x.
CACHE_READ_RATE_OVERRIDES: dict[str, float] = {
    "fable-5-2": 0.025,
    "fable-5.2": 0.025,
    "mythos-5-2": 0.025,
    "mythos-5.2": 0.025,
    "sonnet-5-5": 0.05,
    "sonnet-5.5": 0.05,
    "sonnet-5-6": 0.05,
    "sonnet-5.6": 0.05,
    "gpt-6.1-terra": 0.05,
    "gpt-6.2": 0.05,
    "gpt-6.3-astra": 0.05,
    "fable-5-1": 0.025,
    "fable-5.1": 0.025,
    "mythos-5-1": 0.025,
    "mythos-5.1": 0.025,
    "opus-5-6": 0.05,
    "opus-5.6": 0.05,
    "opus-5-5": 0.05,
    "opus-5.5": 0.05,
    "gpt-6.1-sol": 0.05,
}
# Codex models, same substring-match convention. Checked 2026-12-23
# against developers.openai.com/api/docs/pricing and each model's own page
# (standard tier, short context, at most 272K input): GPT-6.3 and 6.2 Astra
# $8/$40; GPT-6 Astra $10/$50; GPT-6.2, 6.1 and 6 Sol $2/$10; GPT-6.1 Terra
# $1/$5; GPT-6 Luna $0.10/$0.50; GPT-6.2 Cyber $40/$200, GPT-6 Cyber
# $20/$100; GPT-5.6 Sol $5/$30, Terra $2/$12, Luna $0.20/$1.20; GPT-5.5
# $5/$30; GPT-5.4 $2.50/$15; Pro tiers $30/$180 (GPT-5.2 Pro $21/$168);
# GPT-5.3-Codex and GPT-5.2 $1.75/$14; GPT-5.1 and GPT-5 $1.25/$10. Requests
# past 272K input reprice at 2x input and 1.5x output
# (LONG_CONTEXT_TOKEN_LIMIT, applied per record).
GPT_MODEL_PRICING: tuple[tuple[str, float, float], ...] = (
    ("gpt-6.3-astra", 8.0, 40.0),
    ("gpt-6.2-astra", 8.0, 40.0),
    ("gpt-6.2-sol", 2.0, 10.0),
    ("gpt-6.2-cyber", 40.0, 200.0),
    ("gpt-6-cyber", 20.0, 100.0),
    ("gpt-6.1-sol", 2.0, 10.0),
    ("gpt-6.1-terra", 1.0, 5.0),
    ("gpt-6-sol", 2.0, 10.0),
    ("gpt-6-luna", 0.10, 0.50),
    ("gpt-6-astra", 10.0, 50.0),
    ("gpt-6", 10.0, 50.0),
    ("gpt-5.6-cyber", 12.5, 75.0),
    ("gpt-5.6-luna", 0.20, 1.20),
    ("gpt-5.6-terra", 2.0, 12.0),
    ("gpt-5.6-sol", 5.0, 30.0),
    ("gpt-5.6", 5.0, 30.0),
    ("gpt-5.5-cyber", 12.5, 75.0),
    ("gpt-5.5-pro", 30.0, 180.0),
    ("gpt-5.5", 5.0, 30.0),
    ("gpt-5.4-pro", 30.0, 180.0),
    ("gpt-5.4-mini", 0.75, 4.50),
    ("gpt-5.4-nano", 0.20, 1.25),
    ("gpt-5.4", 2.50, 15.0),
    ("gpt-5.3", 1.75, 14.0),
    ("gpt-5.2-pro", 21.0, 168.0),
    ("gpt-5.2", 1.75, 14.0),
    ("gpt-5.1-codex-mini", 0.25, 2.0),
    ("gpt-5-mini", 0.25, 2.0),
    ("gpt-5-nano", 0.05, 0.40),
    ("gpt-5-pro", 15.0, 120.0),
    ("gpt-5", 1.25, 10.0),
)
# Gemini models, same substring-match convention. Checked 2026-10-07
# against ai.google.dev/gemini-api/docs/pricing: Gemini 3.1 Pro $2/$12
# (<=200K); Gemini 3.6-3.8 Flash $0.75/$3.75 introductory through
# 2026-12-31 (then $1.50/$7.50); Gemini 3.5 Flash $1.50/$9, 3.5 Flash-Lite
# $0.30/$2.50; Gemini 3 Flash $0.50/$3; 3.1 Flash-Lite $0.25/$1.50;
# 2.5 Pro $1.25/$10 (<=200K), 2.5 Flash $0.30/$2.50, 2.5 Flash-Lite
# $0.10/$0.40; cache reads 0.1x input. This table prices Gemini models
# wherever they appear in the usage graph or history.
GEMINI_MODEL_PRICING: tuple[tuple[str, float, float], ...] = (
    ("3.5-flash-lite", 0.30, 2.50),
    ("3.1-flash-lite", 0.25, 1.50),
    ("2.5-flash-lite", 0.10, 0.40),
    ("flash-lite", 0.10, 0.40),
    ("3.8-flash", 0.75, 3.75),
    ("3.7-flash", 0.75, 3.75),
    ("3.6-flash", 0.75, 3.75),
    ("3.5-flash", 1.50, 9.0),
    ("2.5-flash", 0.30, 2.50),
    ("flash", 0.50, 3.00),
    ("2.5-pro", 1.25, 10.0),
    ("pro", 2.0, 12.0),
)
#: Every model these tables price by name, and the window one of its sessions
#: starts with. Only these are list prices: any other name that a marker above
#: happens to match is an estimate. Checked 2026-12-23 against
#: platform.claude.com/docs/en/models/overview, the two price pages and
#: ai.google.dev/gemini-api/docs/pricing. Claude Code runs Fable, Sonnet 5 and
#: later, Haiku 5.5 and Opus 4.7 and later at 1M, and Opus and Sonnet 4.6 at
#: 200K unless their ``[1m]`` variant is chosen
#: (code.claude.com/docs/en/model-config). None is a window JR-Bar never
#: guesses: Codex writes its own into the transcript, and it is not the API's.
MODEL_WINDOWS: dict[str, int | None] = {
    **dict.fromkeys(
        (
            "claude-fable-5-2", "claude-mythos-5-2", "claude-fable-5-1", "claude-mythos-5-1",
            "claude-fable-5", "claude-mythos-5", "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5",
            "claude-opus-4-8", "claude-opus-4-7", "claude-sonnet-5-6", "claude-sonnet-5-5",
            "claude-sonnet-5", "claude-haiku-5-5",
        ),
        1_000_000,
    ),
    **dict.fromkeys(
        (
            "claude-opus-4-6", "claude-opus-4-5", "claude-opus-4-1", "claude-opus-4", "claude-sonnet-4-6",
            "claude-sonnet-4-5", "claude-sonnet-4", "claude-haiku-4-5",
        ),
        200_000,
    ),
    **dict.fromkeys(
        (
            "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.2-cyber", "gpt-6.1-sol", "gpt-6.1-terra",
            "gpt-6-astra", "gpt-6-sol", "gpt-6-luna", "gpt-6-cyber", "gpt-5.6", "gpt-5.6-sol", "gpt-5.6-terra",
            "gpt-5.6-luna", "gpt-5.6-cyber", "gpt-5.5", "gpt-5.5-pro", "gpt-5.4", "gpt-5.4-pro",
            "gpt-5.4-mini", "gpt-5.4-nano", "gpt-5.3-codex", "gpt-5.2", "gpt-5.2-pro", "gpt-5.2-codex",
            "gpt-5.1", "gpt-5.1-codex", "gpt-5.1-codex-max", "gpt-5.1-codex-mini", "gpt-5", "gpt-5-codex",
            "gpt-5-mini", "gpt-5-nano", "gpt-5-pro",
            "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite",
            "gemini-3.1-pro-preview", "gemini-3-flash-preview", "gemini-2.5-flash-lite",
        )
    ),
}
CACHE_READ_RATE = 0.1
CACHE_WRITE_RATE = 1.25
#: OpenAI reprices a whole request whose prompt (cached tokens included) is
#: over this many tokens: 2x the input-side rates, 1.5x the output rate.
LONG_CONTEXT_TOKEN_LIMIT = 272_000
LONG_CONTEXT_INPUT_MULTIPLIER = 2.0
LONG_CONTEXT_OUTPUT_MULTIPLIER = 1.5
#: Which models publish that tier (OpenAI's pricing page), by the same
#: substring match the price table uses; the small models and the Cyber models
#: before GPT-6 do not.
_LONG_CONTEXT_MODELS = ("gpt-6", "gpt-5.6", "gpt-5.5", "gpt-5.4")
_NO_LONG_CONTEXT_MODELS = ("gpt-5.5-cyber", "gpt-5.6-cyber", "mini", "nano")
#: Every model that reprices a whole request past a prompt size: the markers
#: that name it, the markers that exclude it, the prompt size it must exceed,
#: and what the input side and the output then cost, as multiples of the
#: table's rate. Claude Haiku 5.5 is $0.10/$0.50 up to a 100,000-token prompt
#: and $0.50/$2.50 over it, cache reads and writes included.
LONG_CONTEXT_RULES: tuple[tuple[tuple[str, ...], tuple[str, ...], int, float, float], ...] = (
    (_LONG_CONTEXT_MODELS, _NO_LONG_CONTEXT_MODELS, LONG_CONTEXT_TOKEN_LIMIT,
     LONG_CONTEXT_INPUT_MULTIPLIER, LONG_CONTEXT_OUTPUT_MULTIPLIER),
    (("haiku-5-5", "haiku-5.5"), (), 100_000, 5.0, 5.0),
)
#: A one-hour cache write bills at 2x the input rate (Anthropic's price page).
ONE_HOUR_CACHE_WRITE_RATE = 2.0
#: A Claude message that wrote some of its cache for an hour is stored as two
#: records: the usual one, and one that holds only those writes under the
#: model key plus this suffix. Both price from the same table row; the suffix
#: is what bills the second at the one-hour rate. It is never a model name.
ONE_HOUR_WRITE_SUFFIX = "|1h"

# The tables above are the hand-kept fallback. The packaged snapshot
# (resources/model_pricing.json, written by scripts/update_model_pricing.py;
# model_pricing.load_snapshot) prices by default when it loads, and a
# person's pricing_overrides win over both. Nothing here fetches a price.
HAND_MODEL_PRICING = MODEL_PRICING
HAND_GPT_MODEL_PRICING = GPT_MODEL_PRICING
HAND_GEMINI_MODEL_PRICING = GEMINI_MODEL_PRICING
HAND_CACHE_READ_RATE_OVERRIDES = dict(CACHE_READ_RATE_OVERRIDES)
HAND_MODEL_WINDOWS = dict(MODEL_WINDOWS)


def _apply_pricing_snapshot() -> bool:
    global MODEL_PRICING, GPT_MODEL_PRICING, GEMINI_MODEL_PRICING, CACHE_READ_RATE_OVERRIDES, MODEL_WINDOWS
    from .model_pricing import load_snapshot

    snapshot = load_snapshot()
    if snapshot is None:
        return False
    MODEL_PRICING = snapshot["anthropic"]
    GPT_MODEL_PRICING = snapshot["openai"]
    GEMINI_MODEL_PRICING = snapshot["gemini"]
    CACHE_READ_RATE_OVERRIDES = dict(snapshot["cache_read_overrides"])
    MODEL_WINDOWS = dict(snapshot["models"])
    return True


PRICING_SNAPSHOT_LOADED = _apply_pricing_snapshot()


def _override_rates(model: str) -> tuple[float, float] | None:
    from .model_pricing import override_for

    prices = override_for(model)
    return None if prices is None else (prices["input"], prices["output"])


def cache_read_rate_for_model(model: str) -> float:
    """The cache-read multiplier for ``model``: the person's override when
    they set one, else a table override, else ``CACHE_READ_RATE``."""
    from .model_pricing import override_for

    prices = override_for(model)
    if prices is not None and "cache_read" in prices and prices["input"] > 0:
        return prices["cache_read"] / prices["input"]
    lowered = str(model or "").lower()
    for marker, rate in CACHE_READ_RATE_OVERRIDES.items():
        if price_marker_matches(marker, lowered):
            return rate
    return CACHE_READ_RATE


def is_long_context_request(provider: str, model: str, prompt_tokens: int) -> bool:
    """Whether one request is billed at its model's long-context rates
    (OpenAI's 272K line, Claude Haiku 5.5's 100K line).

    ``prompt_tokens`` is the whole prompt (uncached, cached and written
    input). A person's own price for the model is their rate and is left as
    they set it. ``provider`` is accepted so a caller never has to guess
    which table a record came from; only the model name decides today.
    """
    del provider
    rule = _long_context_rule(model)
    if rule is None or prompt_tokens <= rule[2]:
        return False
    return _override_rates(model) is None


def _long_context_rule(model: str):
    lowered = str(model or "").lower()
    for rule in LONG_CONTEXT_RULES:
        if any(price_marker_matches(marker, lowered) for marker in rule[0]) and not any(
            marker in lowered for marker in rule[1]
        ):
            return rule
    return None


def long_context_multipliers(model: str) -> tuple[float, float]:
    """What a long-context request of ``model`` costs, as multiples of its
    table rate: ``(input side, output)``. A model with no such tier answers
    OpenAI's, which no caller asks for."""
    rule = _long_context_rule(model)
    if rule is None:
        return LONG_CONTEXT_INPUT_MULTIPLIER, LONG_CONTEXT_OUTPUT_MULTIPLIER
    return rule[3], rule[4]


def base_model_key(model: str) -> str:
    """The model a record is about, without the one-hour-write marker."""
    text = str(model or "")
    return text[: -len(ONE_HOUR_WRITE_SUFFIX)] if text.endswith(ONE_HOUR_WRITE_SUFFIX) else text


def cache_write_rate_for_model(model: str, default: float = CACHE_WRITE_RATE) -> float:
    """The cache-write multiplier for ``model``: the person's override when
    they set one, else ``default`` (1.25x for Anthropic), or 2x for the
    one-hour writes of a ``|1h`` record."""
    from .model_pricing import override_for

    prices = override_for(model)
    if prices is not None and "cache_write" in prices and prices["input"] > 0:
        return prices["cache_write"] / prices["input"]
    if str(model or "").endswith(ONE_HOUR_WRITE_SUFFIX):
        return ONE_HOUR_CACHE_WRITE_RATE
    return default


class PricingCoverage(str, Enum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class PricingCoverageMetrics:
    priced_records: int
    total_records: int
    priced_token_count: int
    total_token_count: int
    table_version: str = PRICING_TABLE_VERSION
    table_as_of: str = PRICING_TABLE_AS_OF

    @property
    def fraction(self) -> float | None:
        if self.total_token_count == 0:
            return None
        return self.priced_token_count / self.total_token_count


@dataclass
class UsageTotals:
    sessions: set[str] = field(default_factory=set)
    codex_sessions: set[str] = field(default_factory=set)
    codex_tokens: int = 0
    records: list = field(default_factory=list)
    input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_creation_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    estimated_cache_savings_usd: float = 0.0
    source_coverage: dict[str, UsageSourceCoverage] = field(default_factory=dict)
    pricing_coverage: PricingCoverageMetrics = field(default_factory=lambda: PricingCoverageMetrics(0, 0, 0, 0))
    codex_rate_limit_evidence: tuple[dict, ...] = ()
    #: When that evidence was written (epoch seconds). Without it a
    #: reading frozen days ago renders identically to a live one.
    codex_rate_limit_observed_at: float | None = None

    @property
    def cost_usd(self) -> float:
        """Compatibility alias for the explicitly estimated monetary value."""
        return self.estimated_cost_usd

    @cost_usd.setter
    def cost_usd(self, value: float) -> None:
        self.estimated_cost_usd = value

    @property
    def cache_savings_usd(self) -> float:
        """Compatibility alias for the explicitly estimated savings value."""
        return self.estimated_cache_savings_usd

    @cache_savings_usd.setter
    def cache_savings_usd(self, value: float) -> None:
        self.estimated_cache_savings_usd = value


class UsageSourceStatus(str, Enum):
    OK = "ok"
    MISSING = "missing"
    PARTIAL = "partial"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class UsageSourceCoverage:
    provider_id: str
    status: UsageSourceStatus
    root_present: bool
    root_walked: bool
    files_discovered: int
    files_read: int
    cache_hits: int
    malformed_lines: int
    unreadable_files: int
    skipped_symlinks: int
    duplicate_physical_files: int
    #: Files past ``USAGE_FILE_SANITY_BYTES``, skipped whole.
    oversized_files: int = 0
    truncated_files: int = 0
    #: Files this pass did not finish reading: its time ran out first. They
    #: are continued from where they stopped on the next pass, and the source
    #: reads as partial only until they are.
    pending_files: int = 0

    def __post_init__(self) -> None:
        counts = (
            self.files_discovered,
            self.files_read,
            self.cache_hits,
            self.malformed_lines,
            self.unreadable_files,
            self.skipped_symlinks,
            self.duplicate_physical_files,
            self.oversized_files,
            self.truncated_files,
            self.pending_files,
        )
        if any(isinstance(value, bool) or value < 0 for value in counts):
            raise ValueError("usage source coverage counts must be nonnegative")


ResolvedUsageCapture = Callable[[SourceKey, Path, list[tuple], UsageSourceCoverage], None]


@dataclass(frozen=True, slots=True)
class ProviderUsageResult:
    source_key: SourceKey
    coverage: UsageSourceCoverage
    observed_session_count: int
    input_tokens: int
    cached_input_tokens: int
    cache_creation_tokens: int
    output_tokens: int
    pricing_coverage: PricingCoverage
    priced_record_count: int
    unpriced_record_count: int
    covered_cost_estimate_usd: float | None
    covered_cache_savings_estimate_usd: float | None
    pricing_as_of: str | None

    def __post_init__(self) -> None:
        counts = (
            self.observed_session_count,
            self.input_tokens,
            self.cached_input_tokens,
            self.cache_creation_tokens,
            self.output_tokens,
            self.priced_record_count,
            self.unpriced_record_count,
        )
        estimates = (
            self.covered_cost_estimate_usd,
            self.covered_cache_savings_estimate_usd,
        )
        if not (
            type(self.source_key) is SourceKey
            and type(self.coverage) is UsageSourceCoverage
            and self.coverage.provider_id == self.source_key.provider_id
            and all(type(value) is int and value >= 0 for value in counts)
            and type(self.pricing_coverage) is PricingCoverage
            and all(
                value is None or (type(value) in {int, float} and math.isfinite(value) and value >= 0.0)
                for value in estimates
            )
            and (
                self.pricing_as_of is None
                or (type(self.pricing_as_of) is str and self.pricing_as_of == PRICING_TABLE_AS_OF)
            )
        ):
            raise ValueError("invalid provider usage result")
        if self.pricing_coverage is PricingCoverage.UNAVAILABLE:
            valid_pricing = (
                self.priced_record_count == 0
                and self.covered_cost_estimate_usd is None
                and self.covered_cache_savings_estimate_usd is None
                and self.pricing_as_of is None
            )
        elif self.pricing_coverage is PricingCoverage.PARTIAL:
            valid_pricing = (
                self.priced_record_count > 0
                and self.unpriced_record_count > 0
                and self.covered_cost_estimate_usd is not None
                and self.covered_cache_savings_estimate_usd is not None
                and self.pricing_as_of == PRICING_TABLE_AS_OF
            )
        else:
            valid_pricing = (
                self.priced_record_count > 0
                and self.unpriced_record_count == 0
                and self.covered_cost_estimate_usd is not None
                and self.covered_cache_savings_estimate_usd is not None
                and self.pricing_as_of == PRICING_TABLE_AS_OF
            )
        if not valid_pricing:
            raise ValueError("invalid provider pricing coverage")
        for name in (
            "covered_cost_estimate_usd",
            "covered_cache_savings_estimate_usd",
        ):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, float(value))


class ScanBudget:
    """How long one scan pass may keep working, on a clock the caller passes.

    A pass checks ``expired()`` between files and every few hundred lines
    inside one, stops on a line boundary and leaves the rest to the next pass.
    ``clock`` is injected so a test cranks time by hand.
    """

    __slots__ = ("_clock", "_deadline", "_seconds")

    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._seconds = max(0.0, float(seconds))
        self._deadline = clock() + self._seconds

    def restart(self) -> None:
        """Count from now. A pass spends its first moments listing the folder
        and recalling files it already knows; the allowance is for reading, so
        it starts when the reading does."""
        self._deadline = self._clock() + self._seconds

    def expired(self) -> bool:
        return self._clock() >= self._deadline

    def remaining(self) -> float:
        return max(0.0, self._deadline - self._clock())

    def share(self, parts: int) -> ScanBudget:
        """A budget for one of ``parts`` equal turns of what is left."""
        return ScanBudget(self.remaining() / max(1, parts), self._clock)


@dataclass(frozen=True, slots=True)
class _DiscoveredUsageFile:
    path: Path
    info: os.stat_result


@dataclass(frozen=True, slots=True)
class _ParseResult:
    records: list[tuple]
    malformed_lines: int
    read_ok: bool
    rate_limit_windows: tuple[dict, ...] = ()
    #: True when the parse ended exactly on a newline boundary -- the
    #: incremental-tail precondition. Prefix-bounded reads always trim
    #: to the last newline, so this is False only for degenerate files.
    eof_newline: bool = True
    #: Absolute byte offset this parse covered (the resume point for the
    #: next incremental tail). -1 means "the whole stat'd file" for
    #: paths that never learned to report it.
    parsed_size: int = -1
    #: True when the pass ran out of time before the snapshot's last complete
    #: line: ``parsed_size`` is then where the next pass picks up.
    stopped_early: bool = False
    #: ``(n, digest)`` of the ``n`` bytes just before ``parsed_size``.
    prefix_check: tuple[int, str] | None = None
    #: What a Codex scan needs to carry on mid-file (see ``_scan_codex_lines``).
    resume_state: dict | None = None
    #: Session id -> the working folder it started in, where the file says.
    folders: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True)
class _InventorySource:
    provider_id: str
    root: Path
    root_key: str | None
    walk_complete: bool
    coverage: UsageSourceCoverage
    candidates: tuple[_DiscoveredUsageFile, ...]


@dataclass(frozen=True, slots=True)
class LocalUsageInventory:
    """One frozen, bounded no-follow admission set for local evidence."""

    sources: tuple[_InventorySource, ...] = field(repr=False)

    @property
    def file_count(self) -> int:
        return sum(len(source.candidates) for source in self.sources)


@dataclass(slots=True)
class _CoverageState:
    provider_id: str
    root_present: bool = False
    root_walked: bool = False
    walk_failed: bool = False
    files_discovered: int = 0
    files_read: int = 0
    cache_hits: int = 0
    malformed_lines: int = 0
    unreadable_files: int = 0
    skipped_symlinks: int = 0
    duplicate_physical_files: int = 0
    oversized_files: int = 0
    truncated_files: int = 0
    pending_files: int = 0

    def finalize(self) -> UsageSourceCoverage:
        if not self.root_present:
            status = UsageSourceStatus.MISSING
        elif not self.root_walked:
            status = UsageSourceStatus.FAILED
        else:
            usable_files = self.files_read + self.cache_hits
            physical_candidates = max(
                0,
                self.files_discovered - self.duplicate_physical_files,
            )
            if physical_candidates > 0 and usable_files == 0 and self.unreadable_files > 0:
                status = UsageSourceStatus.FAILED
            elif (
                self.walk_failed
                or self.malformed_lines > 0
                or self.unreadable_files > 0
                or self.oversized_files > 0
                or self.truncated_files > 0
                or self.pending_files > 0
            ):
                status = UsageSourceStatus.PARTIAL
            else:
                status = UsageSourceStatus.OK
        return UsageSourceCoverage(
            provider_id=self.provider_id,
            status=status,
            root_present=self.root_present,
            root_walked=self.root_walked,
            files_discovered=self.files_discovered,
            files_read=self.files_read,
            cache_hits=self.cache_hits,
            malformed_lines=self.malformed_lines,
            unreadable_files=self.unreadable_files,
            skipped_symlinks=self.skipped_symlinks,
            duplicate_physical_files=self.duplicate_physical_files,
            oversized_files=self.oversized_files,
            truncated_files=self.truncated_files,
            pending_files=self.pending_files,
        )

    @classmethod
    def from_coverage(cls, coverage: UsageSourceCoverage) -> _CoverageState:
        return cls(
            provider_id=coverage.provider_id,
            root_present=coverage.root_present,
            root_walked=coverage.root_walked,
            walk_failed=coverage.status in {UsageSourceStatus.PARTIAL, UsageSourceStatus.FAILED}
            and not coverage.unreadable_files
            and not coverage.malformed_lines
            and not coverage.oversized_files
            and not coverage.truncated_files,
            files_discovered=coverage.files_discovered,
            skipped_symlinks=coverage.skipped_symlinks,
            duplicate_physical_files=coverage.duplicate_physical_files,
            oversized_files=coverage.oversized_files,
            truncated_files=coverage.truncated_files,
        )


def price_marker_matches(marker: str, lowered: str) -> bool:
    """Whether ``marker`` names the model ``lowered``. A marker that ends in
    a digit must end the number it names: ``fable-5-2`` is Fable 5.2
    (``claude-fable-5-2``, ``claude-fable-5-2-20261101``), never a dated
    Fable 5 (``claude-fable-5-20260115``)."""
    if not marker or not marker[-1].isdigit():
        return marker in lowered
    start = lowered.find(marker)
    while start >= 0:
        end = start + len(marker)
        if end >= len(lowered) or not lowered[end].isdigit():
            return True
        start = lowered.find(marker, start + 1)
    return False


def _price_row(table: tuple[tuple[str, float, float], ...], model: str) -> tuple[str, float, float] | None:
    lowered = str(model or "").lower()
    return next((row for row in table if price_marker_matches(row[0], lowered)), None)


def _table_price(table: tuple[tuple[str, float, float], ...], model: str) -> tuple[float, float] | None:
    override = _override_rates(model)
    if override is not None:
        return override
    row = _price_row(table, model)
    return None if row is None else row[1:]


def _pricing_for_model(model: str) -> tuple[float, float] | None:
    return _table_price(MODEL_PRICING, model)


def _gpt_pricing_for_model(model: str) -> tuple[float, float] | None:
    return _table_price(GPT_MODEL_PRICING, model)


def _gemini_pricing_for_model(model: str) -> tuple[float, float] | None:
    return _table_price(GEMINI_MODEL_PRICING, model)


_DATED_MODEL = re.compile(r"[-@]20\d{2}-?\d{2}-?\d{2}$")


def exact_model(model: str) -> str | None:
    """The table's own id for ``model``, or None when the table does not name
    it. A dated snapshot, a ``vendor/`` prefix and Claude Code's ``[1m]`` are
    the same model; a version the table has never heard of is not."""
    name = base_model_key(model).lower().rsplit("/", 1)[-1].removesuffix("[1m]")
    name = _DATED_MODEL.sub("", name)
    if name.startswith("claude-"):
        name = name.replace(".", "-")
    return name if name in MODEL_WINDOWS else None


def context_window_for_model(model: str) -> int | None:
    """The window a session on ``model`` starts with, or None when unknown."""
    name = exact_model(model)
    return None if name is None else MODEL_WINDOWS[name]


#: How a record's cache writes are billed. Anthropic charges 1.25x the input
#: rate for them, and so does OpenAI from GPT-5.6 on (its 30-minute write);
#: older OpenAI models and Google bill them at the plain input rate.
_PLAIN_CACHE_WRITE = 1.0
_PAID_WRITE_GPT_MODELS = ("gpt-6", "gpt-5.6")


@dataclass(frozen=True, slots=True)
class RecordRates:
    """Dollars per million tokens for one record, and how its cache writes bill."""

    input_rate: float
    output_rate: float
    #: The default cache-write multiplier; a person's override can still win.
    cache_write_rate: float
    #: The table row that priced it; None when the person's own rate did.
    row: str | None = None


def rates_for_record(provider: str, model: str) -> RecordRates | None:
    """The rates a record is priced at, by the model it ran; None when unpriced.

    Codex uses OpenAI's table and Claude uses Anthropic's. Other agents (Pi,
    OpenClaw, OpenCode, T3 Code) runs whatever model the person chose, so
    the model's name decides: a GPT or Codex name takes OpenAI's table, a
    Gemini name Google's, and anything else Anthropic's, which prices only
    names it recognises. A model no table recognises is None, never $0.
    """
    lowered = str(model or "").lower()
    if provider == "codex":
        family = "openai"
    elif provider == "claude":
        family = "anthropic"
    elif "gpt" in lowered or "codex" in lowered:
        family = "openai"
    elif "gemini" in lowered:
        family = "google"
    else:
        family = "anthropic"
    if family == "openai":
        table = GPT_MODEL_PRICING
        paid = any(price_marker_matches(marker, lowered) for marker in _PAID_WRITE_GPT_MODELS)
        write = CACHE_WRITE_RATE if paid else _PLAIN_CACHE_WRITE
    elif family == "google":
        table = GEMINI_MODEL_PRICING
        write = _PLAIN_CACHE_WRITE
    else:
        table = MODEL_PRICING
        write = CACHE_WRITE_RATE
    override = _override_rates(model)
    if override is not None:
        return RecordRates(*override, write)
    row = _price_row(table, model)
    return None if row is None else RecordRates(row[1], row[2], write, row[0])


def _record_model_key(model: str) -> str:
    """The name a transcript record stores: the model exactly as the
    transcript wrote it, so a later price table can reprice it. A message
    Claude Code made up itself (``<synthetic>``) names no model."""
    name = str(model or "").strip()
    return name if 0 < len(name) <= 256 and name != "<synthetic>" else "unknown"


def _token_counts(mapping: dict, keys: tuple[str, ...]) -> tuple[int, ...] | None:
    values: list[int] = []
    for key in keys:
        value = mapping.get(key, 0)
        # JSON token counts are normally small integers. They need neither a
        # float allocation nor the general numeric conversion below.
        if type(value) is int:
            if 0 <= value <= _CARD_COUNT_LIMIT:
                values.append(value)
                continue
            return None
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not 0 <= value <= _CARD_COUNT_LIMIT
        ):
            return None
        values.append(int(value))
    return tuple(values)


def _record_from_line(line: str, session_id: str, dedupe_secret: bytes) -> tuple | None:
    """[session, model, epoch, input, cached_in, cache_create, output,
    dedupe_key] or None. The gate has already run."""
    records = _records_from_line(line, session_id, dedupe_secret)
    return records[0] if records else None


def one_hour_cache_writes(usage: dict, created: int) -> int:
    """How many of a message's cache writes were for an hour (0 when unstated)."""
    breakdown = usage.get("cache_creation")
    if not isinstance(breakdown, dict):
        return 0
    value = breakdown.get("ephemeral_1h_input_tokens")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    if not math.isfinite(float(value)) or value <= 0:
        return 0
    return min(int(value), created)


def _records_from_line(line: str, session_id: str, dedupe_secret: bytes) -> list[tuple]:
    """The record for one assistant message, plus a second one holding its
    one-hour cache writes when it made any. Empty when the line is no usage."""
    return _claude_line(line, session_id, dedupe_secret)[0]


def _claude_line(
    line: str, session_id: str, dedupe_secret: bytes, model_keys: dict[str, str] | None = None,
    folders: dict[str, str] | None = None,
) -> tuple[list[tuple], bool]:
    """``(records, damaged)`` for one Claude line that carries the usage marker.

    ``damaged`` is True when the line should have counted and could not: it is
    not JSON, is over the line cap, or is an assistant message whose usage,
    time or id cannot be read. A line that merely mentions usage (an
    attachment, a user row whose tool result has a ``usage`` key) is not a
    record and not damage, so it never makes a complete history read partial.
    """
    if _line_over_cap(line):
        return [], True
    try:
        row = json.loads(line)
    except (json.JSONDecodeError, RecursionError, ValueError):
        return [], True
    if not isinstance(row, dict):
        return [], True
    kind = row.get("type")
    if kind != "assistant":
        # A row of another kind that mentions usage is not a record; a row
        # that names no kind at all is one this scan cannot place.
        return [], not isinstance(kind, str)
    message = row.get("message")
    if not isinstance(message, dict):
        return [], False
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return [], False
    timestamp = row.get("timestamp")
    if not isinstance(timestamp, str):
        return [], True
    try:
        epoch = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return [], True

    raw_dedupe = str(message.get("id") or "")
    if not raw_dedupe:
        # No message id means no safe dedupe; skip rather than overcount.
        return [], True
    dedupe = "message:" + hmac.digest(dedupe_secret, raw_dedupe.encode("utf-8"), "sha256").hex()[:DEDUPE_DIGEST_HEX_CHARS]
    counts = _token_counts(
        usage,
        (
            "input_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "output_tokens",
        ),
    )
    if counts is None:
        return [], True
    if folders is not None and session_id not in folders:
        _note_folder(folders, session_id, row.get("cwd"))
    model = str(message.get("model") or "")
    if model_keys is None or len(model) > 256:
        model_key = _record_model_key(model)
    else:
        model_key = model_keys.get(model)
        if model_key is None:
            model_key = _record_model_key(model)
            if len(model_keys) >= 64:
                model_keys.clear()
            model_keys[model] = model_key
    one_hour = one_hour_cache_writes(usage, counts[2])
    records = [
        (
            "claude", session_id, model_key, epoch,
            counts[0], counts[1], counts[2] - one_hour, counts[3], dedupe,
        )
    ]
    if one_hour:
        records.append(
            (
                "claude", session_id, model_key + ONE_HOUR_WRITE_SUFFIX, epoch,
                0, 0, one_hour, 0, dedupe + ONE_HOUR_WRITE_SUFFIX,
            )
        )
    return records, False


def _note_folder(folders: dict[str, str], session_id: str, value: object) -> None:
    if isinstance(value, str) and 0 < len(value) <= 4096:
        folders[session_id] = value


#: Stands in for a line over ``USAGE_RECORD_MAX_BYTES`` that carries a
#: marker: the scanners count it malformed without it ever being held whole.
_OVERSIZED_LINE = object()
_CLAUDE_MARKERS = (USAGE_MARKER.encode("ascii"),)
_CODEX_MARKERS = (
    CODEX_MARKER.encode("ascii"), b'"session_meta"', b'"turn_context"',
    b'"token_usage_record"', b'"compacted"',
)
#: Markers whose over-cap lines are not damage. A ``compacted`` item carries
#: the whole replaced history, so one in three is over the cap on a busy
#: Mac; counting each as a malformed line would turn coverage partial for a
#: line that holds no usage of its own.
_CODEX_SOFT_MARKERS = (b'"token_usage_record"', b'"compacted"')
_READ_BUFFER_BYTES = 256 * 1024
#: How much of the end of an over-cap line is kept: Codex writes a compacted
#: item's ``compaction_response_id`` after its history, near the end.
_OVER_CAP_TAIL_BYTES = 16 * 1024
_COMPACTED_TYPE = re.compile(rb'"type"\s*:\s*"compacted"')
_COMPACTION_ID = re.compile(rb'"compaction_response_id"\s*:\s*"([^"\\]{1,256})"')
_LINE_TIMESTAMP = re.compile(rb'"timestamp"\s*:\s*"([^"\\]{1,40})"')


def _compaction_stub(head: bytes, tail: bytes) -> str | None:
    """A minimal ``compacted`` line for an over-cap one, or None.

    The type and timestamp are read from the start of the line and the id from
    its end; the megabytes between are never decoded.
    """
    start = head[:1024]
    if _COMPACTED_TYPE.search(start) is None:
        return None
    found = _COMPACTION_ID.findall(tail)
    if not found:
        return None
    stamp = _LINE_TIMESTAMP.search(start)
    return json.dumps(
        {
            "type": "compacted",
            "timestamp": stamp.group(1).decode("ascii", errors="replace") if stamp else None,
            "payload": {"compaction_response_id": found[-1].decode("ascii", errors="replace")},
        },
        separators=(",", ":"),
    )


class _OverCapLine:
    """What was learned about a line over ``USAGE_RECORD_MAX_BYTES`` while
    skipping it: whether it carried a hard or a soft marker, and its tail."""

    __slots__ = ("hard", "soft", "tail")

    def __init__(self, hard: bool, soft: bool, tail: bytes) -> None:
        self.hard = hard
        self.soft = soft
        self.tail = tail


#: Lines are weighed as they are read (one each, plus one per 16 KiB) and the
#: pass's clock is looked at every time the weight passes this: about every 512
#: ordinary lines, or every 8 MiB of long ones.
_BUDGET_CHECK_WEIGHT = 512


def _line_over_cap(line: str) -> bool:
    """Is this decoded line longer than ``USAGE_RECORD_MAX_BYTES`` in UTF-8?

    The reader already refuses an over-cap line, so this only guards a caller
    that hands over lines itself; it encodes only a line that could be over.
    """
    cap = USAGE_RECORD_MAX_BYTES
    size = len(line)
    return size > cap or (size * 4 > cap and len(line.encode("utf-8")) > cap)


def _prefix_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _prefix_check_of(handle: BinaryIO, offset: int) -> tuple[int, str] | None:
    """``(n, digest)`` of the up-to-``USAGE_PREFIX_CHECK_BYTES`` bytes that end
    at ``offset``, or None when the handle cannot be read at a position."""
    count = min(USAGE_PREFIX_CHECK_BYTES, offset)
    if count <= 0:
        return None
    try:
        data = os.pread(handle.fileno(), count, offset - count)
    except (AttributeError, OSError, ValueError):
        return None
    return (count, _prefix_digest(data)) if len(data) == count else None


def _is_finished_record(
    raw: bytes, remaining: int, cap: int, markers: tuple[bytes, ...],
) -> bool:
    """Is this unterminated last line, read up to the snapshot's end, a
    complete JSON object that carries a marker? A JSON object only parses once
    its closing brace is written, so a line half written never passes."""
    if len(raw) != remaining or len(raw) > cap or not any(marker in raw for marker in markers):
        return False
    body = raw.rstrip(b"\r")
    if not body.endswith(b"}"):
        return False
    try:
        return isinstance(json.loads(body), dict)
    except (ValueError, RecursionError):
        return False


class _VerifiedPrefix:
    """One identity-checked snapshot of a transcript, read a line at a time.

    ``lines(markers)`` yields each complete line that carries one of
    ``markers``, decoded, and ``_OVERSIZED_LINE`` for an over-cap line
    that carries one; lines without a marker are never decoded. Reading
    stops at the snapshot's size and the unfinished last line is left
    for the next read, or sooner, on a line boundary, when the pass's
    ``budget`` runs out (``stopped_early``). Once consumed, ``parsed_size``
    is the absolute offset just past the last complete line, ``prefix_check``
    fingerprints the bytes just before it, and ``read_ok`` is False if the
    read failed part way.
    """

    __slots__ = (
        "_budget", "_handle", "_remaining", "parsed_size", "prefix_check",
        "read_ok", "stopped_early",
    )

    def __init__(
        self,
        handle: BinaryIO,
        resume_offset: int,
        snapshot_size: int,
        budget: ScanBudget | None = None,
    ) -> None:
        self._handle = handle
        self._remaining = snapshot_size - resume_offset
        self._budget = budget
        self.parsed_size = resume_offset
        self.read_ok = True
        self.stopped_early = False
        self.prefix_check: tuple[int, str] | None = None

    def lines(
        self,
        markers: tuple[bytes, ...],
        soft_markers: tuple[bytes, ...] = (),
    ) -> Iterator[str | object]:
        """``soft_markers`` (a subset of ``markers``) mark lines whose being
        over the stub size is not damage: such a line is skipped quietly, or,
        for a ``compacted`` item whose id can be read from its ends, replaced
        by a stub that names it. A line over ``USAGE_RECORD_MAX_BYTES`` is
        never held whole: it is counted as one unparseable record when it
        carries a hard marker."""
        handle = self._handle
        cap = USAGE_RECORD_MAX_BYTES
        stub_cap = min(USAGE_STUB_LINE_BYTES, cap)
        hard_markers = tuple(marker for marker in markers if marker not in soft_markers)
        budget = self._budget
        weight = 0
        try:
            while self._remaining > 0:
                if budget is not None and weight >= _BUDGET_CHECK_WEIGHT:
                    weight = 0
                    if budget.expired():
                        self.stopped_early = True
                        return
                limit = min(self._remaining, cap + 1)
                raw = handle.readline(limit)
                if not raw.endswith(b"\n"):
                    if len(raw) < limit or limit == self._remaining:
                        # The last line has no newline yet, or the file is
                        # shorter than its snapshot. A last line that is a
                        # whole record counts now (the newline that follows
                        # it is an empty line to the next read); one still
                        # being written is left until its writer is done.
                        if _is_finished_record(raw, self._remaining, cap, markers):
                            self._remaining -= len(raw)
                            self.parsed_size += len(raw)
                            yield raw.decode("utf-8", errors="replace")
                        return
                    before = self.parsed_size
                    over = self._skip_rest_of_line(raw, hard_markers, soft_markers)
                    if over is None:
                        return
                    weight += 1 + ((self.parsed_size - before) >> 14)
                    verdict = self._over_cap_verdict(raw, over)
                    if verdict is not None:
                        yield verdict
                    continue
                size = len(raw)
                self._remaining -= size
                self.parsed_size += size
                weight += 1 + (size >> 14)
                for marker in markers:
                    if marker in raw:
                        break
                else:
                    continue
                if size > cap:
                    over = _OverCapLine(
                        any(marker in raw for marker in hard_markers),
                        any(marker in raw for marker in soft_markers),
                        raw[-_OVER_CAP_TAIL_BYTES:],
                    )
                    verdict = self._over_cap_verdict(raw, over)
                    if verdict is not None:
                        yield verdict
                    continue
                if size > stub_cap:
                    verdict = self._big_line_verdict(raw, hard_markers, soft_markers)
                    if verdict is not None:
                        yield verdict
                    continue
                yield raw.decode("utf-8", errors="replace")
        except OSError:
            self.read_ok = False
        finally:
            if self.read_ok:
                self.prefix_check = _prefix_check_of(handle, self.parsed_size)
            handle.close()

    @staticmethod
    def _big_line_verdict(
        raw: bytes,
        hard_markers: tuple[bytes, ...],
        soft_markers: tuple[bytes, ...],
    ) -> str | None:
        """A line between the stub size and the cap, held whole: a compaction
        becomes its stub, anything else that may carry usage is decoded for the
        parser, and a line that only mentions a soft marker is skipped."""
        if any(marker in raw for marker in soft_markers):
            stub = _compaction_stub(raw, raw[-_OVER_CAP_TAIL_BYTES:])
            if stub is not None:
                return stub
            if not any(marker in raw for marker in hard_markers):
                return None
        return raw.decode("utf-8", errors="replace")

    @staticmethod
    def _over_cap_verdict(head: bytes, over: _OverCapLine) -> str | object | None:
        if over.soft:
            stub = _compaction_stub(head, over.tail)
            if stub is not None:
                return stub
        return _OVERSIZED_LINE if over.hard else None

    def _skip_rest_of_line(
        self,
        head: bytes,
        hard_markers: tuple[bytes, ...],
        soft_markers: tuple[bytes, ...],
    ) -> _OverCapLine | None:
        """Read past an over-cap line in bounded pieces.

        What was learned about it (see ``_OverCapLine``), or None if it runs
        past the snapshot unfinished (it is then left unread).
        """
        # A marker may straddle two pieces, so each piece is searched
        # together with the end of the one before it.
        every = (*hard_markers, *soft_markers)
        overlap = max(len(marker) for marker in every) - 1
        hard = any(marker in head for marker in hard_markers)
        soft = any(marker in head for marker in soft_markers)
        window = head[len(head) - overlap:]
        tail = head[-_OVER_CAP_TAIL_BYTES:]
        consumed = len(head)
        while True:
            left = self._remaining - consumed
            if left <= 0:
                return None
            piece = self._handle.readline(min(left, _READ_BUFFER_BYTES))
            if not piece:
                return None
            consumed += len(piece)
            joined = window + piece
            if not hard:
                hard = any(marker in joined for marker in hard_markers)
            if not soft:
                soft = any(marker in joined for marker in soft_markers)
            window = joined[len(joined) - overlap:]
            tail = (tail + piece)[-_OVER_CAP_TAIL_BYTES:]
            if piece.endswith(b"\n"):
                break
        self._remaining -= consumed
        self.parsed_size += consumed
        return _OverCapLine(hard, soft, tail)


def _read_verified_prefix(
    path: Path,
    expected_stat: os.stat_result,
    resume_offset: int = 0,
    budget: ScanBudget | None = None,
    prefix_check: tuple[int, str] | None = None,
) -> _VerifiedPrefix | None:
    """The snapshot of a possibly still-growing file, or None.

    The scan works from a FROZEN inventory: every candidate is stat'd
    first, then parsed. A live agent transcript appends every few
    seconds, so by the time the loop reached the busiest file its size
    no longer matched the stat and the strict open refused it -- the
    hottest file was skipped as "unreadable" on EVERY scan, and codex's
    rate windows froze at whatever an older file last said (observed
    live 2026-08-20: weekly pinned at 99% while the active rollout said
    95%). Growth is not corruption: same device and inode, size and
    mtime at or past the snapshot, is the same file with more history.
    The identity checks run here; the returned reader then streams
    exactly the snapshot's bytes from the checked descriptor. Reading a
    whole transcript at once held bytes, a joined copy, a decoded copy
    and its split lines together: 2.6 GB at the peak of a cold Codex
    scan, and the allocator never handed it back.

    A resume past byte zero also proves the part already read is still the
    same bytes: ``prefix_check`` (what the previous read saved) must match the
    file just before ``resume_offset``, or the file was rewritten in place and
    None comes back, so the caller reads it from the start.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        current = os.fstat(descriptor)
        verified = (
            stat.S_ISREG(current.st_mode)
            and current.st_dev == expected_stat.st_dev
            and current.st_ino == expected_stat.st_ino
            and current.st_size >= expected_stat.st_size
            and current.st_mtime_ns >= expected_stat.st_mtime_ns
            and 0 <= resume_offset <= expected_stat.st_size
        )
        if verified and resume_offset > 0 and prefix_check is not None:
            count, digest = prefix_check
            verified = (
                type(count) is int
                and type(digest) is str
                and 0 < count <= resume_offset
                and _prefix_digest(os.pread(descriptor, count, resume_offset - count)) == digest
            )
        if verified:
            os.lseek(descriptor, resume_offset, os.SEEK_SET)
    except OSError:
        verified = False
    if not verified:
        os.close(descriptor)
        return None
    return _VerifiedPrefix(
        open(descriptor, "rb", buffering=_READ_BUFFER_BYTES),
        resume_offset,
        expected_stat.st_size,
        budget,
    )


def _open_snapshot(
    path: Path,
    expected_stat: os.stat_result,
    resume_offset: int = 0,
    budget: ScanBudget | None = None,
    prefix_check: tuple[int, str] | None = None,
) -> _VerifiedPrefix | None:
    """``_read_verified_prefix`` with only the arguments that are in play, so
    the plain whole-file read keeps the call shape its spies expect."""
    arguments: list[object] = [path, expected_stat]
    options: dict[str, object] = {}
    if resume_offset:
        arguments.append(resume_offset)
    if budget is not None:
        options["budget"] = budget
    if prefix_check is not None:
        options["prefix_check"] = prefix_check
    return _read_verified_prefix(*arguments, **options)


def _codex_private_id(prefix: str, value: str, dedupe_secret: bytes) -> str:
    digest = hmac.digest(dedupe_secret, value.encode("utf-8"), "sha256").hex()
    return prefix + digest[:DEDUPE_DIGEST_HEX_CHARS]


def _codex_event_dedupe(
    session_id: str,
    parent_id: str | None,
    root_id: str | None,
    timestamp: str,
    totals: tuple[int, int, int, int],
    dedupe_secret: bytes,
    *,
    ownership: str,
) -> str:
    """Stable identity for a token event copied into resumed/forked rollouts."""
    payload = json.dumps([timestamp, *totals], separators=(",", ":"))
    digest = _codex_private_id("", payload, dedupe_secret)
    session = (
        session_id.removeprefix("codex-session:")
        if session_id.startswith("codex-session:")
        else _codex_private_id("", session_id, dedupe_secret)
    )
    parent = (parent_id or "-").removeprefix("codex-session:")
    root = (root_id or "-").removeprefix("codex-session:")
    return "codex-event:" + ":".join((ownership, session, parent, root, digest)) + ":" + ":".join(
        str(value) for value in totals
    )


def _codex_event_identity(
    value: object,
) -> tuple[str, str, str | None, str | None, str] | None:
    if not isinstance(value, str) or not value.startswith("codex-event:"):
        return None
    fields = value.split(":", 9)
    if len(fields) != 10 or fields[1] not in {"own", "inherited", "boundary"}:
        return None
    event_id = fields[5]
    if len(event_id) != DEDUPE_DIGEST_HEX_CHARS:
        return None
    return (
        fields[1],
        fields[2],
        None if fields[3] == "-" else fields[3],
        None if fields[4] == "-" else fields[4],
        event_id,
    )


def _codex_context_from_dedupe(
    value: object,
) -> tuple[str | None, str | None] | None:
    identity = _codex_event_identity(value)
    if identity is None:
        return None
    return identity[2], identity[3]


def _codex_endpoint_from_dedupe(value: object) -> tuple[int, int, int, int] | None:
    if not isinstance(value, str) or not value.startswith("codex-event:"):
        return None
    fields = value.rsplit(":", 4)[-4:]
    try:
        counts = tuple(int(field) for field in fields)
    except ValueError:
        return None
    if len(counts) != 4 or any(value < 0 for value in counts):
        return None
    return counts


_CODEX_COUNT_KEYS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")


def _codex_compaction_candidate(row: dict, payload: object, current_model: str):
    """(response id, epoch, canonical counts, raw counts, thread total, model)
    for a ``token_usage_record`` row, or None when it cannot be used."""
    if not isinstance(payload, dict):
        return None
    response_id = payload.get("response_id")
    if not isinstance(response_id, str) or not response_id.strip() or len(response_id) > 256:
        return None
    usage = payload.get("usage")
    raw = _token_counts(usage, _CODEX_COUNT_KEYS) if isinstance(usage, dict) else None
    if raw is None or not any(raw):
        return None
    try:
        epoch = datetime.fromisoformat(str(row.get("timestamp")).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None
    total = payload.get("thread_token_usage")
    thread_total = _token_counts(total, _CODEX_COUNT_KEYS) if isinstance(total, dict) else None
    model = payload.get("model")
    model = model.strip()[:128] if isinstance(model, str) and model.strip() else current_model
    canonical = (max(0, raw[0] - raw[1] - raw[2]), raw[1], raw[2], raw[3])
    return response_id.strip(), epoch, canonical, raw, thread_total, model


def _codex_compaction_record(held: tuple, session_id: str, dedupe_secret: bytes, response_id: str) -> tuple:
    """One record for a compaction request. Its key is its response id, so a
    fork that replays the compaction counts it once, wherever it was copied."""
    epoch, canonical, _raw, _total, model = held
    return (
        "codex", session_id, model, epoch, *canonical,
        "codex-response:" + _codex_private_id("", response_id, dedupe_secret),
    )


#: The most compaction ids (each of the three tables) a rollout's saved resume
#: state may carry; a rollout past it is read from the start next time.
_CODEX_STATE_LIMIT = 20_000
#: How many response ids a rollout remembers in each of two tables: usage
#: records held while they wait for a ``compacted`` marker that names them, and
#: ids already settled. Almost every response writes a record and almost none
#: is ever named by a compaction, so a long rollout would hold tens of
#: thousands of each; a marker comes within a few lines of its record, so only
#: the newest are kept. The bound is the same whole or in halves, and it keeps
#: the saved state small.
_CODEX_RECENT_IDS_LIMIT = 2048
_CODEX_STATE_VERSION = 1


def _codex_state_document(
    *,
    session_id: str,
    parent_id: str | None,
    root_id: str | None,
    fork_boundary: float | None,
    totals: tuple[int, int, int, int] | None,
    model: str,
    compacted_ids: set[str],
    emitted_ids: dict[str, None],
    latest_usage_id: str | None,
    pending_usage: dict[str, tuple],
) -> dict | None:
    """Everything a Codex scan holds between lines, as plain JSON, so a pass
    that stops mid-rollout (or a later one that finds it grown) carries on as
    if it had never stopped. None when it holds more than a state may."""
    if max(len(compacted_ids), len(emitted_ids), len(pending_usage)) > _CODEX_STATE_LIMIT:
        return None
    return {
        "v": _CODEX_STATE_VERSION,
        "session": session_id,
        "parent": parent_id,
        "root": root_id,
        "fork": fork_boundary,
        "totals": list(totals) if totals is not None else None,
        "model": model,
        "compacted": sorted(compacted_ids),
        "emitted": list(emitted_ids),
        "latest": latest_usage_id,
        "pending": {
            response_id: [epoch, list(canonical), list(raw), list(total) if total is not None else None, held_model]
            for response_id, (epoch, canonical, raw, total, held_model) in pending_usage.items()
        },
    }


def _counts4(value: object) -> tuple[int, int, int, int] | None:
    if (
        isinstance(value, (list, tuple))
        and len(value) == 4
        and all(type(item) is int and 0 <= item <= _CARD_COUNT_LIMIT for item in value)
    ):
        return (value[0], value[1], value[2], value[3])
    return None


def _restore_codex_state(document: object) -> dict | None:
    """The inverse of ``_codex_state_document``; None for anything that is not
    exactly its output, so a damaged cache reads the rollout from the start."""
    if not isinstance(document, dict) or document.get("v") != _CODEX_STATE_VERSION:
        return None

    def optional_text(value: object) -> str | bool | None:
        if value is None or (isinstance(value, str) and 0 < len(value) <= 512):
            return value
        return False

    session, parent, root = (optional_text(document.get(name)) for name in ("session", "parent", "root"))
    model, latest = document.get("model"), optional_text(document.get("latest"))
    fork = document.get("fork")
    if (
        not isinstance(session, str)
        or parent is False
        or root is False
        or latest is False
        or not isinstance(model, str)
        or not 0 < len(model) <= 128
        or not (fork is None or (type(fork) in {int, float} and math.isfinite(fork)))
    ):
        return None
    raw_totals = document.get("totals")
    totals = _counts4(raw_totals) if raw_totals is not None else None
    if raw_totals is not None and totals is None:
        return None
    sets = []
    for name in ("compacted", "emitted"):
        values = document.get(name)
        if (
            not isinstance(values, list)
            or len(values) > _CODEX_STATE_LIMIT
            or not all(isinstance(item, str) and 0 < len(item) <= 256 for item in values)
        ):
            return None
        sets.append(list(dict.fromkeys(values)))
    raw_pending = document.get("pending")
    if not isinstance(raw_pending, dict) or len(raw_pending) > _CODEX_STATE_LIMIT:
        return None
    pending: dict[str, tuple] = {}
    for response_id, item in raw_pending.items():
        if not (isinstance(response_id, str) and isinstance(item, list) and len(item) == 5):
            return None
        epoch, canonical, raw, total, held_model = item
        counts = (_counts4(canonical), _counts4(raw), _counts4(total) if total is not None else None)
        if (
            type(epoch) not in {int, float}
            or not math.isfinite(epoch)
            or counts[0] is None
            or counts[1] is None
            or (total is not None and counts[2] is None)
            or not isinstance(held_model, str)
        ):
            return None
        pending[response_id] = (float(epoch), counts[0], counts[1], counts[2], held_model)
    return {
        "session": session, "parent": parent, "root": root,
        "fork": None if fork is None else float(fork),
        "totals": totals, "model": model, "latest": latest,
        "compacted": sets[0], "emitted": sets[1], "pending": pending,
    }


def _remember_response(settled: dict[str, None], response_id: str) -> None:
    """Note a settled response id, forgetting the oldest past the bound."""
    settled[response_id] = None
    if len(settled) > _CODEX_RECENT_IDS_LIMIT:
        del settled[next(iter(settled))]


def _scan_codex_lines(
    handle,
    *,
    fallback_session_id: str,
    dedupe_secret: bytes,
    initial_totals: tuple[int, int, int, int] | None = None,
    initial_parent_id: str | None = None,
    initial_root_id: str | None = None,
    initial_model: str | None = None,
    initial_state: dict | None = None,
    state_out: dict | None = None,
    folders: dict[str, str] | None = None,
):
    """Parse Codex token deltas and logical lineage from a rollout.

    Modern Codex rows carry ``last_token_usage``, the usage added by that
    event. Rollout forks and resumes copy those rows verbatim, so their stable
    timestamp plus cumulative endpoint is also the safe cross-file dedupe key.
    Older rows without a delta are converted from their cumulative sequence.

    A scan that carries on from an earlier one passes that scan's
    ``state_out`` back as ``initial_state`` (checked by
    ``_restore_codex_state``): the session, lineage, fork boundary, running
    totals, model and the compaction bookkeeping all carry across the cut, so
    reading a rollout in two halves counts exactly what reading it whole does.
    ``state_out`` is filled when the lines are used up.
    """
    records: list[tuple] = []
    logical_session_id = fallback_session_id
    parent_id = initial_parent_id
    root_id = initial_root_id
    fork_boundary = None
    previous_totals = initial_totals
    legacy_tail_without_baseline = False
    rate_limit_windows: tuple[dict, ...] = ()
    malformed_lines = 0
    eof_newline = True
    # A rollout names its model in a ``turn_context`` row and the token events
    # after it say nothing, so a read that resumes mid-turn starts from the
    # model of the last cached record. That is the model of the turn the
    # cached part ended in unless a ``turn_context`` for a new model landed
    # after its last token event and before the scan; a full rescan corrects
    # that one case.
    current_model = initial_model or "codex"
    # Compaction requests: a request of its own that the thread's cumulative
    # counter may not include. A ``token_usage_record`` is held until a
    # ``compacted`` item names its response id (either order), and dropped
    # when the next counter advance already accounts for it.
    compacted_ids: set[str] = set()
    pending_usage: dict[str, tuple] = {}
    emitted_ids: dict[str, None] = {}
    latest_usage_id: str | None = None
    if initial_state is not None:
        logical_session_id = initial_state["session"]
        parent_id = initial_state["parent"]
        root_id = initial_state["root"]
        fork_boundary = initial_state["fork"]
        previous_totals = initial_state["totals"]
        current_model = initial_state["model"]
        compacted_ids = set(initial_state["compacted"])
        emitted_ids = dict.fromkeys(initial_state["emitted"])
        latest_usage_id = initial_state["latest"]
        pending_usage = dict(initial_state["pending"])
    for line in handle:
        if line is _OVERSIZED_LINE:
            malformed_lines += 1
            continue
        eof_newline = line.endswith("\n")
        if (
            CODEX_MARKER not in line
            and '"session_meta"' not in line
            and '"turn_context"' not in line
            and '"token_usage_record"' not in line
            and '"compacted"' not in line
        ):
            continue
        if _line_over_cap(line):
            malformed_lines += 1
            continue
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, RecursionError, ValueError):
            malformed_lines += 1
            continue
        if not isinstance(row, dict):
            malformed_lines += 1
            continue
        payload = row.get("payload")
        if row.get("type") == "compacted":
            marked = payload.get("compaction_response_id") if isinstance(payload, dict) else None
            if isinstance(marked, str) and marked.strip() and len(marked) <= 256:
                marked = marked.strip()
                compacted_ids.add(marked)
                held = pending_usage.pop(marked, None)
                if held is not None and marked not in emitted_ids:
                    _remember_response(emitted_ids, marked)
                    records.append(_codex_compaction_record(held, logical_session_id, dedupe_secret, marked))
            continue
        if row.get("type") == "token_usage_record":
            held = _codex_compaction_candidate(row, payload, current_model)
            if held is None:
                continue
            response_id = held[0]
            if response_id in emitted_ids:
                continue
            latest_usage_id = response_id
            if response_id in compacted_ids:
                _remember_response(emitted_ids, response_id)
                records.append(_codex_compaction_record(held[1:], logical_session_id, dedupe_secret, response_id))
            else:
                pending_usage.setdefault(response_id, held[1:])
                if len(pending_usage) > _CODEX_RECENT_IDS_LIMIT:
                    del pending_usage[next(iter(pending_usage))]
            continue
        if row.get("type") == "session_meta" and isinstance(payload, dict):
            candidate = payload.get("id")
            if isinstance(candidate, str) and candidate and len(candidate) <= 256:
                logical_session_id = _codex_private_id(
                    "codex-session:", candidate, dedupe_secret
                )
                if folders is not None and logical_session_id not in folders:
                    _note_folder(folders, logical_session_id, payload.get("cwd"))
            forked_from = payload.get("forked_from_id")
            if isinstance(forked_from, str) and forked_from and len(forked_from) <= 256:
                parent_id = _codex_private_id(
                    "codex-session:", forked_from, dedupe_secret
                )
                raw_boundary = payload.get("timestamp", row.get("timestamp"))
                try:
                    fork_boundary = datetime.fromisoformat(
                        str(raw_boundary).replace("Z", "+00:00")
                    ).timestamp()
                except (TypeError, ValueError):
                    fork_boundary = None
            raw_root = payload.get("parent_thread_id")
            if isinstance(raw_root, str) and raw_root and len(raw_root) <= 256:
                root_id = _codex_private_id(
                    "codex-session:", raw_root, dedupe_secret
                )
            continue
        if row.get("type") == "turn_context" and isinstance(payload, dict):
            # The model the turn actually ran on (``gpt-5.3-codex-spark``,
            # ``gpt-6-astra``); token rows never name it. Later records
            # are priced at this model instead of the literal ``codex``.
            candidate_model = payload.get("model")
            if isinstance(candidate_model, str) and 0 < len(candidate_model) <= 128:
                current_model = candidate_model.strip() or current_model
            continue
        limits = payload.get("rate_limits") if isinstance(payload, dict) else None
        if isinstance(limits, dict):
            rate_limit_windows = tuple(codex_windows_from_limits(limits, allow_inventory=False))
        if not isinstance(payload, dict) or payload.get("type") != "token_count":
            malformed_lines += 1
            continue
        info = payload.get("info")
        if info is None and "info" in payload:
            # Codex also sends a token_count with a null ``info`` just to carry
            # its rate limits (read above): an event with no usage in it, not
            # a record that went wrong.
            continue
        if not isinstance(info, dict):
            malformed_lines += 1
            continue
        totals = info.get("total_token_usage")
        if not isinstance(totals, dict):
            malformed_lines += 1
            continue
        counts = _token_counts(
            totals,
            (
                "input_tokens",
                "cached_input_tokens",
                "cache_write_input_tokens",
                "output_tokens",
            ),
        )
        if counts is None:
            malformed_lines += 1
            continue
        timestamp = row.get("timestamp")
        try:
            epoch = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            malformed_lines += 1
            continue
        last_usage = info.get("last_token_usage")
        delta = _token_counts(
            last_usage,
            ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens"),
        ) if isinstance(last_usage, dict) else None
        if previous_totals is None:
            if delta is None:
                delta = counts
                legacy_tail_without_baseline = True
        elif counts == previous_totals:
            previous_totals = counts
            continue
        elif all(current >= previous for current, previous in zip(counts, previous_totals)):
            delta = tuple(
                current - previous for current, previous in zip(counts, previous_totals)
            )
        elif delta is None:
            delta = tuple(
                current - previous if current >= previous else current
                for current, previous in zip(counts, previous_totals)
            )
        if latest_usage_id is not None and latest_usage_id in pending_usage:
            # A local compaction advances the counter between its record and
            # its marker; a remote one does not. Only the latter is extra.
            _epoch, _canonical, held_raw, held_total, _held_model = pending_usage[latest_usage_id]
            if held_raw == delta or (held_total is not None and held_total == counts):
                del pending_usage[latest_usage_id]
                _remember_response(emitted_ids, latest_usage_id)
        previous_totals = counts
        # Codex reports cache reads and cache writes as subsets of input_tokens.
        # Store the canonical tuple as ordinary input, cached input, cache
        # writes, and output so downstream sums preserve raw input + output.
        delta = (
            max(0, delta[0] - delta[1] - delta[2]),
            delta[1],
            delta[2],
            delta[3],
        )
        stamp = str(timestamp)
        ownership = "own"
        if fork_boundary is not None:
            if epoch < fork_boundary:
                ownership = "inherited"
            elif epoch == fork_boundary:
                ownership = "boundary"
        dedupe = _codex_event_dedupe(
            logical_session_id,
            parent_id,
            root_id,
            stamp,
            counts,
            dedupe_secret,
            ownership=ownership,
        )
        records.append(
            (
                "codex", logical_session_id, current_model, epoch,
                delta[0], delta[1], delta[2], delta[3], dedupe,
            )
        )
    if state_out is not None:
        state_out.clear()
        state = _codex_state_document(
            session_id=logical_session_id, parent_id=parent_id, root_id=root_id,
            fork_boundary=fork_boundary, totals=previous_totals, model=current_model,
            compacted_ids=compacted_ids, emitted_ids=emitted_ids,
            latest_usage_id=latest_usage_id, pending_usage=pending_usage,
        )
        if state is not None:
            state_out.update(state)
    return (
        records, rate_limit_windows, malformed_lines, eof_newline,
        legacy_tail_without_baseline,
    )


def _parse_codex_file(
    path: Path,
    expected_stat: os.stat_result,
    dedupe_secret: bytes,
    budget: ScanBudget | None = None,
) -> _ParseResult:
    """Parse event deltas with identities stable across copied rollouts."""
    snapshot = _open_snapshot(path, expected_stat, 0, budget)
    if snapshot is None:
        return _ParseResult([], 0, False)
    physical_id = f"codex:{expected_stat.st_dev}:{expected_stat.st_ino}"
    state: dict = {}
    folders: dict[str, str] = {}
    records, rate_limit_windows, malformed_lines, _eof, _legacy = _scan_codex_lines(
        snapshot.lines(_CODEX_MARKERS, _CODEX_SOFT_MARKERS),
        fallback_session_id=physical_id,
        dedupe_secret=dedupe_secret,
        state_out=state,
        folders=folders,
    )
    if not snapshot.read_ok:
        return _ParseResult([], 0, False)
    return _ParseResult(
        records,
        malformed_lines,
        True,
        rate_limit_windows,
        bool(state),
        snapshot.parsed_size,
        snapshot.stopped_early,
        snapshot.prefix_check,
        state or None,
        folders,
    )


_LATEST_CODEX_RATE_LIMITS: dict[str, tuple[dict, ...]] = {}


def _root_key(path: Path) -> str | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return None
    return f"root:{info.st_dev}:{info.st_ino}"


def codex_rate_limits(source: Path | UsageTotals) -> dict | None:
    """Return Codex limits admitted by the preceding frozen inventory.

    The ``Path`` form is retained for the current controller but performs only
    a root identity check. It never walks or opens a transcript.
    """
    if isinstance(source, UsageTotals):
        windows = source.codex_rate_limit_evidence
    else:
        key = _root_key(source)
        windows = _LATEST_CODEX_RATE_LIMITS.get(key or "", ())
    if not windows:
        return None
    return {"_inventory_windows": [dict(window) for window in windows]}


def cached_codex_rate_limits(cache_path: Path) -> dict | None:
    """Read only the freshest bounded Codex limit evidence from its cache.

    This keeps the short capacity refresh independent from the much deeper
    historical graph scan. The cache loader enforces the exact source binding,
    private-file contract, and structural bounds before any window is admitted.
    """
    if not isinstance(cache_path, Path):
        return None
    source = next(
        (
            row
            for row in negotiated_provider_sources()
            if row.source_key.provider_id == "codex"
            and row.source_key.capability_id == "transcript_usage"
            and row.observation_invocation_allowed
        ),
        None,
    )
    if source is None:
        return None
    provider_cache = provider_cache_path(cache_path, source.source_key)
    cache = _load_cache(provider_cache, source.source_key)
    files = cache.get("files")
    if not isinstance(files, dict):
        return None
    candidates: list[tuple[float, str, tuple[dict, ...]]] = []
    for key, entry in tuple(files.items())[:USAGE_CACHE_MAX_FILES]:
        if not isinstance(key, str) or not isinstance(entry, dict):
            continue
        mtime = entry.get("mtime")
        windows = entry.get("rate_limit_windows")
        if (
            isinstance(mtime, bool)
            or not isinstance(mtime, (int, float))
            or not math.isfinite(float(mtime))
            or not isinstance(windows, list)
        ):
            continue
        admitted = tuple(dict(window) for window in windows[:32] if isinstance(window, dict))
        if admitted:
            candidates.append((float(mtime), key, admitted))
    if not candidates:
        return None
    windows = max(candidates, key=lambda candidate: (candidate[0], candidate[1]))[2]
    return {"_inventory_windows": [dict(window) for window in windows]}


#: The limit FAMILY that describes the account's own Codex ceilings.
#:
#: Codex reports several families side by side. The app-server's
#: ``account/rateLimits/read`` answers with a default family under
#: ``rateLimits`` plus the whole set under ``rateLimitsByLimitId``, and every
#: family uses the same ``primary``/``secondary`` key names:
#:
#:   {"rateLimits": {"limitId": "codex", "primary": {...}, "secondary": null},
#:    "rateLimitsByLimitId": {
#:       "codex":           {"limitId": "codex", "limitName": null, ...},
#:       "codex_bengalfox": {"limitId": "codex_bengalfox",
#:                           "limitName": "GPT-5.3-Codex-Spark", ...}}}
#:
#: A rollout file carries exactly one family per record, tagged the same way
#: (``limit_id`` / ``limit_name``). Reading a Spark rollout's ``primary`` --
#: a 300-minute model sub-cap -- as the ACCOUNT's 5-hour ceiling is how a Pro
#: account that has no 5-hour window at all grew a permanent red "5-hour ·
#: 100%" row that never moved. Only this family names account windows.
CODEX_ACCOUNT_LIMIT_IDS = frozenset({"codex"})


def _codex_limit_identity(payload: dict) -> tuple[str | None, str | None]:
    """``(limit_id, limit_name)`` for one rate-limit payload, either casing."""

    def text(*names: str) -> str | None:
        for name in names:
            value = payload.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()[:128]
        return None

    return text("limit_id", "limitId"), text("limit_name", "limitName")


def _sanitize_inventory_window(window: dict) -> dict:
    cleaned: dict = {}
    label = window.get("label")
    cleaned["label"] = label.strip()[:64] if isinstance(label, str) and label.strip() else "limit"
    percent = window.get("used_percent")
    if percent is None:
        cleaned["used_percent"] = None
    elif not isinstance(percent, bool) and isinstance(percent, (int, float)) and math.isfinite(float(percent)):
        cleaned["used_percent"] = max(0.0, min(100.0, float(percent)))
    else:
        cleaned["used_percent"] = None
    minutes = window.get("window_minutes")
    if (
        not isinstance(minutes, bool)
        and isinstance(minutes, (int, float))
        and math.isfinite(float(minutes))
        and float(minutes) > 0.0
    ):
        cleaned["window_minutes"] = max(1, min(366 * 1440, int(round(float(minutes)))))
    else:
        cleaned["window_minutes"] = None
    reset_at = window.get("resets_at")
    if isinstance(reset_at, str):
        cleaned["resets_at"] = reset_at.strip()[:64] or None
    elif not isinstance(reset_at, bool) and isinstance(reset_at, (int, float)) and math.isfinite(float(reset_at)):
        cleaned["resets_at"] = reset_at
    else:
        cleaned["resets_at"] = None
    for key in ("limit_id", "limit_name"):
        value = window.get(key)
        cleaned[key] = value.strip()[:128] if isinstance(value, str) and value.strip() else None
    if isinstance(window.get("account_limit"), bool):
        cleaned["account_limit"] = window["account_limit"]
    balance = window.get("credits_balance")
    if not isinstance(balance, bool) and isinstance(balance, (int, float)) and math.isfinite(float(balance)):
        cleaned["credits_balance"] = float(balance)
    source_id = window.get("source_id")
    if isinstance(source_id, str) and source_id.strip():
        cleaned["source_id"] = source_id.strip()[:64]
    return cleaned


def codex_windows_from_limits(payload: object, *, allow_inventory: bool = True) -> list[dict]:
    """Normalize embedded Codex limits without inventing window semantics.

    Each emitted window carries the family it came from, so a downstream lane
    can tell an ACCOUNT ceiling from a model-scoped sub-cap that shares the
    ``primary``/``secondary`` key names, and a ``used_percent`` of ``None``
    meaning "this window exists and states no balance" -- which is not the
    same claim as "this window is spent" and not the same claim as "this plan
    has no such window" (a key whose value is ``null``, which emits nothing).
    """
    if not isinstance(payload, dict):
        return []
    inventory_windows = payload.get("_inventory_windows") if allow_inventory else None
    if isinstance(inventory_windows, list):
        return [
            _sanitize_inventory_window(window)
            for window in inventory_windows[:32]
            if isinstance(window, dict)
        ]
    windows: list[dict] = []
    family_id, family_name = _codex_limit_identity(payload)
    account_family = family_id is None or family_id in CODEX_ACCOUNT_LIMIT_IDS

    def product_label(value: object) -> str:
        if not isinstance(value, str):
            return "limit"
        normalized = "-".join(value.strip().lower().split())
        return {
            "primary": "primary",
            "secondary": "secondary",
            "spark": "Spark",
        }.get(normalized, "limit")

    def add(
        label: str,
        entry: object,
        *,
        limit_id: str | None = None,
        limit_name: str | None = None,
        account: bool | None = None,
    ) -> None:
        if not isinstance(entry, dict) or len(windows) >= 32:
            return
        # Three states, and the payload distinguishes all three.
        #   absent  -- the key is missing or null; `add` is never reached, so
        #              no window is emitted and no lane appears.
        #   unknown -- the window object is there and carries no percent key
        #              at all: it EXISTS and states no balance. Carried as
        #              None so nothing downstream can read silence as spent.
        #   stated  -- a finite number.
        # A percent key holding a MALFORMED value (NaN, a bool, a string) is
        # neither a reading nor a statement of presence, and is dropped, which
        # is also what lets an aliased key fall through to its sibling.
        percent = entry.get("used_percent", entry.get("usedPercent"))
        if percent is None and not ("used_percent" in entry or "usedPercent" in entry):
            percent = None
        elif isinstance(percent, bool) or not isinstance(percent, (int, float)) or not math.isfinite(float(percent)):
            return
        minutes = entry.get("window_minutes", entry.get("windowDurationMins"))
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)):
            seconds = entry.get("limit_window_seconds", entry.get("window_seconds"))
            minutes = (
                seconds / 60.0
                if not isinstance(seconds, bool) and isinstance(seconds, (int, float)) and math.isfinite(float(seconds))
                else None
            )
        if isinstance(minutes, (int, float)) and not math.isfinite(float(minutes)):
            minutes = None
        reset_at = entry.get("resets_at", entry.get("reset_at", entry.get("resetsAt")))
        windows.append(
            {
                "label": product_label(label),
                "used_percent": None if percent is None else max(0.0, min(100.0, float(percent))),
                "window_minutes": (
                    max(1, int(round(float(minutes))))
                    if isinstance(minutes, (int, float)) and float(minutes) > 0.0
                    else None
                ),
                "resets_at": (
                    reset_at if not isinstance(reset_at, bool) and isinstance(reset_at, (str, int, float)) else None
                ),
                "limit_id": family_id if limit_id is None else limit_id,
                "limit_name": family_name if limit_name is None else limit_name,
                "account_limit": account_family if account is None else account,
            }
        )

    add("primary", payload.get("primary", payload.get("primary_window")))
    add("secondary", payload.get("secondary", payload.get("secondary_window")))
    additional = payload.get("additional_rate_limits", payload.get("limits"))
    if isinstance(additional, list):
        for entry in additional:
            if not isinstance(entry, dict):
                continue
            raw_name = entry.get("name") or entry.get("limit_name")
            product = raw_name.strip()[:128] if isinstance(raw_name, str) and raw_name.strip() else None
            label = product_label(raw_name)
            # An extra allowance is a sub-cap of the account, never the
            # account's own ceiling, whichever family it arrived under.
            scoped = {"limit_name": product, "account": False}
            nested = entry.get("rate_limit")
            if isinstance(nested, dict):
                before = len(windows)
                add(label, nested.get("primary", nested.get("primary_window")), **scoped)
                add(f"{label} secondary", nested.get("secondary", nested.get("secondary_window")), **scoped)
                if len(windows) != before:
                    continue
            add(label, entry, **scoped)
    # Banked credits ride the same evidence stream as windows: the
    # rollout's rate_limits carries {"credits": {has_credits, balance}}
    # and nothing surfaced it (t3code PR #7813 showed how much operators
    # want this number). A credits record has no used_percent, so it
    # travels under its own key and the parser lifts it off the lane
    # path into snapshot.credits_remaining.
    credits = payload.get("credits")
    if isinstance(credits, dict) and (
        credits.get("has_credits") is True or credits.get("hasCredits") is True
    ):
        try:
            balance = float(str(credits.get("balance", "")).replace(",", ""))
        except (TypeError, ValueError):
            balance = None
        if balance is not None and math.isfinite(balance) and balance > 0.0:
            windows.append({"label": "credits", "credits_balance": balance})
    return windows


# The only translation from a Codex window label to a declared lane identity.
# `codex_windows_from_limits` already collapses the payload's shapes onto a
# small product-owned label set; exactly two of those labels name a ceiling
# this build declared. Everything else -- "Spark", a bare "limit", a nested
# secondary -- is DROPPED rather than force-fitted, because Codex's own window
# set is not stable: OpenAI removed the 5-hour window entirely for ~2.5 weeks
# in 2026 and `additional_rate_limits[]` carries model-specific sub-caps. When
# `primary` is absent, `windows[0]` is whatever that list held, and the legacy
# path rendered it as the ceiling that stops work.
CODEX_LANE_IDENTITIES = {
    "primary": "five-hour",
    "secondary": "weekly",
}
# What each declared lane's window actually IS, in minutes. The label map above
# is a naming convention of OpenAI's that has already changed once; the window
# length is the thing the lane means. When the payload states a length, that is
# what binds -- a `primary` carrying a 10,080-minute window is the WEEKLY
# ceiling under a renamed key, and filing it as `five-hour` produced a card
# whose row said "7d" while the authority layer had it recorded as the 5-hour
# lane. A stated length that matches no declared lane is dropped, exactly as an
# unrecognised label is; the label map is the fallback for a payload that
# states no length at all.
CODEX_LANE_WINDOW_MINUTES = {
    "five-hour": 300,
    "weekly": 10_080,
}
# A window whose boundary is still a full window away and whose usage is zero
# is not a reading of an empty allowance -- it is what Codex writes when it has
# no attested balance to report, and the boundary slides forward with the wall
# clock every time it writes another one. Two minutes of slack is far more than
# a real fixed boundary needs to fall out of this band, and far less than the
# lifetime of the placeholder, which never does.
CODEX_FRESH_WINDOW_TOLERANCE_SECONDS = 120.0
CODEX_QUOTA_SOURCE = SourceKey(
    provider_id="codex",
    adapter_id="quota",
    source_instance_id="local",
    capability_id="remote_quota_windows",
)
# One machine runs one signed-in Codex CLI at a time, so this scopes reset
# continuity to "the ChatGPT plan currently signed in for Codex". Like
# Claude's, it is deliberately NOT an account identifier and nothing derived
# from a token reaches it; an account switch is handled by advancing the
# source generation, which retires every reset boundary the old account set.
CODEX_ACCOUNT_SCOPE = "codex-chatgpt"


def _codex_window_minutes(window: dict) -> float | None:
    minutes = window.get("window_minutes")
    if (
        isinstance(minutes, bool)
        or not isinstance(minutes, (int, float))
        or not math.isfinite(float(minutes))
        or float(minutes) <= 0.0
    ):
        return None
    return float(minutes)


def _codex_lane_window_id(window: dict) -> str | None:
    """Which declared lane this payload window IS.

    Two gates, and both matter. The label gate is unchanged and still decides
    WHETHER this window may become a lane at all: only the plan's own `primary`
    and `secondary` qualify, so a `Spark` or `Fable` allowance is dropped rather
    than promoted to a ceiling that stops work. The length gate then decides
    WHICH declared lane it is, because the label is a name OpenAI has already
    moved once and the window length is what the lane means -- a `primary`
    carrying 10,080 minutes is the weekly ceiling under a renamed key. A
    declared label carrying a length that matches no declared lane is dropped
    for the same reason an undeclared label is: force-fitting it is how a
    7-day ceiling ended up filed as the 5-hour one.
    """
    # The family gate comes first: `primary` under `codex_bengalfox`
    # (GPT-5.3-Codex-Spark) is a model sub-cap, not the account's 5-hour
    # ceiling, and binding it here put a permanent "5-hour · 100%" on an
    # account whose plan has no 5-hour window at all.
    if window.get("account_limit") is False:
        return None
    limit_id = window.get("limit_id")
    if isinstance(limit_id, str) and limit_id and limit_id not in CODEX_ACCOUNT_LIMIT_IDS:
        return None
    window_id = CODEX_LANE_IDENTITIES.get(window.get("label"))
    if window_id is None:
        return None
    minutes = _codex_window_minutes(window)
    if minutes is None:
        return window_id
    for candidate, declared in CODEX_LANE_WINDOW_MINUTES.items():
        if int(round(minutes)) == declared:
            return candidate
    return None


def _codex_window_is_unattested(
    window: dict,
    *,
    reset_epoch: float | None,
    observed_at: float,
    used: float,
) -> bool:
    """True when this window states no balance, only that it just opened.

    Zero used with the whole window still ahead is not the same claim as
    "none of this allowance has been spent". It is the shape Codex writes when
    it has nothing to report, and rendering it as a confident percentage is the
    Spark class of defect: a status bar inventing a number.
    """
    if used != 0.0 or reset_epoch is None:
        return False
    minutes = _codex_window_minutes(window)
    if minutes is None:
        return False
    window_seconds = minutes * 60.0
    remaining = float(reset_epoch) - float(observed_at)
    return remaining >= window_seconds - CODEX_FRESH_WINDOW_TOLERANCE_SECONDS


def _codex_lane_evidence(descriptor, window: object, *, observed_at: float):
    """Map one normalized Codex window onto one declared lane, or nothing."""
    if not isinstance(window, dict):
        return None
    window_id = _codex_lane_window_id(window)
    if window_id is None:
        return None
    lane = next(
        (
            candidate
            for candidate in descriptor.lanes
            if candidate.key.window == window_id
            and candidate.key.model is None
            and candidate.key.effect is QuotaEffect.ALL_WORKLOADS
        ),
        None,
    )
    if lane is None:
        return None

    used = window.get("used_percent")
    known = (
        not isinstance(used, bool)
        and isinstance(used, (int, float))
        and math.isfinite(float(used))
    )

    # `parse_reset_epoch` is the one place that accepts both the ISO string and
    # the epoch/second forms this file has carried, and returns None for
    # anything that is not a credible future boundary. A window with no such
    # boundary stays honestly reset-less rather than gaining a countdown.
    reset_epoch = parse_reset_epoch(window.get("resets_at"), now=observed_at)
    percent = max(0.0, min(100.0, float(used))) if known else None
    # Three states, never two. A window the payload does not carry emits no
    # evidence at all (`codex_windows_from_limits` never builds one); a window
    # that is present and states no balance is NULL here, which the card reads
    # as "no reading"; only a stated number becomes OBSERVED.
    unattested = not known or _codex_window_is_unattested(
        window,
        reset_epoch=reset_epoch,
        observed_at=observed_at,
        used=percent,
    )
    return SupportedLaneEvidence(
        key=lane.key,
        metric_kind=EvidenceMetricKind.PERCENT_USED,
        # The window and its boundary are still real facts and still carried.
        # Only the balance is withheld, because only the balance was invented.
        percent=None if unattested else percent,
        state=ObservationState.NULL if unattested else ObservationState.OBSERVED,
        reset_state=(ResetState.FUTURE if reset_epoch is not None else ResetState.UNKNOWN),
        reset_epoch=reset_epoch,
        window_minutes=_codex_window_minutes(window),
    )


def codex_capacity_evidence_from_windows(
    descriptor,
    windows,
    *,
    observed_at: float,
):
    """Project normalized Codex windows onto the declared lanes of one source.

    The descriptor owns lane identity; this only decides which declared lane
    each product label refers to. `used_percent` stays used-first all the way
    into `SupportedLaneEvidence` -- the single inversion to remaining belongs
    to `capacity_sources`, so exactly one place can invert it wrongly.

    `auth_mode` is deliberately left unset: the codex policy declares two
    ChatGPT modes and a rollout file on disk cannot say which credential wrote
    it. Claiming one would be a guess, and it also has to match the refresh
    key's scope, which is None for the same reason.
    """
    if descriptor.source != CODEX_QUOTA_SOURCE:
        raise ValueError("codex capacity descriptor mismatch")
    matched: dict[object, SupportedLaneEvidence] = {}
    for window in windows or ():
        evidence = _codex_lane_evidence(descriptor, window, observed_at=observed_at)
        if evidence is not None:
            # First match wins, and `codex_windows_from_limits` emits the
            # plan's own primary and secondary windows before anything from
            # `additional_rate_limits[]`. That ordering is load-bearing: an
            # extra allowance that happens to be named "primary" must not be
            # able to displace the real 5-hour ceiling.
            matched.setdefault(evidence.key, evidence)
    # Declaration order, not payload order: Codex has moved windows around
    # between releases, and reading order (shortest window first) is a product
    # decision rather than whatever the file happened to list first.
    return SupportedCapacityEvidence(
        source=CODEX_QUOTA_SOURCE,
        health_kind=SourceHealthKind.HEALTHY,
        lanes=tuple(matched[lane.key] for lane in descriptor.lanes if lane.key in matched),
        account_discriminator=CODEX_ACCOUNT_SCOPE,
        has_last_known_good=False,
        auth_mode=None,
    )


def _parse_file(
    path: Path,
    expected_stat: os.stat_result,
    dedupe_secret: bytes,
    budget: ScanBudget | None = None,
) -> _ParseResult:
    session_id = f"claude:{expected_stat.st_dev}:{expected_stat.st_ino}"
    snapshot = _open_snapshot(path, expected_stat, 0, budget)
    if snapshot is None:
        return _ParseResult([], 0, False)
    return _scan_claude_lines(snapshot, session_id, dedupe_secret)


def _scan_claude_lines(
    snapshot: _VerifiedPrefix, session_id: str, dedupe_secret: bytes,
) -> _ParseResult:
    records: list[tuple] = []
    malformed_lines = 0
    model_keys: dict[str, str] = {}
    folders: dict[str, str] = {}
    # T3's mightCarryUsage: the reader skips a line without the marker
    # before it is decoded, let alone parsed.
    for line in snapshot.lines(_CLAUDE_MARKERS):
        found, damaged = (
            ([], True) if line is _OVERSIZED_LINE
            else _claude_line(line, session_id, dedupe_secret, model_keys, folders)
        )
        records.extend(found)
        if damaged:
            malformed_lines += 1
    if not snapshot.read_ok:
        return _ParseResult([], 0, False)
    return _ParseResult(
        records, malformed_lines, True, (), True, snapshot.parsed_size,
        snapshot.stopped_early, snapshot.prefix_check, folders=folders,
    )


def _parse_file_tail(
    path: Path,
    expected_stat: os.stat_result,
    resume_offset: int,
    provider_id: str,
    dedupe_secret: bytes,
    codex_session_id: str | None = None,
    codex_previous_totals: tuple[int, int, int, int] | None = None,
    codex_parent_id: str | None = None,
    codex_root_id: str | None = None,
    codex_model: str | None = None,
    budget: ScanBudget | None = None,
    prefix_check: tuple[int, str] | None = None,
    codex_state: dict | None = None,
) -> _ParseResult:
    """Parse only the bytes appended past ``resume_offset``.

    Live transcripts grow every few seconds; re-reading a 10MB session
    file in full on each poll was a measured ~15-20% of a core in
    bursts. The offset is the cached entry's own parsed size. Reads are
    growth-tolerant (_read_verified_prefix): the file may keep growing
    while we read -- we parse exactly the inventory snapshot's bytes,
    trimmed to the last newline. ``prefix_check`` proves the part already
    read is unchanged, and ``codex_state`` is the earlier scan's saved state
    (an entry that has none falls back to what its last record implies).
    """
    restored = None
    if provider_id == "codex" and codex_state is not None:
        restored = _restore_codex_state(codex_state)
        if restored is None:
            return _ParseResult([], 0, False)
    snapshot = _open_snapshot(path, expected_stat, resume_offset, budget, prefix_check)
    if snapshot is None:
        return _ParseResult([], 0, False)
    if provider_id == "codex":
        physical_id = f"codex:{expected_stat.st_dev}:{expected_stat.st_ino}"
        state: dict = {}
        folders: dict[str, str] = {}
        records, rate_limit_windows, malformed_lines, _eof, legacy_without_baseline = (
            _scan_codex_lines(
                snapshot.lines(_CODEX_MARKERS, _CODEX_SOFT_MARKERS),
                fallback_session_id=codex_session_id or physical_id,
                dedupe_secret=dedupe_secret,
                initial_totals=codex_previous_totals,
                initial_parent_id=codex_parent_id,
                initial_root_id=codex_root_id,
                initial_model=codex_model,
                initial_state=restored,
                state_out=state,
                folders=folders,
            )
        )
        if not snapshot.read_ok:
            return _ParseResult([], 0, False)
        # A legacy cumulative-only tail cannot derive its first delta without
        # the cached cumulative endpoint. Refuse this optimization and let the
        # caller perform the existing full reparse instead of overcounting.
        if legacy_without_baseline and records:
            return _ParseResult([], malformed_lines, False)
        return _ParseResult(
            records,
            malformed_lines,
            True,
            rate_limit_windows,
            bool(state),
            snapshot.parsed_size,
            snapshot.stopped_early,
            snapshot.prefix_check,
            state or None,
            folders,
        )
    session_id = f"claude:{expected_stat.st_dev}:{expected_stat.st_ino}"
    return _scan_claude_lines(snapshot, session_id, dedupe_secret)


def _incremental_resume_offset(entry: object, candidate_stat: os.stat_result) -> int | None:
    """The byte offset a grown file may resume from, or None.

    Requires: same physical file (device+inode), strictly larger size,
    and a cached parse that ended on a newline. Shrunk files, replaced
    inodes, and mid-line tails all return None -- the caller falls back
    to the existing full reparse.
    """
    if not isinstance(entry, dict):
        return None
    try:
        cached_size = int(entry["size"])
        if (
            int(entry["device"]) != candidate_stat.st_dev
            or int(entry["inode"]) != candidate_stat.st_ino
            or entry.get("eof_newline") is not True
            or cached_size < 0
            or cached_size >= candidate_stat.st_size
        ):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return cached_size


def _source_key_payload(source_key: SourceKey) -> dict[str, str]:
    return {
        "provider_id": source_key.provider_id,
        "adapter_id": source_key.adapter_id,
        "source_instance_id": source_key.source_instance_id,
        "capability_id": source_key.capability_id,
    }


def _load_cache(
    cache_path: Path,
    source_key: SourceKey | None = None,
) -> dict:
    try:
        cache_path.lstat()
        ensure_private_directory(cache_path.parent)
        # An oversized cache is refused rather than parsed: read_private_text
        # raises OSError past the cap, which lands in the handler below as an
        # ordinary cold scan. The next write replaces it with a capped one.
        data = json.loads(read_private_text(cache_path, max_bytes=USAGE_CACHE_MAX_BYTES))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        # A corrupt or old cache costs one cold scan, never a broken menu.
        return {}
    if (
        source_key is not None
        and source_key.provider_id == "codex"
        and data.get("codex_semantics_version") != CODEX_CACHE_SEMANTICS_VERSION
    ):
        # Version 1 stored one cumulative record per physical inode. Reusing
        # it would preserve copied/forked overcounts. Claude caches are not
        # affected and remain warm.
        return {}
    if data.get("pricing_semantics_version") != PRICING_TABLE_VERSION:
        # A rate-table change rewrites both what a record's model key
        # holds (cache-read overrides key differently) and what the
        # numbers mean. Recosting stored tuples under new rates would
        # silently mix semantics, so the whole cache goes cold once.
        return {}
    if source_key is not None and data.get("source_key") != _source_key_payload(source_key):
        return {}
    files = data.get("files")
    sessions = data.get("sessions")
    models = data.get("models")
    dedupes = data.get("dedupes")
    dedupe_secret = data.get("dedupe_secret")
    if (
        not isinstance(files, dict)
        or not isinstance(sessions, list)
        or not isinstance(models, list)
        or not isinstance(dedupes, list)
        or not isinstance(dedupe_secret, str)
        or len(dedupe_secret) != 64
        or not all(isinstance(value, str) for value in sessions)
        or not all(isinstance(value, str) for value in models)
        or not all(isinstance(value, str) for value in dedupes)
    ):
        return {}
    try:
        bytes.fromhex(dedupe_secret)
    except ValueError:
        return {}
    return data


def _decode_records(
    entry: dict,
    sessions: list,
    models: list,
    dedupes: list,
    *,
    expected_provider: str,
) -> list[tuple] | None:
    rows = entry.get("records", [])
    if (
        not isinstance(rows, list)
        or not all(isinstance(value, str) for value in sessions)
        or not all(isinstance(value, str) for value in models)
        or not all(isinstance(value, str) for value in dedupes)
    ):
        return None
    records = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 9:
            return None
        model_index, session_index, usage_model_index = row[:3]
        dedupe_index = row[8]
        indexes = (model_index, session_index, usage_model_index, dedupe_index)
        if any(not isinstance(index, int) or isinstance(index, bool) or index < 0 for index in indexes):
            return None
        epoch = row[3]
        token_counts = row[4:8]
        if (
            isinstance(epoch, bool)
            or not isinstance(epoch, (int, float))
            or not math.isfinite(float(epoch))
            or any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in token_counts)
        ):
            return None
        try:
            provider = models[model_index]
            if provider != expected_provider:
                return None
            records.append(
                (
                    provider,
                    sessions[session_index],
                    models[usage_model_index],
                    float(epoch),
                    token_counts[0],
                    token_counts[1],
                    token_counts[2],
                    token_counts[3],
                    dedupes[dedupe_index],
                )
            )
        except IndexError:
            return None
    return records


def _decode_cached_records(
    entry: object,
    provider_id: str,
    expected_stat: os.stat_result,
    sessions: list,
    models: list,
    dedupes: list,
    *,
    require_stat_match: bool = True,
) -> tuple[list[tuple], int, tuple[dict, ...]] | None:
    if not isinstance(entry, dict):
        return None
    try:
        if require_stat_match and (
            int(entry.get("stat_size", entry["size"])) != expected_stat.st_size
            or float(entry["mtime"]) != expected_stat.st_mtime
            or int(entry["device"]) != expected_stat.st_dev
            or int(entry["inode"]) != expected_stat.st_ino
        ):
            return None
        if entry["provider"] != provider_id:
            return None
        malformed_lines = int(entry.get("malformed_lines", 0))
        if malformed_lines < 0:
            return None
        raw_windows = entry.get("rate_limit_windows", [])
        if not isinstance(raw_windows, list):
            return None
        rate_limit_windows = tuple(dict(window) for window in raw_windows[:32] if isinstance(window, dict))
    except (KeyError, TypeError, ValueError):
        return None
    records = _decode_records(
        entry,
        sessions,
        models,
        dedupes,
        expected_provider=provider_id,
    )
    return None if records is None else (records, malformed_lines, rate_limit_windows)


def _physical_file_unchanged(path: Path, expected_stat: os.stat_result) -> bool:
    # A cache hit consumes no source bytes. Opening every transcript merely to
    # fstat it makes thousands of otherwise warm hits pay the OS open cost.
    # Revalidate the leaf without following symlinks and check read access;
    # actual reads retain the descriptor-based checks in _read_verified_prefix.
    try:
        current = path.lstat()
        readable = os.access(
            path, os.R_OK,
            effective_ids=os.access in os.supports_effective_ids,
        )
    except OSError:
        return False
    return bool(
        readable
        and stat.S_ISREG(current.st_mode)
        and current.st_dev == expected_stat.st_dev
        and current.st_ino == expected_stat.st_ino
        # Growth is not damage: a live session appends between the pass's
        # inventory and this look, and the cached part is still the part the
        # inventory saw. The next pass reads what was added. A file that
        # shrank or was replaced is not the file the cache describes.
        and current.st_size >= expected_stat.st_size
        and current.st_mtime_ns >= expected_stat.st_mtime_ns
    )


def _discover_usage_files(
    root: Path,
    provider_id: str,
    *,
    max_files: int,
    max_file_bytes: int,
    suffix: str = ".jsonl",
    checkpoint: Callable[[], None] | None = None,
) -> tuple[_CoverageState, list[_DiscoveredUsageFile], Path | None]:
    coverage = _CoverageState(provider_id=provider_id)
    try:
        root_info = root.lstat()
    except FileNotFoundError:
        return coverage, [], None
    except OSError:
        coverage.root_present = True
        return coverage, [], None

    coverage.root_present = True
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        return coverage, [], None

    # A min-heap by (mtime, path) of at most ``max_files`` entries: once
    # full, an older file is evicted for a newer one, so truncation always
    # drops the oldest transcripts, never the current ones.
    kept: list[tuple[int, str, _DiscoveredUsageFile]] = []
    seen_physical_files: set[tuple[int, int]] = set()
    walk_errors: list[OSError] = []

    def on_error(error: OSError) -> None:
        walk_errors.append(error)

    try:
        walker = os.walk(root, followlinks=False, onerror=on_error)
        saw_root = False
        for directory, directory_names, file_names in walker:
            if checkpoint is not None:
                checkpoint()
            base = Path(directory)
            if base == root:
                saw_root = True
            directory_names.sort()
            file_names.sort()
            safe_directories: list[str] = []
            for name in directory_names:
                child = base / name
                try:
                    info = child.lstat()
                except OSError as error:
                    walk_errors.append(error)
                    continue
                if stat.S_ISDIR(info.st_mode):
                    safe_directories.append(name)
            directory_names[:] = safe_directories

            for ordinal, name in enumerate(file_names):
                if checkpoint is not None and ordinal % 128 == 0:
                    checkpoint()
                if not name.endswith(suffix):
                    continue
                path = base / name
                try:
                    info = path.lstat()
                except OSError:
                    coverage.unreadable_files += 1
                    continue
                if stat.S_ISLNK(info.st_mode):
                    coverage.skipped_symlinks += 1
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                coverage.files_discovered += 1
                physical_key = (info.st_dev, info.st_ino)
                if physical_key in seen_physical_files:
                    coverage.duplicate_physical_files += 1
                    continue
                seen_physical_files.add(physical_key)
                if info.st_size > max_file_bytes:
                    coverage.oversized_files += 1
                    continue
                entry = (info.st_mtime_ns, str(path), _DiscoveredUsageFile(path=path, info=info))
                if len(kept) < max_files:
                    heapq.heappush(kept, entry)
                    continue
                coverage.truncated_files += 1
                if max_files > 0 and entry[:2] > kept[0][:2]:
                    heapq.heapreplace(kept, entry)
    except OSError:
        walk_errors.append(OSError(f"failed to walk usage root: {root}"))
    # Path order, as the walk produced it, so cache eviction stays stable.
    candidates = [entry[2] for entry in sorted(kept, key=lambda entry: entry[1])]

    try:
        current_root_info = root.lstat()
    except OSError:
        current_root_info = None
    if (
        current_root_info is None
        or not stat.S_ISDIR(current_root_info.st_mode)
        or current_root_info.st_dev != root_info.st_dev
        or current_root_info.st_ino != root_info.st_ino
    ):
        coverage.root_walked = False
        coverage.files_discovered = 0
        coverage.unreadable_files = 0
        coverage.skipped_symlinks = 0
        coverage.duplicate_physical_files = 0
        return coverage, [], None

    coverage.root_walked = saw_root
    coverage.walk_failed = bool(walk_errors)
    if not coverage.root_walked or coverage.walk_failed:
        return coverage, candidates, None
    try:
        return coverage, candidates, root.resolve()
    except OSError:
        return coverage, candidates, root


def _cached_entry_covers(entry: object, since_epoch: float) -> bool:
    """Does this cache entry hold enough history to answer this window?

    Retention lets an entry keep only part of a file. The entry still matches
    its file on (mtime, size, device, inode), so nothing else here can tell a
    truncated entry from a complete one -- only the floor it recorded can.
    """
    if not isinstance(entry, dict):
        return False
    try:
        cached_since = float(entry.get("since", 0.0))
    except (TypeError, ValueError):
        return False
    return cached_since <= since_epoch


def _cache_file_key(provider_id: str, info: os.stat_result) -> str:
    return f"{provider_id}:{info.st_dev}:{info.st_ino}"


def _intern(value: str, table: list[str], index: dict[str, int]) -> int:
    position = index.get(value)
    if position is None:
        position = len(table)
        table.append(value)
        index[value] = position
    return position


def card_window_start(now: float) -> float:
    """The epoch the 30-day token card's window starts at: local midnight, 29
    days before today's.

    "The last 30 days" is today and the 29 local days before it, the same days
    the usage graph's 30-day range draws, so the card, the graph and the
    Usage window cannot disagree about which days a month holds.
    """
    today = datetime.fromtimestamp(now).date() - timedelta(days=USAGE_CARD_DAYS - 1)
    return datetime(today.year, today.month, today.day).timestamp()


class _ScannedFile(NamedTuple):
    """One file's place in this pass: what was read of it and what to save."""

    info: os.stat_result
    provider: str
    root_key: str | None
    malformed: int
    records: list[tuple]
    windows: tuple[dict, ...]
    eof_newline: bool
    #: Offset just past the last complete line read: where the next pass resumes.
    parsed_size: int
    #: ``stat_size`` / ``prefix`` / ``resume``, saved beside the records.
    extra: dict


class _PendingParse(NamedTuple):
    """A file that needs reading this pass, with what the cache held for it."""

    candidate: _DiscoveredUsageFile
    key: str
    raw_entry: object
    tables: tuple[list, list, list]
    using_index: bool


def _codex_derived_resume(
    records: list[tuple],
) -> tuple[str | None, tuple[int, int, int, int] | None, str | None, str | None, str | None]:
    """``(session, running totals, parent, root, model)`` a cached rollout's
    records imply, for an entry written before scanner state was saved.

    The totals and lineage come from the last token EVENT: a compaction
    request's record (``codex-response:``) carries neither.
    """
    if not records:
        return (None, None, None, None, None)
    event = next((r for r in reversed(records) if _codex_event_identity(r[8]) is not None), None)
    totals = _codex_endpoint_from_dedupe(event[8]) if event is not None else None
    parent, root = (_codex_context_from_dedupe(event[8]) if event is not None else None) or (None, None)
    return (records[0][1], totals, parent, root, records[-1][2])


#: Which rules decided what counts as a damaged line when an entry was saved.
#: 2: an attachment or tool result that merely mentions usage, and a Codex
#: ``token_count`` whose ``info`` is null, are no longer counted as damaged.
#: An older entry that recorded damaged lines is read again so the count is
#: right; one that recorded none is unaffected and is kept.
_MALFORMED_SEMANTICS = 2


def _malformed_count_is_stale(entry: dict) -> bool:
    try:
        return int(entry.get("malformed_lines", 0)) > 0 and entry.get("sem") != _MALFORMED_SEMANTICS
    except (TypeError, ValueError):
        return True


def _resume_extras(entry: object) -> dict:
    """The resume fields of a saved entry, if well formed (else none of them)."""
    extras: dict = {}
    if not isinstance(entry, dict):
        return extras
    if entry.get("sem") == _MALFORMED_SEMANTICS:
        extras["sem"] = _MALFORMED_SEMANTICS
    stat_size = entry.get("stat_size")
    if type(stat_size) is int and stat_size >= 0:
        extras["stat_size"] = stat_size
    if _saved_prefix_check(entry) is not None:
        extras["prefix"] = list(_saved_prefix_check(entry))
    if isinstance(entry.get("resume"), dict):
        extras["resume"] = entry["resume"]
    return extras


def _resume_extras_of(result: _ParseResult, info: os.stat_result) -> dict:
    """What to save beside a parse so the next pass can carry on from it."""
    extras: dict = {"sem": _MALFORMED_SEMANTICS}
    if result.prefix_check is not None:
        extras["prefix"] = list(result.prefix_check)
    if result.resume_state:
        extras["resume"] = result.resume_state
    if not result.stopped_early:
        # The read reached the frozen end, so an unchanged file is a cache hit
        # even when its last line is still unfinished and ``size`` falls short.
        extras["stat_size"] = info.st_size
    return extras


def _saved_prefix_check(entry: object) -> tuple[int, str] | None:
    value = entry.get("prefix") if isinstance(entry, dict) else None
    if (
        isinstance(value, list)
        and len(value) == 2
        and type(value[0]) is int
        and type(value[1]) is str
        and 0 < value[0] <= USAGE_PREFIX_CHECK_BYTES
    ):
        return (value[0], value[1])
    return None


def _scan_inventory_usage(
    inventory: LocalUsageInventory,
    expected_roots: dict[str, Path],
    cache_path: Path | None = None,
    *,
    since_epoch: float = 0.0,
    cache_max_files: int = USAGE_CACHE_MAX_FILES,
    cache_source_key: SourceKey,
    now: float | None = None,
    budget: ScanBudget | None = None,
    resolved_capture: ResolvedUsageCapture | None = None,
) -> UsageTotals:
    """Scan one frozen provider-local inventory into private aggregate state.

    ``since_epoch`` is the window the caller wants its totals for. The scan
    itself always reads (or recalls from its file index) at least the card's
    30 days, so the cache it writes can vouch for the card whatever the
    caller's window was: a 7-day graph narrows what is returned, never what
    the cache covers. ``now`` is the clock for the card's window.

    ``budget`` bounds one pass: when it runs out the scan stops on a line
    boundary, saves how far each file got and reports the files it left as
    ``pending_files`` in the source's coverage (partial, "still reading"). The
    next pass carries on from there; with no budget the scan runs to the end.
    """
    inventory_roots = {source.provider_id: source.root for source in inventory.sources}
    if inventory_roots != expected_roots:
        raise ValueError("usage inventory roots do not match scan roots")

    with _cache_scan_lock(cache_path):
        return _scan_inventory_usage_locked(
            inventory, cache_path, since_epoch=since_epoch, cache_max_files=cache_max_files,
            cache_source_key=cache_source_key, now=now, budget=budget, resolved_capture=resolved_capture,
        )


#: One scan at a time per cache file within this process. Passes are short
#: and frequent now, so two of them (the history service's and a graph
#: request's) would otherwise each save progress over the other's.
_CACHE_SCAN_LOCKS: dict[str, threading.Lock] = {}
_CACHE_SCAN_LOCKS_GUARD = threading.Lock()


def _cache_scan_lock(cache_path: Path | None):
    if cache_path is None:
        return contextlib.nullcontext()
    with _CACHE_SCAN_LOCKS_GUARD:
        return _CACHE_SCAN_LOCKS.setdefault(str(cache_path), threading.Lock())


def _scan_inventory_usage_locked(
    inventory: LocalUsageInventory,
    cache_path: Path | None,
    *,
    since_epoch: float,
    cache_max_files: int,
    cache_source_key: SourceKey,
    now: float | None,
    budget: ScanBudget | None,
    resolved_capture: ResolvedUsageCapture | None = None,
) -> UsageTotals:
    card_start = card_window_start(time.time() if now is None else now)
    read_since = since_epoch if since_epoch <= 0.0 else min(since_epoch, card_start)
    cache = _load_cache(cache_path, cache_source_key) if cache_path is not None else {}
    file_index = None
    if cache_path is not None:
        file_index = UsageFileIndex.open(
            cache_path.with_suffix(".files.sqlite3"),
            source_key=_source_key_payload(cache_source_key),
            cache_version=(
                CACHE_VERSION + CODEX_CACHE_SEMANTICS_VERSION
                if cache_source_key.provider_id == "codex"
                else CACHE_VERSION
            ),
            seed_secret=cache.get("dedupe_secret", secrets.token_hex(32)),
        )
        if file_index is not None and cache.get("dedupe_secret") != file_index.dedupe_secret:
            cache = {}
    try:
        return _scan_inventory_usage_with_index(
            inventory, cache_path, cache=cache, file_index=file_index,
            since_epoch=read_since, output_since=since_epoch, card_start=card_start,
            cache_max_files=cache_max_files, cache_source_key=cache_source_key,
            budget=budget, resolved_capture=resolved_capture,
        )
    finally:
        if file_index is not None:
            file_index.close()


def _usage_index_document(entry: dict, records: list[tuple]) -> dict:
    """Encode parsed usage only, with string tables local to this file."""
    sessions: list[str] = []
    models: list[str] = []
    dedupes: list[str] = []
    session_index: dict[str, int] = {}
    model_index: dict[str, int] = {}
    dedupe_index: dict[str, int] = {}
    encoded = [
        [
            _intern(r[0], models, model_index),
            _intern(r[1], sessions, session_index),
            _intern(r[2], models, model_index),
            *r[3:8],
            _intern(r[8], dedupes, dedupe_index),
        ]
        for r in records
    ]
    return {
        "entry": {**entry, "records": encoded},
        "sessions": sessions, "models": models, "dedupes": dedupes,
    }


def _scan_inventory_usage_with_index(
    inventory: LocalUsageInventory,
    cache_path: Path | None,
    *,
    cache: dict,
    file_index: UsageFileIndex | None,
    since_epoch: float,
    output_since: float,
    card_start: float,
    cache_max_files: int,
    cache_source_key: SourceKey,
    budget: ScanBudget | None = None,
    resolved_capture: ResolvedUsageCapture | None = None,
) -> UsageTotals:
    # ``since_epoch`` is how far back this scan reads; ``output_since`` is the
    # window its caller gets totals for, never earlier than that.
    cached_files = cache.get("files", {}) if cache else {}
    cached_sessions = cache.get("sessions", []) if cache else []
    cached_models = cache.get("models", []) if cache else []
    cached_dedupes = cache.get("dedupes", []) if cache else []
    dedupe_secret = (
        bytes.fromhex(file_index.dedupe_secret) if file_index is not None
        else bytes.fromhex(cache["dedupe_secret"]) if cache else secrets.token_bytes(32)
    )
    index_hits: set[str] = set()
    file_floors: dict[str, float] = {}

    # A cache entry may hold only part of a file's history. It therefore
    # records the floor it was truncated to, and is refused below unless that
    # floor still covers the window being asked for -- otherwise a partial
    # entry would read as a complete one and silently undercount usage.
    retention_epoch = max(0.0, since_epoch - USAGE_CACHE_RETENTION_HEADROOM_SECONDS) if since_epoch > 0.0 else 0.0

    sessions_table: list[str] = []
    sessions_index: dict[str, int] = {}
    models_table: list[str] = []
    models_index: dict[str, int] = {}
    dedupes_table: list[str] = []
    dedupes_index: dict[str, int] = {}
    scanned_files: dict[str, _ScannedFile] = {}
    coverage_states: dict[str, _CoverageState] = {}

    all_records: list[tuple] = []
    observed_root_keys: set[str] = set()
    rate_candidates: list[tuple[int, tuple[dict, ...]]] = []
    pass_unfinished = False

    for source in inventory.sources:
        coverage = _CoverageState.from_coverage(source.coverage)
        coverage_states[source.provider_id] = coverage
        parser = _parse_codex_file if source.provider_id == "codex" else _parse_file
        if source.root_key is not None and source.walk_complete:
            observed_root_keys.add(source.root_key)
        # Records are gathered per file and joined in the inventory's order at
        # the end, so which copy of a duplicated message a window counts first
        # does not depend on which files this pass happened to get to.
        gathered: dict[str, list[tuple]] = {}
        work: list[_PendingParse] = []
        for candidate in source.candidates:
            key = _cache_file_key(source.provider_id, candidate.info)
            raw_cached_entry = cached_files.get(key)
            entry_sessions, entry_models, entry_dedupes = cached_sessions, cached_models, cached_dedupes
            indexed = file_index.get(key) if file_index is not None else None
            using_index = False
            if (
                isinstance(indexed, dict)
                and _cached_entry_covers(indexed.get("entry"), since_epoch)
                and all(isinstance(indexed.get(name), list) for name in ("sessions", "models", "dedupes"))
            ):
                raw_cached_entry = indexed["entry"]
                entry_sessions, entry_models, entry_dedupes = (
                    indexed["sessions"], indexed["models"], indexed["dedupes"],
                )
                using_index = True
            cached_entry = (
                _decode_cached_records(
                    raw_cached_entry,
                    coverage.provider_id,
                    candidate.info,
                    entry_sessions,
                    entry_models,
                    entry_dedupes,
                )
                if _cached_entry_covers(raw_cached_entry, since_epoch)
                and not _malformed_count_is_stale(raw_cached_entry)
                else None
            )
            if cached_entry is not None:
                cached_records, cached_malformed_lines, cached_rate_windows = cached_entry
                if not _physical_file_unchanged(candidate.path, candidate.info):
                    coverage.unreadable_files += 1
                    continue
                coverage.cache_hits += 1
                file_floors[key] = float(raw_cached_entry.get("since", 0.0))
                if using_index:
                    index_hits.add(key)
                coverage.malformed_lines += cached_malformed_lines
                gathered[key] = cached_records
                if source.provider_id == "codex" and cached_rate_windows:
                    rate_candidates.append((candidate.info.st_mtime_ns, cached_rate_windows))
                scanned_files[key] = _ScannedFile(
                    candidate.info,
                    source.provider_id,
                    source.root_key,
                    cached_malformed_lines,
                    cached_records,
                    cached_rate_windows,
                    raw_cached_entry.get("eof_newline") is True if isinstance(raw_cached_entry, dict) else False,
                    int(raw_cached_entry.get("size", candidate.info.st_size))
                    if isinstance(raw_cached_entry, dict)
                    else candidate.info.st_size,
                    _resume_extras(raw_cached_entry),
                )
                continue

            if candidate.info.st_mtime < retention_epoch:
                # Last written before the floor, so nothing in it can reach
                # the window: remember it as empty from that floor on
                # without reading it. The headroom absorbs clock skew
                # between the file's mtime and its records' timestamps.
                # eof_newline is unknown, so growth means a full reparse,
                # and a wider window reads it.
                file_floors[key] = retention_epoch
                scanned_files[key] = _ScannedFile(
                    candidate.info, source.provider_id, source.root_key,
                    0, [], (), False, candidate.info.st_size, {},
                )
                continue
            work.append(
                _PendingParse(
                    candidate, key, raw_cached_entry,
                    (entry_sessions, entry_models, entry_dedupes), using_index,
                )
            )

        if budget is not None:
            budget.restart()
        # Two lanes, newest first in each, taken in turn. "Grown" files are ones
        # the cache already holds part of: the sessions being written right
        # now, and files an earlier pass stopped inside. "Unread" files are
        # the rest of the history. Newest first fills in the days a person is
        # looking at first, and taking turns keeps a live session that grows
        # between every pass from using all of every pass: each lane always
        # gets its first file, however short the pass.
        # Incremental tail: the file GREW in place (same device and inode,
        # cached parse ended on a newline), or an earlier pass stopped inside
        # it. Read only the bytes past the saved offset instead of re-parsing
        # a transcript on every poll. Both providers append event records.
        # Codex copied-history events carry stable HMAC IDs, so the global
        # pass removes them. Any anomaly (a shrunk file, a changed prefix)
        # falls through to the full reparse.
        grown: list[tuple[_PendingParse, int | None]] = []
        unread: list[tuple[_PendingParse, int | None]] = []
        for item in sorted(work, key=lambda item: item.candidate.info.st_mtime_ns, reverse=True):
            offset = (
                _incremental_resume_offset(item.raw_entry, item.candidate.info)
                if _cached_entry_covers(item.raw_entry, since_epoch)
                and not _malformed_count_is_stale(item.raw_entry)
                else None
            )
            (grown if offset is not None else unread).append((item, offset))
        turns: list[tuple[str, _PendingParse, int | None]] = []
        for pair in itertools.zip_longest(grown, unread):
            for lane, entry in zip(("grown", "unread"), pair, strict=True):
                if entry is not None:
                    turns.append((lane, *entry))
        lane_started = {"grown": False, "unread": False}
        for lane, item, resume_offset in turns:
            candidate, key, raw_cached_entry = item.candidate, item.key, item.raw_entry
            entry_sessions, entry_models, entry_dedupes = item.tables
            base = (
                _decode_cached_records(
                    raw_cached_entry,
                    coverage.provider_id,
                    candidate.info,
                    entry_sessions,
                    entry_models,
                    entry_dedupes,
                    require_stat_match=False,
                )
                if resume_offset is not None
                else None
            )
            # The pass's time is spent on a file only while it lasts; each
            # lane's first file always gets its turn, so a pass cannot make no
            # progress. A file left for the next pass keeps what it had.
            if budget is not None and lane_started[lane] and (pass_unfinished or budget.expired()):
                pass_unfinished = True
                coverage.pending_files += 1
                if base is not None:
                    base_records, base_malformed, base_windows = base
                    coverage.malformed_lines += base_malformed
                    gathered[key] = base_records
                    if item.using_index:
                        index_hits.add(key)
                    file_floors[key] = float(raw_cached_entry.get("since", 0.0))
                    scanned_files[key] = _ScannedFile(
                        candidate.info, source.provider_id, source.root_key,
                        base_malformed, base_records, base_windows,
                        True, resume_offset,
                        {k: v for k, v in _resume_extras(raw_cached_entry).items() if k != "stat_size"},
                    )
                continue
            lane_started[lane] = True

            if base is not None:
                base_records, base_malformed, base_windows = base
                tail = _parse_file_tail(
                    candidate.path,
                    candidate.info,
                    resume_offset,
                    source.provider_id,
                    dedupe_secret,
                    *(
                        _codex_derived_resume(base_records)
                        if source.provider_id == "codex"
                        else (None, None, None, None, None)
                    ),
                    budget,
                    _saved_prefix_check(raw_cached_entry),
                    raw_cached_entry.get("resume") if source.provider_id == "codex" else None,
                )
                if tail.read_ok:
                    file_floors[key] = float(raw_cached_entry.get("since", 0.0))
                    coverage.files_read += 1
                    if tail.stopped_early:
                        pass_unfinished = True
                        coverage.pending_files += 1
                    merged_malformed = base_malformed + tail.malformed_lines
                    coverage.malformed_lines += merged_malformed
                    merged_records = [*base_records, *tail.records]
                    if source.provider_id == "codex":
                        merged_windows = tail.rate_limit_windows or base_windows
                    else:
                        merged_windows = ()
                    gathered[key] = merged_records
                    if source.provider_id == "codex" and merged_windows:
                        rate_candidates.append((candidate.info.st_mtime_ns, merged_windows))
                    scanned_files[key] = _ScannedFile(
                        candidate.info,
                        source.provider_id,
                        source.root_key,
                        merged_malformed,
                        merged_records,
                        merged_windows,
                        tail.eof_newline,
                        tail.parsed_size if tail.parsed_size >= 0 else candidate.info.st_size,
                        _resume_extras_of(tail, candidate.info),
                    )
                    continue

            result = (
                parser(candidate.path, candidate.info, dedupe_secret)
                if budget is None
                else parser(candidate.path, candidate.info, dedupe_secret, budget)
            )
            if not result.read_ok:
                coverage.unreadable_files += 1
                continue
            coverage.files_read += 1
            if result.stopped_early:
                pass_unfinished = True
                coverage.pending_files += 1
            coverage.malformed_lines += result.malformed_lines
            gathered[key] = result.records
            if source.provider_id == "codex" and result.rate_limit_windows:
                rate_candidates.append((candidate.info.st_mtime_ns, result.rate_limit_windows))
            scanned_files[key] = _ScannedFile(
                candidate.info,
                source.provider_id,
                source.root_key,
                result.malformed_lines,
                result.records,
                result.rate_limit_windows,
                result.eof_newline,
                result.parsed_size if result.parsed_size >= 0 else candidate.info.st_size,
                _resume_extras_of(result, candidate.info),
            )
        for candidate in source.candidates:
            all_records.extend(gathered.get(_cache_file_key(source.provider_id, candidate.info), ()))

    if file_index is not None:
        if all(source.walk_complete for source in inventory.sources):
            file_index.prune({
                _cache_file_key(source.provider_id, candidate.info)
                for source in inventory.sources for candidate in source.candidates
            })
        for key, scanned in scanned_files.items():
            if key in index_hits:
                continue
            info = scanned.info
            file_index.put(key, _usage_index_document({
                "since": file_floors.get(key, 0.0),
                "size": scanned.parsed_size, "mtime": info.st_mtime,
                "device": info.st_dev, "inode": info.st_ino,
                "provider": scanned.provider, "root_key": scanned.root_key,
                "malformed_lines": scanned.malformed, "eof_newline": scanned.eof_newline,
                "rate_limit_windows": [dict(window) for window in scanned.windows],
                **scanned.extra,
            }, scanned.records))

    retained_cached_files: dict[
        str,
        tuple[float, int, int, int, str, str | None, int, list[tuple], tuple[dict, ...], bool, dict],
    ] = {}
    for key, entry in cached_files.items():
        if key in scanned_files or not isinstance(entry, dict):
            continue
        try:
            cached_mtime = float(entry["mtime"])
            cached_size = int(entry["size"])
            cached_device = int(entry["device"])
            cached_inode = int(entry["inode"])
            cached_provider = str(entry["provider"])
            cached_root_key = entry.get("root_key")
            if cached_root_key is not None and not isinstance(cached_root_key, str):
                continue
            if cached_root_key in observed_root_keys:
                continue
            if not _cached_entry_covers(entry, since_epoch):
                # Written for a narrower window than the one being asked for
                # now. Drop it so the file is rescanned rather than reporting
                # a truncated history as complete.
                continue
            cached_malformed_lines = int(entry.get("malformed_lines", 0))
            raw_windows = entry.get("rate_limit_windows", [])
            if not isinstance(raw_windows, list):
                continue
            cached_rate_windows = tuple(dict(window) for window in raw_windows[:32] if isinstance(window, dict))
            if cached_provider not in {"claude", "codex"}:
                continue
            if cached_malformed_lines < 0:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        cached_records = _decode_records(
            entry,
            cached_sessions,
            cached_models,
            cached_dedupes,
            expected_provider=cached_provider,
        )
        if cached_records is None:
            continue
        retained_cached_files[key] = (
            cached_mtime,
            cached_size,
            cached_device,
            cached_inode,
            cached_provider,
            cached_root_key,
            cached_malformed_lines,
            cached_records,
            cached_rate_windows,
            entry.get("eof_newline") is True,
            _resume_extras(entry),
        )

    cache_candidates = [
        (
            key,
            scanned.info.st_mtime,
            scanned.parsed_size,
            scanned.info.st_dev,
            scanned.info.st_ino,
            scanned.provider,
            scanned.root_key,
            scanned.malformed,
            scanned.records,
            scanned.windows,
            scanned.eof_newline,
            scanned.extra,
        )
        for key, scanned in scanned_files.items()
    ]
    cache_candidates.extend(
        (
            key, mtime, size, device, inode, provider, root_key, malformed_lines,
            records, rate_windows, eof_newline, extra,
        )
        for key, (
            mtime,
            size,
            device,
            inode,
            provider,
            root_key,
            malformed_lines,
            records,
            rate_windows,
            eof_newline,
            extra,
        ) in retained_cached_files.items()
    )
    cache_candidates.sort(key=lambda item: (-item[1], item[0]))
    selected_cache_candidates = cache_candidates[: max(0, cache_max_files)]

    # What the 30-day token card reads. It is worked out from the whole
    # canonical stream this scan saw, never from the per-file entries kept
    # below: those are bounded and may leave a busy month's older files out,
    # while this is a handful of numbers per day and always whole.
    resolved = _resolved_lineage(all_records)
    card_window = _first_sightings(resolved, card_start)
    daily = None
    if cache_path is not None:
        if all(source.walk_complete for source in inventory.sources) and not pass_unfinished and not any(
            state.pending_files for state in coverage_states.values()
        ):
            daily = _card_days_document(cache_source_key.provider_id, card_window, card_start)
        else:
            # A transcript folder that could not be walked completely (gone
            # for a moment, a folder that would not open), or a pass that ran
            # out of time part way through the month, says nothing about what
            # is in the rest, so it must not zero or shrink the month: the
            # last good days stay, as the file index keeps its rows on such a
            # walk. A first-ever pass has none, and the card says nothing
            # until a pass has read the whole window.
            kept = cache.get("daily") if cache else None
            daily = kept if isinstance(kept, dict) else None
    daily_bytes = 0 if daily is None else len(_compact_json(daily))
    if daily_bytes > USAGE_CARD_MAX_BYTES:
        daily, daily_bytes = None, 0

    # Newest first, so both bounds below drop the least useful history. The
    # card's days come off the budget first: the file as a whole stays inside
    # USAGE_CACHE_MAX_BYTES whatever the month held.
    cache_budget = USAGE_CACHE_MAX_BYTES - daily_bytes
    new_files: dict[str, dict] = {}
    for (
        key,
        mtime,
        size,
        device,
        inode,
        provider,
        root_key,
        malformed_lines,
        records,
        rate_windows,
        eof_newline,
        extra,
    ) in selected_cache_candidates:
        if retention_epoch > 0.0:
            records = [record for record in records if record[3] >= retention_epoch]
            # An entry with NO surviving records is still worth keeping: it
            # records that this file has nothing at or after the floor, which
            # costs ~300 bytes and saves re-reading the file.
            #
            # Dropping it instead looks like a saving and is the opposite. On
            # this corpus ~2,000 of 2,633 files are older than the window, so
            # dropping them meant re-reading 2,000 transcripts on every scan
            # cycle -- measured live as a CPU pin at 104%, permanently. The
            # cache exists to avoid exactly that read.
        cost = _CACHE_BYTES_PER_ENTRY + _CACHE_BYTES_PER_RECORD * len(records)
        if extra:
            cost += len(_compact_json(extra))
        if provider == "codex":
            # Codex lineage keys carry HMAC-safe session ancestry plus the
            # cumulative endpoint needed by incremental tails. Account for
            # those extra bytes so the nominal 8 MiB cache remains readable.
            cost += sum(max(0, len(record[8]) - 40) for record in records)
        if cost > cache_budget and new_files:
            # Skip this one, but keep going. Stopping here defeated the whole
            # point of the paragraph above: candidates are newest first, so the
            # expensive record-heavy entries come first and the cheap
            # record-less ones -- the ones the comment says are worth ~300
            # bytes to save a whole file read -- come last. On a 365-day window
            # over 5,600 transcripts the budget was spent on ~560 entries and
            # the remaining ~5,000 files were re-read on every scan cycle,
            # which is exactly the CPU pin that paragraph was written about.
            # The first entry is still always admitted: an empty cache would
            # mean a cold scan on every single refresh.
            #
            # A left-out entry costs the next scan a re-read of that file when
            # the file index cannot serve it. It costs the card nothing: the
            # card's days above already hold its records.
            continue
        cache_budget -= cost
        new_files[key] = {
            "since": retention_epoch,
            "size": size,
            "mtime": mtime,
            "device": device,
            "inode": inode,
            "provider": provider,
            "root_key": root_key,
            "eof_newline": bool(eof_newline),
            "malformed_lines": malformed_lines,
            "rate_limit_windows": [dict(window) for window in rate_windows],
            **extra,
            "records": [
                [
                    _intern(r[0], models_table, models_index),
                    _intern(r[1], sessions_table, sessions_index),
                    _intern(r[2], models_table, models_index),
                    r[3],
                    r[4],
                    r[5],
                    r[6],
                    r[7],
                    _intern(r[8], dedupes_table, dedupes_index),
                ]
                for r in records
            ],
        }

    if cache_path is not None:
        payload = {
            "version": CACHE_VERSION,
            "source_key": _source_key_payload(cache_source_key),
            "pricing_semantics_version": PRICING_TABLE_VERSION,
            "files": new_files,
            "sessions": sessions_table,
            "models": models_table,
            "dedupes": dedupes_table,
            "dedupe_secret": dedupe_secret.hex(),
        }
        if daily is not None:
            payload["daily"] = daily
        if cache_source_key.provider_id == "codex":
            payload["codex_semantics_version"] = CODEX_CACHE_SEMANTICS_VERSION
        if payload != cache:
            try:
                atomic_private_write(cache_path, _compact_json(payload))
            except OSError:
                pass

    # The caller's own window, from the same resolved stream. When it is the
    # card's window the sums are the ones already made.
    totals = _totals_from_window(
        card_window if output_since == card_start else _first_sightings(resolved, output_since)
    )
    totals.source_coverage = {provider_id: coverage.finalize() for provider_id, coverage in coverage_states.items()}
    if resolved_capture is not None:
        source = inventory.sources[0]
        resolved_capture(cache_source_key, source.root, resolved, totals.source_coverage[source.provider_id])
    if rate_candidates:
        newest = max(rate_candidates, key=lambda item: item[0])
        totals.codex_rate_limit_evidence = newest[1]
        totals.codex_rate_limit_observed_at = newest[0] / 1_000_000_000.0
    codex_source = next(
        (source for source in inventory.sources if source.provider_id == "codex"),
        None,
    )
    # Rebind, never clear-then-repopulate: the UI thread reads this global
    # between scans, and the gap after clear() showed it an empty table.
    latest: dict[str, tuple[dict, ...]] = {}
    if codex_source is not None and codex_source.root_key is not None:
        latest[codex_source.root_key] = totals.codex_rate_limit_evidence
    global _LATEST_CODEX_RATE_LIMITS
    _LATEST_CODEX_RATE_LIMITS = latest
    return totals


def _canonical_window_records(
    records: list[tuple],
    since_epoch: float,
) -> list[tuple]:
    """The one record stream a window's totals are summed from.

    Three steps, in this order: (a) resolve Codex fork and copy lineage over
    ALL the records given, so an ancestor outside the window still names the
    copy of its event; (b) drop records before ``since_epoch``; (c) keep only
    the first record for each dedupe key. The window comes before the dedupe
    so an old copy cannot suppress a current record.

    The scan and the 30-day card both sum this stream, so a card and the graph
    cannot disagree about what one window holds.
    """
    return _first_sightings(_resolved_lineage(records), since_epoch)


def _resolved_lineage(records: list[tuple]) -> list[tuple]:
    """Step (a): every Codex copy renamed to the event it copies.

    Independent of any window, so a scan that totals two windows (the
    caller's and the card's) resolves it once.
    """
    # Forked rollouts contain an exact copy of their ancestor's token events.
    # Resolve those copies only through the admitted lineage graph. This keeps
    # sibling branches independent even when they happen to reach the same
    # cumulative endpoint at the same timestamp.
    codex_parents: dict[str, str] = {}
    codex_roots: dict[str, str] = {}
    codex_own_events: dict[tuple[str, str], str] = {}
    for record in records:
        if record[0] != "codex":
            continue
        identity = _codex_event_identity(record[8])
        if identity is None:
            continue
        kind, session_id, parent_id, root_id, event_id = identity
        if parent_id is not None:
            codex_parents.setdefault(session_id, parent_id)
        if root_id is not None:
            codex_roots.setdefault(session_id, root_id)
        if kind == "own":
            codex_own_events.setdefault((session_id, event_id), record[8])

    normalized_records: list[tuple] = []
    for record in records:
        if record[0] != "codex":
            normalized_records.append(record)
            continue
        identity = _codex_event_identity(record[8])
        if identity is None or identity[0] == "own":
            normalized_records.append(record)
            continue
        _kind, session_id, parent_id, root_id, event_id = identity
        owner = parent_id
        visited: set[str] = set()
        canonical = None
        while owner is not None and owner not in visited:
            visited.add(owner)
            canonical = codex_own_events.get((owner, event_id))
            if canonical is not None:
                break
            owner = codex_parents.get(owner)
        if canonical is None and root_id is not None:
            canonical = codex_own_events.get((root_id, event_id))
        if canonical is None and identity[0] == "boundary":
            # Equality is ambiguous at timestamp resolution. Reconcile it
            # only when the admitted ancestor has the exact event; otherwise
            # retain branch ownership so sibling work cannot collapse.
            normalized_records.append(record)
            continue
        if canonical is None:
            unresolved_owner = parent_id or root_id or session_id
            canonical = f"codex-unresolved:{unresolved_owner}:{event_id}"
        normalized_records.append((*record[:8], canonical))
    return normalized_records


def _first_sightings(resolved: list[tuple], since_epoch: float) -> list[tuple]:
    """Steps (b) and (c): the window, then the first record of each key."""
    window: list[tuple] = []
    seen: set[str] = set()
    for record in resolved:
        if record[3] < since_epoch:
            continue
        dedupe = record[8]
        if dedupe in seen:
            continue
        seen.add(dedupe)
        window.append(record)
    return window


#: (input rate, output rate, cache-read multiplier, cache-write multiplier)
#: for one model: everything pricing a record needs from the tables and the
#: person's overrides.
_RateCard = tuple[float, float, float, float]


def _rate_card(model: str) -> _RateCard | None:
    """The rate card a Claude model is priced at, or None when no table
    prices it. Reads the tables and overrides once, so a pass over many
    records can ask once per model instead of once per record."""
    pricing = _pricing_for_model(model)
    if pricing is None:
        return None
    return pricing[0], pricing[1], cache_read_rate_for_model(model), cache_write_rate_for_model(model)


def _card_amounts(
    card: _RateCard, inp: int, cached_in: int, cache_create: int, out: int
) -> tuple[float, float]:
    input_rate, output_rate, cache_read_rate, cache_write_rate = card
    cost = (
        inp * input_rate
        + cached_in * input_rate * cache_read_rate
        + cache_create * input_rate * cache_write_rate
        + out * output_rate
    ) / 1_000_000.0
    savings = (cached_in * input_rate * (1.0 - cache_read_rate)) / 1_000_000.0
    return cost, savings


def _model_amounts(
    model: str, inp: int, cached_in: int, cache_create: int, out: int
) -> tuple[float, float] | None:
    """Estimated cost and cache savings (USD) of these Claude tokens on ``model``,
    or None when no table prices it. One record's, or one model's whole day: the
    sums are linear, so the scan and the 30-day card price the same way."""
    card = _rate_card(model)
    if card is None:
        return None
    return _card_amounts(card, inp, cached_in, cache_create, out)


def _totals_from_records(records: list[tuple], since_epoch: float) -> UsageTotals:
    """Sum one window's canonical records: tokens, sessions and estimated cost.

    The scan and the cache readers both come through here, so a token figure
    and its dollar estimate cannot be computed two different ways. Coverage
    and rate-limit evidence are the caller's to fill in.
    """
    return _totals_from_window(_canonical_window_records(records, since_epoch))


def _totals_from_window(window: list[tuple]) -> UsageTotals:
    """``_totals_from_records`` for a stream that is already canonical."""
    totals = UsageTotals()
    priced_records = 0
    total_pricing_records = 0
    priced_token_count = 0
    total_pricing_token_count = 0
    # A month holds a handful of models and a hundred thousand records: the
    # tables and overrides are read once per model, not once per record.
    cards: dict[str, _RateCard | None] = {}
    for record in window:
        provider, session, model, epoch, inp, cached_in, cache_create, out, dedupe = record
        totals.records.append(record)
        totals.sessions.add(session)
        if provider == "codex":
            totals.codex_sessions.add(session)
            totals.codex_tokens += inp + cached_in + cache_create + out
            continue
        totals.input_tokens += inp
        totals.cached_input_tokens += cached_in
        totals.cache_creation_tokens += cache_create
        totals.output_tokens += out
        total_pricing_records += 1
        record_tokens = inp + cached_in + cache_create + out
        total_pricing_token_count += record_tokens
        if model in cards:
            card = cards[model]
        else:
            card = cards[model] = _rate_card(model)
        if card is None:
            continue
        amounts = _card_amounts(card, inp, cached_in, cache_create, out)
        priced_records += 1
        priced_token_count += record_tokens
        totals.estimated_cost_usd += amounts[0]
        totals.estimated_cache_savings_usd += amounts[1]
    totals.pricing_coverage = PricingCoverageMetrics(
        priced_records=priced_records,
        total_records=total_pricing_records,
        priced_token_count=priced_token_count,
        total_token_count=total_pricing_token_count,
    )
    return totals


def _provider_inventory(
    provider_id: str,
    root: Path,
    *,
    max_files: int = USAGE_INVENTORY_MAX_FILES,
    max_file_bytes: int = USAGE_FILE_SANITY_BYTES,
    suffix: str = ".jsonl",
    checkpoint: Callable[[], None] | None = None,
) -> LocalUsageInventory:
    coverage, candidates, scanned_root = _discover_usage_files(
        root,
        provider_id,
        max_files=max_files,
        max_file_bytes=max_file_bytes,
        suffix=suffix,
        checkpoint=checkpoint,
    )
    return LocalUsageInventory(
        (
            _InventorySource(
                provider_id=provider_id,
                root=root,
                root_key=_root_key(root),
                walk_complete=scanned_root is not None,
                coverage=coverage.finalize(),
                candidates=tuple(candidates),
            ),
        )
    )


def _validated_transcript_source(source: NegotiatedProviderSource) -> SourceKey:
    if not (
        type(source) is NegotiatedProviderSource
        and source in negotiated_provider_sources()
        and source.observation_invocation_allowed
        and source.source_key.capability_id == "transcript_usage"
        and source.source_key.provider_id in {"claude", "codex"}
    ):
        raise ValueError("source is not an enabled transcript usage capability")
    return source.source_key


def _provider_result(
    source_key: SourceKey,
    totals: UsageTotals,
) -> ProviderUsageResult:
    records = tuple(record for record in totals.records if record[0] == source_key.provider_id)
    sessions = {record[1] for record in records}
    input_tokens = sum(record[4] for record in records)
    cached_input_tokens = sum(record[5] for record in records)
    cache_creation_tokens = sum(record[6] for record in records)
    output_tokens = sum(record[7] for record in records)
    metrics = totals.pricing_coverage
    priced_records = metrics.priced_records
    unpriced_records = max(0, metrics.total_records - metrics.priced_records)
    if priced_records == 0:
        pricing = PricingCoverage.UNAVAILABLE
        cost = None
        savings = None
        pricing_as_of = None
        if source_key.provider_id == "codex":
            unpriced_records = len(records)
    else:
        pricing = PricingCoverage.PARTIAL if unpriced_records > 0 else PricingCoverage.COMPLETE
        cost = totals.estimated_cost_usd
        savings = totals.estimated_cache_savings_usd
        pricing_as_of = metrics.table_as_of
    return ProviderUsageResult(
        source_key=source_key,
        coverage=totals.source_coverage[source_key.provider_id],
        observed_session_count=len(sessions),
        input_tokens=input_tokens,
        cached_input_tokens=cached_input_tokens,
        cache_creation_tokens=cache_creation_tokens,
        output_tokens=output_tokens,
        pricing_coverage=pricing,
        priced_record_count=priced_records,
        unpriced_record_count=unpriced_records,
        covered_cost_estimate_usd=cost,
        covered_cache_savings_estimate_usd=savings,
        pricing_as_of=pricing_as_of,
    )


def _scan_provider_usage_with_totals(
    source: NegotiatedProviderSource,
    root: Path,
    cache_path: Path | None,
    *,
    since_epoch: float,
    cache_max_files: int = USAGE_CACHE_MAX_FILES,
    inventory: LocalUsageInventory | None = None,
    now: float | None = None,
    budget: ScanBudget | None = None,
    resolved_capture: ResolvedUsageCapture | None = None,
) -> tuple[ProviderUsageResult, UsageTotals]:
    source_key = _validated_transcript_source(source)
    local_inventory = inventory or _provider_inventory(source_key.provider_id, root)
    totals = _scan_inventory_usage(
        local_inventory,
        {source_key.provider_id: root},
        cache_path,
        since_epoch=since_epoch,
        cache_max_files=cache_max_files,
        cache_source_key=source_key,
        now=now,
        budget=budget, resolved_capture=resolved_capture,
    )
    return _provider_result(source_key, totals), totals


def _secondary_provider_cache_path(
    cache_path: Path | None,
    source_key: SourceKey,
) -> Path | None:
    if cache_path is None:
        return None
    suffix = ".".join(
        (
            source_key.provider_id,
            source_key.adapter_id,
            source_key.source_instance_id,
            source_key.capability_id,
        )
    )
    return cache_path.with_name(f"{cache_path.name}.{suffix}")


def provider_cache_path(
    cache_path: Path | None,
    source_key: SourceKey,
) -> Path | None:
    """The file ``scan_usage`` keeps one provider's scan cache in.

    Claude keeps the bare ``cache_path`` (renaming it would send every warm
    Claude cache back to a cold scan); every other provider gets a name with
    its source key appended. The scan and every reader of that cache ask
    here, so the writer and a reader can never look at different files.
    """
    if source_key.provider_id == "claude":
        return cache_path
    return _secondary_provider_cache_path(cache_path, source_key)


def _compact_json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"))


def _card_days_document(
    provider_id: str,
    window: list[tuple],
    card_start: float,
) -> dict | None:
    """The 30-day card's totals, per local day and model, from a canonical stream.

    ``window`` is the scan's canonical records at or after ``card_start``, each
    message or turn once. Per day and per model key it keeps the record count
    and the four token counts the card sums (input, cached input, cache
    creation, output): enough for the tokens, the model count and the
    estimated cost, at a few dozen bytes a day however many records the month
    held. ``since`` is where its coverage starts. None when the stream cannot
    be held honestly (too many distinct models, or a timestamp no calendar day
    holds): the cache then carries no ``daily`` and the card shows nothing.
    """
    days: dict[str, dict[str, list[int]]] = {}
    models: set[str] = set()
    for record in window:
        if record[0] != provider_id:
            continue
        try:
            day = datetime.fromtimestamp(record[3]).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return None
        model = record[2]
        row = days.setdefault(day, {}).get(model)
        if row is None:
            if model not in models and len(models) >= USAGE_CARD_MAX_MODELS:
                return None
            models.add(model)
            row = days[day][model] = [0, 0, 0, 0, 0]
        row[0] += getattr(record, "record_count", 1)
        row[1] += record[4]
        row[2] += record[5]
        row[3] += record[6]
        row[4] += record[7]
    return {
        "v": _CARD_DAYS_SCHEMA,
        "provider": provider_id,
        "since": card_start,
        "days": days,
    }


@dataclass(frozen=True, slots=True)
class CardDays:
    """A cache's ``daily`` section, read back and checked."""

    #: The epoch its first day starts at; nothing before it is vouched for.
    since: float
    #: ISO day -> model key -> (records, input, cached input, cache creation, output).
    days: dict[str, dict[str, tuple[int, int, int, int, int]]]


@dataclass(frozen=True, slots=True)
class CardTotals:
    """What the 30-day card shows, summed from a ``CardDays``."""

    input_tokens: int
    cached_input_tokens: int
    cache_creation_tokens: int
    output_tokens: int
    models: frozenset[str]
    priced_records: int
    total_records: int
    estimated_cost_usd: float
    estimated_cache_savings_usd: float


def cache_card_days(cache: dict, provider_id: str) -> CardDays | None:
    """The card's per-day totals from a loaded scan cache, or None.

    None when the cache has none (an overflow left it out, or a scan has not
    written it yet) or when anything in it is not what this version writes: a
    ``daily`` that cannot be trusted is never summed. The next scan writes a
    fresh one.
    """
    document = cache.get("daily") if isinstance(cache, dict) else None
    if (
        not isinstance(document, dict)
        or document.get("v") != _CARD_DAYS_SCHEMA
        or document.get("provider") != provider_id
    ):
        return None
    since = document.get("since")
    raw_days = document.get("days")
    if (
        isinstance(since, bool)
        or not isinstance(since, (int, float))
        or not math.isfinite(float(since))
        or not isinstance(raw_days, dict)
        or len(raw_days) > 4 * USAGE_CARD_DAYS
    ):
        return None
    days: dict[str, dict[str, tuple[int, int, int, int, int]]] = {}
    models: set[str] = set()
    for day, rows in raw_days.items():
        try:
            valid_day = isinstance(day, str) and date.fromisoformat(day).isoformat() == day
        except ValueError:
            valid_day = False
        if not valid_day or not isinstance(rows, dict):
            return None
        parsed: dict[str, tuple[int, int, int, int, int]] = {}
        for model, counts in rows.items():
            if (
                not isinstance(model, str)
                or not isinstance(counts, list)
                or len(counts) != 5
                or any(
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or not 0 <= value <= _CARD_COUNT_LIMIT
                    for value in counts
                )
            ):
                return None
            models.add(model)
            parsed[model] = (counts[0], counts[1], counts[2], counts[3], counts[4])
        if len(models) > USAGE_CARD_MAX_MODELS:
            return None
        days[day] = parsed
    return CardDays(since=float(since), days=days)


def card_totals(card: CardDays, start_epoch: float, provider_id: str) -> CardTotals:
    """Sum the days of ``card`` that start at or after the day ``start_epoch`` is in.

    Claude's estimated cost is the sum of each model's day, priced the way the
    scan prices one record (``_model_amounts``). Codex records carry no price,
    so Codex counts none as priced, as in the scan.
    """
    first_day = datetime.fromtimestamp(start_epoch).date().isoformat()
    inp = cached = creation = out = 0
    models: set[str] = set()
    priced = total = 0
    cost = savings = 0.0
    for day, rows in card.days.items():
        if day < first_day:
            continue
        for model, (records, i, c, w, o) in rows.items():
            if records == 0:
                continue
            models.add(base_model_key(model))
            inp += i
            cached += c
            creation += w
            out += o
            if provider_id == "codex":
                continue
            total += records
            amounts = _model_amounts(model, i, c, w, o)
            if amounts is None:
                continue
            priced += records
            cost += amounts[0]
            savings += amounts[1]
    return CardTotals(
        input_tokens=inp,
        cached_input_tokens=cached,
        cache_creation_tokens=creation,
        output_tokens=out,
        models=frozenset(models),
        priced_records=priced,
        total_records=total,
        estimated_cost_usd=cost,
        estimated_cache_savings_usd=savings,
    )


def _merge_usage_totals(parts: tuple[UsageTotals, ...]) -> UsageTotals:
    merged = UsageTotals()
    for part in parts:
        merged.sessions.update(part.sessions)
        merged.codex_sessions.update(part.codex_sessions)
        merged.codex_tokens += part.codex_tokens
        merged.records.extend(part.records)
        merged.input_tokens += part.input_tokens
        merged.cached_input_tokens += part.cached_input_tokens
        merged.cache_creation_tokens += part.cache_creation_tokens
        merged.output_tokens += part.output_tokens
        merged.estimated_cost_usd += part.estimated_cost_usd
        merged.estimated_cache_savings_usd += part.estimated_cache_savings_usd
        for provider_id, coverage in part.source_coverage.items():
            earlier = merged.source_coverage.get(provider_id)
            if earlier is not None:
                statuses = {earlier.status, coverage.status} - {UsageSourceStatus.MISSING}
                if UsageSourceStatus.PARTIAL in statuses or statuses == {UsageSourceStatus.OK, UsageSourceStatus.FAILED}:
                    status = UsageSourceStatus.PARTIAL
                elif UsageSourceStatus.FAILED in statuses:
                    status = UsageSourceStatus.FAILED
                elif UsageSourceStatus.OK in statuses:
                    status = UsageSourceStatus.OK
                else:
                    status = UsageSourceStatus.MISSING
                root_present = earlier.root_present or coverage.root_present
                counts = {
                    field: getattr(earlier, field) + getattr(coverage, field)
                    for field in (
                        "files_discovered", "files_read", "cache_hits", "malformed_lines",
                        "unreadable_files", "skipped_symlinks", "duplicate_physical_files",
                        "oversized_files", "truncated_files", "pending_files",
                    )
                }
                coverage = replace(
                    coverage, status=status, root_present=root_present,
                    root_walked=root_present
                    and (not earlier.root_present or earlier.root_walked)
                    and (not coverage.root_present or coverage.root_walked),
                    **counts,
                )
            merged.source_coverage[provider_id] = coverage
        if part.codex_rate_limit_evidence:
            merged.codex_rate_limit_evidence = part.codex_rate_limit_evidence
    priced_records = sum(part.pricing_coverage.priced_records for part in parts)
    total_records = sum(part.pricing_coverage.total_records for part in parts)
    priced_tokens = sum(part.pricing_coverage.priced_token_count for part in parts)
    total_tokens = sum(part.pricing_coverage.total_token_count for part in parts)
    merged.pricing_coverage = PricingCoverageMetrics(
        priced_records,
        total_records,
        priced_tokens,
        total_tokens,
    )
    return merged


def scan_usage(
    root: Path,
    cache_path: Path | None = None,
    *,
    since_epoch: float = 0.0,
    codex_root: Path | None = None,
    cache_max_files: int = USAGE_CACHE_MAX_FILES,
    inventory: LocalUsageInventory | None = None,
    provider_ids: tuple[str, ...] | None = None,
    now: float | None = None,
    budget: ScanBudget | None = None,
    resolved_capture: ResolvedUsageCapture | None = None,
) -> UsageTotals:
    """Compatibility aggregation over independent provider-local scans.

    ``since_epoch`` is the window the returned totals cover; the cache each
    scan writes always reaches back the card's 30 days from ``now`` (the wall
    clock unless a caller passes one) whatever that window is. ``budget``
    bounds this call to one pass (see ``_scan_inventory_usage``); the
    providers take turns at what is left of it.
    """
    roots = {"claude": root}
    if codex_root is not None:
        roots["codex"] = codex_root
    transcript_sources = {
        row.source_key.provider_id: row
        for row in negotiated_provider_sources()
        if row.source_key.capability_id == "transcript_usage" and row.observation_invocation_allowed
    }
    selected = set(roots) if provider_ids is None else set(provider_ids)
    admitted_roots = {
        provider_id: provider_root
        for provider_id, provider_root in roots.items()
        if provider_id in selected and provider_id in transcript_sources
    }
    if not admitted_roots:
        return UsageTotals()
    if inventory is None:
        frozen = LocalUsageInventory(
            tuple(
                _provider_inventory(provider_id, provider_root).sources[0]
                for provider_id, provider_root in admitted_roots.items()
            )
        )
    else:
        frozen = LocalUsageInventory(
            tuple(
                source
                for source in inventory.sources
                if source.provider_id in admitted_roots
            )
        )
    by_provider = {item.provider_id: item for item in frozen.sources}
    parts: list[UsageTotals] = []
    turns_left = len(admitted_roots)
    for provider_id, provider_root in admitted_roots.items():
        source = transcript_sources.get(provider_id)
        source_inventory = by_provider.get(provider_id)
        turn = budget.share(turns_left) if budget is not None else None
        turns_left -= 1
        if source is None or source_inventory is None:
            continue
        provider_cache = provider_cache_path(cache_path, source.source_key)
        _result, totals = _scan_provider_usage_with_totals(
            source,
            provider_root,
            provider_cache,
            since_epoch=since_epoch,
            cache_max_files=cache_max_files,
            inventory=LocalUsageInventory((source_inventory,)),
            now=now,
            budget=turn, resolved_capture=resolved_capture,
        )
        parts.append(totals)
    return _merge_usage_totals(tuple(parts))


def _compact_tokens(count: int) -> str:
    if count >= 1_000_000_000:
        return f"{count / 1_000_000_000:.1f}B"
    if count >= 1_000_000:
        return f"{count / 1_000_000:.0f}M"
    if count >= 1_000:
        return f"{count / 1_000:.0f}K"
    return str(count)


def compact_token_count(count: int) -> str:
    return _compact_tokens(max(0, int(count)))


def usage_summary_line(
    totals: UsageTotals,
    mode: str = "tokens",
    *,
    period_label: str = "Today",
) -> str | None:
    """Tokens-first (cost approximated in parens, the CodexBar
    presentation) or cost-first -- None when there is nothing to say.

    The provider is deliberately NOT named here. Every view that shows this
    line already owns a provider title and prepends it, so naming the provider
    a second time produced "Claude · Claude, last 365 days: ..." -- one fact
    emitted by two owners who did not know about each other. The period is the
    only prefix this line is entitled to.
    """
    count = len(totals.sessions) - len(totals.codex_sessions)
    if count <= 0:
        return None
    plural = "session" if count == 1 else "sessions"
    parts = [f"{count} {plural}"]
    # The same four counts the heatmap and the Codex totals add up.
    claude_tokens = (
        totals.input_tokens
        + totals.cached_input_tokens
        + totals.cache_creation_tokens
        + totals.output_tokens
    )
    if mode == "sessions":
        pass
    elif mode == "cost":
        if totals.estimated_cost_usd >= 0.005:
            parts.append(f"estimated ${totals.estimated_cost_usd:.2f}")
        if totals.estimated_cache_savings_usd >= 0.005:
            parts.append(f"saved ${totals.estimated_cache_savings_usd:.2f} with caching (estimated)")
        pricing_fraction = totals.pricing_coverage.fraction
        if pricing_fraction is not None:
            parts.append(f"pricing coverage {pricing_fraction:.0%}")
        if (
            totals.pricing_coverage.priced_records > 0
            and totals.pricing_coverage.priced_records < totals.pricing_coverage.total_records
        ):
            parts.append("Estimate, known models only")
    else:
        if claude_tokens:
            approx = f" (~${totals.estimated_cost_usd:,.0f}) estimated" if totals.estimated_cost_usd >= 0.5 else ""
            parts.append(f"{_compact_tokens(claude_tokens)} tokens{approx}")
        if totals.estimated_cache_savings_usd >= 0.5:
            parts.append(f"saved ~${totals.estimated_cache_savings_usd:,.0f} with caching (estimated)")
        # A dollar figure without its coverage is a silent floor: the
        # Overview line showed "$23k estimated" while 55% of the tokens
        # were unpriced models (audit, 2026-08-26). Cost mode already
        # disclosed; the tokens-mode line now does too when partial.
        pricing_fraction = totals.pricing_coverage.fraction
        if totals.estimated_cost_usd >= 0.5 and pricing_fraction is not None and pricing_fraction < 0.995:
            parts.append(f"{pricing_fraction:.0%} of tokens priced")
    return str(period_label) + ": " + " · ".join(parts)


def usage_period_label(days: int) -> str:
    if days == 7:
        return "Last 7 days"
    if days == 30:
        return "Last 30 days"
    if days == 90:
        return "Last 90 days"
    if days == 365:
        return "Last 365 days"
    raise ValueError("usage period must be 7, 30, 90, or 365 days")


def nice_usage_scale(maximum: float) -> float:
    """Return the next quiet 1, 2, 5 scale step above one metric maximum."""
    value = max(0.0, float(maximum))
    if value <= 0.0:
        return 1.0
    magnitude = 10.0 ** math.floor(math.log10(value))
    normalized = value / magnitude
    for step in (1.0, 2.0, 5.0, 10.0):
        if normalized < step:
            return step * magnitude
    return 10.0 * magnitude


def daily_buckets(
    records,
    days: int = 7,
    *,
    now: datetime | None = None,
    unpriced: dict[str, int] | None = None,
    cost_coverage: dict | None = None,
    provider_ids: tuple[str, ...] | None = None,
    pricing_evidence: dict[tuple[str, str], bool] | None = None,
):
    """Per local-calendar-day totals for the last N days:
    {day_iso: {"claude_cost": float, "codex_tokens": int, "sessions": int}}.
    Day keys come from each record's own timestamp converted to LOCAL
    time (the CodexBar rule: a 23:30 UTC session lands in YOUR day).

    Each record is priced by the model it ran (``rates_for_record``). With
    ``unpriced`` given, it is filled with the tokens, per model name, of the
    records in the window that no table could price, so a caller can say
    what the dollar figures leave out."""
    current = now or datetime.now()
    day_keys = [(current - timedelta(days=offset)).date().isoformat() for offset in range(days - 1, -1, -1)]
    buckets = {
        key: {
            "claude_cost": 0.0,
            "codex_tokens": 0,
            "sessions": set(),
            "providers": {},
        }
        for key in day_keys
    }
    seen: set[str] = set()
    unpriced_sessions: set[tuple[str, str]] = set()
    if cost_coverage is not None:
        cost_coverage.clear()
        cost_coverage.update(observed_records=0, priced_records=0, unpriced_records=0,
                             unpriced_sessions=0,
                             token_categories={"input": 0, "cached_input": 0, "cache_creation": 0, "output": 0})
    # One pricing read per (provider, model), not per record.
    priced_as: dict[tuple[str, str], tuple[RecordRates, float, float] | None] = {}
    for record in records:
        provider, session, model, epoch, inp, cached_in, cache_create, out, dedupe = record
        if provider_ids is not None and provider not in provider_ids:
            continue
        if dedupe in seen:
            continue
        seen.add(dedupe)
        day = datetime.fromtimestamp(epoch).date().isoformat()
        bucket = buckets.get(day)
        if bucket is None:
            continue
        bucket["sessions"].add(session)
        provider_bucket = bucket["providers"].setdefault(
            provider,
            {"tokens": 0, "cost": 0.0, "sessions": set()},
        )
        record_tokens = inp + cached_in + cache_create + out
        provider_bucket["tokens"] += record_tokens
        provider_bucket["sessions"].add(session)
        if provider == "codex":
            bucket["codex_tokens"] += record_tokens
        price_key = (provider, model)
        if price_key in priced_as:
            priced = priced_as[price_key]
        else:
            found = rates_for_record(provider, model)
            priced = priced_as[price_key] = (
                None
                if found is None
                else (
                    found,
                    cache_read_rate_for_model(model),
                    cache_write_rate_for_model(model, found.cache_write_rate),
                )
            )
        if priced is None:
            if pricing_evidence is not None and record_tokens > 0:
                pricing_evidence.setdefault((provider, day), False)
            if cost_coverage is not None and record_tokens > 0:
                cost_coverage["observed_records"] += getattr(record, "positive_count", 1)
                cost_coverage["unpriced_records"] += getattr(record, "positive_count", 1)
                unpriced_sessions.add((provider, session))
                categories = cost_coverage["token_categories"]
                for category, amount in zip(("input", "cached_input", "cache_creation", "output"),
                                            (inp, cached_in, cache_create, out)):
                    categories[category] += amount
            if unpriced is not None and record_tokens > 0:
                name = base_model_key(str(model or provider))
                unpriced[name] = unpriced.get(name, 0) + record_tokens
            continue
        if cost_coverage is not None and record_tokens > 0:
            cost_coverage["observed_records"] += getattr(record, "positive_count", 1)
            cost_coverage["priced_records"] += getattr(record, "positive_count", 1)
        if pricing_evidence is not None and record_tokens > 0:
            pricing_evidence[(provider, day)] = True
        # Codex cost was skipped by code choice while the records carried
        # model + token splits the whole time (owner decision 2026-08-26:
        # price it). OpenAI and Google bill cache writes at the plain input
        # rate, Anthropic at a premium; the person's own override still wins.
        rates, cache_read_rate, cache_write_rate = priced
        long_request = getattr(record, "long_context", None)
        if long_request is None:
            long_request = is_long_context_request(provider, model, inp + cached_in + cache_create)
        input_uplift, output_uplift = long_context_multipliers(model) if long_request else (1.0, 1.0)
        cost = (
            (
                inp * rates.input_rate
                + cached_in * rates.input_rate * cache_read_rate
                + cache_create * rates.input_rate * cache_write_rate
            )
            * input_uplift
            + out * rates.output_rate * output_uplift
        ) / 1_000_000.0
        provider_bucket["cost"] += cost
        if provider == "claude":
            bucket["claude_cost"] += cost
    if cost_coverage is not None:
        cost_coverage["unpriced_sessions"] = len(unpriced_sessions)
    for bucket in buckets.values():
        bucket["sessions"] = len(bucket["sessions"])
        for provider_bucket in bucket["providers"].values():
            provider_bucket["sessions"] = len(provider_bucket["sessions"])
    return buckets


def usage_graph_model(
    records,
    *,
    days: int,
    metric: str,
    provider_ids: tuple[str, ...],
    now: datetime | None = None,
    extra_sessions: dict[str, dict[str, int]] | None = None,
    ledger_first_day: dict[str, str] | None = None,
    unpriced: dict[str, int] | None = None,
    cost_coverage: dict | None = None,
) -> dict:
    """Build one shared-axis, range-consistent graph projection.

    Only providers with an admitted local usage record are returned. The
    selected metric is common to every series, so unlike the old dual-axis
    chart, line height always means the same thing.

    ``ledger_first_day`` maps a provider whose sessions come only from its
    hook ledger to the ISO day that ledger now begins. The ledger is trimmed
    to its newest events, so an empty day before that one is unknown, not
    zero: in the ``sessions`` metric it becomes a gap day (``-1.0``), which
    the client draws as a break in the line.
    """
    if metric not in {"tokens", "cost", "sessions"}:
        raise ValueError("usage metric is tokens, cost, or sessions")
    if (
        type(provider_ids) is not tuple
        or not provider_ids
        or len(provider_ids) != len(set(provider_ids))
        or not all(type(value) is str and value for value in provider_ids)
    ):
        raise ValueError("usage providers must be a nonempty unique tuple")
    pricing_evidence: dict[tuple[str, str], bool] | None = {} if metric == "cost" else None
    buckets = daily_buckets(records, days=days, now=now, unpriced=unpriced,
                            cost_coverage=cost_coverage, provider_ids=provider_ids,
                            pricing_evidence=pricing_evidence)
    if metric == "sessions" and extra_sessions:
        # Ledger-derived sessions for providers with no local
        # transcripts (grok, devin, any hook-emitting provider) --
        # "why does the graph only have Claude and Codex?" answered
        # for the one metric every provider can honestly report.
        for provider_id, day_counts in extra_sessions.items():
            for day, count in day_counts.items():
                bucket = buckets.get(day)
                if bucket is None:
                    continue
                entry = bucket["providers"].setdefault(provider_id, {})
                entry["sessions"] = max(int(entry.get("sessions", 0) or 0), int(count))
    label_stride = max(1, days // 6)
    labels = tuple(day[5:].replace("-", "/") if index % label_stride == 0 else "" for index, day in enumerate(buckets))
    series = []
    for provider_id in provider_ids:
        values = tuple(bucket["providers"].get(provider_id, {}).get(metric, 0) for bucket in buckets.values())
        if pricing_evidence is not None:
            values = tuple(-1.0 if pricing_evidence.get((provider_id, day)) is False else value
                           for day, value in zip(buckets, values, strict=True))
        first_day = (ledger_first_day or {}).get(provider_id) if metric == "sessions" else None
        if first_day is not None:
            values = tuple(
                -1.0 if day < first_day and not value else value
                for day, value in zip(buckets, values, strict=True)
            )
        cost_usage = pricing_evidence is not None and any((provider_id, day) in pricing_evidence for day in buckets)
        if any(float(value) > 0.0 for value in values) or cost_usage:
            provider_series = {"provider_id": provider_id, "values": values}
            if pricing_evidence is not None:
                provider_series["has_priced_usage"] = any(
                    pricing_evidence.get((provider_id, day)) is True for day in buckets
                )
            series.append(provider_series)
    maximum = max(0.0, max(
        (float(value) for provider_series in series for value in provider_series["values"]),
        default=0.0,
    ))
    return {
        "days": days,
        "period_label": usage_period_label(days),
        "metric": metric,
        "labels": labels,
        "series": tuple(series),
        "scale_max": nice_usage_scale(maximum),
        "heatmap": build_usage_heatmap(
            records,
            provider_ids=provider_ids,
            days=days,
            now=now,
        ),
    }


def hourly_session_counts(records, *, now: datetime | None = None) -> list[int]:
    """Today's distinct sessions per hour (local), for the sparkline."""
    current = now or datetime.now()
    today = current.date()
    hours: list[set] = [set() for _ in range(24)]
    for provider, session, _model, epoch, *_rest in records:
        stamp = datetime.fromtimestamp(epoch)
        if stamp.date() != today:
            continue
        hours[stamp.hour].add(session)
    return [len(bucket) for bucket in hours]
