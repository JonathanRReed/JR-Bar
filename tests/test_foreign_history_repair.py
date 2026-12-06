import json
from pathlib import Path

import pytest

from jrbar import migration, process_registry
from jrbar.activity_ledger import ActivityEntry, ActivityKind, ActivityLedger
from jrbar.activity_ledger_store import ACTIVITY_LEDGER_NAME, load_activity_ledger, save_activity_ledger
from tests.hook_sequence import START, HookSequence

FOREIGN = "11111111-1111-4111-8111-111111111111"
GENUINE = "22222222-2222-4222-8222-222222222222"
DUPLICATE_AT = START + 5
UNIQUE_AT = START + 10


def entry(provider, session, at, *, source=None):
    return ActivityEntry(
        ActivityKind.COMPLETED, at, "Synthetic run", provider,
        f"{provider}:session:{session}", source_instance_id=source,
    )


@pytest.fixture
def repair_state(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    run = HookSequence(state)
    process = process_registry.ProcessEntry(200, 1, START - 60, "/bin/devin", None)
    for provider, session in (("claude", FOREIGN), ("devin", FOREIGN), ("claude", GENUINE)):
        process_registry.record_agent_process(provider, session, process, state_dir=state, now=START)
        run.event(provider, "UserPromptSubmit", session=session)
    run.monitor.latest_state_path = state / "latest.json"
    run.monitor.write_latest_state()
    entries = (
        entry("claude", FOREIGN, DUPLICATE_AT), entry("devin", FOREIGN, DUPLICATE_AT),
        entry("claude", FOREIGN, UNIQUE_AT), entry("claude", GENUINE, UNIQUE_AT),
        entry("claude", FOREIGN, UNIQUE_AT, source="other-claude-home"),
    )
    save_activity_ledger(state / ACTIVITY_LEDGER_NAME, ActivityLedger(entries, START - 30))
    project = home / ".claude" / "projects" / "synthetic"
    project.mkdir(parents=True)
    (project / f"{GENUINE}.jsonl").write_text(json.dumps({"type": "assistant", "sessionId": GENUINE}))
    monkeypatch.setattr("jrbar.status_bar_launch.remove_retired_launch_agents", lambda: ())
    monkeypatch.setattr(migration, "default_state_dir", lambda: state)
    monkeypatch.setattr(migration, "migrate_from_sidepulse", lambda: migration.MigrationReport(state / "old-marker"))
    return state


def test_repair_preserves_genuine_claude_transcript_and_its_history(repair_state):
    state = repair_state
    migration.run_startup_migration()
    assert GENUINE in (state / "claude.jsonl").read_text()
    assert process_registry.load_record("claude", GENUINE, state_dir=state) is not None
    assert entry("claude", GENUINE, UNIQUE_AT) in load_activity_ledger(state / ACTIVITY_LEDGER_NAME).ledger.entries


def test_claude_session_index_overrides_matching_foreign_records(repair_state):
    state = repair_state
    sessions = Path.home() / ".claude" / "sessions"
    sessions.mkdir()
    (sessions / "800.json").write_text(json.dumps({"pid": 800, "sessionId": FOREIGN, "entrypoint": "claude"}))
    migration.run_startup_migration()
    assert FOREIGN in (state / "claude.jsonl").read_text()
    assert FOREIGN in (state / "latest.json").read_text()
    assert process_registry.load_record("claude", FOREIGN, state_dir=state) is not None
    assert entry("claude", FOREIGN, UNIQUE_AT) in load_activity_ledger(state / ACTIVITY_LEDGER_NAME).ledger.entries


def assert_repaired(state):
    assert FOREIGN not in (state / "claude.jsonl").read_text()
    assert FOREIGN in (state / "devin.jsonl").read_text()
    ledger = load_activity_ledger(state / ACTIVITY_LEDGER_NAME).ledger
    assert set(ledger.entries) == {
        entry("devin", FOREIGN, DUPLICATE_AT), entry("devin", FOREIGN, UNIQUE_AT),
        entry("claude", GENUINE, UNIQUE_AT), entry("claude", FOREIGN, UNIQUE_AT, source="other-claude-home"),
    }
    assert ledger.last_seen_epoch == START - 30


def test_repair_relabels_unique_activity_and_archives_originals_once(repair_state):
    state = repair_state
    originals = {
        name: (state / name).read_text()
        for name in ("claude.jsonl", "latest.json", ACTIVITY_LEDGER_NAME, f"processes/claude/{FOREIGN}.json")
    }
    migration.run_startup_migration()
    assert_repaired(state)
    (archive,) = list((state / "archive").glob("foreign-claude-history-*.json"))
    assert json.loads(archive.read_text())["originals"] == originals
    assert archive.stat().st_mode & 0o777 == 0o600
    before = {path: path.read_bytes() for path in state.rglob("*") if path.is_file()}
    migration.run_startup_migration()
    assert {path: path.read_bytes() for path in before} == before
    assert len(list((state / "archive").glob("foreign-claude-history-*.json"))) == 1


@pytest.mark.parametrize("phase", ["archive", "claude.jsonl", "latest.json", ACTIVITY_LEDGER_NAME, "marker"])
@pytest.mark.parametrize("after", [False, True], ids=["before-write", "after-write"])
def test_history_repair_retries_an_interrupted_write(repair_state, monkeypatch, phase, after):
    state = repair_state
    write = migration.atomic_private_write

    def interrupt(path, data, **kwargs):
        path = Path(path)
        name = "archive" if path.parent.name == "archive" else path.name
        if name == "repaired-foreign-claude-history.json":
            name = "marker"
        if name == phase:
            if after:
                write(path, data, **kwargs)
            raise KeyboardInterrupt
        return write(path, data, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(migration, "atomic_private_write", interrupt)
        with pytest.raises(KeyboardInterrupt):
            migration.run_startup_migration()
    migration.run_startup_migration()
    assert_repaired(state)
    assert (state / "repaired-foreign-claude-history.json").is_file()


def test_history_repair_retries_after_an_unreadable_ledger(repair_state):
    state = repair_state
    ledger = state / ACTIVITY_LEDGER_NAME
    valid = ledger.read_bytes()
    ledger.write_bytes(b'{"version":999}')
    migration.run_startup_migration()
    assert ledger.read_bytes() == b'{"version":999}'
    assert FOREIGN in (state / "claude.jsonl").read_text()
    ledger.write_bytes(valid)
    migration.run_startup_migration()
    assert_repaired(state)


def test_matching_registry_entries_do_not_override_a_claude_transcript(repair_state):
    state = repair_state
    process = process_registry.ProcessEntry(200, 1, START - 60, "/bin/devin", None)
    process_registry.record_agent_process("devin", GENUINE, process, state_dir=state, now=START)
    migration.run_startup_migration()
    assert GENUINE in (state / "claude.jsonl").read_text()
    assert process_registry.load_record("claude", GENUINE, state_dir=state) is not None


@pytest.mark.parametrize("after", [False, True], ids=["before-unlink", "after-unlink"])
def test_history_repair_retries_an_interrupted_process_record_removal(repair_state, monkeypatch, after):
    state = repair_state
    unlink = migration.unlink_private_file_if_unchanged

    def interrupt(path, **kwargs):
        if path.name == f"{FOREIGN}.json":
            if after:
                unlink(path, **kwargs)
            raise KeyboardInterrupt
        return unlink(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(migration, "unlink_private_file_if_unchanged", interrupt)
        with pytest.raises(KeyboardInterrupt):
            migration.run_startup_migration()
    originals = [
        json.loads(path.read_text())["originals"]
        for path in (state / "archive").glob("foreign-claude-history-*.json")
    ]
    assert any(f"processes/claude/{FOREIGN}.json" in document for document in originals)
    migration.run_startup_migration()
    assert_repaired(state)
    assert not process_registry.load_record("claude", FOREIGN, state_dir=state)


def test_native_hook_history_confirms_a_shared_host_without_a_pid_record(repair_state):
    state = repair_state
    # Devin shares one host across sessions, so normal ingress writes the
    # native hook ledger but has no native per-session process record.
    process_registry.record_path("devin", FOREIGN, state).unlink()
    migration.run_startup_migration()
    assert_repaired(state)


def test_history_repair_does_not_cross_match_the_legacy_and_canonical_keys():
    # An extra alias cannot make another provider's row a Claude duplicate.
    other_current = {
        "key": {"provider_id": "devin", "work_id": FOREIGN, "provider": "claude", "session_id": FOREIGN},
    }
    other_legacy = {
        "provider": "devin", "session_id": FOREIGN, "provider_id": "claude", "work_id": FOREIGN,
    }
    foreign_current = {"key": {"provider_id": "claude", "work_id": FOREIGN}}
    foreign_legacy = {"provider": "claude", "session_id": FOREIGN}
    document = {"version": 3, "works": [other_current, foreign_current], "statuses": [other_legacy, foreign_legacy]}
    actual = json.loads(migration._repair_claude_latest_text(json.dumps(document), {FOREIGN}))
    assert actual["works"] == [other_current]
    assert actual["statuses"] == [other_legacy]
