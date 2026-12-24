"""Batch dependency collector and targeted RDA extraction for building models."""

from __future__ import annotations

from typing import TYPE_CHECKING

from assetextractor.conversion.models.cfg_parser import SceneGraph, texture_dds_candidates
from assetextractor.extraction.extract import RDAExtractor

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from assetextractor.extraction.utils import Config


def _iter_scene_texture_paths(scenes: Iterable[SceneGraph]) -> list[str]:
    """Return deduplicated non-empty material texture paths referenced by ``scenes``."""
    paths: set[str] = set()
    for scene in scenes:
        for mesh in scene.meshes:
            for mat in mesh.materials:
                for tex_path in (mat.diffuse_tex, mat.normal_tex, mat.metallic_tex, mat.ao_tex):
                    if tex_path:
                        paths.add(tex_path)
        for decal in scene.decals:
            mat = decal.material
            for tex_path in (mat.diffuse_tex, mat.normal_tex, mat.metallic_tex, mat.ao_tex):
                if tex_path:
                    paths.add(tex_path)
    return sorted(paths)


def collect_scene_dependencies(scenes: Iterable[SceneGraph], cache_path: Path) -> list[str]:
    """Collect all unique missing .rdm and primary/fallback .dds paths referenced by ``scenes``."""
    scene_list = list(scenes)
    needed: set[str] = set()

    for scene in scene_list:
        for mesh in scene.meshes:
            needed.add(mesh.rdm_path)

    for tex_path in _iter_scene_texture_paths(scene_list):
        candidates = texture_dds_candidates(tex_path)
        if any((cache_path / c).exists() for c in candidates):
            continue
        needed.update(candidates)

    return sorted(p for p in needed if not (cache_path / p).exists())


def ensure_scene_dependencies(scenes: Iterable[SceneGraph], config: Config) -> bool:
    """Batch-extract missing .rdm and .dds files using a fast two-pass texture lookup.

    Pass 1 requests all missing ``.rdm`` files plus the primary ``_0.dds`` texture
    candidate (which satisfies nearly all Anno 117 textures).
    Pass 2 only probes fallback ``.dds`` / ``_1.dds`` candidates for textures whose
    primary candidate was not found in Pass 1.
    """
    scene_list = list(scenes)
    cache_path = config.cache_path
    tex_paths = _iter_scene_texture_paths(scene_list)

    # Pass 1: all missing .rdm meshes + primary texture candidate (typically *_0.dds)
    pass1: set[str] = set()
    for scene in scene_list:
        for mesh in scene.meshes:
            if not (cache_path / mesh.rdm_path).exists():
                pass1.add(mesh.rdm_path)

    tex_candidates_map: dict[str, list[str]] = {}
    for tex_path in tex_paths:
        candidates = texture_dds_candidates(tex_path)
        if not candidates or any((cache_path / c).exists() for c in candidates):
            continue
        tex_candidates_map[tex_path] = candidates
        pass1.add(candidates[0])

    extractor = RDAExtractor(config)
    ok = True
    if pass1:
        ok = extractor.extract_paths(sorted(pass1)) and ok

    # Pass 2: only probe remaining fallback candidates if primary candidate is still absent
    pass2: set[str] = set()
    for candidates in tex_candidates_map.values():
        if any((cache_path / c).exists() for c in candidates):
            continue
        for fallback in candidates[1:]:
            if not (cache_path / fallback).exists():
                pass2.add(fallback)

    if pass2:
        ok = extractor.extract_paths(sorted(pass2)) and ok

    return ok
