import math

import pytest

from jrbar.wording import quota_used, quota_used_from_remaining


@pytest.mark.parametrize("value,expected", [
    (None, "No reading"), (math.nan, "No reading"), (math.inf, "No reading"),
    (-1, "0% used"), (0, "0% used"), (42, "42% used"), (42.5, "43% used"),
    (99.6, "99% used"), (99.95, "100% used"), (100, "100% used"), (101, "100% used"),
])
def test_quota_words_match_swift_policy(value, expected):
    assert quota_used(value) == expected


def test_remaining_facts_are_converted_only_for_display():
    assert quota_used_from_remaining(58) == "42% used"
    assert quota_used_from_remaining(None) == "No reading"
