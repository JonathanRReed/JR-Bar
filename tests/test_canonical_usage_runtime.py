from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from jrbar import usage_stats
from jrbar.capacity_types import SourceKey
from jrbar.provider_contracts import CapabilityIdentifier
from jrbar.provider_facts import (
    EventToken,
    ProviderWatermark,
    WatermarkBasis,
)
from jrbar.providers import (
    NegotiatedProviderSource,
    negotiated_provider_sources,
)
from jrbar.usage_stats import (
    CACHE_VERSION,
    PricingCoverage,
    UsageSourceStatus,
    scan_usage,
    usage_summary_line,
)


def scan_provider_usage(source, root, cache_path, *, since_epoch):
    """Local oracle over the live scanner (the thin public wrapper was
    deleted 2026-08-26: tests were its only callers)."""
    result, _totals = usage_stats._scan_provider_usage_with_totals(
        source, root, cache_path, since_epoch=since_epoch
    )
    return result


def sources_with_capability(sources, capability_id):
    """Local filter (the src helper was deleted 2026-08-26)."""
    return tuple(
        row
        for row in sources
        if row.declared_capability_id == capability_id
        and row.observation_invocation_allowed
    )



def _source(provider: str, capability: str) -> NegotiatedProviderSource:
    matches = tuple(
        row
        for row in sources_with_capability(
            negotiated_provider_sources(),
            CapabilityIdentifier(capability),
        )
        if row.source_key.provider_id == provider
    )
    assert len(matches) == 1
    return matches[0]


def _write_rows(path: Path, *rows: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    return path


def _claude_row(
    message_id: str,
    *,
    model: str,
    input_tokens: int,
    cached_input_tokens: int = 0,
) -> dict[str, object]:
    return {
        "type": "assistant",
        "timestamp": "2026-08-12T12:00:00Z",
        "message": {
            "id": message_id,
            "model": model,
            "usage": {
                "input_tokens": input_tokens,
                "cache_read_input_tokens": cached_input_tokens,
                "cache_creation_input_tokens": 0,
                "output_tokens": 0,
            },
        },
    }


def _codex_row(*, input_tokens: int = 11) -> dict[str, object]:
    return {
        "type": "event_msg",
        "timestamp": "2026-08-12T12:00:00Z",
        "payload": {
            "type": "token_count",
            "info": {
                "total_token_usage": {
                    "input_tokens": input_tokens,
                    "cached_input_tokens": 0,
                    "cache_write_input_tokens": 0,
                    "output_tokens": 0,
                }
            },
        },
    }


def test_provider_usage_result_is_immutable_source_scoped_and_privacy_safe__and_2_more(tmp_path: Path,) -> None:
    # --- scenario: provider_usage_result_is_immutable_source_scoped_and_privacy_safe
    root = tmp_path / "private-client-root"
    cache = tmp_path / "state" / "usage.json"
    raw_message_id = "message-private-account"
    raw_model = "private-experimental-model"
    transcript = _write_rows(
        root / "private-session-title.jsonl",
        _claude_row(
            raw_message_id,
            model=raw_model,
            input_tokens=23,
        ),
    )

    result = scan_provider_usage(
        _source("claude", "transcript_usage"),
        root,
        cache,
        since_epoch=0.0,
    )

    assert result.source_key == _source("claude", "transcript_usage").source_key
    assert result.coverage.status is UsageSourceStatus.OK
    assert result.observed_session_count == 1
    assert result.input_tokens == 23
    assert result.pricing_coverage is PricingCoverage.UNAVAILABLE
    assert result.priced_record_count == 0
    assert result.unpriced_record_count == 1
    assert result.covered_cost_estimate_usd is None
    assert result.covered_cache_savings_estimate_usd is None
    assert result.pricing_as_of is None
    rendered = repr(result) + cache.read_text()
    for private_value in (str(root), str(transcript), raw_message_id):
        assert private_value not in rendered
    # The private cache keeps the exact model so it can be repriced; the
    # result that travels further does not carry it.
    assert raw_model not in repr(result)

    # --- scenario: provider_pricing_reports_covered_only_partial_and_complete_estimates
    source = _source("claude", "transcript_usage")
    mixed_root = tmp_path / "mixed"
    _write_rows(
        mixed_root / "usage.jsonl",
        _claude_row("known", model="claude-sonnet-5", input_tokens=1_000_000),
        _claude_row("unknown", model="future-model", input_tokens=2_000_000),
    )

    mixed = scan_provider_usage(source, mixed_root, None, since_epoch=0.0)

    assert mixed.pricing_coverage is PricingCoverage.PARTIAL
    assert mixed.priced_record_count == 1
    assert mixed.unpriced_record_count == 1
    assert mixed.covered_cost_estimate_usd == pytest.approx(2.0)
    assert mixed.covered_cache_savings_estimate_usd == pytest.approx(0.0)

    totals = scan_usage(mixed_root)
    copy = usage_summary_line(totals, "cost")
    assert copy is not None
    assert "Estimate, known models only" in copy

    known_root = tmp_path / "known"
    _write_rows(
        known_root / "usage.jsonl",
        _claude_row(
            "known-only",
            model="claude-sonnet-5",
            input_tokens=1_000_000,
            cached_input_tokens=1_000_000,
        ),
    )
    known = scan_provider_usage(source, known_root, None, since_epoch=0.0)

    assert known.pricing_coverage is PricingCoverage.COMPLETE
    assert known.covered_cost_estimate_usd == pytest.approx(2.2)
    assert known.covered_cache_savings_estimate_usd == pytest.approx(1.8)

    # --- scenario: provider_local_failure_cache_and_health_never_cross_source_keys
    claude_root = tmp_path / "claude"
    codex_root = tmp_path / "codex"
    claude_root.mkdir()
    _write_rows(codex_root / "rollout.jsonl", _codex_row(input_tokens=31))
    shared_cache = tmp_path / "state" / "shared-cache.json"
    real_scandir = os.scandir

    def refuse_claude(path):
        if Path(path) == claude_root:
            raise PermissionError("private failure detail")
        return real_scandir(path)

    with patch("jrbar.usage_stats.os.scandir", side_effect=refuse_claude):
        claude = scan_provider_usage(
            _source("claude", "transcript_usage"),
            claude_root,
            shared_cache,
            since_epoch=0.0,
        )
    codex = scan_provider_usage(
        _source("codex", "transcript_usage"),
        codex_root,
        shared_cache,
        since_epoch=0.0,
    )

    assert claude.coverage.status is UsageSourceStatus.FAILED
    assert codex.coverage.status is UsageSourceStatus.OK
    assert codex.input_tokens == 31
    assert codex.coverage.cache_hits == 0
    persisted = json.loads(shared_cache.read_text())
    assert persisted["source_key"] == {
        "provider_id": "codex",
        "adapter_id": "transcripts",
        "source_instance_id": "local",
        "capability_id": "transcript_usage",
    }



def test_old_or_other_source_cache_forces_one_cold_scan_and_warm_scan_writes_nothing__and_1_more(tmp_path: Path,) -> None:
    # --- scenario: old_or_other_source_cache_forces_one_cold_scan_and_warm_scan_writes_nothing
    root = tmp_path / "claude"
    cache = tmp_path / "state" / "usage.json"
    _write_rows(
        root / "usage.jsonl",
        _claude_row("message", model="claude-sonnet-5", input_tokens=17),
    )
    cache.parent.mkdir()
    cache.write_text(json.dumps({"version": CACHE_VERSION - 1, "files": {}}))
    source = _source("claude", "transcript_usage")

    cold = scan_provider_usage(source, root, cache, since_epoch=0.0)
    assert cold.coverage.files_read == 1
    assert cold.coverage.cache_hits == 0

    with patch("jrbar.usage_stats.atomic_private_write") as write:
        warm = scan_provider_usage(source, root, cache, since_epoch=0.0)

    assert warm.input_tokens == cold.input_tokens
    assert warm.coverage.files_read == 0
    assert warm.coverage.cache_hits == 1
    write.assert_not_called()

    # --- scenario: compatibility_aggregator_combines_independent_provider_results
    claude_root = tmp_path / "claude"
    codex_root = tmp_path / "codex"
    _write_rows(
        claude_root / "usage.jsonl",
        _claude_row("claude", model="claude-sonnet-5", input_tokens=13),
    )
    _write_rows(codex_root / "rollout.jsonl", _codex_row(input_tokens=19))

    totals = scan_usage(claude_root, codex_root=codex_root)

    assert totals.input_tokens == 13
    assert totals.codex_tokens == 19
    assert totals.source_coverage["claude"].status is UsageSourceStatus.OK
    assert totals.source_coverage["codex"].status is UsageSourceStatus.OK



def _watermark(source_key: SourceKey, sequence: int) -> ProviderWatermark:
    return ProviderWatermark(
        source_key=source_key,
        basis=WatermarkBasis.PROVIDER_SEQUENCE,
        occurred_at_epoch=1_000.0 + sequence,
        event_token=EventToken(f"event:{sequence}"),
        sequence=sequence,
        tie_break_rank=1,
    )
