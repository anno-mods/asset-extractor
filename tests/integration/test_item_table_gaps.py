"""Regression tests for cells that were empty in the exported items table."""

import pytest

from assetextractor.conversion.statistics.item_extractor import ItemExtractor
from assetextractor.conversion.statistics.utils import format_all_sources_csv
from assetextractor.parsing.core.texts import StandardTextConverter

OARSMAN_BUFF_GUID = 181029


@pytest.fixture(scope="module")
def extractor(assets):
    assets.texts.converter = StandardTextConverter("english")
    return ItemExtractor(assets)


@pytest.mark.parametrize(
    ("attr_name", "buff_type"),
    [
        ("BuffReduceNegativeRiverCurrentImpactUpgrade", "BuffReduceNegativeSpeedImpactOfRiverCurrent"),
        ("BuffReducePositiveRiverCurrentImpactUpgrade", "BuffReducePositiveSpeedImpactOfRiverCurrent"),
    ],
)
def test_river_current_buff_type(assets, attr_name, buff_type):
    ui_cache = assets.properties.ui_text_cache
    assert ui_cache.get_buff_type_name("MovementUpgrade", attr_name) == buff_type


def test_river_current_buff_has_ui_text(extractor):
    assert [buff.value for buff in extractor.assets[OARSMAN_BUFF_GUID].buff_ui] == ["-20%"]


@pytest.mark.parametrize(
    "pool_guid",
    [173298, 173299, 173300, 173301],
    ids=["rare", "epic", "legendary", "heroic"],
)
def test_visitor_specialists_come_from_honoured_guests(extractor, pool_guid):
    visitors = extractor.assets[pool_guid].pool_assets()
    assert visitors

    for item in visitors:
        sources = extractor.source_tracker.find_all_sources(item)
        assert "Honoured Guests" in format_all_sources_csv(sources, extractor.texts).split("; "), item.guid
