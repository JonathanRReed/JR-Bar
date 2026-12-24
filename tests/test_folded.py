import pytest

from tests.folded import check_every


def test_a_folded_test_runs_every_combination_and_names_the_broken_ones():
    seen = []

    def check(mix, leds):
        seen.append((mix, leds))
        assert mix != "relay", f"{mix} went dark"

    with pytest.raises(AssertionError) as failure:
        check_every([("relay", 2), ("cycle", 8), ("relay", 8)], check)
    assert seen == [("relay", 2), ("cycle", 8), ("relay", 8)]
    message = str(failure.value)
    assert "2 of 3 combinations failed" in message
    assert "relay/2: relay went dark" in message and "relay/8" in message and "cycle" not in message
    with pytest.raises(AssertionError, match="nothing to check"):
        check_every([], check)
