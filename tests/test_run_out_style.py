import pytest

from jrbar.settings import AgentMonitorSettings, load_settings, save_settings, settings_from_mapping


@pytest.mark.parametrize("value", ["bad", []])
def test_missing_or_invalid_style_defaults_to_time_left(value):
    assert AgentMonitorSettings().usage_run_out_style == "time_left"
    assert settings_from_mapping({}).usage_run_out_style == "time_left"
    assert settings_from_mapping({"usage_run_out_style": value}).usage_run_out_style == "time_left"


@pytest.mark.parametrize("style", ["time_left", "clock"])
def test_style_persists_through_unrelated_changes(tmp_path, style):
    target = tmp_path / "settings.json"
    configured = AgentMonitorSettings().with_usage_run_out_style(style)
    save_settings(configured, target)
    reloaded = load_settings(target).with_completion_sweep_enabled(False)
    save_settings(reloaded, target)
    assert load_settings(target).usage_run_out_style == style
    assert load_settings(target).to_dict()["usage_run_out_style"] == style
