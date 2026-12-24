"""Calculate building footprint dimensions (width x length) using Asset.building_footprint."""

import json
import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from assetextractor.extraction.utils import Config
from assetextractor.parsing.core.assets import Asset, AssetCache
from assetextractor.parsing.core.building_size import (
    get_custom_size_for_special_buildings,
    get_size_from_pattern,
    is_modular_infrastructure,
    parse_ifo_folder_footprint,
    parse_ifo_footprint,
    resolve_building_ifo_path,
    should_exclude_building_asset,
)
from assetextractor.parsing.core.common import Group
from assetextractor.parsing.core.templates import Template


class ErrorCategory(Enum):
    """Categories for size extraction errors."""

    IFO_NOT_FOUND = "IFO_NOT_FOUND"
    IFO_PARSE_ERROR = "IFO_PARSE_ERROR"
    NO_SIZE_DATA = "NO_SIZE_DATA"


@dataclass
class SizeExtractionError:
    """Represents an error during building size extraction."""

    guid: int
    name: str
    category: ErrorCategory
    details: str


class Converter:
    """Compute building grid footprints for all building templates and export JSON."""

    def __init__(self, cache: AssetCache):
        self.assets = cache
        self.building_sizes: dict[int, tuple[int, int]] = {}
        self.errors: list[SizeExtractionError] = []

    @staticmethod
    def get_size_from_filename(filename: str) -> tuple[int, int] | None:
        return get_size_from_pattern(filename)

    @staticmethod
    def get_size_from_asset_name(asset_name: str) -> tuple[int, int] | None:
        return get_size_from_pattern(asset_name)

    @staticmethod
    def get_custom_size_for_special_buildings(asset: Asset) -> tuple[int, int] | None:
        return get_custom_size_for_special_buildings(asset)

    @staticmethod
    def is_modular_infrastructure(asset: Asset) -> bool:
        return is_modular_infrastructure(asset)

    @staticmethod
    def get_building_size_from_ifo(ifo_path: str | Path) -> tuple[int, int] | None:
        fp = parse_ifo_footprint(ifo_path)
        return fp.size if fp is not None else None

    @staticmethod
    def get_building_size_from_ifo_folder(folder_path: Path) -> tuple[int, int] | None:
        fp = parse_ifo_folder_footprint(folder_path)
        return fp.size if fp is not None else None

    @staticmethod
    def should_exclude_asset(asset: Asset) -> tuple[bool, str]:
        return should_exclude_building_asset(asset)

    @staticmethod
    def get_building_ifo_path(asset: Asset) -> Path | None:
        return resolve_building_ifo_path(asset)

    def _collect_templates(self, node: Group[Any] | Template) -> list[Template]:
        """Recursively gather all Template instances inside a Group hierarchy."""
        if isinstance(node, Template):
            return [node]
        templates: list[Template] = []
        for elem in node.elements.values():
            if isinstance(elem, Template):
                templates.append(elem)
        for subgroup in node.subgroups.values():
            templates.extend(self._collect_templates(subgroup))
        return templates

    def process_assets(self, assets: list[Asset]) -> None:
        """Compute sizes for a list of building assets and record any fallback errors."""
        for asset in assets:
            should_exclude, _ = self.should_exclude_asset(asset)
            if should_exclude:
                continue

            fp = asset.building_footprint
            self.building_sizes[asset.guid] = fp.size

            if fp.source == "fallback":
                ifo_path = resolve_building_ifo_path(asset)
                if ifo_path is None:
                    category = ErrorCategory.IFO_NOT_FOUND
                    details = "No IFO path found in asset"
                elif ifo_path.is_dir():
                    category = ErrorCategory.NO_SIZE_DATA
                    details = f"Folder exists but no valid IFO files found: {ifo_path}"
                else:
                    category = ErrorCategory.IFO_PARSE_ERROR
                    details = f"Failed to parse IFO file: {ifo_path}"

                self.errors.append(
                    SizeExtractionError(
                        guid=asset.guid, name=asset.name or "Unknown", category=category, details=details
                    )
                )
                print(f"Asset ID {asset.guid} ({asset.name}): Size could not be determined")

    def print_error_summary(self) -> None:
        """Print categorized error summary."""
        if not self.errors:
            print("\nNo errors encountered!")
            return

        print("\n" + "=" * 80)
        print("ERROR SUMMARY BY CATEGORY")
        print("=" * 80)

        error_counts: dict[str, int] = {}
        for error in self.errors:
            category = error.category.value
            error_counts[category] = error_counts.get(category, 0) + 1

        print(f"\nTotal errors: {len(self.errors)}")
        for category, count in sorted(error_counts.items()):
            print(f"  {category}: {count}")

        for category in ErrorCategory:
            category_errors = [e for e in self.errors if e.category == category]
            if category_errors:
                print(f"\n{category.value} ({len(category_errors)} errors):")
                for error in category_errors[:5]:
                    print(f"  - {error.guid} ({error.name})")
                if len(category_errors) > 5:
                    print(f"  ... and {len(category_errors) - 5} more")

    def run(self) -> None:
        """Compute building sizes for all templates under Objects/Buildings (including subgroups)."""
        objects_group = self.assets.templates.groups.get("Objects")
        if objects_group is None:
            return

        buildings = objects_group.get("Buildings")
        if buildings is None or not isinstance(buildings, (Group, Template)):
            return

        for template in self._collect_templates(buildings):
            self.process_assets(template.assets)

        self.print_error_summary()

        os.makedirs("./results/planner", exist_ok=True)
        with open("./results/planner/building-sizes.json", "w", encoding="utf-8") as f:
            json.dump(self.building_sizes, f, ensure_ascii=False, indent=2, sort_keys=True)


if __name__ == "__main__":
    config = Config.from_json("config.json")
    cache = AssetCache.load(config)
    converter = Converter(cache)
    converter.run()
