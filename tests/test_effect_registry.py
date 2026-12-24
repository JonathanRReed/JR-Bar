import pytest

from jrbar import colors as colors_module
from jrbar.effect_registry import (
    EFFECT_REGISTRY,
    SAFE_BLINK_CADENCES,
    EffectDefinition,
    EffectParameter,
    EffectRegistry,
    EffectRegistryError,
    blink_cadence,
    normalize_effect_parameters,
)


def test_catalog_is_deterministic_and_lookup_is_exact__and_2_more() -> None:
    # --- scenario: catalog_is_deterministic_and_lookup_is_exact
    assert EFFECT_REGISTRY.get("missing") is None

    # --- scenario: reduced_motion_uses_declared_fallback
    assert EFFECT_REGISTRY.reduced_motion("rainbow").identifier == "none"
    assert EFFECT_REGISTRY.reduced_motion("none").identifier == "none"


def test_provider_animation_catalog_is_authoritative_and_keeps_ui_order__and_2_more() -> None:
    # --- scenario: provider_animation_catalog_is_authoritative_and_keeps_ui_order
    effects = EFFECT_REGISTRY.catalog("provider_animation")

    assert tuple(effect.identifier for effect in effects) == (
        colors_module.PROVIDER_ANIMATION_CHOICES
    )

    # --- scenario: provider_animation_reduced_motion_fallback_is_steady
    for effect in EFFECT_REGISTRY.catalog("provider_animation"):
        assert effect.reduce_motion_fallback == colors_module.MOTION_STEADY
        assert EFFECT_REGISTRY.reduced_motion(effect.identifier).identifier == "steady"

    # --- scenario: provider_animation_metadata_is_structured_and_deterministic
    effects = EFFECT_REGISTRY.catalog("provider_animation")

    # Studio lists them as Calm, Moving and Bright, straight from this field.
    energy = {effect.identifier: effect.energy for effect in effects}
    assert set(energy.values()) == {"low", "medium", "high"}
    assert (energy["ember"], energy["comet"], energy["blink"]) == ("low", "medium", "high")
    # Automatic follows the state, so it alone has nothing to set.
    assert [effect.identifier for effect in effects if not effect.parameter_metadata] == ["auto"]



def test_parameter_normalization_applies_defaults_in_schema_order__and_2_more() -> None:
    # --- scenario: parameter_normalization_applies_defaults_in_schema_order
    normalized = normalize_effect_parameters(
        "chase",
        {"direction": "reverse", "duration_seconds": 3},
    )

    assert normalized == {
        "duration_seconds": 3.0,
        "direction": "reverse",
        "crests": 1,
        "softness": 1.0,
    }
    assert tuple(normalized) == (
        "duration_seconds",
        "direction",
        "crests",
        "softness",
    )

    # --- scenario: parameter_normalization_rejects_unknown_or_unsafe_values
    for effect_id, parameters, message in [
        ("chase", {"unknown": 1}, "unknown parameters"),
        ("chase", {"duration_seconds": True}, "number"),
        ("chase", {"crests": 0}, "at least"),
        ("chase", {"direction": "sideways"}, "one of"),
        ("gradient", {"palette": ["#112233"]}, "at least"),
        ("gradient", {"palette": ["#112233", "bad"]}, "hex color"),
    ]:
        with pytest.raises(EffectRegistryError, match=message):
            normalize_effect_parameters(effect_id, parameters)

    # --- scenario: palette_normalization_is_immutable_and_canonical
    palette = ["#aabbcc", "#123456"]

    normalized = normalize_effect_parameters("gradient", {"palette": palette})
    palette.append("#FFFFFF")

    assert normalized["palette"] == ("#AABBCC", "#123456")



def test_blink_uses_only_named_cadences_below_the_existing_flash_ceiling__and_2_more() -> None:
    # --- scenario: blink_uses_only_named_cadences_below_the_existing_flash_ceiling
    assert tuple(cadence.identifier for cadence in SAFE_BLINK_CADENCES) == (
        "calm",
        "deliberate",
        "double",
    )
    assert all(cadence.peak_flash_hz <= 2.0 for cadence in SAFE_BLINK_CADENCES)
    assert normalize_effect_parameters("blink", {})["cadence"] == "calm"
    assert blink_cadence("double").pulses == 2
    with pytest.raises(KeyError):
        blink_cadence("custom")

    # --- scenario: parameter_definition_rejects_invalid_schema_defaults
    with pytest.raises(EffectRegistryError, match="default"):
        EffectParameter(
            "direction",
            "choice",
            "sideways",
            "Direction of travel.",
            choices=("forward", "reverse"),
        )
    with pytest.raises(EffectRegistryError, match="bounds"):
        EffectParameter(
            "speed",
            "number",
            1.0,
            "Speed multiplier.",
            minimum=2.0,
            maximum=1.0,
        )

    # --- scenario: duplicate_identifiers_must_not_conflict
    item = EffectDefinition("x", "X", "x", "x")
    assert EffectRegistry((item, item)).get("x") == item
    with pytest.raises(EffectRegistryError):
        EffectRegistry((item, EffectDefinition("x", "Other", "x", "x")))



def test_definition_validates_contract() -> None:
    for kwargs in [{"safety": "danger"}, {"energy": "extreme"}, {"version": 0}]:
        with pytest.raises(EffectRegistryError):
            EffectDefinition("x", "X", "x", "x", **kwargs)


def test_unrepresentable_numeric_parameters_fail_with_registry_errors() -> None:
    enormous = 10**400
    with pytest.raises(EffectRegistryError, match="bounds"):
        EffectParameter("speed", "number", 1, "Speed multiplier.", maximum=enormous)
    with pytest.raises(EffectRegistryError, match="default"):
        EffectParameter("speed", "number", enormous, "Speed multiplier.")
    parameter = EffectParameter("speed", "number", 1, "Speed multiplier.")
    with pytest.raises(EffectRegistryError, match="finite"):
        parameter.normalize(enormous)


@pytest.mark.parametrize("motion", [
    "chase", "scanner", "comet", "flicker", "twinkle", "bloom", "gradient",
])
def test_offered_minimum_duration_keeps_shared_native_timing(motion):
    from light_audit import Case, Firmware, catalogue, inspect

    variant = next(v for v in catalogue() if v.name == motion + ".low")
    for counts in ((1, 1), (2, 2), (3, 1), (2, 1, 1)):
        result = inspect(Case(variant, "round_robin", counts, 8, "working"), Firmware())
        assert "share_fidelity" not in result.failures, (motion, counts, result.failures)


@pytest.mark.parametrize("motion", [effect.identifier for effect in EFFECT_REGISTRY.catalog("provider_animation")])
def test_offered_duration_never_substitutes_a_different_motion(motion):
    from light_audit import Case, Firmware, catalogue, inspect

    variant = next(v for v in catalogue() if v.name == motion + ".low")
    firmware = Firmware()
    for leds in (2, 8):
        result = inspect(Case(variant, "round_robin", (1,), leds, "working"), firmware)
        assert result.played == motion, (motion, leds, result.warnings)
        assert not result.failures, (motion, leds, result.failures)
