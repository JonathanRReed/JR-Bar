"""The Swift number-conversion lint: a raw cast on decoded or settings data fails."""

from __future__ import annotations

import sys
from pathlib import Path

from scripts.check_swift_number_conversions import main, violations


def test_raw_casts_on_decoded_and_settings_data_are_reported() -> None:
    source = """
        count = Int(try c.decode(Double.self, forKey: .count))
        let raw = try c.decodeIfPresent(Double.self, forKey: .minutes) ?? 0
        minutes = Int(raw)
        pid = Int32(sessionPID)
        let after = Int(settings.double("idle_dim_after_minutes") ?? 10)
    """
    assert [cast for _, cast in violations(source)] == ["Int", "Int", "Int32", "Int"]


def test_checked_conversions_and_labelled_initialisers_pass() -> None:
    source = """
        count = Int(clampingFinite: try c.decode(Double.self, forKey: .count)) ?? 0
        pid = Int32(processID: sessionPID)
        let after = settings.double("idle_dim_after_minutes").flatMap { Int(clampingFinite: $0) } ?? 10
        let width = Int(view.bounds.width)  // geometry, not outside data
    """
    assert violations(source) == []


def test_main_fails_on_a_seeded_tree(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", ["check_swift_number_conversions.py", "--root", str(tmp_path)])
    sources = tmp_path / "app" / "Sources" / "Seed"
    sources.mkdir(parents=True)
    (sources / "Seed.swift").write_text("let n = Int(decoded.value)\n", encoding="utf-8")
    assert main() == 1
    assert "Seed.swift:1" in capsys.readouterr().out
    (sources / "Seed.swift").write_text("let n = Int(clampingFinite: decoded.value) ?? 0\n", encoding="utf-8")
    assert main() == 0
