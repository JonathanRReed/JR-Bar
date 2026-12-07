from pathlib import Path

import pytest

from scripts import swift_test_gates


def test_unregistered_gate_fails_the_check(tmp_path: Path) -> None:
    source = tmp_path / "OrphanTests.swift"
    source.write_text(
        """
@Suite struct OrphanTests {
    @Test(.enabled(if: ProcessInfo.processInfo.environment["JRBAR_ORPHAN"] == "1"))
    func neverSelected() {}
}
"""
    )

    with pytest.raises(SystemExit, match=r"OrphanTests/neverSelected has no runner for JRBAR_ORPHAN"):
        swift_test_gates.selection(swift_test_gates.gated_tests([source]))


def test_proof_selection_uses_the_suite_and_method_names(tmp_path: Path) -> None:
    source = tmp_path / "UnrelatedFilename.swift"
    source.write_text(
        """
@Suite("A mixed suite") @MainActor struct MixedTests {
    nonisolated static let enabled = ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1"

    @Test(.enabled(if: Self.enabled))
    func screenshot() {}

    @Test func behavior() {}
}
"""
    )

    selected = swift_test_gates.selection(swift_test_gates.gated_tests([source]))
    assert selected == {swift_test_gates.RENDER: {r"MixedTests/screenshot(?=[/(]|$)"}}
