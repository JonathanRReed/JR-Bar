from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from jrbar.provider_usage_platform import (
    ProviderSourceState,
    ProviderUsageSnapshot,
    UsageLane,
)
from jrbar.provider_usage_runtime import ProviderUsageState
from jrbar.provider_usage_store import (
    PROVIDER_USAGE_STORE_SCHEMA_VERSION,
    load_provider_usage_state,
    save_provider_usage_state,
)


def state():
    lane = UsageLane(
        provider_id="codex",
        lane_id="spark-weekly",
        label="Spark Weekly",
        remaining_percent=23,
        reset_at=3000,
        scope="all",
        model="spark",
        feature=None,
        bindable=False,
        source_id="codex-rollouts",
    )
    snapshot = ProviderUsageSnapshot(
        provider_id="codex",
        account_label="account-fixture",
        observed_at=1000,
        state=ProviderSourceState.READY,
        reason_code=None,
        action_label=None,
        lanes=(lane,),
        input_tokens=100,
        cached_input_tokens=25,
        output_tokens=50,
        model_count=2,
        estimated_cost_usd=1.5,
        cache_savings_usd=0.2,
        credits_remaining=10,
        incident=None,
    )
    return ProviderUsageState((snapshot,), 1000, 1060, False)


def test_state_round_trip_preserves_dynamic_lanes_and_qol_fields__and_2_more(tmp_path: Path) -> None:
    # --- scenario: state_round_trip_preserves_dynamic_lanes_and_qol_fields
    target = tmp_path / "usage.json"
    save_provider_usage_state(state(), target)
    loaded = load_provider_usage_state(target)
    assert loaded == state()
    assert json.loads(target.read_text())["schema_version"] == PROVIDER_USAGE_STORE_SCHEMA_VERSION

    identified = replace(
        state().snapshots[0],
        account_discriminator="claude-account-0123456789abcdef0123456789abcdef",
    )
    save_provider_usage_state(ProviderUsageState((identified,), 1000, 1060, False), target)
    assert load_provider_usage_state(target).snapshots[0].account_discriminator == identified.account_discriminator

    # --- scenario: invalid_or_future_document_fails_closed
    target = tmp_path / "usage.json"
    target.write_text(json.dumps({"schema_version": PROVIDER_USAGE_STORE_SCHEMA_VERSION + 1}))
    assert load_provider_usage_state(target).snapshots == ()
    target.write_text("{bad")
    assert load_provider_usage_state(target).snapshots == ()

    # --- scenario: store_rejects_refreshing_state
    target = tmp_path / "usage.json"
    try:
        save_provider_usage_state(
            ProviderUsageState(state().snapshots, 1000, 1060, True),
            target,
        )
    except ValueError as exc:
        assert "refreshing" in str(exc)
    else:
        raise AssertionError("transient refreshing state persisted")



def test_store_preserves_two_same_provider_instances__and_1_more(tmp_path: Path) -> None:
    # --- scenario: store_preserves_two_same_provider_instances
    first = state().snapshots[0]
    second = type(first)(
        provider_id=first.provider_id,
        account_label="work@example.invalid",
        observed_at=first.observed_at + 1,
        state=first.state,
        reason_code=first.reason_code,
        action_label=first.action_label,
        lanes=first.lanes,
        input_tokens=first.input_tokens,
        cached_input_tokens=first.cached_input_tokens,
        output_tokens=first.output_tokens,
        model_count=first.model_count,
        estimated_cost_usd=first.estimated_cost_usd,
        cache_savings_usd=first.cache_savings_usd,
        credits_remaining=first.credits_remaining,
        incident=first.incident,
        source_instance_id="work",
    )
    target = tmp_path / "usage.json"
    save_provider_usage_state(ProviderUsageState((first, second), 1000, 1060, False), target)
    loaded = load_provider_usage_state(target)
    assert {(item.provider_id, item.source_instance_id) for item in loaded.snapshots} == {
        ("codex", "default"),
        ("codex", "work"),
    }

    # --- scenario: store_migrates_snapshot_without_instance_to_default
    target = tmp_path / "usage.json"
    save_provider_usage_state(state(), target)
    document = json.loads(target.read_text())
    document["schema_version"] = 1
    del document["snapshots"][0]["source_instance_id"]
    target.write_text(json.dumps(document))
    loaded = load_provider_usage_state(target)
    assert loaded.snapshots[0].source_instance_id == "default"
    assert loaded.snapshots[0].account_discriminator is None


def _stale_retained() -> ProviderUsageState:
    """A stale card: asked at 1000, but its numbers were read at 850."""
    kept = replace(
        state().snapshots[0],
        state=ProviderSourceState.STALE,
        reason_code="network_unavailable",
        action_label="Retry",
        read_at=850.0,
    )
    return ProviderUsageState((kept,), 1000, 1060, False)


def test_the_read_time_of_a_retained_reading_round_trips(tmp_path: Path) -> None:
    target = tmp_path / "usage.json"
    save_provider_usage_state(_stale_retained(), target)

    loaded = load_provider_usage_state(target)

    assert loaded == _stale_retained()
    assert loaded.snapshots[0].read_at == 850.0
    assert loaded.snapshots[0].observed_at == 1000.0
    # No schema bump: an older build must still read this file.
    assert PROVIDER_USAGE_STORE_SCHEMA_VERSION == 3
    assert json.loads(target.read_text())["schema_version"] == 3


def test_a_saved_file_without_a_read_time_loads_with_none(tmp_path: Path) -> None:
    target = tmp_path / "usage.json"
    save_provider_usage_state(_stale_retained(), target)
    document = json.loads(target.read_text())
    del document["snapshots"][0]["read_at"]
    target.write_text(json.dumps(document))

    loaded = load_provider_usage_state(target)

    assert loaded.snapshots[0].read_at is None
    assert loaded.snapshots[0].effective_read_at == 1000.0


def test_a_junk_read_time_is_dropped_and_the_snapshot_kept(tmp_path: Path) -> None:
    target = tmp_path / "usage.json"
    save_provider_usage_state(_stale_retained(), target)
    for junk in ("x", -5, True, [1], {"a": 1}, float("nan"), float("inf")):
        document = json.loads(target.read_text())
        document["snapshots"][0]["read_at"] = junk
        target.write_text(json.dumps(document))

        loaded = load_provider_usage_state(target)

        assert len(loaded.snapshots) == 1, junk
        assert loaded.snapshots[0].read_at is None, junk
        assert loaded.snapshots[0].lanes == _stale_retained().snapshots[0].lanes


def test_every_instance_a_hub_adds_survives_a_restart(tmp_path: Path) -> None:
    # Twelve providers and sixteen hub accounts: the file the daemon wrote
    # must come back whole, not cut at an arbitrary count.
    base = state().snapshots[0]
    snapshots = tuple(
        replace(base, lanes=(), source_instance_id=f"cliproxy:{index:012x}", provider_id="claude")
        for index in range(28)
    )
    target = tmp_path / "usage.json"
    save_provider_usage_state(ProviderUsageState(snapshots, 1000, 1060, False), target)
    loaded = load_provider_usage_state(target)
    assert [item.source_instance_id for item in loaded.snapshots] == [item.source_instance_id for item in snapshots]


def test_a_saved_file_with_hostile_numbers_or_nesting_loads_empty_not_fatal(tmp_path: Path) -> None:
    target = tmp_path / "usage.json"
    version = PROVIDER_USAGE_STORE_SCHEMA_VERSION
    for text in (
        '{"schema_version":' + str(version) + ',"refreshed_at":1' + "0" * 400 + ',"snapshots":[]}',
        '{"schema_version":' + str(version) + ',"refreshed_at":NaN,"next_refresh_at":Infinity,"snapshots":[]}',
        "[" * 60_000,
    ):
        target.write_text(text)
        loaded = load_provider_usage_state(target)
        assert loaded.snapshots == ()
        assert loaded.refreshed_at is None and loaded.next_refresh_at is None


def test_rollback_reads_known_newer_usage_fields_without_overwriting_the_document(tmp_path):
    target = tmp_path / "usage.json"
    save_provider_usage_state(state(), target)
    document = json.loads(target.read_text())
    document["schema_version"] += 1
    document["newer_field"] = {"fixture": True}
    text = json.dumps(document)
    target.write_text(text)

    assert load_provider_usage_state(target) == state()
    save_provider_usage_state(replace(state(), refreshed_at=1200), target)
    assert target.read_text() == text
