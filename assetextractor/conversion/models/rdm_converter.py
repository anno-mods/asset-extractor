"""Wrapper and disk cache for converting Anno 117 .rdm meshes to .glb via rdm4-bin."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


class RdmConverter:
    """Convert .rdm files to cached .glb files using ``rdm4-bin.exe``."""

    def __init__(self, rdm4_bin: Path, cache_path: Path, converted_dir: Path | None = None) -> None:
        self.rdm4_bin = rdm4_bin.resolve()
        self.cache_path = cache_path.resolve()
        self.converted_dir = (converted_dir or (self.cache_path / "_converted_rdm")).resolve()
        self.converted_dir.mkdir(parents=True, exist_ok=True)
        self._failed: set[str] = set()

    def convert(self, rdm_rel_path: str, *, force: bool = False) -> Path | None:
        """Convert a game-relative .rdm path to a cached .glb file.

        Returns
        -------
        Path | None
            Path to the cached .glb file, or None if missing or conversion failed.
        """
        rel_norm = rdm_rel_path.replace("\\", "/").lstrip("/").lower()
        if rel_norm in self._failed and not force:
            return None

        src = self.cache_path / rel_norm
        if not src.exists():
            self._failed.add(rel_norm)
            return None

        target = (self.converted_dir / rel_norm).with_suffix(".glb")
        if target.exists() and not force:
            return target

        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run(
                [str(self.rdm4_bin), "-i", str(src), "-n", "--force", "-o", str(target.parent)],
                check=True,
                capture_output=True,
                text=True,
                timeout=60,
            )
        except (subprocess.SubprocessError, OSError) as e:
            print(f"  [WARN] rdm4-bin failed for {rel_norm}: {e}")
            self._failed.add(rel_norm)
            return None

        if target.exists():
            return target

        self._failed.add(rel_norm)
        return None
