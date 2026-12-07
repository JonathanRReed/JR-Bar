"""An OpenCode sub-agent groups under its session and follows the sub-agent rules.

OpenCode's Task tool makes a child session, and every event of that child
arrives with the child's own session id. The plugin now stamps a child's
events with Claude's shape, ``agent_id`` the child and ``session_id`` the root
session, so the existing worker path applies: the child is a sub-agent row
under its session, its asks follow the Sub-agent asks setting, and it never
counts toward keep-awake. These tests take that stamped shape as given (the
plugin's side is checked under bun in test_opencode_bridge_contract.py) and
follow it through the daemon.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from jrbar.capacity_types import SourceKey
from jrbar.collector import LiveAgentMonitor
from jrbar.ipc import ProviderRefreshHint
from jrbar.models import AgentMode
from jrbar.provider_facts import EventToken, WorkLifecycle

ROOT = "ses_root0000000000000000000001"
CHILD = "ses_child000000000000000000001"
ASK = "per_test0000000000000000000001"
SOURCE = SourceKey("opencode", "hooks", "global", "live_agent_events")


# --- through the monitor: rows, asks and keep-awake ---------------------------


def _ago(seconds: float) -> str:
    moment = datetime.now(UTC) - timedelta(seconds=seconds)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _line(event_name: str, seconds_ago: float, *, child: bool, **extra: object) -> str:
    payload: dict[str, object] = {
        "logged_at": _ago(seconds_ago),
        "hook_event_name": event_name,
        "session_id": ROOT,
        **extra,
    }
    if child:
        payload["agent_id"] = CHILD
    return json.dumps(payload)


def _replay(tmp_path: Path, lines: list[str]) -> LiveAgentMonitor:
    log = tmp_path / "opencode.jsonl"
    monitor = LiveAgentMonitor()
    with log.open("a") as handle:
        for index, line in enumerate(lines):
            handle.write(line + "\n")
            handle.flush()
            monitor.reconcile_refresh_hint(ProviderRefreshHint(SOURCE, EventToken(f"hint:{index}")), log_path=log)
    return monitor


def test_the_childs_stop_completes_the_worker_not_the_session(tmp_path: Path) -> None:
    # --- scenario: session.idle for the child ends the child only
    monitor = _replay(
        tmp_path,
        [
            _line("UserPromptSubmit", 9.0, child=False),
            _line("SessionStart", 8.0, child=True),
            _line("UserPromptSubmit", 7.0, child=True),
            _line("Stop", 5.0, child=True),
        ],
    )
    snapshot = monitor.snapshot()
    works = {work.key.work_id.value: work for work in snapshot.operator_state.works}

    child = works[CHILD]
    assert child.lifecycle is WorkLifecycle.COMPLETED
    assert child.parent_key is not None and child.parent_key.work_id.value == ROOT
    root = works[ROOT]
    assert root.lifecycle is WorkLifecycle.ACTIVE
    assert root.parent_key is None
    # A finished worker leaves the rows; the session is still Working.
    (row,) = snapshot.statuses
    assert row.agent_id == f"opencode:session:{ROOT}" and row.mode is AgentMode.WORKING


def test_an_unstamped_child_is_still_a_top_level_row_as_before(tmp_path: Path) -> None:
    # --- scenario: an older plugin, or an evicted child, keeps today's behaviour
    monitor = _replay(
        tmp_path,
        [
            _line("UserPromptSubmit", 9.0, child=False),
            json.dumps(
                {
                    "logged_at": _ago(6.0),
                    "hook_event_name": "PermissionRequest",
                    "session_id": CHILD,
                    "request_id": ASK,
                }
            ),
        ],
    )

    statuses = {status.agent_id: status for status in monitor.snapshot().statuses}

    assert set(statuses) == {f"opencode:session:{ROOT}", f"opencode:session:{CHILD}"}
    assert not any(status.is_subagent for status in statuses.values())
