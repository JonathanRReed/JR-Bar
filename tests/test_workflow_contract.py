"""What GitHub Actions is allowed to do for JR-Bar.

The whole point of these tests is the boundary: hosted runners check the
source, and the owner's Mac makes the release. Nothing in `.github/workflows`
may sign, notarize, publish an update feed, or run repository code on a
machine that holds the Developer ID key.

`.github/workflows/self-hosted-macos.yml` was retired on 2026-09-10. It
targeted a `sidepulse-production` self-hosted runner that never existed, and
the only Mac that could have hosted one is the owner's, whose login keychain
holds the Developer ID Application identity, the notary profile and the
Sparkle private key. `scripts/verify_macos_release.sh` is an at-the-keyboard
gate (TCC prompts, an installed app, optionally a physical device), so there
was nothing left for the job to do that `tests.yml` does not already do.
"""

from __future__ import annotations

import re
from pathlib import Path

from scripts.swift_test_parts import PARTS

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
_ACTION_USE = re.compile(r"uses:\s+[^@\s]+@([^\s#]+)")
_COMMIT_SHA = re.compile(r"[0-9a-f]{40}\Z")
# Names the release gate and the packaging script read out of the keychain.
_RELEASE_SECRET_NAMES = (
    "APP_SIGN_IDENTITY",
    "INSTALLER_SIGN_IDENTITY",
    "NOTARY_PROFILE",
    "SPARKLE_KEY_ACCOUNT",
    "SPARKLE_PRIVATE_KEY",
    "NOTARY_PASSWORD",
)


def _workflows() -> tuple[Path, ...]:
    return tuple(sorted(WORKFLOWS.glob("*.yml")))


def test_tests_run_for_pull_requests_and_pushes_on_hosted_macos__and_2_more() -> None:
    # --- scenario: tests_run_for_pull_requests_and_pushes_on_hosted_macos
    text = (WORKFLOWS / "tests.yml").read_text(encoding="utf-8")

    assert "workflow_dispatch:" in text
    assert "\n  push:" in text
    assert "\n  pull_request:" in text
    assert "security:" in text
    security = text.split("  security:", 1)[1].split("\n  macos:", 1)[0]
    assert "runs-on: macos-latest" in security
    assert "self-hosted" not in security

    # --- scenario: hosted_tests_cover_the_three_gates_a_contributor_runs_locally
    text = (WORKFLOWS / "tests.yml").read_text(encoding="utf-8")

    assert "make fast" in text
    assert "-m pytest tests -q" in text
    # 0.8 ships a Swift app over the Python daemon; the Swift package is a
    # first-class gate, not an optional extra.
    assert "swift:" in text
    assert "swift build" in text
    assert "swift test" in text

    # --- scenario: publish_workflow_remains_manual_only
    text = (WORKFLOWS / "publish.yml").read_text(encoding="utf-8")

    assert "workflow_dispatch:" in text
    assert "\n  push:" not in text
    assert "\n  pull_request:" not in text



def _job(text: str, name: str) -> str:
    """One job of tests.yml, from its id to the next line at that depth."""
    body = text.split(f"\n  {name}:\n", 1)[1]
    return re.split(r"\n  (?=\S)", body, maxsplit=1)[0]


def test_every_push_to_main_runs_the_full_suite() -> None:
    """A release needs green tests on its exact commit, so pushes to main,
    release branches and version tags may not be filtered or path-skipped."""
    text = (WORKFLOWS / "tests.yml").read_text(encoding="utf-8")
    triggers = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]

    assert 'branches: [main, "release/**"]' in triggers
    assert 'tags: ["v*"]' in triggers
    assert "paths" not in triggers


def test_the_swift_parts_stay_serial_and_are_added_up() -> None:
    """The Swift tests run in parts on several machines. Within one machine
    they stay serial (the tests share the main actor), and the last job
    compares what the parts ran with the list of every test. That check knows
    the filters from scripts/swift_test_parts.py, so both have to agree."""
    text = (WORKFLOWS / "tests.yml").read_text(encoding="utf-8")
    parts = _job(text, "swift-tests")

    selected = dict(re.findall(r"- \{ part: ([^,}]+), select: '([^']+)' \}", parts))
    assert {part: [(select, "")] for part, select in selected.items()} == {
        part: runs for part, runs in PARTS.items() if part != "rest"
    }
    assert "- { part: rest }" in parts
    assert parts.count("- { part: ") == len(PARTS)
    (planning, _), (_, skipped) = PARTS["rest"]
    first = parts.index(f"swift test --skip-build --filter '{planning}'")
    assert first < parts.index(f"choose=(--skip '{skipped}')") < parts.index("--no-parallel \"${choose[@]}\"")
    assert "releaseCardRenderProofs" in parts
    # Without pipefail, tee would turn a failed test run green.
    piped = [step for step in parts.split("\n      - ") if "| tee " in step]
    assert len(piped) == 2 and all("set -o pipefail" in step for step in piped)

    total = _job(text, "swift")
    assert "needs: [swift-build, swift-tests]" in total
    assert "if: ${{ !cancelled() }}" in total
    assert "scripts/swift_test_parts.py check counts/swift-build/swift-tests.txt counts/swift-count-*/count.txt" in total


def test_fork_workflow_does_not_publish_upstream_pypi_name__and_2_more() -> None:
    # --- scenario: fork_workflow_does_not_publish_upstream_pypi_name
    text = (WORKFLOWS / "publish.yml").read_text(encoding="utf-8")

    assert "gh-action-pypi-publish" not in text
    assert "upload-artifact" in text
    assert "scripts/validate_release_version.py" in text

    # --- scenario: every_third_party_action_is_pinned_to_an_immutable_commit
    for workflow in _workflows():
        text = workflow.read_text(encoding="utf-8")
        refs = _ACTION_USE.findall(text)
        assert refs, f"{workflow.name} declares no action steps"
        assert all(_COMMIT_SHA.fullmatch(ref) for ref in refs), (
            f"{workflow.name} contains a floating action reference: {refs}"
        )


def test_no_workflow_runs_repository_code_on_a_self_hosted_runner__and_2_more() -> None:
    # --- scenario: no_workflow_runs_repository_code_on_a_self_hosted_runner
    for workflow in _workflows():
        text = workflow.read_text(encoding="utf-8")
        assert "self-hosted" not in text, f"{workflow.name} targets a self-hosted runner"
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("runs-on:"):
                assert "macos-" in stripped or "ubuntu-" in stripped, (
                    f"{workflow.name} runs on an unreviewed runner: {stripped}"
                )

    # --- scenario: no_workflow_can_reach_the_signing_notary_or_sparkle_material
    for workflow in _workflows():
        text = workflow.read_text(encoding="utf-8")
        for name in _RELEASE_SECRET_NAMES:
            assert name not in text, f"{workflow.name} names release material {name}"
        assert "codesign" not in text
        assert "notarytool" not in text
        assert "verify_macos_release.sh" not in text
        assert "publish_release.sh" not in text
        assert "build_macos_pkg.sh" not in text

    # --- scenario: no_workflow_writes_to_the_repository_or_a_release
    for workflow in _workflows():
        text = workflow.read_text(encoding="utf-8")
        assert "permissions:" in text, f"{workflow.name} declares no permissions block"
        assert "contents: write" not in text
        assert "id-token:" not in text
        assert "packages: write" not in text
        assert "gh release" not in text



_UNTRUSTED_EXPRESSION = re.compile(r"\$\{\{[^}]*(?:inputs\.|github\.event|github\.head_ref|github\.ref_name)[^}]*\}\}")


def test_no_workflow_splices_an_input_or_event_field_into_a_shell_script() -> None:
    """`run:` text is shell after the expression is expanded, so a tag or a
    branch name written into it is a command. Hand the value over through
    `env:` and read it as a shell variable."""
    for workflow in _workflows():
        run_indent: int | None = None
        for number, line in enumerate(workflow.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.lstrip()
            indent = len(line) - len(stripped)
            if run_indent is not None and stripped and indent <= run_indent:
                run_indent = None
            if run_indent is None and re.match(r"(- )?run:", stripped):
                run_indent = indent + (2 if stripped.startswith("- ") else 0)
            if run_indent is not None:
                assert not _UNTRUSTED_EXPRESSION.search(line), (
                    f"{workflow.name}:{number} puts an untrusted expression in a run script"
                )
