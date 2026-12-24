# Implementation Notes

## Key Concepts

- **Asset Resolution** — the parser resolves all inheritance, so `asset.print_tree()` prints the complete resolved definition.
- **Meta Definitions** — every attribute has metadata in `properties-toolone.xml` defining data types and constraints.
- **Datasets** — ordered collections of string literals (enum-like) referenced by some attributes.
- **GUID System** — assets are identified by unique GUIDs at `Values/Standard/GUID`.

## RDA Extraction

- Uses `RDAConsole.exe` via subprocess.
- Subprocess invocation spawns with `CREATE_NEW_CONSOLE` (RDAConsole requires a real console buffer). Do **not** use `shell=True`: `cmd.exe` mangles regex metacharacters like `|` in `--filter` patterns.
- Extraction strategy:
  - All files from `config.rda`
  - Icon files from `ui.rda` and `zz_patchfiles_*.rda`
  - `.ifo`, `.cfg`, and `.prp` metadata from all base, DLC/CDLC graphics (`_graphics` in name), and numerically sorted `zz_patchfiles_*.rda` archives (filter `.*\.(ifo|cfg|prp)$`)
  - On-demand `.rdm`/`.dds` extraction via `RDAExtractor.extract_paths()` with archive subdir routing, `(?i)` case-insensitive matching, and 6,000-character command-line chunking (never bulk-extract graphics archives).

## Attribute Parsing Pitfalls

- **ReferenceAttribute recursion** — never iterate `ReferenceAttribute` inside recursive walkers; cycles cause infinite loops. Track visited GUIDs.
- **FileNameAttribute path resolution** — DDS/image lookup includes fallbacks across alternate subfolders; do not reimplement the path logic.
- **Boolean parsing** — Anno's boolean representations are non-standard; use `parse_bool()` from `attributes.py`.
- **FloatOrPercental** — values may be raw floats or percentages depending on context; check `is_percental` before formatting.

## Asset Iteration Patterns

- **Safe iteration** — copy to a list before iterating: `list(assets)` / `list(assets.templates)` (see `convert.py`). The cache may mutate during inheritance/reference resolution.
- **AssetCache** — unified access to assets and templates; prefer it over scanning template groups directly.
- **Inspecting assets** — `asset.print_tree()` shows the fully resolved inheritance chain.
