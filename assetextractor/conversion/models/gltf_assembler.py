"""Assemble converted .rdm meshes, .cfg transforms, and PBR materials into .glb / .obj."""

from __future__ import annotations

import re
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

    from numpy.typing import NDArray

    from assetextractor.conversion.models.cfg_parser import DecalNode, MaterialDef, SceneGraph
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


_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_material_name(name: str) -> str:
    """Sanitize a material name so it is safe as a Windows/POSIX texture filename in OBJ export."""
    cleaned = _INVALID_FILENAME_CHARS_RE.sub("_", name).strip().strip(".")
    return cleaned or "material"


def _build_pbr_material(
    mat_def: MaterialDef, tex_converter: TextureConverter, *, safe_name: str | None = None
) -> PBRMaterial:
    """Create a glTF 2.0 compatible ``trimesh`` PBRMaterial from an Anno 117 MaterialDef."""
    base_img, normal_img, orm_img, effective_alpha = tex_converter.build_pbr_data(mat_def)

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
    alpha_cutoff: float | None = None
    if effective_alpha == "MASK":
        alpha_cutoff = mat_def.alpha_cutoff if mat_def.alpha_cutoff is not None else 0.5

    double_sided = mat_def.double_sided or (effective_alpha == "MASK" and mat_def.shader_id in ("4", "5", "23"))

    return PBRMaterial(
        name=safe_name if safe_name is not None else sanitize_material_name(mat_def.name),
        baseColorFactor=base_factor,
        baseColorTexture=base_img,
        normalTexture=normal_img,
        metallicRoughnessTexture=orm_img,
        occlusionTexture=orm_img,
        metallicFactor=metallic_factor,
        roughnessFactor=roughness_factor,
        alphaMode=effective_alpha,
        alphaCutoff=alpha_cutoff,
        doubleSided=double_sided,
    )


def _build_decal_mesh(decal: DecalNode, material: PBRMaterial) -> trimesh.Trimesh:
    """Create a +Y-up terrain ground decal quad with verified Anno 117 UV orientation.

    Verified against ``residence_tier02_estate01.cfg``:
    - ``-X, -Z`` (well corner) -> ``(u0, v0)`` bottom-left
    - ``-X, +Z`` (main upper wing) -> ``(u0, v1)`` top-left
    - ``+X, +Z`` (cypress garden) -> ``(u1, v1)`` top-right
    - ``+X, -Z`` (lower wing) -> ``(u1, v0)`` bottom-right
    """
    ex, ez = decal.extents_xz
    u0, v0, u1, v1 = decal.tex_coords
    y = -0.002  # Tiny drop below y=0.0 to avoid coplanar z-fighting with floor meshes.

    vertices = np.array([[-ex, y, -ez], [-ex, y, ez], [ex, y, ez], [ex, y, -ez]], dtype=np.float64)
    faces = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int64)
    normals = np.array([[0.0, 1.0, 0.0]] * 4, dtype=np.float64)
    uvs = np.array([[u0, v0], [u0, v1], [u1, v1], [u1, v0]], dtype=np.float64)

    mesh = trimesh.Trimesh(vertices=vertices, faces=faces, vertex_normals=normals, process=False)
    mesh.visual = TextureVisuals(uv=uvs, material=material)
    return mesh


def _ensure_vertex_normals(mesh: trimesh.Trimesh) -> None:
    """Populate unitized area-weighted vertex normals in pure NumPy when missing.

    ``trimesh`` falls back to a slow loop and logs ``scipy`` tracebacks when
    ``vertex_normals`` is absent from ``mesh._cache``. Computing them via
    vectorized NumPy avoids both the missing-dependency warnings and the
    performance penalty while preserving author-baked normals when present.
    """
    cache_dict: dict[str, Any] = mesh._cache.cache  # type: ignore[reportUnknownMemberType]
    if "vertex_normals" in cache_dict:
        return

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(verts) == 0 or len(faces) == 0:
        return

    v0 = verts[faces[:, 0]]
    v1 = verts[faces[:, 1]]
    v2 = verts[faces[:, 2]]
    face_normals = np.cross(v1 - v0, v2 - v0)

    accum = np.zeros_like(verts)
    np.add.at(accum, faces[:, 0], face_normals)
    np.add.at(accum, faces[:, 1], face_normals)
    np.add.at(accum, faces[:, 2], face_normals)

    norms = np.linalg.norm(accum, axis=1, keepdims=True)
    safe_norms = np.where(norms > 1e-12, norms, 1.0)
    unit_normals = np.where(norms > 1e-12, accum / safe_norms, np.array([0.0, 1.0, 0.0]))
    mesh.vertex_normals = unit_normals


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
    used_mat_names: dict[str, int] = {}
    loaded_glb_cache: dict[Path, tuple[trimesh.Scene, list[int | None]] | None] = {}
    shared_geoms: dict[tuple[Path, int, MaterialDef | None], str] = {}
    added = 0
    skipped = 0

    def _unique_material_name(raw_name: str) -> str:
        base = sanitize_material_name(raw_name)
        count = used_mat_names.get(base, 0)
        used_mat_names[base] = count + 1
        return base if count == 0 else f"{base}_{count}"

    def _get_or_build_material(mat_def: MaterialDef) -> PBRMaterial:
        if material_lock is None:
            pbr = local_mat_cache.get(mat_def)
            if pbr is None:
                pbr = _build_pbr_material(mat_def, tex_converter, safe_name=_unique_material_name(mat_def.name))
                local_mat_cache[mat_def] = pbr
            return pbr

        with material_lock:
            pbr = local_mat_cache.get(mat_def)
        if pbr is not None:
            return pbr
        built = _build_pbr_material(mat_def, tex_converter, safe_name=_unique_material_name(mat_def.name))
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

        cached_entry = loaded_glb_cache.get(glb_path)
        if glb_path not in loaded_glb_cache:
            try:
                loaded_obj = cast("Any", trimesh.load(str(glb_path), force="scene", process=False))  # type: ignore[reportUnknownMemberType]
            except Exception:
                loaded_glb_cache[glb_path] = None
                skipped += 1
                continue

            if not isinstance(loaded_obj, trimesh.Scene) or len(loaded_obj.geometry) == 0:  # type: ignore[reportUnknownArgumentType, reportUnknownMemberType]
                loaded_glb_cache[glb_path] = None
                skipped += 1
                continue

            cached_entry = (loaded_obj, _read_primitive_material_indices(glb_path))
            loaded_glb_cache[glb_path] = cached_entry

        if cached_entry is None:
            skipped += 1
            continue

        loaded, prim_mat_indices = cached_entry
        # Preserve node transforms embedded in the .rdm glTF (usually identity).
        node_names = list(loaded.graph.nodes_geometry)

        for prim_idx, node_name in enumerate(node_names):
            internal_tf, geom_name = loaded.graph.get(node_name)
            base_geom: Any = loaded.geometry.get(geom_name)  # type: ignore[reportUnknownMemberType]
            if not isinstance(base_geom, trimesh.Trimesh) or len(base_geom.vertices) == 0:
                continue

            mat_slot: int | None = prim_mat_indices[prim_idx] if prim_idx < len(prim_mat_indices) else prim_idx
            mat_def: MaterialDef | None = (
                mesh_node.materials[mat_slot]
                if mat_slot is not None and 0 <= mat_slot < len(mesh_node.materials)
                else None
            )

            # Verified 1:1 against food_bakery.cfg <AABBMin>/<AABBMax> vs rdm4-bin GLB bounds:
            # CFG [-1.5925, -0.1776, -1.8979]..[1.7963, 1.0961, 2.0963]
            # GLB [-1.5928, -0.1776, -1.8975]..[1.7959, 1.0957, 2.0957]
            # No X-axis mirroring or unit scaling is required.
            final_tf = mesh_node.transform @ np.asarray(internal_tf, dtype=np.float64)
            unique_node = f"{mesh_node.name}_{node_idx}_{prim_idx}"
            geom_key = (glb_path, prim_idx, mat_def)
            shared_geom_name = shared_geoms.get(geom_key)

            if shared_geom_name is not None:
                # Instance existing geometry without copying vertex/normal/UV buffers.
                output.graph.update(  # type: ignore[reportUnknownMemberType]
                    frame_to=unique_node, frame_from=output.graph.base_frame, matrix=final_tf, geometry=shared_geom_name
                )
            else:
                # include_cache=True preserves author-baked vertex_normals from rdm4-bin
                # so trimesh doesn't wipe them and fall back to slow scipy normal recomputation.
                geom = base_geom.copy(include_cache=True)
                _ensure_vertex_normals(geom)
                if mat_def is not None:
                    _apply_material_to_mesh(geom, _get_or_build_material(mat_def))
                shared_geom_name = f"{glb_path.stem}_{prim_idx}_{len(shared_geoms)}"
                shared_geoms[geom_key] = shared_geom_name
                output.add_geometry(geom, node_name=unique_node, geom_name=shared_geom_name, transform=final_tf)  # type: ignore[reportUnknownMemberType]
            added += 1

    for decal_idx, decal in enumerate(scene_graph.decals):
        mat = _get_or_build_material(decal.material)
        decal_mesh = _build_decal_mesh(decal, mat)
        unique_name = f"{decal.name}_decal_{decal_idx}"
        output.add_geometry(decal_mesh, node_name=unique_name, geom_name=unique_name, transform=decal.transform)  # type: ignore[reportUnknownMemberType]
        added += 1

    return output, added, skipped


def _export_scene_to_obj(scene: trimesh.Scene, obj_path: Path) -> None:
    """Stream a ``trimesh.Scene`` to Wavefront ``.obj`` + ``material.mtl`` without copying PIL textures.

    ``trimesh``'s built-in ``export_obj`` calls ``scene.dump()``, which deep-copies every
    node's ``PBRMaterial`` and uncompressed ``PIL.Image`` textures into memory at once.
    On large monuments (1,000-3,300+ nodes) that explodes to >40 GB RAM. Streaming one
    instance at a time keeps memory usage flat and writes each material texture once.
    """
    materials: dict[str, PBRMaterial] = {}
    v_offset = 1
    vt_offset = 1
    vn_offset = 1

    with obj_path.open("w", encoding="utf-8", newline="\n") as obj_f:
        obj_f.write("# Exported by asset-extractor\n")
        obj_f.write("mtllib material.mtl\n")

        for node_name in scene.graph.nodes_geometry:
            transform, geom_name = scene.graph[node_name]
            geom: Any = scene.geometry.get(geom_name)  # type: ignore[reportUnknownMemberType]
            if not isinstance(geom, trimesh.Trimesh) or len(geom.vertices) == 0 or len(geom.faces) == 0:
                continue

            tf = np.asarray(transform, dtype=np.float64)
            rot = tf[:3, :3]
            trans = tf[:3, 3]
            verts: NDArray[np.float64] = np.asarray(geom.vertices, dtype=np.float64) @ rot.T + trans

            # Transform cached vertex normals without triggering trimesh/scipy recomputation.
            cache_dict: dict[str, Any] = geom._cache.cache  # type: ignore[reportUnknownMemberType]
            raw_normals = cache_dict.get("vertex_normals")
            normals: NDArray[np.float64] | None = None
            if raw_normals is not None and len(raw_normals) == len(verts):
                try:
                    normal_mat = np.linalg.inv(rot).T
                except np.linalg.LinAlgError:
                    normal_mat = rot
                transformed_n = np.asarray(raw_normals, dtype=np.float64) @ normal_mat.T
                norms = np.linalg.norm(transformed_n, axis=1, keepdims=True)
                safe_norms = np.where(norms > 1e-12, norms, 1.0)
                normals = np.where(norms > 1e-12, transformed_n / safe_norms, np.array([0.0, 1.0, 0.0]))

            uvs: NDArray[np.float64] | None = None
            mat: PBRMaterial | None = None
            if isinstance(geom.visual, TextureVisuals):
                if geom.visual.uv is not None and len(geom.visual.uv) == len(verts):  # type: ignore[reportUnknownMemberType]
                    uvs = np.asarray(geom.visual.uv, dtype=np.float64)  # type: ignore[reportUnknownMemberType, reportUnknownArgumentType]
                raw_mat: Any = geom.visual.material  # type: ignore[reportUnknownMemberType]
                if isinstance(raw_mat, PBRMaterial):
                    mat = raw_mat

            faces = np.asarray(geom.faces, dtype=np.int64)
            if float(np.linalg.det(rot)) < 0.0:
                faces = faces[:, [0, 2, 1]]

            obj_f.write(f"o {node_name}\n")
            if mat is not None:
                mat_any = cast("Any", mat)
                mat_name = sanitize_material_name(str(mat_any.name or "material"))
                materials.setdefault(mat_name, mat)
                obj_f.write(f"usemtl {mat_name}\n")

            obj_f.writelines(f"v {vx:.6f} {vy:.6f} {vz:.6f}\n" for vx, vy, vz in verts)
            if uvs is not None:
                obj_f.writelines(f"vt {tu:.6f} {tv:.6f}\n" for tu, tv in uvs)
            if normals is not None:
                obj_f.writelines(f"vn {nx:.6f} {ny:.6f} {nz:.6f}\n" for nx, ny, nz in normals)

            if uvs is not None and normals is not None:
                obj_f.writelines(
                    f"f {a + v_offset}/{a + vt_offset}/{a + vn_offset} "
                    f"{b + v_offset}/{b + vt_offset}/{b + vn_offset} "
                    f"{c + v_offset}/{c + vt_offset}/{c + vn_offset}\n"
                    for a, b, c in faces
                )
            elif uvs is not None:
                obj_f.writelines(
                    f"f {a + v_offset}/{a + vt_offset} {b + v_offset}/{b + vt_offset} {c + v_offset}/{c + vt_offset}\n"
                    for a, b, c in faces
                )
            elif normals is not None:
                obj_f.writelines(
                    f"f {a + v_offset}//{a + vn_offset} {b + v_offset}//{b + vn_offset} {c + v_offset}//{c + vn_offset}\n"
                    for a, b, c in faces
                )
            else:
                obj_f.writelines(f"f {a + v_offset} {b + v_offset} {c + v_offset}\n" for a, b, c in faces)

            v_offset += len(verts)
            if uvs is not None:
                vt_offset += len(uvs)
            if normals is not None:
                vn_offset += len(normals)

    mtl_path = obj_path.parent / "material.mtl"
    with mtl_path.open("w", encoding="utf-8", newline="\n") as mtl_f:
        mtl_f.write("# Exported by asset-extractor\n")
        for mat_name, mat in materials.items():
            mat_any = cast("Any", mat)
            raw_factor: Any = mat_any.baseColorFactor
            if raw_factor is not None:
                factor_arr = np.asarray(raw_factor, dtype=np.float64).reshape(-1)
                if np.any(factor_arr > 1.0):
                    factor_arr = factor_arr / 255.0
                r = float(np.clip(factor_arr[0], 0.0, 1.0)) if len(factor_arr) >= 1 else 1.0
                g = float(np.clip(factor_arr[1], 0.0, 1.0)) if len(factor_arr) >= 2 else 1.0
                b = float(np.clip(factor_arr[2], 0.0, 1.0)) if len(factor_arr) >= 3 else 1.0
                a = float(np.clip(factor_arr[3], 0.0, 1.0)) if len(factor_arr) >= 4 else 1.0
            else:
                r, g, b, a = 1.0, 1.0, 1.0, 1.0

            roughness = float(mat_any.roughnessFactor) if mat_any.roughnessFactor is not None else 1.0
            shininess = float(np.clip((1.0 - roughness) ** 2 * 1000.0, 1.0, 1000.0))

            mtl_f.write(f"\nnewmtl {mat_name}\n")
            mtl_f.write("Ka 0.000000 0.000000 0.000000\n")
            mtl_f.write(f"Kd {r:.6f} {g:.6f} {b:.6f}\n")
            mtl_f.write("Ks 0.040000 0.040000 0.040000\n")
            mtl_f.write(f"Ns {shininess:.6f}\n")
            mtl_f.write(f"d {a:.6f}\n")
            mtl_f.write("illum 2\n")

            base_img: Any = mat_any.baseColorTexture
            if base_img is not None and hasattr(base_img, "save"):
                tex_name = f"{mat_name}.png"
                tex_path = obj_path.parent / tex_name
                if not tex_path.exists():
                    base_img.save(tex_path, format="PNG")
                mtl_f.write(f"map_Kd {tex_name}\n")
                if mat_any.alphaMode in ("MASK", "BLEND") and getattr(base_img, "mode", None) == "RGBA":
                    mtl_f.write(f"map_d {tex_name}\n")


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
        glb_bytes: Any = scene.export(file_type="glb", include_normals=True, unitize_normals=True)  # type: ignore[reportUnknownMemberType]
        if isinstance(glb_bytes, (bytes, bytearray)):
            glb_path.write_bytes(bytes(glb_bytes))
            del glb_bytes
        else:
            raise RuntimeError(
                f"Expected bytes when exporting GLB for {stem}, got {type(cast('object', glb_bytes)).__name__}"
            )

    if export_format in ("obj", "both"):
        obj_dir = output_dir / stem
        obj_dir.mkdir(parents=True, exist_ok=True)
        obj_path = obj_dir / f"{stem}.obj"
        _export_scene_to_obj(scene, obj_path)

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
