"""A working agent that has gone silent is quiet, and an agent inside a tool is not."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from jrbar.cli_control import render_status
from jrbar.core_projection import aggregate_counts, build_state_document, working_by_provider
from jrbar.models import AgentMode, ParentLink
from jrbar.provider_adapters import ProviderEventName as Event
from jrbar.quiet_agents import ToolCalls
from tests.test_agent_groups import NOW, snapshot, status

MINUTE = 60.0
PROVIDERS = ("claude", "codex", "devin", "grok", "hermes", "cursor", "opencode", "antigravity", "openclaw", "kiro", "pi")
#: What each provider reports about its tools, as its installed hooks send it.
NO_TOOL_STARTS = {"openclaw", "antigravity"}
NO_CALL_NAMES = {"grok", "hermes", "cursor", "opencode", "kiro", "pi"}


def _published(rows, calls=None):
    state = snapshot(rows)
    state.quiet_after = calls.thresholds() if calls else {}
    return build_state_document(now=NOW, generation=1, snapshot=state, ask_statuses=(), unseen_completion_ids=())


def _aged(key, minutes, **kwargs):
    row = status(key, **kwargs)
    return replace(row, updated_at=datetime.fromtimestamp(NOW, timezone.utc) - timedelta(minutes=minutes))


@pytest.mark.parametrize("minutes", [9, 10, 40, 59, 60, 88])
@pytest.mark.parametrize("tool", ["open", "finished"])
@pytest.mark.parametrize("kind", ["main", "worker"])
@pytest.mark.parametrize("provider", PROVIDERS)
def test_quiet_matrix(provider, kind, tool, minutes):
    root = f"{provider}:session:root"
    key = root if kind == "main" else f"{provider}:session:worker"
    at = NOW - minutes * MINUTE
    calls = ToolCalls()
    calls.note(key, Event.USER_PROMPT_SUBMIT, None, at - 60)
    call = None if provider in NO_CALL_NAMES else "tool-call:one"
    if provider not in NO_TOOL_STARTS:
        calls.note(key, Event.PRE_TOOL_USE, call, at if tool == "open" else at - 30)
    if tool == "finished":
        calls.note(key, Event.POST_TOOL_USE, call, at)
    link = ParentLink(key, root, "t3code", NOW)
    rows = [_aged(key, minutes, links=() if kind == "main" else (link,))]
    if kind == "worker":
        rows.append(replace(_aged(root, minutes, mode=AgentMode.COMPLETED)))

    document = _published(rows, calls)

    if tool == "open" and provider not in NO_TOOL_STARTS:
        quiet = False
    else:
        quiet = minutes >= (10 if provider in {"claude", "codex"} else 60)
    row = next(row for row in document["sessions"] if row["id"] == key)
    assert row.get("quiet", False) is quiet
    assert row["mode"] == "working"
    # The count, the group, the quota and the terminal say the same.
    assert document["aggregate"]["active"] == (0 if quiet else 1)
    assert working_by_provider(document["sessions"]) == ({} if quiet else {provider: 1})
    # A finished main whose only worker went quiet stays listed with it.
    main = next(row for row in document["sessions"] if row["id"] == root)
    assert main.get("quiet", False) is quiet
    assert main["workers"] == (0 if quiet or kind == "main" else 1)
    assert ("- silent " in render_status(document)) is quiet


def test_an_88_minute_silent_worker_is_quiet_and_a_40_minute_build_is_not():
    calls = ToolCalls()
    calls.note("claude:agent:silent", Event.PRE_TOOL_USE, "tool-call:a", NOW - 89 * MINUTE)
    calls.note("claude:agent:silent", Event.POST_TOOL_USE, "tool-call:a", NOW - 88 * MINUTE)
    calls.note("codex:session:build", Event.PRE_TOOL_USE, "tool-call:b", NOW - 40 * MINUTE)
    assert calls.quiet_after("claude:agent:silent") <= 88 * MINUTE
    assert calls.quiet_after("codex:session:build") is None


def test_doubt_waits_an_hour():
    # One of two parallel calls finished: the other may still run, or its
    # finish was lost.
    calls = ToolCalls()
    for name in ("a", "b"):
        calls.note("codex:session:x", Event.PRE_TOOL_USE, name, NOW)
    calls.note("codex:session:x", Event.POST_TOOL_USE, "b", NOW + 1)
    assert calls.quiet_after("codex:session:x") == 3600
    calls.note("codex:session:x", Event.POST_TOOL_USE, "a", NOW + 2)
    assert calls.quiet_after("codex:session:x") == 600
    # Nothing heard about this agent's tools, as after a restart.
    assert calls.quiet_after("claude:session:unseen") == 3600
    # A finish whose start was never heard: the hooks began mid-turn.
    calls.note("claude:session:late", Event.POST_TOOL_USE, "c", NOW)
    assert calls.quiet_after("claude:session:late") == 3600
    # Its start was only slow.
    calls.note("claude:session:late", Event.PRE_TOOL_USE, "c", NOW)
    assert calls.quiet_after("claude:session:late") == 600


@pytest.mark.parametrize("mode", [AgentMode.TOOL_RUNNING, AgentMode.LONG_TASK_PROGRESS])
def test_a_row_whose_last_word_was_a_tool_start_is_never_quiet(mode):
    # Restored from latest.json, with no call on record.
    document = _published([_aged("claude:session:x", 88, mode=mode)])
    assert "quiet" not in document["sessions"][0]
    assert document["aggregate"]["active"] == 1


def test_a_main_with_a_working_worker_is_not_quiet():
    root, child = "claude:session:root", "codex:session:child"
    calls = ToolCalls()
    for key in (root, child):
        calls.note(key, Event.USER_PROMPT_SUBMIT, None, NOW - 30 * MINUTE)
    worker = _aged(child, 2, links=(ParentLink(child, root, "t3code", NOW),))
    rows = _published([_aged(root, 30), worker], calls)["sessions"]
    assert [row["id"] for row in rows if row.get("quiet")] == []
    rows = _published([_aged(root, 30), replace(worker, updated_at=_aged(child, 20).updated_at)], calls)["sessions"]
    assert {row["id"] for row in rows if row.get("quiet")} == {root, child}
    assert aggregate_counts(rows)["active"] == 0


def test_a_devin_worker_is_heard_through_its_parent():
    root, child = "devin:session:root", "devin:agent:child"
    link = ParentLink(child, root, "devin", NOW)
    rows = _published([_aged(root, 1), _aged(child, 90, links=(link,))])["sessions"]
    assert not any(row.get("quiet") for row in rows)


def test_stale_finished_and_peer_rows_are_never_quiet():
    rows = [
        replace(_aged("claude:session:stale", 90), stale=True),
        _aged("claude:session:done", 90, mode=AgentMode.COMPLETED),
        _aged("remote:other-mac:claude:session:x", 90),
    ]
    assert not any(row.get("quiet") for row in _published(rows)["sessions"])


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_real_hook_lines_open_and_close_the_call(tmp_path, provider):
    """From the hook payload to the published row, with a restart between."""
    from jrbar.providers import parse_log_line
    from tests.hook_sequence import HookSequence

    key = f"{provider}:session:s1"

    def quiet(sequence):
        sequence.monitor.session_is_live = lambda _status: True
        document = build_state_document(
            now=sequence.wall, generation=1, snapshot=sequence.monitor.snapshot(),
            operator_state=sequence.monitor.operator_state, ask_statuses=(), unseen_completion_ids=())
        row, = (row for row in document["sessions"] if row["id"] == key)
        assert document["aggregate"]["active"] == (0 if row.get("quiet") else 1)
        return row.get("quiet", False)

    with HookSequence(tmp_path) as hooks:
        hooks.event(provider, "UserPromptSubmit", prompt="synthetic")
        hooks.event(provider, "PreToolUse", tool_name="Bash", tool_use_id="call-1", tool_input={"command": "x"})
        hooks.tick(40 * MINUTE)
        assert quiet(hooks) is False
        hooks.event(provider, "PostToolUse", tool_name="Bash", tool_use_id="call-1", tool_input={"command": "x"})
        hooks.tick(9 * MINUTE)
        assert quiet(hooks) is False
        hooks.tick(MINUTE)
        assert quiet(hooks) is True

        # A fresh daemon learns the same from the hook log.
        lines = (tmp_path / f"{provider}.jsonl").read_text().splitlines()
        hooks.monitor = type(hooks.monitor)(clock_sampler=hooks.clock)
        hooks.monitor.replay_startup_records(record for line in lines if (record := parse_log_line(provider, line)))
        assert quiet(hooks) is True

        hooks.event(provider, "UserPromptSubmit", prompt="synthetic")
        assert quiet(hooks) is False


def test_an_agent_waiting_on_an_open_ask_spends_no_quota_but_a_quieted_ask_does_not_stop_it():
    def row(ask):
        return {"provider": "codex", "kind": "worker", "mode": AgentMode.WORKING.value, "ask": ask}

    assert working_by_provider([row({"quieted": False})]) == {}
    assert working_by_provider([row({"quieted": True}), row(None)]) == {"codex": 2}
