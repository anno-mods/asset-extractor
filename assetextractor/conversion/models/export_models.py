"""CLI orchestrator for extracting and converting Anno 117 building 3D models to .glb / .obj.

Usage:
    uv run python -m assetextractor.conversion.models.export_models \
        --output results/models \
        --format glb \
        --max-tex-size 1024 \
        [--guids 3174 3402] \
        [--templates Production ResidenceBuilding] \
        [--limit 10] \
        [--no-props] \
        [--first-variation-only] \
        [--json-output results/tables/buildings_en.json]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from assetextractor.conversion.models.cfg_parser import MaterialDef, SceneGraph, parse_cfg_scene
from assetextractor.conversion.models.dependency_resolver import ensure_scene_dependencies
from assetextractor.conversion.models.gltf_assembler import AssemblyResult, ExportFormat, export_assembled_scene
from assetextractor.conversion.models.rdm_converter import RdmConverter
from assetextractor.conversion.models.setup_tools import resolve_tool_paths
from assetextractor.conversion.models.texture_converter import TextureConverter
from assetextractor.conversion.statistics.building_extractor import BuildingExtractor, model_stem_for_variation
from assetextractor.extraction.utils import Config
from assetextractor.parsing.core.assets import Asset, AssetCache
from assetextractor.parsing.core.building_size import resolve_building_cfg_variations

if TYPE_CHECKING:
    from trimesh.visual.material import PBRMaterial


def export_building_models(
    assets: AssetCache,
    config: Config,
    output_dir: Path,
    *,
    export_format: ExportFormat = "glb",
    max_tex_size: int | None = 1024,
    include_props: bool = True,
    all_variations: bool = True,
    guids: set[int] | None = None,
    templates: set[str] | None = None,
    limit: int | None = None,
    language: str = "english",
    skip_rda_extract: bool = False,
) -> tuple[dict[tuple[int, int], AssemblyResult], dict[str, int]]:
    """Extract dependencies, convert .rdm/.dds assets, and export building variations.

    Returns ``(results_by_guid_and_variation, summary_stats)``.
    """
    tools = resolve_tool_paths(config)
    extractor = BuildingExtractor(assets, language=language)
    all_buildings = extractor.extract_all()

    selected: list[Asset] = []
    for guid, asset in all_buildings.items():
        if guids is not None and guid not in guids:
            continue
        if templates is not None and asset.template.name not in templates:
            continue
        selected.append(asset)
        if limit is not None and len(selected) >= limit:
            break

    # If caller explicitly passed GUIDs not in player-buildable set, include them directly.
    if guids is not None:
        present = {a.guid for a in selected}
        for guid in sorted(guids - present):
            fallback = assets.get(guid)
            if fallback is not None:
                selected.append(fallback)

    # Pass 1: Parse all building variation .cfg files into scene graphs.
    work_items: list[tuple[Asset, int, SceneGraph]] = []
    skipped_no_cfg = 0
    for asset in selected:
        cfgs = resolve_building_cfg_variations(asset)
        if not cfgs:
            skipped_no_cfg += 1
            continue
        if not all_variations:
            cfgs = cfgs[:1]
        for idx, cfg_file in enumerate(cfgs):
            scene_graph = parse_cfg_scene(
                cfg_file, config.cache_path, include_props=include_props, filedb_reader=tools.filedb_reader
            )
            work_items.append((asset, idx, scene_graph))

    print(
        f"Parsed {len(work_items)} model variation(s) across {len(selected)} building(s) "
        f"({skipped_no_cfg} without .cfg)."
    )

    # Pass 2: Batch-extract all missing .rdm and .dds dependencies from RDAs in one pass.
    if not skip_rda_extract and work_items:
        ensure_scene_dependencies([sg for _, _, sg in work_items], config)

    # Pass 3: Convert & assemble all variations with shared caches.
    rdm_converter = RdmConverter(tools.rdm4_bin, config.cache_path)
    tex_converter = TextureConverter(tools.texconv, config.cache_path, max_tex_size=max_tex_size)
    material_cache: dict[MaterialDef, PBRMaterial] = {}

    results: dict[tuple[int, int], AssemblyResult] = {}
    stats = {"exported": 0, "failed": 0, "skipped_no_cfg": skipped_no_cfg}

    for pos, (asset, idx, sg) in enumerate(work_items, start=1):
        stem = model_stem_for_variation(asset, idx)
        res = export_assembled_scene(
            sg,
            rdm_converter,
            tex_converter,
            output_dir,
            stem,
            export_format=export_format,
            material_cache=material_cache,
        )
        results[(asset.guid, idx)] = res
        if res.mesh_count > 0:
            stats["exported"] += 1
            print(f"  [{pos}/{len(work_items)}] [OK] {stem} ({res.mesh_count} meshes, {res.skipped_meshes} skipped)")
        else:
            stats["failed"] += 1
            print(f"  [{pos}/{len(work_items)}] [EMPTY] {stem} ({res.skipped_meshes} skipped)")

    return results, stats


def main() -> None:
    """CLI entry point for building 3D model extraction and web export."""
    parser = argparse.ArgumentParser(description="Extract and convert Anno 117 building models to .glb / .obj.")
    parser.add_argument("--config", type=Path, default=Path("config.json"), help="Path to config.json.")
    parser.add_argument("--output", type=Path, default=None, help="Output directory (defaults to config.models_dir).")
    parser.add_argument(
        "--format", choices=("glb", "obj", "both"), default="glb", help="Output 3D format (default: glb)."
    )
    parser.add_argument(
        "--max-tex-size",
        type=int,
        default=1024,
        help="Maximum texture dimension in pixels (0 to disable resizing, default: 1024).",
    )
    parser.add_argument("--guids", type=int, nargs="*", default=None, help="Optional subset of building GUIDs.")
    parser.add_argument("--templates", type=str, nargs="*", default=None, help="Optional template name filter.")
    parser.add_argument("--limit", type=int, default=None, help="Optional max number of buildings to export.")
    parser.add_argument("--no-props", action="store_true", help="Exclude prop sub-.cfg/.prp meshes.")
    parser.add_argument("--first-variation-only", action="store_true", help="Export only variation 0 per building.")
    parser.add_argument("--skip-rda-extract", action="store_true", help="Use only files already in .cache.")
    parser.add_argument("--language", type=str, default="english", help="Localization language (default: english).")
    parser.add_argument("--json-output", type=Path, default=None, help="Optionally write buildings JSON too.")
    args = parser.parse_args()

    try:
        config = Config.from_json(args.config)
        output_dir = args.output or config.models_dir or Path("results/models")
        max_tex = args.max_tex_size if args.max_tex_size and args.max_tex_size > 0 else None

        cache = AssetCache.load(config)
        _, stats = export_building_models(
            cache,
            config,
            output_dir,
            export_format=args.format,
            max_tex_size=max_tex,
            include_props=not args.no_props,
            all_variations=not args.first_variation_only,
            guids=set(args.guids) if args.guids else None,
            templates=set(args.templates) if args.templates else None,
            limit=args.limit,
            language=args.language,
            skip_rda_extract=args.skip_rda_extract,
        )
        print(f"\nModel export summary: {stats}")

        if args.json_output is not None:
            json_fmt = "obj" if args.format == "obj" else "glb"
            BuildingExtractor(cache, language=args.language).save_to_json(
                args.json_output, model_base_path=output_dir.name, model_format=json_fmt
            )
    except Exception as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
