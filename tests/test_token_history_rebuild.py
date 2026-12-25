"""A version change rereads every transcript. Synthetic history only."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from functools import partial

import pytest

from jrbar import project_names
from jrbar import token_history_index as history
from jrbar import usage_stats as usage
from tests.test_codex_usage_lineage import _meta, _tokens, _write
from tests.test_token_history_index import claude

Index = partial(history.TokenHistoryIndex, background_build=False)
STAMP = "2026-10-25T01:00:00Z"


def as_version_7(path):
    """Rewrite a finished index as the last release left it: no project
    table, and each model filed under the name of its price row."""
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE sessions")
        db.execute("ALTER TABLE files DROP COLUMN retained")
        db.execute("UPDATE strings SET value='claude-opus-5' WHERE value='claude-opus-5-6'")
        db.execute("UPDATE meta SET value='[7, 8, 5]' WHERE key='version'")


def tables(path):
    with sqlite3.connect(path) as db:
        return {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def by_model(totals):
    out = {}
    for row in totals.records:
        out[row[2]] = out.get(row[2], 0) + sum(row[4:8])
    return out


@pytest.fixture
def old_index(tmp_path):
    """Three transcripts of 160 tokens each, indexed by the last release. Each
    holds its message twice, a quarter of an hour apart, and the first counts."""
    root = tmp_path / "transcripts"
    root.mkdir()
    for name in ("one", "two", "three"):
        (root / f"{name}.jsonl").write_text(
            claude(name, STAMP, model="claude-opus-5-6")
            + claude(name, "2026-10-25T01:20:00Z", inp=900, model="claude-opus-5-6"))
    index = Index(tmp_path / "state/history.sqlite3")
    index.scan({"claude": (root,)})
    index.close()
    as_version_7(index.path)
    return index.path, {"claude": (root,)}


@pytest.fixture
def read_one(monkeypatch):
    """Scan with an allowance that runs out after one transcript."""
    now = [0.0]
    read = usage._parse_file
    parsed = []

    def timed(path, *args, **kwargs):
        result = read(path, *args, **kwargs)
        parsed.append(path.name)
        now[0] += 10
        return result

    monkeypatch.setattr(usage, "_parse_file", timed)

    def scan(index, roots):
        return index._scan(roots, budget=usage.ScanBudget(10, lambda: now[0]))

    scan.parsed = parsed
    return scan


def test_an_interrupted_rebuild_keeps_the_old_totals_and_resumes(old_index, read_one):
    path, roots = old_index
    # Before the rebuild starts, the last release's totals still answer.
    since = datetime.fromisoformat("2026-10-25T00:30:00+00:00").timestamp()
    assert by_model(Index(path)._cached_totals(roots, 0)) == {"claude-opus-5": 480}

    first = Index(path)
    partial_totals = read_one(first, roots)
    first.close()
    assert len(read_one.parsed) == 1
    assert partial_totals.source_coverage["claude"].pending_files == 2
    assert by_model(partial_totals) == {"claude-opus-5": 480}, "a half-read index showed its own totals"
    assert "previous_raw" in tables(path)

    second = Index(path)
    assert by_model(second._cached_totals(roots, 0)) == {"claude-opus-5": 480}
    assert by_model(second._cached_totals(roots, since)) == {"claude-opus-5": 480}
    done = second.scan(roots)
    second.close()
    assert sorted(read_one.parsed) == ["one.jsonl", "three.jsonl", "two.jsonl"], "a transcript was read twice"
    assert not done.source_coverage["claude"].pending_files
    assert by_model(done) == {"claude-opus-5-6": 480}
    assert not {name for name in tables(path) if name.startswith("previous_")}


def test_a_rebuild_keeps_a_deleted_transcript_under_its_old_name(old_index):
    path, roots = old_index
    (roots["claude"][0] / "two.jsonl").unlink()
    index = Index(path)
    try:
        expected = {"claude-opus-5-6": 320, "claude-opus-5": 160}
        assert by_model(index.scan(roots)) == expected
        # Later scans and a later rebuild leave it alone.
        (roots["claude"][0] / "four.jsonl").write_text(claude("four", STAMP, model="claude-opus-5-6"))
        expected["claude-opus-5-6"] = 480
        assert by_model(index.scan(roots)) == expected
        index.close()
        with sqlite3.connect(path) as db:
            db.execute("UPDATE meta SET value='[8, 0, 0]' WHERE key='version'")
        index = Index(path)
        for _ in range(2):
            assert by_model(index.scan(roots)) == expected
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT COUNT(*) FROM files WHERE retained=1").fetchone() == (1,)
    finally:
        index.close()


def rebuild_next(path):
    """Leave the index as an update that reads transcripts differently finds it."""
    with sqlite3.connect(path) as db:
        db.execute("UPDATE meta SET value='[8, 0, 0]' WHERE key='version'")


def test_a_transcript_deleted_again_and_again_keeps_its_history(old_index, tmp_path):
    """Its earlier copies are saved under its name when it is deleted anew."""
    path, roots = old_index
    transcript, away = roots["claude"][0] / "two.jsonl", tmp_path / "two.jsonl"
    totals = {"claude-opus-5-6": 480}
    index = Index(path)
    assert by_model(index.scan(roots)) == totals
    try:
        for deletion in range(1, 5):
            transcript.rename(away)
            rebuild_next(path)
            index.close()
            index = Index(path)
            for _ in range(2):
                assert by_model(index.scan(roots)) == totals, f"after deletion {deletion}"
                assert index.error is None
            away.rename(transcript)
            assert by_model(index.scan(roots)) == totals, f"back after deletion {deletion}"
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT COUNT(DISTINCT key),COUNT(*) FROM files WHERE retained=1").fetchone() == (4, 4)
    finally:
        index.close()


def test_an_index_this_already_broke_repairs_itself(old_index, tmp_path, monkeypatch):
    path, roots = old_index
    transcript, away = roots["claude"][0] / "two.jsonl", tmp_path / "two.jsonl"
    transcript.rename(away)
    index = Index(path)
    expected = {"claude-opus-5-6": 320, "claude-opus-5": 160}
    assert by_model(index.scan(roots)) == expected
    away.rename(transcript)
    index.scan(roots)
    transcript.unlink()
    index.close()
    rebuild_next(path)

    def as_the_last_release(self, db, *_args):
        db.execute("CREATE TEMP TABLE gone AS SELECT id FROM previous_files")
        raise sqlite3.IntegrityError("UNIQUE constraint failed: files.key")

    with monkeypatch.context() as patch:
        patch.setattr(history.TokenHistoryIndex, "_carry_deleted", as_the_last_release)
        for _ in range(2):
            index = Index(path)
            assert by_model(index.scan(roots)) == {}
            assert index.error == "failed"
            index.close()
    index = Index(path)
    try:
        assert by_model(index.scan(roots)) == {"claude-opus-5-6": 480}
        assert index.error is None
        assert not {name for name in tables(path) if name.startswith("previous_")}
    finally:
        index.close()


def test_a_transcript_deleted_during_the_rebuild_is_kept(old_index, read_one):
    path, roots = old_index
    index = Index(path)
    try:
        read_one(index, roots)
        for transcript in roots["claude"][0].iterdir():
            transcript.unlink()
        assert by_model(index.scan(roots)) == {"claude-opus-5": 480}
    finally:
        index.close()


def test_a_second_version_change_mid_rebuild_keeps_the_finished_totals(old_index, read_one, monkeypatch):
    path, roots = old_index
    (roots["claude"][0] / "two.jsonl").unlink()
    first = Index(path)
    read_one(first, roots)
    first.close()
    monkeypatch.setattr(usage, "CACHE_VERSION", usage.CACHE_VERSION + 1)
    second = Index(path)
    try:
        assert by_model(read_one(second, roots)) == {"claude-opus-5": 480}
        assert by_model(second.scan(roots)) == {"claude-opus-5-6": 320, "claude-opus-5": 160}
    finally:
        second.close()


def test_a_deleted_fork_parent_still_counts_each_event_once(tmp_path):
    root = tmp_path / "codex"
    parent = _tokens(100, 100, "2026-10-25T10:00:00Z")
    child = _tokens(140, 40, "2026-10-25T10:01:00Z")
    _write(root / "parent.jsonl", [_meta("parent", timestamp="2026-10-25T09:00:00Z"), parent])
    _write(root / "child.jsonl", [
        _meta("child", forked_from_id="parent", timestamp="2026-10-25T10:00:30Z"), parent, child])
    roots = {"codex": (root,)}
    index = Index(tmp_path / "state/history.sqlite3")
    before = by_model(index.scan(roots))
    index.close()
    as_version_7(index.path)
    (root / "parent.jsonl").unlink()
    index = Index(index.path)
    try:
        assert by_model(index.scan(roots)) == before
        assert by_model(index.scan(roots)) == before
    finally:
        index.close()


@pytest.mark.parametrize("how, saves", [
    ("scan", list(range(1, 41))),  # a scan in the running app keeps its small steps
    ("build", [1, 2, 3, 5, 8, 12, 18, 27, 40]),
    ("slow build", list(range(1, 41))),
])
def test_a_build_saves_in_growing_steps_or_after_a_while(tmp_path, monkeypatch, how, saves):
    """Each save of a build rewrites nearly the whole file. What another
    connection can read is what a build that is killed there has kept."""
    monkeypatch.setattr(history, "SAVE_ROWS", 1)
    monkeypatch.setattr(history, "SAVE_SECONDS", 0.0 if how == "slow build" else 1e9)
    root = tmp_path / "transcripts"
    root.mkdir()
    for number in range(40):
        (root / f"{number}.jsonl").write_text(claude(str(number), STAMP))
    path = tmp_path / "state/history.sqlite3"
    kept = []

    def report(_row):
        with sqlite3.connect(path) as db:
            kept.append(db.execute("SELECT COUNT(*) FROM raw").fetchone()[0])

    index = Index(path, builder=how != "scan", progress=report)
    assert by_model(index.scan({"claude": (root,)})) == {"claude-sonnet-4-5": 40 * 160}
    index.close()
    assert sorted(set(kept)) == saves


def test_a_build_that_is_stopped_goes_on_from_its_last_save(old_index, read_one, monkeypatch):
    path, roots = old_index
    monkeypatch.setattr(history, "SAVE_ROWS", 1)
    first = Index(path, builder=True, progress=lambda _report: first.stopping.set())
    first.scan(roots)
    first.close()
    assert read_one.parsed and len(read_one.parsed) < 3
    second = Index(path, builder=True)
    try:
        assert by_model(second.scan(roots)) == {"claude-opus-5-6": 480}
        assert sorted(read_one.parsed) == ["one.jsonl", "three.jsonl", "two.jsonl"], "a saved transcript was read twice"
    finally:
        second.close()


def projects(index):
    with sqlite3.connect(index.path) as db:
        return [project for (project,) in db.execute("SELECT project FROM sessions ORDER BY project")]


def test_each_session_records_the_main_repository_of_its_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(project_names, "is_temp_root", lambda _cwd: False)
    project_names.project_folder.cache_clear()
    main = tmp_path / "work/main"
    (main / ".git/worktrees/side").mkdir(parents=True)
    (main / ".git/worktrees/side/commondir").write_text("../..\n")
    (main / "sub").mkdir()
    side = tmp_path / "elsewhere/side"
    side.mkdir(parents=True)
    (side / ".git").write_text(f"gitdir: {main}/.git/worktrees/side\n")
    plain = tmp_path / "plain"
    plain.mkdir()
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    for ident, folder in enumerate((main / "sub", side, plain, locked, tmp_path / "gone", None)):
        row = json.loads(claude(str(ident), STAMP))
        if folder is not None:
            row["cwd"] = str(folder)
        (transcripts / f"{ident}.jsonl").write_text(json.dumps(row) + "\n")
    meta = _meta("a")
    meta["payload"]["cwd"] = str(side)
    _write(tmp_path / "codex/a.jsonl", [meta, _tokens(100, 100, STAMP)])
    index = Index(tmp_path / "state/history.sqlite3")
    try:
        totals = index.scan({"claude": (transcripts,), "codex": (tmp_path / "codex",)})
        assert projects(index) == [None, None, str(plain.resolve()), *[str(main.resolve())] * 3]
        # The folder stays in the index: no reply carries it.
        for provider in ("claude", "codex"):
            document = json.dumps(usage_document(totals, provider))
            assert str(tmp_path) not in document and "elsewhere" not in document
        assert str(tmp_path) not in repr(totals.records)
    finally:
        locked.chmod(0o700)
        index.close()
        project_names.project_folder.cache_clear()


class GuardedDisk:
    """The real file system, which fails the test when a guarded place is touched."""

    def __init__(self, home):
        self.places = [f"{home}/{name}".lower() for name in ("Desktop", "Documents", "Downloads", "Library")]
        self.places.append("/volumes")
        self.touched = []

    def __getattr__(self, name):
        def call(path, *args):
            assert not any(str(path).lower().startswith(place) for place in self.places), f"{name} touched {path}"
            self.touched.append(path)
            return getattr(os, name)(path, *args)

        return call


@pytest.fixture
def disk(tmp_path):
    home = tmp_path.resolve() / "home"
    (home / "Downloads/main/.git/worktrees/side").mkdir(parents=True)
    (home / "Documents/app").mkdir(parents=True)
    fs = GuardedDisk(home)
    return home, fs, partial(project_names.project_folder, home=str(home), fs=fs)


@pytest.mark.parametrize("folder", [
    "{home}/Desktop", "{home}/Documents/app", "{home}/Downloads/main/sub", "{home}/documents/app",
    "{home}/work/../Documents/app", "{home}/Library/Mobile Documents/com~apple~CloudDocs/app",
    "{home}/Library/CloudStorage/Drive/app", "/Volumes/share/app", "//Volumes/share/app",
    "/System/Volumes/Data{home}/Documents/app",
])
def test_a_guarded_folder_is_kept_as_recorded_without_touching_the_disk(disk, folder):
    home, fs, project = disk
    recorded = folder.format(home=home)
    assert project(recorded) == recorded
    assert fs.touched == []


def test_links_and_worktrees_that_lead_into_a_guarded_folder_stop_at_its_door(disk):
    home, _fs, project = disk
    (home / "code").symlink_to("Documents")
    (home / "share").symlink_to("/Volumes/share")
    assert project(f"{home}/code/app") == f"{home}/Documents/app"
    assert project(f"{home}/share/app") == "/Volumes/share/app"
    side = home / ".t3/worktrees/side"
    (side / "sub").mkdir(parents=True)
    (side / ".git").write_text(f"gitdir: {home}/Downloads/main/.git/worktrees/side\n")
    assert project(f"{side}/sub") == f"{home}/Downloads/main"
    linked = home / "linked"
    linked.mkdir()
    (linked / ".git").symlink_to(home / "Documents/app")
    assert project(str(linked)) == str(linked)
    # Links that stay outside are followed as usual.
    (home / "Work/repo/.git").mkdir(parents=True)
    (home / "Work/alias").symlink_to("repo")
    assert project(f"{home}/Work/alias") == f"{home}/Work/repo"
    (home / "loop").symlink_to("loop")
    assert project(f"{home}/loop") is None


def test_the_index_keeps_a_guarded_folder_it_never_opened(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    recorded = str(tmp_path / "home/Documents/not-there")
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    (transcripts / "a.jsonl").write_text(json.dumps({**json.loads(claude("a", STAMP)), "cwd": recorded}) + "\n")
    index = Index(tmp_path / "state/history.sqlite3")
    try:
        index.scan({"claude": (transcripts,)})
        assert projects(index) == [recorded]
    finally:
        index.close()


def usage_document(totals, provider):
    from jrbar.core_usage_history import usage_history_document

    return usage_history_document(totals.records, provider=provider, range_name="30d", now=1_793_000_000.0)
