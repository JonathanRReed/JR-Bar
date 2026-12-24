#!/usr/bin/env python3
"""Which tests run which functions: recorded by a full run, used to pick the tests for a change.

`make test-full` loads this file as a pytest plugin. It notes every function in `src/jrbar` and
`scripts` that each test enters, how long the test took and the commit, and saves that as one file
in the repository's `.git` folder, so every worktree shares it. `pick()` compares the working tree
with that commit and returns the tests that enter the functions that changed, narrow and quick ones
first, within a time budget. `make fast` runs them. What it cannot see is in `Pick.notes`.
"""

from __future__ import annotations

import ast
import gzip
import json
import os
import re
import subprocess
import sys
import time
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECORDED = ("src/jrbar/", "scripts/")
BUDGET_SECONDS = 30.0
MAP_NAME = "jrbar-test-map.json.gz"


def _git(root: Path, *arguments: str) -> str:
    result = subprocess.run(("git", *arguments), cwd=root, capture_output=True, text=True, check=False)
    return result.stdout if result.returncode == 0 else ""


def map_path(root: Path = ROOT) -> Path:
    return (root / (_git(root, "rev-parse", "--git-common-dir").strip() or ".git") / MAP_NAME).resolve()


# --- recording: a pytest plugin -------------------------------------------------------------------


class Recorder:
    """Notes the functions each test enters. `sys.monitoring` calls once per function per test, so it is cheap."""

    TOOL = 4

    def __init__(self, part: Path) -> None:
        self.part = part
        self.prefix = str(ROOT) + "/"
        self.entered: set[str] = set()
        self.tests: dict[str, list] = {}

    def start(self) -> None:
        monitoring = sys.monitoring
        monitoring.use_tool_id(self.TOOL, "jrbar-test-map")
        monitoring.register_callback(self.TOOL, monitoring.events.PY_START, self._enter)
        monitoring.set_events(self.TOOL, monitoring.events.PY_START)

    def _enter(self, code, _offset):
        name = code.co_filename
        if name.startswith(self.prefix) and name[len(self.prefix):].startswith(RECORDED):
            self.entered.add(f"{name[len(self.prefix):]}::{code.co_qualname.replace('<locals>.', '')}")
        return sys.monitoring.DISABLE

    @contextmanager
    def test(self, nodeid: str):
        self.entered = set()
        sys.monitoring.restart_events()
        began = time.process_time()
        try:
            yield
        finally:
            self._note(nodeid, time.process_time() - began)

    def _note(self, nodeid: str, seconds: float) -> None:
        row = self.tests.setdefault(nodeid.split("[")[0], [0.0, set()])
        row[0] += seconds
        row[1] |= self.entered

    def stop(self) -> None:
        sys.monitoring.set_events(self.TOOL, 0)
        sys.monitoring.free_tool_id(self.TOOL)
        self.part.write_text(json.dumps({t: [round(s, 3), sorted(f)] for t, (s, f) in self.tests.items()}))


def pytest_configure(config) -> None:
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    target = map_path()
    if worker is None:
        config._jrbar_map = target
        for stale in target.parent.glob(MAP_NAME + ".part-*"):
            stale.unlink()
    if worker or not getattr(config.option, "numprocesses", None):  # with workers, the main process runs no test
        config._jrbar_recorder = Recorder(target.with_name(f"{MAP_NAME}.part-{worker or 'main'}"))
        config._jrbar_recorder.start()


def pytest_runtest_protocol(item, nextitem):
    recorder = getattr(item.config, "_jrbar_recorder", None)
    if recorder is None:
        return (yield)
    with recorder.test(item.nodeid):
        return (yield)


try:  # the plugin half needs pytest; picking does not
    import pytest

    pytest_runtest_protocol = pytest.hookimpl(wrapper=True, tryfirst=True)(pytest_runtest_protocol)
except ImportError:
    pass


def pytest_unconfigure(config) -> None:
    recorder = getattr(config, "_jrbar_recorder", None)
    if recorder is not None:
        recorder.stop()
    if hasattr(config, "_jrbar_map"):
        save(config._jrbar_map)


def save(target: Path) -> None:
    """Join the workers' parts into one map. A run of only some tests never replaces a full one."""
    tests: list[list] = []
    covers: dict[str, int] = defaultdict(int)
    for part in sorted(target.parent.glob(MAP_NAME + ".part-*")):
        for test, (seconds, functions) in json.loads(part.read_text()).items():
            for name in functions:
                covers[name] |= 1 << len(tests)
            tests.append([test, seconds])
        part.unlink()
    files = {test.split("::")[0] for test, _ in tests}
    if len(files) < 0.9 * len(list((ROOT / "tests").glob("test_*.py"))):
        print("test map: not saved, this was not a full run")
        return
    body = {"commit": _git(ROOT, "rev-parse", "HEAD").strip(), "tests": tests,
            "covers": {name: format(bits, "x") for name, bits in covers.items()}}
    fresh = target.with_name(MAP_NAME + f".new-{os.getpid()}")
    fresh.write_bytes(gzip.compress(json.dumps(body).encode(), 5))
    os.replace(fresh, target)
    print(f"test map: {len(tests)} tests, {len(covers)} functions, saved for `make fast`")


# --- picking ---------------------------------------------------------------------------------------


@dataclass
class Pick:
    tests: tuple[str, ...] = ()
    seconds: float = 0.0
    notes: list[str] = field(default_factory=list)


def _parts(source: str) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Every function's code without its docstring, and every other statement by the names it sets."""
    functions: dict[str, list[str]] = defaultdict(list)
    rest: dict[str, str] = {}

    def visit(body, path: str, inside_function: bool = False) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{path}{node.name}"
                visit(node.body, name + ".", True)
                if ast.get_docstring(node, clean=False) is not None:
                    node.body = node.body[1:] or [ast.Pass()]
                functions[name].append(ast.dump(node))
            elif isinstance(node, ast.ClassDef):
                visit(node.body, f"{path}{node.name}.", inside_function)
                rest[f"class {path}{node.name}"] = ast.dump(ast.Tuple([*node.bases, *node.decorator_list]))
            elif not inside_function:
                named = [n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
                named += [a.asname or a.name for n in ast.walk(node) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names]
                if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
                    rest[f"{path}{','.join(named)}#{type(node).__name__}"] = ast.dump(node)

    visit(ast.parse(source).body, "")
    return functions, rest


def changed_functions(old: str, new: str) -> tuple[set[str], set[str]]:
    """(functions whose code differs, names set outside functions that differ)."""
    (before, before_rest), (after, after_rest) = _parts(old), _parts(new)
    functions = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    names: set[str] = set()
    for key in before_rest.keys() | after_rest.keys():
        if before_rest.get(key) != after_rest.get(key):
            names |= {word for word in re.split(r"[ ,.]", key.split("#")[0]) if word and word != "class"}
    return functions, names


def changed_files(root: Path, base: str) -> list[str]:
    tracked = _git(root, "diff", "--name-only", "--no-renames", base, "--").split("\n")
    return sorted({*filter(None, tracked), *filter(None, _git(root, "ls-files", "-o", "--exclude-standard").split("\n"))})


def _bits(value: int):
    while value:
        low = value & -value
        yield low.bit_length() - 1
        value ^= low


def choose(wanted: dict[str, int], tests: list[list], breadth: list[int], budget: float) -> tuple[list[int], float, int]:
    """Take turns between the changed functions, each time adding its narrowest, quickest test, until the budget."""
    queues = {name: sorted(_bits(value), key=lambda i: (tests[i][1] + 0.02) * breadth[i], reverse=True)
              for name, value in wanted.items() if value}
    candidates = len({i for queue in queues.values() for i in queue})
    taken: dict[int, None] = {}
    spent = 0.0
    while queues:
        for name in list(queues):
            queue = queues[name]
            while queue and queue[-1] in taken:
                queue.pop()
            if not queue:
                del queues[name]
                continue
            index = queue.pop()
            if spent + tests[index][1] <= budget or not taken:
                taken[index] = None
                spent += tests[index][1]
    return list(taken), spent, candidates - len(taken)


def pick(root: Path = ROOT, *, budget: float = BUDGET_SECONDS, path: Path | None = None) -> Pick | None:
    """The tests for what changed since the last recorded full run, or None when there is no map to use."""
    path = path or map_path(root)
    try:
        body = json.loads(gzip.decompress(path.read_bytes()))
    except (OSError, ValueError, EOFError):
        return None
    base = _git(root, "merge-base", "HEAD", body["commit"]).strip()
    if not base:
        return None
    tests, covers = body["tests"], {name: int(bits, 16) for name, bits in body["covers"].items()}
    breadth = [0] * len(tests)
    for bits in covers.values():
        for index in _bits(bits):
            breadth[index] += 1
    chosen, wanted, unseen = Pick(), {}, []
    whole: set[str] = set()
    texts = {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in sorted((root / "tests").glob("*.py"))}
    for name in changed_files(root, base):
        file = root / name
        if name.startswith("tests/") and name.endswith(".py"):
            if not file.exists():
                continue
            if file.name.startswith("test_"):
                whole.add(name)
            elif file.name == "conftest.py":
                chosen.notes.append("tests/conftest.py changed: every test uses it, so only a full run checks it")
                whole |= {t for t, text in texts.items() if "/test_" in t and "conftest" in text}
            else:
                whole |= {t for t, text in texts.items() if re.search(rf"\b{file.stem}\b", text) and "/test_" in t}
        elif name.endswith(".py") and name.startswith(RECORDED):
            old, new = _git(root, "show", f"{base}:{name}"), file.read_text(encoding="utf-8") if file.exists() else ""
            try:
                functions, names = changed_functions(old, new)
            except SyntaxError:
                chosen.notes.append(f"{name} does not parse")
                continue
            if names:
                # A constant, an import or a class field: ask the functions of this file that mention it.
                for known in covers:
                    if known.startswith(name + "::"):
                        functions |= {known.split("::")[1]} if _mentions(old + new, known.split("::")[1], names) else set()
            for function in functions:
                key = f"{name}::{function}"
                wanted[key] = covers.get(key, 0)
                if not wanted[key]:
                    unseen.append(f"{Path(name).name}:{function}")
        elif name.endswith(".swift"):
            if not any("Swift" in note for note in chosen.notes):
                chosen.notes.append("Swift changed: run the matching suite with `swift test --filter`")
        else:
            whole |= {t for t, text in texts.items() if "/test_" in t and Path(name).name in text}
    whole_cost = sum(seconds for test, seconds in tests if test.split("::")[0] in whole)
    taken, spent, left = choose(wanted, tests, breadth, max(budget - whole_cost, budget / 3))
    kept = {tests[i][0] for i in taken if tests[i][0].split("::")[0] in texts and tests[i][0].split("::")[0] not in whole
            and f"def {tests[i][0].split('::')[-1]}(" in texts[tests[i][0].split("::")[0]]}
    chosen.tests, chosen.seconds = tuple([*sorted(whole), *sorted(kept)]), spent + whole_cost
    if left:
        chosen.notes.append(f"{left} more tests also enter the changed code; the full run has them")
    if unseen:
        chosen.notes.append(f"no test entered these at the last full run: {', '.join(sorted(unseen)[:6])}"
                            + (f" and {len(unseen) - 6} more" if len(unseen) > 6 else ""))
    return chosen


def _mentions(source: str, function: str, names: set[str]) -> bool:
    name = function.split(".")[-1]
    return any(re.search(rf"\b(?:{'|'.join(map(re.escape, names))})\b", block)
               for block in re.findall(rf"(?ms)^[ ]*(?:async )?def {re.escape(name)}\(.*?(?=^[ ]*(?:async )?def |^class |\Z)", source))


def main() -> int:
    chosen = pick()
    if chosen is None:
        print("no test map yet: `make test-full` records one")
        return 1
    print("\n".join(chosen.tests))
    print(f"# {len(chosen.tests)} picks, about {chosen.seconds:.0f} s of work", *chosen.notes, sep="\n# ", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
