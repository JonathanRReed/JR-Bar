"""Pure Effect Studio and Preview Lab projections.

The models in this module describe UI-ready data and explicit operation plans.
They never render, write settings, touch devices, read files, or perform
network work. Runtime owners remain responsible for executing an approved plan.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from itertools import islice
from typing import TYPE_CHECKING, Any

from .effect_registry import EFFECT_REGISTRY, EffectDefinition, EffectRegistry
from .scenes import ScenePolicy, policy_for_scene, scene_from_value

if TYPE_CHECKING:
    from .effect_packs import EffectPack, LicenseMetadata

MAX_SEARCH_CHARACTERS = 120
MAX_ASSIGNMENT_TARGET_CHARACTERS = 160
MAX_SUPPRESSED_SIGNALS = 16
MAX_POLICY_DECISIONS = 16
MAX_SUPPRESSED_SIGNAL_COUNT = 99
MAX_SOURCE_AGE_SECONDS = 30.0 * 24.0 * 60.0 * 60.0
MAX_EFFECT_EXPIRATION_SECONDS = MAX_SOURCE_AGE_SECONDS
FRESH_SOURCE_AGE_SECONDS = 60.0


_OPAQUE_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]*\Z")


class EffectStudioError(ValueError):
    """Raised when a Studio projection or plan cannot be made safely."""


class SemanticFamily(str, Enum):
    WORKING = "working"
    ASKING = "asking"
    COMPLETION = "completion"
    FAILURE = "failure"
    RECOVERY = "recovery"
    NOTIFICATION = "notification"
    QUOTA = "quota"
    ENVIRONMENT = "environment"
    IDLE = "idle"
    TRANSITION = "transition"


class StudioSurface(str, Enum):
    SCREEN_BAR = "screen_bar"
    SIDEPULSE_PRO = "sidepulse_pro"
    SIDEPULSE_DOT = "sidepulse_dot"
    GLANCE_LIGHT = "glance_light"


class AssignmentScope(str, Enum):
    GLOBAL = "global"
    SEMANTIC = "semantic"
    PROVIDER = "provider"
    PROVIDER_INSTANCE = "provider_instance"
    PROJECT = "project"
    DEVICE = "device"
    SCENE = "scene"


class SourceFreshness(str, Enum):
    FRESH = "fresh"
    STALE = "stale"
    UNAVAILABLE = "unavailable"


class PolicyDecision(str, Enum):
    ROUTE_WINNER = "route_winner"
    DND_SUPPRESSED = "dnd_suppressed"
    LOW_POWER_SUBSTITUTE = "low_power_substitute"
    REDUCE_MOTION_SUBSTITUTE = "reduce_motion_substitute"
    SCENE_OVERRIDE = "scene_override"
    SURFACE_UNSUPPORTED = "surface_unsupported"
    EXPIRED = "expired"


_SEMANTIC_ORDER = {family: index for index, family in enumerate(SemanticFamily)}
_SURFACE_REGISTRY_KEYS: dict[StudioSurface, frozenset[str]] = {
    StudioSurface.SCREEN_BAR: frozenset({"screen_bar", "settings_preview", "status_bar"}),
    StudioSurface.SIDEPULSE_PRO: frozenset({"sidepulse_pro", "pro"}),
    StudioSurface.SIDEPULSE_DOT: frozenset({"sidepulse_dot", "dot"}),
    StudioSurface.GLANCE_LIGHT: frozenset({"glance_light"}),
}


def _bounded_number(
    value: object,
    *,
    field_name: str,
    minimum: float,
    maximum: float,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EffectStudioError(f"{field_name} must be a number")
    number = float(value)
    if not math.isfinite(number) or number < minimum or number > maximum:
        raise EffectStudioError(f"{field_name} is outside the bounded range")
    return number


def _bounded_text(value: object, *, field_name: str, maximum: int) -> str:
    if type(value) is not str:
        raise EffectStudioError(f"{field_name} must be text")
    normalized = value.strip()
    if not normalized or len(normalized) > maximum or not normalized.isprintable():
        raise EffectStudioError(f"{field_name} must be non-empty bounded text")
    return normalized


def _registry(value: object) -> EffectRegistry:
    if not isinstance(value, EffectRegistry):
        raise EffectStudioError("registry must be EffectRegistry")
    return value


def _require_effect(registry: EffectRegistry, effect_id: object) -> EffectDefinition:
    identifier = _bounded_text(effect_id, field_name="effect_id", maximum=160)
    effect = registry.get(identifier)
    if effect is None:
        raise EffectStudioError(f"unknown effect: {identifier}")
    return effect


def _semantic_family(effect: EffectDefinition) -> SemanticFamily:
    searchable = " ".join(
        (
            effect.identifier,
            effect.label,
            effect.description,
            effect.meaning,
            effect.catalog,
        )
    ).casefold()
    families = (
        (SemanticFamily.ASKING, ("asking", "attention", "question")),
        (SemanticFamily.FAILURE, ("failure", "failed", "error")),
        (SemanticFamily.RECOVERY, ("recovery", "recovered", "repair")),
        (SemanticFamily.COMPLETION, ("completion", "completed", "done")),
        (SemanticFamily.NOTIFICATION, ("notification", "new event")),
        (SemanticFamily.QUOTA, ("quota", "capacity", "reset")),
        (SemanticFamily.ENVIRONMENT, ("environment", "battery", "power")),
        (SemanticFamily.IDLE, ("idle", "steady", "no effect")),
        (SemanticFamily.TRANSITION, ("transition", "handoff", "rainbow")),
    )
    for family, markers in families:
        if any(marker in searchable for marker in markers):
            return family
    return SemanticFamily.WORKING


def _supported_surfaces(effect: EffectDefinition) -> tuple[StudioSurface, ...]:
    declared = frozenset(effect.surfaces)
    if "all" in declared:
        return tuple(StudioSurface)
    return tuple(
        surface
        for surface in StudioSurface
        if declared.intersection(_SURFACE_REGISTRY_KEYS[surface])
    )


@dataclass(frozen=True, slots=True)
class GalleryRow:
    effect_id: str
    label: str
    purpose: str
    semantic_family: SemanticFamily
    when_it_runs: str
    supported_surfaces: tuple[StudioSurface, ...]
    duration_seconds: float | None
    energy: str
    safety: str
    reduce_motion_effect_id: str
    parameters: tuple[str, ...]
    catalog: str


@dataclass(frozen=True, slots=True)
class GalleryPackProjection:
    """Read-only index entry derived from one validated community pack."""

    pack_id: str
    name: str
    effect_count: int
    effect_ids: tuple[str, ...]
    license_spdx_id: str | None
    license_label: str | None
    source_url: str | None
    attribution_url: str | None

    @property
    def license_metadata(self):
        """Return the pack's immutable license facts, when supplied."""
        return self.license

    @property
    def license(self):
        if self.license_spdx_id is None or self.license_label is None:
            return None
        from .effect_packs import LicenseMetadata

        return LicenseMetadata(
            spdx_id=self.license_spdx_id,
            label=self.license_label,
            source_url=self.source_url,
            attribution_url=self.attribution_url,
        )


MAX_GALLERY_PACKS = 128


def project_gallery_pack(
    pack: EffectPack | Mapping[str, Any],
) -> GalleryPackProjection:
    """Project one data-only pack into bounded gallery index metadata."""
    from .effect_packs import EffectPack, validate_pack

    if not isinstance(pack, (EffectPack, Mapping)):
        raise EffectStudioError("pack must be an object")
    validated = validate_pack(pack)
    license_metadata = validated.license
    return GalleryPackProjection(
        pack_id=validated.pack_id,
        name=validated.name,
        effect_count=len(validated.effects),
        effect_ids=tuple(str(effect["id"]) for effect in validated.effects),
        license_spdx_id=(license_metadata.spdx_id if license_metadata else None),
        license_label=(license_metadata.label if license_metadata else None),
        source_url=(license_metadata.source_url if license_metadata else None),
        attribution_url=(
            license_metadata.attribution_url if license_metadata else None
        ),
    )


def build_gallery_index(
    packs: Iterable[EffectPack | Mapping[str, Any]],
) -> tuple[GalleryPackProjection, ...]:
    """Build a deterministic, read-only index from validated pack metadata."""
    from .effect_packs import EffectPack

    if isinstance(packs, EffectPack):
        values = (packs,)
    elif isinstance(packs, Mapping):
        values = (packs,)
    elif isinstance(packs, (str, bytes)):
        raise EffectStudioError("packs must be a bounded iterable")
    else:
        try:
            values = tuple(islice(packs, MAX_GALLERY_PACKS + 1))
        except TypeError as error:
            raise EffectStudioError("packs must be a bounded iterable") from error
    if len(values) > MAX_GALLERY_PACKS:
        raise EffectStudioError("packs exceed the gallery bound")
    projections = tuple(project_gallery_pack(pack) for pack in values)
    identifiers = tuple(projection.pack_id for projection in projections)
    if len(set(identifiers)) != len(identifiers):
        raise EffectStudioError("duplicate gallery pack identifier")
    return tuple(
        sorted(projections, key=lambda projection: (projection.name.casefold(), projection.pack_id))
    )


def build_gallery_rows(
    registry: EffectRegistry = EFFECT_REGISTRY,
    *,
    query: object = "",
    semantic_family: SemanticFamily | None = None,
) -> tuple[GalleryRow, ...]:
    """Project registry definitions into deterministic, searchable gallery rows."""

    selected_registry = _registry(registry)
    if type(query) is not str or len(query) > MAX_SEARCH_CHARACTERS:
        raise EffectStudioError("query must be bounded text")
    if semantic_family is not None and type(semantic_family) is not SemanticFamily:
        raise EffectStudioError("semantic_family must be SemanticFamily")
    needle = query.strip().casefold()
    rows: list[GalleryRow] = []
    for effect in selected_registry.list():
        family = _semantic_family(effect)
        if semantic_family is not None and family is not semantic_family:
            continue
        searchable = " ".join(
            (effect.identifier, effect.label, effect.description, effect.meaning, effect.catalog)
        ).casefold()
        if needle and needle not in searchable:
            continue
        rows.append(
            GalleryRow(
                effect_id=effect.identifier,
                label=effect.label,
                purpose=effect.description,
                semantic_family=family,
                when_it_runs=effect.meaning,
                supported_surfaces=_supported_surfaces(effect),
                duration_seconds=None,
                energy=effect.energy,
                safety=effect.safety,
                reduce_motion_effect_id=effect.reduce_motion_fallback or effect.identifier,
                parameters=effect.parameters,
                catalog=effect.catalog,
            )
        )
    return tuple(
        sorted(
            rows,
            key=lambda row: (
                _query_rank(row, needle),
                _SEMANTIC_ORDER[row.semantic_family],
                row.label.casefold(),
                row.effect_id,
            ),
        )
    )


def _query_rank(row: GalleryRow, needle: str) -> int:
    """A search that names an effect should find that effect first.

    Without this a description-only hit outranks the row whose id or
    label literally matches the query — `frontier` ("a pulsing tip")
    beat `pulse` for the query "pulse".
    """
    if not needle:
        return 0
    if needle == row.effect_id.casefold() or needle == row.label.casefold():
        return 0
    if needle in row.effect_id.casefold() or needle in row.label.casefold():
        return 1
    return 2


@dataclass(frozen=True, slots=True)
class EffectAssignmentPlan:
    effect_id: str
    scope: AssignmentScope
    target_id: str | None
    scene_policy: ScenePolicy | None
    settings_write_required: bool = True


def _assignment_target(
    scope: AssignmentScope,
    target_id: object,
    overrides: object = None,
) -> tuple[str | None, ScenePolicy | None]:
    if scope is AssignmentScope.GLOBAL:
        if target_id is not None:
            raise EffectStudioError("global assignment cannot name a target")
        return None, None
    target = _bounded_text(
        target_id,
        field_name="target_id",
        maximum=MAX_ASSIGNMENT_TARGET_CHARACTERS,
    )
    if scope is AssignmentScope.SEMANTIC:
        if target not in {family.value for family in SemanticFamily}:
            raise EffectStudioError("semantic target is unknown")
        return target, None
    if scope is AssignmentScope.SCENE:
        scene = scene_from_value(target)
        policy = policy_for_scene(scene, overrides=overrides)
        if scene is None or policy is None:
            raise EffectStudioError("scene target is unknown")
        return scene.value, policy
    if scope is AssignmentScope.PROJECT:
        # A project target is the session's origin *label* — "Claude in VS
        # Code", "Devin Cloud" — so spaces are legal. `_bounded_text`
        # already kept it bounded and printable.
        return target, None
    if _OPAQUE_IDENTIFIER.fullmatch(target) is None:
        raise EffectStudioError("assignment target must be an opaque identifier")
    return target, None


def plan_assignment(
    effect_id: object,
    scope: object,
    target_id: object = None,
    registry: EffectRegistry = EFFECT_REGISTRY,
    *,
    overrides: object = None,
) -> EffectAssignmentPlan:
    """Describe one scoped assignment without changing saved settings.

    ``overrides`` is the active Scene pack's ``Scene -> ScenePolicy``
    table (``ScenePackStore.policy_overrides``); a scene-scoped plan then
    carries the policy that would actually play while that pack is
    active. This module stays pure -- resolving which pack is active and
    loading its rows is the caller's job, so a caller without pack
    context simply leaves it None and gets the built-in policy.
    """

    effect = _require_effect(_registry(registry), effect_id)
    if type(scope) is not AssignmentScope:
        raise EffectStudioError("scope must be AssignmentScope")
    target, scene_policy = _assignment_target(scope, target_id, overrides)
    return EffectAssignmentPlan(
        effect_id=effect.identifier,
        scope=scope,
        target_id=target,
        scene_policy=scene_policy,
    )


@dataclass(frozen=True, slots=True)
class PackImportPlan:
    pack_id: str
    name: str
    version: int
    effect_ids: tuple[str, ...]
    registry_write_required: bool = True
    license_metadata: LicenseMetadata | None = None


@dataclass(frozen=True, slots=True)
class PackExportPlan:
    pack_id: str
    name: str
    version: int
    effect_count: int
    payload: bytes
    license_metadata: LicenseMetadata | None = None


def _validated_pack(pack: EffectPack | Mapping[str, Any]) -> tuple[EffectPack, bytes]:
    from .effect_packs import EffectPack, EffectPackError, export_pack, validate_pack

    if not isinstance(pack, (EffectPack, Mapping)):
        raise EffectPackError("pack must be an object")
    payload = export_pack(pack)
    try:
        decoded = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise EffectPackError("pack export is not valid JSON data") from error
    if not isinstance(decoded, Mapping):
        raise EffectPackError("pack must be an object")
    return validate_pack(decoded), payload


def plan_pack_import(
    pack: EffectPack | Mapping[str, Any],
    registry: EffectRegistry = EFFECT_REGISTRY,
) -> PackImportPlan:
    """Validate a pack and collisions without extending the registry."""
    from .effect_packs import EffectPackError, effect_definitions_from_pack

    selected_registry = _registry(registry)
    validated, _payload = _validated_pack(pack)
    definitions = effect_definitions_from_pack(validated)
    existing = selected_registry.as_mapping()
    for definition in definitions:
        if definition.identifier in existing:
            raise EffectPackError(
                f"effect identifier already registered: {definition.identifier}"
            )
    return PackImportPlan(
        pack_id=validated.pack_id,
        name=validated.name,
        version=validated.version,
        effect_ids=tuple(definition.identifier for definition in definitions),
        license_metadata=validated.license,
    )


def plan_pack_export(pack: EffectPack | Mapping[str, Any]) -> PackExportPlan:
    """Return canonical bytes for a caller to export, without doing file I/O."""

    validated, payload = _validated_pack(pack)
    return PackExportPlan(
        pack_id=validated.pack_id,
        name=validated.name,
        version=validated.version,
        effect_count=len(validated.effects),
        payload=payload,
        license_metadata=validated.license,
    )


@dataclass(frozen=True, slots=True)
class SuppressedSignal:
    semantic_family: SemanticFamily
    count: int

    def __post_init__(self) -> None:
        if type(self.semantic_family) is not SemanticFamily:
            raise EffectStudioError("semantic_family must be SemanticFamily")
        if type(self.count) is not int or not 0 < self.count <= MAX_SUPPRESSED_SIGNAL_COUNT:
            raise EffectStudioError("suppressed signal count is outside the bounded range")


@dataclass(frozen=True, slots=True)
class WhyEffectProjection:
    effect_id: str
    meaning: str
    semantic_family: SemanticFamily
    source_freshness: SourceFreshness
    source_age_seconds: float | None
    priority: int
    suppressed_signals: tuple[SuppressedSignal, ...]
    policy_decisions: tuple[PolicyDecision, ...]
    expires_in_seconds: float | None


def project_why_effect(
    effect_id: object,
    *,
    source_age_seconds: object = None,
    priority: object,
    suppressed_signals: object = (),
    policy_decisions: object = (),
    expires_in_seconds: object = None,
    registry: EffectRegistry = EFFECT_REGISTRY,
) -> WhyEffectProjection:
    """Project bounded registry and routing facts with no message content."""

    effect = _require_effect(_registry(registry), effect_id)
    if source_age_seconds is None:
        age: float | None = None
        freshness = SourceFreshness.UNAVAILABLE
    else:
        age = _bounded_number(
            source_age_seconds,
            field_name="source_age_seconds",
            minimum=0.0,
            maximum=MAX_SOURCE_AGE_SECONDS,
        )
        freshness = (
            SourceFreshness.FRESH
            if age <= FRESH_SOURCE_AGE_SECONDS
            else SourceFreshness.STALE
        )
    if type(priority) is not int or not 0 <= priority <= 99:
        raise EffectStudioError("priority is outside the bounded range")
    if (
        type(suppressed_signals) is not tuple
        or len(suppressed_signals) > MAX_SUPPRESSED_SIGNALS
        or not all(type(signal) is SuppressedSignal for signal in suppressed_signals)
    ):
        raise EffectStudioError("suppressed_signals must be a bounded typed tuple")
    signal_families = tuple(signal.semantic_family for signal in suppressed_signals)
    if len(set(signal_families)) != len(signal_families):
        raise EffectStudioError("suppressed signal families must be unique")
    if (
        type(policy_decisions) is not tuple
        or len(policy_decisions) > MAX_POLICY_DECISIONS
        or not all(type(decision) is PolicyDecision for decision in policy_decisions)
        or len(set(policy_decisions)) != len(policy_decisions)
    ):
        raise EffectStudioError("policy_decisions must be a bounded unique typed tuple")
    if expires_in_seconds is None:
        expiration: float | None = None
    else:
        expiration = _bounded_number(
            expires_in_seconds,
            field_name="expires_in_seconds",
            minimum=0.0,
            maximum=MAX_EFFECT_EXPIRATION_SECONDS,
        )
    return WhyEffectProjection(
        effect_id=effect.identifier,
        meaning=effect.meaning,
        semantic_family=_semantic_family(effect),
        source_freshness=freshness,
        source_age_seconds=age,
        priority=priority,
        suppressed_signals=suppressed_signals,
        policy_decisions=policy_decisions,
        expires_in_seconds=expiration,
    )


__all__ = [
    "FRESH_SOURCE_AGE_SECONDS",
    "MAX_ASSIGNMENT_TARGET_CHARACTERS",
    "MAX_EFFECT_EXPIRATION_SECONDS",
    "MAX_GALLERY_PACKS",
    "MAX_POLICY_DECISIONS",
    "MAX_SEARCH_CHARACTERS",
    "MAX_SOURCE_AGE_SECONDS",
    "MAX_SUPPRESSED_SIGNALS",
    "MAX_SUPPRESSED_SIGNAL_COUNT",
    "AssignmentScope",
    "EffectAssignmentPlan",
    "EffectStudioError",
    "GalleryPackProjection",
    "GalleryRow",
    "PackExportPlan",
    "PackImportPlan",
    "PolicyDecision",
    "SemanticFamily",
    "SourceFreshness",
    "StudioSurface",
    "SuppressedSignal",
    "WhyEffectProjection",
    "build_gallery_index",
    "build_gallery_rows",
    "plan_assignment",
    "plan_pack_export",
    "plan_pack_import",
    "project_gallery_pack",
    "project_why_effect",
]
