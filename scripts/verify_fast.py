#!/usr/bin/env python3
"""Fast, fail-closed verification for ordinary JR-Bar source changes.

When a full run has recorded a test map (`make test-full`, scripts/test_map.py), the
focused step runs the tests that enter the code changed since then, and the tests of
the checkers themselves run only when a checker changed. Without a map, as on CI, the
fixed lists below run. Either way this is a quick answer, not the full suite.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import test_map  # noqa: E402

CHECK_PATHS: Final = ("src", "tests", "packaging", "scripts")
IMPORT_MODULES: Final = (
    "jrbar",
    "jrbar.adaptive_refresh",
    "jrbar.hook_client",
    "jrbar.settings",
    "jrbar.status_bar",
    "jrbar._status_bar_production",
    "jrbar.provider_usage_controller_actions",
    "jrbar.provider_usage_status_bar",
    "jrbar.why_light_context",
)
CONTRACT_TESTS: Final = (
    "tests/test_deterministic_timing_contract.py",
    "tests/test_status_bar_facade_contract.py",
    "tests/test_status_bar_adapter_reload_contract.py",
    "tests/test_provider_usage_status_bar_contract.py",
    "tests/test_workflow_contract.py",
    "tests/test_repository_hygiene.py",
    "tests/test_build_script_contract.py",
    "tests/test_runtime_notices.py",
    "tests/test_build_origin_metadata.py",
    "tests/test_sbom_binding.py",
    "tests/test_runtime_sbom.py",
    "tests/test_packaging_namespace.py",
    "tests/test_dependency_and_entitlements.py",
    # The provider marks are current with their pinned sources.
    "tests/test_provider_logo_data.py",
    # The protocol doc names every command the daemon answers.
    "tests/test_core_protocol_doc_contract.py",
    "tests/test_swift_test_gates.py",
)
# These test the checkers and the release scripts, not the tree: the checks themselves
# are steps of their own. The map picks them when one of those files changes.
CHECKER_TESTS: Final = (
    "tests/test_temp_cleanup.py",
    "tests/test_release_gate_contract.py",
    "tests/test_executable_packaging.py",
    "tests/test_design_token_guard.py",
    # The agent rules in AGENTS.md that a machine can check.
    "tests/test_agent_rules_guard.py",
)
FIXTURE_TESTS: Final = (
    "tests/test_provider_adapters.py",
    "tests/test_provider_usage_parsers.py",
    "tests/test_integration_compatibility_manifest.py",
    "tests/test_settings_schema_coverage.py",
    "tests/test_provider_usage_fixture_contract.py",
    "tests/test_provider_fixture_ownership.py",
)
FOCUSED_TESTS: Final = (
    "tests/test_creator_micro_adapter.py",
    "tests/test_creator_micro_wire_conformance.py",
    "tests/test_creator_micro_setup.py",
    "tests/test_creator_micro_keymap.py",
    "tests/test_creator_micro_setup_rpc.py",
    "tests/test_deck_control_center_contracts.py",
    "tests/test_deck_input_dispatch.py",
    "tests/test_deck_control_settings.py",
    "tests/test_deck_final_readiness.py",
    "tests/test_final_test_entrypoint.py",

    "tests/test_adaptive_refresh_acceptance.py",
    "tests/test_core_state.py",
    "tests/test_core_state_determinism.py",
    "tests/test_refresh_admission.py",
    "tests/test_presentation_policy.py",
    "tests/test_presentation_safety_compiler.py",
    "tests/test_hook_client.py",
    "tests/test_hook_ingress.py",
    "tests/test_daemon_disk_writes.py",
    "tests/test_hook_single_write_budget.py",
    "tests/test_hook_retry_order.py",
    "tests/test_sqlite_write_bounds.py",
    "tests/test_provider_reset_delivery_feedback.py",
    "tests/test_provider_usage_sync_service.py",
    "tests/test_provider_usage_controller_actions.py",
    "tests/test_provider_feature_settings.py",
    "tests/test_provider_contracts.py",
    "tests/test_provider_instances.py",
    "tests/test_provider_state_boundaries.py",
    "tests/test_provider_usage_settings.py",
    "tests/test_provider_usage_runtime.py",
    "tests/test_provider_usage_store.py",
    "tests/test_provider_usage_sync.py",
    "tests/test_provider_usage_menu.py",
    "tests/test_usage_event_hooks.py",
    "tests/test_usage_graph_worker.py",
    "tests/test_local_health.py",
    "tests/test_why_light_context.py",
    "tests/test_why_light_projection.py",
    # Session rows never invent a phase, a start time or an ask.
    "tests/test_core_projection.py",
    # The colour model and its motion: live code that used to share test
    # files with the retired Settings window.
    "tests/test_colors_model.py",
)


@dataclass(frozen=True, slots=True)
class GateStep:
    name: str
    command: tuple[str, ...]


def _pytest_step(python: str, name: str, tests: tuple[str, ...]) -> GateStep:
    return GateStep(name, (python, "-m", "pytest", "-q", *tests))


def _focused_step(python: str, change: test_map.Pick | None) -> GateStep:
    if change is None:
        return _pytest_step(python, "Focused tests", FOCUSED_TESTS)
    if not change.tests:
        return GateStep("Focused tests", (python, "-c", "print('    no test enters what changed')"))
    step = _pytest_step(python, "Focused tests", change.tests)
    return GateStep(step.name, (*step.command, "-n", "4")) if change.seconds > 5 else step


def build_steps(*, python: str, root: Path, fix: bool, change: test_map.Pick | None = None) -> tuple[GateStep, ...]:
    """Build the complete auditable step list without executing anything."""
    contract = CONTRACT_TESTS if change else (*CHECKER_TESTS, *CONTRACT_TESTS)
    import_code = (
        "import importlib; "
        f"names={IMPORT_MODULES!r}; "
        "[importlib.import_module(name) for name in names]"
    )
    ordinary = (
        GateStep("Ruff", (python, "-m", "ruff", "check", *CHECK_PATHS)),
        GateStep("Swift test gates", (python, str(root / "scripts" / "swift_test_gates.py"), "check")),
        GateStep("Design tokens", (python, str(root / "scripts" / "check_design_tokens.py"), "--root", str(root))),
        GateStep("Import smoke", (python, "-c", import_code)),
        _pytest_step(python, "Contract tests", contract),
        GateStep(
            "Tracked secret scan",
            (python, str(root / "scripts" / "scan_secrets.py"), "--root", str(root)),
        ),
        GateStep(
            "Doc links",
            (python, str(root / "scripts" / "check_doc_links.py"), "--root", str(root)),
        ),
        GateStep(
            "Agent rules",
            (python, str(root / "scripts" / "check_agent_rules.py"), "--root", str(root)),
        ),
        GateStep(
            "Commit subjects",
            (python, str(root / "scripts" / "check_commit_messages.py"), "--root", str(root)),
        ),
        _pytest_step(python, "Fixture validation", FIXTURE_TESTS),
        _focused_step(python, change),
        GateStep(
            "Bytecode compilation",
            (python, "-m", "compileall", "-q", *CHECK_PATHS),
        ),
        GateStep(
            "Dependency policy",
            (
                python,
                str(root / "scripts" / "verify_dependency_policy.py"),
                "--root",
                str(root),
            ),
        ),
        GateStep(
            "Version contract",
            (python, str(root / "scripts" / "validate_release_version.py")),
        ),
        GateStep("Diff hygiene", ("git", "diff", "--check")),
    )
    if not fix:
        return ordinary
    return (
        GateStep(
            "Ruff safe fixes",
            (python, "-m", "ruff", "check", "--fix", *CHECK_PATHS),
        ),
        *ordinary,
    )


def run_steps(
    steps: tuple[GateStep, ...],
    *,
    root: Path,
    runner=subprocess.run,
) -> int:
    """Run in order, stopping at and preserving the first failure code."""
    environment = os.environ.copy()
    source_path = str(root / "src")
    inherited_path = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = os.pathsep.join(filter(None, (source_path, inherited_path)))
    gate_started = time.perf_counter()
    for step in steps:
        started = time.perf_counter()
        print(f"==> {step.name}", flush=True)
        result = runner(step.command, cwd=root, check=False, env=environment)
        elapsed = time.perf_counter() - started
        if result.returncode != 0:
            print(
                f"JR-Bar fast gate stopped at {step.name} "
                f"after {elapsed:.2f}s (exit {result.returncode}).",
                file=sys.stderr,
                flush=True,
            )
            return int(result.returncode)
        print(f"    passed in {elapsed:.2f}s", flush=True)
    print(
        f"JR-Bar fast gate passed in {time.perf_counter() - gate_started:.2f}s.",
        flush=True,
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fix", action="store_true", help="Apply Ruff safe fixes first.")
    parser.add_argument(
        "--list",
        action="store_true",
        help="Print the exact ordered commands without running them.",
    )
    return parser


def main(arguments: list[str] | None = None) -> int:
    options = _parser().parse_args(arguments)
    change = test_map.pick(ROOT)
    steps = build_steps(python=sys.executable, root=ROOT, fix=options.fix, change=change)
    if options.list:
        for step in steps:
            print(f"{step.name}: {shlex.join(step.command)}")
        return 0
    result = run_steps(steps, root=ROOT)
    if change is None:
        print("No test map yet, so the fixed list ran. `make test-full` records one.")
    else:
        print(f"Picked for what changed since the last full run: {len(change.tests)} files and tests, "
              f"about {change.seconds:.0f} s of work.")
        for note in change.notes:
            print(f"  not covered here: {note}")
    print("The full suite still has to pass before a merge.")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
