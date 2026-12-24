"""The pure ``state`` / ``lights`` / ``settings`` / history projections.

The last test pins the Swift app's fixture
(``app/Tests/JRBarCoreTests/Fixtures/python-state.json``): the document the
Python projection produces from these fixtures must be byte-for-byte what
the Swift Codable models are tested against. Regenerate with
``JRBAR_UPDATE_FIXTURES=1``.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from jrbar.answer_decisions import (
    DECIDED_TOMBSTONE_CAP_SECONDS,
    AskPreviews,
    DecisionBroker,
    DecisionResult,
    DecisionVerb,
    permission_facts,
)
from jrbar.completion_visibility import filter_visible_sessions
from jrbar.core_deck import DeckSlotFacts, build_deck_document, device_document
from jrbar.core_projection import (
    MAX_DURATION_SECONDS,
    WHY_VALUES,
    DeviceFacts,
    EscalationFacts,
    LightFacts,
    PowerFacts,
    SessionExtras,
    SurfaceFacts,
    aggregate_counts,
    aggregate_mode,
    ask_document,
    bounded_duration,
    build_lights_document,
    build_settings_document,
    build_state_document,
    duration_since,
    focus_document,
    history_rows,
    hook_health,
    lifecycle_for_mode,
    light_why,
    origin_document,
    session_document,
    session_label,
    short_session_id,
    strip_session_short_id,
    terminal_from_command,
    usage_document,
    usage_window_name,
    why_detail,
    why_for_glance,
)
from jrbar.core_usage_samples import UsageSampleBuffer
from jrbar.dnd_policy import (
    DndMode,
    DndSource,
    compose_dnd_contributions,
    contribution_for_mode,
    contribution_for_presence,
)
from jrbar.models import AgentMode, AgentStatus
from jrbar.provider_facts import RequestIdentifier, RequestKey, RequestKind, WorkIdentifier, WorkKey
from jrbar.providers import negotiated_provider_sources

ROOT = Path(__file__).resolve().parents[1]
SWIFT_FIXTURE = ROOT / "app" / "Tests" / "JRBarCoreTests" / "Fixtures" / "python-state.json"
NOW = 1788982892.4
CLAUDE_SID = "fca1eb06-f6d1-413e-aa5f-dd19d8e05973"
CLAUDE_ID = f"claude:session:{CLAUDE_SID}"
CLAUDE_WORKER_ID = f"claude:agent:{CLAUDE_SID}-worker-1"
CODEX_ID = "codex:session:0f3b2c9a-71d4-4e0e-9a8e-2c1d5f6a7b8c"
ANTIGRAVITY_ID = "antigravity:session:8a1c2e3f-5b6d-4c7e-9f0a-1b2c3d4e5f6a"


def _at(offset: float) -> datetime:
    return datetime.fromtimestamp(NOW - offset, tz=timezone.utc)


def _status(**overrides) -> AgentStatus:
    fields = dict(
        provider="claude",
        agent_id=CLAUDE_ID,
        display_name=f"jr-bar-b7 ({CLAUDE_SID[:8]})",
        mode=AgentMode.TOOL_RUNNING,
        updated_at=_at(1.4),
        event_name="PreToolUse",
        session_id=CLAUDE_SID,
        cwd="/Users/j/Downloads/JR-Bar",
        tool_name="Bash",
        origin="Claude App",
        work_key="wk-claude",
    )
    fields.update(overrides)
    return AgentStatus(**fields)


def test_state_projects_dashboard_session_metadata():
    status = _status(mode=AgentMode.WAITING_FOR_INPUT, event_name="PermissionRequest",
                     t3_thread_id="fixture-thread", started_at=NOW - 120)
    row = session_document(status, operator_state=None, ask_ids=frozenset({status.agent_id}),
                           extras=None, workers=0)
    assert row["started_at"] == NOW - 120
    assert row["last_activity_at"] == status.updated_at.timestamp()
    assert row["phase"] == "waiting"
    assert row["ask_kind"] == "permission"
    assert row["t3_thread_id"] == "fixture-thread"



def test_a_session_row_never_invents_a_phase_or_a_start_time():
    """Honest states: a stale session claims no phase, a mode with no phase
    says unknown, and a source with no start time gives null, not a guess."""
    def row(status):
        return session_document(status, operator_state=None, ask_ids=frozenset(), extras=None, workers=0)

    assert row(replace(_status(mode=AgentMode.WORKING), stale=True))["phase"] == "unknown"
    assert row(_status(mode=AgentMode.BLOCKED_ERROR))["phase"] == "unknown"
    plain = row(_status())
    assert plain["started_at"] is None
    assert plain["ask_kind"] is None
    assert plain.get("t3_thread_id") is None

def fixture_inputs() -> dict:
    claude = _status()
    worker = _status(
        agent_id=CLAUDE_WORKER_ID,
        display_name="worker",
        mode=AgentMode.WORKING,
        updated_at=_at(2.0),
        tool_name=None,
        work_key="wk-claude-worker",
    )
    antigravity = _status(
        provider="antigravity",
        agent_id=ANTIGRAVITY_ID,
        display_name="docs-sweep",
        mode=AgentMode.COMPLETED,
        updated_at=_at(41.0),
        event_name="Stop",
        session_id="8a1c2e3f-5b6d-4c7e-9f0a-1b2c3d4e5f6a",
        cwd="/Users/j/Projects/notes",
        tool_name=None,
        origin=None,
        stale=True,
        work_key="wk-antigravity",
    )
    # The codex ask's answerability is decided off the provider's own
    # negotiated contract, so the fixture carries the real ``WorkKey`` and
    # the real contract rather than a stub that would always answer False.
    codex_source = next(
        source
        for source in negotiated_provider_sources()
        if source.source_key.provider_id == "codex"
        and source.source_key.capability_id == "live_agent_events"
    )
    codex_work_key = WorkKey(codex_source.source_key, WorkIdentifier("wk-codex"))
    codex = _status(
        provider="codex",
        agent_id=CODEX_ID,
        display_name="sidepulse-core",
        mode=AgentMode.WAITING_FOR_INPUT,
        updated_at=_at(92.4),
        event_name="PermissionRequest",
        session_id="0f3b2c9a-71d4-4e0e-9a8e-2c1d5f6a7b8c",
        cwd="/Users/j/Downloads/JR-Bar/src",
        tool_name="Bash",
        message="Run: rm -rf build",
        origin="Codex CLI",
        work_key=codex_work_key,
    )
    snapshot = SimpleNamespace(
        aggregate=SimpleNamespace(mode=AgentMode.WAITING_FOR_INPUT),
        statuses=(claude, worker, codex),
        stale_statuses=(antigravity,),
        collected_at=datetime.fromtimestamp(NOW, tz=timezone.utc),
    )
    operator_state = SimpleNamespace(
        generation=41,
        requests=(
            SimpleNamespace(
                key=SimpleNamespace(work_key=codex_work_key),
                phase=SimpleNamespace(value="live_unacknowledged"),
                request_kind=RequestKind.PERMISSION,
                opened_at_epoch=1788982800.0,
            ),
        ),
        works=(
            SimpleNamespace(key="wk-claude", next_actor=SimpleNamespace(value="provider")),
            SimpleNamespace(key=codex_work_key, next_actor=SimpleNamespace(value="user")),
            SimpleNamespace(key="wk-antigravity", next_actor=SimpleNamespace(value="user")),
        ),
    )
    usage_state = SimpleNamespace(
        refreshed_at=NOW - 42.4,
        next_refresh_at=NOW + 257.6,
        refreshing=False,
        snapshots=(
            SimpleNamespace(
                provider_id="claude",
                source_instance_id="default",
                account_label="Max",
                state=SimpleNamespace(value="ready"),
                reason_code=None,
                action_label=None,
                observed_at=NOW - 42.4,
                input_tokens=1200,
                cached_input_tokens=800,
                output_tokens=300,
                estimated_cost_usd=None,
                credits_remaining=None,
                # The status feed's live incident, stamped by the usage
                # runtime — the wire carries it so the ear and the rows
                # can badge a vendor's bad day without re-polling.
                incident="Anthropic: Elevated errors",
                lanes=(
                    SimpleNamespace(lane_id="five_hour", label="5h", remaining_percent=58.0, reset_at=NOW + 8040.0, scope="account", model=None),
                    SimpleNamespace(lane_id="seven_day", label="7d", remaining_percent=39.0, reset_at=NOW + 277200.0, scope="account", model=None),
                ),
            ),
            SimpleNamespace(
                provider_id="codex",
                source_instance_id="default",
                account_label=None,
                state=SimpleNamespace(value="stale"),
                reason_code="rate_limited",
                action_label="Retry later",
                observed_at=NOW - 900.0,
                # The poll at NOW - 900 failed; the numbers are the ones
                # read five hours before NOW.
                read_at=NOW - 18000.0,
                input_tokens=0,
                cached_input_tokens=0,
                output_tokens=0,
                estimated_cost_usd=None,
                credits_remaining=None,
                incident=None,
                lanes=(
                    SimpleNamespace(lane_id="five_hour", label="5h", remaining_percent=88.0, reset_at=None, scope="account", model=None),
                    # A window the provider HAS but has not stated a
                    # reading for: ``remaining_percent`` of None, which the
                    # projection writes as ``used_pct: null``. It is here so
                    # the Swift decoder's optional handling is exercised
                    # against a document the Python side actually produced,
                    # not only against a hand-written mock -- the shape is
                    # agreed by construction. Unread is not absent: the
                    # reset the provider did state survives.
                    SimpleNamespace(lane_id="seven_day", label="7d", remaining_percent=None, reset_at=NOW + 320400.0, scope="account", model=None),
                ),
            ),
        ),
    )
    # An hour of the Claude 5h window climbing 12 points an hour: the
    # forecast says it runs out before the reset (8040 s away, 58 % left).
    usage_samples = UsageSampleBuffer()
    for offset in range(60, -1, -5):
        usage_samples.record("claude", "five_hour", 42.0 - 12.0 * offset / 60.0, at=NOW - offset * 60.0)
    dnd = SimpleNamespace(
        contributions=(
            SimpleNamespace(mode=SimpleNamespace(value="dim"), source=SimpleNamespace(value="schedule")),
        ),
        active_sources=(SimpleNamespace(value="schedule"),),
        next_transition_epoch=NOW + 3600.0,
        display_admission=SimpleNamespace(value="all"),
        outbound_admission=SimpleNamespace(value="all"),
        brightness_factor=0.15,
        banner_allowed=True,
        audible_allowed=False,
        summary="Dim until 07:00",
    )
    intake = SimpleNamespace(
        providers=(
            SimpleNamespace(provider="claude", installed=True, stuck=False, delivering=True, heard_age_seconds=1.4),
            SimpleNamespace(provider="codex", installed=True, stuck=True, delivering=False, heard_age_seconds=900.0),
            SimpleNamespace(provider="pi", installed=False, stuck=False, delivering=False, heard_age_seconds=None),
        ),
        hook_state=SimpleNamespace(code=SimpleNamespace(value="configured")),
        source_health=SimpleNamespace(code=SimpleNamespace(value="partial")),
        silence_seconds=1.4,
    )
    devices = (
        DeviceFacts(id="sidepulse:pro:B293A1", kind="pro", name="SidePulse", path="/Volumes/SidePulse", leds=8, connected=True, brightness=79, linked=True, last_write=NOW - 1.09, error=None),
        DeviceFacts(id="sidepulse:dot:7F02C4", kind="dot", name="PulseDot", path="/Volumes/PulseDot", leds=2, connected=False, brightness=60, linked=True, error="volume unmounted"),
        DeviceFacts(id="screen-bar", kind="screen_bar", name="Screen Bar", leds=8, enabled=True, brightness=100, linked=True),
    )
    extras = {
        CLAUDE_ID: SessionExtras(
            pid=9170,
            origin=origin_document("Claude App", "claude_app"),
            terminal={"app": "Ghostty", "bundle_id": "com.mitchellh.ghostty", "tty": "/dev/ttys004"},
        ),
        CODEX_ID: SessionExtras(pid=9311, origin=None, terminal={"app": "Terminal", "bundle_id": "com.apple.Terminal"}),
    }
    deck = build_deck_document(
        device=device_document(
            serial="A1B2C3D4E5F6", transport="bluetooth", connected=True, approved=True, layer=0, profile=0,
            receipt={"code": "ready", "message": "Creator Micro 2 ready.", "at": NOW - 30.0},
        ),
        slots=[
            DeckSlotFacts(0, "a" * 64, CODEX_ID, "sidepulse-core", "codex", "input_required", pinned=True, navigable=True),
            DeckSlotFacts(1, "b" * 64, CLAUDE_ID, "jr-bar-b7", "claude", "active", navigable=True),
            DeckSlotFacts(2, "c" * 64, None, None, None, "unavailable"),
            *(DeckSlotFacts(index) for index in range(3, 13)),
        ],
        bank=0,
        bank_count=1,
        rail_edge="left",
        keymap_state="applied",
        backup_at=NOW - 86400.0,
        keymap_generation=3,
        layers=[{"profile": 0, "layer": 0, "label": "Profile 1 / Layer 1: Base"}],
        input_check=False,
        last_input={"index": 1, "kind": "press", "at": NOW - 4.0},
        settings={"enabled": True, "session_mode": True, "analog_enabled": False},
        bindings={14: "next_bank", 13: "previous_bank"},
        driven=True,
    )
    return dict(
        now=NOW,
        generation=4812,
        snapshot=snapshot,
        ask_statuses=[codex],
        unseen_completion_ids=frozenset({ANTIGRAVITY_ID}),
        operator_state=operator_state,
        devices=devices,
        usage_state=usage_state,
        power=PowerFacts(keep_awake=True, closed_lid_policy="agents", closed_lid_holding=False, helper_installed=True),
        dnd_projection=dnd,
        escalation=EscalationFacts(stage=2, since=1788982800.0),
        intake_report=intake,
        settings_generation=17,
        extras_by_id=extras,
        deck=deck,
        usage_samples=usage_samples,
        # The negotiated contracts the daemon actually hands the
        # projection: the codex ask's ``answerable`` is decided off this
        # map plus a registered handler for the bound local surface.
        answer_contracts={codex_source.source_key: codex_source.contract},
        has_answer_handler=lambda _invocation: True,
        detected_agents={"claude": True, "codex": True, "pi": False},
        catalog_generation=4172,
    )


def test_state_document_carries_the_deck_when_given__and_2_more() -> None:
    # --- scenario: state_document_carries_the_deck_when_given
    document = build_state_document(**fixture_inputs())
    deck = document["deck"]
    assert deck["device"]["serial"] == "A1B2C3D4E5F6" and deck["device"]["transport"] == "bluetooth"
    assert len(deck["slots"]) == 13 and deck["slots"][0]["color"] == "#FF3A00" and deck["slots"][1]["color"] == "#00E5FF"
    assert deck["slots"][2]["state"] == "unavailable" and deck["slots"][2]["color"] == "#020204"
    assert [row["mapping"] for row in deck["aux"]][:2] == ["previous_bank", "next_bank"]
    assert deck["keymap"]["state"] == "applied" and deck["rail"] == {"edge": "left"}
    inputs = fixture_inputs()
    inputs.pop("deck")
    assert "deck" not in build_state_document(**inputs)

    # --- scenario: state_document_projects_sessions_asks_and_aggregate
    document = build_state_document(**fixture_inputs())
    assert document["t"] == "state" and document["v"] == 1
    assert document["generation"] == 4812 and document["now"] == NOW
    sessions = {session["id"]: session for session in document["sessions"]}
    assert set(sessions) == {CLAUDE_ID, CLAUDE_WORKER_ID, CODEX_ID, ANTIGRAVITY_ID}

    claude = sessions[CLAUDE_ID]
    assert claude["kind"] == "main" and claude["parent"] is None
    assert claude["label"] == "jr-bar-b7"
    assert claude["mode"] == "tool_running" and claude["lifecycle"] == "active"
    assert claude["next_actor"] == "provider"
    assert claude["pid"] == 9170
    assert claude["origin"] == {"kind": "claude_app", "label": "Claude App", "bundle_id": "com.anthropic.claudefordesktop"}
    assert claude["terminal"]["tty"] == "/dev/ttys004"
    assert claude["workers"] == 1
    assert claude["remote"] is False
    assert claude["ask"] is None

    worker = sessions[CLAUDE_WORKER_ID]
    assert worker["kind"] == "worker" and worker["parent"] == CLAUDE_ID

    codex = sessions[CODEX_ID]
    # The contract declares answering and the handler is registered, so a
    # permission ask is answerable; ``replyable`` stays False -- free text
    # is for input asks only.
    assert codex["ask"] == {
        "kind": "permission", "opened_at": 1788982800.0, "summary": "Run: rm -rf build",
        # Asked 92 seconds ago by a session that spoke then: not stale, so
        # there is nothing to dismiss.
        "last_activity_at": 1788982800.0, "stale": False, "dismissible": False,
        "answerable": True, "replyable": False,
        # The fixture's request key is a namespace stub, not a real
        # RequestKey -- the episode identity is honestly absent.
        "request": None,
        # No PermissionRequest hook is holding it for JR-Bar, so the decide
        # lane has nothing to say about it.
        "decision": None, "preview": None, "risk": None, "detail": None,
    }
    assert codex["next_actor"] == "user"
    # The origin comes from the hook annotation when the registry has none.
    assert codex["origin"]["label"] == "Codex CLI" and codex["origin"]["kind"] == "codex_cli"

    antigravity = sessions[ANTIGRAVITY_ID]
    assert antigravity["stale"] is True and antigravity["lifecycle"] == "completed"

    assert document["asks"] == [
        {
            "session": CODEX_ID, "kind": "permission", "opened_at": 1788982800.0,
            "last_activity_at": 1788982800.0, "stale": False, "dismissible": False,
            "summary": "Run: rm -rf build", "answerable": True, "replyable": False,
            "request": None, "decision": None, "preview": None, "risk": None, "detail": None,
        }
    ]
    assert document["aggregate"] == {
        "mode": "needs_you", "needs_you": 1, "active": 1, "ready": 1, "failed": 0, "total": 3,
    }
    assert document["unseen_completions"] == [ANTIGRAVITY_ID]

    # --- scenario: state_document_projects_devices_usage_power_focus_and_health
    document = build_state_document(**fixture_inputs())
    devices = {device["id"]: device for device in document["devices"]}
    assert devices["sidepulse:pro:B293A1"]["brightness"] == 79
    assert devices["sidepulse:pro:B293A1"]["connected"] is True
    assert devices["sidepulse:dot:7F02C4"]["error"] == "volume unmounted"
    assert devices["screen-bar"] == {
        "id": "screen-bar", "kind": "screen_bar", "name": "Screen Bar", "leds": 8, "enabled": True,
        "brightness": 100, "linked": True, "error": None,
    }
    usage = document["usage"]
    assert usage["refreshed_at"] == NOW - 42.4
    claude, codex = usage["providers"]
    assert claude["id"] == "claude" and claude["fidelity"] == "official"
    # The incident the usage runtime stamped rides the wire verbatim;
    # a quiet feed is an explicit null, never a missing key.
    assert claude["incident"] == "Anthropic: Elevated errors"
    assert codex["incident"] is None
    assert [window["name"] for window in claude["windows"]] == ["5h", "7d"]
    assert claude["windows"][0]["used_pct"] == 42.0
    assert claude["windows"][1]["resets_at"] == NOW + 277200.0
    assert codex["fidelity"] == "stale" and codex["state"] == "stale"
    # `observed_at` is the failed attempt; `read_at` is when its numbers were
    # read. A live reading names its own time for both.
    assert codex["observed_at"] == NOW - 900.0 and codex["read_at"] == NOW - 18000.0
    assert claude["read_at"] == claude["observed_at"] == NOW - 42.4
    assert codex["windows"][0]["resets_at"] is None
    # The forecast is about the primary (5h) window, from the sample buffer.
    assert claude["forecast"]["window_id"] == "five_hour" and claude["forecast"]["pace"] == "under"
    assert claude["forecast"]["exhausts_at"] is None and claude["forecast"]["rate_pct_per_hour"] == 12.0
    assert claude["forecast"]["remaining_pct"] == 58.0 and claude["forecast"]["samples"] == 13
    # Codex's reading is retained from an earlier success: a guarded
    # forecast with the reason, never a fabricated date (T28).
    assert codex["forecast"]["pace"] == "guarded"
    assert codex["forecast"]["reason"] == "stale_samples"
    assert codex["forecast"]["exhausts_at"] is None and codex["forecast"]["samples"] == 0
    # Without a sample buffer there is no forecast at all.
    assert usage_document(fixture_inputs()["usage_state"])["providers"][0]["forecast"] is None
    # The constrained lane is the least-headroom measured window, not the
    # name convention: claude's 7d at 61 % used beats its 5h at 42 %, and
    # the wire says why (S6.4). Codex's second window is unmeasured, so
    # it cannot contend.
    assert claude["constrained"] == {
        "id": "seven_day", "name": "7d", "used_pct": 61.0,
        "resets_at": NOW + 277200.0, "reason": "least_headroom", "candidates": 2,
    }
    assert codex["constrained"] == {
        "id": "five_hour", "name": "5h", "used_pct": 12.0,
        "resets_at": None, "reason": "only_measured", "candidates": 1,
    }
    assert all(window["bindable"] is True for window in claude["windows"])
    # A lane outside the provider's catalog is evidence, never a
    # constraint: even at 1 % left it cannot be the featured pick.
    custom = SimpleNamespace(
        refreshed_at=NOW, next_refresh_at=None, refreshing=False,
        snapshots=(
            SimpleNamespace(
                provider_id="claude", source_instance_id="default", account_label=None,
                state=SimpleNamespace(value="ready"), reason_code=None, action_label=None,
                observed_at=NOW, input_tokens=0, cached_input_tokens=0, output_tokens=0,
                estimated_cost_usd=None, credits_remaining=None,
                lanes=(
                    SimpleNamespace(lane_id="five_hour", label="5h", remaining_percent=80.0, reset_at=None, scope="account", model=None, bindable=True),
                    SimpleNamespace(lane_id="mystery", label="Mystery lane", remaining_percent=1.0, reset_at=None, scope="account", model=None, bindable=False),
                ),
            ),
        ),
    )
    provider = usage_document(custom, usage_samples=None, now=NOW)["providers"][0]
    assert provider["constrained"]["id"] == "five_hour" and provider["constrained"]["candidates"] == 1
    assert provider["windows"][1]["bindable"] is False
    assert document["power"] == {
        "keep_awake": True,
        "closed_lid": {"policy": "agents", "holding": False, "helper_installed": True},
    }
    assert document["focus"]["mode"] == "dim" and document["focus"]["source"] == "schedule"
    assert document["focus"]["until"] == NOW + 3600.0
    assert document["focus"]["display"] == "all" and document["focus"]["outbound"] == "all"
    assert document["escalation"] == {"stage": "menu_bar", "since": 1788982800.0}
    assert document["health"]["hooks"] == {"claude": "ok", "codex": "stale", "pi": "missing"}
    assert document["health"]["detected"] == {"claude": True, "codex": True, "pi": False}
    assert document["health"]["sources"]["codex"]["fresh"] is False
    assert document["health"]["intake"]["source_health"] == "partial"
    assert document["catalog_generation"] == 4172
    assert document["settings_generation"] == 17
    json.dumps(document)



def test_state_document_focus_reads_off_when_idle_and_override_when_manual__and_2_more() -> None:
    # --- scenario: state_document_focus_reads_off_when_idle_and_override_when_manual
    """The quiet words the footer reads: ``"off"`` -- never null -- while
    nothing quiet is in effect (a merely *upcoming* quiet must not hand
    the row an ``until`` it would paint as an end time), ``override``
    with the quiet's own expiry for a manual quiet."""
    inputs = fixture_inputs()
    inputs["dnd_projection"] = SimpleNamespace(
        contributions=(),
        active_sources=(),
        next_transition_epoch=NOW + 1800.0,  # a quiet period STARTS then
        display_admission=SimpleNamespace(value="all"),
        brightness_factor=1.0,
        banner_allowed=True,
        audible_allowed=True,
        summary="All channels open",
    )
    focus = build_state_document(**inputs)["focus"]
    assert focus["mode"] == "off" and focus["source"] is None and focus["until"] is None

    inputs["dnd_projection"] = SimpleNamespace(
        contributions=(
            SimpleNamespace(mode=SimpleNamespace(value="pause"), source=SimpleNamespace(value="manual")),
        ),
        active_sources=(SimpleNamespace(value="manual"),),
        next_transition_epoch=NOW + 900.0,
        display_admission=SimpleNamespace(value="banner"),
        brightness_factor=0.3,
        banner_allowed=False,
        audible_allowed=False,
        summary="Paused",
    )
    inputs["dnd_override_until"] = NOW + 14400.0
    focus = build_state_document(**inputs)["focus"]
    assert focus["mode"] == "pause" and focus["source"] == "override"
    # The override's own expiry wins over the projection's transition.
    assert focus["until"] == NOW + 14400.0
    # Without a remembered expiry the transition is still an honest end.
    inputs["dnd_override_until"] = None
    assert build_state_document(**inputs)["focus"]["until"] == NOW + 900.0

    inputs["dnd_projection"].contributions[0].source.value = "macos_focus"
    inputs["dnd_projection"].active_sources[0].value = "macos_focus"
    assert build_state_document(**inputs)["focus"]["source"] == "focus"

    # --- scenario: state_document_marks_snoozed_sessions
    """``snoozed_until`` lands on the row the family snooze covers --
    live and stale alike -- and is null elsewhere."""
    inputs = fixture_inputs()
    inputs["snoozed_until_by_id"] = {CODEX_ID: NOW + 3600.0, ANTIGRAVITY_ID: NOW + 120.0}
    rows = {row["id"]: row for row in build_state_document(**inputs)["sessions"]}
    assert rows[CODEX_ID]["snoozed_until"] == NOW + 3600.0
    assert rows[ANTIGRAVITY_ID]["snoozed_until"] == NOW + 120.0
    assert rows[CLAUDE_ID]["snoozed_until"] is None

    # --- scenario: state_document_tolerates_an_empty_world
    document = build_state_document(
        now=NOW, generation=1, snapshot=None, ask_statuses=[], unseen_completion_ids=frozenset()
    )
    assert document["sessions"] == [] and document["asks"] == []
    assert document["aggregate"]["mode"] == "idle"
    assert document["usage"] is None
    assert document["health"]["hooks"] == {}
    assert document["escalation"] == {"stage": "none", "since": None}
    json.dumps(document)



def test_focus_carries_the_outbound_admission_beside_the_lights_axis() -> None:
    """``focus.outbound`` is the admission for banners, sounds and webhooks
    by kind class, read off the real composed projection. ``display`` is
    the lights' axis and can disagree with it: a Dim schedule under a Mute
    Focus lights everything (``display`` all) and admits nothing outbound."""

    def focus_of(*contributions) -> dict:
        projection = compose_dnd_contributions(contributions)
        return focus_document(projection)

    muted_dim = focus_of(
        contribution_for_mode(DndSource.SCHEDULE, DndMode.DIM),
        contribution_for_mode(DndSource.MACOS_FOCUS, DndMode.MUTE),
    )
    assert muted_dim["display"] == "all"
    assert muted_dim["outbound"] == "none"
    # The mode word is only the first contribution's; the axes are what lead.
    assert muted_dim["mode"] == "dim"
    assert muted_dim["banner_allowed"] is False and muted_dim["audible_allowed"] is False

    asks_only = focus_of(contribution_for_mode(DndSource.MANUAL, DndMode.ASKS_ONLY))
    assert asks_only["mode"] == "asks_only" and asks_only["outbound"] == "asks"
    assert focus_of(contribution_for_mode(DndSource.MANUAL, DndMode.PAUSE))["outbound"] == "critical"
    assert focus_of(contribution_for_mode(DndSource.MANUAL, DndMode.DARK))["outbound"] == "none"
    assert focus_of(contribution_for_mode(DndSource.MANUAL, DndMode.DIM))["outbound"] == "all"

    # Nothing quiet, and a call's no-sounds quiet, admit everything.
    assert focus_of()["outbound"] == "all"
    call = focus_of(contribution_for_presence(DndSource.CALL, "sounds"))
    assert call["mode"] == "off" and call["outbound"] == "all"
    assert call["audible_allowed"] is False

    # A projection that predates the axis says nothing rather than guessing.
    bare = SimpleNamespace(contributions=(), active_sources=(), next_transition_epoch=None)
    assert focus_document(bare)["outbound"] is None


def test_lights_and_settings_documents__and_2_more() -> None:
    # --- scenario: lights_and_settings_documents
    lights = build_lights_document(
        {
            "hardware": SurfaceFacts("off 160ms cosine\n#FF3A00 1.6s pulse\nrepeat", 8, NOW - 1.09, "continuous", "#FF3A00", 0.79, "needs_you"),
            "screen_bar": SurfaceFacts("off 160ms cosine\n#FF3A00 1.6s pulse\nrepeat", 8, NOW - 1.09, "continuous", "#FF3A00", 1.0, "needs_you", "dnd"),
            "dot": SurfaceFacts("#FF3A00 1.6s pulse\nrepeat", 2),
        },
        linked=True,
    )
    assert lights["t"] == "lights" and lights["linked"] is True
    assert lights["surfaces"]["hardware"]["anchor"] == NOW - 1.09
    assert lights["surfaces"]["screen_bar"]["override"] == "dnd"
    assert lights["surfaces"]["dot"] == {"program": "#FF3A00 1.6s pulse\nrepeat", "led_count": 2}
    settings = build_settings_document({"alert_burst": 3, "devices": []}, generation=17)
    assert settings == {"t": "settings", "v": 1, "generation": 17, "schema": 3, "document": {"alert_burst": 3, "devices": []}}
    # Read-only daemon facts ride in the document; only catalogued ones.
    settings = build_settings_document(
        {"alert_burst": 3}, generation=18, read_only={"cloud_ingest_token_path": "/s/t.token", "pid": 1}
    )
    assert settings["document"] == {"alert_burst": 3, "cloud_ingest_token_path": "/s/t.token"}

    # --- scenario: history_rows_from_the_activity_ledger
    ledger = SimpleNamespace(
        last_seen_epoch=NOW - 1000.0,
        entries=(
            SimpleNamespace(kind=SimpleNamespace(value="completed"), occurred_at_epoch=NOW - 5.0, label="jr-bar-b7", provider="claude", subject_id=CLAUDE_ID, detail=None),
            SimpleNamespace(kind=SimpleNamespace(value="blocked"), occurred_at_epoch=NOW - 2000.0, label="docs-sweep", provider="antigravity", subject_id=ANTIGRAVITY_ID, detail="rate limited"),
            SimpleNamespace(kind=SimpleNamespace(value="threshold_crossed"), occurred_at_epoch=NOW - 3000.0, label="Claude 5h at 90%", provider="claude", subject_id=None, detail="90%"),
        ),
    )
    rows = history_rows(ledger)
    assert [row["kind"] for row in rows] == ["completed", "failed", "quota_crossed"]
    assert rows[0]["unseen"] is True and rows[1]["unseen"] is False
    assert rows[1]["detail"] == "rate limited"
    assert set(rows[0]) == {"at", "kind", "provider", "session", "label", "detail", "duration", "unseen"}
    assert history_rows(ledger, since=NOW - 10.0) == rows[:1]
    assert history_rows(ledger, limit=1) == rows[:1]

    # --- scenario: small_helpers
    assert strip_session_short_id("jr-bar-b7 (fca1eb06)", CLAUDE_SID) == "jr-bar-b7"
    assert strip_session_short_id("plain", None) == "plain"
    assert strip_session_short_id("fix the (parsing step", None) == "fix the (parsing step"
    assert strip_session_short_id("step 2)", None) == "step 2)"
    assert lifecycle_for_mode(AgentMode.BLOCKED_ERROR, stale=False) == "failed"
    assert lifecycle_for_mode(AgentMode.IDLE_READY, stale=True) == "stale"
    assert aggregate_mode({"needs_you": 0, "failed": 0, "active": 0, "ready": 2}) == "done"
    assert aggregate_mode({"needs_you": 0, "failed": 0, "active": 0, "ready": 0}) == "idle"
    assert aggregate_mode({}) == "idle"
    assert why_for_glance(SimpleNamespace(semantic=SimpleNamespace(value="attention"), override_reason=SimpleNamespace(value="none"))) == ("waiting", None)
    assert why_for_glance(None) == (None, None)
    assert terminal_from_command("/Applications/Ghostty.app/Contents/MacOS/ghostty") == ("Ghostty", "com.mitchellh.ghostty")
    assert terminal_from_command("/usr/bin/zsh") is None
    assert hook_health(None) == {}
    assert origin_document(None) is None



def _fixture_is_carried_by(fixture: object, document: object, path: str = "$") -> list[str]:
    """Every key the Swift fixture carries must decode against what the
    daemon now emits. The projection may add fields -- Swift's Codable
    ignores them -- but nothing the fixture names may change or vanish,
    so the check is fixture ⊆ projection, recursively."""
    if isinstance(fixture, dict):
        if not isinstance(document, dict):
            return [f"{path}: fixture has an object, document has {type(document).__name__}"]
        mismatches: list[str] = []
        for key, value in fixture.items():
            if key not in document:
                mismatches.append(f"{path}.{key}: missing from the projection")
            else:
                mismatches += _fixture_is_carried_by(value, document[key], f"{path}.{key}")
        return mismatches
    if isinstance(fixture, list):
        if not isinstance(document, list) or len(fixture) != len(document):
            return [f"{path}: fixture has {len(fixture)} rows, projection has "
                    f"{len(document) if isinstance(document, list) else type(document).__name__}"]
        mismatches = []
        for index, (want, got) in enumerate(zip(fixture, document)):
            mismatches += _fixture_is_carried_by(want, got, f"{path}[{index}]")
        return mismatches
    if path.endswith(".exhausts_at") and isinstance(fixture, float) and isinstance(document, float):
        # The daemon rounds this to the minute now (CORE-PROTOCOL); the
        # fixture keeps the finer value the Swift models decode.
        return [] if abs(fixture - document) <= 30.0 else [f"{path}: {fixture!r} != {document!r}"]
    return [] if fixture == document else [f"{path}: {fixture!r} != {document!r}"]


def test_swift_fixture_matches_the_projection() -> None:
    document = build_state_document(**fixture_inputs())
    encoded = json.dumps(document, indent=1, sort_keys=True) + "\n"
    if os.environ.get("JRBAR_UPDATE_FIXTURES") == "1":
        SWIFT_FIXTURE.write_text(encoded, encoding="utf-8")
    assert SWIFT_FIXTURE.exists(), "run with JRBAR_UPDATE_FIXTURES=1 to write the Swift fixture"
    # The fixture lives in app/Tests and is rewritten only when the app's
    # models change; daemon-side additions (answerable, remote, detected,
    # catalog_generation, …) are ignored by Swift's Codable, so the parity
    # assertion is directional: everything the fixture names must still
    # arrive with the same shape and value.
    mismatches = _fixture_is_carried_by(
        json.loads(SWIFT_FIXTURE.read_text(encoding="utf-8")),
        json.loads(encoded),
    )
    assert mismatches == [], "\n".join(mismatches)


#: A glance's ``relay_epoch`` is a ``time.monotonic()`` reading, not a
#: wall clock: on this Mac it is the machine's uptime, five orders of
#: magnitude smaller than ``NOW``. Fixtures that made it look like an
#: epoch are what let the mixed-clock subtraction pass review.
MONOTONIC_NOW = 200_000.0


def _glance(semantic: str, override: str = "none", relay_epoch: float = MONOTONIC_NOW - 30.0):
    return SimpleNamespace(
        semantic=SimpleNamespace(value=semantic),
        override_reason=SimpleNamespace(value=override),
        relay_epoch=relay_epoch,
    )


def test_session_labels_prefer_the_providers_own_title_then_cwd_then_short_id__and_2_more() -> None:
    # --- scenario: session_labels_prefer_the_providers_own_title_then_cwd_then_short_id
    sid = "fca1eb06-f6d1-413e-aa5f-dd19d8e05973"
    common = dict(provider="claude", session_id=sid, agent_id=f"claude:session:{sid}")
    # The collector's content-free fallback carries nothing a person can read.
    assert session_label(display_name=f"Claude {sid}", cwd=None, extras=None, **common) == "Claude session"
    assert session_label(display_name=f"Claude {sid}", cwd="/Users/j/Downloads/JR-Bar", extras=None, **common) == "Claude session in JR-Bar"
    assert (
        session_label(display_name=f"Claude {sid}", cwd=None, extras=SessionExtras(cwd="/tmp/notes/"), **common)
        == "Claude session in notes"
    )
    assert (
        session_label(display_name=f"Claude {sid}", cwd="/x/y", extras=SessionExtras(name="jr-bar-67"), **common)
        == "jr-bar-67"
    )
    # A derived display name keeps its meaning, with the short id stripped.
    assert session_label(display_name=f"JR-Bar: fix labels ({sid[:8]})", cwd=None, extras=None, **common) == "JR-Bar: fix labels"
    # Workers hang off their parent's label.
    assert (
        session_label(
            display_name="Claude agent a327411d618c21da0",
            cwd=None,
            extras=None,
            provider="claude",
            session_id=sid,
            agent_id="claude:agent:a327411d618c21da0",
            is_worker=True,
            parent_label="jr-bar-67",
        )
        == "jr-bar-67 worker 1"
    )
    assert short_session_id(sid) == "fca1eb06"
    assert short_session_id(None, "claude:agent:a327411d618c21da0") == "a327411d"
    assert short_session_id(None, None) is None
    document = build_state_document(**fixture_inputs())
    by_id = {row["id"]: row for row in document["sessions"]}
    assert by_id[CLAUDE_ID]["short_id"] == CLAUDE_SID[:8]
    assert by_id[CLAUDE_ID]["cwd"] == "/Users/j/Downloads/JR-Bar"
    assert by_id[CLAUDE_WORKER_ID]["label"] == "jr-bar-b7 worker 1"
    assert by_id[CLAUDE_WORKER_ID]["short_id"] == CLAUDE_SID[:8]

    # --- scenario: usage_window_names_are_the_panels_short_forms
    assert usage_window_name("five-hour", "5-hour") == "5h"
    assert usage_window_name("five_hour", "5h") == "5h"
    assert usage_window_name("weekly", "Weekly") == "7d"
    assert usage_window_name("seven_day", "7d") == "7d"
    assert usage_window_name("weekly", "Fable only", "fable") == "7d Fable"
    assert usage_window_name("daily", "Daily") == "Daily"
    assert usage_window_name("monthly", "Monthly") == "Monthly"
    assert usage_window_name("credits", "Credits") == "Credits"
    assert usage_window_name("billing-month", "Organization billing month") == "Organization billing month"
    document = build_state_document(**fixture_inputs())
    assert [w["name"] for w in document["usage"]["providers"][0]["windows"]] == ["5h", "7d"]
    # A model lane with its own id borrows the horizon of the account
    # window it resets with.
    lanes = (
        SimpleNamespace(lane_id="weekly", label="Weekly", remaining_percent=71.0, reset_at=NOW + 86400.0, scope="all", model=None),
        SimpleNamespace(lane_id="fable-only", label="Fable only", remaining_percent=45.0, reset_at=NOW + 86400.0, scope="all", model="fable"),
    )
    usage = SimpleNamespace(
        refreshed_at=NOW, next_refresh_at=None, refreshing=False,
        snapshots=(SimpleNamespace(provider_id="claude", source_instance_id="default", account_label=None, lanes=lanes, state=SimpleNamespace(value="ready"), reason_code=None, action_label=None, observed_at=NOW, input_tokens=0, cached_input_tokens=0, output_tokens=0, estimated_cost_usd=None, credits_remaining=None),),
    )
    from jrbar.core_projection import usage_document

    names = [(w["name"], w["id"], w["resets_at"]) for w in usage_document(usage)["providers"][0]["windows"]]
    assert names == [("7d", "weekly", NOW + 86400.0), ("7d Fable", "fable-only", NOW + 86400.0)]

    # --- scenario: light_why_is_the_documented_vocabulary
    assert light_why(None) == "unknown"
    assert light_why(_glance("attention")) == "waiting"
    assert light_why(_glance("fresh_completion")) == "completed"
    assert light_why(_glance("active")) == "working"
    assert light_why(_glance("rest")) == "idle"
    assert light_why(_glance("unresolved_failure")) == "failed"
    assert light_why(_glance("capacity")) == "capacity"
    assert light_why(_glance("active"), LightFacts(preview=True)) == "preview"
    assert light_why(_glance("active"), LightFacts(display_kind="battery")) == "battery"
    assert light_why(_glance("active"), LightFacts(display_kind="low_battery")) == "battery"
    assert light_why(_glance("active"), LightFacts(display_kind="calendar")) == "calendar"
    assert light_why(_glance("active"), LightFacts(display_kind="reminders")) == "reminder"
    assert light_why(_glance("active"), LightFacts(display_kind="escalation")) == "escalation"
    assert light_why(_glance("active"), LightFacts(display_kind="studio")) == "studio"
    assert light_why(_glance("active"), LightFacts(display_kind="agent")) == "working"
    assert light_why(_glance("active"), LightFacts(dnd_display_admission="none")) == "quiet"
    assert light_why(_glance("active"), LightFacts(dnd_brightness_factor=0.0)) == "quiet"
    assert light_why(_glance("rest"), LightFacts(dimming=("idle_dim",))) == "idle_dim"
    assert light_why(_glance("rest"), LightFacts(dimming=("sleep",))) == "sleep_dim"
    assert light_why(_glance("rest"), LightFacts(dimming=("quiet",))) == "quiet"
    # A dimmed working light is still "working"; the dimming lives in why_detail.
    assert light_why(_glance("active"), LightFacts(dimming=("idle_dim",))) == "working"
    for value in ("idle", "working", "waiting", "completed", "failed", "capacity", "quiet", "sleep_dim", "idle_dim",
                  "battery", "calendar", "reminder", "escalation", "preview", "studio", "unknown"):
        assert value in WHY_VALUES



def test_why_detail_names_the_session_behind_the_light__and_2_more() -> None:
    # --- scenario: why_detail_names_the_session_behind_the_light
    document = build_state_document(**fixture_inputs())
    facts = LightFacts(dimming=("idle_dim", "quiet"), brightness_factor=0.045)
    waiting = why_detail("waiting", sessions=document["sessions"], asks=document["asks"], now=NOW, facts=facts)
    assert waiting["session"] == CODEX_ID and waiting["provider"] == "codex" and waiting["label"] == "sidepulse-core"
    assert waiting["seconds_in_state"] == round(NOW - 1788982800.0, 1)
    assert waiting["dimming"] == ["idle_dim", "quiet"] and waiting["brightness_factor"] == 0.045
    working = why_detail("working", sessions=document["sessions"], asks=document["asks"], now=NOW)
    assert working["session"] == CLAUDE_ID and working["seconds_in_state"] == 1.4
    completed = why_detail(
        "completed", sessions=document["sessions"], asks=(), unseen_completion_ids=(ANTIGRAVITY_ID,), now=NOW
    )
    assert completed["session"] == ANTIGRAVITY_ID and completed["seconds_in_state"] == 41.0
    idle = why_detail(
        "idle",
        sessions=document["sessions"],
        asks=(),
        now=NOW,
        monotonic_now=MONOTONIC_NOW,
        glance=_glance("rest"),
    )
    assert idle["session"] is None and idle["seconds_in_state"] == 30.0
    assert set(idle) == {"session", "label", "provider", "seconds_in_state", "brightness_factor", "dimming"}
    lights = build_lights_document(
        {"hardware": SurfaceFacts(program="off", led_count=8, why="waiting", why_detail=waiting)},
        linked=True,
        devices_linked=False,
    )
    assert lights["surfaces"]["hardware"]["why_detail"]["session"] == CODEX_ID
    assert lights["devices_linked"] is False

    # --- scenario: install_probe_sessions_are_not_sessions
    inputs = fixture_inputs()
    probe = _status(agent_id="codex:session:jrbar-install-probe", session_id="jrbar-install-probe", provider="codex", display_name="Codex jrbar-install-probe", work_key="wk-probe")
    inputs["snapshot"] = SimpleNamespace(
        aggregate=inputs["snapshot"].aggregate,
        statuses=(*inputs["snapshot"].statuses, probe),
        stale_statuses=inputs["snapshot"].stale_statuses,
        collected_at=inputs["snapshot"].collected_at,
    )
    document = build_state_document(**inputs)
    assert all(not row["id"].endswith("-install-probe") for row in document["sessions"])
    assert document["aggregate"]["total"] == 3

    # --- scenario: only_a_real_end_event_on_a_living_session_reads_completed
    """`completed` is the green check, and it is a claim about the provider.

    A completion the collector merely inferred, or a process that died
    without ever sending an end event, reads `ended`: grey, no check.
    `stale` says the source stopped delivering.
    """
    assert lifecycle_for_mode(AgentMode.COMPLETED, stale=True, event_name="Stop") == "completed"
    assert lifecycle_for_mode(AgentMode.COMPLETED, stale=True, event_name="SessionEnd") == "completed"
    assert lifecycle_for_mode(AgentMode.COMPLETED, stale=False, event_name="Stop", process_alive=True) == "completed"
    # An inferred completion (a notification that read as done) never claims it.
    assert lifecycle_for_mode(AgentMode.COMPLETED, stale=True, event_name="Notification") == "ended"
    assert lifecycle_for_mode(AgentMode.ENDED_UNCONFIRMED, stale=True, event_name="PostToolUse") == "ended"
    assert lifecycle_for_mode(AgentMode.BLOCKED_ERROR, stale=True, event_name="StopFailure") == "failed"
    assert lifecycle_for_mode(AgentMode.WORKING, stale=True, event_name="PostToolUse") == "stale"
    assert lifecycle_for_mode(AgentMode.WORKING, stale=False, event_name="PostToolUse") == "active"



def test_a_finished_one_shot_run_earns_done_even_though_it_has_exited__and_2_more() -> None:
    # --- scenario: a_finished_one_shot_run_earns_done_even_though_it_has_exited
    """`codex exec`, `claude -p` and `pi -p` send a real Stop and SessionEnd
    and then exit. That is the whole life of a one-shot run, and it is
    `completed`; demoting on a dead process meant no such run could ever
    earn the check."""

    for event in ("Stop", "SessionEnd", "SubagentStop"):
        assert (
            lifecycle_for_mode(
                AgentMode.COMPLETED,
                stale=True,
                event_name=event,
                process_alive=False,
                provider_ended=True,
            )
            == "completed"
        ), event
        # The registry may have nothing to say (record pruned, never
        # written); the provider's own event still wins.
        assert (
            lifecycle_for_mode(
                AgentMode.COMPLETED, stale=True, event_name=event, process_alive=False
            )
            == "completed"
        ), event

    # --- scenario: a_process_that_died_without_an_end_event_is_ended_not_done
    """The liveness sweep's synthetic `SessionEnd` looks exactly like a real
    one on the wire; `provider_ended=False` is what tells them apart."""

    assert (
        lifecycle_for_mode(
            AgentMode.COMPLETED,
            stale=True,
            event_name="SessionEnd",
            process_alive=False,
            provider_ended=False,
        )
        == "ended"
    )
    assert (
        lifecycle_for_mode(
            AgentMode.COMPLETED,
            stale=True,
            event_name="SubagentStop",
            process_alive=False,
            provider_ended=False,
        )
        == "ended"
    )
    # Nothing to judge by at all: a dead process is still over, not Done.
    assert (
        lifecycle_for_mode(AgentMode.COMPLETED, stale=True, process_alive=False) == "ended"
    )
    # An inference does not become a claim just because the registry saw a
    # real SessionEnd for the session.
    assert (
        lifecycle_for_mode(
            AgentMode.COMPLETED,
            stale=True,
            event_name="Notification",
            provider_ended=True,
        )
        == "ended"
    )

    # --- scenario: a_one_shot_run_that_exited_reads_done_in_the_document
    row = session_document(
        _status(
            mode=AgentMode.COMPLETED,
            event_name="SessionEnd",
            updated_at=_at(30.0),
        ),
        operator_state=None,
        ask_ids=frozenset(),
        extras=SessionExtras(pid=None, process_alive=False, provider_ended=True),
        workers=0,
    )
    assert row["lifecycle"] == "completed"
    # `mode` paints the check too: a Done row must keep the word.
    assert row["mode"] == "completed"
    assert row["stale"] is False



def test_a_killed_session_reads_ended_in_the_document__and_2_more() -> None:
    # --- scenario: a_killed_session_reads_ended_in_the_document
    row = session_document(
        _status(
            mode=AgentMode.COMPLETED,
            event_name="SessionEnd",
            updated_at=_at(30.0),
        ),
        operator_state=None,
        ask_ids=frozenset(),
        extras=SessionExtras(pid=None, process_alive=False, provider_ended=False),
        workers=0,
    )
    assert row["lifecycle"] == "ended"
    assert row["mode"] == "ended_unconfirmed"

    # --- scenario: a_dead_process_is_ended_and_stale_in_the_document_not_done
    status = _status(
        agent_id=ANTIGRAVITY_ID,
        provider="antigravity",
        mode=AgentMode.COMPLETED,
        event_name="Notification",
        session_id="8a1c2e3f-5b6d-4c7e-9f0a-1b2c3d4e5f6a",
        updated_at=_at(60.0),
    )
    row = session_document(
        status,
        operator_state=None,
        ask_ids=frozenset(),
        extras=SessionExtras(pid=None, process_alive=False),
        workers=0,
    )
    assert row["lifecycle"] == "ended" and row["stale"] is True
    # The app reads `mode` too, and `completed` there would still paint the
    # green check; a demoted row must not carry the word.
    assert row["mode"] == "ended_unconfirmed"
    assert row["pid"] is None
    # Nothing looked at the registry: the older, looser reading stands.
    unknown = session_document(
        _status(mode=AgentMode.COMPLETED, event_name="Stop", updated_at=_at(60.0)),
        operator_state=None,
        ask_ids=frozenset(),
        extras=None,
        workers=0,
    )
    assert unknown["lifecycle"] == "completed" and unknown["mode"] == "completed"

    # --- scenario: a_session_whose_process_is_alive_is_never_ended
    """Liveness beats silence.

    ``ended_unconfirmed`` is what the collector says when a working session
    stops sending hooks past its window -- "probably over, nobody said so",
    which was the best guess available when a silence timer was the only
    evidence. The process registry knows better: it can see the agent's own
    process. A long tool run that says nothing for twenty minutes is not a
    dead session, and the panel must not call it one.
    """

    for event in (None, "PreToolUse", "PostToolUse"):
        assert (
            lifecycle_for_mode(
                AgentMode.ENDED_UNCONFIRMED, stale=False, event_name=event, process_alive=True
            )
            == "active"
        ), event
        # Old information about a live process is stale, never ended.
        assert (
            lifecycle_for_mode(
                AgentMode.ENDED_UNCONFIRMED, stale=True, event_name=event, process_alive=True
            )
            == "stale"
        ), event
    # Being alive is not a finish either: a live process never wins the check.
    assert (
        lifecycle_for_mode(
            AgentMode.COMPLETED, stale=False, event_name="Notification", process_alive=True
        )
        == "active"
    )



def test_the_ended_rule_still_holds_for_a_process_that_is_gone__and_2_more() -> None:
    # --- scenario: the_ended_rule_still_holds_for_a_process_that_is_gone
    """The fix the liveness rule must not undo: only ``process_alive is
    True`` outvotes the silence timer. "Nobody looked" and "the process is
    gone" both still read ``ended``."""

    for alive in (None, False):
        assert (
            lifecycle_for_mode(
                AgentMode.ENDED_UNCONFIRMED, stale=True, event_name="PostToolUse", process_alive=alive
            )
            == "ended"
        ), alive
    # The sweep's synthetic end on a dead process is still not a completion.
    assert (
        lifecycle_for_mode(
            AgentMode.COMPLETED,
            stale=True,
            event_name="SessionEnd",
            process_alive=False,
            provider_ended=False,
        )
        == "ended"
    )

    # --- scenario: a_live_but_silent_session_reads_working_in_the_document
    """What the panel says: Working, with ``since`` carrying how long it has
    been quiet. The mode travels beside the lifecycle and the app reads
    whichever is more definite, so a row that is not over must not still say
    ``ended_unconfirmed`` -- `SessionActivity.reduce` would print "Idle" and
    the aggregate would drop it from ``active``."""

    row = session_document(
        _status(mode=AgentMode.ENDED_UNCONFIRMED, event_name="PreToolUse", updated_at=_at(20 * 60.0)),
        operator_state=None,
        ask_ids=frozenset(),
        extras=SessionExtras(pid=4242, process_alive=True),
        workers=0,
    )
    assert row["lifecycle"] == "active"
    assert row["mode"] == "working"
    assert row["stale"] is False
    assert row["pid"] == 4242
    # The header counts it, so the strip and the Dot keep showing work.
    counts = aggregate_counts([row])
    assert counts["active"] == 1 and counts["total"] == 1
    assert aggregate_mode(counts) == "working"

    # --- scenario: a_live_but_silent_session_is_not_marked_stale_or_aged_out
    """The third way to lose a running session, after "Ended" and "not
    active": `session_visibility` drops a **stale** row from the list ten
    quiet minutes after its last event. A row whose process the registry
    just found in the table is old, not unvouched -- so it stays listed,
    however long the tool run takes, and disappears only when the process
    does."""

    quiet = _status(
        mode=AgentMode.WORKING,
        event_name="PreToolUse",
        stale=True,
        updated_at=_at(45 * 60.0),
    )
    row = session_document(
        quiet,
        operator_state=None,
        ask_ids=frozenset(),
        extras=SessionExtras(pid=4242, process_alive=True),
        workers=0,
    )
    assert row["stale"] is False and row["lifecycle"] == "active"
    listed, hidden, _ = filter_visible_sessions([row], now=NOW)
    assert listed == [row] and hidden == 0

    # A finished row on the same live process keeps its own clock: an open
    # terminal must not pin "Done" on screen for ever.
    done = session_document(
        _status(mode=AgentMode.COMPLETED, event_name="Stop", stale=True, updated_at=_at(45 * 60.0)),
        operator_state=None,
        ask_ids=frozenset(),
        extras=SessionExtras(pid=4242, process_alive=True),
        workers=0,
    )
    assert done["stale"] is True and done["lifecycle"] == "completed"
    assert filter_visible_sessions([done], now=NOW)[0] == []



def test_a_killed_session_still_reads_ended_in_the_document() -> None:
    """The same row with the process gone: unchanged."""

    row = session_document(
        _status(mode=AgentMode.ENDED_UNCONFIRMED, event_name="PreToolUse", updated_at=_at(20 * 60.0)),
        operator_state=None,
        ask_ids=frozenset(),
        extras=SessionExtras(pid=None, process_alive=False),
        workers=0,
    )
    assert row["lifecycle"] == "ended"
    assert row["mode"] == "ended_unconfirmed"
    assert aggregate_counts([row])["active"] == 0


def _visibility_inputs(**overrides) -> dict:
    """The owner's screenshot as a snapshot: live work, plus rows long over."""
    live = _status(updated_at=_at(20.0))
    worker = _status(
        agent_id=CLAUDE_WORKER_ID,
        display_name="worker",
        mode=AgentMode.WORKING,
        updated_at=_at(25.0),
        work_key="wk-claude-worker",
    )
    fresh_completion = _status(
        provider="antigravity",
        agent_id=ANTIGRAVITY_ID,
        session_id="8a1c2e3f-5b6d-4c7e-9f0a-1b2c3d4e5f6a",
        mode=AgentMode.COMPLETED,
        event_name="Stop",
        updated_at=_at(3.5 * 60.0),
        stale=True,
        work_key="wk-antigravity",
    )
    aged_completion = _status(
        provider="codex",
        agent_id=CODEX_ID,
        session_id="0f3b2c9a-71d4-4e0e-9a8e-2c1d5f6a7b8c",
        mode=AgentMode.COMPLETED,
        event_name="Stop",
        updated_at=_at(41.0 * 60.0),
        stale=True,
        work_key="wk-codex",
    )
    ancient_idle = _status(
        provider="devin",
        agent_id="devin:session:metal-cl",
        session_id="metal-cl",
        mode=AgentMode.IDLE_READY,
        event_name="SessionStart",
        updated_at=_at(54.4 * 60.0),
        stale=True,
        work_key="wk-devin",
    )
    snapshot = SimpleNamespace(
        aggregate=SimpleNamespace(mode=AgentMode.WORKING),
        statuses=(live, worker),
        stale_statuses=(fresh_completion, aged_completion, ancient_idle),
        collected_at=datetime.fromtimestamp(NOW, tz=timezone.utc),
    )
    inputs = dict(
        now=NOW,
        generation=1,
        snapshot=snapshot,
        ask_statuses=[],
        unseen_completion_ids=frozenset({ANTIGRAVITY_ID, CODEX_ID}),
    )
    inputs.update(overrides)
    return inputs


def test_state_sessions_hold_only_live_rows_and_fresh_completions__and_2_more() -> None:
    # --- scenario: state_sessions_hold_only_live_rows_and_fresh_completions
    document = build_state_document(**_visibility_inputs())

    assert [session["id"] for session in document["sessions"]] == [
        CLAUDE_ID,
        CLAUDE_WORKER_ID,
        ANTIGRAVITY_ID,
    ]
    # Two main rows are older than their windows; History has them.
    assert document["hidden_count"] == 2
    # Only the completion still on screen counts as news.
    assert document["unseen_completions"] == [ANTIGRAVITY_ID]
    assert document["aggregate"]["ready"] == 1
    assert document["aggregate"]["total"] == 2

    # --- scenario: acknowledged_rows_leave_the_list_and_come_back_on_undo
    from jrbar.capacity_types import SourceKey
    from jrbar.clear_agents import CompletionPresentationKey

    source = SourceKey("antigravity", "hooks", "local", "agent_events")
    acknowledged = (CompletionPresentationKey(source, ANTIGRAVITY_ID, "Stop", NOW - 3.5 * 60.0),)

    cleared = build_state_document(**_visibility_inputs(acknowledged_keys=acknowledged))
    assert [session["id"] for session in cleared["sessions"]] == [CLAUDE_ID, CLAUDE_WORKER_ID]
    assert cleared["hidden_count"] == 3
    assert cleared["unseen_completions"] == [] and cleared["aggregate"]["ready"] == 0

    # `undo_clear` drops the receipt; visibility is recomputed from it.
    restored = build_state_document(**_visibility_inputs(acknowledged_keys=()))
    assert [session["id"] for session in restored["sessions"]] == [
        CLAUDE_ID,
        CLAUDE_WORKER_ID,
        ANTIGRAVITY_ID,
    ]

    # --- scenario: a_completion_drops_out_when_the_clock_passes_twenty_minutes
    """A test clock, not twenty minutes of waiting."""
    listed = build_state_document(**_visibility_inputs(now=NOW + 16 * 60.0))
    assert ANTIGRAVITY_ID in {session["id"] for session in listed["sessions"]}

    gone = build_state_document(**_visibility_inputs(now=NOW + 17.5 * 60.0))
    assert ANTIGRAVITY_ID not in {session["id"] for session in gone["sessions"]}
    assert gone["unseen_completions"] == [] and gone["aggregate"]["ready"] == 0
    # Three main rows are now only in History; the live pair, which the
    # collector still says is delivering, is untouched by the clock.
    assert [session["id"] for session in gone["sessions"]] == [CLAUDE_ID, CLAUDE_WORKER_ID]
    assert gone["hidden_count"] == 3



def test_a_quiet_session_leaves_the_list_ten_minutes_after_its_last_event__and_2_more() -> None:
    # --- scenario: a_quiet_session_leaves_the_list_ten_minutes_after_its_last_event
    """A row the source stopped delivering: ten minutes, then History.

    A row still being delivered is not on this clock -- a long tool call
    goes quiet for a while and is still work in progress.
    """
    quiet = _status(
        provider="devin",
        agent_id="devin:session:lapis-fl",
        session_id="lapis-fl",
        mode=AgentMode.WORKING,
        event_name="PostToolUse",
        updated_at=_at(0.0),
        stale=True,
        work_key="wk-devin",
    )
    snapshot = SimpleNamespace(
        aggregate=SimpleNamespace(mode=AgentMode.WORKING),
        statuses=(),
        stale_statuses=(quiet,),
        collected_at=datetime.fromtimestamp(NOW, tz=timezone.utc),
    )
    common = dict(generation=1, snapshot=snapshot, ask_statuses=[], unseen_completion_ids=frozenset())

    listed = build_state_document(now=NOW + 9 * 60.0, **common)
    assert [session["id"] for session in listed["sessions"]] == ["devin:session:lapis-fl"]
    assert listed["sessions"][0]["lifecycle"] == "stale" and listed["hidden_count"] == 0

    gone = build_state_document(now=NOW + 11 * 60.0, **common)
    assert gone["sessions"] == [] and gone["hidden_count"] == 1

    # --- scenario: seconds_in_state_is_a_duration_never_a_clock_reading
    """``lights.surfaces.*.why_detail.seconds_in_state`` read 1788869798.0.

    A light with no session behind it (a preview, an idle strip) fell back
    to the glance's ``relay_epoch``, which is a ``time.monotonic()``
    reading, and subtracted it from a wall-clock ``now``. The app rendered
    the difference as "20704 d".
    """

    document = build_state_document(**fixture_inputs())
    glance = _glance("rest")

    # The live shape: a monotonic relay epoch, a wall-clock now, no session.
    with_monotonic = why_detail(
        "preview", sessions=document["sessions"], asks=(), now=NOW, monotonic_now=MONOTONIC_NOW, glance=glance
    )
    assert with_monotonic["session"] is None
    assert with_monotonic["seconds_in_state"] == 30.0

    # Without a monotonic reading there is no honest answer, and a wrong
    # one is worse than none: the field says nothing rather than 56 years.
    without_monotonic = why_detail(
        "preview", sessions=document["sessions"], asks=(), now=NOW, glance=glance
    )
    assert without_monotonic["seconds_in_state"] is None

    # Even handed both clocks the wrong way round, nothing absurd escapes.
    crossed = why_detail(
        "preview",
        sessions=document["sessions"],
        asks=(),
        now=NOW,
        monotonic_now=NOW,
        glance=_glance("rest", relay_epoch=MONOTONIC_NOW),
    )
    assert crossed["seconds_in_state"] is None

    # A session-backed light still measures wall clock against wall clock.
    working = why_detail(
        "working", sessions=document["sessions"], asks=(), now=NOW, monotonic_now=MONOTONIC_NOW
    )
    assert working["session"] == CLAUDE_ID and working["seconds_in_state"] == 1.4

    # --- scenario: duration_helpers_refuse_a_mixed_clock_subtraction
    assert duration_since(NOW, NOW - 90.0) == 90.0
    # A timestamp a hair in the future is clock skew, not a negative wait.
    assert duration_since(NOW, NOW + 5.0) == 0.0
    assert duration_since(NOW, None) is None and duration_since(None, NOW) is None
    # The live defect: a monotonic reading against a wall clock.
    assert duration_since(NOW, MONOTONIC_NOW) is None
    assert duration_since(NOW, 0.0) is None
    assert duration_since(NOW, NOW - MAX_DURATION_SECONDS + 10.0) is not None

    assert bounded_duration(42.34) == 42.3
    assert bounded_duration(-3.0) == 0.0
    assert bounded_duration(MAX_DURATION_SECONDS + 1.0) is None
    assert bounded_duration(float("inf")) is None
    assert bounded_duration(None) is None
    assert bounded_duration(1.23456, digits=None) == 1.23456



def test_no_duration_shaped_field_in_state_can_claim_a_lifetime__and_2_more() -> None:
    # --- scenario: no_duration_shaped_field_in_state_can_claim_a_lifetime
    """The sweep the first defect earned: every seconds-shaped field."""

    inputs = fixture_inputs()
    # An intake report whose age came off the wrong clock.
    inputs["intake_report"] = SimpleNamespace(
        providers=(
            SimpleNamespace(provider="claude", installed=True, stuck=False, delivering=True, heard_age_seconds=1.4),
            SimpleNamespace(provider="codex", installed=True, stuck=False, delivering=True, heard_age_seconds=NOW),
        ),
        hook_state=SimpleNamespace(code=SimpleNamespace(value="configured")),
        source_health=SimpleNamespace(code=SimpleNamespace(value="ok")),
        silence_seconds=1.4,
    )
    document = build_state_document(**inputs)
    sources = document["health"]["sources"]
    assert sources["claude"]["heard_age_seconds"] == 1.4
    assert sources["codex"]["heard_age_seconds"] is None

    def durations(node, path=""):
        if isinstance(node, dict):
            for key, value in node.items():
                yield from durations(value, f"{path}.{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                yield from durations(value, f"{path}[{index}]")
        elif isinstance(node, (int, float)) and not isinstance(node, bool):
            if path.endswith("_seconds") or path.endswith("seconds_in_state"):
                yield path, float(node)

    for path, value in durations(document):
        if path.endswith("silence_seconds"):
            continue  # A policy window, not an elapsed time.
        assert 0.0 <= value <= MAX_DURATION_SECONDS, f"{path} is not a duration: {value}"

    # --- scenario: an_ask_always_names_a_session_the_document_lists
    """Live: an ask for ``claude:session:5facd783…`` whose session had
    already been dropped from ``state.sessions``. The header counted it and
    the strip pulsed amber with no row to show for it."""

    # The session went quiet 40 minutes ago -- far past every window -- and
    # is still the one the daemon is asking the owner about.
    asking = _status(
        provider="claude",
        agent_id="claude:session:5facd783",
        session_id="5facd783",
        display_name="jr-bar-b7",
        mode=AgentMode.WAITING_FOR_INPUT,
        event_name="PermissionRequest",
        updated_at=_at(40 * 60.0),
        tool_name="Bash",
        message="Run: rm -rf build",
        stale=True,
        work_key="wk-asking",
    )
    snapshot = SimpleNamespace(
        aggregate=SimpleNamespace(mode=AgentMode.WAITING_FOR_INPUT),
        statuses=(),
        stale_statuses=(asking,),
        collected_at=datetime.fromtimestamp(NOW, tz=timezone.utc),
    )
    pinned = build_state_document(
        now=NOW,
        generation=1,
        snapshot=snapshot,
        ask_statuses=[asking],
        unseen_completion_ids=frozenset(),
    )
    assert [session["id"] for session in pinned["sessions"]] == ["claude:session:5facd783"]
    assert pinned["hidden_count"] == 0
    assert [ask["session"] for ask in pinned["asks"]] == ["claude:session:5facd783"]
    assert pinned["aggregate"]["mode"] == "needs_you" and pinned["aggregate"]["needs_you"] == 1

    # Without the ask the same row is forty minutes of history.
    unpinned = build_state_document(
        now=NOW,
        generation=1,
        snapshot=snapshot,
        ask_statuses=[],
        unseen_completion_ids=frozenset(),
    )
    assert unpinned["sessions"] == [] and unpinned["hidden_count"] == 1
    assert unpinned["aggregate"]["mode"] == "idle"

    # An ask whose session the snapshot no longer carries at all cannot be
    # pinned, so it is dropped rather than left dangling.
    gone = build_state_document(
        now=NOW,
        generation=1,
        snapshot=SimpleNamespace(
            aggregate=SimpleNamespace(mode=AgentMode.WAITING_FOR_INPUT),
            statuses=(),
            stale_statuses=(),
            collected_at=datetime.fromtimestamp(NOW, tz=timezone.utc),
        ),
        ask_statuses=[asking],
        unseen_completion_ids=frozenset(),
    )
    assert gone["asks"] == [] and gone["sessions"] == []
    assert gone["aggregate"]["needs_you"] == 0 and gone["aggregate"]["mode"] == "idle"

    # --- scenario: an_ask_outranks_a_clear_receipt
    """A widened ``clear_completed`` hid stale rows, an open ask included."""
    from jrbar.capacity_types import SourceKey
    from jrbar.clear_agents import CompletionPresentationKey

    asking = _status(
        provider="codex",
        agent_id=CODEX_ID,
        session_id="0f3b2c9a-71d4-4e0e-9a8e-2c1d5f6a7b8c",
        mode=AgentMode.WAITING_FOR_INPUT,
        event_name="PermissionRequest",
        updated_at=_at(30.0),
        message="Run: rm -rf build",
        work_key="wk-codex",
    )
    snapshot = SimpleNamespace(
        aggregate=SimpleNamespace(mode=AgentMode.WAITING_FOR_INPUT),
        statuses=(asking,),
        stale_statuses=(),
        collected_at=datetime.fromtimestamp(NOW, tz=timezone.utc),
    )
    source = SourceKey("codex", "hooks", "local", "agent_events")
    document = build_state_document(
        now=NOW,
        generation=1,
        snapshot=snapshot,
        ask_statuses=[asking],
        unseen_completion_ids=frozenset(),
        acknowledged_keys=(CompletionPresentationKey(source, CODEX_ID, "Stop", NOW),),
    )
    assert [session["id"] for session in document["sessions"]] == [CODEX_ID]
    assert [ask["session"] for ask in document["asks"]] == [CODEX_ID]



def test_a_pinned_worker_keeps_its_parent_listed() -> None:
    """An orphan ask one level down is the same defect."""
    parent = _status(
        agent_id=CLAUDE_ID,
        mode=AgentMode.IDLE_READY,
        event_name="SessionStart",
        updated_at=_at(45 * 60.0),
        stale=True,
        work_key="wk-claude",
    )
    worker = _status(
        agent_id=CLAUDE_WORKER_ID,
        display_name="worker",
        mode=AgentMode.WAITING_FOR_INPUT,
        event_name="PermissionRequest",
        updated_at=_at(45 * 60.0),
        message="Run: rm -rf build",
        stale=True,
        work_key="wk-claude-worker",
    )
    document = build_state_document(
        now=NOW,
        generation=1,
        snapshot=SimpleNamespace(
            aggregate=SimpleNamespace(mode=AgentMode.WAITING_FOR_INPUT),
            statuses=(),
            stale_statuses=(parent, worker),
            collected_at=datetime.fromtimestamp(NOW, tz=timezone.utc),
        ),
        ask_statuses=[worker],
        unseen_completion_ids=frozenset(),
    )
    listed = [session["id"] for session in document["sessions"]]
    assert listed == [CLAUDE_ID, CLAUDE_WORKER_ID]
    assert [ask["session"] for ask in document["asks"]] == [CLAUDE_WORKER_ID]


def _random_statuses(rng, count: int) -> tuple[list, list, list]:
    """A pseudo-random world: live, stale and finished rows of every mode."""
    modes = list(AgentMode)
    live, stale, asks = [], [], []
    for index in range(count):
        mode = rng.choice(modes)
        is_stale = rng.random() < 0.4
        provider = rng.choice(("claude", "codex", "antigravity", "devin"))
        status = _status(
            provider=provider,
            agent_id=f"{provider}:session:{index:04d}",
            session_id=f"{index:04d}",
            display_name=f"row-{index}",
            mode=mode,
            event_name=rng.choice(("Stop", "PreToolUse", "PermissionRequest", "SessionEnd", "Notification")),
            updated_at=_at(rng.choice((0.5, 30.0, 4 * 60.0, 12 * 60.0, 25 * 60.0, 90 * 60.0))),
            tool_name=None,
            message=None,
            stale=is_stale,
            work_key=f"wk-{index}",
        )
        (stale if is_stale else live).append(status)
        if mode is AgentMode.WAITING_FOR_INPUT and rng.random() < 0.7:
            asks.append(status)
    return live, stale, asks


def test_the_aggregate_is_always_derivable_from_the_rows() -> None:
    """Live: ``"working"`` with ``active: 0``, and ``"needs_you"`` while no
    listed session had an ask. The header word came from the collector's
    aggregate over sessions the panel could not see.

    The property, over generated session sets: the counts are a function of
    the rows the document carries, and the mode is a function of the counts.
    """
    for seed in range(40):
        import random

        rng = random.Random(seed)
        live, stale, asks = _random_statuses(rng, rng.randint(0, 14))
        document = build_state_document(
            now=NOW,
            generation=1,
            snapshot=SimpleNamespace(
                # Deliberately unrelated to the rows: it must get no vote.
                aggregate=SimpleNamespace(mode=rng.choice(list(AgentMode))),
                statuses=tuple(live),
                stale_statuses=tuple(stale),
                collected_at=datetime.fromtimestamp(NOW, tz=timezone.utc),
            ),
            ask_statuses=asks,
            unseen_completion_ids=frozenset(
                status.agent_id for status in (*live, *stale) if rng.random() < 0.5
            ),
        )
        aggregate = document["aggregate"]
        sessions = document["sessions"]
        listed_ids = {session["id"] for session in sessions}

        recomputed = aggregate_counts(
            sessions, asks=document["asks"], ready_ids=document["unseen_completions"]
        )
        assert {key: aggregate[key] for key in recomputed} == recomputed
        assert aggregate["mode"] == aggregate_mode(recomputed)

        # The invariant the counts rest on: no ask without its row.
        assert all(ask["session"] in listed_ids for ask in document["asks"])
        assert all(identifier in listed_ids for identifier in document["unseen_completions"])

        # Each count says what it claims about the rows the app receives.
        mains = [session for session in sessions if session["kind"] == "main"]
        assert aggregate["total"] == len(mains)
        assert aggregate["needs_you"] == len(document["asks"])
        assert aggregate["active"] == sum(
            1 for row in mains if row["mode"] in {"working", "tool_running", "long_task_progress"} and not row["stale"]
            and not row.get("quiet")
        )
        assert aggregate["failed"] == sum(
            1 for row in mains if row["lifecycle"] == "failed" and not row["stale"]
            and row.get("failure_signal_until") is not None
        )
        assert aggregate["ready"] == len(document["unseen_completions"])

        # And the word never contradicts them.
        if aggregate["mode"] == "needs_you":
            assert aggregate["needs_you"] > 0
        if aggregate["mode"] == "working":
            assert aggregate["active"] > 0 and aggregate["needs_you"] == 0 and aggregate["failed"] == 0
        if aggregate["mode"] == "failed":
            assert aggregate["failed"] > 0 and aggregate["needs_you"] == 0
        if aggregate["mode"] == "done":
            assert aggregate["ready"] > 0 and aggregate["active"] == 0
        if aggregate["mode"] == "idle":
            assert not any(aggregate[key] for key in ("needs_you", "active", "ready", "failed"))


def test_session_rows_carry_the_separated_axes() -> None:
    # The tank's planner reads review/freshness off state.sessions — the
    # same session_axes the roster rows carry.
    row = session_document(
        _status(
            mode=AgentMode.COMPLETED,
            event_name="SessionEnd",
            updated_at=_at(30.0),
        ),
        operator_state=None,
        ask_ids=frozenset(),
        extras=SessionExtras(pid=None, process_alive=False, provider_ended=True),
        workers=0,
        acknowledged=False,
    )
    assert row["axes"] == {
        "outcome": "succeeded",
        "review": "unreviewed",
        "freshness": "live",
    }

    acknowledged = session_document(
        _status(
            mode=AgentMode.COMPLETED,
            event_name="SessionEnd",
            updated_at=_at(30.0),
        ),
        operator_state=None,
        ask_ids=frozenset(),
        extras=SessionExtras(pid=None, process_alive=False, provider_ended=True),
        workers=0,
        acknowledged=True,
    )
    assert acknowledged["axes"]["review"] == "reviewed"

    stale_row = session_document(
        _status(mode=AgentMode.WORKING, updated_at=None),
        operator_state=None,
        ask_ids=frozenset(),
        extras=SessionExtras(pid=None, process_alive=False, provider_ended=False),
        workers=0,
    )
    assert stale_row["axes"]["freshness"] in {"delayed", "unknown"}


def test_a_source_names_the_moment_it_was_last_heard() -> None:
    """``heard_at`` is the last accepted event's epoch: it stays put between
    events, where ``heard_age_seconds`` ticks in every frame."""
    inputs = fixture_inputs()
    inputs["intake_report"] = SimpleNamespace(
        providers=(
            SimpleNamespace(
                provider="claude", installed=True, stuck=False, delivering=True,
                heard_age_seconds=1.4, event_accepted_at=NOW - 1.4,
            ),
            SimpleNamespace(
                provider="pi", installed=False, stuck=False, delivering=False,
                heard_age_seconds=None, event_accepted_at=None,
            ),
        ),
        hook_state=SimpleNamespace(code=SimpleNamespace(value="configured")),
        source_health=SimpleNamespace(code=SimpleNamespace(value="ok")),
        silence_seconds=1.4,
    )
    sources = build_state_document(**inputs)["health"]["sources"]
    assert sources["claude"]["heard_at"] == pytest.approx(NOW - 1.4)
    assert sources["claude"]["heard_age_seconds"] == 1.4
    assert sources["pi"]["heard_at"] is None


def _usage_state_with(*lanes: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(
        refreshed_at=NOW, next_refresh_at=None, refreshing=False,
        snapshots=(
            SimpleNamespace(
                provider_id="claude", source_instance_id="default", account_label=None,
                state=SimpleNamespace(value="stale"), reason_code=None, action_label=None,
                observed_at=NOW - 20000.0, input_tokens=0, cached_input_tokens=0,
                output_tokens=0, estimated_cost_usd=None, credits_remaining=None,
                lanes=tuple(lanes),
            ),
        ),
    )


@pytest.mark.parametrize("instance", ["default", "work"])
def test_forecast_projection_uses_current_account_history(instance: str) -> None:
    buffer = UsageSampleBuffer()
    for offset in range(60, -1, -5):
        for account in (None, "account-A"):
            buffer.record("claude", "five_hour", 40.0 - offset / 6.0,
                          at=NOW - offset * 60.0, instance=instance,
                          account_discriminator=account)
    state = _usage_state_with(_measured_lane("five_hour", "5h", 60.0, NOW + 3600))
    snapshot = state.snapshots[0]
    snapshot.state = SimpleNamespace(value="ready")
    snapshot.source_instance_id = instance
    snapshot.account_discriminator = "account-B"
    fresh = usage_document(state, usage_samples=buffer, now=NOW)["providers"][0]
    assert fresh["forecast"]["pace"] == "guarded"
    assert fresh["forecast"]["samples"] == 0
    snapshot.account_discriminator = "account-A"
    stable = usage_document(state, usage_samples=buffer, now=NOW)["providers"][0]
    assert stable["forecast"]["rate_pct_per_hour"] == pytest.approx(10.0)
    assert stable["forecast"]["samples"] == 13


def _measured_lane(lane_id: str, label: str, remaining: float, reset_at: float | None):
    return SimpleNamespace(
        lane_id=lane_id, label=label, remaining_percent=remaining, reset_at=reset_at,
        scope="account", model=None, bindable=True,
    )


def test_constrained_skips_a_window_whose_reset_has_passed__and_2_more() -> None:
    # --- scenario: constrained_skips_a_window_whose_reset_has_passed
    lapsed = _measured_lane("five_hour", "5h", 3.0, NOW - 10800.0)
    live = _measured_lane("seven_day", "7d", 60.0, NOW + 86400.0)

    provider = usage_document(_usage_state_with(lapsed, live), usage_samples=None, now=NOW)[
        "providers"
    ][0]

    assert provider["constrained"] == {
        "id": "seven_day", "name": "7d", "used_pct": 40.0,
        "resets_at": NOW + 86400.0, "reason": "only_measured", "candidates": 1,
    }
    # The elapsed window keeps its history without presenting it as current.
    assert [window["id"] for window in provider["windows"]] == ["five_hour", "seven_day"]
    assert provider["windows"][0]["used_pct"] is None
    assert provider["windows"][0]["last_used_pct"] == 97.0
    assert provider["windows"][0]["elapsed"] is True
    assert provider["windows"][0]["resets_at"] == NOW - 10800.0
    json.dumps(provider)

    # --- scenario: constrained_is_null_when_every_window_has_lapsed
    only_lapsed = usage_document(
        _usage_state_with(lapsed), usage_samples=None, now=NOW
    )["providers"][0]
    assert only_lapsed["constrained"] is None
    assert only_lapsed["windows"][0]["used_pct"] is None
    assert only_lapsed["windows"][0]["last_used_pct"] == 97.0

    # --- scenario: without_a_clock_the_old_pick_is_unchanged
    untimed = usage_document(_usage_state_with(lapsed, live))["providers"][0]
    assert untimed["constrained"]["id"] == "five_hour"
    assert untimed["constrained"]["candidates"] == 2


def test_constrained_lapse_boundary_is_strict_and_no_reset_never_lapses() -> None:
    at_reset = _measured_lane("five_hour", "5h", 3.0, NOW)
    open_ended = _measured_lane("credits", "Credits", 50.0, None)
    after = _measured_lane("seven_day", "7d", 80.0, NOW + 1.0)

    provider = usage_document(
        _usage_state_with(at_reset, open_ended, after), usage_samples=None, now=NOW
    )["providers"][0]

    assert provider["constrained"]["id"] == "credits"
    assert provider["constrained"]["candidates"] == 2


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _decide_lane_ask(*, session_id: str = "codex-session-1"):
    """One Codex permission ask on its real request key, with the pieces the
    projection reads for it: a broker that has not parked it yet, the store
    of what every PermissionRequest wanted to run, the negotiated contract
    and a Terminal host that can prove its focused tab (so the keystroke
    path would call the ask answerable)."""
    text = json.dumps(
        {
            "hook_event_name": "PermissionRequest",
            "session_id": session_id,
            "turn_id": "turn-7",
            "cwd": "/work/project",
            "tool_name": "Bash",
            "tool_input": {"command": "rm -rf build"},
        }
    )
    facts = permission_facts("codex", text)
    assert facts is not None
    source = next(
        source
        for source in negotiated_provider_sources()
        if source.source_key.provider_id == "codex" and source.source_key.capability_id == "live_agent_events"
    )
    work_key = WorkKey(source.source_key, WorkIdentifier(facts.work_id))
    request = SimpleNamespace(
        key=RequestKey(work_key, RequestIdentifier(facts.request_id)),
        request_kind=RequestKind.PERMISSION,
        opened_at_epoch=NOW - 30.0,
        phase=SimpleNamespace(value="live_waiting"),
    )
    clock = _Clock()
    broker = DecisionBroker(clock=clock, wall_clock=lambda: NOW, watching=lambda _facts, _pid: False)
    previews = AskPreviews(clock=clock)
    assert previews.note("codex", text)

    def document(*, for_work_key: object = work_key, operator_request: object = request) -> dict:
        status = _status(
            provider="codex",
            agent_id=CODEX_ID,
            mode=AgentMode.WAITING_FOR_INPUT,
            event_name="PermissionRequest",
            work_key=for_work_key,
            message="Run: rm -rf build",
        )
        return ask_document(
            status,
            SimpleNamespace(requests=(operator_request,), works=()),
            with_session=False,
            answer_contracts={source.source_key: source.contract},
            has_answer_handler=lambda _invocation: True,
            host_bundle_ids=frozenset({"com.apple.Terminal"}),
            decision_lane=broker,
            ask_previews=previews,
        )

    def park_and_answer(verb: DecisionVerb = DecisionVerb.ALLOW) -> None:
        slot = broker.park(facts, wait_limit_seconds=50.0)
        assert slot is not None
        # The hook's connection took the verdict line before the answer
        # waited on it: nothing to sleep on, nothing to join.
        broker.delivered(slot, True)
        assert broker.decide(facts.provider, facts.request_id, verb, work_id=facts.work_id) is DecisionResult.SENT

    return SimpleNamespace(
        facts=facts,
        request=request,
        work_key=work_key,
        clock=clock,
        broker=broker,
        previews=previews,
        document=document,
        park=lambda: broker.park(facts, wait_limit_seconds=50.0),
        park_and_answer=park_and_answer,
    )


def test_a_decided_ask_offers_no_verb_and_keeps_what_it_would_run__and_4_more() -> None:
    lane = _decide_lane_ask()

    # --- scenario: an ask the lane does not hold is unchanged, preview from the ingress
    document = lane.document()
    assert document["answerable"] is True and document["replyable"] is False
    assert document["decision"] is None
    assert document["preview"] == "rm -rf build" and document["risk"] == "destructive"

    # --- scenario: a parked ask that nobody answered yet is unchanged
    assert lane.park() is not None
    parked = lane.document()
    assert parked["answerable"] is True and parked["replyable"] is False
    assert parked["decision"]["decided"] is False and parked["decision"]["hold_until"] > NOW
    assert parked["decision"]["always"] is False and parked["decision"]["choices"] == []
    assert parked["preview"] == "rm -rf build" and parked["risk"] == "destructive"

    # --- scenario: once answered from JR-Bar it offers no Approve and no Deny, and still says what was approved
    lane.broker.release_all()
    lane.park_and_answer()
    decided = lane.document()
    assert decided["answerable"] is False and decided["replyable"] is False
    assert decided["decision"]["decided"] is True and decided["decision"]["choices"] == []
    assert decided["preview"] == "rm -rf build" and decided["risk"] == "destructive"
    # The rest of the card is what it was: the same episode, the same words.
    assert decided["kind"] == parked["kind"] and decided["summary"] == parked["summary"]
    assert decided["opened_at"] == parked["opened_at"] and decided["request"] == parked["request"]
    assert decided["request"] is not None
    json.dumps(decided)

    # --- scenario: a sub-agent's identical call is its own ask, not the answered one
    other_work = WorkKey(lane.work_key.source_key, WorkIdentifier("codex-agent-9"))
    other_request = SimpleNamespace(
        key=RequestKey(other_work, lane.request.key.request_id),
        request_kind=RequestKind.PERMISSION,
        opened_at_epoch=NOW - 5.0,
        phase=SimpleNamespace(value="live_waiting"),
    )
    other = lane.document(for_work_key=other_work, operator_request=other_request)
    assert other["answerable"] is True and other["decision"] is None

    # --- scenario: the agent's own events closing the request (here the cap) give the ask its ordinary flags back
    lane.clock.now += DECIDED_TOMBSTONE_CAP_SECONDS + 1.0
    closed = lane.document()
    assert closed["decision"] is None and closed["answerable"] is True


def test_a_decided_ask_the_ingress_never_previewed_still_reads_as_answered() -> None:
    lane = _decide_lane_ask()
    lane.previews = AskPreviews(clock=lane.clock)
    # The ask's card asks for its preview from the shared store, and a fresh
    # store has none: the decided card keeps the summary the status carries.
    lane.park_and_answer()
    document = ask_document(
        _status(provider="codex", agent_id=CODEX_ID, work_key=lane.work_key, message="Run: rm -rf build"),
        SimpleNamespace(requests=(lane.request,), works=()),
        with_session=True,
        decision_lane=lane.broker,
        ask_previews=lane.previews,
    )
    assert document["session"] == CODEX_ID
    assert document["answerable"] is False and document["replyable"] is False
    assert document["decision"]["decided"] is True
    assert document["preview"] is None and document["risk"] is None
    assert document["summary"] == "Run: rm -rf build"


def _usage_with(snapshot) -> dict:
    usage = SimpleNamespace(
        refreshed_at=NOW, next_refresh_at=None, refreshing=False, snapshots=(snapshot,)
    )
    return usage_document(usage)["providers"][0]


def test_a_real_stale_snapshot_reports_the_old_read_time_beside_the_new_attempt() -> None:
    from jrbar.provider_usage_platform import (
        ProviderSourceState,
        ProviderUsageSnapshot,
        UsageLane,
    )

    lane = UsageLane(
        provider_id="claude", lane_id="five_hour", label="5h", remaining_percent=48.0,
        reset_at=NOW + 600.0, scope="all", model=None, feature=None, bindable=True,
        source_id="claude-oauth",
    )
    stale = ProviderUsageSnapshot(
        provider_id="claude", account_label=None, observed_at=NOW,
        state=ProviderSourceState.STALE, reason_code="rate_limited", action_label="Retry",
        lanes=(lane,), input_tokens=0, cached_input_tokens=0, output_tokens=0,
        model_count=0, estimated_cost_usd=None, cache_savings_usd=None,
        credits_remaining=None, incident=None, read_at=NOW - 18000.0,
    )

    provider = _usage_with(stale)

    assert provider["state"] == "stale"
    assert provider["observed_at"] == NOW
    assert provider["read_at"] == NOW - 18000.0


def test_a_snapshot_without_a_read_time_reports_its_observed_time() -> None:
    # A test double (or an older object) with no `read_at` at all.
    bare = SimpleNamespace(
        provider_id="claude", source_instance_id="default", account_label=None, lanes=(),
        state=SimpleNamespace(value="ready"), reason_code=None, action_label=None,
        observed_at=NOW - 30.0, input_tokens=0, cached_input_tokens=0, output_tokens=0,
        estimated_cost_usd=None, credits_remaining=None,
    )
    assert _usage_with(bare)["read_at"] == NOW - 30.0

    unset = SimpleNamespace(**{**vars(bare), "read_at": None})
    assert _usage_with(unset)["read_at"] == NOW - 30.0

    # No observed time at all: nothing to fall back on, so nothing is claimed.
    nothing = SimpleNamespace(**{**vars(bare), "observed_at": None})
    assert _usage_with(nothing)["read_at"] is None


def test_a_read_time_after_the_attempt_is_clamped_to_the_attempt() -> None:
    later = SimpleNamespace(
        provider_id="claude", source_instance_id="default", account_label=None, lanes=(),
        state=SimpleNamespace(value="ready"), reason_code=None, action_label=None,
        observed_at=NOW - 30.0, read_at=NOW + 500.0, input_tokens=0,
        cached_input_tokens=0, output_tokens=0, estimated_cost_usd=None,
        credits_remaining=None,
    )

    provider = _usage_with(later)

    assert provider["observed_at"] == NOW - 30.0
    assert provider["read_at"] == NOW - 30.0

    junk = SimpleNamespace(**{**vars(later), "read_at": float("nan")})
    assert _usage_with(junk)["read_at"] == NOW - 30.0


def test_lights_strip_transfer_is_optional_and_gains_are_bounded():
    from jrbar.led_status import strip_transfer_metadata

    transfer = strip_transfer_metadata((float("nan"), -2, 8), (float("inf"), 0.8, 1.2))
    assert transfer == {
        "channel_gains": [1.0, 0.3, 1.5],
        "display_channel_gains": [1.0, 0.8, 1.2],
        "code_to_light_exponent": 1.0,
    }
    lights = build_lights_document({
        "screen_bar": SurfaceFacts("#10121F", strip_transfer=transfer),
        "hardware": SurfaceFacts("#10121F"),
    }, linked=True)
    assert lights["surfaces"]["screen_bar"]["strip_transfer"] == transfer
    assert "strip_transfer" not in lights["surfaces"]["hardware"]


def test_old_terminal_failures_remain_in_panel_without_signalling() -> None:
    failed = _status(provider="claude", agent_id=CLAUDE_ID, session_id=CLAUDE_SID,
                     mode=AgentMode.BLOCKED_ERROR, event_name="StopFailure",
                     updated_at=datetime.fromtimestamp(NOW - 35 * 60, tz=timezone.utc))
    working = _status(provider="codex", agent_id=CODEX_ID, mode=AgentMode.WORKING,
                      event_name="UserPromptSubmit", updated_at=datetime.fromtimestamp(NOW, tz=timezone.utc))
    snapshot = SimpleNamespace(statuses=(failed, working), stale_statuses=(),
                               collected_at=datetime.fromtimestamp(NOW, tz=timezone.utc))
    state = build_state_document(generation=1, now=NOW, snapshot=snapshot, ask_statuses=[],
                                 unseen_completion_ids=frozenset())
    assert {row["id"] for row in state["sessions"]} == {CLAUDE_ID, CODEX_ID}
    assert state["aggregate"]["mode"] == "working"
    assert state["aggregate"]["failed"] == 0
    assert state["hidden_count"] == 0
    history = session_document(failed, now=NOW, operator_state=None, ask_ids=frozenset(),
                               extras=None, workers=0)
    assert history["lifecycle"] == "failed"
    assert history["axes"]["outcome"] == "failed"


@pytest.mark.parametrize("actor", ["none", "unknown"])
def test_session_preserves_explicit_canonical_next_actor(actor):
    status = _status(mode=AgentMode.ENDED_UNCONFIRMED, event_name="StopUnconfirmed")
    state = SimpleNamespace(works=(SimpleNamespace(
        key=status.work_key, next_actor=SimpleNamespace(value=actor),
    ),))
    row = session_document(status, operator_state=state, ask_ids=frozenset(),
                           extras=None, workers=0)
    assert row["next_actor"] == actor


@pytest.mark.parametrize("mode,actor", [
    (AgentMode.WORKING, "provider"),
    (AgentMode.UNKNOWN, "provider"),
    (AgentMode.ENDED_UNCONFIRMED, "provider"),
    (AgentMode.WAITING_FOR_INPUT, "user"),
    (AgentMode.COMPLETED, "user"),
    (AgentMode.BLOCKED_ERROR, "user"),
])
def test_session_without_canonical_work_keeps_legacy_next_actor(mode, actor):
    row = session_document(_status(mode=mode), operator_state=None,
                           ask_ids=frozenset(), extras=None, workers=0)
    assert row["next_actor"] == actor


def test_failure_signal_expires_but_the_panel_row_stays_until_cleared():
    failed = _status(mode=AgentMode.BLOCKED_ERROR, event_name='StopFailure', updated_at=_at(0))
    for elapsed in (0, 4.999, 5, 3600):
        state = build_state_document(generation=1, now=NOW + elapsed,
                                    snapshot=SimpleNamespace(statuses=(failed,), stale_statuses=(), collected_at=_at(-elapsed)),
                                    ask_statuses=[], unseen_completion_ids=frozenset())
        row = state['sessions'][0]
        assert row['lifecycle'] == 'failed'
        assert state['aggregate']['failed'] == (1 if elapsed < 5 else 0)
        assert row['failure_signal_until'] == (NOW + 5 if elapsed < 5 else None)


@pytest.mark.parametrize('event', ['Interrupt', 'StopCancelled', 'StopInterrupted', 'stop:aborted'])
def test_interrupted_run_is_ended_even_if_its_last_mode_was_error(event):
    row = session_document(_status(mode=AgentMode.BLOCKED_ERROR, event_name=event), now=NOW,
                           operator_state=None, ask_ids=frozenset(), extras=None, workers=0)
    assert row['lifecycle'] == 'ended'
    assert row['mode'] == 'ended_unconfirmed'
    assert row['failure_signal_until'] is None


def test_static_input_revisions_reuse_device_and_focus_projection_without_changing_wire_bytes(monkeypatch):
    from jrbar import core_projection
    from jrbar.core_server import encode_frame

    facts = fixture_inputs()
    facts["dnd_projection"] = None
    expected = encode_frame(build_state_document(**facts))
    count = {"device": 0, "focus": 0}

    def watch(name, function):
        def call(*args, **kwargs):
            count[name] += 1
            return function(*args, **kwargs)
        return call

    monkeypatch.setattr(core_projection, "device_document", watch("device", core_projection.device_document))
    monkeypatch.setattr(core_projection, "focus_document", watch("focus", core_projection.focus_document))
    memo = core_projection.StateProjectionMemo()
    first = build_state_document(**facts, projection_memo=memo)
    assert encode_frame(first) == expected
    first["devices"][0]["write_health"] = {"writes": 4}
    first["focus"]["mode"] = "invalid fixture mutation"
    assert encode_frame(build_state_document(**facts, projection_memo=memo)) == expected
    assert count == {"device": len(facts["devices"]), "focus": 1}
