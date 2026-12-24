"""``usage_report``: cost by project, from the token index. Synthetic data only."""
from __future__ import annotations

import json
import random
import sqlite3
import subprocess
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import partial
from types import SimpleNamespace

import pytest

from jrbar import core_runtime, project_names, token_history_index, usage_index_worker
from jrbar import usage_stats as usage
from jrbar.core_server import CommandError
from jrbar.core_usage_history import usage_history_document
from jrbar.project_names import project_labels
from jrbar.usage_report import GROUPS, report_days, usage_report_document
from tests.test_codex_usage_lineage import _meta, _tokens, _write
from tests.test_token_history_index import claude

Index = partial(token_history_index.TokenHistoryIndex, background_build=False)
TODAY = date(2026, 12, 10)


def at(day: date, hour: int = 12) -> float:
    return datetime(day.year, day.month, day.day, hour).timestamp()


def dollars(row) -> Decimal:
    return Decimal(repr(row["cost_usd"]))


def report(records, projects, by="project", first=TODAY - timedelta(days=6), last=TODAY):
    return usage_report_document(records, projects, first=first, last=last, by=by, home="/Users/someone")


def test_a_small_set_matches_a_hand_count():
    # Opus 5.6 is 4 / 20 dollars per million, cache reads 0.20, cache writes 5.
    records = [
        ("claude", "a", "claude-opus-5-6", at(TODAY), 1_000_000, 0, 0, 100_000, "1"),
        ("claude", "b", "claude-opus-5-6", at(TODAY), 0, 10_000_000, 200_000, 0, "2"),
        ("claude", "c", "claude-opus-5-6", at(TODAY - timedelta(days=1)), 500_000, 0, 0, 0, "3"),
        ("claude", "late", "claude-opus-5-6", at(TODAY - timedelta(days=9)), 9, 9, 9, 9, "4"),
        ("devin", "d", "mystery", at(TODAY), 40, 0, 0, 2, "5"),
    ]
    found = report(records, {"a": "/w/app", "b": "/w/app", "c": "/w/site"})
    assert [(r["name"], r["tokens"], r["cost_usd"], r["cost_share_pct"], r["agents"]) for r in found["rows"]] == [
        ("app", 11_300_000, 9.0, 81.8, 2), ("site", 500_000, 2.0, 18.2, 1), (None, 42, 0.0, 0.0, 1)]
    assert found["total"] == {"tokens": 11_800_042, "tokens_in": 1_700_040, "tokens_out": 100_002,
                              "cache_read": 10_000_000, "cost_usd": 11.0, "estimated_tokens": 0,
                              "unpriced_tokens": 42, "agents": 4}
    assert found["unpriced_models"] == ["mystery"]
    assert [r["name"] for r in report(records, {}, by="day")["rows"]] == ["2026-12-09", "2026-12-10"]


@pytest.mark.parametrize("seed", range(12))
def test_every_grouping_adds_up_to_the_provider_totals_exactly(seed):
    rng = random.Random(seed)
    folders = [f"/w/{a}/{b}" for a in "xyz" for b in ("app", "site", "tool")]
    sessions = [f"s{n}" for n in range(40)]
    projects = {s: rng.choice(folders) for s in sessions if rng.random() < 0.8}
    models = {"claude": ["claude-opus-5-6", "claude-opus-5-6" + usage.ONE_HOUR_WRITE_SUFFIX, "claude-new-9"],
              "codex": ["gpt-5.6-sol", "gpt-6.9-nova", "codex"], "pi": ["claude-sonnet-5-6", "mystery"]}
    records = []
    for n in range(1500):
        provider = rng.choice(list(models))
        records.append((provider, rng.choice(sessions), rng.choice(models[provider]),
                        at(TODAY - timedelta(days=rng.randrange(7)), rng.randrange(24)),
                        *(rng.randrange(400_000) for _ in range(4)), str(n)))
    reports = {by: report(records, projects, by) for by in GROUPS}
    assert None in {row["name"] for row in reports["project"]["rows"]}
    for found in reports.values():
        assert found["total"] == reports["provider"]["total"]
        for key in ("tokens", "tokens_in", "tokens_out", "cache_read", "estimated_tokens", "unpriced_tokens"):
            assert sum(row[key] for row in found["rows"]) == found["total"][key]
        assert sum(map(dollars, found["rows"])) == dollars(found["total"])
    # The project rows of one provider are that provider's own row.
    for row in reports["provider"]["rows"]:
        own = report([r for r in records if r[0] == row["name"]], projects)
        assert sum(r["tokens"] for r in own["rows"]) == row["tokens"]
        assert sum(map(dollars, own["rows"])) == dollars(row)
        shown = usage_history_document(records, provider=row["name"], range_name="7d", now=at(TODAY, 23))
        assert sum(d["processed_tokens"] for d in shown["days"]) == row["tokens"]
        # The Usage Center rounds each day to a hundredth of a cent.
        assert sum(d["cost_usd"] for d in shown["days"]) == pytest.approx(row["cost_usd"], abs=0.001)


def test_projects_with_one_name_stay_apart():
    home = "/Users/someone"
    assert project_labels({"/w/work/app", "/w/clients/app", f"{home}/app", "/w/site", home}, home) == {
        "/w/work/app": "work/app", "/w/clients/app": "clients/app", f"{home}/app": "~/app", "/w/site": "site",
        home: "Home folder"}
    assert project_labels({"/", "/app", "/w/app"}, home) == {"/": "/", "/app": "/app", "/w/app": "w/app"}


def test_a_t3_worktree_that_is_gone_joins_the_one_project_with_its_name():
    shared = "/Users/someone/.t3/worktrees/app"
    assert project_labels({shared, "/w/app"}, "/Users/someone") == {shared: "app", "/w/app": "app"}
    two = project_labels({shared, "/w/app", "/v/app"}, "/Users/someone")
    assert two == {shared: "worktrees/app", "/w/app": "w/app", "/v/app": "v/app"}
    assert project_labels({shared}, "/Users/someone") == {shared: "app"}


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """A home with no agent in it, whose token index is read in this process."""
    for variable in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setattr(token_history_index, "_ENABLED", True)
    monkeypatch.setattr(token_history_index, "_INDEXES", {})
    monkeypatch.setattr(project_names, "is_temp_root", lambda _cwd: False)
    project_names.project_folder.cache_clear()
    yield tmp_path
    for index in token_history_index._INDEXES.values():
        index.close()
    project_names.project_folder.cache_clear()


def session(home, name, folder, *, provider="claude"):
    stamp = datetime.now().astimezone().isoformat()
    if provider == "codex":
        meta = _meta(name)
        meta["payload"]["cwd"] = str(folder)
        _write(home / f".codex/sessions/{name}.jsonl", [meta, _tokens(100, 100, stamp)])
        return
    row = json.loads(claude(name, stamp))
    if folder is not None:
        row["cwd"] = str(folder)
    path = home / f".claude/projects/p/{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row) + "\n")


def repository(path):
    path.mkdir(parents=True)
    git = ("git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "start"], check=True)
    return lambda *args: subprocess.run([*git, *args], check=True, capture_output=True)


def test_worktrees_of_one_repository_are_one_project_even_when_deleted(machine):
    git = repository(machine / "work/app")
    places = [machine / "elsewhere/one", machine / "work/app/.claude/worktrees/two", machine / ".t3/worktrees/app/three"]
    for number, place in enumerate(places):
        git("worktree", "add", "-b", f"b{number}", str(place))
    for number, place in enumerate([machine / "work/app", *places]):
        session(machine, f"live{number}", place, provider="codex" if number == 3 else "claude")
    git("worktree", "remove", str(places[1]))
    git("worktree", "remove", str(places[2]))
    repository(machine / "clients/app")
    session(machine, "other", machine / "clients/app")
    session(machine, "gone", machine / "never")
    settings = SimpleNamespace(token_history_enabled=True, provider_extra_homes={})
    found = core_runtime._cmd_usage_report(SimpleNamespace(settings=settings), {})
    rows = {row["name"]: row["agents"] for row in found["rows"]}
    # Two projects are called app, so T3's folder cannot say whose its worktree was.
    assert rows == {"work/app": 3, "clients/app": 1, "worktrees/app": 1, None: 1}
    assert found["reading_files"] == found["unread_files"] == 0
    assert str(machine) not in json.dumps(found)
    # The report runs the same from the worker and in the daemon.
    assert usage_index_worker._work({"job": "report", "from": found["from"], "to": found["to"], "by": "project"}) == found


def test_a_session_stays_under_the_folder_it_started_in(machine):
    for name in ("first", "second"):
        repository(machine / name)
    session(machine, "mover", machine / "first")
    path = machine / ".claude/projects/p/mover.jsonl"
    index = Index(machine / "history.sqlite3")
    roots = {"claude": (path.parent,)}
    try:
        index.scan(roots)
        later = {**json.loads(claude("later", datetime.now().astimezone().isoformat())), "cwd": str(machine / "second")}
        with path.open("a") as stream:
            stream.write(json.dumps(later) + "\n")
        assert len(index.scan(roots).records) == 1  # one hour of one session
        assert list(index.session_projects().values()) == [str((machine / "first").resolve())]
    finally:
        index.close()


def test_a_rebuild_keeps_the_project_of_a_deleted_transcript(machine):
    for name in ("kept", "lost"):
        repository(machine / name)
        session(machine, name, machine / name)
    roots = {"claude": (machine / ".claude/projects",)}
    index = Index(machine / "history.sqlite3")
    index.scan(roots)
    before = index.session_projects()
    index.close()
    with sqlite3.connect(index.path) as db:
        db.execute("UPDATE meta SET value='[8, 0]' WHERE key='version'")
    (machine / ".claude/projects/p/lost.jsonl").unlink()
    index = Index(index.path)
    try:
        index.scan(roots)
        assert index.session_projects() == before and len(before) == 2
    finally:
        index.close()


@pytest.mark.parametrize("args", [
    {"by": "session"}, {"by": ["day"]}, {"from": "yesterday"}, {"from": 20261201}, {"to": "2026-13-01"},
    {"from": "2026-12-02", "to": "2026-12-01"}, {"from": "2020-01-01"},
])
def test_a_wrong_request_is_refused_before_any_work(machine, args):
    settings = SimpleNamespace(token_history_enabled=True, provider_extra_homes={})
    with pytest.raises(CommandError) as caught:
        core_runtime._cmd_usage_report(SimpleNamespace(settings=settings), args)
    assert caught.value.code == "invalid_args"
    assert not (machine / "state").exists()


def test_the_default_is_the_last_30_days():
    assert report_days(None, None, TODAY) == (date(2026, 11, 11), TODAY)
    assert report_days(None, "2026-11-30", TODAY) == (date(2026, 11, 1), date(2026, 11, 30))


def test_only_the_request_itself_reads_the_report():
    """Nothing that sends a document off this Mac can reach a project's cost."""
    source = token_history_index.Path(core_runtime.__file__).parent
    readers = {
        path.stem for path in source.glob("*.py")
        if any(word in path.read_text() for word in ("usage_report", "session_projects", "project_labels"))
    }
    assert readers == {"usage_report", "usage_report_cli", "usage_index_worker", "core_runtime", "core_auth",
                       "core_server", "cli_entry", "token_history_index", "project_names"}
