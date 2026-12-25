"""Codex packs and archives old rollouts; what they counted must stay counted.

Every file here is made up. No Codex home on this Mac is read.
"""

import os
from functools import partial
from types import SimpleNamespace

import pytest

from jrbar import codex_rollouts, token_history_index
from jrbar import usage_stats as usage
from jrbar.codex_rollouts import zstd
from jrbar.token_history_index import TokenHistoryIndex as Index
from tests.test_codex_usage_lineage import _meta, _tokens, _write

TokenHistoryIndex = partial(Index, background_build=False)


@pytest.fixture
def codex(tmp_path):
    """One Codex home with an index beside it, and a count of what was read."""
    home = tmp_path / "codex"
    sessions, archived = home / "sessions", home / "archived_sessions"
    sessions.mkdir(parents=True)
    path = tmp_path / "state" / "history.sqlite3"
    index = TokenHistoryIndex(path)
    yield SimpleNamespace(home=home, sessions=sessions, archived=archived, path=path, index=index,
                          roots={"codex": (sessions,)})
    index.close()


@pytest.fixture
def reads(monkeypatch):
    """The name and start of every transcript read that is started."""
    seen = []
    real = usage._read_verified_prefix

    def spy(path, info, resume_offset=0, **options):
        seen.append((path.name, resume_offset))
        return real(path, info, resume_offset, **options)

    monkeypatch.setattr(usage, "_read_verified_prefix", spy)
    return seen


def name_of(number, day=1):
    return f"rollout-2026-12-{day:02}T10-00-00-00000000-0000-7000-8000-{number:012}.jsonl"


def session(number, *, events=2, step=100, day=1):
    """A session that adds ``step`` tokens ``events`` times."""
    return [_meta(f"session-{number}", timestamp=f"2026-12-{day:02}T10:00:00Z")] + [
        _tokens(step * (n + 1), step, f"2026-12-{day:02}T{10 + n // 3600}:{n // 60 % 60:02}:{n % 60:02}Z")
        for n in range(events)
    ]


def put(codex, number, **options):
    day = options.get("day", 1)
    path = codex.sessions / "2026" / "12" / f"{day:02}" / name_of(number, day)
    _write(path, session(number, **options))
    return path


def pack(path, *, keep=False, to=None, data=None):
    """What Codex does to an old rollout: one zstd frame that names its size."""
    target = (to or path.parent) / (path.name + ".zst")
    target.parent.mkdir(parents=True, exist_ok=True)
    data = path.read_bytes() if data is None else data
    target.write_bytes(zstd.compress(data))
    info = path.stat()
    os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
    if not keep:
        path.unlink()
    return target


def archive(codex, path):
    codex.archived.mkdir(exist_ok=True)
    return path.rename(codex.archived / path.name)


def scan(codex):
    return codex.index.scan(codex.roots)


def coverage(totals):
    return totals.source_coverage["codex"]


def test_packing_and_archiving_never_lowers_the_count(codex, reads):
    # 25 December 2026: 58.0 million tokens became 24.5 million in one
    # afternoon because Codex packed some sessions and archived others.
    files = [put(codex, n, step=1_000_000, events=2) for n in range(29)]
    assert scan(codex).codex_tokens == 58_000_000
    reads.clear()
    for path in files[:10]:
        pack(path)
    for path in files[10:17]:
        archive(codex, path)
    totals = scan(codex)
    assert totals.codex_tokens == 58_000_000
    assert len(totals.codex_sessions) == 29
    assert coverage(totals).status == usage.UsageSourceStatus.OK
    assert reads == []  # known already, so nothing is unpacked or read again


def test_packed_and_archived_sessions_count_on_a_first_read(codex):
    pack(put(codex, 1))
    archive(codex, put(codex, 2))
    pack(put(codex, 3), to=codex.archived)
    put(codex, 4)
    totals = scan(codex)
    assert totals.codex_tokens == 800
    assert len(totals.codex_sessions) == 4
    assert coverage(totals).status == usage.UsageSourceStatus.OK


def test_one_session_in_several_places_counts_once(codex):
    path = put(codex, 1)
    pack(path, keep=True)
    pack(path, keep=True, to=codex.archived)
    (codex.archived / path.name).write_bytes(path.read_bytes())
    totals = scan(codex)
    assert totals.codex_tokens == 200
    assert coverage(totals).duplicate_physical_files == 3
    assert coverage(totals).status == usage.UsageSourceStatus.OK


def test_the_fuller_copy_is_the_one_that_counts(codex):
    path = put(codex, 1, events=2)
    short = path.read_bytes()
    _write(path, session(1, events=5))
    pack(path, keep=True, data=short)
    assert scan(codex).codex_tokens == 500


def test_a_session_that_grew_before_it_was_packed_is_continued(codex, reads):
    path = put(codex, 1, events=2)
    assert scan(codex).codex_tokens == 200
    read = path.stat().st_size
    _write(path, session(1, events=5))
    packed = pack(path)
    reads.clear()
    assert scan(codex).codex_tokens == 500
    assert reads == [(packed.name, read)]


def test_a_session_unpacked_to_go_on_is_continued(codex, reads):
    path = put(codex, 1, events=2)
    data = path.read_bytes()
    packed = pack(path)
    assert scan(codex).codex_tokens == 200
    packed.unlink()
    path.write_bytes(data)
    reads.clear()
    assert scan(codex).codex_tokens == 200
    assert reads == []
    _write(path, session(1, events=3))
    assert scan(codex).codex_tokens == 300
    assert reads == [(path.name, len(data))]


def test_a_plain_file_changed_while_it_moved_is_read_again(codex):
    path = put(codex, 1, step=100)
    assert scan(codex).codex_tokens == 200
    changed = path.read_text().replace(": 100,", ": 900,").replace(": 200,", ": 950,")
    assert len(changed) == path.stat().st_size and changed != path.read_text()
    path.unlink()
    codex.archived.mkdir()
    (codex.archived / path.name).write_text(changed)
    assert scan(codex).codex_tokens != 200


@pytest.mark.parametrize("damage", ["cut", "flipped", "no_size", "too_long", "two_frames", "not_zstd"])
def test_a_packed_file_that_cannot_be_read_is_reported_not_guessed(codex, reads, damage):
    put(codex, 1)
    path = put(codex, 2, events=400)
    data = path.read_bytes()
    packed = pack(path)
    whole = packed.read_bytes()
    if damage == "cut":
        packed.write_bytes(whole[:-20])
    elif damage == "flipped":
        packed.write_bytes(whole[: len(whole) // 2] + bytes(40) + whole[len(whole) // 2 + 40:])
    elif damage == "no_size":
        writer = zstd.ZstdCompressor()
        packed.write_bytes(writer.compress(data) + writer.flush())
    elif damage == "too_long":
        packed.write_bytes(whole + b"more")
    elif damage == "two_frames":
        packed.write_bytes(whole + zstd.compress(data))
    else:
        packed.write_bytes(b"not a packed file")
    totals = scan(codex)
    assert totals.codex_tokens == 200
    assert coverage(totals).unreadable_files == 1
    assert coverage(totals).status == usage.UsageSourceStatus.PARTIAL
    # Known to be damaged: not unpacked again until the file changes.
    reads.clear()
    assert coverage(scan(codex)).unreadable_files == 1
    assert reads == []
    packed.write_bytes(whole)
    totals = scan(codex)
    assert totals.codex_tokens == 200 + 40_000
    assert coverage(totals).status == usage.UsageSourceStatus.OK


def test_damage_after_the_read_keeps_what_was_counted(codex):
    path = put(codex, 1)
    assert scan(codex).codex_tokens == 200
    pack(path).write_bytes(b"not a packed file")
    totals = scan(codex)
    assert totals.codex_tokens == 200
    assert coverage(totals).unreadable_files == 1


def test_a_command_that_only_mentions_usage_is_not_a_bad_line(codex):
    # One such line in one old session would otherwise mark all of Codex as
    # partial and make every chart start over.
    path = put(codex, 1)
    command = {"type": "event_msg", "timestamp": "2026-12-01T10:05:00Z", "payload": {
        "type": "item_completed", "item": {"type": "command", "command": ["search", "token_count"]}}}
    _write(path, [*session(1), command])
    totals = scan(codex)
    assert totals.codex_tokens == 200
    assert coverage(totals).status == usage.UsageSourceStatus.OK


def test_a_packed_file_over_the_size_limit_is_left_out_and_named(codex, monkeypatch, reads):
    put(codex, 1)
    pack(put(codex, 2, events=400))
    monkeypatch.setattr(usage, "USAGE_FILE_SANITY_BYTES", 10_000)
    totals = scan(codex)
    assert totals.codex_tokens == 200
    assert coverage(totals).oversized_files == 1
    assert [name for name, _ in reads] == [name_of(1)]


def test_unpacking_holds_little_and_reads_a_long_session_once(codex, monkeypatch):
    # Several bites, because one bite holds at most about 50,000 lines.
    monkeypatch.setattr(token_history_index, "PARSE_CHECK_LIMIT", 2)
    path = pack(put(codex, 1, events=6000, step=1))
    size = codex_rollouts.unpacked_size(path)
    produced = []
    real = codex_rollouts._Unpacked.readinto

    def count(self, buffer):
        got = real(self, buffer)
        produced.append(got)
        return got

    monkeypatch.setattr(codex_rollouts._Unpacked, "readinto", count)
    assert scan(codex).codex_tokens == 6000
    assert sum(produced) == size
    assert max(produced) <= usage._READ_BUFFER_BYTES


def test_more_files_than_the_limit_are_named_and_keep_what_they_counted(codex, monkeypatch):
    for n in range(4):
        path = put(codex, n)
        os.utime(path, (1_797_000_000 + n, 1_797_000_000 + n))
    monkeypatch.setattr(token_history_index, "HISTORY_MAX_FILES", 4)
    assert scan(codex).codex_tokens == 800
    newest = put(codex, 9)
    os.utime(newest, (1_797_000_100, 1_797_000_100))
    totals = scan(codex)
    assert totals.codex_tokens == 1000
    assert coverage(totals).truncated_files == 1
    assert coverage(totals).status == usage.UsageSourceStatus.PARTIAL


def test_a_file_that_moves_during_the_walk_is_not_taken_for_deleted(codex, monkeypatch):
    put(codex, 1)
    path = archive(codex, put(codex, 2))
    assert scan(codex).codex_tokens == 400
    walk = usage._discover_usage_files
    moved = []

    def moving(root, *arguments, **options):
        # Codex brings a session back after its folder has been walked.
        if root == codex.archived and not moved:
            moved.append(path.rename(codex.sessions / path.name))
        return walk(root, *arguments, **options)

    monkeypatch.setattr(usage, "_discover_usage_files", moving)
    assert scan(codex).codex_tokens == 400
    assert moved
    assert scan(codex).codex_tokens == 400


def test_a_deleted_session_still_leaves(codex):
    put(codex, 1)
    path = pack(put(codex, 2), to=codex.archived)
    assert scan(codex).codex_tokens == 400
    path.unlink()
    assert scan(codex).codex_tokens == 200


def test_history_saved_by_0_16_2_is_kept_without_reading_it_again(codex, reads):
    for n in range(4):
        put(codex, n)
    scan(codex)
    db = codex.index._connect()
    for ident, key, ordering in db.execute("SELECT id,key,ordering FROM files").fetchall():
        inode = os.stat(ordering.split(":", 2)[2]).st_ino
        root = key[: -len(codex_rollouts.session_name(name_of(0)))]
        db.execute("UPDATE files SET key=? WHERE id=?", (f"{root}{inode}", ident))
    db.commit()
    codex.index.close()
    codex.index = TokenHistoryIndex(codex.path)
    pack(next(codex.sessions.rglob(name_of(0))))
    archive(codex, next(codex.sessions.rglob(name_of(1))))
    reads.clear()
    assert scan(codex).codex_tokens == 800
    assert reads == []


def test_nothing_under_the_codex_home_is_written(codex):
    pack(put(codex, 1))
    pack(put(codex, 2), to=codex.archived)
    put(codex, 3)

    def look():
        return {str(p): (p.stat().st_mtime_ns, p.stat().st_ctime_ns, p.stat().st_size) for p in codex.home.rglob("*")}

    before = look()
    scan(codex)
    scan(codex)
    assert look() == before


def test_a_packed_file_goes_to_the_background_reader(codex):
    # The daemon itself never unpacks: it hands the file to its low-priority
    # child, or knows the session already.
    index = Index(codex.path, background_build=True)
    try:
        put(codex, 1)
        codex.index.scan(codex.roots)
        codex.index.close()
        pack(put(codex, 2))
        with pytest.raises(token_history_index._RebuildRequired):
            index._incremental_pass(codex.roots)
    finally:
        index.close()


@pytest.mark.parametrize(("name", "expected"), [
    (name_of(7), name_of(7)[:-6]),
    (name_of(7) + ".zst", name_of(7)[:-6]),
    (name_of(7)[:-6] + "_00000000-0000-7000-8000-000000000001.jsonl", name_of(7)[:-6] + "_00000000-0000-7000-8000-000000000001"),
    ("notes.jsonl", None),
    ("rollout-notes.jsonl", None),
    (name_of(7) + ".zst.tmp", None),
])
def test_only_a_rollout_name_names_a_session(name, expected):
    assert codex_rollouts.session_name(name) == expected


def test_the_chart_names_an_agent_whose_files_were_left_out(codex):
    from jrbar import usage_graph_worker as worker

    left_out = usage._CoverageState("codex", root_present=True, root_walked=True, files_read=1, truncated_files=3)
    assert worker._leaves_files_out(left_out.finalize())
    odd_line = usage._CoverageState("codex", root_present=True, root_walked=True, files_read=1, malformed_lines=1)
    assert not worker._leaves_files_out(odd_line.finalize())


def test_the_chart_notices_a_packed_or_archived_session(codex, monkeypatch):
    from jrbar import usage_graph_worker as worker

    path = put(codex, 1)
    monkeypatch.setattr(worker, "home_scan_roots", lambda _names: codex.roots)
    snapshot = SimpleNamespace(usage_graph_providers=("codex",))
    seen = [worker._native_corpus_fingerprint(snapshot)]
    packed = pack(path)
    seen.append(worker._native_corpus_fingerprint(snapshot))
    codex.archived.mkdir()
    packed.rename(codex.archived / packed.name)
    seen.append(worker._native_corpus_fingerprint(snapshot))
    pack(put(codex, 2), to=codex.archived)
    seen.append(worker._native_corpus_fingerprint(snapshot))
    assert all(found["codex"]["complete"] for found in seen)
    assert len({repr(found) for found in seen}) == 4


def cut(path, at):
    data = path.read_bytes()
    path.write_bytes(data[: int(len(data) * at)])


def test_damage_far_into_a_long_session_ends_the_reading(codex, monkeypatch, reads):
    monkeypatch.setattr(token_history_index, "PARSE_CHECK_LIMIT", 2)
    put(codex, 1)
    cut(pack(put(codex, 2, events=6000)), at=0.9)
    real = codex_rollouts.unpacked_size
    looked = []

    def look(path):
        looked.append(path)
        assert len(looked) < 20, "the same file is read for ever"
        return real(path)

    monkeypatch.setattr(codex_rollouts, "unpacked_size", look)
    totals = scan(codex)
    assert coverage(totals).unreadable_files == 1
    assert coverage(totals).pending_files == 0
    assert totals.codex_tokens >= 200
    reads.clear()
    assert scan(codex).codex_tokens == totals.codex_tokens
    assert reads == []


def test_damage_in_the_part_already_read_keeps_what_was_counted(codex, monkeypatch):
    path = put(codex, 1, events=6000)
    assert scan(codex).codex_tokens == 600_000
    _write(path, session(1, events=6500))
    cut(pack(path), at=0.4)
    monkeypatch.setattr(token_history_index, "PARSE_CHECK_LIMIT", 2)
    totals = scan(codex)
    assert totals.codex_tokens == 600_000
    assert coverage(totals).unreadable_files == 1


def test_one_failed_read_does_not_mark_a_good_file_as_damaged(codex, monkeypatch):
    put(codex, 1)
    pack(put(codex, 2))
    opened = codex_rollouts.RolloutReader.open
    monkeypatch.setattr(codex_rollouts.RolloutReader, "open", lambda *_arguments: None)
    assert coverage(scan(codex)).unreadable_files == 1
    monkeypatch.setattr(codex_rollouts.RolloutReader, "open", opened)
    totals = scan(codex)
    assert totals.codex_tokens == 400
    assert coverage(totals).status == usage.UsageSourceStatus.OK


@pytest.mark.parametrize("bites", [1, 3])
def test_a_rebuild_keeps_what_a_now_damaged_session_had_counted(codex, monkeypatch, bites):
    from tests.test_token_history_rebuild import as_version_7

    put(codex, 1)
    path = put(codex, 2, events=6000)
    assert scan(codex).codex_tokens == 600_200
    codex.index.close()
    as_version_7(codex.path)
    if bites > 1:
        monkeypatch.setattr(token_history_index, "PARSE_CHECK_LIMIT", 2)
    cut(pack(path), at=0.9)
    codex.index = TokenHistoryIndex(codex.path)
    for _ in range(3):
        totals = scan(codex)
        assert totals.codex_tokens == 600_200
        assert coverage(totals).unreadable_files == 1


@pytest.mark.parametrize("change", ["pack", "archive", "both", "back"])
def test_a_session_past_the_limit_keeps_its_count_when_codex_moves_it(codex, monkeypatch, change):
    paths = [put(codex, n) for n in range(4)]
    if change == "back":
        paths[0] = archive(codex, paths[0])
    for n, path in enumerate(paths):
        os.utime(path, (1_797_000_000 + n, 1_797_000_000 + n))
    # One limit for each folder, so the oldest is the one left out.
    monkeypatch.setattr(token_history_index, "HISTORY_MAX_FILES", 4)
    assert scan(codex).codex_tokens == 800
    monkeypatch.setattr(token_history_index, "HISTORY_MAX_FILES", 2)
    old = paths[0]
    if change in {"pack", "both"}:
        old = pack(old)
    if change in {"archive", "both"}:
        for n in (7, 8):
            other = archive(codex, put(codex, n))
            os.utime(other, (1_797_000_200, 1_797_000_200))
        old.rename(codex.archived / old.name)
    if change == "back":
        old.rename(codex.sessions / "2026" / "12" / "01" / old.name)
    assert scan(codex).codex_tokens == (1200 if change in {"archive", "both"} else 800)


def test_two_old_rows_for_one_file_do_not_stop_the_scan(codex):
    put(codex, 1)
    scan(codex)
    db = codex.index._connect()
    key, root, ordering = db.execute("SELECT key,root,ordering FROM files").fetchone()
    prefix = key[: key.index(":rollout-") + 1]
    for number in (1, 2):
        db.execute("INSERT INTO files(key,provider,root,ordering) VALUES (?,'codex',?,?)", (f"{prefix}{number}:77", root, ordering))
    db.execute("DELETE FROM files WHERE key=?", (key,))
    db.commit()
    codex.index.close()
    codex.index = TokenHistoryIndex(codex.path)
    assert scan(codex).codex_tokens == 200
    assert codex.index.error is None


def test_a_read_error_that_comes_back_ends_the_pass(codex, monkeypatch, reads):
    monkeypatch.setattr(token_history_index, "PARSE_CHECK_LIMIT", 2)
    put(codex, 1)
    pack(put(codex, 2, events=6000))
    real = codex_rollouts._Unpacked._unpack

    def failing(self, limit):
        assert len(reads) < 20, "the same file is read for ever"
        if self._made > 900_000:
            raise OSError("the disk did not answer")
        return real(self, limit)

    monkeypatch.setattr(codex_rollouts._Unpacked, "_unpack", failing)
    assert coverage(scan(codex)).unreadable_files == 1
    monkeypatch.setattr(codex_rollouts._Unpacked, "_unpack", real)
    totals = scan(codex)
    assert totals.codex_tokens == 600_200
    assert coverage(totals).status == usage.UsageSourceStatus.OK


def old_layout(codex):
    from tests.test_token_history_rebuild import as_version_7

    codex.index.close()
    as_version_7(codex.path)
    codex.index = TokenHistoryIndex(codex.path)


def test_a_rebuild_that_was_cut_off_keeps_the_count_of_a_file_that_then_broke(codex, monkeypatch):
    put(codex, 1)
    path = put(codex, 2, events=6000)
    assert scan(codex).codex_tokens == 600_200
    old_layout(codex)
    packed = pack(path)
    monkeypatch.setattr(token_history_index, "PARSE_CHECK_LIMIT", 2)
    monkeypatch.setattr(token_history_index, "SAVE_ROWS", 1)
    look = codex_rollouts.unpacked_size
    bites = []

    def killed(place):
        bites.append(place)
        if len(bites) == 2:
            raise KeyboardInterrupt
        return look(place)

    monkeypatch.setattr(codex_rollouts, "unpacked_size", killed)
    with pytest.raises(KeyboardInterrupt):
        scan(codex)
    monkeypatch.setattr(codex_rollouts, "unpacked_size", look)
    codex.index.close()
    packed.write_bytes(b"")
    codex.index = TokenHistoryIndex(codex.path)
    for _ in range(3):
        assert scan(codex).codex_tokens == 600_200


def test_a_session_repaired_after_a_rebuild_can_still_be_deleted(codex):
    put(codex, 1)
    path = put(codex, 2, events=600)
    assert scan(codex).codex_tokens == 60_200
    old_layout(codex)
    packed = pack(path)
    good = packed.read_bytes()
    cut(packed, at=0.9)
    assert scan(codex).codex_tokens == 60_200
    packed.write_bytes(good)
    assert scan(codex).codex_tokens == 60_200
    packed.unlink()
    assert scan(codex).codex_tokens == 200
