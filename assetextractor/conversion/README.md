# Asset Conversion Tools

This directory contains various converters that transform parsed Anno game data into different formats for analysis and use in external applications.

## Available Converters

### Statistics (`statistics/`)
**Purpose:** Simple extraction and saving of asset data (items, patrons, ornaments, production chains, specialists, fertility sets, and player-buildable buildings with `.ifo` sizes).
`item_extractor` is an advanced example that processes pools, buff attributes and trigger conditions. Since the code is AI generated it is very lengthy.
`building_extractor.py` exports all player-buildable buildings with `.ifo` dimensions and 3D model URLs.

**What you can learn:**
- Recursive attribute traversal techniques while avoiding infinite loops (ReferenceAttribute handling)

### Models (`models/`)
**Purpose:** Parallel 4-stage pipeline that extracts required `.rdm`/`.dds` files on demand, converts meshes via `rdm4-bin` and textures via `texconv`, packs glTF 2.0 PBR materials, and exports web-ready `.glb` (default) or `.obj` (+ `material.mtl`) models across all visual variations and props.

See [docs/buildings_and_models.md](../../docs/buildings_and_models.md) for full setup, CLI reference, and pipeline architecture.

### Asset Browser (`assetbrowser/`)
**Purpose:** Generates interactive HTML pages for browsing game assets and templates.

**What you can learn:**
- How to iterate safely through assets using `list(assets)` and `list(assets.templates)` patterns
- Jinja2 template usage for rendering asset data into HTML with proper escaping
- Basic asset-to-HTML conversion workflow with CSS styling and file organization

### Calculator (`calculator/`)
**Purpose:** Extracts game data into JSON format for the Anno 117 production calculator web application.

**What you can learn:**
- Complex asset data extraction patterns for production chains, population needs, and building effects
- How to resolve asset relationships (producers, consumers, buff targets) across the entire game data
- JSON schema generation for type-safe data exchange with external applications
- Reading images and encoding them as base64
- Extracting texts with all localizations

## Usage Examples

Each converter can be run independently as a module from the repository root:
- **Asset Browser**: `uv run python main.py`
- **Calculator**: Open and run `calculator/conversion_calculator.ipynb`
- **Statistics**: Open and run notebooks in `statistics/` directory
- **Buildings JSON**: `uv run python -m assetextractor.conversion.statistics.building_extractor --output results/tables/buildings_en.json`
- **3D Model Export**: `uv run python -m assetextractor.conversion.models.export_models --output results/models --format glb --workers 4`

See individual converter directories and [docs/buildings_and_models.md](../../docs/buildings_and_models.md) for detailed usage instructions.
