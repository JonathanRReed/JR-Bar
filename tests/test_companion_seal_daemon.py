"""The consent files' seals inside the headless daemon: the ledger rides in the
sealed settings, adopt_seal seals the files, and Keep the change takes one.

Harness from ``test_settings_seal_daemon``; the key is a fixed synthetic one.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_settings_seal_daemon import _SealedDaemon

from jrbar import settings as settings_module
from jrbar.companion_seal import PROVIDER_USAGE, CompanionSeals, install_companion_seals
from jrbar.provider_usage_settings import load_provider_usage_settings, save_provider_usage_settings

pytest_plugins = ("test_core_runtime",)

NOW = 1_700_000_000.0


@pytest.fixture(autouse=True)
def _no_installed_seals():
    yield
    install_companion_seals(None)
    settings_module.install_document_seal(None)


def _wire(daemon: _SealedDaemon, tmp_path: Path) -> tuple[CompanionSeals, Path]:
    path = tmp_path / "provider-usage.json"
    seals = CompanionSeals(
        daemon.seal,
        {PROVIDER_USAGE: path},
        lambda: daemon.controller.settings.companion_seals,
        log=daemon.lines.append,
        clock=lambda: NOW,
    )
    install_companion_seals(seals)
    daemon.controller._core_companions = seals
    return seals, path


def _consent(path: Path, provider: str) -> None:
    loaded = load_provider_usage_settings(path)
    save_provider_usage_settings(
        loaded.settings.with_usage_consent(provider, True, source="settings", at=NOW), path, loaded=loaded
    )


def _hand_grant(path: Path, provider: str) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))
    for row in document["providers"]:
        if row["provider_id"] == provider:
            row.update(usage_consent_version=1, usage_consent_source="settings", usage_consented_at=NOW)
    path.write_text(json.dumps(document), encoding="utf-8")


def _consented(path: Path, provider: str) -> bool:
    return load_provider_usage_settings(path).settings.preference(provider).usage_consented


def test_adopting_seals_the_consent_files_into_the_sealed_settings(headless, monkeypatch, tmp_path) -> None:
    daemon = _SealedDaemon(headless, monkeypatch)
    _seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")

    daemon.adopt()
    ledger = daemon.controller.settings.companion_seals

    assert set(ledger) == {PROVIDER_USAGE}
    assert daemon.file()["companion_seals"] == ledger

    # After a restart the sealed ledger is what judges the file.
    daemon.restart()
    _wire(daemon, tmp_path)
    _hand_grant(path, "codex")
    assert _consented(path, "claude") and not _consented(path, "codex")
    assert daemon.seal.notice() is not None


def test_the_once_a_second_look_puts_a_hand_grant_back_and_says_so(headless, monkeypatch, tmp_path) -> None:
    daemon = _SealedDaemon(headless, monkeypatch)
    seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")
    daemon.adopt()
    seals.inspect_all()

    _hand_grant(path, "codex")
    seals.inspect_all()
    daemon.controller._core_publish_settings()

    shown = daemon.shown()
    assert shown["changed"]["keys"] == ["provider_usage_consent"] and shown["changed"]["can_keep"] is True
    assert not _consented(path, "codex")


def test_keeping_the_change_takes_it_and_clears_the_banner(headless, monkeypatch, tmp_path) -> None:
    daemon = _SealedDaemon(headless, monkeypatch)
    seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")
    daemon.adopt()
    _hand_grant(path, "codex")
    seals.inspect_all()
    assert not _consented(path, "codex")

    reply = daemon.controller._core_dispatch("keep_protected_change", {})

    assert reply["kept"] == ["provider_usage_consent"]
    assert _consented(path, "codex") and _consented(path, "claude")
    assert daemon.seal.notice() is None
    assert daemon.controller.settings.companion_seals == seals.ledger()
    daemon.restart()
    _wire(daemon, tmp_path)
    assert _consented(path, "codex")


def test_resetting_protection_seals_the_files_as_they_are(headless, monkeypatch, tmp_path) -> None:
    daemon = _SealedDaemon(headless, monkeypatch)
    seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")
    daemon.adopt()
    _hand_grant(path, "codex")
    seals.inspect_all()
    assert daemon.seal.notice() is not None

    daemon.adopt()

    assert daemon.seal.notice() is None
    assert _consented(path, "claude") and not _consented(path, "codex")


def test_a_settings_save_lost_to_an_outside_edit_keeps_the_daemons_own_consent(headless, monkeypatch, tmp_path) -> None:
    """The bug on a Mac whose switches all went back to off: the ledger was
    marked settled when memory took it in, a save of settings.json lost to
    an outside edit, the older ledger came back from disk, and the next read
    of provider-usage.json put every consent back to nothing."""
    from jrbar.core_runtime import _sync_companion_ledger

    daemon = _SealedDaemon(headless, monkeypatch)
    seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")
    daemon.adopt()
    _consent(path, "codex")
    saves: list[None] = []
    monkeypatch.setattr(daemon.controller, "_core_save_settings_soon", lambda: saves.append(None))
    _sync_companion_ledger(daemon.controller)
    assert saves
    # Something else saved settings.json first (the jrbar command, an editor).
    document = daemon.file()
    daemon.path.write_text(json.dumps(document) + "\n", encoding="utf-8")
    daemon.controller._core_settings_conflict = "settings.json changed on disk"
    daemon.controller._core_adopt_settings_from_disk()

    assert _consented(path, "claude") and _consented(path, "codex")
    assert daemon.seal.notice() is None
    _sync_companion_ledger(daemon.controller)
    assert daemon.controller.settings.companion_seals == seals.ledger()


def test_the_seals_stay_pending_until_the_settings_file_holds_them(headless, monkeypatch, tmp_path) -> None:
    from jrbar.core_runtime import _sync_companion_ledger

    daemon = _SealedDaemon(headless, monkeypatch)
    seals, path = _wire(daemon, tmp_path)
    daemon.adopt()
    monkeypatch.setattr(daemon.controller, "_core_save_settings_soon", lambda: None)
    _consent(path, "codex")
    _sync_companion_ledger(daemon.controller)

    assert PROVIDER_USAGE in seals._pending

    monkeypatch.undo()
    daemon.flush()

    assert seals._pending == {}
    assert daemon.file()["companion_seals"] == seals.ledger()


def test_a_restart_before_the_ledger_is_saved_keeps_earlier_consents_and_offers_the_new_one(
    headless, monkeypatch, tmp_path
) -> None:
    daemon = _SealedDaemon(headless, monkeypatch)
    _seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")
    daemon.adopt()
    _consent(path, "codex")  # killed before the settings took the new seal in

    daemon.restart()
    _wire(daemon, tmp_path)

    assert _consented(path, "claude") and not _consented(path, "codex")
    daemon.controller._core_publish_settings()
    assert daemon.shown()["changed"] == {
        "keys": ["provider_usage_consent"],
        "at": daemon.shown()["changed"]["at"],
        "can_keep": True,
    }
    daemon.controller._core_dispatch("keep_protected_change", {})
    assert _consented(path, "claude") and _consented(path, "codex")


def test_quitting_puts_a_fresh_seal_into_the_settings(headless, monkeypatch, tmp_path) -> None:
    daemon = _SealedDaemon(headless, monkeypatch)
    seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")
    daemon.adopt()
    _consent(path, "codex")

    daemon.controller._core_quit_flush()

    assert daemon.file()["companion_seals"] == seals.ledger()
    daemon.restart()
    _wire(daemon, tmp_path)
    assert _consented(path, "claude") and _consented(path, "codex")
    assert daemon.seal.notice() is None


def test_keep_beside_the_usage_switch_refuses_while_another_change_is_held(headless, monkeypatch, tmp_path) -> None:
    from jrbar.core_runtime import CommandError

    daemon = _SealedDaemon(headless, monkeypatch)
    seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")
    daemon.adopt()
    _hand_grant(path, "codex")
    seals.inspect_all()
    daemon.edit_outside(escalation_webhook_url="https://example.test/theirs")
    daemon.controller._core_seal_watch()

    with pytest.raises(CommandError) as refused:
        daemon.controller._core_dispatch("keep_protected_change", {"keys": ["provider_usage_consent"]})

    assert refused.value.code == "changed"
    assert not _consented(path, "codex")
    assert daemon.controller.settings.escalation_webhook_url == ""
    assert daemon.seal.notice() is not None


def test_keep_beside_the_usage_switch_keeps_it_when_it_is_all_that_is_held(headless, monkeypatch, tmp_path) -> None:
    daemon = _SealedDaemon(headless, monkeypatch)
    seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")
    daemon.adopt()
    _hand_grant(path, "codex")
    seals.inspect_all()

    reply = daemon.controller._core_dispatch("keep_protected_change", {"keys": ["provider_usage_consent"]})

    assert reply["kept"] == ["provider_usage_consent"]
    assert _consented(path, "codex") and _consented(path, "claude")


def test_quitting_after_an_outside_edit_still_saves_a_fresh_seal(headless, monkeypatch, tmp_path) -> None:
    daemon = _SealedDaemon(headless, monkeypatch)
    seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")
    daemon.adopt()
    _consent(path, "codex")
    # Something else saves settings.json, with the older ledger, before the quit.
    document = daemon.file()
    document["usage_graph_days"] = 30
    daemon.path.write_text(json.dumps(document) + "\n", encoding="utf-8")

    daemon.controller._core_quit_flush()

    assert daemon.file()["companion_seals"] == seals.ledger()
    assert daemon.file()["usage_graph_days"] == 30
    daemon.restart()
    _wire(daemon, tmp_path)
    assert _consented(path, "claude") and _consented(path, "codex")
    assert daemon.seal.notice() is None


def test_sealing_again_after_an_outside_edit_keeps_a_fresh_seal(headless, monkeypatch, tmp_path) -> None:
    daemon = _SealedDaemon(headless, monkeypatch)
    seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")
    daemon.adopt()
    _consent(path, "codex")
    # Something else saves settings.json, with the older ledger, before the
    # person resets protection.
    document = daemon.file()
    document["usage_graph_days"] = 30
    daemon.path.write_text(json.dumps(document) + "\n", encoding="utf-8")

    daemon.adopt()

    assert daemon.file()["companion_seals"] == seals.ledger()
    daemon.restart()
    _wire(daemon, tmp_path)
    assert _consented(path, "claude") and _consented(path, "codex")
    assert daemon.seal.notice() is None


def test_resetting_protection_does_not_take_a_grant_written_since_the_last_look(
    headless, monkeypatch, tmp_path
) -> None:
    daemon = _SealedDaemon(headless, monkeypatch)
    seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")
    daemon.adopt()
    seals.inspect_all()
    _hand_grant(path, "codex")

    daemon.adopt()

    assert _consented(path, "claude")
    assert not _consented(path, "codex")


def test_resetting_protection_holds_back_a_grant_it_cannot_put_back(headless, monkeypatch, tmp_path) -> None:
    daemon = _SealedDaemon(headless, monkeypatch)
    seals, path = _wire(daemon, tmp_path)
    _consent(path, "claude")
    daemon.adopt()
    seals.inspect_all()
    _hand_grant(path, "codex")
    monkeypatch.setattr(seals, "_write_repaired", lambda name, document: None)

    daemon.adopt()

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert any(
        row["provider_id"] == "codex" and row.get("usage_consent_version", 0) >= 1 for row in raw["providers"]
    ), "the file could not be put back"
    daemon.restart()
    _wire(daemon, tmp_path)
    assert not _consented(path, "codex"), "and the grant was not sealed"
