"""CLI orchestrator for extracting and converting Anno 117 building 3D models to .glb / .obj.

Uses a zero-race 4-stage parallel pipeline:
1. Parse building ``.cfg`` scene graphs concurrently (threads + shared XML cache).
2. Extract missing ``.rdm`` / ``.dds`` files from RDAs sequentially (preserves patch order).
3. Deduplicate and convert all unique ``.rdm`` and ``.dds`` assets concurrently via subprocesses.
4. Assemble and export disjoint per-variation ``.glb`` / ``.obj`` files across processes.

Usage:
    uv run python -m assetextractor.conversion.models.export_models \
        --output results/models \
        --format glb \
        --max-tex-size 1024 \
        --workers 4 \
        [--guids 3174 3402] \
        [--templates Production ResidenceBuilding] \
        [--limit 10] \
        [--no-props] \
        [--first-variation-only] \
        [--json-output results/tables/buildings_en.json]
"""

from __future__ import annotations

import argparse
import gc
import os
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from assetextractor.conversion.models.cfg_parser import SceneGraph, parse_cfg_scene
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
    from lxml import etree


# Variations with >= 400 meshes (e.g. Colosseum, Hippodrome) can consume multiple GB per worker
# during GLB/OBJ serialization, so we cap their concurrency to avoid exhausting system RAM.
_HEAVY_MESH_THRESHOLD = 400
_MAX_HEAVY_WORKERS = 2


def default_worker_count() -> int:
    """Return a conservative default worker count capped for memory safety."""
    return max(1, min(os.cpu_count() or 4, 4))


@dataclass(frozen=True)
class _ExportTask:
    """Picklable per-variation assembly task sent to worker processes."""

    guid: int
    variation_index: int
    stem: str
    scene_graph: SceneGraph
    output_dir: Path
    export_format: ExportFormat


@dataclass
class _WorkerContext:
    """Process-local converters reused across variations."""

    rdm_converter: RdmConverter
    tex_converter: TextureConverter


_worker_ctx: _WorkerContext | None = None


def _init_export_worker(rdm4_bin: Path, texconv_path: Path, cache_path: Path, max_tex_size: int | None) -> None:
    """Initialize process-local converters inside a worker process."""
    global _worker_ctx
    _worker_ctx = _WorkerContext(
        rdm_converter=RdmConverter(rdm4_bin, cache_path),
        tex_converter=TextureConverter(texconv_path, cache_path, max_tex_size=max_tex_size),
    )


def _format_exception(exc: Exception) -> str:
    """Include exception class name so empty exceptions like MemoryError() stay informative."""
    detail = str(exc)
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


def _export_variation_worker(task: _ExportTask) -> tuple[int, int, str, AssemblyResult | None, str | None]:
    """Assemble and export one building variation inside a worker process."""
    if _worker_ctx is None:
        return (task.guid, task.variation_index, task.stem, None, "Worker context not initialized")
    try:
        res = export_assembled_scene(
            task.scene_graph,
            _worker_ctx.rdm_converter,
            _worker_ctx.tex_converter,
            task.output_dir,
            task.stem,
            export_format=task.export_format,
            material_cache=None,
        )
        return (task.guid, task.variation_index, task.stem, res, None)
    except Exception as e:
        return (task.guid, task.variation_index, task.stem, None, _format_exception(e))
    finally:
        gc.collect()


def _collect_unique_assets(work_items: list[tuple[Asset, int, SceneGraph]]) -> tuple[list[str], list[str]]:
    """Collect deduplicated .rdm and material texture paths across all parsed variations."""
    rdms: set[str] = set()
    textures: set[str] = set()
    for _, _, sg in work_items:
        for mesh in sg.meshes:
            rdms.add(mesh.rdm_path)
            for mat in mesh.materials:
                for tex_path in (mat.diffuse_tex, mat.normal_tex, mat.metallic_tex, mat.ao_tex):
                    if tex_path:
                        textures.add(tex_path)
        for decal in sg.decals:
            mat = decal.material
            for tex_path in (mat.diffuse_tex, mat.normal_tex, mat.metallic_tex, mat.ao_tex):
                if tex_path:
                    textures.add(tex_path)
    return sorted(rdms), sorted(textures)


def _parse_work_items(
    raw_items: list[tuple[Asset, int, Path]],
    cache_path: Path,
    *,
    include_props: bool,
    include_decals: bool,
    filedb_reader: Path,
    workers: int,
) -> list[tuple[Asset, int, SceneGraph]]:
    """Parse building variation .cfg files concurrently using a shared XML cache."""
    if not raw_items:
        return []

    xml_cache: dict[Path, etree._Element | None] = {}
    xml_lock = threading.Lock()

    def _parse_one(item: tuple[Asset, int, Path]) -> tuple[Asset, int, SceneGraph]:
        asset, idx, cfg_file = item
        sg = parse_cfg_scene(
            cfg_file,
            cache_path,
            include_props=include_props,
            include_decals=include_decals,
            filedb_reader=filedb_reader,
            xml_cache=xml_cache,
            xml_lock=xml_lock,
        )
        return (asset, idx, sg)

    max_workers = max(1, min(workers, len(raw_items)))
    parsed: list[tuple[Asset, int, SceneGraph]]
    if max_workers == 1:
        parsed = [_parse_one(item) for item in raw_items]
    else:
        parsed = []
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(_parse_one, item) for item in raw_items]
            for fut in as_completed(futures):
                parsed.append(fut.result())

    parsed.sort(key=lambda entry: (entry[0].guid, entry[1]))
    return parsed


def export_building_models(
    assets: AssetCache,
    config: Config,
    output_dir: Path,
    *,
    export_format: ExportFormat = "glb",
    max_tex_size: int | None = 1024,
    include_props: bool = True,
    include_decals: bool = True,
    all_variations: bool = True,
    guids: set[int] | None = None,
    templates: set[str] | None = None,
    limit: int | None = None,
    language: str = "english",
    skip_rda_extract: bool = False,
    workers: int | None = None,
) -> tuple[dict[tuple[int, int], AssemblyResult], dict[str, int]]:
    """Extract dependencies, convert .rdm/.dds assets, and export building variations.

    Returns ``(results_by_guid_and_variation, summary_stats)``.
    """
    t_total_start = time.perf_counter()
    effective_workers = max(1, workers if workers is not None else default_worker_count())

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

    # Resolve all variation .cfg paths before spawning parse threads.
    raw_items: list[tuple[Asset, int, Path]] = []
    skipped_no_cfg = 0
    for asset in selected:
        cfgs = resolve_building_cfg_variations(asset)
        if not cfgs:
            skipped_no_cfg += 1
            continue
        if not all_variations:
            cfgs = cfgs[:1]
        for idx, cfg_file in enumerate(cfgs):
            raw_items.append((asset, idx, cfg_file))

    # Stage 1: Parse all building variation .cfg files into scene graphs (threads + shared XML cache).
    t_parse_start = time.perf_counter()
    work_items = _parse_work_items(
        raw_items,
        config.cache_path,
        include_props=include_props,
        include_decals=include_decals,
        filedb_reader=tools.filedb_reader,
        workers=effective_workers,
    )
    t_parse = time.perf_counter() - t_parse_start

    print(
        f"Parsed {len(work_items)} model variation(s) across {len(selected)} building(s) "
        f"({skipped_no_cfg} without .cfg) in {t_parse:.2f}s [workers={effective_workers}]."
    )

    # Stage 2: Batch-extract all missing .rdm and .dds dependencies from RDAs sequentially (preserves patch order).
    t_extract_start = time.perf_counter()
    if not skip_rda_extract and work_items:
        ensure_scene_dependencies([sg for _, _, sg in work_items], config)
    t_extract = time.perf_counter() - t_extract_start

    # Stage 3: Deduplicate and convert all unique .rdm and .dds files concurrently via subprocesses.
    t_convert_start = time.perf_counter()
    unique_rdms, unique_textures = _collect_unique_assets(work_items)
    rdm_converter = RdmConverter(tools.rdm4_bin, config.cache_path)
    tex_converter = TextureConverter(tools.texconv, config.cache_path, max_tex_size=max_tex_size)
    if unique_rdms:
        rdm_converter.convert_many(unique_rdms, workers=effective_workers)
    if unique_textures:
        tex_converter.decode_many(unique_textures, workers=effective_workers)
    t_convert = time.perf_counter() - t_convert_start
    print(
        f"Prepared {len(unique_rdms)} unique .rdm mesh(es) and {len(unique_textures)} texture ref(s) "
        f"in {t_convert:.2f}s."
    )

    # Stage 4: Assemble and export disjoint per-variation outputs (inline fast path for 1 item / 1 worker).
    t_assemble_start = time.perf_counter()
    tasks = [
        _ExportTask(
            guid=asset.guid,
            variation_index=idx,
            stem=model_stem_for_variation(asset, idx),
            scene_graph=sg,
            output_dir=output_dir,
            export_format=export_format,
        )
        for asset, idx, sg in work_items
    ]

    results: dict[tuple[int, int], AssemblyResult] = {}
    stats = {"exported": 0, "failed": 0, "skipped_no_cfg": skipped_no_cfg}
    total = len(tasks)

    def _record(pos: int, guid: int, idx: int, stem: str, res: AssemblyResult | None, err: str | None) -> None:
        if err is not None:
            stats["failed"] += 1
            print(f"  [{pos}/{total}] [ERROR] {stem}: {err}")
            return
        if res is None:
            stats["failed"] += 1
            print(f"  [{pos}/{total}] [ERROR] {stem}: No result returned")
            return
        results[(guid, idx)] = res
        if res.mesh_count > 0:
            stats["exported"] += 1
            print(f"  [{pos}/{total}] [OK] {stem} ({res.mesh_count} meshes, {res.skipped_meshes} skipped)")
        else:
            stats["failed"] += 1
            print(f"  [{pos}/{total}] [EMPTY] {stem} ({res.skipped_meshes} skipped)")

    if effective_workers == 1 or total <= 1:
        for pos, task in enumerate(tasks, start=1):
            try:
                res = export_assembled_scene(
                    task.scene_graph,
                    rdm_converter,
                    tex_converter,
                    task.output_dir,
                    task.stem,
                    export_format=task.export_format,
                    material_cache=None,
                )
                _record(pos, task.guid, task.variation_index, task.stem, res, None)
            except Exception as e:
                _record(pos, task.guid, task.variation_index, task.stem, None, _format_exception(e))
            finally:
                gc.collect()
    else:
        normal_tasks = [t for t in tasks if len(t.scene_graph.meshes) < _HEAVY_MESH_THRESHOLD]
        heavy_tasks = [t for t in tasks if len(t.scene_graph.meshes) >= _HEAVY_MESH_THRESHOLD]
        pos = 0

        if normal_tasks:
            pool_size = min(effective_workers, len(normal_tasks))
            with ProcessPoolExecutor(
                max_workers=pool_size,
                initializer=_init_export_worker,
                initargs=(tools.rdm4_bin, tools.texconv, config.cache_path, max_tex_size),
            ) as pool:
                futures = [pool.submit(_export_variation_worker, task) for task in normal_tasks]
                for fut in as_completed(futures):
                    pos += 1
                    guid, idx, stem, res, err = fut.result()
                    _record(pos, guid, idx, stem, res, err)

        if heavy_tasks:
            heavy_pool_size = min(effective_workers, _MAX_HEAVY_WORKERS, len(heavy_tasks))
            if heavy_pool_size == 1:
                for task in heavy_tasks:
                    pos += 1
                    try:
                        res = export_assembled_scene(
                            task.scene_graph,
                            rdm_converter,
                            tex_converter,
                            task.output_dir,
                            task.stem,
                            export_format=task.export_format,
                            material_cache=None,
                        )
                        _record(pos, task.guid, task.variation_index, task.stem, res, None)
                    except Exception as e:
                        _record(pos, task.guid, task.variation_index, task.stem, None, _format_exception(e))
                    finally:
                        gc.collect()
            else:
                with ProcessPoolExecutor(
                    max_workers=heavy_pool_size,
                    initializer=_init_export_worker,
                    initargs=(tools.rdm4_bin, tools.texconv, config.cache_path, max_tex_size),
                ) as pool:
                    futures = [pool.submit(_export_variation_worker, task) for task in heavy_tasks]
                    for fut in as_completed(futures):
                        pos += 1
                        guid, idx, stem, res, err = fut.result()
                        _record(pos, guid, idx, stem, res, err)

    t_assemble = time.perf_counter() - t_assemble_start
    t_total = time.perf_counter() - t_total_start
    print(
        f"Timing: parse={t_parse:.2f}s, extract={t_extract:.2f}s, "
        f"convert={t_convert:.2f}s, assemble={t_assemble:.2f}s, total={t_total:.2f}s"
    )

    sorted_results = {key: results[key] for key in sorted(results.keys())}
    return sorted_results, stats


def main() -> None:
    """CLI entry point for building 3D model extraction and web export."""
    default_workers = default_worker_count()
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
    parser.add_argument(
        "--workers",
        type=int,
        default=default_workers,
        help=f"Parallel worker count (1 disables parallelism, default: {default_workers}).",
    )
    parser.add_argument("--guids", type=int, nargs="*", default=None, help="Optional subset of building GUIDs.")
    parser.add_argument("--templates", type=str, nargs="*", default=None, help="Optional template name filter.")
    parser.add_argument("--limit", type=int, default=None, help="Optional max number of buildings to export.")
    parser.add_argument("--no-props", action="store_true", help="Exclude prop sub-.cfg/.prp meshes.")
    parser.add_argument("--no-decals", action="store_true", help="Exclude terrain ground placement decals.")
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
            include_decals=not args.no_decals,
            all_variations=not args.first_variation_only,
            guids=set(args.guids) if args.guids else None,
            templates=set(args.templates) if args.templates else None,
            limit=args.limit,
            language=args.language,
            skip_rda_extract=args.skip_rda_extract,
            workers=args.workers,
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
