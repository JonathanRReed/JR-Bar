"""Local token readers count each token once, at its true hour.

Gemini dropped its tool-use prompt tokens, and a timestamp written without
a zone was read as local time, moving every such record by the Mac's
offset. A reader fix now bumps that provider's parser version, so the token
index drops the rows the old reader stored and reads the files again,
instead of keeping old rows beside new ones.

Chats are synthetic and live in temporary folders.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from jrbar import local_token_history as local
from jrbar.token_history_index import TokenHistoryIndex

# -- Gemini's tool tokens and zone-less timestamps ----------------------------------


def _gemini_chat(root, timestamp: str, tokens: dict) -> None:
    chats = root / "synthetic-project" / "chats"
    chats.mkdir(parents=True, exist_ok=True)
    (chats / "session-1.json").write_text(json.dumps({
        "sessionId": "synthetic-session",
        "messages": [{"id": "m1", "type": "gemini", "model": "gemini-3-flash",
                      "timestamp": timestamp, "tokens": tokens}],
    }), encoding="utf-8")


def test_gemini_counts_tool_tokens_as_input(tmp_path) -> None:
    _gemini_chat(tmp_path, "2026-12-01T10:00:00Z",
                 {"input": 100, "output": 10, "tool": 40, "thoughts": 5, "cached": 0, "total": 155})
    (record,) = local.scan_gemini_records(tmp_path, 0.0)
    assert record[4:8] == (140, 0, 0, 15)


def test_gemini_takes_inclusive_cache_out_and_keeps_tool_tokens(tmp_path) -> None:
    _gemini_chat(tmp_path, "2026-12-01T10:00:00Z",
                 {"input": 100, "output": 10, "tool": 40, "cached": 30, "total": 150})
    (record,) = local.scan_gemini_records(tmp_path, 0.0)
    assert record[4:8] == (110, 30, 0, 10)


@pytest.mark.parametrize("stamp", ["2026-12-01T10:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:00:00+00:00"])
def test_a_timestamp_without_a_zone_is_utc(stamp: str) -> None:
    assert local._epoch(stamp) == datetime(2026, 12, 1, 10, tzinfo=timezone.utc).timestamp()


# -- a parser change rereads stored history once --------------------------------------


def test_a_reader_fix_replaces_stored_rows_instead_of_adding_to_them(tmp_path, monkeypatch) -> None:
    """Rows stored by the old reader are dropped and the file read again
    under the new one: the record moves to its true hour and is never
    counted twice."""
    root = tmp_path / "gemini"
    _gemini_chat(root, "2026-12-06T09:00:00", {"input": 100, "output": 10})
    # Built in this process, so the stand-in for the old reader is the one used.
    index = TokenHistoryIndex(tmp_path / "state" / "index.sqlite3", background_build=False)
    roots = {"gemini": (root,)}
    old_binding = {"gemini": {"provider_id": "gemini", "parser_version": 1}}
    new_binding = {"gemini": {"provider_id": "gemini",
                              "parser_version": local.PROVIDER_PARSER_VERSIONS["gemini"]}}
    assert new_binding != old_binding
    real_epoch = local._epoch
    # The old reader: a zone-less stamp read three hours off.
    monkeypatch.setattr(local, "_epoch", lambda value: (real_epoch(value) or 0.0) + 3 * 3600)
    before = index.scan(roots, since_epoch=0.0, source_bindings=old_binding).records
    monkeypatch.setattr(local, "_epoch", real_epoch)
    after = index.scan(roots, since_epoch=0.0, source_bindings=new_binding).records

    def tokens(records):
        return sum(record[4] + record[7] for record in records)

    assert tokens(before) == tokens(after) == 110
    assert {record[3] for record in before} != {record[3] for record in after}
    true_hour = datetime(2026, 12, 6, 9, tzinfo=timezone.utc).timestamp()
    assert all(true_hour <= record[3] < true_hour + 3600 for record in after)
