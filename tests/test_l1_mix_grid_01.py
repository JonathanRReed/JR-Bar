"""Part 1 of the exhaustive lighting matrix."""

import pytest

from tests.test_l1_mix_grid import assert_grid_case, grid_cases
from tests.test_l1_mix_grid import grid_firmware as grid_firmware


@pytest.mark.parametrize("mix,animation,variant,providers", grid_cases(0))
def test_all_mix_animation_parameter_provider_combinations(grid_firmware, mix, animation, variant, providers):
    assert_grid_case(grid_firmware, mix, animation, variant, providers)
