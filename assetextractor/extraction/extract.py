#!/usr/bin/env python3
"""
Dynamic extraction script for Anno RDA files using RDAConsole.exe.

This script extracts:
- All files from config.rda
- All icon files from ui.rda and patch RDAs
- All *.ifo, *.cfg, and *.prp files from all base, DLC, and patch graphics RDA files

Also provides targeted on-demand extraction (`RDAExtractor.extract_paths`) for
fetching only the specific .rdm and .dds files required by selected buildings.

Usage:
    uv run python -m assetextractor.extraction.extract [config_path]
"""

import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import List, TypedDict

from assetextractor.extraction.utils import Config

# Safe upper bound on total command-line length for Windows CreateProcess (~32 KB limit).
_MAX_CMD_LENGTH = 6000


class RDAFileGroups(TypedDict):
    config: list[Path]
    ui: list[Path]
    graphics: list[Path]
    patches: list[Path]


def _patch_sort_key(rda_file: Path) -> tuple[int, str]:
    """Sort zz_patchfiles_*.rda numerically so later patches always overwrite earlier ones."""
    match = re.search(r"(\d+)$", rda_file.stem.lower())
    return (int(match.group(1)) if match else 0, rda_file.stem.lower())


def _normalize_rel_path(path: str | Path) -> str:
    """Normalize a game-relative path to lowercase POSIX form without leading slashes."""
    return str(path).replace("\\", "/").lstrip("/").lower()


class RDAExtractor:
    """Handles extraction of RDA files using RDAConsole.exe."""

    def __init__(self, config: Config):
        self.config = config
        self.rda_console_path = Path("./RDAConsole/RDAConsole.exe").resolve()
        self.main_data_path = self.config.game_path / "maindata"

        # Ensure cache directory exists
        self.config.cache_path.mkdir(parents=True, exist_ok=True)

    def check_rda_console(self) -> bool:
        """Check if RDAConsole.exe is available and working."""
        if not self.rda_console_path.exists():
            print(f"Error: RDAConsole.exe not found at {self.rda_console_path}")
            print("Please ensure RDAConsole is installed in the repository root.")
            return False

        try:
            subprocess.run([str(self.rda_console_path)], capture_output=True, text=True, timeout=10)
            return True
        except (subprocess.TimeoutExpired, subprocess.SubprocessError) as e:
            print(f"Error testing RDAConsole: {e}")
            return False

    def find_rda_files(self) -> RDAFileGroups:
        """Find all relevant RDA files in main data directory."""
        if not self.main_data_path.exists():
            print(f"Error: Main data directory not found at {self.main_data_path}")
            return {key: [] for key in RDAFileGroups.__annotations__}  # type: ignore

        rda_files: RDAFileGroups = {"config": [], "ui": [], "graphics": [], "patches": []}

        for rda_file in sorted(self.main_data_path.glob("*.rda")):
            name = rda_file.stem.lower()
            if name == "config" or name == "data33":  # data33 is last rda file of Anno 1800
                rda_files["config"].append(rda_file)
            elif name == "ui":
                rda_files["ui"].append(rda_file)
            elif name.startswith("graphics") or name == "shared_configs" or "_graphics" in name:
                rda_files["graphics"].append(rda_file)
            # Patch files contain updated UI icons, metadata (.ifo/.cfg/.prp), and patched assets.
            elif name.startswith("zz_patchfiles"):
                rda_files["patches"].append(rda_file)

        rda_files["patches"].sort(key=_patch_sort_key)
        return rda_files

    def run_rda_console(self, args: List[str]) -> bool:
        """Execute RDAConsole with given arguments."""
        cmd = [str(self.rda_console_path), *args]
        print(f"Running: {' '.join(cmd)}")

        try:
            # Spawn in a new console (RDAConsole calls Console.Clear(), which needs a
            # real console buffer). Do NOT use shell=True: it routes the call through
            # cmd.exe, which mangles regex metacharacters in --filter (e.g. the "|" in
            # an alternation becomes a pipe operator), corrupting the filter.
            subprocess.run(
                cmd,
                check=True,
                creationflags=subprocess.CREATE_NEW_CONSOLE if hasattr(subprocess, "CREATE_NEW_CONSOLE") else 0,
            )
            return True
        except subprocess.CalledProcessError as e:
            print(f"RDAConsole failed with exit code {e.returncode}")
            return False

    def extract_config_rda(self, rda_file: Path) -> bool:
        """Extract all files from config.rda."""
        print(f"\nExtracting all files from {rda_file.name}...")

        output_dir = self.config.cache_path
        args = [
            "extract",
            "-f",
            str(rda_file),
            "-y",  # Overwrite without prompting
            "-o",
            str(output_dir),
        ]

        return self.run_rda_console(args)

    def extract_ui_icons(self, rda_file: Path) -> bool:
        """Extract files containing 'icon' in path from ui.rda or any other .rda file that might contain icons."""
        print(f"\nExtracting icon files from {rda_file.name}...")

        output_dir = self.config.cache_path
        args = [
            "extract",
            "-f",  # Filename (can be multiple)
            str(rda_file),
            "-y",  # Overwrite without prompting
            "-o",  # Output path.
            str(output_dir),
            "--filter",
            # Whitelist only the .dds actually consumed downstream. Two clauses:
            #  1) everything under an "icon_content/" dir -- all asset-browser icons,
            #     including non-"icon_"-prefixed ones like portrait_resident_*;
            #  2) icons living OUTSIDE icon_content, matched by file name:
            #       icon_*          - cdlc*/ornaments/, main/icons/ attribute icons, ...
            #       achievement_*   - achievement icons
            #       artwork_deity_* - deity portraits (features/religion/); other
            #                         artwork_ (fullscreen splash art) is excluded
            # Everything else in data/ui (backgrounds, fullscreen images, decorations,
            # studio atlases, ...) is never displayed, so it is dropped -- cutting the
            # cache from ~9 GB to ~2 GB.
            r"^data/ui/(?:.*/icon_content/.*|.*/(?:icon|achievement|artwork_deity)_[^/]*)\.dds$",
        ]

        return self.run_rda_console(args)

    def extract_graphics_metadata(self, rda_file: Path) -> bool:
        """Extract *.ifo, *.cfg, and *.prp files from graphics or patch RDA files."""
        print(f"\nExtracting .ifo/.cfg/.prp files from {rda_file.name}...")

        output_dir = self.config.cache_path
        args = [
            "extract",
            "-f",
            str(rda_file),
            "-y",  # Overwrite without prompting
            "-n",  # Suppress per-file RDA explorer output for speed
            "-o",
            str(output_dir),
            "--filter",
            r".*\.(ifo|cfg|prp)$",
        ]

        return self.run_rda_console(args)

    def extract_graphics_ifo(self, rda_file: Path) -> bool:
        """Extract graphics metadata (.ifo, .cfg, .prp) from a graphics RDA file."""
        return self.extract_graphics_metadata(rda_file)

    def _candidate_rdas_for_prefix(self, prefix: str, rda_files: RDAFileGroups) -> list[Path]:
        """Map a normalized relative-path prefix (e.g. 'data/dlc03') to candidate RDAs."""
        graphics = rda_files["graphics"]
        patches = rda_files["patches"]
        by_stem = {r.stem.lower(): r for r in graphics}

        if prefix.startswith("data/dlc") or prefix.startswith("data/cdlc"):
            # Extract pack token like "dlc03" or "cdlc01"
            parts = prefix.split("/")
            pack = parts[1] if len(parts) > 1 else ""
            matched = [r for r in graphics if r.stem.lower().startswith(f"{pack}_graphics")]
            if matched:
                return [*matched, *patches]

        if prefix.startswith("data/ui"):
            return [*rda_files["ui"], *patches]

        # Narrow base graphics paths to their matching archive when unambiguous.
        if prefix.startswith("data/base/graphics/"):
            subdir = prefix.split("/", 3)[3]
            direct_map = {
                "roman": ["graphics_roman", "graphics_skins", "graphics_library"],
                "celtic": ["graphics_celtic", "graphics_skins", "graphics_library"],
                "roman_celtic": ["graphics_roman_celtic", "graphics_skins", "graphics_library"],
                "library": ["graphics_library", "graphics_misc", "graphics_engine"],
                "engine": ["graphics_engine", "graphics_misc"],
                "misc": ["graphics_misc", "graphics_library"],
                "skins": ["graphics_skins", "graphics_roman", "graphics_celtic"],
            }
            if subdir in direct_map:
                matched = [by_stem[s] for s in direct_map[subdir] if s in by_stem]
                if matched:
                    return [*matched, *patches]

        # Base / shared fallback: exclude portrait and ui archives for speed.
        base_graphics = [
            r
            for r in graphics
            if r.stem.lower() not in {"graphics_portrait", "graphics_ui"} and "_graphics" not in r.stem.lower()
        ]
        return [*base_graphics, *patches]

    def _bucket_key_for_path(self, rel_path: str) -> str:
        """Return the archive routing bucket for a normalized game-relative path."""
        parts = rel_path.split("/")
        if len(parts) >= 2 and parts[0] == "data":
            second = parts[1]
            if second.startswith("dlc") or second.startswith("cdlc") or second == "ui":
                return f"data/{second}"
            if second == "base" and len(parts) >= 4 and parts[2] == "graphics":
                return f"data/base/graphics/{parts[3]}"
        return "data/base"

    def _chunk_paths_for_filter(self, paths: list[str], base_cmd_len: int) -> list[str]:
        """Split escaped paths into case-insensitive regex chunks under _MAX_CMD_LENGTH."""
        chunks: list[str] = []
        current: list[str] = []
        current_len = base_cmd_len + 10  # overhead for "(?i)^(?:)$"

        for rel_path in paths:
            escaped = re.escape(rel_path)
            addition = len(escaped) + (1 if current else 0)
            if current and current_len + addition > _MAX_CMD_LENGTH:
                chunks.append(f"(?i)^(?:{'|'.join(current)})$")
                current = [escaped]
                current_len = base_cmd_len + 10 + len(escaped)
            else:
                current.append(escaped)
                current_len += addition

        if current:
            chunks.append(f"(?i)^(?:{'|'.join(current)})$")

        return chunks

    def extract_paths(self, rel_paths: Iterable[str | Path], *, force: bool = False) -> bool:
        """Extract only the specified game-relative files (e.g., .rdm, .dds) on demand.

        Parameters
        ----------
        rel_paths : Iterable[str | Path]
            Game-relative paths starting with ``data/...``.
        force : bool, optional
            Re-extract even if the file already exists under ``config.cache_path``.

        Returns
        -------
        bool
            True if all extraction commands succeeded.
        """
        normalized_unique = sorted({_normalize_rel_path(p) for p in rel_paths if str(p).strip()})
        if not normalized_unique:
            return True

        missing: list[str] = []
        for rel in normalized_unique:
            if force or not (self.config.cache_path / rel).exists():
                missing.append(rel)

        if not missing:
            return True

        if not self.check_rda_console():
            return False

        rda_files = self.find_rda_files()
        if not any(rda_files.values()):
            print(f"No RDA files found in {self.main_data_path}")
            return False

        # Group missing paths per target RDA archive to avoid scanning unrelated 20 GB RDAs.
        rda_to_paths: dict[Path, list[str]] = {}
        for rel in missing:
            bucket = self._bucket_key_for_path(rel)
            for rda in self._candidate_rdas_for_prefix(bucket, rda_files):
                rda_to_paths.setdefault(rda, []).append(rel)

        # Preserve deterministic ordering: base/DLC graphics first, then sorted patch RDAs.
        ordered_rdas = sorted(
            rda_to_paths.keys(),
            key=lambda p: (1 if p.stem.lower().startswith("zz_patchfiles") else 0, _patch_sort_key(p)),
        )

        print(f"Targeted extraction: {len(missing)} missing file(s) across {len(ordered_rdas)} RDA archive(s).")
        success = True
        for rda in ordered_rdas:
            # Filter out files that an earlier archive already extracted (unless force=True).
            paths_for_rda = [
                p for p in sorted(set(rda_to_paths[rda])) if force or not (self.config.cache_path / p).exists()
            ]
            # Still scan patch RDAs for already-requested paths so patches override base files.
            if rda.stem.lower().startswith("zz_patchfiles"):
                paths_for_rda = sorted(set(rda_to_paths[rda]))
            if not paths_for_rda:
                continue

            base_args = ["extract", "-f", str(rda), "-y", "-n", "-o", str(self.config.cache_path), "--filter"]
            base_len = len(str(self.rda_console_path)) + sum(len(a) + 3 for a in base_args)
            for regex in self._chunk_paths_for_filter(paths_for_rda, base_len):
                if not self.run_rda_console([*base_args, regex]):
                    success = False

        return success

    def extract_all(self) -> bool:
        """Run complete extraction process."""
        print("Starting RDA extraction process...")

        if not self.check_rda_console():
            return False

        rda_files = self.find_rda_files()

        if not any(rda_files.values()):
            print(f"No RDA files found in {self.main_data_path}")
            return False

        success = True

        # Extract config.rda files
        for config_rda in rda_files["config"]:
            if not self.extract_config_rda(config_rda):
                success = False

        # Extract icon files from ui.rda files
        for ui_rda in rda_files["ui"]:
            if not self.extract_ui_icons(ui_rda):
                success = False

        # Extract .ifo/.cfg/.prp files from all base and DLC graphics RDA files
        for graphics_rda in rda_files["graphics"]:
            if not self.extract_graphics_metadata(graphics_rda):
                success = False

        # Extract icon files and updated metadata (.ifo/.cfg/.prp) from sorted patch RDA files
        for patch_rda in rda_files["patches"]:
            if not self.extract_ui_icons(patch_rda):
                success = False
            if not self.extract_graphics_metadata(patch_rda):
                success = False

        if success:
            print("\n[OK] Extraction completed successfully!")
            print(f"Files extracted to: {self.config.cache_path}")
        else:
            print("\n[FAILED] Some extractions failed. Check the output above.")

        return success


def main():
    """Main entry point."""
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.json"

    try:
        config = Config.from_json(config_path)
        extractor = RDAExtractor(config)
        success = extractor.extract_all()
        sys.exit(0 if success else 1)

    except Exception as e:
        print(f"Error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
