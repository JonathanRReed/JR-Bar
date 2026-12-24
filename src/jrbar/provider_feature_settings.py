"""Small, immutable settings views for native provider features.

The durable provider documents contain settings for several consumers.  These
views make each consumer's input explicit: collection code receives no menu or
sync choices, and presentation code receives no peer credentials.
"""

from __future__ import annotations

from dataclasses import dataclass

from .provider_instances import (
    OPEN_SESSION_ACTION_CHOICES,
    REMOTE_SHARING_CHOICES,
)
from .provider_usage_settings import ProviderUsageSettings, required_usage_consent_version


def _require_string(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string")
    return value


@dataclass(frozen=True, slots=True)
class ProviderCollectionFeature:
    """Settings that a provider collector is allowed to observe."""

    provider_id: str
    enabled: bool
    browser_sources: bool
    options: tuple[tuple[str, str], ...]
    source_instance_id: str = "default"
    #: The person's saved consent to this provider's usage read (zero: never
    #: asked). A collector that makes a request or reads a sign-in checks it.
    usage_consent_version: int = 0

    @property
    def usage_consented(self) -> bool:
        return self.usage_consent_version >= required_usage_consent_version(self.provider_id)

    def __post_init__(self) -> None:
        _require_string(self.provider_id, "provider_id")
        if (
            type(self.usage_consent_version) is not int
            or self.usage_consent_version < 0
            or type(self.enabled) is not bool
            or type(self.browser_sources) is not bool
            or type(self.options) is not tuple
            or len({key for key, _value in self.options}) != len(self.options)
            or not all(
                isinstance(key, str)
                and bool(key)
                and isinstance(value, str)
                for key, value in self.options
            )
            or not isinstance(self.source_instance_id, str)
            or not self.source_instance_id
        ):
            raise ValueError("invalid provider collection feature")

    @property
    def identity(self) -> tuple[str, str]:
        return self.provider_id, self.source_instance_id

    def option(self, key: str) -> str | None:
        """Return one collector option without exposing the durable document."""

        if not isinstance(key, str) or not key:
            raise ValueError("invalid provider collection option key")
        return next((value for name, value in self.options if name == key), None)


@dataclass(frozen=True, slots=True)
class ProviderCollectionSettings:
    """Immutable provider settings boundary for usage collection."""

    providers: tuple[ProviderCollectionFeature, ...]

    def __post_init__(self) -> None:
        if (
            type(self.providers) is not tuple
            or not all(type(item) is ProviderCollectionFeature for item in self.providers)
            or len({item.identity for item in self.providers}) != len(self.providers)
        ):
            raise ValueError("invalid provider collection settings")

    def provider(
        self,
        provider_id: str,
        source_instance_id: str = "default",
    ) -> ProviderCollectionFeature:
        return next(
            item
            for item in self.providers
            if item.identity == (provider_id, source_instance_id)
        )

    preference = provider


@dataclass(frozen=True, slots=True)
class ProviderMenuPresentation:
    """Menu-wide presentation switches, kept separate from collection.

    The saved ``show_meters`` flag is not projected: the meter it once
    switched is gone, and the settings document still carries the key.
    """

    show_totals: bool = True
    show_cost: bool = True
    show_detail_lanes: bool = True
    show_menu_bar_percent: bool = True
    privacy_mode: bool = False

    def __post_init__(self) -> None:
        if not all(
            type(getattr(self, name)) is bool
            for name in (
                "show_totals",
                "show_cost",
                "show_detail_lanes",
                "show_menu_bar_percent",
                "privacy_mode",
            )
        ):
            raise ValueError("invalid provider menu presentation")


@dataclass(frozen=True, slots=True)
class ProviderPresentationFeature:
    """Per-provider curation and alert choices for presentation surfaces."""

    provider_id: str
    menu_visible: bool
    reset_celebrations: bool
    reset_overlay: bool
    reset_hardware: bool
    reset_notification: bool
    reset_sound: bool
    threshold_remaining: float
    source_instance_id: str = "default"

    def __post_init__(self) -> None:
        _require_string(self.provider_id, "provider_id")
        if (
            type(self.menu_visible) is not bool
            or type(self.reset_celebrations) is not bool
            or not all(
                type(value) is bool
                for value in (
                    self.reset_overlay,
                    self.reset_hardware,
                    self.reset_notification,
                    self.reset_sound,
                )
            )
            or isinstance(self.threshold_remaining, bool)
            or not isinstance(self.threshold_remaining, (int, float))
            or not 0.0 <= float(self.threshold_remaining) <= 100.0
            or not isinstance(self.source_instance_id, str)
            or not self.source_instance_id
        ):
            raise ValueError("invalid provider presentation feature")
        object.__setattr__(self, "threshold_remaining", float(self.threshold_remaining))

    @property
    def identity(self) -> tuple[str, str]:
        return self.provider_id, self.source_instance_id


@dataclass(frozen=True, slots=True)
class ProviderPresentationSettings:
    """Immutable provider settings boundary for menus and other UI."""

    providers: tuple[ProviderPresentationFeature, ...]
    menu: ProviderMenuPresentation = ProviderMenuPresentation()

    def __post_init__(self) -> None:
        if (
            type(self.providers) is not tuple
            or not all(type(item) is ProviderPresentationFeature for item in self.providers)
            or len({item.identity for item in self.providers}) != len(self.providers)
            or type(self.menu) is not ProviderMenuPresentation
        ):
            raise ValueError("invalid provider presentation settings")

    def provider(
        self,
        provider_id: str,
        source_instance_id: str = "default",
    ) -> ProviderPresentationFeature:
        return next(
            item
            for item in self.providers
            if item.identity == (provider_id, source_instance_id)
        )

    preference = provider

    @property
    def menu_display(self) -> ProviderMenuPresentation:
        return self.menu

    @property
    def show_totals(self) -> bool:
        return self.menu.show_totals

    @property
    def show_cost(self) -> bool:
        return self.menu.show_cost

    @property
    def show_detail_lanes(self) -> bool:
        return self.menu.show_detail_lanes

    @property
    def show_menu_bar_percent(self) -> bool:
        return self.menu.show_menu_bar_percent

    @property
    def privacy_mode(self) -> bool:
        return self.menu.privacy_mode

    def hidden_menu_providers(self) -> frozenset[str]:
        provider_ids = {preference.provider_id for preference in self.providers}
        return frozenset(
            provider_id
            for provider_id in provider_ids
            if all(
                not preference.menu_visible
                for preference in self.providers
                if preference.provider_id == provider_id
            )
        )

    def hidden_menu_instances(self) -> frozenset[tuple[str, str]]:
        return frozenset(
            preference.identity
            for preference in self.providers
            if not preference.menu_visible
        )


@dataclass(frozen=True, slots=True)
class ProviderInstanceVisualPolicy:
    """Non-secret identity choices available to presentation surfaces."""

    provider_id: str
    source_instance_id: str
    label: str
    color_override: str | None

    def __post_init__(self) -> None:
        _require_string(self.provider_id, "provider_id")
        _require_string(self.source_instance_id, "source_instance_id")
        _require_string(self.label, "label")
        if self.color_override is not None and not isinstance(self.color_override, str):
            raise ValueError("invalid provider instance visual policy")

    @property
    def identity(self) -> tuple[str, str]:
        return self.provider_id, self.source_instance_id


@dataclass(frozen=True, slots=True)
class ProviderInstanceRetentionPolicy:
    """History-retention choice for one exact provider instance."""

    provider_id: str
    source_instance_id: str
    retention_days: int

    def __post_init__(self) -> None:
        _require_string(self.provider_id, "provider_id")
        _require_string(self.source_instance_id, "source_instance_id")
        if type(self.retention_days) is not int or self.retention_days not in {0, 7, 30, 90}:
            raise ValueError("invalid provider instance retention policy")

    @property
    def identity(self) -> tuple[str, str]:
        return self.provider_id, self.source_instance_id


@dataclass(frozen=True, slots=True)
class ProviderInstanceSharingPolicy:
    """Outbound-sharing choice for one exact provider instance."""

    provider_id: str
    source_instance_id: str
    remote_sharing_choice: str

    def __post_init__(self) -> None:
        _require_string(self.provider_id, "provider_id")
        _require_string(self.source_instance_id, "source_instance_id")
        if self.remote_sharing_choice not in REMOTE_SHARING_CHOICES:
            raise ValueError("invalid provider instance sharing policy")

    @property
    def identity(self) -> tuple[str, str]:
        return self.provider_id, self.source_instance_id


@dataclass(frozen=True, slots=True)
class ProviderInstanceSessionActionPolicy:
    """Open-session choice for one exact provider instance."""

    provider_id: str
    source_instance_id: str
    open_session_action: str

    def __post_init__(self) -> None:
        _require_string(self.provider_id, "provider_id")
        _require_string(self.source_instance_id, "source_instance_id")
        if self.open_session_action not in OPEN_SESSION_ACTION_CHOICES:
            raise ValueError("invalid provider instance session action policy")

    @property
    def identity(self) -> tuple[str, str]:
        return self.provider_id, self.source_instance_id


def _validate_instance_policy_items(
    providers: object,
    item_type: type[object],
) -> None:
    if (
        type(providers) is not tuple
        or not all(type(item) is item_type for item in providers)
        or len({item.identity for item in providers}) != len(providers)
    ):
        raise ValueError("invalid provider instance policy projection")


def _instance_policy_provider(
    providers: tuple[object, ...],
    provider_id: str,
    source_instance_id: str,
) -> object:
    return next(
        item
        for item in providers
        if item.identity == (provider_id, source_instance_id)
    )


@dataclass(frozen=True, slots=True)
class ProviderInstanceVisualProjection:
    providers: tuple[ProviderInstanceVisualPolicy, ...]

    def __post_init__(self) -> None:
        _validate_instance_policy_items(self.providers, ProviderInstanceVisualPolicy)

    def provider(
        self,
        provider_id: str,
        source_instance_id: str = "default",
    ) -> ProviderInstanceVisualPolicy:
        return _instance_policy_provider(  # type: ignore[return-value]
            self.providers,
            provider_id,
            source_instance_id,
        )


@dataclass(frozen=True, slots=True)
class ProviderInstanceRetentionProjection:
    providers: tuple[ProviderInstanceRetentionPolicy, ...]

    def __post_init__(self) -> None:
        _validate_instance_policy_items(self.providers, ProviderInstanceRetentionPolicy)

    def provider(
        self,
        provider_id: str,
        source_instance_id: str = "default",
    ) -> ProviderInstanceRetentionPolicy:
        return _instance_policy_provider(  # type: ignore[return-value]
            self.providers,
            provider_id,
            source_instance_id,
        )


@dataclass(frozen=True, slots=True)
class ProviderInstanceSharingProjection:
    providers: tuple[ProviderInstanceSharingPolicy, ...]

    def __post_init__(self) -> None:
        _validate_instance_policy_items(self.providers, ProviderInstanceSharingPolicy)

    def provider(
        self,
        provider_id: str,
        source_instance_id: str = "default",
    ) -> ProviderInstanceSharingPolicy:
        return _instance_policy_provider(  # type: ignore[return-value]
            self.providers,
            provider_id,
            source_instance_id,
        )


@dataclass(frozen=True, slots=True)
class ProviderInstanceSessionActionProjection:
    providers: tuple[ProviderInstanceSessionActionPolicy, ...]

    def __post_init__(self) -> None:
        _validate_instance_policy_items(self.providers, ProviderInstanceSessionActionPolicy)

    def provider(
        self,
        provider_id: str,
        source_instance_id: str = "default",
    ) -> ProviderInstanceSessionActionPolicy:
        return _instance_policy_provider(  # type: ignore[return-value]
            self.providers,
            provider_id,
            source_instance_id,
        )


@dataclass(frozen=True, slots=True)
class ProviderInstancePolicyProjection:
    """Privacy-safe projections for all provider-instance profile consumers."""

    visual: ProviderInstanceVisualProjection
    retention: ProviderInstanceRetentionProjection
    sharing: ProviderInstanceSharingProjection
    session_action: ProviderInstanceSessionActionProjection

    def __post_init__(self) -> None:
        if (
            type(self.visual) is not ProviderInstanceVisualProjection
            or type(self.retention) is not ProviderInstanceRetentionProjection
            or type(self.sharing) is not ProviderInstanceSharingProjection
            or type(self.session_action) is not ProviderInstanceSessionActionProjection
        ):
            raise ValueError("invalid provider instance policy projection")


def project_collection_settings(settings: ProviderUsageSettings) -> ProviderCollectionSettings:
    if type(settings) is not ProviderUsageSettings:
        raise TypeError("expected ProviderUsageSettings")
    return ProviderCollectionSettings(
        tuple(
            ProviderCollectionFeature(
                provider_id=preference.provider_id,
                enabled=preference.enabled,
                browser_sources=preference.browser_sources,
                options=preference.options,
                source_instance_id=preference.source_instance_id,
                usage_consent_version=preference.usage_consent_version,
            )
            for preference in settings.providers
        )
    )


def project_presentation_settings(settings: ProviderUsageSettings) -> ProviderPresentationSettings:
    if type(settings) is not ProviderUsageSettings:
        raise TypeError("expected ProviderUsageSettings")
    return ProviderPresentationSettings(
        providers=tuple(
            ProviderPresentationFeature(
                provider_id=preference.provider_id,
                menu_visible=preference.menu_visible,
                reset_celebrations=preference.reset_celebrations,
                reset_overlay=preference.reset_overlay,
                reset_hardware=preference.reset_hardware,
                reset_notification=preference.reset_notification,
                reset_sound=preference.reset_sound,
                threshold_remaining=preference.threshold_remaining,
                source_instance_id=preference.source_instance_id,
            )
            for preference in settings.providers
        ),
        menu=ProviderMenuPresentation(
            **{
                name: getattr(settings.menu_display, name)
                for name in (
                    "show_totals",
                    "show_cost",
                    "show_detail_lanes",
                    "show_menu_bar_percent",
                    "privacy_mode",
                )
            }
        ),
    )


def project_instance_policies(settings: ProviderUsageSettings) -> ProviderInstancePolicyProjection:
    """Project durable profiles without consent or credential references."""

    if type(settings) is not ProviderUsageSettings:
        raise TypeError("expected ProviderUsageSettings")
    return ProviderInstancePolicyProjection(
        visual=ProviderInstanceVisualProjection(
            tuple(
                ProviderInstanceVisualPolicy(
                    provider_id=preference.provider_id,
                    source_instance_id=preference.source_instance_id,
                    label=preference.label,
                    color_override=preference.color_override,
                )
                for preference in settings.providers
            )
        ),
        retention=ProviderInstanceRetentionProjection(
            tuple(
                ProviderInstanceRetentionPolicy(
                    provider_id=preference.provider_id,
                    source_instance_id=preference.source_instance_id,
                    retention_days=preference.retention_days,
                )
                for preference in settings.providers
            )
        ),
        sharing=ProviderInstanceSharingProjection(
            tuple(
                ProviderInstanceSharingPolicy(
                    provider_id=preference.provider_id,
                    source_instance_id=preference.source_instance_id,
                    remote_sharing_choice=preference.remote_sharing_choice,
                )
                for preference in settings.providers
            )
        ),
        session_action=ProviderInstanceSessionActionProjection(
            tuple(
                ProviderInstanceSessionActionPolicy(
                    provider_id=preference.provider_id,
                    source_instance_id=preference.source_instance_id,
                    open_session_action=preference.open_session_action,
                )
                for preference in settings.providers
            )
        ),
    )


__all__ = [
    "ProviderCollectionFeature",
    "ProviderCollectionSettings",
    "ProviderInstancePolicyProjection",
    "ProviderInstanceRetentionPolicy",
    "ProviderInstanceRetentionProjection",
    "ProviderInstanceSessionActionPolicy",
    "ProviderInstanceSessionActionProjection",
    "ProviderInstanceSharingPolicy",
    "ProviderInstanceSharingProjection",
    "ProviderInstanceVisualPolicy",
    "ProviderInstanceVisualProjection",
    "ProviderMenuPresentation",
    "ProviderPresentationFeature",
    "ProviderPresentationSettings",
    "project_collection_settings",
    "project_instance_policies",
    "project_presentation_settings",
]
