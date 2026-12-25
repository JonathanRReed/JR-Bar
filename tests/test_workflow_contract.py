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



def test_every_push_to_main_runs_the_full_suite() -> None:
    """A release needs green tests on its exact commit, so pushes to main,
    release branches and version tags may not be filtered or path-skipped."""
    text = (WORKFLOWS / "tests.yml").read_text(encoding="utf-8")
    triggers = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]

    # The whole block: the same filter under `pull_request` means something else.
    assert re.sub(r"(?m)^\s*#.*\n", "", triggers).rstrip() == (
        "  workflow_dispatch:\n"
        "  pull_request:\n"
        "  push:\n"
        '    branches: [main, "release/**"]\n'
        '    tags: ["v*"]'
    )


def _swift_job() -> str:
    """The last job of tests.yml without comments: a line that is commented
    out must not count as there."""
    text = (WORKFLOWS / "tests.yml").read_text(encoding="utf-8").split("\n  swift:\n", 1)[1]
    return re.sub(r"(?m)^\s*#.*\n", "", text)


def test_only_pull_requests_continue_from_a_saved_swift_build() -> None:
    """Main, release branches and tags build from nothing, so a stale build
    cannot hide a fault for long. Only main saves one, after its tests passed.
    `actions/cache` itself would load and save in every run."""
    job = _swift_job()
    steps = job.split("\n      - ")
    pull_request = "if: github.event_name == 'pull_request'\n"
    main = "if: github.event_name == 'push' && github.ref == 'refs/heads/main'\n"
    script = "run: python3 scripts/swift_build_cache.py"

    assert "actions/cache@" not in (WORKFLOWS / "tests.yml").read_text(encoding="utf-8")
    for use, condition in (
        ("actions/cache/restore@", pull_request), (f"{script} restore", pull_request),
        (f"{script} record", main), ("actions/cache/save@", main),
    ):
        (step,) = (step for step in steps if use in step)
        assert condition in step
    order = [job.index(part) for part in (
        "swift_build_cache.py key", "actions/cache/restore@", f"{script} restore\n", f"{script} record\n",
        "run: swift build", "swift test --skip-build", "releaseCardRenderProofs", "actions/cache/save@",
    )]
    assert order == sorted(order)
    assert (
        "          key=$(python3 scripts/swift_build_cache.py key)\n"
        '          echo "key=swift-build-$key-" >> "$GITHUB_OUTPUT"\n'
    ) in job
    assert job.count("key: ${{ steps.build.outputs.key }}${{ github.sha }}\n") == 2
    assert "restore-keys: ${{ steps.build.outputs.key }}\n" in job
    assert "continue-on-error" not in job


def test_the_swift_job_builds_and_runs_every_test_serially() -> None:
    """The flags are part of the key, so they may only stand in the variable
    that scripts/swift_build_cache.py reads."""
    job = _swift_job()
    planning = "ScreenBarPlanQueueTests|ScreenBarAsynchronousPlanningTests"

    assert "      SWIFT_BUILD_FLAGS: --build-tests --disable-index-store\n" in job
    assert job.count("SWIFT_BUILD_FLAGS") == 2
    assert re.findall(r"swift (?:build|test) .*", job.split("- name: swift build\n", 1)[1]) == [
        "swift build $SWIFT_BUILD_FLAGS",
        f"swift test --skip-build --filter '{planning}'",
        f"swift test --skip-build --no-parallel --skip '{planning}'",
        "swift test --skip-build --no-parallel --filter 'releaseCardRenderProofs'",
    ]
    assert 'JRBAR_RENDER_PROOF: "1"' in job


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
