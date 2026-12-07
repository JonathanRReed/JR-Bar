from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from jrbar.provider_fixture_ownership import (
    load_provider_fixture_ownership_manifest,
    validate_provider_fixture_ownership,
)
from jrbar.providers import PROVIDER_REGISTRY

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "providers"


def test_manifest_has_one_synthetic_owned_fixture_for_every_registered_provider__and_2_more() -> None:
    # --- scenario: manifest_has_one_synthetic_owned_fixture_for_every_registered_provider
    manifest = load_provider_fixture_ownership_manifest()

    assert manifest.cross_provider_identifiers == ()
    assert {entry.provider for entry in manifest.entries} == set(PROVIDER_REGISTRY)
    assert len(manifest.entries) == len(PROVIDER_REGISTRY)
    assert all(entry.synthetic for entry in manifest.entries)

    # --- scenario: fixture_ownership_validator_checks_fixture_hash_and_exact_owner
    manifest = validate_provider_fixture_ownership(FIXTURE_ROOT)

    assert all(entry.sha256.startswith("sha256:") for entry in manifest.entries)



def test_fixture_ownership_validator_rejects_owner_mismatch__and_1_more(tmp_path: Path) -> None:
    # --- scenario: fixture_ownership_validator_rejects_owner_mismatch
    copied = tmp_path / "providers"
    _copy_fixture_tree(copied)
    target = copied / "codex" / "codex-session-start.json"
    document = json.loads(target.read_text())
    document["provider"] = "claude"
    target.write_text(json.dumps(document, indent=2) + "\n")

    with pytest.raises(ValueError, match="provider ownership"):
        validate_provider_fixture_ownership(copied)

    # --- scenario: fixture_ownership_validator_rejects_sensitive_or_content_like_payload
    for bad_value in [
        "/Users/example/private.jsonl",
        "person@example.invalid",
        "Bearer synthetic-secret",
        "user prompt text",
        "transcript content",
    ]:
        copied = tmp_path / "providers"
        _copy_fixture_tree(copied)
        target = copied / "codex" / "codex-session-start.json"
        document = json.loads(target.read_text())
        document["payload"]["synthetic_value"] = bad_value
        target.write_text(json.dumps(document, indent=2) + "\n")

        with pytest.raises(ValueError, match="fixture content"):
            validate_provider_fixture_ownership(copied)



def test_fixture_ownership_allowlist_is_explicit_and_can_name_cross_provider_ids(
    tmp_path: Path,
) -> None:
    copied = tmp_path / "providers"
    _copy_fixture_tree(copied)
    target = copied / "codex" / "codex-session-start.json"
    document = json.loads(target.read_text())
    document["payload"]["related_provider"] = "claude"
    target.write_text(json.dumps(document, indent=2) + "\n")

    with pytest.raises(ValueError, match="cross-provider"):
        validate_provider_fixture_ownership(copied)

    manifest_path = Path(__file__).parents[1] / "src" / "jrbar" / "resources" / "provider_fixture_ownership.json"
    manifest_document = json.loads(manifest_path.read_text())
    manifest_document["crossProviderIdentifiers"] = ["claude"]
    next(row for row in manifest_document["fixtures"] if row["provider"] == "codex")[
        "sha256"
    ] = "sha256:" + hashlib.sha256(target.read_bytes()).hexdigest()
    # The production manifest is immutable in this test. The module-level
    # document parser exercises the explicit allowlist without editing it.
    from jrbar.provider_fixture_ownership import validate_provider_fixture_document

    validated = validate_provider_fixture_document(manifest_document, copied)
    assert "claude" in validated.cross_provider_identifiers


def _copy_fixture_tree(destination: Path) -> None:
    for source in FIXTURE_ROOT.rglob("*"):
        relative = source.relative_to(FIXTURE_ROOT)
        target = destination / relative
        if source.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
