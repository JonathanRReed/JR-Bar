import json

import pytest

from jrbar.collector import LiveAgentMonitor, RestoreHealth
from jrbar.provider_usage_store import load_provider_usage_state
from tests.hook_sequence import HookSequence

HUGE = 10**400


def write_document(path, document):
    path.write_text(json.dumps(document))
    path.chmod(0o600)


@pytest.mark.parametrize("field", ["observed_at", "credits_remaining"])
def test_one_unrepresentable_usage_sample_does_not_lose_the_good_sample(tmp_path, field):
    path = tmp_path / "provider-usage.json"
    good = {"provider_id": "codex", "state": "ready", "observed_at": 100.0}
    bad = {"provider_id": "claude", "state": "ready", "observed_at": 100.0, field: HUGE}
    write_document(path, {"schema_version": 3, "snapshots": [good, bad]})
    assert [sample.provider_id for sample in load_provider_usage_state(path).snapshots] == ["codex"]


def test_latest_state_refuses_an_unrepresentable_event_timestamp(tmp_path):
    run = HookSequence(tmp_path)
    run.event("codex", "UserPromptSubmit")
    path = tmp_path / "latest.json"
    run.monitor.latest_state_path = path
    run.monitor.write_latest_state()
    document = json.loads(path.read_text())
    document["works"][0]["watermark"]["occurred_at_epoch"] = HUGE
    write_document(path, document)
    recovered = LiveAgentMonitor(latest_state_path=path, clock_sampler=run.clock)
    assert recovered.restore_health is RestoreHealth.CORRUPT
