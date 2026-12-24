"""Wrapper and disk cache for converting Anno 117 .rdm meshes to .glb via rdm4-bin."""

from __future__ import annotations

import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


class RdmConverter:
    """Convert .rdm files to cached .glb files using ``rdm4-bin.exe``."""

    def __init__(self, rdm4_bin: Path, cache_path: Path, converted_dir: Path | None = None) -> None:
        self.rdm4_bin = rdm4_bin.resolve()
        self.cache_path = cache_path.resolve()
        self.converted_dir = (converted_dir or (self.cache_path / "_converted_rdm")).resolve()
        self.converted_dir.mkdir(parents=True, exist_ok=True)
        self._failed: set[str] = set()
        self._locks_guard = threading.Lock()
        self._path_locks: dict[str, threading.Lock] = {}

    def _get_path_lock(self, key: str) -> threading.Lock:
        """Return a dedicated lock for ``key`` so concurrent threads never race on one output file."""
        with self._locks_guard:
            lock = self._path_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._path_locks[key] = lock
            return lock

    def convert(self, rdm_rel_path: str, *, force: bool = False) -> Path | None:
        """Convert a game-relative .rdm path to a cached .glb file.

        Returns
        -------
        Path | None
            Path to the cached .glb file, or None if missing or conversion failed.
        """
        rel_norm = rdm_rel_path.replace("\\", "/").lstrip("/").lower()
        lock = self._get_path_lock(rel_norm)

        with lock:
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

    def convert_many(
        self, rdm_rel_paths: Iterable[str], *, workers: int = 1, force: bool = False
    ) -> dict[str, Path | None]:
        """Deduplicate and convert many .rdm files concurrently using ``rdm4-bin.exe``."""
        unique = sorted({p.replace("\\", "/").lstrip("/").lower() for p in rdm_rel_paths if p})
        if not unique:
            return {}

        results: dict[str, Path | None] = {}
        max_workers = max(1, min(workers, len(unique)))
        if max_workers == 1:
            for rel in unique:
                results[rel] = self.convert(rel, force=force)
            return results

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(self.convert, rel, force=force): rel for rel in unique}
            for fut in as_completed(futures):
                rel = futures[fut]
                results[rel] = fut.result()
        return results
