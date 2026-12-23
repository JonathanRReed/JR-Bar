"""Token history says where it comes from.

``usage_history`` answered a page of zeros for every provider that keeps no
token history on this Mac, the same as a quiet week. OpenCode's local
database was read for the graph but never for its history. Cache writes
were priced at Anthropic's 1.25x for any agent but Codex, even when it ran
a GPT model. The capability flags claimed browser sign-in for Claude and
Grok and local tokens for Antigravity and the OpenAI API, none of which
exist.

All files here are synthetic and live in temporary homes. Nothing is sent
anywhere: a test that could reach the network fails if it tries.
"""

from __future__ import annotations

import json
import socket
import sqlite3
from datetime import datetime, timezone

import pytest

from jrbar import core_usage_history as history
from jrbar.provider_usage_platform import provider_descriptors
from jrbar.providers import PROVIDER_SPECS

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc).timestamp()
DESCRIBED = [descriptor.provider_id for descriptor in provider_descriptors()]
EVERY_PROVIDER = sorted({*DESCRIBED, *(spec.provider for spec in PROVIDER_SPECS)} - {"t3code"})


@pytest.fixture
def no_network(monkeypatch):
    attempts: list[object] = []

    def refuse(self, address, *args, **kwargs):
        attempts.append(address)
        raise OSError("this test sends nothing")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    return attempts


# -- where the history comes from ----------------------------------------------


@pytest.mark.parametrize("provider_id", EVERY_PROVIDER)
def test_every_provider_says_whether_it_has_a_local_history(provider_id: str) -> None:
    document = history.usage_history_document([], provider=provider_id, range_name="7d", now=NOW)
    expected = "local" if provider_id in history.HISTORY_PROVIDERS else "none"
    assert document["history_source"] == expected


@pytest.mark.parametrize("provider_id", DESCRIBED)
def test_the_local_tokens_flag_matches_the_history(provider_id: str) -> None:
    descriptor = next(d for d in provider_descriptors() if d.provider_id == provider_id)
    assert descriptor.supports_local_tokens is (provider_id in history.HISTORY_PROVIDERS)


def test_providers_with_no_local_history_are_named() -> None:
    none = {p for p in EVERY_PROVIDER if p not in history.HISTORY_PROVIDERS}
    assert none == {"antigravity", "cursor", "devin", "factory", "hermes", "kilo", "kimi", "kiro", "openai-api"}


def test_the_browser_flag_matches_the_collectors_that_read_a_browser() -> None:
    from jrbar.provider_management import BROWSER_CONSENT_SCOPES

    claims = {d.provider_id for d in provider_descriptors() if d.supports_browser_sources}
    assert claims == set(BROWSER_CONSENT_SCOPES) == {"cursor", "devin"}


# -- OpenCode -------------------------------------------------------------------


def _opencode_database(home, rows) -> None:
    root = home / ".local" / "share" / "opencode"
    root.mkdir(parents=True)
    with sqlite3.connect(root / "opencode.db") as connection:
        connection.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, data TEXT)")
        connection.executemany("INSERT INTO message VALUES (?,?,?,?)", rows)


def _opencode_row(message_id: str, at: float, model: str) -> tuple:
    data = {"modelID": model, "tokens": {"input": 1000, "output": 200, "cache": {"read": 300, "write": 400}}}
    return (message_id, "synthetic-session", int(at * 1000), json.dumps(data))


def test_opencode_history_reads_its_database_without_its_usage_switch(tmp_path, monkeypatch, no_network) -> None:
    """The card's usage switch is off (the default), and the history still
    shows OpenCode's local totals: it reads one file on this Mac and asks
    no server."""
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    now = datetime.now().timestamp()
    _opencode_database(tmp_path, [_opencode_row("m1", now - 3600, "gpt-5.6"),
                                  _opencode_row("m2", now - 7200, "claude-sonnet-5")])
    from jrbar.provider_usage_settings import default_provider_usage_settings

    assert not default_provider_usage_settings().preference("opencode").usage_consented
    scanned = history.scan_provider_pass("opencode", days=7, home=tmp_path)
    document = history.usage_history_document(scanned.records, provider="opencode", range_name="7d")
    assert document["history_source"] == "local"
    assert document["records"] == 2
    assert sum(day["tokens_out"] for day in document["days"]) == 400
    assert no_network == []


def test_opencode_history_is_empty_not_missing_without_a_database(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert history.scan_provider_pass("opencode", days=7, home=tmp_path).records == []


# -- prices by the model's maker ----------------------------------------------------


@pytest.mark.parametrize("provider_id", ["pi", "openclaw", "opencode", "codex"])
def test_a_gpt_model_writes_cache_at_its_published_rate_whoever_ran_it(provider_id: str) -> None:
    # OpenAI charges for cache writes from GPT-5.6 on; older models have no such rate.
    for model, multiplier in (("gpt-5.5", 1.0), ("gpt-5.6-sol", 1.25), ("gpt-6.3-astra", 1.25)):
        quote = history.price_quote(provider_id, model)
        assert quote is not None
        assert history.quote_write_rate(provider_id, quote) == pytest.approx(quote.input_per_mtok * multiplier)


@pytest.mark.parametrize("provider_id", ["pi", "openclaw", "opencode", "claude"])
def test_a_claude_model_writes_cache_at_one_and_a_quarter(provider_id: str) -> None:
    quote = history.price_quote(provider_id, "claude-sonnet-5")
    assert quote is not None
    assert history.quote_write_rate(provider_id, quote) == pytest.approx(quote.input_per_mtok * 1.25)
