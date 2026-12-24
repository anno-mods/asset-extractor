"""Building footprint and model path resolution from Anno .ifo/.cfg metadata."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from lxml import etree

from assetextractor.parsing.core.attributes import Attribute, FileNameAttribute, ListAttribute

if TYPE_CHECKING:
    from assetextractor.parsing.core.assets import Asset

FootprintSource = Literal[
    "build_blocker", "bounding_box", "filename", "asset_name", "custom", "modular_default", "fallback"
]

_EXCLUSION_KEYWORDS: tuple[str, ...] = ("test", "dummy", "preview", "placeholder", "todelete", "press_version", "debug")


@dataclass(frozen=True)
class BuildingFootprint:
    """Grid footprint and physical bounds derived from a building's .ifo file."""

    width: int
    length: int
    height: float | None = None
    center_offset: tuple[float, float, float] | None = None
    source: FootprintSource = "fallback"
    ifo_path: Path | None = None

    @property
    def size(self) -> tuple[int, int]:
        """Return (width, length) grid dimensions."""
        return (self.width, self.length)


def should_exclude_building_asset(asset: Asset) -> tuple[bool, str]:
    """Determine whether an asset should be excluded as debug/test/placeholder content."""
    if not asset.name:
        return (True, "Name is None or empty")

    name_lower = asset.name.lower()
    for keyword in _EXCLUSION_KEYWORDS:
        if keyword in name_lower:
            return (True, f"Contains '{keyword}'")

    if asset.template.name == "MeshGraphHealthDummy":
        return (True, "Template is MeshGraphHealthDummy")

    return (False, "")


def get_size_from_pattern(text: str) -> tuple[int, int] | None:
    """Extract a ``WxH`` size pattern (e.g. '04x04', '1x1') from text."""
    match = re.search(r"(\d+)x(\d+)", text)
    if match:
        return (int(match.group(1)), int(match.group(2)))
    return None


def get_custom_size_for_special_buildings(asset: Asset) -> tuple[int, int] | None:
    """Return hardcoded grid size for special templates that don't parse cleanly from .ifo."""
    if asset.template.name == "MilitaryGate":
        return (1, 3)
    return None


def is_modular_infrastructure(asset: Asset) -> bool:
    """Return True for modular infrastructure (walls, aqueducts, field modules) defaulting to 1x1."""
    if not asset.name:
        return False

    name_lower = asset.name.lower()
    template_name = asset.template.name

    if "wall" in name_lower or template_name in ("Wall", "MilitaryWall"):
        return True

    if "aqueduct" in name_lower or template_name == "Aqueduct":
        return not ("basin" in name_lower or "distribution" in name_lower)

    if "field" in name_lower or template_name == "Field":
        return "module" in name_lower

    return False


def _read_vec3(parent: etree._Element | None) -> tuple[float, float, float] | None:
    """Read (xf, yf, zf) floats from an XML node."""
    if parent is None:
        return None
    xf = parent.find("xf")
    yf = parent.find("yf")
    zf = parent.find("zf")
    if xf is None or yf is None or zf is None or not xf.text or not yf.text or not zf.text:
        return None
    try:
        return (float(xf.text), float(yf.text), float(zf.text))
    except ValueError:
        return None


def _corner_bounds(corners: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    """Return (min_x, max_x, min_z, max_z) for a sequence of 2D corners."""
    xs = [c[0] for c in corners]
    zs = [c[1] for c in corners]
    return (min(xs), max(xs), min(zs), max(zs))


def _diagonal(bounds: tuple[float, float, float, float]) -> float:
    """Compute diagonal length of a (min_x, max_x, min_z, max_z) box."""
    min_x, max_x, min_z, max_z = bounds
    return math.hypot(max_x - min_x, max_z - min_z)


def _attr_to_path(attr: FileNameAttribute | Attribute[Any, Any]) -> Path | None:
    """Extract a filesystem Path from a FileNameAttribute or generic Attribute."""
    if isinstance(attr, FileNameAttribute):
        if attr.value is not None:
            return Path(attr.value)
        return None
    val = attr()
    if val is None:
        return None
    return Path(str(val))


def resolve_building_cfg_variations(asset: Asset) -> list[Path]:
    """Resolve all visual variation ``.cfg`` paths for a building asset.

    Checks ``Object.Variations[*].Filename`` first, preserving variation order
    and deduplicating paths, then falls back to ``MeshGraphStyle.AdditionalConfigs``,
    ``Wall/Aqueduct.TileSetCfgFolder``, ``MeshGraphEdgeSelection.HitBoxReferenceCfg``,
    and ``Polygon.Path``.
    """
    seen: set[Path] = set()
    variations: list[Path] = []

    def _add(path: Path | None) -> None:
        if path is None:
            return
        if path.suffix.lower() != ".cfg":
            path = path.with_suffix(".cfg")
        if path not in seen and path.exists():
            seen.add(path)
            variations.append(path)

    # Priority 1: Object.Variations[*].Filename
    vars_attr = asset.find("Object.Variations")
    if isinstance(vars_attr, ListAttribute) and len(vars_attr) > 0:
        for entry in vars_attr:
            fn_attr = entry.find("Filename")
            if isinstance(fn_attr, FileNameAttribute) and fn_attr.value is not None:
                _add(Path(fn_attr.value))
        if variations:
            return variations

    # Priority 2: MeshGraphStyle.AdditionalConfigs[*].ConfigFile
    additional = asset.find("MeshGraphStyle.AdditionalConfigs")
    if isinstance(additional, ListAttribute) and len(additional) > 0:
        for entry in additional:
            cfg_attr = entry.find("ConfigFile")
            if isinstance(cfg_attr, FileNameAttribute) and cfg_attr.value is not None:
                _add(Path(cfg_attr.value))
        if variations:
            return variations

    # Priority 3: Wall.TileSetCfgFolder / Aqueduct.TileSetCfgFolder
    tileset_folder = asset.find("Wall.TileSetCfgFolder")
    if tileset_folder is None:
        tileset_folder = asset.find("Aqueduct.TileSetCfgFolder")
    if isinstance(tileset_folder, Attribute):
        folder_path = _attr_to_path(cast("Attribute[Any, Any]", tileset_folder))
        if folder_path is not None and folder_path.exists() and folder_path.is_dir():
            for cfg_file in sorted(folder_path.glob("*.cfg")):
                if "preview" not in cfg_file.name.lower():
                    _add(cfg_file)
            if variations:
                return variations

    # Priority 4: MeshGraphEdgeSelection.HitBoxReferenceCfg
    hitbox_ref = asset.find("MeshGraphEdgeSelection.HitBoxReferenceCfg")
    if isinstance(hitbox_ref, Attribute):
        _add(_attr_to_path(cast("Attribute[Any, Any]", hitbox_ref)))
        if variations:
            return variations

    # Priority 5: Polygon.Path
    polygons_path_attr = asset.find("Polygon.Path")
    if isinstance(polygons_path_attr, Attribute):
        raw_val = polygons_path_attr()
        if raw_val is not None:
            poly_str = str(raw_val)
            poly_path = Path(poly_str.removesuffix("modules")) if poly_str.endswith("modules") else Path(poly_str)
            if poly_path.exists() and poly_path.is_dir():
                for cfg_file in sorted(poly_path.glob("*.cfg")):
                    if "preview" not in cfg_file.name.lower():
                        _add(cfg_file)

    return variations


def resolve_building_ifo_path(asset: Asset) -> Path | None:
    """Resolve the .ifo file (or folder of .ifo files) for a building asset.

    Checks in priority order:
    1. Object.Variations[0].Filename
    2. MeshGraphStyle.AdditionalConfigs[0].ConfigFile
    3. Wall.TileSetCfgFolder / Aqueduct.TileSetCfgFolder
    4. MeshGraphEdgeSelection.HitBoxReferenceCfg
    5. Polygon.Path
    """
    # Priority 1: Object.Variations[0].Filename
    variations = asset.find("Object.Variations")
    if isinstance(variations, ListAttribute) and len(variations) > 0:
        first_variation = variations[0]
        if first_variation is not None:
            filename_attr = first_variation.find("Filename")
            if isinstance(filename_attr, FileNameAttribute) and filename_attr.value is not None:
                ifo_path = Path(str(filename_attr.value).replace(".cfg", ".ifo"))
                if ifo_path.exists():
                    return ifo_path

    # Priority 2: MeshGraphStyle.AdditionalConfigs[0].ConfigFile
    additional_configs = asset.find("MeshGraphStyle.AdditionalConfigs")
    if isinstance(additional_configs, ListAttribute) and len(additional_configs) > 0:
        first_config = additional_configs[0]
        if first_config is not None:
            config_file_attr = first_config.find("ConfigFile")
            if isinstance(config_file_attr, FileNameAttribute):
                config_file_value = config_file_attr()
                if config_file_value is not None:
                    config_path = Path(str(config_file_value).replace(".cfg", ".ifo"))
                    if config_path.exists():
                        return config_path

    # Priority 3: Wall.TileSetCfgFolder / Aqueduct.TileSetCfgFolder
    tileset_folder = asset.find("Wall.TileSetCfgFolder")
    if tileset_folder is None:
        tileset_folder = asset.find("Aqueduct.TileSetCfgFolder")
    if isinstance(tileset_folder, Attribute):
        folder_value = tileset_folder()
        if folder_value is not None:
            folder_path = Path(str(folder_value))
            if folder_path.exists() and folder_path.is_dir():
                return folder_path

    # Priority 4: MeshGraphEdgeSelection.HitBoxReferenceCfg
    hitbox_ref = asset.find("MeshGraphEdgeSelection.HitBoxReferenceCfg")
    if isinstance(hitbox_ref, Attribute):
        hitbox_value = hitbox_ref()
        if hitbox_value is not None:
            ref_path = Path(str(hitbox_value).replace(".cfg", ".ifo"))
            if ref_path.exists():
                return ref_path

    # Priority 5: Polygon.Path
    polygons_path_attr = asset.find("Polygon.Path")
    if not isinstance(polygons_path_attr, Attribute):
        return None

    polygons_path_value = polygons_path_attr()
    if polygons_path_value is None:
        return None

    poly_str = str(polygons_path_value)
    polygons_path = Path(poly_str.removesuffix("modules")) if poly_str.endswith("modules") else Path(poly_str)

    if polygons_path.exists() and polygons_path.is_dir():
        for polygon_file in sorted(polygons_path.glob("*.ifo")):
            return polygon_file

    return None


def parse_ifo_footprint(ifo_path: str | Path) -> BuildingFootprint | None:
    """Parse a single ``.ifo`` file into a :class:`BuildingFootprint`.

    Tries in order:
    1. ``BuildBlocker/Position`` corners (4+ corners; smaller blocker for mines)
    2. ``BoundingBox/Extents`` (``xf``/``zf`` with zero-dimension guard)
    3. Filename ``WxH`` pattern (e.g. ``04x04``)
    """
    path = Path(ifo_path)
    try:
        parser = etree.XMLParser(recover=True)
        ifo_tree = etree.parse(str(path), parser)

        bbox_pos = _read_vec3(ifo_tree.find(".//BoundingBox/Position"))
        bbox_ext = _read_vec3(ifo_tree.find(".//BoundingBox/Extents"))
        # Anno .ifo Extents store half-extents around Position (full height = 2 * yf).
        # Verified during Step 6 against real .rdm mesh bounds; adjust if needed.
        height: float | None = round(bbox_ext[1] * 2.0, 4) if bbox_ext is not None else None

        # Strategy 1: BuildBlocker/Position corners
        corners: list[tuple[float, float]] = []
        for corner_elem in ifo_tree.findall(".//BuildBlocker/Position"):
            xf_elem = corner_elem.find("xf")
            zf_elem = corner_elem.find("zf")
            if xf_elem is not None and xf_elem.text and zf_elem is not None and zf_elem.text:
                corners.append((float(xf_elem.text), float(zf_elem.text)))

        if len(corners) >= 4:
            if len(corners) >= 8:
                b0 = _corner_bounds(corners[0:4])
                b1 = _corner_bounds(corners[4:8])
                bounds = b0 if _diagonal(b1) > _diagonal(b0) + 0.1 else _corner_bounds(corners)
            else:
                bounds = _corner_bounds(corners)

            min_x, max_x, min_z, max_z = bounds
            width = round(max_x - min_x)
            length = round(max_z - min_z)
            center = (
                bbox_pos
                if bbox_pos is not None
                else (round((min_x + max_x) / 2.0, 4), 0.0, round((min_z + max_z) / 2.0, 4))
            )
            return BuildingFootprint(
                width=width, length=length, height=height, center_offset=center, source="build_blocker", ifo_path=path
            )

        # Strategy 2: BoundingBox/Extents
        if bbox_ext is not None:
            width = round(bbox_ext[0])
            length = round(bbox_ext[2])
            if width > 0 and length > 0:
                return BuildingFootprint(
                    width=width,
                    length=length,
                    height=height,
                    center_offset=bbox_pos,
                    source="bounding_box",
                    ifo_path=path,
                )

        # Strategy 3: Filename pattern
        filename_size = get_size_from_pattern(path.name)
        if filename_size is not None:
            return BuildingFootprint(
                width=filename_size[0],
                length=filename_size[1],
                height=height,
                center_offset=bbox_pos,
                source="filename",
                ifo_path=path,
            )

        return None
    except Exception:
        return None


def parse_ifo_folder_footprint(folder_path: Path) -> BuildingFootprint | None:
    """Return the largest :class:`BuildingFootprint` from a folder of ``.ifo`` files."""
    if not folder_path.exists() or not folder_path.is_dir():
        return None

    ifo_files = [f for f in folder_path.glob("*.ifo") if "preview" not in f.name.lower()]
    if not ifo_files:
        return None

    best: BuildingFootprint | None = None
    max_area = 0
    for ifo_file in ifo_files:
        fp = parse_ifo_footprint(ifo_file)
        if fp is not None:
            area = fp.width * fp.length
            if area > max_area:
                max_area = area
                best = fp

    return best


def compute_building_footprint(asset: Asset) -> BuildingFootprint:
    """Compute the full :class:`BuildingFootprint` for any building asset."""
    custom_size = get_custom_size_for_special_buildings(asset)
    ifo_path = resolve_building_ifo_path(asset)
    if custom_size is not None:
        return BuildingFootprint(
            width=custom_size[0],
            length=custom_size[1],
            source="custom",
            ifo_path=ifo_path if ifo_path and ifo_path.is_file() else None,
        )

    if is_modular_infrastructure(asset):
        return BuildingFootprint(
            width=1, length=1, source="modular_default", ifo_path=ifo_path if ifo_path and ifo_path.is_file() else None
        )

    if ifo_path is not None:
        fp = parse_ifo_folder_footprint(ifo_path) if ifo_path.is_dir() else parse_ifo_footprint(ifo_path)
        if fp is not None:
            return fp

    if asset.name:
        name_size = get_size_from_pattern(asset.name)
        if name_size is not None:
            return BuildingFootprint(
                width=name_size[0],
                length=name_size[1],
                source="asset_name",
                ifo_path=ifo_path if ifo_path and ifo_path.is_file() else None,
            )

    return BuildingFootprint(
        width=1, length=1, source="fallback", ifo_path=ifo_path if ifo_path and ifo_path.is_file() else None
    )
