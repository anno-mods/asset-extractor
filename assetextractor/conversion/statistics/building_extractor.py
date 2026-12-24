"""Extractor for all player-buildable Anno 117 buildings with .ifo sizes and 3D model links.

Usage:
    uv run python -m assetextractor.conversion.statistics.building_extractor \
        --output results/tables/buildings_en.json \
        --language english \
        --model-format glb
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, TypedDict, cast

from assetextractor.conversion.statistics.icon_processor import IconProcessor
from assetextractor.extraction.utils import Config
from assetextractor.parsing.core.assets import Asset, AssetCache
from assetextractor.parsing.core.attributes import Attribute, DictAttribute, ListAttribute
from assetextractor.parsing.core.building_size import resolve_building_cfg_variations, should_exclude_building_asset
from assetextractor.parsing.core.texts import StandardTextConverter, Text, strip_html_tags
from assetextractor.parsing.typed.common.building import AssetWithBuilding
from assetextractor.parsing.typed.common.cost import AssetWithCosts
from assetextractor.parsing.typed.common.factory_base import AssetWithFactoryBase
from assetextractor.parsing.typed.common.maintenance import AssetWithMaintenance
from assetextractor.parsing.typed.construction_category import ConstructionCategory
from assetextractor.parsing.typed.production_chain import ProductionChain, ProductionChainBase

# --- Export JSON Schemas ---


class BuildingGroupPlacementJSON(TypedDict):
    """Link between a building and its construction menu category hierarchy."""

    top_level_guid: str
    construction_group_guid: str


class BuildingSizeJSON(TypedDict):
    """In-game footprint and physical height derived from the building's .ifo file."""

    width: int
    length: int
    height: float | None
    center_offset: list[float] | None
    source: str


class CostItemJSON(TypedDict):
    """Single construction cost resource entry."""

    guid: int
    name: str
    amount: int


class MaintenanceItemJSON(TypedDict):
    """Single maintenance cost resource entry."""

    guid: int
    name: str
    amount: int


class BuildingModelVariationJSON(TypedDict):
    """Metadata and web URL linking a building variation to its exported 3D model."""

    variation_index: int
    cfg_path: str
    ifo_path: str | None
    model_url: str


class FactoryDetailsJSON(TypedDict):
    """Optional production details for factory-type buildings."""

    outputs: list[CostItemJSON]
    inputs: list[CostItemJSON]
    cycle_time: int
    needs_fuel: bool
    fuel_storage: int
    is_main_factory: bool


class ResidenceDetailsJSON(TypedDict):
    """Optional details for residence buildings."""

    population_level: str | None
    resident_start: int
    needs_count: int


class PublicServiceDetailsJSON(TypedDict):
    """Optional details for public service buildings."""

    provided_needs: list[str]
    radius: float | None


class WarehouseDetailsJSON(TypedDict):
    """Optional details for warehouse / harbor warehouse buildings."""

    storage_type: str | None
    storage_max: int
    storage_min: int


class OrnamentDetailsJSON(TypedDict):
    """Optional details for ornamental buildings."""

    prestige: int


class BuildingJSON(TypedDict):
    """Complete JSON schema for a single player-buildable building."""

    guid: int
    name: str
    canonical_name: str
    title: str
    description: str
    template: str
    template_group: str
    building_type: str
    category_name: str
    regions: list[str]
    origin: str
    dlc_unlocks: list[int]
    icon_url: str
    construction_groups: list[BuildingGroupPlacementJSON]
    size: BuildingSizeJSON
    costs: list[CostItemJSON]
    maintenance: list[MaintenanceItemJSON]
    hitpoints: int | None
    is_unique: bool
    effects: list[str]
    effect_radius: float | None
    factory: FactoryDetailsJSON | None
    residence: ResidenceDetailsJSON | None
    public_service: PublicServiceDetailsJSON | None
    warehouse: WarehouseDetailsJSON | None
    ornament: OrnamentDetailsJSON | None
    models: list[BuildingModelVariationJSON]


_EXCLUDED_TEMPLATES: frozenset[str] = frozenset(
    {
        "PirateBuildingAttackable",
        "PirateBuildingAttackableMainBuilding",
        "PirateBuildingKontor",
        "PirateBuildingKontorUnit",
        "PirateQuestIslandClaimingBuilding",
        "PirateQuestIslandClaimingBuildingFake",
        "HarborNPCBuilding",
        "HarborWarehouseSlot7",
        "QuestLighthouse",
        "DEPRECATEDProvinceStoryRuin",
        "QuestObjectCollectibleAfterBuildingUpgrade",
        "VisualBuilding_NoLogic",
        "EditorBlocking",
        "MeshGraphHealthDummy",
        "MeshGraphHealthDummyBuffable",
        "HarborPropObject",
        "UnitCamp",
        "MilitaryTowerUnitSpawner",
        "UnitSpawnerTrigger",
    }
)

_NON_PLAYER_NAME_KEYWORDS: tuple[str, ...] = (
    "deprecated",
    "pirate",
    "campaign",
    "questobject",
    "trader",
    "(tbd)",
    "coastlinepreview",
    "ghost",
)


def is_non_player_building(asset: Asset) -> bool:
    """Return True if an asset belongs to NPC/pirate/quest/deprecated/debug categories."""
    excluded, _ = should_exclude_building_asset(asset)
    if excluded:
        return True
    if asset.template.name in _EXCLUDED_TEMPLATES:
        return True
    name_lower = asset.name.lower()
    return any(kw in name_lower for kw in _NON_PLAYER_NAME_KEYWORDS)


def model_stem_for_variation(asset: Asset, variation_index: int) -> str:
    """Return the canonical filename stem used for exported 3D model variations."""
    return f"{asset.canonical_name}_{asset.guid}_v{variation_index}"


def _rel_cache_path(path: Path | None, cache_path: Path) -> str | None:
    """Return a forward-slash path relative to ``cache_path`` when possible."""
    if path is None:
        return None
    try:
        return path.resolve().relative_to(cache_path.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


class BuildingExtractor:
    """Orchestrator for extracting all player-buildable Anno 117 buildings."""

    def __init__(self, assets: AssetCache, language: str = "english") -> None:
        """Initialize the building extractor.

        Parameters
        ----------
        assets : AssetCache
            Loaded asset cache.
        language : str, optional
            Localization language code, by default "english".
        """
        self.assets = assets
        self.language = language
        self.buildings: dict[int, Asset] = {}
        self.construction_groups: dict[int, list[tuple[ConstructionCategory, ConstructionCategory]]] = {}

    def _prepare_converter(self) -> None:
        """Ensure the shared text cache uses this extractor's language."""
        self.assets.texts.converter = StandardTextConverter(self.language)

    def _record_category(self, guid: int, top_cat: ConstructionCategory, sub_cat: ConstructionCategory) -> None:
        """Record a (top_level, immediate_sub) construction category link without duplicates."""
        entries = self.construction_groups.setdefault(guid, [])
        pair = (top_cat, sub_cat)
        if pair not in entries:
            entries.append(pair)

    def _add_building(
        self,
        asset: Asset | None,
        top_cat: ConstructionCategory | None = None,
        sub_cat: ConstructionCategory | None = None,
    ) -> bool:
        """Register a building if it is a valid player-buildable building asset."""
        if asset is None or "Building" not in asset.properties:
            return False
        if is_non_player_building(asset):
            return False
        added = asset.guid not in self.buildings
        self.buildings[asset.guid] = asset
        if top_cat is not None and sub_cat is not None:
            self._record_category(asset.guid, top_cat, sub_cat)
        return added

    def _walk_production_chain(
        self, node: ProductionChainBase, top_cat: ConstructionCategory, sub_cat: ConstructionCategory
    ) -> None:
        """Recursively collect every building inside a ProductionChain tree."""
        self._add_building(node.building, top_cat, sub_cat)
        for child in node.tier:
            self._walk_production_chain(child, top_cat, sub_cat)

    def _walk_construction_category(
        self, assets: list[Asset], top_cat: ConstructionCategory, sub_cat: ConstructionCategory
    ) -> None:
        """Recursively traverse ConstructionCategory trees and expand ProductionChains."""
        for asset in assets:
            if isinstance(asset, ConstructionCategory):
                self._walk_construction_category(asset.building_assets, top_cat, asset)
            elif isinstance(asset, ProductionChain):
                self._walk_production_chain(asset.production_chain, top_cat, sub_cat)
            else:
                self._add_building(asset, top_cat, sub_cat)

    def _collect_upgrade_and_module_refs(self, asset: Asset) -> list[Asset]:
        """Collect all directly linked upgrade tiers and building modules from an asset."""
        found: list[Asset] = []

        # Upgradable.PossibleUpgrades[*].UpgradeGUID (Residences, Warehouses, HarborWarehouses)
        upgrades = asset.find("Upgradable.PossibleUpgrades")
        if isinstance(upgrades, ListAttribute):
            for item in upgrades:
                target = item.find_ref("UpgradeGUID")
                if target is not None:
                    found.append(target)

        # Monument.UpgradeTarget (Colosseum, Hippodrome construction phases)
        monument_target = asset.find_ref("Monument.UpgradeTarget")
        if monument_target is not None:
            found.append(monument_target)

        # ModuleOwner.ConstructionOptions[*].ModuleGUID (fields, pastures, silos)
        mod_opts = asset.find("ModuleOwner.ConstructionOptions")
        if isinstance(mod_opts, ListAttribute):
            for item in mod_opts:
                mod = item.find_ref("ModuleGUID")
                if mod is not None:
                    found.append(mod)

        # ModuleOwner.ModuleLimits (dict entries can list ConstructionOptions)
        mod_limits = asset.find("ModuleOwner.ModuleLimits")
        if isinstance(mod_limits, DictAttribute):
            for entry in mod_limits:
                sub_opts = entry.find("ConstructionOptions")
                if isinstance(sub_opts, ListAttribute):
                    for item in sub_opts:
                        mod = item.find_ref("ModuleGUID")
                        if mod is not None:
                            found.append(mod)

        return found

    def extract_all(self) -> dict[int, Asset]:
        """Discover and collect all player-buildable buildings sorted by GUID.

        Returns
        -------
        dict[int, Asset]
            Ordered mapping of building GUID to parsed ``Asset``.
        """
        self._prepare_converter()
        self.buildings.clear()
        self.construction_groups.clear()

        # 1. Walk all ConstructionCategory trees (build menu entries + production chains).
        cc_template = self.assets.templates.get("ConstructionCategory")
        if cc_template is not None:
            for cc in cc_template.assets:
                if isinstance(cc, ConstructionCategory):
                    self._walk_construction_category(cc.building_assets, cc, cc)

        # 2. Seed player HarborWarehouses and ProductionModuleSilo (not always direct menu items).
        for tpl_name in ("HarborWarehouse", "ProductionModuleSilo"):
            tpl = self.assets.templates.get(tpl_name)
            if tpl is not None:
                for asset in tpl.assets:
                    self._add_building(asset)

        # 3. BFS-expand all upgrade tiers (residences, warehouses, monuments) and modules.
        queue: list[Asset] = list(self.buildings.values())
        visited: set[int] = {a.guid for a in queue}
        while queue:
            current = queue.pop()
            parent_cats = self.construction_groups.get(current.guid, [])
            for target in self._collect_upgrade_and_module_refs(current):
                if target.guid in visited:
                    continue
                visited.add(target.guid)
                top_cat, sub_cat = parent_cats[0] if parent_cats else (None, None)
                if self._add_building(target, top_cat, sub_cat):
                    queue.append(target)

        self.buildings = {guid: self.buildings[guid] for guid in sorted(self.buildings.keys())}
        return self.buildings

    def _template_group_name(self, asset: Asset) -> str:
        """Return the template parent group name (e.g. 'Buildings', 'Factories', 'Harbor')."""
        grp = asset.template.group
        return grp.name if grp is not None else "Objects"

    def _extract_costs(self, asset: Asset) -> list[CostItemJSON]:
        """Extract construction costs for an asset."""
        if isinstance(asset, AssetWithCosts):
            return [{"guid": a.guid, "name": a.short_description, "amount": amt} for a, amt in asset.costs]
        cost_list = asset.find("Cost.Costs")
        if not isinstance(cost_list, ListAttribute):
            return []
        items: list[CostItemJSON] = []
        for entry in cost_list:
            ref = entry.find_ref("Ingredient")
            amount = int(cast("int", entry.find_value("Amount") or 0))
            if ref is not None:
                items.append({"guid": ref.guid, "name": ref.short_description, "amount": amount})
        return items

    def _extract_maintenance(self, asset: Asset) -> list[MaintenanceItemJSON]:
        """Extract maintenance costs for an asset."""
        if isinstance(asset, AssetWithMaintenance):
            return [{"guid": a.guid, "name": a.short_description, "amount": amt} for a, amt in asset.maintenance_costs]
        maint_list = asset.find("Maintenance.Maintenances")
        if not isinstance(maint_list, ListAttribute):
            return []
        items: list[MaintenanceItemJSON] = []
        for entry in maint_list:
            ref = entry.find_ref("Product")
            amount = int(cast("int", entry.find_value("Amount") or 0))
            if ref is not None:
                items.append({"guid": ref.guid, "name": ref.short_description, "amount": amount})
        return items

    def _extract_factory(self, asset: Asset) -> FactoryDetailsJSON | None:
        """Extract optional factory production metadata."""
        if not isinstance(asset, AssetWithFactoryBase):
            return None
        info = asset.factory_base_info
        inputs: list[CostItemJSON] = []
        raw_inputs = asset.find("FactoryBase.FactoryInputs")
        if isinstance(raw_inputs, ListAttribute):
            for entry in raw_inputs:
                prod = entry.find_ref("Product")
                amt = int(cast("int", entry.find_value("Amount") or 0))
                if prod is not None:
                    inputs.append({"guid": prod.guid, "name": prod.short_description, "amount": amt})

        return {
            "outputs": [
                {"guid": o.product.guid, "name": o.product.short_description, "amount": o.amount} for o in info.outputs
            ],
            "inputs": inputs,
            "cycle_time": info.cycle_time,
            "needs_fuel": info.needs_fuel_input,
            "fuel_storage": info.fuel_storage_amount,
            "is_main_factory": info.is_main_factory,
        }

    def _extract_residence(self, asset: Asset) -> ResidenceDetailsJSON | None:
        """Extract optional residence metadata."""
        if "Residence7" not in asset.properties:
            return None
        pop_level = asset.find_value("Residence7.PopulationLevel")
        resident_start = int(cast("int", asset.find_value("Residence7.ResidentStart") or 0))
        needs = asset.find("Residence7.NeedsList")
        needs_count = len(needs) if isinstance(needs, ListAttribute) else 0
        return {
            "population_level": str(pop_level) if pop_level is not None else None,
            "resident_start": resident_start,
            "needs_count": needs_count,
        }

    def _extract_public_service(self, asset: Asset) -> PublicServiceDetailsJSON | None:
        """Extract optional public service metadata."""
        if "PublicService" not in asset.properties:
            return None
        provided: list[str] = []
        eff = asset.find_ref("PublicService.PublicServiceEffect")
        if eff is not None:
            provided.append(eff.short_description)
        radius = self._extract_effect_radius(asset)
        return {"provided_needs": provided, "radius": radius}

    def _extract_warehouse(self, asset: Asset) -> WarehouseDetailsJSON | None:
        """Extract optional warehouse metadata."""
        if "Warehouse" not in asset.properties:
            return None
        storage_type = asset.find_value("Warehouse.StorageType")
        storage_max = int(cast("int", asset.find_value("Warehouse.WarehouseStorage.StorageMax") or 0))
        storage_min = int(cast("int", asset.find_value("Warehouse.WarehouseStorage.StorageMin") or 0))
        return {
            "storage_type": str(storage_type) if storage_type is not None else None,
            "storage_max": storage_max,
            "storage_min": storage_min,
        }

    def _extract_ornament(self, asset: Asset) -> OrnamentDetailsJSON | None:
        """Extract optional ornament metadata."""
        if "Ornament" not in asset.properties:
            return None
        prestige = int(cast("int", asset.find_value("Ornament.OrnamentUnit") or 0))
        return {"prestige": prestige}

    def _extract_effect_radius(self, asset: Asset) -> float | None:
        """Extract effect radius from EffectSource when present."""
        if "EffectSource" not in asset.properties:
            return None
        for path in ("EffectSource.Radius", "EffectSource.StreetDistance", "EffectSource.EffectDistance"):
            val = asset.find_value(path)
            if isinstance(val, (int, float)) and val > 0:
                return float(val)
        return None

    def _extract_building_metadata(self, asset: Asset) -> tuple[str, str, list[str], str]:
        """Return (building_type, category_name, regions, origin_hint)."""
        if isinstance(asset, AssetWithBuilding):
            info = asset.building_info
            return (str(info.type), info.category_name, [str(r) for r in info.associated_regions], asset.origin_hint_ui)

        raw_type = asset.find_value("Building.BuildingType")
        b_type = str(raw_type) if raw_type else "Other"
        raw_cat = cast("Text | None", asset.find_value("Building.BuildingCategoryName"))
        cat_name = raw_cat() if raw_cat else "N/A"
        raw_regions = cast("list[Any] | None", asset.find_value("Building.AssociatedRegions"))
        regions = [str(r) for r in raw_regions] if raw_regions else []
        origin_asset = asset.find_ref("Building.OriginHint")
        origin = strip_html_tags(origin_asset.text()) if origin_asset and origin_asset.text else "Base"
        return (b_type, cat_name, regions, origin)

    def _extract_effects(self, asset: Asset) -> list[str]:
        """Collect formatted functional effect descriptions for a building."""
        effects: list[str] = []
        func_list = asset.find("Building.FunctionalEffects")
        if isinstance(func_list, ListAttribute):
            for item in func_list:
                eff = item.find_ref("FunctionalEffect")
                if eff is None:
                    continue
                for buff_ui in eff.buff_ui:
                    text = strip_html_tags(str(buff_ui.text)) if buff_ui.text else ""
                    if text:
                        effects.append(f"{text}: {buff_ui.value}".strip(": "))
        return effects

    def _extract_models(
        self, asset: Asset, model_base_path: str | None, model_format: str
    ) -> list[BuildingModelVariationJSON]:
        """Resolve all visual variation .cfg/.ifo paths and expected web model URLs."""
        cache_path = asset.cache.properties.unpacked_path
        ext = "obj" if model_format == "obj" else "glb"
        cfgs = resolve_building_cfg_variations(asset)
        models: list[BuildingModelVariationJSON] = []

        for idx, cfg_file in enumerate(cfgs):
            ifo_file = cfg_file.with_suffix(".ifo")
            rel_cfg = _rel_cache_path(cfg_file, cache_path) or cfg_file.name
            rel_ifo = _rel_cache_path(ifo_file, cache_path) if ifo_file.exists() else None
            stem = model_stem_for_variation(asset, idx)
            rel_model = f"{stem}/{stem}.obj" if ext == "obj" else f"{stem}.glb"
            model_url = f"{model_base_path.rstrip('/')}/{rel_model}" if model_base_path else rel_model
            models.append(
                {
                    "variation_index": idx,
                    "cfg_path": rel_cfg,
                    "ifo_path": rel_ifo,
                    "model_url": model_url.replace("\\", "/"),
                }
            )
        return models

    def to_json_dict(
        self,
        web_base_path: str | None = None,
        model_base_path: str | None = "models",
        model_format: str = "glb",
        flatten: bool = True,
    ) -> dict[str, BuildingJSON]:
        """Serialize all extracted player-buildable buildings to a JSON-ready dictionary.

        Parameters
        ----------
        web_base_path : str | None, optional
            Optional URL prefix for icon paths.
        model_base_path : str | None, optional
            Optional URL prefix for 3D model paths, by default ``"models"``.
        model_format : str, optional
            Model format extension used in URLs (``"glb"`` or ``"obj"``), by default ``"glb"``.
        flatten : bool, optional
            Whether icon paths are flattened using canonical names, by default True.

        Returns
        -------
        dict[str, BuildingJSON]
            Mapping of stringified building GUID to building data.
        """
        self._prepare_converter()
        if not self.buildings:
            self.extract_all()

        export: dict[str, BuildingJSON] = {}
        for guid, asset in self.buildings.items():
            fp = asset.building_footprint
            icon_pkg = IconProcessor.get_icon_package(asset)
            b_type, cat_name, regions, origin = self._extract_building_metadata(asset)

            raw_desc = cast("Text | None", asset.find_value("Standard.InfoDescription"))
            description = strip_html_tags(raw_desc()) if raw_desc else ""
            title = strip_html_tags(asset.text()) if asset.text else asset.name

            hitpoints_attr = asset.find("Health.MaxHitpoints")
            hitpoints_val = hitpoints_attr() if isinstance(hitpoints_attr, Attribute) else None
            hitpoints = int(hitpoints_val) if isinstance(hitpoints_val, (int, float)) else None

            unique_val = asset.find_value("BuildingUnique.UniqueType")
            is_unique = unique_val is not None and str(unique_val) not in ("", "None", "0")

            groups: list[BuildingGroupPlacementJSON] = [
                {"top_level_guid": str(top.guid), "construction_group_guid": str(sub.guid)}
                for top, sub in self.construction_groups.get(guid, [])
            ]

            export[str(guid)] = {
                "guid": guid,
                "name": asset.name,
                "canonical_name": asset.canonical_name,
                "title": title,
                "description": description,
                "template": asset.template.name,
                "template_group": self._template_group_name(asset),
                "building_type": b_type,
                "category_name": cat_name,
                "regions": regions,
                "origin": origin,
                "dlc_unlocks": sorted(asset.unlocked_by_dlcs.keys()),
                "icon_url": IconProcessor.get_final_url(
                    raw_path=icon_pkg["path"],
                    canon_name=icon_pkg["canon_name"],
                    web_base_path=web_base_path,
                    flatten=flatten,
                    default_name=asset.canonical_name,
                ),
                "construction_groups": groups,
                "size": {
                    "width": fp.width,
                    "length": fp.length,
                    "height": fp.height,
                    "center_offset": list(fp.center_offset) if fp.center_offset is not None else None,
                    "source": fp.source,
                },
                "costs": self._extract_costs(asset),
                "maintenance": self._extract_maintenance(asset),
                "hitpoints": hitpoints,
                "is_unique": is_unique,
                "effects": self._extract_effects(asset),
                "effect_radius": self._extract_effect_radius(asset),
                "factory": self._extract_factory(asset),
                "residence": self._extract_residence(asset),
                "public_service": self._extract_public_service(asset),
                "warehouse": self._extract_warehouse(asset),
                "ornament": self._extract_ornament(asset),
                "models": self._extract_models(asset, model_base_path=model_base_path, model_format=model_format),
            }

        return export

    def save_to_json(
        self,
        file_path: Path | str,
        *,
        web_base_path: str | None = None,
        model_base_path: str | None = "models",
        model_format: str = "glb",
        flatten: bool = True,
    ) -> dict[str, BuildingJSON]:
        """Write extracted buildings JSON to disk."""
        target = Path(file_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = self.to_json_dict(
            web_base_path=web_base_path, model_base_path=model_base_path, model_format=model_format, flatten=flatten
        )
        with target.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(f"Successfully exported {len(data)} player-buildable buildings to {target}")
        return data

    def export_icons(
        self,
        output_base: Path | str,
        quality: int = 75,
        resize: tuple[int, int] | None = (128, 128),
        flatten: bool = True,
    ) -> dict[str, int]:
        """Batch-export WebP icons for all extracted buildings."""
        self._prepare_converter()
        if not self.buildings:
            self.extract_all()
        return IconProcessor.export_icons(
            assets=list(self.buildings.values()),
            output_base=output_base,
            quality=quality,
            resize=resize,
            use_canonical_name=True,
            flatten=flatten,
        )


def main() -> None:
    """CLI entry point for generating the player-buildable buildings JSON."""
    parser = argparse.ArgumentParser(description="Export all player-buildable Anno 117 buildings to JSON.")
    parser.add_argument("--config", type=Path, default=Path("config.json"), help="Path to config.json.")
    parser.add_argument(
        "--output", type=Path, default=Path("results/tables/buildings_en.json"), help="Output JSON file path."
    )
    parser.add_argument("--language", type=str, default="english", help="Localization language (default: english).")
    parser.add_argument("--icon-base-path", type=str, default=None, help="Optional web URL prefix for icons.")
    parser.add_argument("--model-base-path", type=str, default="models", help="Optional web URL prefix for 3D models.")
    parser.add_argument(
        "--model-format",
        choices=("glb", "obj"),
        default="glb",
        help="Model format extension to reference in JSON URLs (default: glb).",
    )
    parser.add_argument("--export-icons", type=Path, default=None, help="Optional directory to export WebP icons.")
    args = parser.parse_args()

    try:
        config = Config.from_json(args.config)
        cache = AssetCache.load(config)
        extractor = BuildingExtractor(cache, language=args.language)
        extractor.extract_all()
        extractor.save_to_json(
            args.output,
            web_base_path=args.icon_base_path,
            model_base_path=args.model_base_path,
            model_format=args.model_format,
        )
        if args.export_icons is not None:
            stats = extractor.export_icons(args.export_icons)
            print(f"Icon export stats: {stats}")
    except Exception as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
