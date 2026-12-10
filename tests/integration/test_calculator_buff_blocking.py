"""Buff.BlocksOtherBuffs export for params.js (buildingBuffs[].blocksBuffs).

A buff that lists another one in BlocksOtherBuffs replaces it where both apply,
e.g. the granary levels: they do not stack, but each level works on its own.
"""

import pytest

from assetextractor.conversion.calculator.buff_blocking import blocked_buffs


@pytest.mark.parametrize(
    ("buff_guid", "blocked"),
    [
        # farms: small, medium, large granary
        (158335, []),
        (158338, [158335]),
        (158339, [158335, 158338]),
        # residences: small, medium, large granary
        (184288, []),
        (184289, [184288]),
        (184290, [184288, 184289]),
    ],
)
def test_granary_buffs_name_the_lower_levels(assets, buff_guid, blocked):
    assert blocked_buffs(assets.get(buff_guid)) == blocked
