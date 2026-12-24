from __future__ import annotations

import re
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]


def _project() -> dict:
    with (ROOT / "pyproject.toml").open("rb") as handle:
        return tomllib.load(handle)["project"]


def test_package_versions_match__and_2_more() -> None:
    # --- scenario: package_versions_match
    init_text = (ROOT / "src" / "jrbar" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', init_text, re.MULTILINE)

    assert match is not None
    assert match.group(1) == _project()["version"]

    # --- scenario: fork_metadata_points_at_the_fork_and_preserves_upstream_link
    urls = _project()["urls"]

    assert urls["Repository"].endswith("JonathanRReed/JR-Bar")
    assert urls["Issues"].endswith("JonathanRReed/JR-Bar/issues")
    assert urls["Upstream"].endswith("inteliwear/sidepulse")

    # --- scenario: declared_pyobjc_frameworks_match_reachable_features
    # The daemon has no GUI, so nobody who installs it gets PyObjC. The tests
    # and the logo generator still use these four.
    assert "pyobjc" not in "\n".join(_project()["dependencies"])
    development = "\n".join(_project()["optional-dependencies"]["dev"])
    for framework in ("Cocoa", "EventKit", "Quartz", "WebKit"):
        assert f"pyobjc-framework-{framework}" in development


def test_compatibility_packages_are_included() -> None:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

    assert '"jrbar*"' in text
    # The one-release `sidepulse` import shim and console alias are gone;
    # installs re-point pre-rename hook commands at jrbar.
    assert '"sidepulse*"' not in text
    assert 'sidepulse = "' not in text
    assert "agent_monitor" not in text
    assert "sidepulse_cli" not in text
