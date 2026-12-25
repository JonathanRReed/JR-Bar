"""Moved and extra Claude/Codex homes across session usage, timeline, compare and outcomes."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from jrbar import outcome_sessions, session_timeline, session_usage
from jrbar.core_runtime import (
    _build_dashboard_feed,
    _cmd_compare_sessions,
    _cmd_outcomes_report,
    _cmd_outcomes_review,
    _cmd_session_timeline,
    _cmd_session_usage,
)
from jrbar.outcome_runtime import OutcomeRuntime
from jrbar.outcome_sessions import SessionLookup, session_digest
from jrbar.provider_homes import scan_extra_homes
from jrbar.run_compare import compare_runs
from jrbar.session_timeline import find_transcript
from jrbar.session_usage import _MISS_TTL_SECONDS, session_usage_document


@pytest.fixture(autouse=True)
def _clean_caches():
    session_usage.reset_cache()
    with session_timeline._cache_lock:
        session_timeline._path_cache.clear()
        session_timeline._items_cache.clear()
    yield
    session_usage.reset_cache()
    with session_timeline._cache_lock:
        session_timeline._path_cache.clear()
        session_timeline._items_cache.clear()


def _write(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def _claude_rows(*, cwd: str = "/tmp/work", title: str = "Moved Claude title", out: int = 50) -> list[dict]:
    return [
        {
            "type": "user",
            "uuid": "u1",
            "cwd": cwd,
            "timestamp": "2026-09-13T10:00:00Z",
            "message": {"role": "user", "content": "check moved home"},
        },
        {
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "timestamp": "2026-09-13T10:00:05Z",
            "message": {
                "id": "msg_moved_1",
                "model": "claude-opus-4-5-20251101",
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "done"},
                    {
                        "type": "tool_use",
                        "id": "tu1",
                        "name": "Edit",
                        "input": {"file_path": f"{cwd}/app.py", "old_string": "a", "new_string": "b"},
                    },
                ],
                "usage": {
                    "input_tokens": 100,
                    "cache_read_input_tokens": 1000,
                    "cache_creation_input_tokens": 200,
                    "output_tokens": out,
                },
                "stop_reason": "end_turn",
            },
        },
        {"type": "custom-title", "customTitle": title},
    ]


def _codex_rows(sid: str, *, cwd: str = "/tmp/codex-work", out: int = 40) -> list[dict]:
    return [
        {"type": "session_meta", "timestamp": "2026-09-13T10:00:00Z", "payload": {"id": sid, "cwd": cwd}},
        {"type": "turn_context", "timestamp": "2026-09-13T10:00:00Z",
         "payload": {"type": "turn_context", "turn_id": "t1", "model": "gpt-5.6-sol", "cwd": cwd}},
        {"type": "response_item", "timestamp": "2026-09-13T10:00:01Z",
         "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}},
        {
            "type": "event_msg",
            "timestamp": "2026-09-13T10:00:05Z",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": out},
                    "last_token_usage": {"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": out},
                    "model_context_window": 258_400,
                },
            },
        },
    ]


def _save_extra_homes(monkeypatch, settings_path: Path, extras: dict[str, list[str]]) -> None:
    settings_path.write_text(json.dumps({"provider_extra_homes": extras}), encoding="utf-8")
    monkeypatch.setattr("jrbar.settings.default_settings_path", lambda home=None: settings_path)


def test_claude_config_dir_serves_usage_timeline_compare_and_outcomes(tmp_path, monkeypatch):
    sid = "10101010-2020-4030-8040-505050505050"
    home = tmp_path / "home"
    home.mkdir()
    moved = tmp_path / "claude-moved"
    transcript = _write(moved / "projects" / "-tmp-work" / f"{sid}.jsonl", _claude_rows())
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(moved))

    usage = session_usage_document([("claude:1", "claude", sid, "/tmp/work")])
    assert usage["gaps"] == {}
    assert usage["sessions"]["claude:1"]["processed_tokens"] == 1350
    assert usage["sessions"]["claude:1"]["estimated_cost_usd"] > 0

    timeline = session_timeline.session_timeline("claude", sid, cwd="/tmp/work")
    assert timeline["gaps"] == []
    assert timeline["source"]["file"] == str(transcript)
    assert timeline["total"] >= 3

    compared = compare_runs(
        row_a={"id": "claude:1", "provider": "claude", "cwd": "/tmp/work", "label": "A"},
        row_b={"id": "claude:2", "provider": "grok", "cwd": "/tmp/work", "label": "B"},
        status_a=SimpleNamespace(agent_id="claude:1", provider="claude", session_id=sid, cwd="/tmp/work"),
        status_b=SimpleNamespace(agent_id="claude:2", provider="grok", session_id=None, cwd="/tmp/work"),
        ledger_entries=[],
        id_a="claude:1",
        id_b="claude:2",
    )
    assert compared["a"]["activity"]["file"] == str(transcript)
    assert compared["a"]["artifacts"]["total"] == 1

    lookup = SessionLookup(tmp_path / "state")
    digest = session_digest(f"claude:session:{sid}")
    facts = lookup.find([digest])[digest]
    assert (facts.title, facts.folder, facts.project) == ("Moved Claude title", "/tmp/work", "work")


def test_codex_home_serves_usage_timeline_compare_and_outcomes(tmp_path, monkeypatch):
    sid = "20202020-3030-4040-8050-606060606060"
    home = tmp_path / "home"
    home.mkdir()
    moved = tmp_path / "codex-moved"
    transcript = _write(
        moved / "sessions" / "2026" / "09" / "13" / f"rollout-2026-09-13T10-00-00-{sid}.jsonl",
        _codex_rows(sid),
    )
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    monkeypatch.setenv("CODEX_HOME", str(moved))

    usage = session_usage_document([("codex:1", "codex", sid, "/tmp/codex-work")])
    assert usage["gaps"] == {}
    assert usage["sessions"]["codex:1"]["processed_tokens"] == 1040
    assert usage["sessions"]["codex:1"]["estimated_cost_usd"] is not None

    timeline = session_timeline.session_timeline("codex", sid)
    assert timeline["gaps"] == []
    assert timeline["source"]["file"] == str(transcript)
    assert timeline["total"] == 1

    lookup = SessionLookup(tmp_path / "state")
    digest = session_digest(f"codex:session:{sid}")
    facts = lookup.find([digest])[digest]
    assert (facts.folder, facts.project) == ("/tmp/codex-work", "codex-work")


def test_extra_homes_serve_usage_timeline_and_outcomes(tmp_path, monkeypatch):
    claude_sid = "30303030-4040-4050-8060-707070707070"
    codex_sid = "40404040-5050-4060-8070-808080808080"
    home = tmp_path / "home"
    home.mkdir()
    claude_extra = tmp_path / "claude-extra"
    codex_extra = tmp_path / "codex-extra"
    claude_file = _write(claude_extra / "projects" / "-tmp-work" / f"{claude_sid}.jsonl", _claude_rows(out=80))
    codex_file = _write(
        codex_extra / "sessions" / "2026" / "09" / "13" / f"rollout-{codex_sid}.jsonl",
        _codex_rows(codex_sid, out=90),
    )
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    _save_extra_homes(
        monkeypatch,
        tmp_path / "settings.json",
        {"claude": [str(claude_extra)], "codex": [str(codex_extra)]},
    )

    usage = session_usage_document([
        ("claude:e", "claude", claude_sid, "/tmp/work"),
        ("codex:e", "codex", codex_sid, "/tmp/codex-work"),
    ])
    assert usage["gaps"] == {}
    assert usage["sessions"]["claude:e"]["tokens"]["output"] == 80
    assert usage["sessions"]["claude:e"]["estimated_cost_usd"] > 0
    assert usage["sessions"]["codex:e"]["tokens"]["output"] == 90
    assert usage["sessions"]["codex:e"]["estimated_cost_usd"] is not None

    assert session_timeline.session_timeline("claude", claude_sid, cwd="/tmp/work")["source"]["file"] == str(claude_file)
    assert session_timeline.session_timeline("codex", codex_sid)["source"]["file"] == str(codex_file)

    lookup = SessionLookup(tmp_path / "state")
    c_digest = session_digest(f"claude:session:{claude_sid}")
    x_digest = session_digest(f"codex:session:{codex_sid}")
    found = lookup.find([c_digest, x_digest])
    assert found[c_digest].project == "work"
    assert found[x_digest].project == "codex-work"


def test_default_home_still_works_when_moved_home_is_set(tmp_path, monkeypatch):
    claude_sid = "50505050-1111-4222-8333-444444444444"
    codex_sid = "60606060-1111-4222-8333-444444444444"
    home = tmp_path / "home"
    claude_default = _write(home / ".claude" / "projects" / "-tmp-work" / f"{claude_sid}.jsonl", _claude_rows())
    codex_default = _write(
        home / ".codex" / "sessions" / "2026" / "09" / "13" / f"rollout-{codex_sid}.jsonl",
        _codex_rows(codex_sid),
    )
    moved_claude = tmp_path / "moved-claude"
    (moved_claude / "projects").mkdir(parents=True)
    moved_codex = tmp_path / "moved-codex"
    (moved_codex / "sessions").mkdir(parents=True)
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(moved_claude))
    monkeypatch.setenv("CODEX_HOME", str(moved_codex))

    assert find_transcript("claude", claude_sid, cwd="/tmp/work") == claude_default
    assert find_transcript("codex", codex_sid) == codex_default
    usage = session_usage_document([
        ("c", "claude", claude_sid, "/tmp/work"),
        ("x", "codex", codex_sid, None),
    ])
    assert set(usage["sessions"]) == {"c", "x"}
    assert usage["gaps"] == {}


def test_the_first_home_is_searched_completely_before_a_second_one_is_looked_at(tmp_path, monkeypatch):
    sid, moved_only = "70707070-1111-4222-8333-444444444444", "71717171-1111-4222-8333-444444444444"
    home, extra = tmp_path / "home", tmp_path / "extra"
    first = _write(home / ".claude" / "projects" / "-elsewhere" / f"{sid}.jsonl", _claude_rows())
    _write(extra / "projects" / "-tmp-work" / f"{sid}.jsonl", _claude_rows())
    second = _write(extra / "projects" / "-elsewhere" / f"{moved_only}.jsonl", _claude_rows())
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    _save_extra_homes(monkeypatch, tmp_path / "settings.json", {"claude": [str(extra)]})
    looked = []
    real = session_timeline.extra_scan_roots
    monkeypatch.setattr(session_timeline, "extra_scan_roots",
                        lambda provider, **options: looked.append(provider) or real(provider, **options))

    assert find_transcript("claude", sid, cwd="/tmp/work") == first
    assert looked == []
    assert find_transcript("claude", moved_only, cwd="/tmp/work") == second
    assert looked == ["claude"]


@pytest.mark.parametrize("unreadable", ["extra home", "named home", "folder around the named home"])
def test_a_home_that_cannot_be_read_does_not_fail_the_others(tmp_path, monkeypatch, unreadable):
    sid = "72727272-1111-4222-8333-444444444444"
    home, other = tmp_path / "home", tmp_path / "around" / "other"
    _write(home / ".claude" / "projects" / "-elsewhere" / f"{sid}.jsonl", _claude_rows())
    (other / "projects").mkdir(parents=True)
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    _save_extra_homes(monkeypatch, tmp_path / "settings.json", {"claude": [str(other)] if unreadable == "extra home" else []})
    if unreadable != "extra home":
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(other))
    closed = tmp_path / "around" if unreadable.startswith("folder") else other / "projects"
    closed.chmod(0)
    try:
        reply = session_usage_document([
            ("missing", "claude", "73737373-1111-4222-8333-444444444444", "/tmp/work"),
            ("here", "claude", sid, "/tmp/work"),
        ])
        digest = session_digest(f"claude:session:{sid}")
        assert SessionLookup(tmp_path / "state").find([digest])[digest].project == "work"
    finally:
        closed.chmod(0o700)
    assert set(reply["sessions"]) == {"here"}
    assert reply["gaps"] == {"missing": "transcript_not_found"}


def test_a_home_that_closes_after_its_session_was_found_does_not_fail_the_others(tmp_path, monkeypatch):
    here, away = "77777777-1111-4222-8333-444444444444", "78787878-1111-4222-8333-444444444444"
    home, extra = tmp_path / "home", tmp_path / "extra"
    _write(home / ".claude" / "projects" / "-tmp-work" / f"{here}.jsonl", _claude_rows())
    _write(extra / "projects" / "-tmp-work" / f"{away}.jsonl", _claude_rows())
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    _save_extra_homes(monkeypatch, tmp_path / "settings.json", {"claude": [str(extra)]})
    requests = [("away", "claude", away, "/tmp/work"), ("here", "claude", here, "/tmp/work")]
    assert set(session_usage_document(requests)["sessions"]) == {"away", "here"}
    assert session_timeline.session_timeline("claude", away, cwd="/tmp/work")["gaps"] == []

    extra.chmod(0)
    try:
        reply = session_usage_document(requests)
        timeline = session_timeline.session_timeline("claude", away, cwd="/tmp/work")
    finally:
        extra.chmod(0o700)
    assert set(reply["sessions"]) == {"here"}
    assert reply["gaps"] == {"away": "transcript_not_found"}
    assert timeline["gaps"] == ["transcript_not_found"]


def test_missing_sessions_and_a_slow_home_do_not_keep_a_first_home_session_out(tmp_path, monkeypatch):
    sid = "79797979-1111-4222-8333-444444444444"
    home, share = tmp_path / "home", tmp_path / "share"
    _write(home / ".claude" / "projects" / "-tmp-work" / f"{sid}.jsonl", _claude_rows())
    share.mkdir()
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    _save_extra_homes(monkeypatch, tmp_path / "settings.json", {"claude": [str(share)]})
    now = [100.0]
    real = session_timeline.extra_scan_roots

    def slow(provider, **options):
        now[0] += 30.0
        return real(provider, **options)

    monkeypatch.setattr(session_timeline, "extra_scan_roots", slow)
    monkeypatch.setattr(session_usage, "time", SimpleNamespace(monotonic=lambda: now[0]))
    requests = [(f"gone{index}", "claude", f"7a7a7a7{index}-1111-4222-8333-444444444444", "/tmp/work") for index in range(3)]
    requests.append(("here", "claude", sid, "/tmp/work"))
    for _ in range(3):
        session_usage_document(requests, clock=lambda: now[0])
        now[0] += 5.0
    assert set(session_usage_document(requests, clock=lambda: now[0])["sessions"]) == {"here"}


def test_outcomes_find_a_session_once_its_home_is_added_to_the_settings(tmp_path, monkeypatch):
    sid = "74747474-1111-4222-8333-444444444444"
    home, extra = tmp_path / "home", tmp_path / "extra"
    home.mkdir()
    _write(extra / "projects" / "-tmp-work" / f"{sid}.jsonl", _claude_rows())
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    settings_path = tmp_path / "settings.json"
    _save_extra_homes(monkeypatch, settings_path, {})
    lookup, digest = SessionLookup(tmp_path / "state"), session_digest(f"claude:session:{sid}")
    assert lookup.find([digest])[digest].project is None

    _save_extra_homes(monkeypatch, settings_path, {"claude": [str(extra)]})
    assert lookup.find([digest])[digest].project == "work"


def test_a_large_extra_home_leaves_room_for_both_first_homes(tmp_path, monkeypatch):
    codex_sid = "75757575-1111-4222-8333-444444444444"
    home, extra = tmp_path / "home", tmp_path / "extra"
    for index in range(4):
        _write(extra / "projects" / "-tmp-work" / f"7676767{index}-1111-4222-8333-444444444444.jsonl", _claude_rows())
    _write(home / ".codex" / "sessions" / "2026" / "09" / "13" / f"rollout-{codex_sid}.jsonl", _codex_rows(codex_sid))
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    monkeypatch.setattr(outcome_sessions, "MAX_TRANSCRIPTS", 3)
    _save_extra_homes(monkeypatch, tmp_path / "settings.json", {"claude": [str(extra)]})
    digest = session_digest(f"codex:session:{codex_sid}")
    assert SessionLookup(tmp_path / "state").find([digest])[digest].project == "codex-work"


def test_passed_home_ignores_environment_and_extra_homes(tmp_path, monkeypatch):
    claude_sid = "80808080-1111-4222-8333-444444444444"
    codex_sid = "81818181-1111-4222-8333-444444444444"
    moved_claude = tmp_path / "moved-claude"
    moved_codex = tmp_path / "moved-codex"
    extra_claude = tmp_path / "extra-claude"
    _write(moved_claude / "projects" / "-tmp-work" / f"{claude_sid}.jsonl", _claude_rows())
    _write(extra_claude / "projects" / "-tmp-work" / f"{claude_sid}.jsonl", _claude_rows())
    _write(moved_codex / "sessions" / "2026" / "09" / "13" / f"rollout-{codex_sid}.jsonl", _codex_rows(codex_sid))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(moved_claude))
    monkeypatch.setenv("CODEX_HOME", str(moved_codex))
    _save_extra_homes(monkeypatch, tmp_path / "settings.json", {"claude": [str(extra_claude)]})

    isolated = tmp_path / "isolated-home"
    isolated.mkdir()
    assert find_transcript("claude", claude_sid, cwd="/tmp/work", home=isolated) is None
    assert find_transcript("codex", codex_sid, home=isolated) is None
    usage = session_usage_document(
        [("c", "claude", claude_sid, "/tmp/work"), ("x", "codex", codex_sid, None)],
        home=isolated,
    )
    assert usage["gaps"] == {"c": "transcript_not_found", "x": "transcript_not_found"}
    assert list(outcome_sessions._transcripts(isolated)) == []


def test_miss_stays_cached_until_ttl_then_picks_up_changed_setting(tmp_path, monkeypatch):
    sid = "90909090-1111-4222-8333-444444444444"
    home = tmp_path / "home"
    home.mkdir()
    extra = tmp_path / "added-later"
    _write(extra / "projects" / "-tmp-work" / f"{sid}.jsonl", _claude_rows(out=77))
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    settings_path = tmp_path / "settings.json"
    _save_extra_homes(monkeypatch, settings_path, {})

    now = [100.0]
    monkeypatch.setattr(session_usage, "time", SimpleNamespace(monotonic=lambda: now[0]))
    searches = 0
    real_find = session_usage.find_transcript

    def counting_find(*args, **kwargs):
        nonlocal searches
        searches += 1
        return real_find(*args, **kwargs)

    monkeypatch.setattr(session_usage, "find_transcript", counting_find)

    first = session_usage_document([("a", "claude", sid, "/tmp/work")])
    assert first["gaps"] == {"a": "transcript_not_found"}
    assert searches == 1

    # Add the extra home to settings without restarting.
    _save_extra_homes(monkeypatch, settings_path, {"claude": [str(extra)]})

    # Still within miss TTL: cached miss stands, no extra search.
    now[0] = 100.0 + _MISS_TTL_SECONDS - 1.0
    second = session_usage_document([("a", "claude", sid, "/tmp/work")])
    assert second["gaps"] == {"a": "transcript_not_found"}
    assert searches == 1

    # Once TTL elapses, the next lookup sees the new setting and finds the file.
    now[0] = 100.0 + _MISS_TTL_SECONDS
    third = session_usage_document([("a", "claude", sid, "/tmp/work")])
    assert third["gaps"] == {}
    assert third["sessions"]["a"]["tokens"]["output"] == 77
    assert searches == 2


def test_without_moved_home_directory_listings_do_not_grow(tmp_path, monkeypatch):
    home = tmp_path / "home"
    claude_projects = home / ".claude" / "projects"
    (claude_projects / "-p1").mkdir(parents=True)
    codex_sessions = home / ".codex" / "sessions"
    (codex_sessions / "2026" / "09").mkdir(parents=True)
    monkeypatch.setattr("pathlib.Path.home", lambda: home)

    listings: list[str] = []
    for name in ("listdir", "scandir"):
        real = getattr(os, name)
        monkeypatch.setattr(os, name, lambda path=".", real=real: (listings.append(str(path)), real(path))[1])

    missing_claude = "a1a1a1a1-1111-4222-8333-444444444444"
    assert find_transcript("claude", missing_claude, cwd="/tmp/missing") is None
    assert listings == [str(claude_projects)]

    listings.clear()
    rglobs: list[Path] = []
    real_rglob = Path.rglob

    def counting_rglob(self, pattern):
        rglobs.append(self)
        return real_rglob(self, pattern)

    monkeypatch.setattr(Path, "rglob", counting_rglob)
    missing_codex = "a2a2a2a2-1111-4222-8333-444444444444"
    assert find_transcript("codex", missing_codex) is None
    assert rglobs == [codex_sessions]

    # A missing default home is no error.
    empty_home = tmp_path / "empty"
    empty_home.mkdir()
    monkeypatch.setattr("pathlib.Path.home", lambda: empty_home)
    assert find_transcript("claude", missing_claude) is None
    assert find_transcript("codex", missing_codex) is None


def test_commands_search_the_extra_homes_without_reading_the_settings_file(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr("pathlib.Path.home", lambda: home)

    from jrbar import settings as settings_mod

    loads = 0
    real_load = settings_mod.load_settings

    def counting_load(*args, **kwargs):
        nonlocal loads
        loads += 1
        return real_load(*args, **kwargs)

    monkeypatch.setattr(settings_mod, "load_settings", counting_load)

    mem_extra = tmp_path / "mem-extra"
    mem_sid = "c0c0c0c0-1111-4222-8333-444444444444"
    _write(mem_extra / "projects" / "-tmp-work" / f"{mem_sid}.jsonl", _claude_rows(out=65))
    status = SimpleNamespace(agent_id="claude:m", provider="claude", session_id=mem_sid, cwd="/tmp/work",
                             is_subagent=False, started_at=None, stale=False, tool_name=None)
    controller = SimpleNamespace(
        settings=SimpleNamespace(provider_extra_homes={"claude": [str(mem_extra)], "codex": []}),
        last_snapshot=SimpleNamespace(statuses=[status], stale_statuses=[]),
        provider_usage_state=None,
    )
    cmd_usage = _cmd_session_usage(controller, {"ids": ["claude:m"]})
    assert cmd_usage["sessions"]["claude:m"]["tokens"]["output"] == 65
    assert loads == 0

    with session_timeline._cache_lock:
        session_timeline._path_cache.clear()
    cmd_tl = _cmd_session_timeline(controller, {"id": "claude:m"})
    assert cmd_tl["gaps"] == []
    assert loads == 0

    with session_timeline._cache_lock:
        session_timeline._path_cache.clear()
    other = SimpleNamespace(agent_id="grok:1", provider="grok", session_id=None, cwd="/tmp/work", stale=False)
    compare_controller = SimpleNamespace(
        settings=controller.settings,
        last_snapshot=SimpleNamespace(statuses=[status, other], stale_statuses=[]),
        _core_state_generation=1,
        current_operator_state=None,
        _core_extras={},
        answer_handler_registry=None,
        ensure_activity_ledger=lambda: SimpleNamespace(entries=[], last_seen_epoch=0.0),
        _core_ask_statuses=lambda: (),
        _core_snoozed_untils=lambda statuses: {},
        _answer_contracts_by_source=None,
        _core_acknowledged_keys=lambda: frozenset(),
        _core_extras_for=lambda st: None,
    )
    cmd_cmp = _cmd_compare_sessions(compare_controller, {"a": "claude:m", "b": "grok:1"})
    assert cmd_cmp["a"]["activity"] is not None
    assert loads == 0

    # _build_dashboard_feed passes settings too (0 disk loads).
    session_usage.reset_cache()
    with session_timeline._cache_lock:
        session_timeline._path_cache.clear()
    feed_controller = SimpleNamespace(
        last_snapshot=SimpleNamespace(statuses=[status], stale_statuses=[]),
        provider_usage_state=None,
        _core_documents={"state": {"sessions": [{"id": "claude:m", "provider": "claude", "cwd": "/tmp/work"}]}},
        ensure_activity_ledger=lambda: SimpleNamespace(entries=[]),
        settings=SimpleNamespace(provider_extra_homes={"claude": [str(mem_extra)], "codex": []}),
        _core_on_main=lambda fn: fn(),
        _core_dashboard_history=SimpleNamespace(read=lambda *a, **kw: {"starts": [], "usage": None}),
    )
    bundle = _build_dashboard_feed(feed_controller, ("full", True))
    assert bundle["sessions"][0]["tokens"] == {"input": 100, "cached_input": 1000, "output": 65}
    assert loads == 0
    assert scan_extra_homes.get() is None

    # _cmd_outcomes_review binds controller.settings with 0 disk loads.
    outcome_now = [100.0]
    runtime = OutcomeRuntime(tmp_path / "state" / "outcomes.sqlite3", clock=lambda: outcome_now[0])
    runtime.configure({"enabled": True})
    outcome_now[0] = 105.0
    runtime._opened().observe(
        key="k1",
        session=session_digest(f"claude:session:{mem_sid}"),
        provider="claude",
        at=105.0,
        now=105.0,
    )
    outcomes_controller = SimpleNamespace(
        settings=controller.settings,
        _core_outcomes=runtime,
        _core_lock=session_timeline._cache_lock,
        _core_documents={"state": {"sessions": []}},
        last_snapshot=None,
        ensure_activity_ledger=lambda: SimpleNamespace(entries=[]),
    )
    review = _cmd_outcomes_review(outcomes_controller, {"all": True})
    assert any(row["title"] == "Moved Claude title" for row in review["rows"])
    assert loads == 0
    assert scan_extra_homes.get() is None

    # _cmd_outcomes_report also binds controller.settings with 0 disk loads.
    outcomes_controller._core_outcomes = OutcomeRuntime(
        tmp_path / "state" / "outcomes.sqlite3", clock=lambda: outcome_now[0]
    )
    report = _cmd_outcomes_report(outcomes_controller, {"rows": True})
    assert any(row["project"] == "work" for row in report["projects"])
    assert loads == 0
    assert scan_extra_homes.get() is None


def test_outcome_transcripts_deduplicates_session_across_homes_preferring_first(tmp_path, monkeypatch):
    claude_sid = "d1d1d1d1-1111-4222-8333-444444444444"
    codex_sid = "d2d2d2d2-1111-4222-8333-444444444444"
    home = tmp_path / "home"
    moved_claude = tmp_path / "moved-claude"
    moved_codex = tmp_path / "moved-codex"

    primary_claude = _write(
        moved_claude / "projects" / "-work-primary" / f"{claude_sid}.jsonl",
        _claude_rows(cwd="/work/primary", title="Primary Claude"),
    )
    _write(
        home / ".claude" / "projects" / "-work-secondary" / f"{claude_sid}.jsonl",
        _claude_rows(cwd="/work/secondary", title="Secondary Claude"),
    )
    primary_codex = _write(
        moved_codex / "sessions" / "2026" / "09" / "13" / f"rollout-{codex_sid}.jsonl",
        _codex_rows(codex_sid, cwd="/work/codex-primary"),
    )
    _write(
        home / ".codex" / "sessions" / "2026" / "09" / "13" / f"rollout-{codex_sid}.jsonl",
        _codex_rows(codex_sid, cwd="/work/codex-secondary"),
    )

    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(moved_claude))
    monkeypatch.setenv("CODEX_HOME", str(moved_codex))

    yielded = list(outcome_sessions._transcripts(None))
    assert yielded == [
        (f"claude:session:{claude_sid}", str(primary_claude)),
        (f"codex:session:{codex_sid}", str(primary_codex)),
    ]

    lookup = SessionLookup(tmp_path / "state")
    c_digest = session_digest(f"claude:session:{claude_sid}")
    x_digest = session_digest(f"codex:session:{codex_sid}")
    found = lookup.find([c_digest, x_digest])
    assert (found[c_digest].title, found[c_digest].folder) == ("Primary Claude", "/work/primary")
    assert found[x_digest].folder == "/work/codex-primary"
