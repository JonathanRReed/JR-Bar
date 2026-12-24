from __future__ import annotations

import ast
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
STATUS_BAR = ROOT / "src" / "jrbar" / "daemon_controller.py"


def _function(path: Path, name: str) -> ast.FunctionDef:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    matches = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == name
    ]
    assert len(matches) == 1, f"expected one {name}, found {len(matches)}"
    return matches[0]


def _calls(node: ast.AST) -> list[str]:
    result = []
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        if isinstance(child.func, ast.Name):
            result.append(child.func.id)
        elif isinstance(child.func, ast.Attribute):
            result.append(child.func.attr)
    return result


def test_operator_history_uses_the_shared_writer() -> None:
    events = _function(STATUS_BAR, "_enqueue_operator_history_events")

    assert "submit" in _calls(events)
    assert "Thread" not in _calls(events)


def test_termination_runs_a_write_that_was_still_queued() -> None:
    from tests.test_jrbar import isolate_controller

    case = unittest.TestCase()
    isolate_controller(case)
    try:
        controller = case.controller
        running, release, written = threading.Event(), threading.Event(), threading.Event()

        def block_writer() -> None:
            running.set()
            release.wait(5.0)

        controller._persistence_writer.submit("test-block", block_writer)
        assert running.wait(5.0)
        controller._persistence_writer.submit("settings", written.set)
        close = controller._persistence_writer.close

        def close_after_release(**kwargs):
            assert not written.is_set()
            release.set()
            return close(**kwargs)

        controller.monitor = None
        with (
            patch.object(controller._persistence_writer, "close", close_after_release),
            patch.object(controller.virtual_status_device, "terminate"),
            patch.object(controller, "stop_event_server"),
            patch.object(controller.closed_lid_awake, "release"),
            patch.object(controller.keep_awake, "release"),
        ):
            controller.applicationWillTerminate_(None)
        assert written.is_set()
    finally:
        release.set()
        case.doCleanups()
