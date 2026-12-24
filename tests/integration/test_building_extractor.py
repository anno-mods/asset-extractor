"""Integration tests for player-buildable BuildingExtractor JSON output."""

from __future__ import annotations

from typing import TYPE_CHECKING

from assetextractor.conversion.statistics.building_extractor import BuildingExtractor

if TYPE_CHECKING:
    from assetextractor.parsing.core.assets import AssetCache


def test_building_extractor_covers_player_buildable_categories(assets: AssetCache) -> None:
    """Ensure all core player-buildable building families are extracted and non-player ones excluded."""
    extractor = BuildingExtractor(assets, language="english")
    buildings = extractor.extract_all()

    assert len(buildings) >= 500, f"Expected 500+ player-buildable buildings, got {len(buildings)}"

    templates = {a.template.name for a in buildings.values()}
    expected_templates = {
        "Production",
        "Production Field",
        "ProductionModuleSilo",
        "ResidenceBuilding",
        "PublicServiceBuilding",
        "OrnamentalBuilding",
        "Warehouse",
        "HarborWarehouse",
        "MonumentEventBuilding",
        "HippodromeBuilding",
        "AqueductDistributor",
        "MilitaryWall",
        "MilitaryGate",
    }
    missing_templates = expected_templates - templates
    assert not missing_templates, f"Missing expected player-buildable templates: {missing_templates}"

    # Verify upgrade tiers and wonders are included
    for guid in (3141, 3142, 3145, 3174, 3310, 3311, 3312, 3402, 3403, 3406, 77954, 3621, 152714):
        assert guid in buildings, f"Expected player-buildable GUID {guid} in extracted buildings"

    # Verify pirate, NPC, deprecated, and debug assets are excluded
    forbidden_templates = {
        "PirateBuildingAttackable",
        "PirateBuildingKontor",
        "HarborNPCBuilding",
        "QuestLighthouse",
        "DEPRECATEDProvinceStoryRuin",
        "VisualBuilding_NoLogic",
        "EditorBlocking",
        "MeshGraphHealthDummy",
    }
    leaked = forbidden_templates & templates
    assert not leaked, f"Non-player templates leaked into BuildingExtractor output: {leaked}"


def test_building_extractor_json_schema_and_sizes(assets: AssetCache) -> None:
    """Validate serialized JSON schema, positive sizes, and model variation metadata."""
    extractor = BuildingExtractor(assets, language="english")
    data = extractor.to_json_dict(model_base_path="models", model_format="glb")

    assert len(data) >= 500

    for guid_str, entry in data.items():
        assert guid_str == str(entry["guid"])
        assert entry["title"], f"Empty title for building {guid_str}"
        assert entry["size"]["width"] > 0, f"Invalid width for {guid_str}: {entry['size']}"
        assert entry["size"]["length"] > 0, f"Invalid length for {guid_str}: {entry['size']}"

    # Bakery should have a valid 4x5 build_blocker size and 1 .glb model variation
    bakery = data["3174"]
    assert bakery["size"]["width"] == 4
    assert bakery["size"]["length"] == 5
    assert bakery["size"]["source"] == "build_blocker"
    assert len(bakery["models"]) >= 1
    assert bakery["models"][0]["model_url"].endswith(".glb")
    assert bakery["factory"] is not None

    # Plebeian Residence should have multiple visual variations
    plebeian = data["3141"]
    assert plebeian["size"]["width"] == 3
    assert plebeian["size"]["length"] == 3
    assert len(plebeian["models"]) > 1
    assert plebeian["residence"] is not None
