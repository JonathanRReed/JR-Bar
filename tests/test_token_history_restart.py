"""macOS can give the same disk another device number at each restart. The
history index still knows its files then. Synthetic history only."""
from __future__ import annotations

import json
import sqlite3
from functools import partial

import pytest

from jrbar import project_names
from jrbar import token_history_index as history
from jrbar import usage_stats as usage
from tests.test_token_history_index import claude

Index = partial(history.TokenHistoryIndex, background_build=False)
STAMP = "2026-10-25T01:00:00Z"


def totals_of(totals):
    return sorted((sum(row[4:8]), row.record_count) for row in totals.records)


def saved(path):
    with sqlite3.connect(path) as db:
        return db.execute("SELECT id,key FROM files ORDER BY id").fetchall()


def renumber(path, old, *, in_names, only=None):
    """Leave the index as a scan before the restart left it: the disk had the
    number ``old``. Before this change the number was in each name as well."""
    with sqlite3.connect(path) as db:
        for ident, key, metadata in db.execute("SELECT id,key,metadata FROM files WHERE retained=0").fetchall():
            if only is not None and ident not in only:
                continue
            head, _, inode = key.rpartition(":")
            now = json.loads(metadata)["device"]
            db.execute("UPDATE strings SET value=? WHERE value=?", (f"claude:{old}:{inode}", f"claude:{now}:{inode}"))
            key = f"{head}:{old}:{inode}" if in_names else key
            db.execute("UPDATE files SET key=?,metadata=? WHERE id=?",
                       (key, json.dumps({**json.loads(metadata), "device": old}), ident))


@pytest.fixture
def indexed(tmp_path):
    root = tmp_path / "transcripts"
    root.mkdir()
    for name in ("one", "two", "three"):
        (root / f"{name}.jsonl").write_text(claude(name, STAMP))
    path = tmp_path / "state/history.sqlite3"
    index = Index(path)
    before = totals_of(index.scan({"claude": (root,)}))
    index.close()
    return path, root, before, root.stat().st_dev


@pytest.fixture
def full_reads(monkeypatch):
    names = []
    read = usage._parse_file

    def counted(path, *args, **kwargs):
        names.append(path.name)
        return read(path, *args, **kwargs)

    monkeypatch.setattr(usage, "_parse_file", counted)
    return names


@pytest.mark.parametrize("in_names", [True, False], ids=["saved by the last release", "saved by this one"])
def test_a_renumbered_disk_is_not_read_again(indexed, full_reads, in_names):
    path, root, before, device = indexed
    rows = saved(path)
    renumber(path, device + 1, in_names=in_names)
    index = Index(path)
    try:
        assert totals_of(index.scan({"claude": (root,)})) == before
        assert saved(path) == rows
    finally:
        index.close()


def test_a_transcript_that_grows_over_restarts_stays_one_session(indexed, full_reads, monkeypatch):
    path, root, _before, device = indexed
    monkeypatch.setattr(project_names, "is_temp_root", lambda _cwd: False)
    project_names.project_folder.cache_clear()
    for folder in ("start", "moved"):
        (root / folder).mkdir()

    def said(ident, stamp, folder):
        return json.dumps({**json.loads(claude(ident, stamp)), "cwd": str(root / folder)}) + "\n"

    def projects():
        with sqlite3.connect(path) as db:
            return db.execute("SELECT project FROM sessions ORDER BY session").fetchall()

    (root / "one.jsonl").write_text(said("one", STAMP, "start"))
    index = Index(path)
    index.scan({"claude": (root,)})
    index.close()
    full_reads.clear()
    folders = projects()
    assert any(project and project.endswith("start") for (project,) in folders)
    renumber(path, device + 1, in_names=True)
    for number in (2, 3):
        with (root / "one.jsonl").open("a") as stream:
            stream.write(said(f"later {number}", f"2026-10-25T0{number}:00:00Z", "moved"))
        index = Index(path)
        after = index.scan({"claude": (root,)})
        index.close()
        assert sum(row.record_count for row in after.records) == 2 + number
        assert len({row[1] for row in after.records}) == 3, "its new messages went to a session of their own"
        assert after.source_coverage["claude"].files_read == 1, "only what grew is read, and only its new part"
        assert projects() == folders, "it stays with the project it started in"
    assert full_reads == []


def test_a_transcript_replaced_over_the_restart_is_read_whole(indexed, full_reads):
    path, root, _before, device = indexed
    renumber(path, device + 1, in_names=True)
    # The same file with other, longer contents.
    (root / "one.jsonl").write_text(claude("new", STAMP, inp=500_000) + claude("newer", STAMP))
    index = Index(path)
    try:
        after = index.scan({"claude": (root,)})
        assert full_reads == ["one.jsonl"]
        assert sum(row.record_count for row in after.records) == 4
    finally:
        index.close()


def test_a_file_saved_under_two_numbers_counts_once(indexed, full_reads):
    """The app was stopped while it read everything again after a restart."""
    path, root, before, device = indexed
    rows = saved(path)
    renumber(path, device + 1, in_names=True)
    with sqlite3.connect(path) as db:
        # The first file was read again, under the present number, as a copy.
        db.execute("""INSERT INTO files(key,provider,root,ordering,metadata)
            SELECT ?,provider,root,ordering,metadata FROM files WHERE id=?""",
                   (rows[0][1].replace(":claude:", f":claude:{device}:"), rows[0][0]))
        db.execute("""INSERT INTO copies SELECT dedupe,(SELECT MAX(id) FROM files),seq,provider,session,model,bucket,
            offset,inp,cached,created,out,long_context,0 FROM raw WHERE file=?""", (rows[0][0],))
        # What the scan before the restart saved for it is out of date.
        db.execute("UPDATE files SET metadata=json_set(metadata,'$.mtime_ns',1) WHERE id=?", (rows[0][0],))
    index = Index(path)
    try:
        assert totals_of(index.scan({"claude": (root,)})) == before
        assert full_reads == []
        assert sorted(key for _, key in saved(path)) == sorted(key for _, key in rows)
    finally:
        index.close()


def test_files_on_another_disk_than_their_folder_keep_its_number(indexed, full_reads, monkeypatch):
    path, root, before, device = indexed
    path.unlink()
    monkeypatch.setattr(history, "_device_of", lambda _root: device + 7)
    for _ in range(3):
        index = Index(path)
        assert totals_of(index.scan({"claude": (root,)})) == before
        index.close()
    assert len(full_reads) == 3, "each file is read once, not at every scan"
    assert all(f":claude:{device}:" in key for _, key in saved(path))


def test_a_version_change_after_a_restart_keeps_only_what_was_deleted(indexed):
    path, root, before, device = indexed
    renumber(path, device + 1, in_names=True)
    (root / "two.jsonl").unlink()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE meta SET value='[8, 0, 0]' WHERE key='version'")
    index = Index(path)
    try:
        for _ in range(2):
            assert totals_of(index.scan({"claude": (root,)})) == before
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT retained,COUNT(*) FROM files GROUP BY retained").fetchall() == [(0, 2), (1, 1)]
    finally:
        index.close()
