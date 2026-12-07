"""Growing rewrite and path alias regressions from the daemon CPU review."""

import json

import pytest
from test_transcript_scan_consistency import Replay, append, header, identity, line, record, sources_for, touch

from jrbar.collector import SourceSpec
from jrbar.models import AgentMode


def test_growing_rewrite_delivers_an_ask_before_it_leaves_the_tail(tmp_path):
    sources, (path, _) = sources_for(tmp_path, "claude")
    padding = line({"ignore": "x" * 200_000})
    original = record("claude", 1, width=384) + padding
    path.write_bytes(original)
    touch(path, 2)
    replay = Replay(tmp_path, sources, cap=8 * 1024**2)
    replay.scan()
    assert replay.mode(1) is AgentMode.WORKING

    ask = record("claude", 80, ending=True, width=384, text="Which option should I use?")
    path.write_bytes(ask + padding + line({"ignore": "growing"}))
    touch(path, 100)
    replay.scan()
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT

    append(path, line({"ignore": "new output"}) * 510, 101)
    replay.scan()
    assert replay.mode(1) is AgentMode.WAITING_FOR_INPUT


def test_pi_header_change_is_detected_outside_the_tail(tmp_path):
    sources, (path, _) = sources_for(tmp_path, "pi")
    old_header = header("pi", 1)
    start = json.loads(old_header)
    start["cwd"] = "/migrated!"
    new_header = line(start)
    assert len(old_header) == len(new_header)
    padding = line({"ignore": "x" * 200}) * 800
    path.write_bytes(old_header + padding + record("pi", 10))
    touch(path, 10)
    replay = Replay(tmp_path, sources, cap=8 * 1024**2)
    replay.scan()
    key = ("pi-transcripts", str(path))
    path.write_bytes(new_header + padding + record("pi", 10) + record("pi", 20, ending=True))
    touch(path, 20)
    batch = replay.scan()
    stop, = (item for item in batch.records if item.event_name == "Stop")
    assert stop.cwd == "/migrated!"
    assert not replay.scanner._transcript_records_cache[key].tail.reused_prefix


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("linked", ["symlink", "hardlink", "second-root"])
def test_transcript_alias_uses_the_original_session(tmp_path, provider, linked):
    sources, (path, _) = sources_for(tmp_path, provider)
    root = sources[0].path
    if linked == "second-root":
        root = tmp_path / "other"
        root.mkdir()
        sources = (*sources, SourceSpec(sources[0].provider, root))
    replay = Replay(tmp_path, sources, cap=8 * 1024**2)
    replay.scan()
    alias = root / f"{identity(50)}.jsonl"
    if linked != "hardlink":
        alias.symlink_to(path)
    else:
        alias.hardlink_to(path)
    append(path, record(provider, 80, ending=True), 80)
    touch(root, 80)
    batch = replay.scan()
    assert [(item.session_id, item.event_name) for item in batch.records] == [(identity(1), "Stop")]
    assert replay.mode(1) is AgentMode.COMPLETED
