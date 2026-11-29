"""The daemon and the app agree on the menu bar icon style.

The daemon keeps the choice (``menu_bar_icon_style``) and the app draws it
(``StatusIconStyle``). If their defaults differ, a fresh install shows one
look until the first settings frame and another after it. This reads the
Swift enum's source, so the two stay pinned to one answer.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

from jrbar.settings import (
    DEFAULT_MENU_BAR_ICON_STYLE,
    MENU_BAR_ICON_STYLES,
    AgentMonitorSettings,
    load_settings,
    normalize_menu_bar_icon_style,
    save_settings,
)

RENDERER = Path(__file__).resolve().parents[1] / "app/Sources/JRBarUI/StatusIconRenderer.swift"


def _swift_source() -> str:
    return RENDERER.read_text(encoding="utf-8")


def _swift_styles(source: str) -> list[str]:
    styles: list[str] = []
    start = source.index("public enum StatusIconStyle")
    source = source[start : source.index("public init(setting", start)]
    for match in re.finditer(r'^\s*case (\w+)(?: = "(\w+)")?\s*$', source, flags=re.MULTILINE):
        styles.append(match.group(2) or match.group(1))
    return styles


def test_the_daemon_default_is_the_apps_default() -> None:
    source = _swift_source()
    fallback = re.search(r"self = Self\(knownSetting: setting\) \?\? \.(\w+)", source)
    assert fallback is not None
    app_default = fallback.group(1)
    assert DEFAULT_MENU_BAR_ICON_STYLE == app_default
    assert AgentMonitorSettings().menu_bar_icon_style == app_default
    assert normalize_menu_bar_icon_style(None) == app_default
    assert normalize_menu_bar_icon_style("neon") == app_default


def test_the_daemon_lists_every_style_the_app_can_write() -> None:
    assert set(_swift_styles(_swift_source())) == set(MENU_BAR_ICON_STYLES)


def test_legacy_styles_decode() -> None:
    for value in ("glyph", "glyph_ring", "orbit", "hidden"):
        assert normalize_menu_bar_icon_style(value) == "mark"
    for value in ("compact_percent", "glyph_label", "meters_percent"):
        assert normalize_menu_bar_icon_style(value) == "mark_numbers"
    assert normalize_menu_bar_icon_style("agents") == "agents"
    assert normalize_menu_bar_icon_style("meters") == "meters"


def test_saved_meters_move_to_mark_once(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"menu_bar_icon_style": "meters", "extension_field": 42}))
    assert load_settings(path, track=False).menu_bar_icon_style == "mark"
    assert json.loads(path.read_text())["menu_bar_icon_style"] == "meters"
    migrated = load_settings(path)
    assert migrated.menu_bar_icon_style == "mark"
    saved = json.loads(path.read_text())
    assert saved["menu_bar_mark_migrated"] is True
    assert saved["extension_field"] == 42
    save_settings(replace(migrated, menu_bar_icon_style="meters"), path)
    assert load_settings(path).menu_bar_icon_style == "meters"
