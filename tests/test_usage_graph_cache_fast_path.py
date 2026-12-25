"""Regression tests for usage graph caching, over-cap saving, and parent-side hits."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from jrbar import (
    model_pricing,
    token_history_index,
    usage_graph_worker,
    usage_index_worker,
    usage_stats,
)
from jrbar import settings as settings_module
from jrbar.t3_compat import T3ReadOnlyPolicy


def _write_claude_transcript(
    path: Path, session_id: str, msg_id: str, *, tokens: int = 100, stamp: datetime | None = None
) -> None:
    when = datetime.now(timezone.utc) if stamp is None else stamp
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "type": "assistant",
        "timestamp": when.isoformat(),
        "sessionId": session_id,
        "cwd": "/synthetic/project",
        "message": {
            "id": msg_id,
            "role": "assistant",
            "stop_reason": "end_turn",
            "model": "claude-sonnet-4-5",
            "usage": {"input_tokens": tokens, "output_tokens": 20},
        },
    }
    path.write_text(json.dumps(row, separators=(",", ":")) + "\n", encoding="utf-8")


@pytest.fixture
def isolated_env(monkeypatch, tmp_path):
    for var in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_DATA_HOME", "JRBAR_USAGE_INDEX_IN_PROCESS"):
        monkeypatch.delenv(var, raising=False)
    home = tmp_path / "home"
    state = tmp_path / "state"
    config = tmp_path / "config"
    home.mkdir()
    state.mkdir()
    config.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setattr(
        settings_module,
        "default_settings_path",
        lambda _home=None: config / "jrbar" / "settings.json",
    )
    monkeypatch.setattr(token_history_index, "_ENABLED", True)
    model_pricing.OVERRIDES.pin(None)
    token_history_index._INDEXES.clear()
    yield home, state, config
    model_pricing.OVERRIDES.pin(None)
    for index in list(token_history_index._INDEXES.values()):
        index.close()
    token_history_index._INDEXES.clear()


def _settings(providers=("claude",), *, days=30, metric="tokens", extra_homes=None):
    return SimpleNamespace(
        token_history_enabled=True,
        usage_graph_days=days,
        usage_display_mode=metric,
        usage_graph_providers=tuple(providers),
        provider_extra_homes=extra_homes or {},
    )


def _total_tokens(document: dict, provider_id: str) -> int:
    for series in document["graph"]["series"]:
        if series["provider_id"] == provider_id:
            return int(sum(series["values"]))
    return 0


def test_truncated_corpus_saves_cache_keeps_partial_and_skips_child_on_repeat(isolated_env, monkeypatch):
    home, state, _config = isolated_env
    projects = home / ".claude" / "projects" / "synth"
    now = datetime.now(timezone.utc)
    for idx in range(5):
        path = projects / f"session-{idx}.jsonl"
        _write_claude_transcript(path, f"s-{idx}", f"m-{idx}", tokens=100, stamp=now - timedelta(minutes=idx))
        ts = (now - timedelta(minutes=idx)).timestamp()
        os.utime(path, (ts, ts))

    # Lower the inventory cap in-process and verify truncated_files > 0 is settled
    # (cached on repeat) while still reported as PARTIAL to the person.
    monkeypatch.setattr(token_history_index, "worker_parent_pid", os.getppid())
    monkeypatch.setattr(usage_stats, "USAGE_INVENTORY_MAX_FILES", 3)
    real_provider_inventory = usage_stats._provider_inventory

    def capped_inventory(provider_id, root, *, max_files=3, **kwargs):
        return real_provider_inventory(provider_id, root, max_files=min(max_files, 3), **kwargs)

    monkeypatch.setattr(usage_stats, "_provider_inventory", capped_inventory)

    settings = _settings(("claude",))
    builds = []
    real_build = usage_graph_worker._build_payload

    def counted_build(*args, **kwargs):
        builds.append(1)
        return real_build(*args, **kwargs)

    monkeypatch.setattr(usage_graph_worker, "_build_payload", counted_build)

    first = usage_graph_worker.usage_graph_document(settings, indexed_only=True)
    assert "Partial local history: Claude" in first["summary"]
    assert _total_tokens(first, "claude") == 360  # 3 kept files * (100 in + 20 out)
    assert (state / "jrbar" / "usage-graph-doc-cache.json").is_file()

    second = usage_graph_worker.usage_graph_document(settings, indexed_only=True)
    assert second == first
    assert len(builds) == 1

    # Parent-side graph_document serves the cached answer without spawning a child.
    monkeypatch.setattr(
        usage_index_worker,
        "_worker_attempt",
        lambda *_a, **_k: pytest.fail("unchanged repeat should not spawn usage-index child"),
    )
    via_worker = usage_index_worker.graph_document(
        settings, days=30, metric="tokens", provider_ids=("claude",), t3_policy=None
    )
    assert via_worker == first
    assert "Partial local history: Claude" in via_worker["summary"]


@pytest.mark.parametrize(
    "fields",
    [
        {"unreadable_files": 1},
        {"malformed_lines": 1},
        {"pending_files": 1},
        {"oversized_files": 1},
        {"walk_failed": True},
        {"root_walked": False},
    ],
)
def test_truncated_plus_real_failure_still_retries(fields):
    base = {
        "provider_id": "claude",
        "status": usage_stats.UsageSourceStatus.PARTIAL,
        "root_present": True,
        "root_walked": True,
        "files_discovered": 10,
        "files_read": 5,
        "cache_hits": 0,
        "malformed_lines": 0,
        "unreadable_files": 0,
        "skipped_symlinks": 0,
        "duplicate_physical_files": 0,
        "oversized_files": 0,
        "truncated_files": 5,
        "pending_files": 0,
        "walk_failed": False,
    }
    settled = usage_stats.UsageSourceCoverage(**base)
    assert usage_graph_worker._coverage_retry_required(settled) is False

    failing = usage_stats.UsageSourceCoverage(**{**base, **fields})
    assert usage_graph_worker._coverage_retry_required(failing) is True


def test_graph_document_skips_child_when_unchanged_and_detects_append_replace_delete_new_file_and_new_root(
    isolated_env, monkeypatch
):
    home, _state, _config = isolated_env
    projects = home / ".claude" / "projects" / "synth"
    first_file = projects / "session-a.jsonl"
    now = datetime.now(timezone.utc)
    _write_claude_transcript(first_file, "s-a", "m-a1", tokens=100, stamp=now)

    spawns = []
    real_attempt = usage_index_worker._worker_attempt

    def counting_attempt(*args, **kwargs):
        spawns.append(1)
        return real_attempt(*args, **kwargs)

    monkeypatch.setattr(usage_index_worker, "_worker_attempt", counting_attempt)

    settings = _settings(("claude",))
    opts = {"days": 30, "metric": "tokens", "provider_ids": ("claude",), "t3_policy": None}

    # 1. First run spawns child and saves cache.
    doc1 = usage_index_worker.graph_document(settings, **opts)
    assert len(spawns) == 1
    assert _total_tokens(doc1, "claude") == 120

    # 2. Unchanged repeat does NOT spawn child and returns exact same answer.
    doc2 = usage_index_worker.graph_document(settings, **opts)
    assert len(spawns) == 1
    assert doc2 == doc1

    # 3. Append invalidates cache and reflects new tokens.
    extra_row = {
        "type": "assistant",
        "timestamp": (now + timedelta(seconds=5)).isoformat(),
        "sessionId": "s-a",
        "cwd": "/synthetic/project",
        "message": {
            "id": "m-a2",
            "role": "assistant",
            "stop_reason": "end_turn",
            "model": "claude-sonnet-4-5",
            "usage": {"input_tokens": 200, "output_tokens": 30},
        },
    }
    with first_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(extra_row, separators=(",", ":")) + "\n")
    doc_append = usage_index_worker.graph_document(settings, **opts)
    assert len(spawns) == 2
    assert _total_tokens(doc_append, "claude") == 350

    # 4. Same-size replacement (same byte length) invalidates cache and updates tokens.
    original_text = first_file.read_text(encoding="utf-8")
    replaced_text = original_text.replace('"input_tokens":200', '"input_tokens":500')
    assert len(replaced_text.encode("utf-8")) == len(original_text.encode("utf-8"))
    temp_file = first_file.with_suffix(".tmp")
    temp_file.write_text(replaced_text, encoding="utf-8")
    os.replace(temp_file, first_file)
    doc_replace = usage_index_worker.graph_document(settings, **opts)
    assert len(spawns) == 3
    assert _total_tokens(doc_replace, "claude") == 650

    # 5. New file invalidates cache and adds its tokens.
    second_file = projects / "session-b.jsonl"
    _write_claude_transcript(second_file, "s-b", "m-b1", tokens=300, stamp=now)
    doc_new = usage_index_worker.graph_document(settings, **opts)
    assert len(spawns) == 4
    assert _total_tokens(doc_new, "claude") == 970

    # 6. Deleting a file invalidates cache and drops its tokens.
    second_file.unlink()
    doc_del = usage_index_worker.graph_document(settings, **opts)
    assert len(spawns) == 5
    assert _total_tokens(doc_del, "claude") == 650

    # 7. Adding a new root via provider_extra_homes invalidates cache and includes it.
    extra_home = home / "claude-extra"
    _write_claude_transcript(extra_home / "projects" / "extra" / "session-e.jsonl", "s-e", "m-e1", tokens=400, stamp=now)
    settings_extra = _settings(("claude",), extra_homes={"claude": (str(extra_home),)})
    doc_extra = usage_index_worker.graph_document(settings_extra, **opts)
    assert len(spawns) == 6
    assert _total_tokens(doc_extra, "claude") == 1070

    # 8. Unchanged repeat with extra root hits cache without spawning.
    doc_extra_2 = usage_index_worker.graph_document(settings_extra, **opts)
    assert len(spawns) == 6
    assert doc_extra_2 == doc_extra

    # 9. A previously missing root appearing later (e.g. ~/.codex/sessions) invalidates cache.
    both_settings = _settings(("claude", "codex"))
    both_opts = {"days": 30, "metric": "tokens", "provider_ids": ("claude", "codex"), "t3_policy": None}
    doc_before_codex = usage_index_worker.graph_document(both_settings, **both_opts)
    assert _total_tokens(doc_before_codex, "codex") == 0
    assert len(spawns) == 7
    codex_file = home / ".codex" / "sessions" / "2026" / "12" / "25" / "rollout.jsonl"
    codex_file.parent.mkdir(parents=True, exist_ok=True)
    codex_rows = [
        {"type": "session_meta", "timestamp": now.isoformat(), "payload": {"id": "codex-1", "timestamp": now.isoformat()}},
        {"type": "turn_context", "payload": {"model": "gpt-5.6-sol"}},
        {
            "type": "event_msg",
            "timestamp": (now + timedelta(seconds=1)).isoformat(),
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"input_tokens": 250, "output_tokens": 50},
                    "last_token_usage": {"input_tokens": 250, "output_tokens": 50},
                },
            },
        },
    ]
    codex_file.write_text("\n".join(json.dumps(r, separators=(",", ":")) for r in codex_rows) + "\n", encoding="utf-8")
    doc_after_codex = usage_index_worker.graph_document(both_settings, **both_opts)
    assert len(spawns) == 8
    assert _total_tokens(doc_after_codex, "codex") == 300


def test_cache_invalidates_on_day_timezone_pricing_and_settings_changes(isolated_env, monkeypatch):
    home, _state, config = isolated_env
    _write_claude_transcript(home / ".claude" / "projects" / "synth" / "a.jsonl", "s1", "m1", tokens=1_000_000)

    settings = _settings(("claude",), metric="cost")
    opts = {"days": 30, "metric": "cost", "provider_ids": ("claude",), "t3_policy": None}

    # Initial cost document saved.
    first = usage_index_worker.graph_document(settings, **opts)
    first_cost = sum(first["graph"]["series"][0]["values"])
    assert first_cost > 0

    # Changing pricing_overrides in settings.json invalidates immediately (no 30s wait) and changes cost.
    settings_file = config / "jrbar" / "settings.json"
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(
        json.dumps({"pricing_overrides": {"sonnet-4-5": {"input": 50.0, "output": 100.0}}}),
        encoding="utf-8",
    )
    repriced = usage_index_worker.graph_document(settings, **opts)
    repriced_cost = sum(repriced["graph"]["series"][0]["values"])
    assert repriced_cost > first_cost + 40.0

    # Next unchanged repeat with new price hits cache without spawning.
    monkeypatch.setattr(
        usage_index_worker,
        "_worker_attempt",
        lambda *_a, **_k: pytest.fail("unchanged repriced repeat should hit parent cache"),
    )
    assert usage_index_worker.graph_document(settings, **opts) == repriced

    # New day invalidates parent cache.
    class TomorrowDate(date):
        @classmethod
        def today(cls):
            return date.today() + timedelta(days=1)

    monkeypatch.setattr(usage_graph_worker, "date", TomorrowDate)
    assert usage_graph_worker.cached_usage_graph_document(settings, **opts) is None
    monkeypatch.setattr(usage_graph_worker, "date", date)

    # New timezone offset invalidates parent cache (even if tz abbreviation stays identical).
    orig_datetime = usage_graph_worker.datetime

    class ShiftedDatetime(datetime):
        def astimezone(self, tz=None):
            if tz is None:
                real_now = orig_datetime.now().astimezone()
                shifted_tz = timezone(real_now.utcoffset() + timedelta(hours=1), name=str(real_now.tzinfo))
                return real_now.replace(tzinfo=shifted_tz)
            return super().astimezone(tz)

    monkeypatch.setattr(usage_graph_worker, "datetime", ShiftedDatetime)
    assert usage_graph_worker.cached_usage_graph_document(settings, **opts) is None
    monkeypatch.setattr(usage_graph_worker, "datetime", orig_datetime)

    # Changed request setting (days=7) invalidates parent cache.
    assert usage_graph_worker.cached_usage_graph_document(
        settings, days=7, metric="cost", provider_ids=("claude",), t3_policy=None
    ) is None


def test_cache_invalidates_on_opencode_and_t3_changes(isolated_env):
    home, _state, _config = isolated_env
    oc_dir = home / ".local" / "share" / "opencode"
    oc_dir.mkdir(parents=True)
    oc_db = oc_dir / "opencode.db"
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    con = sqlite3.connect(oc_db)
    con.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, data TEXT)")
    con.execute(
        "INSERT INTO message VALUES ('m1', 's1', ?, ?)",
        (now_ms, json.dumps({"tokens": {"input": 500, "output": 100}, "model": "claude-sonnet-4-5"})),
    )
    con.commit()
    con.close()

    t3_dir = home / ".t3" / "userdata"
    t3_dir.mkdir(parents=True)
    t3_db = t3_dir / "statev2.sqlite"
    con = sqlite3.connect(t3_db)
    con.execute(
        "CREATE TABLE orchestration_v2_projection_provider_turns ("
        "provider_turn_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, provider_thread_id TEXT NOT NULL,"
        " node_id TEXT NOT NULL, run_attempt_id TEXT, ordinal INTEGER NOT NULL, status TEXT NOT NULL,"
        " started_at TEXT, completed_at TEXT, payload_json TEXT NOT NULL)"
    )
    iso_now = datetime.now(timezone.utc).isoformat()
    con.execute(
        "INSERT INTO orchestration_v2_projection_provider_turns VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            "t1", "th1", "pth1", "n1", "r1", 1, "completed", iso_now, iso_now,
            json.dumps({
                "turnTokenUsage": {"inputTokens": 300, "outputTokens": 50},
                "nativeTurnRef": {"driver": "codex"},
            }),
        ),
    )
    con.commit()
    con.close()

    policy = T3ReadOnlyPolicy(
        enabled=True,
        activity_statistics_enabled=True,
        base_dir=str(home / ".t3"),
        environment_id=None,
    )
    settings = _settings(("opencode", "codex"))
    opts = {"days": 30, "metric": "tokens", "provider_ids": ("opencode", "codex"), "t3_policy": policy}

    first = usage_index_worker.graph_document(settings, **opts)
    assert _total_tokens(first, "opencode") == 600
    assert _total_tokens(first, "codex") == 350

    # OpenCode DB update invalidates cache.
    con = sqlite3.connect(oc_db)
    con.execute(
        "INSERT INTO message VALUES ('m2', 's1', ?, ?)",
        (now_ms + 1000, json.dumps({"tokens": {"input": 400, "output": 0}, "model": "claude-sonnet-4-5"})),
    )
    con.commit()
    con.close()
    after_oc = usage_index_worker.graph_document(settings, **opts)
    assert _total_tokens(after_oc, "opencode") == 1000

    # T3 DB update invalidates cache.
    con = sqlite3.connect(t3_db)
    con.execute(
        "INSERT INTO orchestration_v2_projection_provider_turns VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            "t2", "th1", "pth1", "n1", "r1", 2, "completed", iso_now, iso_now,
            json.dumps({
                "turnTokenUsage": {"inputTokens": 200, "outputTokens": 50},
                "nativeTurnRef": {"driver": "codex"},
            }),
        ),
    )
    con.commit()
    con.close()
    after_t3 = usage_index_worker.graph_document(settings, **opts)
    assert _total_tokens(after_t3, "codex") == 600


@pytest.mark.parametrize(
    "corrupt_payload",
    [
        '{"v": 12, "entries": {"half',  # half-written JSON
        json.dumps({"v": 999, "entries": {}}),  # wrong cache version
        "[]",  # wrong root JSON type
        "wrong-shape",  # valid envelope with malformed cached document
    ],
)
def test_wrong_or_half_written_cache_file_rebuilds_cleanly(isolated_env, corrupt_payload):
    home, state, _config = isolated_env
    _write_claude_transcript(home / ".claude" / "projects" / "synth" / "a.jsonl", "s1", "m1", tokens=100)
    settings = _settings(("claude",))
    opts = {"days": 30, "metric": "tokens", "provider_ids": ("claude",), "t3_policy": None}

    cache_path = state / "jrbar" / "usage-graph-doc-cache.json"
    good = usage_index_worker.graph_document(settings, **opts)
    assert _total_tokens(good, "claude") == 120

    if corrupt_payload == "wrong-shape":
        stored = json.loads(cache_path.read_text(encoding="utf-8"))
        for entry in stored["entries"].values():
            entry["document"] = {"graph": "not-a-dict", "summary": 42}
        cache_path.write_text(json.dumps(stored), encoding="utf-8")
    else:
        cache_path.write_text(corrupt_payload, encoding="utf-8")

    assert usage_graph_worker.cached_usage_graph_document(settings, **opts) is None
    rebuilt = usage_index_worker.graph_document(settings, **opts)
    assert rebuilt == good


def test_a_move_between_zones_that_agree_today_still_rebuilds(isolated_env, monkeypatch):
    """Denver and Phoenix share an offset in winter and not in July, so a late
    July record belongs to another day after the move."""
    home, _state, _config = isolated_env
    _write_claude_transcript(home / ".claude" / "projects" / "synth" / "a.jsonl", "s1", "m1")
    settings = _settings(("claude",))
    opts = {"days": 365, "metric": "tokens", "provider_ids": ("claude",), "t3_policy": None}

    class WinterDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 15, 12, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(usage_graph_worker, "datetime", WinterDatetime)
    monkeypatch.setattr(token_history_index, "worker_parent_pid", os.getppid())
    try:
        monkeypatch.setenv("TZ", "America/Denver")
        time.tzset()
        denver = usage_graph_worker._usage_doc_cache_meta(usage_graph_worker._settings_snapshot(settings), None)
        assert usage_graph_worker.usage_graph_document(settings, **opts, indexed_only=True) is not None
        assert usage_graph_worker.cached_usage_graph_document(settings, **opts) is not None
        monkeypatch.setenv("TZ", "America/Phoenix")
        time.tzset()
        phoenix = usage_graph_worker._usage_doc_cache_meta(usage_graph_worker._settings_snapshot(settings), None)
        assert denver["tz_offsets"][0] == phoenix["tz_offsets"][0] == [0, -7 * 3600]
        assert denver["tz_offsets"] != phoenix["tz_offsets"]
        # "MST" is the winter name of both zones: only the offsets tell them apart.
        assert denver["tz"] == phoenix["tz"]
        assert usage_graph_worker.cached_usage_graph_document(settings, **opts) is None
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_a_folder_that_cannot_be_read_leaves_the_answer_to_the_worker(isolated_env):
    """The daemon's own look must not raise the folder's path at the client."""
    home, _state, _config = isolated_env
    _write_claude_transcript(home / ".claude" / "projects" / "synth" / "a.jsonl", "s1", "m1")
    locked = home / ".pi"
    locked.mkdir()
    settings = _settings(("claude",))
    locked.chmod(0)
    try:
        assert usage_graph_worker.cached_usage_graph_document(settings, t3_policy=None) is None
    finally:
        locked.chmod(0o755)


def test_a_same_size_edit_with_its_modified_time_put_back_is_noticed(isolated_env):
    home, _state, _config = isolated_env
    transcript = home / ".claude" / "projects" / "synth" / "a.jsonl"
    now = datetime.now(timezone.utc)
    _write_claude_transcript(transcript, "s1", "m1", tokens=100, stamp=now)
    settings = _settings(("claude",))
    opts = {"days": 30, "metric": "tokens", "provider_ids": ("claude",), "t3_policy": None}
    assert _total_tokens(usage_index_worker.graph_document(settings, **opts), "claude") == 120
    before = transcript.stat()

    _write_claude_transcript(transcript, "s1", "m1", tokens=900, stamp=now)
    os.utime(transcript, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = transcript.stat()
    assert (after.st_size, after.st_mtime_ns, after.st_ino) == (before.st_size, before.st_mtime_ns, before.st_ino)

    assert usage_graph_worker.cached_usage_graph_document(settings, **opts) is None
    assert _total_tokens(usage_index_worker.graph_document(settings, **opts), "claude") == 920


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
@pytest.mark.parametrize("locked_home", ["first", "second"])
def test_one_locked_folder_among_two_homes_stays_a_failure(isolated_env, tmp_path, monkeypatch, locked_home):
    """A long history in one home and a locked folder in the other: the length
    alone may be saved, the folder nobody could read may not."""
    home, _state, config = isolated_env
    monkeypatch.setattr(token_history_index, "worker_parent_pid", os.getppid())
    real_provider_inventory = usage_stats._provider_inventory
    monkeypatch.setattr(
        usage_stats,
        "_provider_inventory",
        lambda provider_id, root, **kwargs: real_provider_inventory(provider_id, root, **{**kwargs, "max_files": 1}),
    )
    first, other = home / ".claude", tmp_path / "second"
    for name in ("a", "b"):
        _write_claude_transcript(first / "projects" / "synth" / f"{name}.jsonl", name, name)
    for name in ("e", "f"):
        _write_claude_transcript(other / "projects" / "open" / f"{name}.jsonl", name, name)
    locked = (first if locked_home == "first" else other) / "projects" / "locked"
    _write_claude_transcript(locked / "d.jsonl", "d", "d")
    settings_file = config / "jrbar" / "settings.json"
    settings_file.parent.mkdir(parents=True)
    settings_file.write_text(json.dumps({"provider_extra_homes": {"claude": [str(other)]}}), encoding="utf-8")
    settings = _settings(("claude",))
    opts = {"days": 30, "metric": "tokens", "provider_ids": ("claude",), "t3_policy": None}
    locked.chmod(0)
    try:
        usage_graph_worker.usage_graph_document(settings, **opts, indexed_only=True)
        assert usage_graph_worker.cached_usage_graph_document(settings, **opts) is None
    finally:
        locked.chmod(0o755)
    # With the folder open again, only the long history is left, and that is saved.
    opened = usage_graph_worker.usage_graph_document(settings, **opts, indexed_only=True)
    # The newest file of each home, and the one the first pass had counted.
    assert _total_tokens(opened, "claude") == 360
    assert usage_graph_worker.cached_usage_graph_document(settings, **opts) is not None


@pytest.mark.parametrize("failed_first", [True, False])
def test_merging_homes_keeps_a_failed_walk(failed_first):
    def home(walk_failed):
        state = usage_stats._CoverageState(
            "claude", root_present=True, root_walked=True, walk_failed=walk_failed, truncated_files=1
        )
        return usage_stats.UsageTotals(source_coverage={"claude": state.finalize()})

    merged = usage_stats._merge_usage_totals((home(failed_first), home(not failed_first))).source_coverage["claude"]
    assert merged.walk_failed is True
    assert usage_graph_worker._coverage_retry_required(merged) is True


def test_a_folder_that_never_answers_does_not_hold_the_request(isolated_env, monkeypatch):
    settings = _settings()
    opts = {"days": 7, "metric": "tokens", "provider_ids": ("claude",), "t3_policy": None}
    answers, checks = threading.Event(), []

    def stuck(_settings, **_request):
        checks.append(threading.current_thread())
        assert answers.wait(30)
        return {"saved": True}

    monkeypatch.setattr(usage_graph_worker, "cached_usage_graph_document", stuck)
    monkeypatch.setattr(usage_index_worker, "SAVED_CHECK_SECONDS", 0.01)
    monkeypatch.setattr(usage_index_worker, "_run", lambda job, *_args, **_kwargs: {"worker": job["days"]})
    for _ in range(3):
        assert usage_index_worker.graph_document(settings, **opts) == {"worker": 7}
    assert len(checks) == 1, "one stuck check is enough"
    # The folder answers again, and so does the saved chart.
    answers.set()
    checks[0].join(30)
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", lambda _self: (_ for _ in ()).throw(RuntimeError("can't start new thread")))
        assert usage_index_worker.graph_document(settings, **opts) == {"worker": 7}
    monkeypatch.setattr(usage_index_worker, "SAVED_CHECK_SECONDS", 30)
    assert usage_index_worker.graph_document(settings, **opts) == {"saved": True}


@pytest.mark.parametrize("device", [-2, 2**31, 2**40, 2**64 - 1])
def test_any_device_number_can_be_part_of_the_check(tmp_path, monkeypatch, device):
    (tmp_path / "a.jsonl").write_text("{}\n")

    class Entry:
        name = "a.jsonl"

        def is_dir(self, **_kwargs):
            return False

        def stat(self, **_kwargs):
            real = (tmp_path / self.name).stat()
            fields = ("st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_mode")
            return SimpleNamespace(st_dev=device, **{field: getattr(real, field) for field in fields})

    monkeypatch.setattr(usage_graph_worker.os, "scandir", lambda _path: contextlib.nullcontext([Entry()]))
    found = usage_graph_worker._tree_fingerprint(tmp_path)
    assert (found["files"], found["complete"]) == (1, True)
