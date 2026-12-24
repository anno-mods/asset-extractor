# Buildings JSON & Parallel 3D Model Export

This guide covers two related pipelines for web applications (e.g., Three.js viewers and layout planners):

1. **Buildings JSON Exporter** (`assetextractor/conversion/statistics/building_extractor.py`) — exports all player-buildable Anno 117 buildings with localized metadata, costs, maintenance, gameplay details, `.ifo`-derived footprint dimensions, and 3D model URLs.
2. **Parallel 3D Model Export Pipeline** (`assetextractor/conversion/models/`) — extracts on-demand `.rdm` meshes and `.dds` textures from game RDA archives, converts them using `rdm4-bin` and `texconv`, packs glTF 2.0 PBR materials, and exports web-ready `.glb` (default) or `.obj` (+ `material.mtl` + PNGs) models in parallel across all visual variations and props.

---

## Prerequisites & Setup

### 1. Install Python Dependencies

Install the optional `models` extra (combine with `dev`, `images`, or `jupyter` so existing extras are preserved):

```bash
uv sync --extra models

# Recommended full environment (keeps dev tools, Wand icons, and Jupyter)
uv sync --dev --extra models --extra images --extra jupyter
```

This installs `pygltflib>=1.16`, `trimesh>=4.0`, `Pillow>=10.0`, and `numpy>=1.26`.

### 2. Download External Conversion Binaries

The 3D pipeline uses three Windows CLI binaries from official GitHub Releases:

- **`rdm4-bin.exe`** (`lukts30/rdm4`) — converts proprietary `.rdm` meshes to glTF/GLB.
- **`texconv.exe`** (`microsoft/DirectXTex`) — decodes DirectX BC5/BC7 `.dds` textures to PNG (falls back to ImageMagick `magick` if needed).
- **`FileDBReader.exe`** (`anno-mods/FileDBReader`) — decodes binary FileDB `.prp` prop files if encountered.

Download and install all three into `./tools/` automatically:

```bash
uv run python -m assetextractor.conversion.models.setup_tools
```

`tools/` is gitignored. Binaries are resolved in order: explicit path in `config.json` → `tools_dir` (`./tools` by default) → system `PATH`.

### 3. Optional `config.json` Keys

Existing `config.json` files continue to work without changes. To override defaults, add any of these optional keys (relative paths resolve from the `config.json` directory):

```json
{
    "game_path": "D:/Anno 117 - Pax Romana",
    "cache_path": ".cache",
    "assetbrowser_dir": "results/assetbrowser",
    "models_dir": "results/models",
    "tools_dir": "tools",
    "rdm4_path": "tools/rdm4/rdm4-windows-x64/rdm4-bin.exe",
    "texconv_path": "tools/texconv/texconv.exe",
    "filedb_reader_path": "tools/FileDBReader/FileDBReader/FileDBReader.exe"
}
```

---

## End-to-End CLI Workflow

Always run scripts as modules from the repository root using `uv run python -m ...`:

```bash
# 1. Download external conversion tools (one-time setup)
uv run python -m assetextractor.conversion.models.setup_tools

# 2. Extract configs, UI icons, and .ifo/.cfg/.prp metadata across base, DLC, and patch RDAs
uv run python -m assetextractor.extraction.extract

# 3. Export all player-buildable buildings JSON (default output: results/tables/buildings_en.json)
uv run python -m assetextractor.conversion.statistics.building_extractor \
  --output results/tables/buildings_en.json --language english --model-format glb

# 4. Export 3D building models in parallel (default format: glb, all variations & props included)
uv run python -m assetextractor.conversion.models.export_models \
  --output results/models --format glb --max-tex-size 1024
```

---

## CLI Reference

### `setup_tools`

```bash
uv run python -m assetextractor.conversion.models.setup_tools [OPTIONS]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--tools-dir TOOLS_DIR` | `tools` | Directory to install binaries into. |
| `--force` | `false` | Re-download even if binaries already exist. |

### `building_extractor`

```bash
uv run python -m assetextractor.conversion.statistics.building_extractor [OPTIONS]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--config CONFIG` | `config.json` | Path to `config.json`. |
| `--output OUTPUT` | `results/tables/buildings_en.json` | Output JSON file path. |
| `--language LANGUAGE` | `english` | Localization language. |
| `--icon-base-path ICON_BASE_PATH` | `None` | Optional web URL prefix for icon paths. |
| `--model-base-path MODEL_BASE_PATH` | `models` | Optional web URL prefix for 3D model URLs. |
| `--model-format {glb,obj}` | `glb` | Model format extension to reference in JSON URLs. |
| `--export-icons EXPORT_ICONS` | `None` | Optional directory to batch-export WebP icons. |

### `export_models`

```bash
uv run python -m assetextractor.conversion.models.export_models [OPTIONS]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--config CONFIG` | `config.json` | Path to `config.json`. |
| `--output OUTPUT` | `config.models_dir` or `results/models` | Output directory for exported models. |
| `--format {glb,obj,both}` | `glb` | Output 3D format (`.glb`, `.obj` + `material.mtl`, or both). |
| `--max-tex-size MAX_TEX_SIZE` | `1024` | Maximum texture dimension in pixels (`0` disables resizing). |
| `--workers WORKERS` | `min(cpu_count, 4)` | Parallel worker count (`1` disables parallelism). |
| `--guids [GUIDS ...]` | `None` | Optional subset of building GUIDs to export. |
| `--templates [TEMPLATES ...]` | `None` | Optional template name filter (e.g., `Production`). |
| `--limit LIMIT` | `None` | Optional maximum number of buildings to export. |
| `--no-props` | `false` | Exclude prop sub-`.cfg`/`.prp` meshes. |
| `--no-decals` | `false` | Exclude terrain ground placement decals. |
| `--first-variation-only` | `false` | Export only variation `0` per building. |
| `--skip-rda-extract` | `false` | Use only `.rdm`/`.dds` files already in `.cache`. |
| `--language LANGUAGE` | `english` | Localization language. |
| `--json-output JSON_OUTPUT` | `None` | Optionally write `buildings_en.json` after exporting models. |

---

## Common CLI Recipes

```bash
# Export specific buildings (Bakery, Warehouse, Plebeian Residence + all 7 variations) to GLB with 4 workers
uv run python -m assetextractor.conversion.models.export_models \
  --guids 3174 3310 3141 --format glb --max-tex-size 512 --workers 4 --output results/models

# Export both GLB and OBJ (+ material.mtl + PNG textures) for inspection
uv run python -m assetextractor.conversion.models.export_models \
  --guids 3174 3310 --format both --output results/models --max-tex-size 1024

# Export only production buildings, lean web textures, main mesh only (no props)
uv run python -m assetextractor.conversion.models.export_models \
  --templates Production --max-tex-size 512 --no-props --output results/models

# Export models and write matching buildings JSON in a single run
uv run python -m assetextractor.conversion.models.export_models \
  --output results/models --format glb --max-tex-size 512 \
  --json-output results/tables/buildings_en.json

# Export sequentially (useful for debugging or small warm-cache batches)
uv run python -m assetextractor.conversion.models.export_models \
  --guids 3174 --workers 1 --output results/models
```

---

## Buildings JSON Schema & Discovery Rules

`BuildingExtractor` discovers **player-buildable** buildings by traversing:

1. All `ConstructionCategory` build-menu trees (recursively expanding nested `ConstructionCategory` and `ProductionChain` assets).
2. `HarborWarehouse` and `ProductionModuleSilo` templates (not always direct menu entries).
3. BFS expansion of `Upgradable.PossibleUpgrades[*].UpgradeGUID` (residences, warehouses, harbor warehouses), `Monument.UpgradeTarget` (Colosseum/Hippodrome phases), and `ModuleOwner.ConstructionOptions[*].ModuleGUID` / `ModuleOwner.ModuleLimits` (fields, pastures, silos).
4. Exclusion filters removing pirate, NPC, quest, deprecated, campaign-only, ghost, preview, debug, and dummy assets.

Each entry in the output JSON is keyed by `str(guid)` and includes:

- **Identity & metadata**: `guid`, `name`, `canonical_name`, `title`, `description`, `template`, `template_group`, `building_type`, `category_name`, `regions`, `origin`, `dlc_unlocks`, `icon_url`, `construction_groups`.
- **In-game size (`size`)** from `.ifo` model data (`Asset.building_footprint`):
  ```json
  "size": {
    "width": 4,
    "length": 5,
    "height": 3.9476,
    "center_offset": [0.1823, 1.208, 0.0828],
    "source": "build_blocker"
  }
  ```
  `source` is one of `build_blocker`, `bounding_box`, `filename`, `asset_name`, `custom`, `modular_default`, or `fallback`.
- **Gameplay stats**: `costs`, `maintenance`, `hitpoints`, `is_unique`, `effects`, `effect_radius`, plus optional template blocks (`factory`, `residence`, `public_service`, `warehouse`, `ornament`).
- **Model variations (`models`)**:
  ```json
  "models": [
    {
      "variation_index": 0,
      "cfg_path": "data/base/graphics/roman/buildings/production/food/bread/food_bread.cfg",
      "ifo_path": "data/base/graphics/roman/buildings/production/food/bread/food_bread.ifo",
      "model_url": "models/production_bakery_latium_3174_v0.glb"
    }
  ]
  ```
  Exported `.obj` URLs use `<stem>/<stem>.obj` alongside `material.mtl` and PNG texture files inside each variation subfolder.

---

## 4-Stage Parallel Pipeline Architecture

Because multiple buildings share prop `.cfg` files, `.rdm` meshes, and `.dds` texture atlases, `export_building_models()` runs four race-free stages:

1. **Stage 1 — Parse `.cfg` Scene Graphs (`ThreadPoolExecutor`)**
   Parses all variation `.cfg` files concurrently using a shared lock-guarded XML cache (`xml_cache` + `xml_lock`) so shared prop `.cfg` files are read and sanitized once. Output is deterministically sorted by `(guid, variation_index)`.
2. **Stage 2 — Targeted RDA Extraction (Sequential)**
   Runs `dependency_resolver.ensure_scene_dependencies()` in two passes (Pass 1: missing `.rdm` + primary `_0.dds`; Pass 2: fallback `.dds`/`_1.dds` only when missing). Kept sequential so `zz_patchfiles_*.rda` always overwrite base/DLC archives in strict order without disk/console thrashing.
3. **Stage 3 — Batch Subprocess Conversion (`ThreadPoolExecutor`)**
   Deduplicates all unique `.rdm` meshes and resolved `.dds` textures, then invokes `rdm4-bin.exe` (`RdmConverter.convert_many`) and `texconv.exe` (`TextureConverter.decode_many`) concurrently with per-path locks. Outputs are cached under `.cache/_converted_rdm/` and `.cache/_converted_tex/`.
4. **Stage 4 — Variation Assembly & Export (`ProcessPoolExecutor`)**
   Assembles disjoint per-variation outputs across worker processes, each with its own `RdmConverter` and `TextureConverter`. Materials are cached only within each variation (and freed with `gc.collect()` afterward), and repeated mesh+material placements are instanced so heavy wonders stay within memory limits. Runs inline in the main process when `workers == 1` or only 1 variation is requested (avoiding Windows `spawn` overhead). Live progress prints via `as_completed()`, per-variation errors are isolated without aborting the batch, and total timing prints as `parse / extract / convert / assemble / total`.

> **Tip:** For small warm-cache batches (1–2 buildings), `--workers 1` can be slightly faster than spawning worker processes on Windows. Parallel execution pays off on multi-variation buildings and full exports (e.g., 9 variations / 853 meshes exported in ~19.5s with `--workers 4`).

---

## Anno 117 Format & PBR Notes

- **Model & texture paths**: `.cfg` `<Models>` reference `.fbx` paths (stored as `.rdm` in RDAs), and material textures reference `.tga`/`.psd`/`.png` paths (stored as `*_0.dds` LOD0, `*.dds`, or `*_1.dds` in RDAs).
- **Props**: Anno 117 props are typically `.cfg` files under `<Files>` (legacy `<PropContainers>`/`.prp` via `FileDBReader` are also supported).
- **XML quirks**: Designer suffixes like `<Common [PhysicallyBasedSubstance]>` are stripped before parsing via `sanitize_anno_xml()`.
- **Non-sequential material slots**: `rdm4-bin` preserves exact `.rdm` primitive material indices (e.g., `[0, 2, 3, 1, 4]`); `gltf_assembler.py` reads them directly from `pygltflib.GLTF2`.
- **PBR channel packing**:
  - `*_norm_0.dds`: R/G = tangent-space normal XY (B unused → Z reconstructed), A = Glossiness (`Roughness = 1 - A * glossiness_factor`).
  - `*_metal_0.dds`: R/G/B = Metallic, A = Ambient Occlusion → packed into glTF 2.0 ORM (`R=AO`, `G=Roughness`, `B=Metallic`).
- **Ground placement decals**: `<Decals><Config>` (`Type == "Terrain"`) are emitted as `+Y`-up ground quads at `y = -0.002` with verified Anno 117 UV orientation and `BLEND` alpha for soft border fadeout (disable with `--no-decals`).
- **Alpha cutout & transparency**: `ShaderID=23` (vegetation), cutout shaders (`4`/`5`), and `ShaderID=8` foliage/prop textures with diffuse alpha cutouts automatically preserve RGBA diffuse textures and export glTF `alphaMode: "MASK"` with `alphaCutoff` and `doubleSided` where appropriate.
- **Vertex normals**: GLB export runs with `include_normals=True, unitize_normals=True` so Three.js PBR shading and glTF validators receive valid unitized `NORMAL` attributes.
- **Coordinate alignment**: Verified 1:1 between `food_bakery.cfg` `<AABBMin>/<AABBMax>` and `rdm4-bin` Y-up GLB bounds (`[-1.5925, -0.1776, -1.8979]..[1.7963, 1.0961, 2.0963]` vs `[-1.5928, -0.1776, -1.8975]..[1.7959, 1.0957, 2.0957]`) — no X-axis mirroring or rescaling required.

---

## Python API Example

```python
from pathlib import Path

from assetextractor.conversion.models.export_models import export_building_models
from assetextractor.conversion.statistics.building_extractor import BuildingExtractor
from assetextractor.extraction.utils import Config
from assetextractor.parsing.core.assets import AssetCache

config = Config.from_json("config.json")
assets = AssetCache.load(config)

# Cached building footprint directly on any Asset
bakery = assets.get(3174)
if bakery is not None:
    print(bakery.building_size)       # (4, 5)
    print(bakery.building_footprint)  # BuildingFootprint(width=4, length=5, height=3.9476, ...)

# Export player-buildable buildings JSON
extractor = BuildingExtractor(assets, language="english")
extractor.save_to_json(Path("results/tables/buildings_en.json"), model_base_path="models", model_format="glb")

# Export 3D models in parallel
results, stats = export_building_models(
    assets,
    config,
    Path("results/models"),
    export_format="glb",
    max_tex_size=512,
    include_props=True,
    all_variations=True,
    guids={3174, 3310},
    workers=4,
)
print(stats)
```
