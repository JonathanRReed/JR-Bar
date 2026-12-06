from __future__ import annotations

import ast
from pathlib import Path

import pytest

TEST_ROOT = Path(__file__).resolve().parent


def _modules(tree: ast.AST) -> tuple[dict[str, str], dict[str, str]]:
    modules: dict[str, str] = {}
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return modules, names


def _test_trees():
    for path in sorted(TEST_ROOT.glob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        yield path, source, ast.parse(source, filename=str(path))


def _call(source: str) -> ast.Call:
    expression = ast.parse(source).body[0]
    assert isinstance(expression, ast.Expr)
    assert isinstance(expression.value, ast.Call)
    return expression.value


def _is_unbounded_join(node: ast.Call) -> bool:
    if not isinstance(node.func, ast.Attribute) or node.func.attr != "join":
        return False
    timeout = next(
        (keyword for keyword in node.keywords if keyword.arg == "timeout"),
        None,
    )
    if timeout is not None:
        return isinstance(timeout.value, ast.Constant) and timeout.value.value is None
    return not node.args or (
        isinstance(node.args[0], ast.Constant) and node.args[0].value is None
    )


@pytest.fixture(scope="module")
def timing_violations():
    timing = []
    random_seeds = []
    javascript_timeout_marker = "set" + "Timeout("
    for path, source, tree in _test_trees():
        if javascript_timeout_marker in source:
            timing.append(f"{path.name}: embedded JavaScript timeout")
        modules, names = _modules(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            where = f"{path.name}:{node.lineno}"
            if (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and modules.get(node.func.value.id) == "time"
                and node.func.attr == "sleep"
            ) or (
                isinstance(node.func, ast.Name)
                and names.get(node.func.id) == "time.sleep"
            ):
                timing.append(f"{where}: wall-clock sleep")
            if _is_unbounded_join(node):
                timing.append(f"{where}: unbounded join")
            is_random_constructor = (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and modules.get(node.func.value.id) == "random"
                and node.func.attr == "Random"
            ) or (
                isinstance(node.func, ast.Name)
                and names.get(node.func.id) == "random.Random"
            )
            if is_random_constructor and not node.args and not node.keywords:
                random_seeds.append(f"{where}: unseeded Random")
    return timing, random_seeds


def test_join_detector_rejects_every_unbounded_form__and_2_more(timing_violations) -> None:
    # --- scenario: join_detector_rejects_every_unbounded_form
    for source in ("worker.join()", "worker.join(None)", "worker.join(timeout=None)"):
        assert _is_unbounded_join(_call(source)) is True

    # --- scenario: join_detector_accepts_explicitly_bounded_forms
    for source in ("worker.join(0.1)", "worker.join(timeout=0.1)"):
        assert _is_unbounded_join(_call(source)) is False

    # --- scenario: tests_do_not_sleep_or_join_without_a_bound
    assert timing_violations[0] == [], (
        "tests never sleep on the wall clock or join without a bound: wait on an event "
        "or a condition with a timeout, and pass clocks in as arguments"
    )


def test_test_random_generators_always_have_an_explicit_seed(timing_violations) -> None:
    assert timing_violations[1] == [], "a test's Random takes an explicit seed so a failure replays"
