"""Every picker shows every value the service accepts for its setting.

The accepted values are found by asking the real loader, not by copying a list,
and are shared with the app in ``setting-values.json``. ``SettingPickerValuesTests``
checks each picker against that file. A new value breaks this test first, then
the picker that cannot show it.
"""

from __future__ import annotations

import ast
import copy
import json
import re
from pathlib import Path

import pytest

from jrbar.core_runtime import settings_from_document
from jrbar.settings import AgentMonitorSettings, DeviceDisplaySetting

ROOT = Path(__file__).parents[1]
SOURCES = ROOT / "src" / "jrbar"
SHARED = ROOT / "app" / "Tests" / "JRBarAppTests" / "Fixtures" / "setting-values.json"

#: Settings with fixed values and no picker, and what sets them instead.
NO_PICKER = {
    "call_quiet_mode": "the Silence during calls switch",
    "meeting_quiet_mode": "the settings file",
    "away_quiet_mode": "the settings file",
    "led_display": "each light has its own display picker",
    "devices.0.signal_policy": "the Asks only switch",
    "focus_signal_policy.*": "the settings file",
    "colors.mode_animation.*": "the Effect Studio, from the service's effect list",
    **{
        f"lid_{moment}_animation.shape": "the lid looks, from the service's own list"
        for moment in ("closed", "open", "closed_active", "open_active")
    },
    "colors.blend_mode": "the mix menu, from the service's own list",
    "devices.0.blend_mode": "the mix menu, from the service's own list",
}
#: Objects whose entries each hold one of the values, with a key to try.
KEYED = {
    "escalation_tier_by_provider": "claude",
    "session_open_preferences": "claude",
    "focus_profile_rules": "work",
    "focus_signal_policy": "work",
}


def _document() -> dict:
    device = DeviceDisplaySetting(device_id="sidepulse:dot:A", name="Dot", path="/Volumes/PulseDot")
    return AgentMonitorSettings(devices=(device,)).to_dict()


def _leaves(value: object, path: tuple = ()) -> dict[tuple, object]:
    if isinstance(value, dict) and value:
        return {k: v for key, item in value.items() for k, v in _leaves(item, (*path, key)).items()}
    if path == ("devices",):
        return _leaves(value[0], ("devices", 0))
    return {path: value}


def _candidates() -> set[str]:
    """Every word the loader and the modules it asks could compare with."""

    def imported(name: str) -> set[str]:
        return {
            node.module
            for node in ast.walk(trees[name])
            if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module in trees
        }

    trees = {path.stem: ast.parse(path.read_text(encoding="utf-8")) for path in SOURCES.glob("*.py")}
    near = {"settings"} | imported("settings")
    near |= set().union(*(imported(name) for name in near))
    return {
        node.value
        for name in near
        for node in ast.walk(trees[name])
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,31}", node.value)
    }


def _kept(paths: list[tuple], value: object) -> set[tuple]:
    """The settings that still hold this value after a trip through the loader."""
    document = _document()
    for path in paths:
        if path[0] in KEYED:
            document[path[0]] = {path[1]: value}
            continue
        parent = document
        for step in path[:-1]:
            parent = parent[step]
        parent[path[-1]] = copy.copy(value)
    after = _leaves(settings_from_document(document).to_dict())
    return {path for path in paths if after.get(path) == value}


def _name(path: tuple) -> str:
    if path[0] in KEYED or path[:2] == ("colors", "mode_animation"):
        path = (*path[:-1], "*")
    return ".".join(map(str, path))


@pytest.fixture(scope="module")
def accepted() -> dict[str, list]:
    """Each setting with fixed values, and the values the loader keeps."""
    texts = [
        path
        for path, value in _leaves(_document()).items()
        if (value is None or isinstance(value, str)) and path[0] not in KEYED
    ] + list(KEYED.items())
    choices = [path for path in texts if path not in _kept(texts, "zz_not_a_choice")]
    found: dict[str, set] = {}
    for word in _candidates():
        for path in _kept(choices, word):
            found.setdefault(_name(path), set()).add(word)
    days = ("usage_graph_days",)
    found[_name(days)] = {count for count in range(1, 401) if _kept([days], count)}
    return {name: sorted(values) for name, values in found.items()}


def test_the_app_checks_its_pickers_against_what_the_service_accepts(accepted) -> None:
    expected = {name: values for name, values in accepted.items() if name not in NO_PICKER}
    assert json.loads(SHARED.read_text(encoding="utf-8")) == expected, (
        f"{SHARED.relative_to(ROOT)} should hold:\n{json.dumps(expected, indent=2, sort_keys=True)}"
    )


def test_every_setting_listed_without_a_picker_still_has_fixed_values(accepted) -> None:
    assert set(NO_PICKER) <= set(accepted)
