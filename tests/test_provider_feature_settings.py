from __future__ import annotations

import jrbar.provider_feature_settings as feature_settings
from jrbar.provider_feature_settings import project_collection_settings, project_presentation_settings
from jrbar.provider_usage_settings import default_provider_usage_settings


def test_projection_separates_collection_and_presentation_settings__and_2_more() -> None:
    # --- scenario: projection_separates_collection_and_presentation_settings
    usage = (
        default_provider_usage_settings()
        .with_enabled("cursor", False)
        .with_menu_visible("devin", False)
    )

    assert project_collection_settings(usage).provider("cursor").enabled is False
    presentation = project_presentation_settings(usage)
    assert presentation.provider("devin").menu_visible is False
    assert presentation.menu.privacy_mode is False

    # --- scenario: projections_do_not_cross_boundaries
    collection = project_collection_settings(
        default_provider_usage_settings().with_menu_flag("privacy_mode", True)
    )
    presentation = project_presentation_settings(
        default_provider_usage_settings().with_menu_flag("privacy_mode", True)
    )

    assert presentation.menu.privacy_mode is True
    assert not hasattr(collection, "menu_display")
    assert not hasattr(collection, "privacy_mode")
    assert not hasattr(collection, "sync")
    assert not hasattr(presentation, "peers")

    # --- scenario: reset_channel_defaults_reach_the_presentation_projection
    feature = project_presentation_settings(default_provider_usage_settings()).provider("codex")
    assert feature.reset_overlay is True
    assert feature.reset_hardware is True
    assert feature.reset_notification is True
    assert feature.reset_sound is True


def test_instance_policy_projection_keeps_domains_exact_and_private() -> None:
    settings = default_provider_usage_settings()

    projection = feature_settings.project_instance_policies(settings)

    assert projection.sharing.provider("claude").remote_sharing_choice == "never"
    assert not hasattr(projection.visual.provider("claude"), "consent_reference")
    assert not hasattr(projection.visual.provider("claude"), "credential_account_reference")
    assert not hasattr(projection.retention.provider("claude"), "consent_reference")
    assert not hasattr(projection.sharing.provider("claude"), "credential_account_reference")


def test_the_retired_meter_switch_is_not_projected() -> None:
    presentation = project_presentation_settings(default_provider_usage_settings())

    assert not hasattr(presentation.menu, "show_meters")
    assert not hasattr(presentation, "show_meters")
