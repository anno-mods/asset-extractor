"""Assemble converted .rdm meshes, .cfg transforms, and PBR materials into .glb / .obj."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

import numpy as np
import trimesh
from pygltflib import GLTF2  # type: ignore[import-untyped]
from trimesh.visual import TextureVisuals
from trimesh.visual.material import PBRMaterial

if TYPE_CHECKING:
    import threading
    from pathlib import Path

    from assetextractor.conversion.models.cfg_parser import MaterialDef, SceneGraph
    from assetextractor.conversion.models.rdm_converter import RdmConverter
    from assetextractor.conversion.models.texture_converter import TextureConverter

ExportFormat = Literal["glb", "obj", "both"]


@dataclass(frozen=True)
class AssemblyResult:
    """Export output metadata for a single building variation."""

    cfg_path: str
    glb_path: Path | None
    obj_path: Path | None
    mesh_count: int
    skipped_meshes: int
    bounds_min: tuple[float, float, float] | None
    bounds_max: tuple[float, float, float] | None


def _read_primitive_material_indices(glb_path: Path) -> list[int | None]:
    """Read glTF primitive material indices in mesh-primitive order.

    ``rdm4-bin`` emits primitives whose material indices are not necessarily
    sequential (e.g. ``[0, 2, 3, 1, 4]``). Reading them directly from GLTF2
    preserves exact correspondence with the ``<Materials><Config>`` list.
    """
    try:
        gltf: Any = GLTF2().load(str(glb_path))  # type: ignore[no-untyped-call]
    except Exception:
        return []
    if gltf is None:
        return []
    indices: list[int | None] = []
    for mesh in cast("list[Any]", gltf.meshes or []):
        for prim in cast("list[Any]", mesh.primitives or []):
            indices.append(cast("int | None", prim.material))
    return indices


def _build_pbr_material(mat_def: MaterialDef, tex_converter: TextureConverter) -> PBRMaterial:
    """Create a glTF 2.0 compatible ``trimesh`` PBRMaterial from an Anno 117 MaterialDef."""
    base_img, normal_img, orm_img = tex_converter.build_pbr_images(mat_def)

    r, g, b, a = mat_def.diffuse_color
    base_factor = np.array(
        [
            int(np.clip(r, 0.0, 1.0) * 255),
            int(np.clip(g, 0.0, 1.0) * 255),
            int(np.clip(b, 0.0, 1.0) * 255),
            int(np.clip(a, 0.0, 1.0) * 255),
        ],
        dtype=np.uint8,
    )

    roughness_factor = 1.0 if orm_img is not None else float(np.clip(1.0 - mat_def.glossiness_factor, 0.05, 1.0))
    metallic_factor = 1.0 if orm_img is not None else float(np.clip(mat_def.metallic_factor, 0.0, 1.0))

    return PBRMaterial(
        name=mat_def.name,
        baseColorFactor=base_factor,
        baseColorTexture=base_img,
        normalTexture=normal_img,
        metallicRoughnessTexture=orm_img,
        occlusionTexture=orm_img,
        metallicFactor=metallic_factor,
        roughnessFactor=roughness_factor,
        alphaMode=mat_def.alpha_mode,
        doubleSided=mat_def.double_sided,
    )


def _apply_material_to_mesh(mesh: trimesh.Trimesh, material: PBRMaterial) -> trimesh.Trimesh:
    """Attach a PBRMaterial to a mesh while preserving existing UV coordinates."""
    uv: Any = None
    if isinstance(mesh.visual, TextureVisuals) and mesh.visual.uv is not None:  # type: ignore[reportUnknownMemberType]
        uv = np.array(mesh.visual.uv, copy=True)  # type: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    mesh.visual = TextureVisuals(uv=uv, material=material)
    return mesh


def assemble_scene(
    scene_graph: SceneGraph,
    rdm_converter: RdmConverter,
    tex_converter: TextureConverter,
    *,
    material_cache: dict[MaterialDef, PBRMaterial] | None = None,
    material_lock: threading.Lock | None = None,
) -> tuple[trimesh.Scene, int, int]:
    """Assemble a parsed :class:`SceneGraph` into a single Y-up ``trimesh.Scene``.

    Returns ``(scene, added_mesh_count, skipped_mesh_count)``.
    """
    output = trimesh.Scene()
    local_mat_cache: dict[MaterialDef, PBRMaterial] = material_cache if material_cache is not None else {}
    added = 0
    skipped = 0

    def _get_or_build_material(mat_def: MaterialDef) -> PBRMaterial:
        if material_lock is None:
            pbr = local_mat_cache.get(mat_def)
            if pbr is None:
                pbr = _build_pbr_material(mat_def, tex_converter)
                local_mat_cache[mat_def] = pbr
            return pbr

        with material_lock:
            pbr = local_mat_cache.get(mat_def)
        if pbr is not None:
            return pbr
        built = _build_pbr_material(mat_def, tex_converter)
        with material_lock:
            existing = local_mat_cache.get(mat_def)
            if existing is not None:
                return existing
            local_mat_cache[mat_def] = built
            return built

    for node_idx, mesh_node in enumerate(scene_graph.meshes):
        glb_path = rdm_converter.convert(mesh_node.rdm_path)
        if glb_path is None or not glb_path.exists():
            skipped += 1
            continue

        try:
            loaded = cast("Any", trimesh.load(str(glb_path), force="scene", process=False))  # type: ignore[reportUnknownMemberType]
        except Exception:
            skipped += 1
            continue

        if not isinstance(loaded, trimesh.Scene) or len(loaded.geometry) == 0:  # type: ignore[reportUnknownArgumentType, reportUnknownMemberType]
            skipped += 1
            continue

        prim_mat_indices = _read_primitive_material_indices(glb_path)
        # Preserve node transforms embedded in the .rdm glTF (usually identity).
        node_names = list(loaded.graph.nodes_geometry)

        for prim_idx, node_name in enumerate(node_names):
            internal_tf, geom_name = loaded.graph.get(node_name)
            base_geom: Any = loaded.geometry.get(geom_name)  # type: ignore[reportUnknownMemberType]
            if not isinstance(base_geom, trimesh.Trimesh) or len(base_geom.vertices) == 0:
                continue

            geom = base_geom.copy()
            mat_slot: int | None = prim_mat_indices[prim_idx] if prim_idx < len(prim_mat_indices) else prim_idx
            if mat_slot is not None and 0 <= mat_slot < len(mesh_node.materials):
                mat_def = mesh_node.materials[mat_slot]
                _apply_material_to_mesh(geom, _get_or_build_material(mat_def))

            # Verified 1:1 against food_bakery.cfg <AABBMin>/<AABBMax> vs rdm4-bin GLB bounds:
            # CFG [-1.5925, -0.1776, -1.8979]..[1.7963, 1.0961, 2.0963]
            # GLB [-1.5928, -0.1776, -1.8975]..[1.7959, 1.0957, 2.0957]
            # No X-axis mirroring or unit scaling is required.
            final_tf = mesh_node.transform @ np.asarray(internal_tf, dtype=np.float64)
            unique_name = f"{mesh_node.name}_{node_idx}_{prim_idx}"
            output.add_geometry(geom, node_name=unique_name, geom_name=unique_name, transform=final_tf)  # type: ignore[reportUnknownMemberType]
            added += 1

    return output, added, skipped


def export_assembled_scene(
    scene_graph: SceneGraph,
    rdm_converter: RdmConverter,
    tex_converter: TextureConverter,
    output_dir: Path,
    stem: str,
    *,
    export_format: ExportFormat = "glb",
    material_cache: dict[MaterialDef, PBRMaterial] | None = None,
    material_lock: threading.Lock | None = None,
) -> AssemblyResult:
    """Assemble and export a single building variation to ``.glb``, ``.obj``, or both."""
    scene, added, skipped = assemble_scene(
        scene_graph, rdm_converter, tex_converter, material_cache=material_cache, material_lock=material_lock
    )

    if added == 0:
        return AssemblyResult(
            cfg_path=scene_graph.cfg_path,
            glb_path=None,
            obj_path=None,
            mesh_count=0,
            skipped_meshes=skipped,
            bounds_min=None,
            bounds_max=None,
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    glb_path: Path | None = None
    obj_path: Path | None = None

    if export_format in ("glb", "both"):
        glb_path = output_dir / f"{stem}.glb"
        glb_bytes: Any = scene.export(file_type="glb")  # type: ignore[reportUnknownMemberType]
        if isinstance(glb_bytes, (bytes, bytearray)):
            glb_path.write_bytes(bytes(glb_bytes))
        else:
            raise RuntimeError(
                f"Expected bytes when exporting GLB for {stem}, got {type(cast('object', glb_bytes)).__name__}"
            )

    if export_format in ("obj", "both"):
        obj_dir = output_dir / stem
        obj_dir.mkdir(parents=True, exist_ok=True)
        obj_path = obj_dir / f"{stem}.obj"
        scene.export(file_obj=str(obj_path), file_type="obj")  # type: ignore[reportUnknownMemberType]

    bounds = scene.bounds
    bounds_min: tuple[float, float, float] | None = None
    bounds_max: tuple[float, float, float] | None = None
    if bounds is not None and np.all(np.isfinite(bounds)):
        bounds_min = (float(bounds[0, 0]), float(bounds[0, 1]), float(bounds[0, 2]))
        bounds_max = (float(bounds[1, 0]), float(bounds[1, 1]), float(bounds[1, 2]))

    return AssemblyResult(
        cfg_path=scene_graph.cfg_path,
        glb_path=glb_path,
        obj_path=obj_path,
        mesh_count=added,
        skipped_meshes=skipped,
        bounds_min=bounds_min,
        bounds_max=bounds_max,
    )
