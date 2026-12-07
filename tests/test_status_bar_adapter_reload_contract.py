from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "jrbar" / "status_bar.py"


def test_status_bar_adapters_preserve_originals_on_the_runtime_module__and_2_more() -> None:
    # --- scenario: device_identity_comes_from_the_cache_never_a_diskutil_fork
    source = SOURCE.read_text(encoding="utf-8")
    calls = {
        node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
    }
    assert "DeviceIdentityCache" in source
    assert "diskutil" not in source
    assert "subprocess" not in source
    assert "run" not in calls
