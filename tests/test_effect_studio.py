from __future__ import annotations

import pytest

from jrbar.effect_packs import EffectPackError
from jrbar.effect_registry import EffectDefinition, EffectRegistry
from jrbar.effect_studio import (
    AssignmentScope,
    EffectStudioError,
    PolicyDecision,
    SemanticFamily,
    SourceFreshness,
    StudioSurface,
    SuppressedSignal,
    build_gallery_index,
    build_gallery_rows,
    plan_assignment,
    plan_pack_import,
    project_gallery_pack,
    project_why_effect,
)
from jrbar.scenes import Scene


def _pack(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": "calm-pack",
        "name": "Calm Pack",
        "version": 2,
        "effects": [
            {
                "id": "soft-pulse",
                "label": "Soft Pulse",
                "meaning": "quiet working",
                "surfaces": ["screen_bar"],
            }
        ],
        "safety": {"data_only": True, "network": False},
        "accessibility": {"reduced_motion": True, "high_contrast": True},
    }
    payload.update(overrides)
    return payload


def test_gallery_projects_registry_metadata_in_stable_searchable_rows__and_2_more() -> None:
    # --- scenario: gallery_projects_registry_metadata_in_stable_searchable_rows
    registry = EffectRegistry(
        (
            EffectDefinition(
                "work-pulse",
                "Work Pulse",
                "A restrained pulse.",
                "working",
                surfaces=("screen_bar", "sidepulse_pro"),
                reduce_motion_fallback="still",
                energy="medium",
            ),
            EffectDefinition("still", "Still", "No motion.", "idle"),
        )
    )

    rows = build_gallery_rows(registry, query=" restrained ")

    assert tuple(row.effect_id for row in rows) == ("work-pulse",)
    assert rows[0].semantic_family is SemanticFamily.WORKING
    assert rows[0].supported_surfaces == (
        StudioSurface.SCREEN_BAR,
        StudioSurface.SIDEPULSE_PRO,
    )
    assert rows[0].duration_seconds is None
    assert rows[0].reduce_motion_effect_id == "still"
    assert rows[0].energy == "medium"

    # --- scenario: gallery_rejects_invalid_or_unbounded_search_values
    for query in (None, 3, "x" * 121):
        with pytest.raises(EffectStudioError):
            build_gallery_rows(EffectRegistry(), query=query)

    # --- scenario: gallery_index_projects_pack_license_without_mutable_state
    licensed = _pack(
        license={
            "spdx_id": "MIT",
            "label": "MIT License",
            "source_url": "https://example.com/source",
            "attribution_url": "https://example.com/credit",
        }
    )
    projection = project_gallery_pack(licensed)
    index = build_gallery_index((licensed, _pack(id="alpha-pack", name="Alpha Pack")))

    assert projection.pack_id == "calm-pack"
    assert projection.effect_ids == ("soft-pulse",)
    assert projection.license_spdx_id == "MIT"
    assert projection.license_label == "MIT License"
    assert projection.source_url == "https://example.com/source"
    assert projection.license == projection.license_metadata
    assert tuple(row.pack_id for row in index) == ("alpha-pack", "calm-pack")
    assert build_gallery_index((licensed,)) == (projection,)


def test_gallery_index_rejects_duplicate_pack_ids() -> None:
    # --- scenario: gallery_index_rejects_duplicate_pack_ids
    with pytest.raises(EffectStudioError, match="duplicate gallery pack"):
        build_gallery_index((_pack(), _pack()))


def test_all_assignment_scopes_return_data_only_plans() -> None:
    # --- scenario: all_assignment_scopes_return_data_only_plans
    targets = {
        AssignmentScope.GLOBAL: None,
        AssignmentScope.SEMANTIC: SemanticFamily.FAILURE.value,
        AssignmentScope.PROVIDER: "claude",
        AssignmentScope.PROVIDER_INSTANCE: "claude:work",
        AssignmentScope.PROJECT: "project-42",
        AssignmentScope.DEVICE: "device-1",
        AssignmentScope.SCENE: Scene.NIGHT.value,
    }

    plans = tuple(
        plan_assignment("pulse", scope, target)
        for scope, target in targets.items()
    )

    assert tuple(plan.scope for plan in plans) == tuple(AssignmentScope)
    assert plans[-1].scene_policy is not None
    assert plans[-1].scene_policy.scene is Scene.NIGHT


def test_assignment_scopes_fail_closed_for_invalid_targets__and_2_more() -> None:
    # --- scenario: assignment_scopes_fail_closed_for_invalid_targets
    for scope, target in (
        (AssignmentScope.GLOBAL, "not-global"),
        (AssignmentScope.SEMANTIC, "unknown"),
        (AssignmentScope.PROVIDER, None),
        (AssignmentScope.SCENE, "unknown"),
        ("global", None),
    ):
        with pytest.raises(EffectStudioError):
            plan_assignment("pulse", scope, target)

    # --- scenario: pack_import_and_export_plans_reuse_safe_data_only_pack_contract
    licensed = _pack(license={"spdx_id": "MIT", "label": "MIT License"})
    import_plan = plan_pack_import(licensed)

    assert import_plan.registry_write_required is True
    assert import_plan.license_metadata is not None
    assert import_plan.license_metadata.spdx_id == "MIT"

    # --- scenario: pack_import_rejects_registry_collisions_without_mutating_registry
    definition = EffectDefinition(
        "pack:calm-pack:soft-pulse",
        "Existing",
        "Existing.",
        "working",
    )
    registry = EffectRegistry((definition,))

    with pytest.raises(EffectPackError, match="already registered"):
        plan_pack_import(_pack(), registry)
    assert registry.require(definition.identifier) is definition


def test_why_effect_projection_is_bounded_content_free_registry_metadata__and_1_more() -> None:
    # --- scenario: why_effect_projection_is_bounded_content_free_registry_metadata
    projection = project_why_effect(
        "pulse",
        source_age_seconds=12.5,
        priority=4,
        suppressed_signals=(SuppressedSignal(SemanticFamily.NOTIFICATION, 2),),
        policy_decisions=(
            PolicyDecision.ROUTE_WINNER,
            PolicyDecision.REDUCE_MOTION_SUBSTITUTE,
        ),
        expires_in_seconds=30.0,
    )

    assert projection.effect_id == "pulse"
    assert projection.source_freshness is SourceFreshness.FRESH
    assert projection.source_age_seconds == 12.5
    assert projection.priority == 4
    assert projection.suppressed_signals == (
        SuppressedSignal(SemanticFamily.NOTIFICATION, 2),
    )
    assert projection.policy_decisions == (
        PolicyDecision.ROUTE_WINNER,
        PolicyDecision.REDUCE_MOTION_SUBSTITUTE,
    )
    assert not hasattr(projection, "message")
    assert not hasattr(projection, "content")

    # --- scenario: why_effect_projection_fails_closed_for_untyped_or_unbounded_facts
    for changes in (
        {"source_age_seconds": -1.0},
        {"source_age_seconds": True},
        {"priority": 100},
        {"suppressed_signals": ("notification",)},
        {"policy_decisions": ("route_winner",)},
        {"expires_in_seconds": -1.0},
    ):
        facts: dict[str, object] = {
            "source_age_seconds": 12.5,
            "priority": 4,
            "suppressed_signals": (),
            "policy_decisions": (),
            "expires_in_seconds": None,
        }
        facts.update(changes)

        with pytest.raises(EffectStudioError):
            project_why_effect("pulse", **facts)
