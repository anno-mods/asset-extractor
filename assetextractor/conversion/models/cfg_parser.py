"""Recursive Anno 117 .cfg and .prp scene-graph parser."""

from __future__ import annotations

import math
import re
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import numpy as np
from lxml import etree

if TYPE_CHECKING:
    from numpy.typing import NDArray

# Strip bracketed designer suffixes in Anno 117 XML tags, e.g. <Common [ModelCommon]> -> <Common>
_TAG_BRACKET_RE = re.compile(r"<(/?)([^>\s\[/]+)\s+\[[^\]]*\]>")
_INVALID_OPEN_END_RE = re.compile(r"</>")


def sanitize_anno_xml(raw_xml: str) -> str:
    """Clean non-standard Anno 117 XML tag suffixes so lxml parses all nodes cleanly."""
    cleaned = _TAG_BRACKET_RE.sub(r"<\1\2>", raw_xml)
    return _INVALID_OPEN_END_RE.sub("", cleaned)


def normalize_rel_path(path: str | Path) -> str:
    """Normalize a game-relative path to lowercase POSIX forward-slash format."""
    return str(path).replace("\\", "/").lstrip("/").lower()


def resolve_rdm_rel_path(raw_path: str) -> str:
    """Convert a .cfg model path (often ending in .fbx) to its .rdm archive path."""
    norm = normalize_rel_path(raw_path)
    if norm.endswith(".fbx"):
        return f"{norm[:-4]}.rdm"
    if not norm.endswith(".rdm"):
        p = Path(norm)
        return p.with_suffix(".rdm").as_posix()
    return norm


def texture_dds_candidates(raw_path: str) -> list[str]:
    """Return ordered .dds archive candidate paths for a material texture path.

    Anno 117 .cfg files reference source textures ending in ``.tga``, ``.psd``, or ``.png``.
    In the RDA archives these are stored as ``<stem>_0.dds`` (LOD0), ``<stem>.dds``, or ``<stem>_1.dds``.
    """
    norm = normalize_rel_path(raw_path)
    if not norm:
        return []
    p = Path(norm)
    stem = p.stem
    parent = p.parent.as_posix()
    base = f"{parent}/{stem}" if parent and parent != "." else stem
    if stem.endswith(("_0", "_1", "_2")):
        return [f"{base}.dds"]
    return [f"{base}_0.dds", f"{base}.dds", f"{base}_1.dds"]


def _parse_float(node: etree._Element | None, path: str, default: float = 0.0) -> float:
    if node is None:
        return default
    txt = node.findtext(path)
    if txt is None:
        return default
    try:
        return float(txt.strip())
    except ValueError:
        return default


def _parse_bool(node: etree._Element | None, path: str) -> bool:
    if node is None:
        return False
    txt = node.findtext(path)
    return txt is not None and txt.strip() in ("1", "true", "True")


def make_transform_matrix(
    position: tuple[float, float, float] = (0.0, 0.0, 0.0),
    rotation_xyzw: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0),
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> NDArray[np.float64]:
    """Build a 4x4 homogeneous TRS matrix from position, quaternion (x, y, z, w), and scale."""
    qx, qy, qz, qw = rotation_xyzw
    norm = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
    if norm > 1e-12:
        qx, qy, qz, qw = qx / norm, qy / norm, qz / norm, qw / norm
    else:
        qx, qy, qz, qw = 0.0, 0.0, 0.0, 1.0

    sx, sy, sz = scale
    rot = np.array(
        [
            [1.0 - 2.0 * (qy * qy + qz * qz), 2.0 * (qx * qy - qz * qw), 2.0 * (qx * qz + qy * qw), 0.0],
            [2.0 * (qx * qy + qz * qw), 1.0 - 2.0 * (qx * qx + qz * qz), 2.0 * (qy * qz - qx * qw), 0.0],
            [2.0 * (qx * qz - qy * qw), 2.0 * (qy * qz + qx * qw), 1.0 - 2.0 * (qx * qx + qy * qy), 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    scl = np.diag([sx, sy, sz, 1.0]).astype(np.float64)
    mat = rot @ scl
    mat[0, 3] = position[0]
    mat[1, 3] = position[1]
    mat[2, 3] = position[2]
    return mat


def read_orientation_transform(config_node: etree._Element, *, direct: bool = False) -> NDArray[np.float64]:
    """Extract a 4x4 orientation transform matrix from a .cfg Config node."""
    target = config_node if direct else config_node.find("Transformer/Config[ConfigType='ORIENTATION_TRANSFORM']")
    if target is None:
        return np.eye(4, dtype=np.float64)

    pos = (
        _parse_float(target, "Position.x", 0.0),
        _parse_float(target, "Position.y", 0.0),
        _parse_float(target, "Position.z", 0.0),
    )
    rot = (
        _parse_float(target, "Rotation.x", 0.0),
        _parse_float(target, "Rotation.y", 0.0),
        _parse_float(target, "Rotation.z", 0.0),
        _parse_float(target, "Rotation.w", 1.0),
    )
    uniform = _parse_float(target, "Scale", 1.0)
    scl = (
        uniform * _parse_float(target, "NonUniformScale.x", 1.0),
        uniform * _parse_float(target, "NonUniformScale.y", 1.0),
        uniform * _parse_float(target, "NonUniformScale.z", 1.0),
    )
    return make_transform_matrix(pos, rot, scl)


@dataclass(frozen=True)
class MaterialDef:
    """Parsed Anno 117 PBR material definition from a .cfg or .prp file."""

    name: str
    shader_id: str = "8"
    diffuse_tex: str | None = None
    diffuse_color: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    normal_tex: str | None = None
    glossiness_factor: float = 1.0
    metallic_tex: str | None = None
    metallic_factor: float = 0.0
    ao_tex: str | None = None
    opacity: float = 1.0
    alpha_mode: Literal["OPAQUE", "MASK", "BLEND"] = "OPAQUE"
    alpha_cutoff: float | None = None
    double_sided: bool = False


@dataclass(frozen=True)
class MeshNode:
    """A single .rdm mesh placement inside an assembled building scene."""

    name: str
    rdm_path: str
    transform: NDArray[np.float64]
    materials: tuple[MaterialDef, ...]
    source_cfg: str


@dataclass(frozen=True)
class DecalNode:
    """A ground placement decal quad parsed from ``<Decals><Config>``."""

    name: str
    extents_xz: tuple[float, float]
    tex_coords: tuple[float, float, float, float]
    transform: NDArray[np.float64]
    material: MaterialDef
    source_cfg: str


def _empty_mesh_list() -> list[MeshNode]:
    return []


def _empty_decal_list() -> list[DecalNode]:
    return []


def _empty_str_list() -> list[str]:
    return []


@dataclass
class SceneGraph:
    """Flattened scene graph parsed recursively from a root building .cfg."""

    cfg_path: str
    meshes: list[MeshNode] = field(default_factory=_empty_mesh_list)
    decals: list[DecalNode] = field(default_factory=_empty_decal_list)
    missing_sub_cfgs: list[str] = field(default_factory=_empty_str_list)
    missing_prps: list[str] = field(default_factory=_empty_str_list)


def parse_material_node(mat_node: etree._Element) -> MaterialDef:
    """Parse a single ``<Config><ConfigType>MATERIAL</ConfigType>`` node."""
    name = mat_node.findtext("Name") or "material"
    shader_id = (mat_node.findtext("ShaderID") or "8").strip()

    diff_enabled = _parse_bool(mat_node, "DIFFUSE_ENABLED") or mat_node.find("cModelDiffTex") is not None
    diff_tex = mat_node.findtext("cModelDiffTex") if diff_enabled else None
    diff_color = (
        _parse_float(mat_node, "cDiffuseColor.r", 1.0),
        _parse_float(mat_node, "cDiffuseColor.g", 1.0),
        _parse_float(mat_node, "cDiffuseColor.b", 1.0),
        _parse_float(mat_node, "cOpacity", 1.0),
    )

    norm_enabled = _parse_bool(mat_node, "NORMAL_ENABLED")
    norm_tex = mat_node.findtext("cModelNormalTex") if norm_enabled else None
    gloss_factor = _parse_float(mat_node, "cGlossinessFactor", 1.0)

    metal_enabled = _parse_bool(mat_node, "METALLIC_TEX_ENABLED")
    metal_tex = mat_node.findtext("cModelMetallicTex") if metal_enabled else None
    metal_factor = _parse_float(mat_node, "cMetallic", 0.0)

    ao_tex = mat_node.findtext("cSeparateAOTex") if _parse_bool(mat_node, "SEPARATE_AO_TEXTURE") else None
    opacity = _parse_float(mat_node, "cOpacity", 1.0)

    double_sided_elem = mat_node.find("DOUBLE_SIDED")
    double_sided = _parse_bool(mat_node, "DOUBLE_SIDED") if double_sided_elem is not None else (shader_id == "23")

    alpha_cutoff: float | None = None
    # ShaderID 2=glass (BLEND); 4/5=cutout, 23=vegetation (MASK); flags can also enable blending/testing.
    if _parse_bool(mat_node, "ALPHA_BLEND_ENABLED") or _parse_bool(mat_node, "FORCE_ALPHA_BLEND") or shader_id == "2":
        alpha_mode: Literal["OPAQUE", "MASK", "BLEND"] = "BLEND"
    elif (
        _parse_bool(mat_node, "ALPHA_TEST_ENABLED")
        or shader_id in ("4", "5", "23")
        or _parse_bool(mat_node, "ENABLE_CAM_DEPEND_ALPHA")
        or mat_node.find("cShadowAlphaRef") is not None
    ):
        alpha_mode = "MASK"
        if mat_node.find("cShadowAlphaRef") is not None:
            raw_ref = _parse_float(mat_node, "cShadowAlphaRef", 0.5)
            alpha_cutoff = max(0.2, min(0.5, raw_ref))
        else:
            alpha_cutoff = 0.5
    else:
        alpha_mode = "OPAQUE"

    return MaterialDef(
        name=name,
        shader_id=shader_id,
        diffuse_tex=diff_tex.strip() if diff_tex and diff_tex.strip() else None,
        diffuse_color=diff_color,
        normal_tex=norm_tex.strip() if norm_tex and norm_tex.strip() else None,
        glossiness_factor=gloss_factor,
        metallic_tex=metal_tex.strip() if metal_tex and metal_tex.strip() else None,
        metallic_factor=metal_factor,
        ao_tex=ao_tex.strip() if ao_tex and ao_tex.strip() else None,
        opacity=opacity,
        alpha_mode=alpha_mode,
        alpha_cutoff=alpha_cutoff,
        double_sided=double_sided,
    )


_PRP_LOCK_GUARD = threading.Lock()
_PRP_PATH_LOCKS: dict[str, threading.Lock] = {}


def _decode_prp_to_xml(prp_path: Path, filedb_reader: Path | None) -> Path | None:
    """Decode a binary FileDB .prp file into an .xml sibling via FileDBReader (thread-safe)."""
    xml_path = prp_path.with_suffix(".xml")
    key = prp_path.resolve().as_posix().lower()
    with _PRP_LOCK_GUARD:
        lock = _PRP_PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PRP_PATH_LOCKS[key] = lock

    with lock:
        if xml_path.exists():
            return xml_path
        if filedb_reader is None or not filedb_reader.exists() or not prp_path.exists():
            return None
        try:
            subprocess.run(
                [str(filedb_reader), "fctohex", "-d", "-y", "-f", str(prp_path)],
                check=True,
                capture_output=True,
                timeout=30,
            )
            return xml_path if xml_path.exists() else None
        except (subprocess.SubprocessError, OSError):
            return None


def parse_xml_file(path: Path) -> etree._Element | None:
    """Read and parse a sanitized Anno 117 .cfg/.xml file."""
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore")
        if not raw.lstrip().startswith("<"):
            return None
        sanitized = sanitize_anno_xml(raw)
        parser = etree.XMLParser(recover=True)
        return etree.fromstring(sanitized.encode("utf-8"), parser=parser)
    except Exception:
        return None


def _parse_cfg_recursive(
    cfg_abs_path: Path,
    cache_path: Path,
    parent_transform: NDArray[np.float64],
    scene: SceneGraph,
    *,
    include_props: bool,
    include_decals: bool,
    filedb_reader: Path | None,
    stack: frozenset[str],
    depth: int,
    max_depth: int,
    xml_cache: dict[Path, etree._Element | None] | None = None,
    xml_lock: threading.Lock | None = None,
) -> None:
    if depth > max_depth:
        return

    try:
        rel_cfg = cfg_abs_path.resolve().relative_to(cache_path.resolve()).as_posix().lower()
    except ValueError:
        rel_cfg = normalize_rel_path(cfg_abs_path)

    if rel_cfg in stack:
        return
    next_stack = stack | {rel_cfg}

    root = _parse_xml_cached(cfg_abs_path, xml_cache, xml_lock)
    if root is None:
        return

    # 1. Models (main geometry & LOD0 meshes)
    for model_node in root.findall("Models/Config"):
        raw_fn = model_node.findtext("FileName")
        if not raw_fn or not raw_fn.strip():
            continue
        local_tf = read_orientation_transform(model_node)
        world_tf = parent_transform @ local_tf
        materials = tuple(parse_material_node(mn) for mn in model_node.findall("Materials/Config"))
        scene.meshes.append(
            MeshNode(
                name=model_node.findtext("Name") or Path(raw_fn).stem,
                rdm_path=resolve_rdm_rel_path(raw_fn),
                transform=world_tf,
                materials=materials,
                source_cfg=rel_cfg,
            )
        )

    # 2. Referenced sub-.cfg files (Anno 117 places props & sub-assemblies here!)
    if include_props:
        for file_node in root.findall("Files/Config"):
            raw_fn = file_node.findtext("FileName")
            if not raw_fn or not raw_fn.strip():
                continue
            sub_rel = normalize_rel_path(raw_fn)
            if not sub_rel.endswith(".cfg"):
                continue
            sub_abs = cache_path / sub_rel
            if not sub_abs.exists():
                if sub_rel not in scene.missing_sub_cfgs:
                    scene.missing_sub_cfgs.append(sub_rel)
                continue
            local_tf = read_orientation_transform(file_node)
            world_tf = parent_transform @ local_tf
            _parse_cfg_recursive(
                sub_abs,
                cache_path,
                world_tf,
                scene,
                include_props=include_props,
                include_decals=include_decals,
                filedb_reader=filedb_reader,
                stack=next_stack,
                depth=depth + 1,
                max_depth=max_depth,
                xml_cache=xml_cache,
                xml_lock=xml_lock,
            )

    # 3. Legacy PropContainers (.prp files, decoded via FileDBReader if present)
    if include_props:
        for container in root.findall("PropContainers/Config"):
            container_tf = parent_transform @ read_orientation_transform(container)
            for prop_node in container.findall("Props/Config"):
                raw_fn = prop_node.findtext("FileName")
                if not raw_fn or not raw_fn.strip():
                    continue
                prop_rel = normalize_rel_path(raw_fn)
                prop_abs = cache_path / prop_rel
                if not prop_abs.exists():
                    if prop_rel not in scene.missing_prps:
                        scene.missing_prps.append(prop_rel)
                    continue
                xml_path = _decode_prp_to_xml(prop_abs, filedb_reader)
                if xml_path is None:
                    continue
                prop_root = _parse_xml_cached(xml_path, xml_cache, xml_lock)
                if prop_root is None:
                    continue
                prop_elem = prop_root.find("Prop")
                if prop_elem is None:
                    continue
                mesh_fn = prop_elem.findtext("MeshFileName")
                if not mesh_fn or not mesh_fn.strip():
                    continue
                prop_tf = container_tf @ read_orientation_transform(prop_node, direct=True)
                mats = tuple(parse_material_node(mn) for mn in prop_elem.findall("Materials/Config"))
                scene.meshes.append(
                    MeshNode(
                        name=prop_node.findtext("Name") or Path(mesh_fn).stem,
                        rdm_path=resolve_rdm_rel_path(mesh_fn),
                        transform=prop_tf,
                        materials=mats,
                        source_cfg=prop_rel,
                    )
                )

    # 4. Terrain ground placement decals (<Decals><Config>)
    if include_decals:
        for idx, decal_node in enumerate(root.findall("Decals/Config")):
            decal_type = (decal_node.findtext("Type") or "Terrain").strip().lower()
            if decal_type != "terrain":
                continue
            ext_x = _parse_float(decal_node, "Extents.x", 0.0)
            ext_z = _parse_float(decal_node, "Extents.z", 0.0)
            if ext_x <= 0.0 or ext_z <= 0.0:
                continue
            mat_node = decal_node.find("Materials/Config")
            if mat_node is None:
                continue
            mat_def = parse_material_node(mat_node)
            if not mat_def.diffuse_tex:
                continue
            u0 = _parse_float(decal_node, "TexCoords.x", 0.0)
            v0 = _parse_float(decal_node, "TexCoords.y", 0.0)
            u1 = _parse_float(decal_node, "TexCoords.z", 1.0)
            v1 = _parse_float(decal_node, "TexCoords.w", 1.0)
            if u0 == 0.0 and v0 == 0.0 and u1 == 0.0 and v1 == 0.0:
                u0, v0, u1, v1 = 0.0, 0.0, 1.0, 1.0
            world_tf = parent_transform @ read_orientation_transform(decal_node)
            decal_name = decal_node.findtext("Name") or f"ground_decal_{idx}"
            scene.decals.append(
                DecalNode(
                    name=decal_name,
                    extents_xz=(ext_x, ext_z),
                    tex_coords=(u0, v0, u1, v1),
                    transform=world_tf,
                    material=mat_def,
                    source_cfg=rel_cfg,
                )
            )


def _parse_xml_cached(
    path: Path, xml_cache: dict[Path, etree._Element | None] | None, xml_lock: threading.Lock | None
) -> etree._Element | None:
    """Parse an XML file using an optional thread-safe cache keyed by resolved path."""
    if xml_cache is None:
        return parse_xml_file(path)

    key = path.resolve()
    if xml_lock is not None:
        with xml_lock:
            if key in xml_cache:
                return xml_cache[key]
    elif key in xml_cache:
        return xml_cache[key]

    parsed = parse_xml_file(path)
    if xml_lock is not None:
        with xml_lock:
            xml_cache[key] = parsed
    else:
        xml_cache[key] = parsed
    return parsed


def parse_cfg_scene(
    cfg_path: Path,
    cache_path: Path,
    *,
    include_props: bool = True,
    include_decals: bool = True,
    filedb_reader: Path | None = None,
    max_depth: int = 8,
    xml_cache: dict[Path, etree._Element | None] | None = None,
    xml_lock: threading.Lock | None = None,
) -> SceneGraph:
    """Parse a building .cfg file recursively into a flattened :class:`SceneGraph`."""
    try:
        rel_cfg = cfg_path.resolve().relative_to(cache_path.resolve()).as_posix().lower()
    except ValueError:
        rel_cfg = normalize_rel_path(cfg_path)

    scene = SceneGraph(cfg_path=rel_cfg)
    _parse_cfg_recursive(
        cfg_path,
        cache_path,
        np.eye(4, dtype=np.float64),
        scene,
        include_props=include_props,
        include_decals=include_decals,
        filedb_reader=filedb_reader,
        stack=frozenset(),
        depth=0,
        max_depth=max_depth,
        xml_cache=xml_cache,
        xml_lock=xml_lock,
    )
    return scene
