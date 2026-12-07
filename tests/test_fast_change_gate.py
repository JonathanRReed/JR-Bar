from __future__ import annotations

import importlib
import os
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _gate():
    return importlib.import_module("scripts.verify_fast")


def test_fast_gate_fixture_lane_ends_with_provider_fixture_ownership__and_2_more(monkeypatch) -> None:
    # --- scenario: fast_gate_stops_on_first_failure_and_preserves_its_status
    gate = _gate()
    steps = gate.build_steps(
        python="/tmp/jr-bar-python",
        root=ROOT,
        fix=False,
    )[:3]
    calls: list[tuple[tuple[str, ...], Path, bool]] = []
    monkeypatch.setenv("PYTHONPATH", "/tmp/other-jrbar-source")
    monkeypatch.setenv("JRBAR_GATE_FIXTURE", "preserved")

    def run(command, *, cwd, check, env):
        assert env["PYTHONPATH"].split(os.pathsep) == [str(ROOT / "src"), "/tmp/other-jrbar-source"]
        assert env["JRBAR_GATE_FIXTURE"] == "preserved"
        calls.append((command, cwd, check))
        return SimpleNamespace(returncode=7 if len(calls) == 2 else 0)

    assert gate.run_steps(steps, root=ROOT, runner=run) == 7
    assert [call[0] for call in calls] == [steps[0].command, steps[1].command]
    assert all(call[1:] == (ROOT, False) for call in calls)


def test_makefile_and_hygiene_docs_expose_the_real_fast_gate__and_1_more() -> None:
    # --- scenario: makefile_and_hygiene_docs_expose_the_real_fast_gate
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    hygiene = (ROOT / "docs" / "REPOSITORY-HYGIENE.md").read_text(encoding="utf-8")

    assert "fast:" in makefile
    assert '"$(PYTHON)" scripts/verify_fast.py' in makefile
    assert "make fast" in hygiene
    assert "--targeted" not in hygiene
    assert "--no-build" not in hygiene

    # --- scenario: release_source_receipt_cannot_rebuild_or_clean_the_candidate
    release_gate = (ROOT / "scripts" / "verify_macos_release.sh").read_text(
        encoding="utf-8"
    )

    assert (
        "record_receipt source-gate \"$pkg\" ./scripts/verify.sh "
        "--no-bootstrap --skip-build --skip-clean-install"
    ) in release_gate
