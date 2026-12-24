"""Download and locate external 3D conversion binaries (rdm4-bin, texconv, FileDBReader).

Usage:
    uv run python -m assetextractor.conversion.models.setup_tools [--tools-dir tools] [--force]
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import sys
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from assetextractor.extraction.utils import Config

USER_AGENT = "asset-extractor"


@dataclass(frozen=True)
class ToolSpec:
    """Metadata describing a downloadable GitHub release tool."""

    key: str
    repo: str
    asset_name: str
    exe_name: str
    subdir: str
    is_zip: bool


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="rdm4",
        repo="lukts30/rdm4",
        asset_name="rdm4-windows-x64.zip",
        exe_name="rdm4-bin.exe",
        subdir="rdm4",
        is_zip=True,
    ),
    ToolSpec(
        key="texconv",
        repo="microsoft/DirectXTex",
        asset_name="texconv.exe",
        exe_name="texconv.exe",
        subdir="texconv",
        is_zip=False,
    ),
    ToolSpec(
        key="filedb_reader",
        repo="anno-mods/FileDBReader",
        asset_name="FileDBReader.zip",
        exe_name="FileDBReader.exe",
        subdir="FileDBReader",
        is_zip=True,
    ),
)


@dataclass(frozen=True)
class ToolPaths:
    """Resolved absolute paths to external conversion binaries."""

    rdm4_bin: Path
    texconv: Path
    filedb_reader: Path


def _find_exe_in_dir(directory: Path, exe_name: str) -> Path | None:
    """Locate an executable directly or nested inside a directory."""
    if not directory.exists():
        return None
    direct = directory / exe_name
    if direct.exists():
        return direct.resolve()
    target_lower = exe_name.lower()
    for match in directory.rglob("*.exe"):
        if match.name.lower() == target_lower:
            return match.resolve()
    return None


def _resolve_single_tool(
    explicit: Path | None, tools_dir: Path, spec: ToolSpec, *, required: bool = True
) -> Path | None:
    """Resolve a single tool from explicit config path, tools_dir, or PATH."""
    if explicit is not None:
        if explicit.exists():
            return explicit.resolve()
        if required:
            raise FileNotFoundError(
                f"Configured {spec.key} binary not found at {explicit}. "
                "Update config.json or run: uv run python -m assetextractor.conversion.models.setup_tools"
            )
        return None

    local = _find_exe_in_dir(tools_dir / spec.subdir, spec.exe_name)
    if local is not None:
        return local

    on_path = shutil.which(spec.exe_name)
    if on_path is not None:
        return Path(on_path).resolve()

    if required:
        raise FileNotFoundError(
            f"Required tool '{spec.exe_name}' not found in {tools_dir / spec.subdir} or PATH. "
            "Run: uv run python -m assetextractor.conversion.models.setup_tools"
        )
    return None


def resolve_tool_paths(config: Config, *, tools_dir: Path | None = None) -> ToolPaths:
    """Resolve paths to rdm4-bin.exe, texconv.exe, and FileDBReader.exe.

    Parameters
    ----------
    config : Config
        Loaded project configuration.
    tools_dir : Path | None, optional
        Override directory containing downloaded tools. Defaults to ``config.tools_dir`` or ``./tools``.

    Returns
    -------
    ToolPaths
        Resolved absolute executable paths.
    """
    effective_tools_dir = (tools_dir or config.tools_dir or Path("tools")).resolve()
    rdm4_bin = _resolve_single_tool(config.rdm4_path, effective_tools_dir, TOOL_SPECS[0], required=True)
    texconv = _resolve_single_tool(config.texconv_path, effective_tools_dir, TOOL_SPECS[1], required=True)
    filedb_reader = _resolve_single_tool(config.filedb_reader_path, effective_tools_dir, TOOL_SPECS[2], required=True)
    assert rdm4_bin is not None and texconv is not None and filedb_reader is not None
    return ToolPaths(rdm4_bin=rdm4_bin, texconv=texconv, filedb_reader=filedb_reader)


def _http_get_bytes(url: str) -> bytes:
    """Fetch raw bytes from a URL using a custom User-Agent."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def _fetch_latest_asset_url(repo: str, asset_name: str) -> tuple[str, str]:
    """Return (tag_name, download_url) for a matching asset in a repo's latest release."""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    raw = _http_get_bytes(api_url)
    data: dict[str, Any] = json.loads(raw.decode("utf-8"))
    tag_name = str(data.get("tag_name", "unknown"))
    assets: list[dict[str, Any]] = data.get("assets", [])
    for asset in assets:
        if str(asset.get("name", "")).lower() == asset_name.lower():
            return tag_name, str(asset["browser_download_url"])
    available = ", ".join(str(a.get("name")) for a in assets)
    raise RuntimeError(f"Asset '{asset_name}' not found in {repo} ({tag_name}). Available: {available}")


def download_tool(spec: ToolSpec, tools_dir: Path, *, force: bool = False) -> Path:
    """Download and install a single external tool into ``tools_dir/<subdir>``.

    Parameters
    ----------
    spec : ToolSpec
        Tool download specification.
    tools_dir : Path
        Root directory for downloaded tools.
    force : bool, optional
        Re-download even if the executable already exists.

    Returns
    -------
    Path
        Path to the installed executable.
    """
    target_dir = tools_dir.resolve() / spec.subdir
    existing = _find_exe_in_dir(target_dir, spec.exe_name)
    if existing is not None and not force:
        print(f"[SKIP] {spec.exe_name} already present at {existing}")
        return existing

    tag, url = _fetch_latest_asset_url(spec.repo, spec.asset_name)
    print(f"[DOWNLOAD] {spec.repo} {tag} -> {spec.asset_name}")
    payload = _http_get_bytes(url)

    if target_dir.exists() and force:
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    if spec.is_zip:
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            zf.extractall(target_dir)
    else:
        (target_dir / spec.exe_name).write_bytes(payload)

    exe_path = _find_exe_in_dir(target_dir, spec.exe_name)
    if exe_path is None:
        raise RuntimeError(f"Downloaded {spec.asset_name} but could not locate {spec.exe_name} in {target_dir}")

    print(f"[OK] Installed {spec.exe_name} at {exe_path}")
    return exe_path


def download_all_tools(tools_dir: Path | str = Path("tools"), *, force: bool = False) -> ToolPaths:
    """Download all required external binaries into ``tools_dir``.

    Parameters
    ----------
    tools_dir : Path | str, optional
        Target root directory for binaries, by default ``Path("tools")``.
    force : bool, optional
        Re-download tools even if already installed.

    Returns
    -------
    ToolPaths
        Paths to all installed executables.
    """
    root = Path(tools_dir)
    installed: dict[str, Path] = {}
    for spec in TOOL_SPECS:
        installed[spec.key] = download_tool(spec, root, force=force)
    return ToolPaths(rdm4_bin=installed["rdm4"], texconv=installed["texconv"], filedb_reader=installed["filedb_reader"])


def main() -> None:
    """CLI entry point for downloading external model conversion tools."""
    parser = argparse.ArgumentParser(description="Download rdm4-bin, texconv, and FileDBReader from GitHub Releases.")
    parser.add_argument("--tools-dir", type=Path, default=Path("tools"), help="Directory to install binaries into.")
    parser.add_argument("--force", action="store_true", help="Re-download even if binaries already exist.")
    args = parser.parse_args()

    try:
        paths = download_all_tools(args.tools_dir, force=args.force)
        print("\nAll tools ready:")
        print(f"  rdm4-bin:      {paths.rdm4_bin}")
        print(f"  texconv:       {paths.texconv}")
        print(f"  FileDBReader:  {paths.filedb_reader}")
    except Exception as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
