from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts import release_artifact_contract

ROOT = Path(__file__).resolve().parents[1]


def test_authoritative_artifact_path_is_exact_and_not_a_glob(tmp_path: Path) -> None:
    assert (
        release_artifact_contract.artifact_path(
            tmp_path,
            version="0.5.0",
            architecture="x86_64",
        )
        == tmp_path / "JR-Bar-0.5.0.pkg"
    )

    assert release_artifact_contract.developer_artifact_paths(
        tmp_path,
        version="0.5.0",
    ) == (
        tmp_path / "jrbar-0.5.0-py3-none-any.whl",
        tmp_path / "jrbar-0.5.0.tar.gz",
    )
    assert release_artifact_contract.updater_archive_name(
        version="0.5.0",
        architecture="x86_64",
    ) == "JR-Bar-0.5.0.zip"
    assert release_artifact_contract.updater_archive_path(
        tmp_path,
        version="0.5.0",
        architecture="x86_64",
    ) == (tmp_path / "JR-Bar-0.5.0.zip")
    assert release_artifact_contract.appcast_name() == "appcast.xml"
    assert release_artifact_contract.appcast_path(tmp_path) == tmp_path / "appcast.xml"
    assert release_artifact_contract.channel_metadata_name() == "jr-bar-update-channel.json"
    assert release_artifact_contract.channel_metadata_path(tmp_path) == (
        tmp_path / "jr-bar-update-channel.json"
    )


def test_artifact_identity_rejects_path_and_glob_syntax() -> None:
    for version, architecture in (
        ("../0.5.0", "arm64"),
        ("0.5.0", "../arm64"),
        ("0.5.0/escape", "arm64"),
        ("0.5.0", "arm64/*.pkg"),
        ("..", "arm64"),
        ("0.5.0", ".."),
    ):
        with pytest.raises(ValueError):
            release_artifact_contract.artifact_name(
                version=version,
                architecture=architecture,
            )
        with pytest.raises(ValueError):
            release_artifact_contract.updater_archive_name(
                version=version,
                architecture=architecture,
            )


def test_contract_cli_outputs_the_exact_path_and_machine_readable_policy(
    tmp_path: Path,
) -> None:
    command = [
        sys.executable,
        str(ROOT / "scripts" / "release_artifact_contract.py"),
        "--version",
        "0.5.0",
        "--architecture",
        "arm64",
        "--dist-dir",
        str(tmp_path),
    ]

    path_result = subprocess.run(
        [*command, "--format", "path"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )

    developer_result = subprocess.run(
        [*command, "--format", "developer-paths"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert path_result.stdout.strip() == str(tmp_path / "JR-Bar-0.5.0.pkg")
    assert developer_result.stdout.splitlines() == [
        str(tmp_path / "jrbar-0.5.0-py3-none-any.whl"),
        str(tmp_path / "jrbar-0.5.0.tar.gz"),
    ]


def test_release_shell_surfaces_delegate_to_the_contract__and_1_more() -> None:
    # --- scenario: release_shell_surfaces_delegate_to_the_contract
    builder = (ROOT / "packaging" / "build_macos_pkg.sh").read_text(encoding="utf-8")
    gate = (ROOT / "scripts" / "verify_macos_release.sh").read_text(encoding="utf-8")
    publisher = (ROOT / "scripts" / "publish_release.sh").read_text(encoding="utf-8")

    for source in (builder, gate, publisher):
        assert "release_artifact_contract.py" in source
    assert 'dist/JR-Bar-"$version"-*.pkg' not in publisher
    assert "--python-only" not in publisher
    assert "PYTHON_ONLY" not in publisher
    assert "dist/*.whl" not in gate
    assert "dist/*.tar.gz" not in gate
    assert "dist/*.whl" not in publisher
    assert "dist/*.tar.gz" not in publisher
    assert "developer-paths" in gate
    assert "developer-paths" in publisher
    assert "python_release_artifacts.py" in gate
