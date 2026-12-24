"""Every setting a person can change must be read by something that acts on it."""

from __future__ import annotations

import ast
from dataclasses import fields
from pathlib import Path

from jrbar.settings import AgentMonitorSettings

ROOT = Path(__file__).parents[1]
#: Files that only store, list, protect or copy settings.
STORAGE = {"settings.py", "settings_seal.py", "core_auth.py"}
SWIFT_STORAGE = {"StudioSearch.swift", "AlertsProfile.swift"}
#: Read where the scan does not look, and by what.
READ_ELSEWHERE = {
    "menu_bar_icon_style": "SettingsStore.swift hands it to the status item",
    "keep_display_awake_default_version": "settings.py: marks a default that was migrated",
    "notification_policy_version": "settings.py: marks an alert policy that was migrated",
}


def _loads(tree: ast.AST) -> set[str]:
    """Names read as ``x.name`` or ``getattr(x, "name")``."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            found.add(node.attr)
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "getattr" and len(node.args) > 1:
            name = node.args[1]
            if isinstance(name, ast.Constant) and isinstance(name.value, str):
                found.add(name.value)
    return found


def _read_by_the_daemon() -> set[str]:
    found = set()
    for path in (ROOT / "src" / "jrbar").rglob("*.py"):
        if path.name not in STORAGE:
            found |= _loads(ast.parse(path.read_text(encoding="utf-8")))
    return found


def _settings_methods() -> dict[str, set[str]]:
    """What each question the settings answer reads, by method name."""
    tree = ast.parse((ROOT / "src" / "jrbar" / "settings.py").read_text(encoding="utf-8"))
    owner = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "AgentMonitorSettings")
    return {
        item.name: _loads(item)
        for item in owner.body
        if isinstance(item, ast.FunctionDef) and not item.name.startswith(("with_", "_")) and item.name != "to_dict"
    }


def _app_sources() -> str:
    """The app without its Settings pages, which only show and write values."""
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in (ROOT / "app" / "Sources").rglob("*.swift")
        if not path.name.startswith("Settings") and path.name not in SWIFT_STORAGE
    )


def _settings_without_a_reader() -> set[str]:
    daemon, app = _read_by_the_daemon(), _app_sources()
    through_methods = set().union(*(reads for name, reads in _settings_methods().items() if name in daemon))
    return {
        field.name
        for field in fields(AgentMonitorSettings)
        if field.name not in daemon | through_methods and f'"{field.name}' not in app
    }


def test_every_setting_has_a_reader() -> None:
    """A setting nothing reads is a switch that does nothing. Connect it, or remove
    it with its row. Do not add it to READ_ELSEWHERE unless something acts on it."""
    assert _settings_without_a_reader() == set(READ_ELSEWHERE)
