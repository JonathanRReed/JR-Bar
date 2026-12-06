import json

import pytest

from jrbar.collector import LiveAgentMonitor, RestoreHealth
from jrbar.provider_usage_store import load_provider_usage_state


@pytest.mark.parametrize("version", [[1], {"major": 1}, "1", True, 1.0, None])
def test_provider_usage_refuses_a_noninteger_schema_version(tmp_path, version):
    target = tmp_path / "provider-usage.json"
    target.write_text(json.dumps({"schema_version": version, "refreshed_at": 100, "snapshots": []}))
    target.chmod(0o600)
    restored = load_provider_usage_state(target)
    assert restored.snapshots == ()
    assert restored.refreshed_at is None


@pytest.mark.parametrize("version", [[3], {"major": 3}, "3", True, 3.0, None])
def test_latest_state_refuses_a_noninteger_schema_version(tmp_path, version):
    target = tmp_path / "latest.json"
    target.write_text(json.dumps({"version": version}))
    target.chmod(0o600)
    assert LiveAgentMonitor(latest_state_path=target).restore_health is RestoreHealth.CORRUPT
