"""Part 8 of the exhaustive lighting matrix."""

import functools

import pytest

from tests.folded import check_every
from tests.test_l1_mix_grid import assert_grid_case, grid_cases
from tests.test_l1_mix_grid import grid_firmware as grid_firmware


@pytest.mark.parametrize("cases", grid_cases(7))
def test_every_mix_plays_this_animation_or_names_its_fallback(grid_firmware, cases):
    check_every(cases, functools.partial(assert_grid_case, grid_firmware))
