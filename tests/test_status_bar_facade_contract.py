"""Contracts for the single compatibility facade around the AppKit runtime."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FACADE = ROOT / "src" / "jrbar" / "status_bar.py"
PRODUCTION_FACADE = ROOT / "src" / "jrbar" / "_status_bar_production.py"


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def test_the_facade_starts_nothing_when_run__and_2_more() -> None:
    production_tree = _tree(PRODUCTION_FACADE)

    forbidden_assignments = [
        node
        for tree in (production_tree, _tree(FACADE))
        for node in ast.walk(tree)
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign))
        and any(
            isinstance(candidate, ast.Attribute)
            and candidate.attr in {
                "projected_rows_for_device",
                "projection_for_device",
            }
            for candidate in ast.walk(node)
        )
    ]
    assert forbidden_assignments == [], "do not mutate Cocoa methods after class creation"
