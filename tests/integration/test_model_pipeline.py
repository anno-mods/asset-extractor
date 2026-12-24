"""Unit and integration tests for the Anno 117 3D model conversion pipeline."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import numpy as np
import pytest
import trimesh
from PIL import Image
from pygltflib import GLTF2  # type: ignore[import-untyped]
from trimesh.visual import TextureVisuals
from trimesh.visual.material import PBRMaterial

from assetextractor.conversion.models.cfg_parser import (
    MaterialDef,
    MeshNode,
    SceneGraph,
    make_transform_matrix,
    parse_cfg_scene,
    resolve_rdm_rel_path,
    sanitize_anno_xml,
    texture_dds_candidates,
)
from assetextractor.conversion.models.export_models import export_building_models
from assetextractor.conversion.models.gltf_assembler import (
    _ensure_vertex_normals,
    assemble_scene,
    export_assembled_scene,
    sanitize_material_name,
)
from assetextractor.conversion.models.rdm_converter import RdmConverter
from assetextractor.conversion.models.setup_tools import resolve_tool_paths
from assetextractor.conversion.models.texture_converter import (
    detect_diffuse_alpha_mode,
    pack_normal_and_gloss,
    pack_orm_texture,
)

if TYPE_CHECKING:
    from assetextractor.extraction.utils import Config
    from assetextractor.parsing.core.assets import AssetCache


def test_sanitize_and_path_helpers() -> None:
    """Verify Anno 117 XML bracket sanitization and .fbx/.tga archive path mapping."""
    raw = "<Config><Common [ModelCommon]>Common</Common [ModelCommon]><Name>test</Name></></Config>"
    sanitized = sanitize_anno_xml(raw)
    assert "[ModelCommon]" not in sanitized
    assert "</>" not in sanitized
    assert "<Common>Common</Common>" in sanitized

    assert resolve_rdm_rel_path("data/base/graphics/foo/bar.fbx") == "data/base/graphics/foo/bar.rdm"
    assert resolve_rdm_rel_path("data\\base\\graphics\\foo\\bar.rdm") == "data/base/graphics/foo/bar.rdm"

    assert texture_dds_candidates("data/base/graphics/foo/roof_diff.tga") == [
        "data/base/graphics/foo/roof_diff_0.dds",
        "data/base/graphics/foo/roof_diff.dds",
        "data/base/graphics/foo/roof_diff_1.dds",
    ]
    assert texture_dds_candidates("data/base/graphics/foo/roof_diff_0.dds") == [
        "data/base/graphics/foo/roof_diff_0.dds"
    ]


def test_parse_cfg_scene_recursive_and_transforms(tmp_path: Path) -> None:
    """Verify recursive .cfg parsing across <Models> and <Files> with composed transforms."""
    sub_dir = tmp_path / "data/base/graphics/props"
    sub_dir.mkdir(parents=True)
    sub_cfg = sub_dir / "crate.cfg"
    sub_cfg.write_text(
        """<Config>
  <Models>
    <Config>
      <Name>crate_mesh</Name>
      <FileName>data/base/graphics/props/crate.fbx</FileName>
      <Transformer>
        <Config>
          <ConfigType>ORIENTATION_TRANSFORM</ConfigType>
          <Position.x>0</Position.x><Position.y>1</Position.y><Position.z>0</Position.z>
          <Rotation.x>0</Rotation.x><Rotation.y>0</Rotation.y><Rotation.z>0</Rotation.z><Rotation.w>1</Rotation.w>
          <Scale>2</Scale>
        </Config>
      </Transformer>
      <Materials>
        <Config>
          <Name>wood</Name>
          <DIFFUSE_ENABLED>1</DIFFUSE_ENABLED>
          <cModelDiffTex>data/base/graphics/props/crate_diff.tga</cModelDiffTex>
          <NORMAL_ENABLED>1</NORMAL_ENABLED>
          <cModelNormalTex>data/base/graphics/props/crate_norm.tga</cModelNormalTex>
          <METALLIC_TEX_ENABLED>1</METALLIC_TEX_ENABLED>
          <cModelMetallicTex>data/base/graphics/props/crate_metal.tga</cModelMetallicTex>
          <DOUBLE_SIDED>1</DOUBLE_SIDED>
        </Config>
      </Materials>
    </Config>
  </Models>
</Config>""",
        encoding="utf-8",
    )

    main_dir = tmp_path / "data/base/graphics/buildings"
    main_dir.mkdir(parents=True)
    main_cfg = main_dir / "house.cfg"
    main_cfg.write_text(
        """<Config>
  <Files>
    <Config>
      <FileName>data/base/graphics/props/crate.cfg</FileName>
      <Transformer>
        <Config>
          <ConfigType>ORIENTATION_TRANSFORM</ConfigType>
          <Position.x>3</Position.x><Position.y>0</Position.y><Position.z>4</Position.z>
          <Rotation.x>0</Rotation.x><Rotation.y>0</Rotation.y><Rotation.z>0</Rotation.z><Rotation.w>1</Rotation.w>
          <Scale>1</Scale>
        </Config>
      </Transformer>
    </Config>
  </Files>
</Config>""",
        encoding="utf-8",
    )

    scene_with_props = parse_cfg_scene(main_cfg, tmp_path, include_props=True)
    assert len(scene_with_props.meshes) == 1
    mesh = scene_with_props.meshes[0]
    assert mesh.rdm_path == "data/base/graphics/props/crate.rdm"
    assert np.allclose(mesh.transform[:3, 3], [3.0, 1.0, 4.0])
    assert mesh.materials[0].double_sided is True
    assert mesh.materials[0].diffuse_tex == "data/base/graphics/props/crate_diff.tga"

    scene_no_props = parse_cfg_scene(main_cfg, tmp_path, include_props=False)
    assert len(scene_no_props.meshes) == 0

    tf = make_transform_matrix(position=(1.0, 2.0, 3.0), scale=(2.0, 2.0, 2.0))
    assert np.allclose(tf[:3, 3], [1.0, 2.0, 3.0])
    assert np.allclose(np.diag(tf[:3, :3]), [2.0, 2.0, 2.0])


def test_pbr_channel_packing() -> None:
    """Verify Anno 117 normal Z reconstruction, gloss->roughness inversion, and ORM packing."""
    # Flat normal pointing straight out (+Z): R=128, G=128, B=0 (unused), A=204 (gloss ~0.8)
    norm_arr = np.full((8, 8, 4), [128, 128, 0, 204], dtype=np.uint8)
    normal_img, roughness_u8 = pack_normal_and_gloss(norm_arr, glossiness_factor=1.0)
    assert normal_img.mode == "RGB"
    n_px = np.array(normal_img)[0, 0]
    assert n_px[2] >= 250, f"Expected reconstructed Z close to 255, got {n_px[2]}"
    # Roughness should be ~(1 - 0.8) * 255 = 51
    assert 45 <= int(roughness_u8[0, 0]) <= 57

    # Metallic map: R=200 (metal), G=200, B=200, A=180 (AO)
    metal_arr = np.full((8, 8, 4), [200, 200, 200, 180], dtype=np.uint8)
    orm_img = pack_orm_texture(roughness_u8, metal_arr)
    assert orm_img.mode == "RGB"
    orm_px = np.array(orm_img)[0, 0]
    assert int(orm_px[0]) == 180  # R = AO
    assert int(orm_px[1]) == int(roughness_u8[0, 0])  # G = Roughness
    assert int(orm_px[2]) == 200  # B = Metallic


def test_parse_cfg_decals_and_foliage_transparency(tmp_path: Path) -> None:
    """Verify <Decals> Terrain parsing and ShaderID=23 vegetation MASK/doubleSided defaults."""
    cfg_dir = tmp_path / "data/base/graphics/test"
    cfg_dir.mkdir(parents=True)
    cfg_file = cfg_dir / "house.cfg"
    cfg_file.write_text(
        """<Config>
  <Models>
    <Config>
      <Name>cypress</Name>
      <FileName>data/base/graphics/test/cypress.fbx</FileName>
      <Materials>
        <Config>
          <Name>new_cypress</Name>
          <ShaderID>23</ShaderID>
          <DIFFUSE_ENABLED>1</DIFFUSE_ENABLED>
          <cModelDiffTex>data/base/graphics/test/cypress_diff.psd</cModelDiffTex>
          <cShadowAlphaRef>0.2</cShadowAlphaRef>
          <ENABLE_CAM_DEPEND_ALPHA>1</ENABLE_CAM_DEPEND_ALPHA>
        </Config>
      </Materials>
    </Config>
  </Models>
  <Decals>
    <Config>
      <ConfigType>DECAL</ConfigType>
      <Type>Terrain</Type>
      <Extents.x>1.75</Extents.x>
      <Extents.y>0.25</Extents.y>
      <Extents.z>1.75</Extents.z>
      <TexCoords.x>0</TexCoords.x><TexCoords.y>0</TexCoords.y>
      <TexCoords.z>0</TexCoords.z><TexCoords.w>0</TexCoords.w>
      <Transformer>
        <Config>
          <ConfigType>ORIENTATION_TRANSFORM</ConfigType>
          <Position.x>1.0</Position.x><Position.y>0.0</Position.y><Position.z>-0.5</Position.z>
        </Config>
      </Transformer>
      <Materials>
        <Config>
          <Name>ground</Name>
          <ShaderID>1</ShaderID>
          <DIFFUSE_ENABLED>1</DIFFUSE_ENABLED>
          <cModelDiffTex>data/base/graphics/test/ground_diff.tga</cModelDiffTex>
        </Config>
      </Materials>
    </Config>
  </Decals>
</Config>""",
        encoding="utf-8",
    )

    scene = parse_cfg_scene(cfg_file, tmp_path, include_decals=True)
    assert len(scene.meshes) == 1
    tree_mat = scene.meshes[0].materials[0]
    assert tree_mat.alpha_mode == "MASK"
    assert tree_mat.alpha_cutoff is not None and abs(tree_mat.alpha_cutoff - 0.2) < 1e-6
    assert tree_mat.double_sided is True

    assert len(scene.decals) == 1
    decal = scene.decals[0]
    assert decal.extents_xz == (1.75, 1.75)
    assert decal.tex_coords == (0.0, 0.0, 1.0, 1.0)
    assert np.allclose(decal.transform[:3, 3], [1.0, 0.0, -0.5])
    assert decal.material.diffuse_tex == "data/base/graphics/test/ground_diff.tga"

    no_decals = parse_cfg_scene(cfg_file, tmp_path, include_decals=False)
    assert len(no_decals.decals) == 0


def test_detect_diffuse_alpha_mode() -> None:
    """Verify automatic alphaMode detection for opaque, foliage cutout, and decal fade textures."""
    opaque = np.full((10, 10, 4), [128, 128, 128, 255], dtype=np.uint8)
    assert detect_diffuse_alpha_mode(opaque, "OPAQUE", is_decal=False) == "OPAQUE"
    assert detect_diffuse_alpha_mode(opaque, "OPAQUE", is_decal=True) == "OPAQUE"

    foliage = opaque.copy()
    foliage[:5, :, 3] = 0
    assert detect_diffuse_alpha_mode(foliage, "OPAQUE", is_decal=False) == "MASK"
    assert detect_diffuse_alpha_mode(foliage, "OPAQUE", is_decal=True) == "BLEND"

    decal_fade = opaque.copy()
    decal_fade[0, :, 3] = 120
    assert detect_diffuse_alpha_mode(decal_fade, "OPAQUE", is_decal=True) == "BLEND"
    assert detect_diffuse_alpha_mode(foliage, "BLEND", is_decal=False) == "BLEND"


def test_ensure_vertex_normals_and_cache_preservation() -> None:
    """Verify pure-NumPy normal fallback and that copy(include_cache=True) preserves baked normals."""
    verts = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0]], dtype=np.float64)
    faces = np.array([[0, 1, 2]], dtype=np.int64)
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    assert "vertex_normals" not in mesh._cache.cache  # type: ignore[reportUnknownMemberType]

    _ensure_vertex_normals(mesh)
    mesh_cache: dict[str, Any] = mesh._cache.cache  # type: ignore[reportUnknownMemberType]
    assert "vertex_normals" in mesh_cache
    vn = np.asarray(mesh_cache["vertex_normals"], dtype=np.float64)
    assert vn.shape == (3, 3)
    assert np.allclose(vn, [[0.0, 1.0, 0.0]] * 3)

    # Custom author-baked normals must survive copy(include_cache=True) + _ensure_vertex_normals
    custom = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    mesh.vertex_normals = custom
    copied = mesh.copy(include_cache=True)
    _ensure_vertex_normals(copied)
    copied_cache: dict[str, Any] = copied._cache.cache  # type: ignore[reportUnknownMemberType]
    assert np.allclose(np.asarray(copied_cache["vertex_normals"], dtype=np.float64), custom)


def test_sanitize_material_name() -> None:
    """Ensure illegal Windows filename characters (e.g. '<Default Material>') are sanitized."""
    assert sanitize_material_name("<Default Material>") == "_Default Material_"
    assert sanitize_material_name('a:b/c\\d*e?"f|g') == "a_b_c_d_e__f_g"
    assert sanitize_material_name("...") == "material"


def test_assemble_scene_instancing_and_material_dedup(tmp_path: Path) -> None:
    """Verify repeated mesh+material pairs share one geometry and colliding material names deduplicate."""
    box = trimesh.creation.box()  # type: ignore[reportUnknownMemberType]
    box.visual = TextureVisuals(material=PBRMaterial(name="base"))
    box_glb = tmp_path / "prop.glb"
    box_glb.write_bytes(bytes(box.export(file_type="glb")))  # type: ignore[arg-type]

    mat_a = MaterialDef(name="<Default Material>", shader_id="8", diffuse_tex=None)
    mat_b = MaterialDef(name="_Default Material_", shader_id="8", diffuse_tex=None)
    sg = SceneGraph(
        cfg_path="test.cfg",
        meshes=[
            MeshNode(
                name="prop",
                rdm_path="data/prop.rdm",
                transform=make_transform_matrix(position=(0.0, 0.0, 0.0)),
                materials=(mat_a,),
                source_cfg="test.cfg",
            ),
            MeshNode(
                name="prop",
                rdm_path="data/prop.rdm",
                transform=make_transform_matrix(position=(2.0, 0.0, 0.0)),
                materials=(mat_a,),
                source_cfg="test.cfg",
            ),
            MeshNode(
                name="prop",
                rdm_path="data/prop.rdm",
                transform=make_transform_matrix(position=(4.0, 0.0, 0.0)),
                materials=(mat_b,),
                source_cfg="test.cfg",
            ),
        ],
    )

    class _FakeRdm:
        def convert(self, _path: str) -> Path:
            return box_glb

    class _FakeTex:
        def build_pbr_data(self, _mat: MaterialDef) -> tuple[None, None, None, str]:
            return (None, None, None, "OPAQUE")

    scene, added, skipped = assemble_scene(sg, _FakeRdm(), _FakeTex())  # type: ignore[arg-type]
    assert added == 3
    assert skipped == 0
    # 3 nodes placed, only 2 unique geometries (mat_a shared twice + mat_b once)
    assert len(list(scene.graph.nodes_geometry)) == 3
    assert len(scene.geometry) == 2  # type: ignore[reportUnknownArgumentType, reportUnknownMemberType]

    # Export to GLB and confirm instancing is preserved (2 meshes, 3 nodes, unique sanitized material names)
    out_glb = tmp_path / "instanced.glb"
    out_glb.write_bytes(bytes(scene.export(file_type="glb", include_normals=True, unitize_normals=True)))  # type: ignore[arg-type]
    gltf: Any = GLTF2().load(str(out_glb))  # type: ignore[no-untyped-call]
    assert len(gltf.meshes) == 2
    assert len(gltf.nodes) == 3
    mat_names = [m.name for m in gltf.materials]
    assert len(set(mat_names)) == 2
    assert all("<" not in n and ">" not in n for n in mat_names)


def test_export_assembled_scene_streaming_obj_and_glb(tmp_path: Path) -> None:
    """Verify streaming OBJ export writes all transformed instances, normals, MTL, and unique PNGs."""
    box = trimesh.creation.box()  # type: ignore[reportUnknownMemberType]
    box.visual = TextureVisuals(material=PBRMaterial(name="base"))
    box_glb = tmp_path / "prop.glb"
    box_glb.write_bytes(bytes(box.export(file_type="glb")))  # type: ignore[arg-type]

    mat_a = MaterialDef(name="<Default Material>", shader_id="8", diffuse_tex="a.tga")
    mat_b = MaterialDef(name="_Default Material_", shader_id="8", diffuse_tex="b.tga")
    sg = SceneGraph(
        cfg_path="test.cfg",
        meshes=[
            MeshNode(
                name="prop",
                rdm_path="data/prop.rdm",
                transform=make_transform_matrix(position=(0.0, 0.0, 0.0)),
                materials=(mat_a,),
                source_cfg="test.cfg",
            ),
            MeshNode(
                name="prop",
                rdm_path="data/prop.rdm",
                transform=make_transform_matrix(position=(2.0, 0.0, 0.0)),
                materials=(mat_a,),
                source_cfg="test.cfg",
            ),
            MeshNode(
                name="prop",
                rdm_path="data/prop.rdm",
                transform=make_transform_matrix(position=(4.0, 0.0, 0.0)),
                materials=(mat_b,),
                source_cfg="test.cfg",
            ),
        ],
    )

    tex_a = Image.new("RGBA", (4, 4), (255, 0, 0, 255))
    tex_b = Image.new("RGBA", (4, 4), (0, 255, 0, 128))

    class _FakeRdm:
        def convert(self, _path: str) -> Path:
            return box_glb

    class _FakeTex:
        def build_pbr_data(self, mat: MaterialDef) -> tuple[Image.Image, None, None, str]:
            if mat.diffuse_tex == "a.tga":
                return (tex_a, None, None, "OPAQUE")
            return (tex_b, None, None, "MASK")

    out_dir = tmp_path / "out"
    res = export_assembled_scene(
        sg,
        _FakeRdm(),  # type: ignore[arg-type]
        _FakeTex(),  # type: ignore[arg-type]
        out_dir,
        "streaming_test",
        export_format="both",
    )

    assert res.glb_path is not None and res.glb_path.exists()
    gltf: Any = GLTF2().load(str(res.glb_path))  # type: ignore[no-untyped-call]
    assert len(gltf.meshes) == 2
    assert len(gltf.nodes) >= 3

    assert res.obj_path is not None and res.obj_path.exists()
    obj_lines = res.obj_path.read_text(encoding="utf-8").splitlines()
    assert sum(1 for line in obj_lines if line.startswith("o ")) == 3
    assert sum(1 for line in obj_lines if line.startswith("v ")) == 24
    assert any(line.startswith("vn ") for line in obj_lines)
    assert any(line.startswith("f ") for line in obj_lines)

    mtl_path = res.obj_path.parent / "material.mtl"
    assert mtl_path.exists()
    mtl_text = mtl_path.read_text(encoding="utf-8")
    assert "map_Kd _Default Material_.png" in mtl_text
    assert "map_Kd _Default Material__1.png" in mtl_text
    assert "map_d _Default Material__1.png" in mtl_text
    assert (res.obj_path.parent / "_Default Material_.png").exists()
    assert (res.obj_path.parent / "_Default Material__1.png").exists()


def test_export_bakery_glb_and_obj(assets: AssetCache, config: Config, tmp_path: Path) -> None:
    """End-to-end export of Bakery (3174) to both .glb and .obj, validating geometry and bounds."""
    try:
        resolve_tool_paths(config)
    except FileNotFoundError:
        pytest.skip("External 3D tools (rdm4-bin, texconv, FileDBReader) not installed")

    results, stats = export_building_models(
        assets,
        config,
        tmp_path,
        export_format="both",
        max_tex_size=512,
        include_props=True,
        all_variations=False,
        guids={3174},
    )
    assert stats["exported"] == 1
    res = results[(3174, 0)]
    assert res.mesh_count >= 1
    assert res.glb_path is not None and res.glb_path.exists()
    assert res.obj_path is not None and res.obj_path.exists()
    assert (res.obj_path.parent / "material.mtl").exists()

    # Validate GLB structure via pygltflib
    gltf: Any = GLTF2().load(str(res.glb_path))  # type: ignore[no-untyped-call]
    assert gltf is not None
    assert gltf.meshes and len(gltf.meshes) >= 1
    assert gltf.materials and len(gltf.materials) >= 1
    assert gltf.images and len(gltf.images) >= 1
    # Verify vertex normals are exported on every primitive
    for mesh in gltf.meshes:
        for prim in mesh.primitives:
            assert prim.attributes.NORMAL is not None, "Expected NORMAL attribute on exported GLB primitive"
    # Verify ground decal node is included
    assert any("decal" in (n.name or "").lower() for n in gltf.nodes), "Expected ground placement decal node"

    # Validate OBJ contains vertices and faces
    obj_text = res.obj_path.read_text(encoding="utf-8", errors="ignore")
    assert "\nv " in obj_text or obj_text.startswith("v ")
    assert "\nf " in obj_text

    # Sanity-check exported 3D footprint roughly matches .ifo dimensions (4x5)
    assert res.bounds_min is not None and res.bounds_max is not None
    ext_x = res.bounds_max[0] - res.bounds_min[0]
    ext_z = res.bounds_max[2] - res.bounds_min[2]
    assert 2.0 <= ext_x <= 7.0, f"Unexpected X extent for Bakery (4x5): {ext_x}"
    assert 2.0 <= ext_z <= 8.0, f"Unexpected Z extent for Bakery (4x5): {ext_z}"


def test_parse_cfg_scene_xml_cache_reuse(tmp_path: Path) -> None:
    """Verify shared xml_cache parses each referenced .cfg file only once."""
    prop_dir = tmp_path / "data/base/graphics/props"
    prop_dir.mkdir(parents=True)
    prop_cfg = prop_dir / "shared.cfg"
    prop_cfg.write_text(
        "<Config><Models><Config><Name>shared</Name><FileName>data/base/graphics/props/shared.fbx</FileName></Config></Models></Config>",
        encoding="utf-8",
    )
    xml_cache: dict[Path, Any] = {}
    xml_lock = threading.Lock()

    s1 = parse_cfg_scene(prop_cfg, tmp_path, xml_cache=xml_cache, xml_lock=xml_lock)
    s2 = parse_cfg_scene(prop_cfg, tmp_path, xml_cache=xml_cache, xml_lock=xml_lock)
    assert len(s1.meshes) == 1
    assert len(s2.meshes) == 1
    assert prop_cfg.resolve() in xml_cache
    assert len(xml_cache) == 1


def test_parallel_export_matches_sequential(assets: AssetCache, config: Config, tmp_path: Path) -> None:
    """Export Bakery (3174) and Warehouse (3310) sequentially and in parallel, asserting parity."""
    try:
        resolve_tool_paths(config)
    except FileNotFoundError:
        pytest.skip("External 3D tools (rdm4-bin, texconv, FileDBReader) not installed")

    seq_dir = tmp_path / "seq"
    par_dir = tmp_path / "par"

    seq_results, seq_stats = export_building_models(
        assets,
        config,
        seq_dir,
        export_format="glb",
        max_tex_size=256,
        include_props=True,
        all_variations=False,
        guids={3174, 3310},
        skip_rda_extract=True,
        workers=1,
    )
    par_results, par_stats = export_building_models(
        assets,
        config,
        par_dir,
        export_format="glb",
        max_tex_size=256,
        include_props=True,
        all_variations=False,
        guids={3174, 3310},
        skip_rda_extract=True,
        workers=2,
    )

    assert seq_stats["exported"] == 2 and seq_stats["failed"] == 0
    assert par_stats["exported"] == 2 and par_stats["failed"] == 0
    assert list(seq_results.keys()) == list(par_results.keys())

    for key in seq_results:
        seq_res = seq_results[key]
        par_res = par_results[key]
        assert par_res.mesh_count == seq_res.mesh_count
        assert par_res.skipped_meshes == seq_res.skipped_meshes
        assert par_res.glb_path is not None and par_res.glb_path.exists()
        gltf: Any = GLTF2().load(str(par_res.glb_path))  # type: ignore[no-untyped-call]
        assert gltf is not None and gltf.meshes and len(gltf.meshes) >= 1


def test_rdm_converter_thread_safe_dedup(tmp_path: Path) -> None:
    """Concurrent conversions of the same .rdm path must invoke rdm4-bin only once."""
    cache_dir = tmp_path / "cache"
    converted_dir = tmp_path / "converted"
    src_rdm = cache_dir / "data/base/test.rdm"
    src_rdm.parent.mkdir(parents=True)
    src_rdm.write_bytes(b"fake-rdm")
    fake_bin = tmp_path / "rdm4-bin.exe"
    fake_bin.write_bytes(b"")

    converter = RdmConverter(fake_bin, cache_dir, converted_dir=converted_dir)
    call_count = 0

    def _fake_run(cmd: list[str], **_kwargs: Any) -> None:
        nonlocal call_count
        call_count += 1
        out_dir = Path(cmd[cmd.index("-o") + 1])
        (out_dir / "test.glb").write_bytes(b"fake-glb")

    with (
        patch("assetextractor.conversion.models.rdm_converter.subprocess.run", side_effect=_fake_run),
        ThreadPoolExecutor(max_workers=6) as pool,
    ):
        results = list(pool.map(converter.convert, ["data/base/test.rdm"] * 12))

    assert call_count == 1
    assert all(p is not None and p.exists() for p in results)


def test_export_multiple_buildings_parallel(assets: AssetCache, config: Config, tmp_path: Path) -> None:
    """Parallel export of multiple buildings produces valid GLBs for every variation."""
    try:
        resolve_tool_paths(config)
    except FileNotFoundError:
        pytest.skip("External 3D tools (rdm4-bin, texconv, FileDBReader) not installed")

    results, stats = export_building_models(
        assets,
        config,
        tmp_path,
        export_format="glb",
        max_tex_size=512,
        include_props=True,
        all_variations=False,
        guids={3174, 3310},
        skip_rda_extract=True,
        workers=4,
    )
    assert stats["exported"] == 2
    assert stats["failed"] == 0
    for key in ((3174, 0), (3310, 0)):
        res = results[key]
        assert res.glb_path is not None and res.glb_path.exists()
        gltf: Any = GLTF2().load(str(res.glb_path))  # type: ignore[no-untyped-call]
        assert gltf is not None and len(gltf.meshes) >= 1
