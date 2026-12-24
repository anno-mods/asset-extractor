"""Unit and integration tests for the Anno 117 3D model conversion pipeline."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
from pygltflib import GLTF2  # type: ignore[import-untyped]

from assetextractor.conversion.models.cfg_parser import (
    make_transform_matrix,
    parse_cfg_scene,
    resolve_rdm_rel_path,
    sanitize_anno_xml,
    texture_dds_candidates,
)
from assetextractor.conversion.models.export_models import export_building_models
from assetextractor.conversion.models.setup_tools import resolve_tool_paths
from assetextractor.conversion.models.texture_converter import pack_normal_and_gloss, pack_orm_texture

if TYPE_CHECKING:
    from pathlib import Path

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
