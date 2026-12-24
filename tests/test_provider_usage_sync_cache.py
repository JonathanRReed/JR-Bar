from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from jrbar import provider_usage_sync_cache as sync_cache
from jrbar.provider_feature_settings import ProviderInstanceSharingProjection
from jrbar.provider_usage_platform import ProviderSourceState, ProviderUsageSnapshot
from jrbar.provider_usage_runtime import ProviderUsageState
from jrbar.provider_usage_sync import MergedProviderSync


def _snapshot(observed_at: float = 1000.0) -> ProviderUsageSnapshot:
    return ProviderUsageSnapshot(
        provider_id="codex",
        account_label=None,
        observed_at=observed_at,
        state=ProviderSourceState.DISABLED,
        reason_code=None,
        action_label=None,
        lanes=(),
        input_tokens=0,
        cached_input_tokens=0,
        output_tokens=0,
        model_count=0,
        estimated_cost_usd=None,
        cache_savings_usd=None,
        credits_remaining=None,
        incident=None,
    )


def _merged() -> MergedProviderSync:
    return MergedProviderSync((), (), 0, 0, 0, None, None)


def test_expired_lookup_does_not_evict_a_new_worker_publication(monkeypatch) -> None:
    monkeypatch.setattr(sync_cache, "_memo", None)
    state = ProviderUsageState((_snapshot(),), 1000.0, 1100.0, False)
    sync_cache.refresh_cached_merged_sync(state, loader=lambda _: _merged(), monotonic=lambda: 100.0)
    fresh = _merged()

    def publish_then_read_clock():
        sync_cache.refresh_cached_merged_sync(state, loader=lambda _: fresh, monotonic=lambda: 131.0)
        return 131.0

    assert sync_cache.cached_merged_sync(state, monotonic=publish_then_read_clock) is None
    assert sync_cache.cached_merged_sync(state, monotonic=lambda: 131.0) is fresh


def test_cached_merge_never_reuses_another_logical_snapshot__and_2_more(monkeypatch) -> None:
    # --- scenario: cached_merge_never_reuses_another_logical_snapshot
    monkeypatch.setattr(sync_cache, "_memo", None)
    first = ProviderUsageState((_snapshot(1000.0),), 1000.0, 1100.0, False)
    changed = ProviderUsageState((_snapshot(1001.0),), 1001.0, 1101.0, False)

    sync_cache.refresh_cached_merged_sync(first, loader=lambda _state: _merged())

    assert sync_cache.cached_merged_sync(changed) is None

    # --- scenario: mismatched_lookup_does_not_evict_fresh_matching_evidence
    monkeypatch.undo()
    monkeypatch.setattr(sync_cache, "_memo", None)
    first = ProviderUsageState((_snapshot(1000.0),), 1000.0, 1100.0, False)
    changed = ProviderUsageState((_snapshot(1001.0),), 1001.0, 1101.0, False)
    merged = _merged()
    sync_cache.refresh_cached_merged_sync(
        first,
        loader=lambda _state: merged,
        monotonic=lambda: 100.0,
    )

    assert sync_cache.cached_merged_sync(changed, monotonic=lambda: 100.0) is None
    assert sync_cache.cached_merged_sync(first, monotonic=lambda: 100.0) is merged

    # --- scenario: cached_merge_expires_without_reusing_identical_snapshots
    monkeypatch.undo()
    """A memo must be revalidated before remote packet freshness can drift."""

    monkeypatch.setattr(sync_cache, "_memo", None)
    state = ProviderUsageState((_snapshot(),), 1000.0, 1100.0, False)
    merged = _merged()

    sync_cache.refresh_cached_merged_sync(
        state,
        loader=lambda _state: merged,
        monotonic=lambda: 100.0,
    )

    assert sync_cache.cached_merged_sync(state, monotonic=lambda: 129.999) is merged
    assert sync_cache.cached_merged_sync(state, monotonic=lambda: 130.0) is None



def test_policy_invalidation_drops_worker_result_that_finishes_late(monkeypatch) -> None:
    """An old-policy worker must not republish after the policy fence moves."""

    monkeypatch.setattr(sync_cache, "_memo", None)
    monkeypatch.setattr(sync_cache, "_memo_generation", 0)
    state = ProviderUsageState((_snapshot(),), 1000.0, 1100.0, False)

    def load(_state):
        sync_cache.invalidate_cached_merged_sync(
            sharing_signature=(("codex", "default", "never"),)
        )
        return _merged()

    result = sync_cache.refresh_cached_merged_sync(
        state,
        loader=load,
        sharing_signature=(("codex", "default", "status_only"),),
        monotonic=lambda: 100.0,
    )

    assert result is None
    assert sync_cache.cached_merged_sync(state, monotonic=lambda: 100.0) is None


def _sync_settings(monkeypatch, *, enabled: bool, peers: int) -> None:
    from jrbar import provider_usage_sync_settings as sync_settings

    paired = sync_settings.ProviderSyncPeer(
        peer_id="macbook",
        host="person@macbook.tailnet.example",
        remote_path="~/sync/local.packet",
        known_hosts="/synthetic/known_hosts",
        identity_file="/synthetic/identity",
        secret_account="pairing-macbook",
    )
    settings = replace(
        sync_settings.default_provider_sync_settings(),
        enabled=enabled,
        device_id="studio",
        peers=(paired,) * peers,
    )
    monkeypatch.setattr(
        sync_settings, "load_provider_sync_settings", lambda _path: SimpleNamespace(settings=settings)
    )


@pytest.mark.parametrize(("enabled", "peers"), [(False, 1), (True, 0)])
def test_worker_refresh_reads_no_packets_with_sync_off_or_no_other_mac(monkeypatch, enabled, peers) -> None:
    from jrbar import provider_usage_sync_runtime

    def refuse(*_args, **_kwargs):
        raise AssertionError("sync is not set up, so nothing may be read")

    monkeypatch.setattr(sync_cache, "_memo", None)
    monkeypatch.setattr(provider_usage_sync_runtime, "load_cached_merged_sync", refuse)
    _sync_settings(monkeypatch, enabled=enabled, peers=peers)
    state = ProviderUsageState((_snapshot(),), 1000.0, 1100.0, False)

    assert sync_cache.refresh_cached_merged_sync(state) is None
    assert sync_cache._memo is not None, "the answer is still published"


def test_default_worker_refresh_injects_privacy_safe_sharing_projection(
    monkeypatch,
) -> None:
    from jrbar import provider_usage_sync_runtime

    _sync_settings(monkeypatch, enabled=True, peers=1)
    captured = {}

    def load_cached(_state, **kwargs):
        captured.update(kwargs)
        return _merged()

    monkeypatch.setattr(sync_cache, "_memo", None)
    monkeypatch.setattr(provider_usage_sync_runtime, "load_cached_merged_sync", load_cached)

    sync_cache.refresh_cached_merged_sync(
        ProviderUsageState((_snapshot(),), 1000.0, 1100.0, False)
    )

    assert type(captured["sharing_loader"]()) is ProviderInstanceSharingProjection


def test_the_cache_lookup_is_memory_only_and_the_worker_refresh_does_the_read() -> None:
    """The main thread only reads the memo; the disk and the signed packets
    are read by the worker's refresh, so a lookup can never block a repaint."""
    tree = ast.parse(Path(sync_cache.__file__).read_text(encoding="utf-8"))

    def calls(name: str) -> tuple[str, ...]:
        function = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == name
        )
        return tuple(
            node.func.id
            for node in ast.walk(function)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        )

    assert "load_cached_merged_sync" not in calls("cached_merged_sync")
    assert "load_cached_merged_sync" in calls("refresh_cached_merged_sync")
