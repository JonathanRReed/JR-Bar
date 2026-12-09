"""Keep Awake treats invalid or future battery timestamps as unknown."""
from types import SimpleNamespace

import pytest

from jrbar.keep_awake import fresh_battery_snapshot


@pytest.mark.parametrize("observed,now", [(1005.0, 1000.0), (float("nan"), 1000.0),
                                         (float("inf"), 1000.0), (1000.0, float("nan"))])
def test_invalid_or_future_observation_is_not_a_current_battery_reading(observed, now):
    snapshot = object()
    observation = SimpleNamespace(snapshot=snapshot, observed_at=observed)
    assert fresh_battery_snapshot(observation, now=now) is None
