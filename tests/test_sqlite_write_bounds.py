"""Exercise the pager settings on the connections the daemon opens."""

import os
import sqlite3
import subprocess
import sys

import pytest

from jrbar import percent_history_store, token_history_index, usage_file_index


@pytest.mark.parametrize(("store", "cache_kib"), [
    ("writer", 6144), ("builder", 65536), ("quota", 2048), ("usage_files", 4096),
])
def test_writer_pager_can_spill(tmp_path, store, cache_kib):
    def check(db):
        assert db.execute("PRAGMA main.cache_size").fetchone() == (-cache_kib,)
        spill = db.execute("PRAGMA main.cache_spill").fetchone()[0]
        page = db.execute("PRAGMA main.page_size").fetchone()[0]
        assert 0 < spill * page <= cache_kib * 1024

    path = tmp_path / "history.sqlite3"
    if store == "quota":
        with percent_history_store._connect(path, write=True) as db:
            check(db)
    elif store == "usage_files":
        db = sqlite3.connect(path)
        try:
            usage_file_index._configure_connection(db)
            check(db)
        finally:
            db.close()
    else:
        index = token_history_index.TokenHistoryIndex(path, builder=store == "builder")
        try:
            check(index._connect())
        finally:
            index.close()


@pytest.mark.parametrize(("builder", "pages"), [(False, 4096), (True, 18432)])
def test_large_history_transaction_spills_before_commit(tmp_path, builder, pages):
    path = tmp_path / "token-history.sqlite3"
    index = token_history_index.TokenHistoryIndex(path, builder=builder)
    try:
        db = index._connect()
        db.execute("CREATE TABLE fixture (value BLOB)")
        db.executemany("INSERT INTO fixture VALUES (zeroblob(3500))", [()] * pages)
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("UPDATE fixture SET value = randomblob(3500)")
        wal_bytes = path.with_name(path.name + "-wal").stat().st_size
        # Each update dirties a separate page. Frames appear before commit
        # as soon as the cache can no longer retain every dirty page.
        assert wal_bytes >= (pages - (16384 if builder else 1536)) * 4096
        db.rollback()
    finally:
        index.close()


def test_first_quota_read_recovers_a_hot_journal(tmp_path):
    path = tmp_path / "usage-percent-history.sqlite3"
    rows = [("fixture", "default", "weekly", float(i % 100), i) for i in range(1024)]
    percent_history_store.write_rows(path, rows, cutoffs=None, cap=len(rows))
    process = subprocess.run(
        [sys.executable, "-c", """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA cache_size=2")
db.execute("PRAGMA synchronous=FULL")
db.execute("UPDATE samples SET percent = percent + 100")
os._exit(47)
""", os.fspath(path)],
        timeout=15,
    )
    assert process.returncode == 47
    assert path.with_suffix(".sqlite3-journal").read_bytes()[:8] == bytes.fromhex("d9d505f920a163d7")
    assert percent_history_store.read_rows(path) == rows
    assert not path.with_suffix(".sqlite3-journal").exists()
