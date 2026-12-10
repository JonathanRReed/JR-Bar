"""Behavioral coverage for the pure installed-agent surface registry."""

from __future__ import annotations

import pytest


def test_installed_surface_registry_exposes_typed_domain_boundary__and_2_more() -> None:
    # --- scenario: registration_rejects_duplicate_surface_keys_and_executable_detectors
    """A duplicate or executable detector could create ambiguous or active inventory work."""
    from jrbar.installed_agents import (
        InstalledSurfaceKey,
        InstalledSurfaceKind,
        InstalledSurfaceRegistration,
        InstalledSurfaceValidationError,
        SurfaceDetectorKind,
        SurfaceSupportLevel,
        validate_installed_surface_registrations,
    )

    registration = InstalledSurfaceRegistration(
        provider_id="codex",
        surface_id="cli",
        label="Codex CLI",
        kind=InstalledSurfaceKind.CLI,
        support=SurfaceSupportLevel.LIFECYCLE,
        capability_ids=("live_agent_events",),
        hook_profile_id="codex-hooks-v1",
        capacity_profile_id=None,
        detector_kind=SurfaceDetectorKind.PATH_MARKER,
        detector_id="codex-cli",
    )
    assert registration.key == InstalledSurfaceKey("codex", "cli")
    with pytest.raises(InstalledSurfaceValidationError, match="duplicate"):
        validate_installed_surface_registrations((registration, registration))
    with pytest.raises(InstalledSurfaceValidationError, match="registration"):
        InstalledSurfaceRegistration(
            provider_id="codex",
            surface_id="cli",
            label="Codex CLI",
            kind=InstalledSurfaceKind.CLI,
            support=SurfaceSupportLevel.LIFECYCLE,
            capability_ids=("live_agent_events",),
            hook_profile_id="codex-hooks-v1",
            capacity_profile_id=None,
            detector_kind="executable",  # type: ignore[arg-type]
            detector_id="/usr/bin/codex",
        )



def test_reduction_maps_bounded_read_only_evidence_without_lifecycle_leakage__and_2_more() -> None:
    # --- scenario: reduction_maps_bounded_read_only_evidence_without_lifecycle_leakage
    """Treating installation as activity would fabricate agent work and alerts."""
    from jrbar.installed_agents import (
        InstalledSurfaceEvidence,
        InstalledSurfaceKey,
        SurfaceDetectorKind,
        SurfacePresence,
        reduce_installed_surface_evidence,
    )

    reduction = reduce_installed_surface_evidence(
        (
            InstalledSurfaceEvidence(
                key=InstalledSurfaceKey("opencode", "jrbar-plugin"),
                detector_kind=SurfaceDetectorKind.CONFIG_MARKER,
                detector_id="opencode-plugin",
                detected=True,
                configured=True,
                version="1.15.13",
            ),
            InstalledSurfaceEvidence(
                key=InstalledSurfaceKey("google", "antigravity-cli"),
                detector_kind=SurfaceDetectorKind.PATH_MARKER,
                detector_id="antigravity-cli",
                detected=True,
                configured=False,
                migration_required=True,
                version="v0.9.0",
            ),
        )
    )

    observations = {row.key: row for row in reduction.observations}
    plugin_key = InstalledSurfaceKey("opencode", "jrbar-plugin")
    assert observations[plugin_key].presence is SurfacePresence.CONFIGURED
    assert observations[plugin_key].capability_ids == (
        "live_agent_events",
        "actionable_requests",
    )
    assert observations[InstalledSurfaceKey("google", "antigravity-cli")].presence is SurfacePresence.MIGRATION_REQUIRED
    assert observations[InstalledSurfaceKey("codex", "cli")].presence is SurfacePresence.ABSENT
    assert reduction.provider_facts == ()
    assert reduction.canonical_events == ()
    assert reduction.work_rows == ()
    assert reduction.requests == ()
    assert reduction.interruptions == ()
    assert reduction.notifications == ()
    assert reduction.completions == ()
    assert reduction.hardware_presentation_changes == ()

    # --- scenario: reduction_rejects_unknown_detectors_duplicate_evidence_and_path_or_secret_values
    """Accepting untrusted detector data could expose host paths or activate unknown surfaces."""
    from jrbar.installed_agents import (
        InstalledSurfaceEvidence,
        InstalledSurfaceKey,
        InstalledSurfaceValidationError,
        SurfaceDetectorKind,
        reduce_installed_surface_evidence,
    )

    opencode_evidence = InstalledSurfaceEvidence(
        key=InstalledSurfaceKey("opencode", "jrbar-plugin"),
        detector_kind=SurfaceDetectorKind.CONFIG_MARKER,
        detector_id="opencode-plugin",
        detected=True,
        configured=True,
        version="1.15.13",
    )
    with pytest.raises(InstalledSurfaceValidationError, match="duplicate"):
        reduce_installed_surface_evidence((opencode_evidence, opencode_evidence))
    with pytest.raises(InstalledSurfaceValidationError, match="detector"):
        reduce_installed_surface_evidence(
            (
                InstalledSurfaceEvidence(
                    key=InstalledSurfaceKey("opencode", "jrbar-plugin"),
                    detector_kind=SurfaceDetectorKind.PATH_MARKER,
                    detector_id="opencode-plugin",
                    detected=True,
                    configured=False,
                    version="1.15.13",
                ),
            )
        )
    with pytest.raises(InstalledSurfaceValidationError, match="evidence"):
        InstalledSurfaceEvidence(
            key=InstalledSurfaceKey("opencode", "jrbar-plugin"),
            detector_kind=SurfaceDetectorKind.CONFIG_MARKER,
            detector_id="opencode-plugin",
            detected=True,
            configured=False,
            version="/Users/example/.config/opencode",
        )
    with pytest.raises(InstalledSurfaceValidationError, match="evidence"):
        InstalledSurfaceEvidence(
            key=InstalledSurfaceKey("opencode", "jrbar-plugin"),
            detector_kind=SurfaceDetectorKind.CONFIG_MARKER,
            detector_id="api-key",
            detected=True,
            configured=False,
            version="1.15.13",
        )

    # --- scenario: observation_rejects_raw_paths_credentials_and_oversized_product_values
    """Persisting detector internals would disclose private host or account data."""
    from jrbar.installed_agents import (
        InstalledSurfaceKey,
        InstalledSurfaceKind,
        InstalledSurfaceObservation,
        InstalledSurfaceRegistration,
        InstalledSurfaceValidationError,
        SurfaceDetectorKind,
        SurfacePresence,
        SurfaceSupportLevel,
    )

    key = InstalledSurfaceKey("opencode", "cli")
    with pytest.raises(InstalledSurfaceValidationError, match="observation"):
        InstalledSurfaceObservation(
            key=key,
            presence=SurfacePresence.INSTALLED,
            version="1.15.13",
            capability_ids=(),
            reason_code="/Users/example/.config/opencode",
        )
    with pytest.raises(InstalledSurfaceValidationError, match="observation"):
        InstalledSurfaceObservation(
            key=key,
            presence=SurfacePresence.INSTALLED,
            version="1.15.13",
            capability_ids=("api-key",),
            reason_code=None,
        )
    with pytest.raises(InstalledSurfaceValidationError, match="registration"):
        InstalledSurfaceRegistration(
            provider_id="opencode",
            surface_id="cli",
            label="O" * 129,
            kind=InstalledSurfaceKind.CLI,
            support=SurfaceSupportLevel.LIFECYCLE,
            capability_ids=(),
            hook_profile_id=None,
            capacity_profile_id=None,
            detector_kind=SurfaceDetectorKind.CONFIG_MARKER,
            detector_id="opencode-plugin",
        )



def test_reduction_fails_closed_for_malformed_rows() -> None:
    """A malformed caller result must raise the registry error, not leak an attribute error."""
    from jrbar.installed_agents import (
        InstalledSurfaceReduction,
        InstalledSurfaceValidationError,
    )

    with pytest.raises(InstalledSurfaceValidationError, match="reduction"):
        InstalledSurfaceReduction(observations=(object(),))  # type: ignore[arg-type]
