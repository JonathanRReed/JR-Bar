"""Local token readers count each token once, at its true hour.

A timestamp written without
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

# Zone-less timestamps


@pytest.mark.parametrize("stamp", ["2026-12-01T10:00:00", "2026-12-01T10:00:00Z", "2026-12-01T10:00:00+00:00"])
def test_a_timestamp_without_a_zone_is_utc(stamp: str) -> None:
    assert local._epoch(stamp) == datetime(2026, 12, 1, 10, tzinfo=timezone.utc).timestamp()


# -- a parser change rereads stored history once --------------------------------------


def test_a_reader_fix_replaces_stored_rows_instead_of_adding_to_them(tmp_path, monkeypatch) -> None:
    """Rows stored by the old reader are dropped and the file read again
    under the new one: the record moves to its true hour and is never
    counted twice."""
    root = tmp_path / "pi"
    root.mkdir()
    (root / "session.jsonl").write_text(json.dumps({
        "type": "message",
        "message": {
            "role": "assistant", "timestamp": "2026-12-06T09:00:00",
            "model": "gpt-5.6", "usage": {"input": 100, "output": 10},
        },
    }) + "\n")
    # Built in this process, so the stand-in for the old reader is the one used.
    index = TokenHistoryIndex(tmp_path / "state" / "index.sqlite3", background_build=False)
    roots = {"pi": (root,)}
    old_binding = {"pi": {"provider_id": "pi", "parser_version": 1}}
    new_binding = {"pi": {"provider_id": "pi",
                              "parser_version": local.PROVIDER_PARSER_VERSIONS["pi"]}}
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
