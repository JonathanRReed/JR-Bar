"""A cloud sender's work is never recorded as work on this Mac, whatever it calls itself.

Each event goes through the cloud door's own parser and the monitor the daemon
uses. The sessions, labels and state directory are synthetic.
"""

import dataclasses
import json
from datetime import timedelta

import pytest

from jrbar.cloud_ingest import CloudAgentEvent, CloudIngestLimits, hook_event_from_cloud_event, parse_cloud_event
from jrbar.core_projection import project_session_rows
from jrbar.models import AgentMode
from jrbar.outcome_runtime import finished_work, local_mains
from tests.test_outcome_runtime import Bench

CUSTOM = "Build farm"


@pytest.fixture
def bench(tmp_path):
    (tmp_path / "state").mkdir(mode=0o700)
    made = Bench(tmp_path)
    with made.hooks:
        yield made


def cloud(bench, name, *, session="cloud1", origin=CUSTOM, delay=0, **fields):
    """One event as a cloud sender posts it, heard ``delay`` seconds after it happened."""
    bench.hooks.tick(5)
    document = {
        "version": 1, "provider": "claude", "session_id": session, "event": name, "origin": origin,
        "occurred_at": (bench.hooks.now - timedelta(seconds=delay)).isoformat(), **fields,
    }
    event = parse_cloud_event(document, limits=CloudIngestLimits(), now_epoch=bench.hooks.wall)
    assert type(event) is CloudAgentEvent, event
    bench.hooks.monitor.ingest_record(hook_event_from_cloud_event(event))


def row(bench, session="cloud1"):
    snapshot = bench.hooks.monitor.snapshot()
    [found] = [
        status for status in (*snapshot.statuses, *snapshot.stale_statuses) if status.agent_id.endswith(f":{session}")
    ]
    return found


def sent(bench):
    """The ``state.sessions`` rows the daemon would publish."""
    snapshot = bench.hooks.monitor.snapshot()
    rows, _asks = project_session_rows(snapshot, operator_state=snapshot.operator_state, now=bench.hooks.wall)
    return rows


@pytest.mark.parametrize("origin", [CUSTOM, "Claude Cloud", "Terminal"])
@pytest.mark.parametrize("delay", [0, 30])
def test_a_cloud_turn_is_never_a_task_through_refreshes_teardown_and_restarts(bench, origin, delay):
    bench.enable()
    bench.hooks.tick(60)  # A delayed event still happened after tracking went on.
    cloud(bench, "UserPromptSubmit", origin=origin, delay=delay, display_name="synthetic")
    bench.refresh()
    bench.restart()
    cloud(bench, "Stop", origin=origin, delay=delay)
    done = row(bench)
    assert done.mode is AgentMode.COMPLETED and done.provider == "claude" and done.origin == origin
    bench.refresh()
    bench.restart()
    bench.refresh()
    cloud(bench, "SessionEnd", origin=origin, delay=delay)
    bench.refresh()
    bench.restart()
    bench.refresh()
    assert bench.rows() == []


def test_a_restored_cloud_session_stays_a_cloud_session_when_this_mac_hears_it_end(bench):
    bench.enable()
    cloud(bench, "UserPromptSubmit", display_name="synthetic")
    cloud(bench, "Stop")
    bench.restart()
    bench.event("SessionEnd", session="cloud1")
    bench.refresh()
    assert bench.rows() == []


def test_a_cloud_worker_is_left_out_with_its_main_session(bench):
    bench.enable()
    cloud(bench, "UserPromptSubmit", display_name="synthetic")
    cloud(bench, "SubagentStart", agent_id="kid1")
    cloud(bench, "SubagentStop", agent_id="kid1")
    cloud(bench, "Stop")
    assert finished_work(bench.hooks.monitor.snapshot()) == ()
    bench.restart()
    assert finished_work(bench.hooks.monitor.snapshot()) == ()


def test_local_work_beside_a_cloud_session_is_still_recorded(bench):
    bench.enable()
    cloud(bench, "UserPromptSubmit", display_name="synthetic")
    bench.turn(session="here")
    cloud(bench, "Stop")
    bench.refresh()
    assert bench.counts() == [("claude", 1)]


def test_a_prompt_on_this_mac_makes_the_next_turn_local(bench):
    bench.enable()
    cloud(bench, "UserPromptSubmit", display_name="synthetic")
    cloud(bench, "Stop")
    bench.refresh()
    bench.turn(session="cloud1")
    stopped_at = bench.hooks.wall
    bench.refresh()
    bench.restart()
    bench.refresh()
    assert bench.finished() == [stopped_at]


def test_a_t3_row_does_not_turn_a_cloud_stop_into_local_work(bench):
    cloud(bench, "UserPromptSubmit", display_name="synthetic")
    cloud(bench, "Stop")
    snapshot = bench.hooks.monitor.snapshot()
    [done] = snapshot.statuses
    source = dataclasses.replace(done.work_key.source_key, adapter_id="t3code")
    t3 = dataclasses.replace(
        done, origin="T3 Code", cloud_ingested=False,
        work_key=dataclasses.replace(done.work_key, source_key=source),
    )
    assert finished_work(dataclasses.replace(snapshot, statuses=(t3,))) == ()


def test_the_cloud_mark_stays_inside_the_daemon(bench):
    cloud(bench, "UserPromptSubmit", display_name="synthetic")
    cloud(bench, "Stop")
    snapshot = bench.hooks.monitor.snapshot()
    assert snapshot.statuses[0].cloud_ingested is True
    assert "cloud_ingested" not in json.dumps(snapshot.to_dict())
    [published] = sent(bench)
    assert published["origin"]["label"] == CUSTOM and published["provider"] == "claude"
    assert "cloud_ingested" not in json.dumps(published)


def test_only_marked_work_changes_the_restore_file(bench):
    bench.turn(session="here")
    bench.hooks.monitor.write_latest_state()
    assert "cloud_ingested" not in bench.latest.read_text()
    cloud(bench, "UserPromptSubmit", display_name="synthetic")
    bench.hooks.monitor.write_latest_state()
    works = json.loads(bench.latest.read_text())["works"]
    assert {work["key"]["work_id"]: work.get("cloud_ingested") for work in works} == {"here": None, "cloud1": True}


def test_a_review_row_does_not_open_a_session_that_moved_to_a_custom_cloud_sender(bench):
    bench.enable()
    bench.turn()
    bench.refresh()

    def live_session():
        roster = local_mains(sent(bench), bench.hooks.monitor.snapshot())
        [row] = bench.runtime.review({}, roster=roster)["rows"]
        return row["live_session"]

    assert live_session() == "claude:session:s1"
    cloud(bench, "UserPromptSubmit", session="s1", display_name="synthetic")
    assert live_session() is None


@pytest.mark.parametrize("change", [
    {"kind": "worker"}, {"remote": True}, {"remote": None}, {"id": "remote:studio:claude:session:s1"}, {"id": 7},
    {"origin": {"label": "Claude Cloud"}},
])
def test_only_a_main_session_on_this_mac_can_name_a_row(change):
    row = {"id": "claude:session:s1", "kind": "main", "remote": False, "origin": None}
    assert local_mains([row, None], None) == [row]
    assert local_mains([{**row, **change}], None) == []
