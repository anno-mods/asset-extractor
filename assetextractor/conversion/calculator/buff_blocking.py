"""Which buffs replace each other, for params.js generation.

``Buff.BlocksOtherBuffs`` lists the buffs that do not count wherever the owning
buff applies. The blocked buffs still apply on their own, so params.js keeps all
of them and carries the relation (buildingBuffs[].blocksBuffs).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from assetextractor.parsing.core.attributes import ListAttribute

if TYPE_CHECKING:
    from assetextractor.parsing.core.assets import Asset


def blocked_buffs(buff: Asset) -> list[int]:
    """GUIDs of the buffs that `buff` blocks, in asset order."""
    entries = buff.find("Buff.BlocksOtherBuffs")
    if not isinstance(entries, ListAttribute):
        return []
    refs = (entry.find_ref("BlockedBuff") for entry in entries)
    return [ref.guid for ref in refs if ref is not None]
