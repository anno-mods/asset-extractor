"""DDS decoding (texconv) and Anno 117 -> glTF 2.0 PBR texture channel packing."""

from __future__ import annotations

import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import TYPE_CHECKING, Literal

import numpy as np
from PIL import Image

from assetextractor.conversion.models.cfg_parser import texture_dds_candidates

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from numpy.typing import NDArray

    from assetextractor.conversion.models.cfg_parser import MaterialDef


def _resize_image(img: Image.Image, max_size: int | None) -> Image.Image:
    """Proportionally downscale an image so neither side exceeds ``max_size``."""
    if max_size is None or max_size <= 0:
        return img
    w, h = img.size
    if w <= max_size and h <= max_size:
        return img
    scale = max_size / max(w, h)
    new_size = (max(1, round(w * scale)), max(1, round(h * scale)))
    return img.resize(new_size, Image.Resampling.LANCZOS)


def pack_normal_and_gloss(
    normal_arr: NDArray[np.uint8], glossiness_factor: float = 1.0
) -> tuple[Image.Image, NDArray[np.uint8]]:
    """Reconstruct tangent-space Z for an Anno 117 normal map and extract roughness.

    Verified against Anno 117 ``*_norm_0.dds``:
    - R, G: tangent-space normal X, Y (B is unused ~0)
    - A: Glossiness (converted to glTF Roughness = ``1 - A * glossiness_factor``)
    """
    r = normal_arr[:, :, 0].astype(np.float32) / 255.0
    g = normal_arr[:, :, 1].astype(np.float32) / 255.0
    nx = r * 2.0 - 1.0
    ny = g * 2.0 - 1.0
    nz_sq = np.clip(1.0 - nx * nx - ny * ny, 0.0, 1.0)
    nz = np.sqrt(nz_sq)

    rgb = np.empty((normal_arr.shape[0], normal_arr.shape[1], 3), dtype=np.uint8)
    rgb[:, :, 0] = np.clip(r * 255.0, 0, 255).astype(np.uint8)
    rgb[:, :, 1] = np.clip(g * 255.0, 0, 255).astype(np.uint8)
    rgb[:, :, 2] = np.clip((nz * 0.5 + 0.5) * 255.0, 0, 255).astype(np.uint8)

    if normal_arr.shape[2] >= 4:
        gloss = normal_arr[:, :, 3].astype(np.float32) / 255.0
        roughness = np.clip(1.0 - gloss * float(glossiness_factor), 0.0, 1.0)
    else:
        roughness = np.full((normal_arr.shape[0], normal_arr.shape[1]), 0.85, dtype=np.float32)

    return Image.fromarray(rgb, mode="RGB"), (roughness * 255.0).astype(np.uint8)


def pack_orm_texture(
    roughness_u8: NDArray[np.uint8] | None,
    metal_arr: NDArray[np.uint8] | None,
    ao_arr: NDArray[np.uint8] | None = None,
    *,
    default_metallic: float = 0.0,
    default_roughness: float = 0.85,
) -> Image.Image:
    """Pack glTF 2.0 ORM texture (R=AO, G=Roughness, B=Metallic).

    Verified against Anno 117 ``*_metal_0.dds``:
    - R/G/B: Metallic
    - A: Ambient Occlusion
    """
    ref_shape: tuple[int, int]
    if roughness_u8 is not None:
        ref_shape = (int(roughness_u8.shape[0]), int(roughness_u8.shape[1]))
    elif metal_arr is not None:
        ref_shape = (int(metal_arr.shape[0]), int(metal_arr.shape[1]))
    elif ao_arr is not None:
        ref_shape = (int(ao_arr.shape[0]), int(ao_arr.shape[1]))
    else:
        ref_shape = (4, 4)

    h, w = ref_shape

    def _fit_channel(ch: NDArray[np.uint8]) -> NDArray[np.uint8]:
        if ch.shape[0] == h and ch.shape[1] == w:
            return ch
        return np.asarray(Image.fromarray(ch, mode="L").resize((w, h), Image.Resampling.BILINEAR), dtype=np.uint8)

    if ao_arr is not None:
        ao_ch = _fit_channel(ao_arr[:, :, 0] if ao_arr.ndim == 3 else ao_arr)
    elif metal_arr is not None and metal_arr.ndim == 3 and metal_arr.shape[2] >= 4:
        ao_ch = _fit_channel(metal_arr[:, :, 3])
    else:
        ao_ch = np.full((h, w), 255, dtype=np.uint8)

    if roughness_u8 is not None:
        rough_ch = _fit_channel(roughness_u8)
    else:
        rough_ch = np.full((h, w), int(np.clip(default_roughness, 0.0, 1.0) * 255), dtype=np.uint8)

    if metal_arr is not None:
        metal_ch = _fit_channel(metal_arr[:, :, 0] if metal_arr.ndim == 3 else metal_arr)
    else:
        metal_ch = np.full((h, w), int(np.clip(default_metallic, 0.0, 1.0) * 255), dtype=np.uint8)

    orm = np.stack([ao_ch, rough_ch, metal_ch], axis=-1).astype(np.uint8)
    return Image.fromarray(orm, mode="RGB")


def detect_diffuse_alpha_mode(
    rgba_arr: NDArray[np.uint8], declared_mode: Literal["OPAQUE", "MASK", "BLEND"], *, is_decal: bool = False
) -> Literal["OPAQUE", "MASK", "BLEND"]:
    """Determine effective glTF alphaMode from diffuse texture alpha when XML omits cutout flags.

    Anno 117 foliage/prop atlases (ivy, bushes, flowers) often use ``ShaderID=8``
    without ``ALPHA_TEST_ENABLED`` while encoding cutout shapes in diffuse alpha.
    Terrain decals (``ShaderID=1``) use alpha for smooth border fadeout (``BLEND``).
    """
    if declared_mode != "OPAQUE":
        return declared_mode

    if rgba_arr.ndim != 3 or rgba_arr.shape[2] < 4:
        return "OPAQUE"

    alpha = rgba_arr[:, :, 3]
    frac_transparent = float((alpha < 128).mean())
    frac_partial = float(((alpha > 10) & (alpha < 245)).mean())

    if is_decal:
        if frac_partial >= 0.01 or frac_transparent >= 0.005:
            return "BLEND"
        return "OPAQUE"

    if frac_transparent >= 0.005:
        return "MASK"
    return "OPAQUE"


class TextureConverter:
    """Decode Anno 117 .dds textures and assemble glTF-ready PIL images."""

    def __init__(
        self, texconv_path: Path, cache_path: Path, converted_dir: Path | None = None, max_tex_size: int | None = 1024
    ) -> None:
        self.texconv_path = texconv_path.resolve()
        self.cache_path = cache_path.resolve()
        self.converted_dir = (converted_dir or (self.cache_path / "_converted_tex")).resolve()
        self.converted_dir.mkdir(parents=True, exist_ok=True)
        self.max_tex_size = max_tex_size
        self._magick_exe = shutil.which("magick")
        self._decoded_cache: dict[str, Path | None] = {}
        self._state_lock = threading.Lock()
        self._path_locks: dict[str, threading.Lock] = {}

    def _lock_for(self, key: str) -> threading.Lock:
        with self._state_lock:
            lock = self._path_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._path_locks[key] = lock
            return lock

    def resolve_existing_dds(self, raw_path: str | None) -> Path | None:
        """Locate the best existing .dds file in cache for a material texture path."""
        if not raw_path:
            return None
        for rel in texture_dds_candidates(raw_path):
            full = self.cache_path / rel
            if full.exists():
                return full
        return None

    def decode_dds_to_png(self, raw_path: str | None) -> Path | None:
        """Decode a .dds texture into a cached PNG using texconv (with ImageMagick fallback).

        Safe to call concurrently from multiple threads; each unique ``.dds`` path
        is decoded at most once per run.
        """
        dds_path = self.resolve_existing_dds(raw_path)
        if dds_path is None:
            return None
        return self._decode_dds_path(dds_path)

    def _decode_dds_path(self, dds_path: Path) -> Path | None:
        """Thread-safely decode a pre-resolved .dds path to a cached PNG."""
        key = dds_path.as_posix().lower()
        with self._lock_for(key):
            with self._state_lock:
                if key in self._decoded_cache:
                    return self._decoded_cache[key]

            rel = dds_path.resolve().relative_to(self.cache_path)
            target = (self.converted_dir / rel).with_suffix(".png")
            if target.exists():
                with self._state_lock:
                    self._decoded_cache[key] = target
                return target

            target.parent.mkdir(parents=True, exist_ok=True)

            try:
                subprocess.run(
                    [str(self.texconv_path), "-ft", "png", "-y", "-o", str(target.parent), str(dds_path)],
                    check=True,
                    capture_output=True,
                    timeout=30,
                )
                if target.exists():
                    with self._state_lock:
                        self._decoded_cache[key] = target
                    return target
            except (subprocess.SubprocessError, OSError):
                pass

            if self._magick_exe is not None:
                try:
                    subprocess.run(
                        [self._magick_exe, str(dds_path), str(target)], check=True, capture_output=True, timeout=30
                    )
                    if target.exists():
                        with self._state_lock:
                            self._decoded_cache[key] = target
                        return target
                except (subprocess.SubprocessError, OSError):
                    pass

            with self._state_lock:
                self._decoded_cache[key] = None
            return None

    def decode_many(self, raw_paths: Iterable[str], *, workers: int = 1) -> dict[str, Path | None]:
        """Deduplicate by resolved .dds path and decode textures concurrently."""
        resolved_by_raw: dict[str, Path] = {}
        unique_dds: dict[str, Path] = {}
        for raw in raw_paths:
            if not raw:
                continue
            dds = self.resolve_existing_dds(raw)
            if dds is not None:
                resolved_by_raw[raw] = dds
                unique_dds.setdefault(dds.as_posix().lower(), dds)

        if not unique_dds:
            return {}

        decoded_by_key: dict[str, Path | None] = {}
        dds_items = list(unique_dds.items())
        max_workers = max(1, min(workers, len(dds_items)))
        if max_workers == 1:
            for key, dds_path in dds_items:
                decoded_by_key[key] = self._decode_dds_path(dds_path)
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = {pool.submit(self._decode_dds_path, dds_path): key for key, dds_path in dds_items}
                for fut in as_completed(futures):
                    key = futures[fut]
                    decoded_by_key[key] = fut.result()

        return {raw: decoded_by_key.get(dds.as_posix().lower()) for raw, dds in resolved_by_raw.items()}

    def build_pbr_data(
        self, mat: MaterialDef
    ) -> tuple[Image.Image | None, Image.Image | None, Image.Image | None, Literal["OPAQUE", "MASK", "BLEND"]]:
        """Return ``(base_color_img, normal_img, orm_img, effective_alpha_mode)`` resized for web glTF."""
        base_img: Image.Image | None = None
        effective_alpha: Literal["OPAQUE", "MASK", "BLEND"] = mat.alpha_mode
        diff_png = self.decode_dds_to_png(mat.diffuse_tex)
        if diff_png is not None:
            with Image.open(diff_png) as im:
                rgba_im = _resize_image(im.convert("RGBA"), self.max_tex_size)
                rgba_arr = np.asarray(rgba_im, dtype=np.uint8)
                effective_alpha = detect_diffuse_alpha_mode(rgba_arr, mat.alpha_mode, is_decal=(mat.shader_id == "1"))
                base_img = rgba_im if effective_alpha != "OPAQUE" else rgba_im.convert("RGB")

        normal_img: Image.Image | None = None
        roughness_u8: NDArray[np.uint8] | None = None
        norm_png = self.decode_dds_to_png(mat.normal_tex)
        if norm_png is not None:
            with Image.open(norm_png) as im:
                arr = np.asarray(_resize_image(im.convert("RGBA"), self.max_tex_size), dtype=np.uint8)
                normal_img, roughness_u8 = pack_normal_and_gloss(arr, glossiness_factor=mat.glossiness_factor)

        metal_arr: NDArray[np.uint8] | None = None
        metal_png = self.decode_dds_to_png(mat.metallic_tex)
        if metal_png is not None:
            with Image.open(metal_png) as im:
                metal_arr = np.asarray(_resize_image(im.convert("RGBA"), self.max_tex_size), dtype=np.uint8)

        ao_arr: NDArray[np.uint8] | None = None
        ao_png = self.decode_dds_to_png(mat.ao_tex)
        if ao_png is not None:
            with Image.open(ao_png) as im:
                ao_arr = np.asarray(_resize_image(im.convert("L"), self.max_tex_size), dtype=np.uint8)

        orm_img: Image.Image | None = None
        if roughness_u8 is not None or metal_arr is not None or ao_arr is not None:
            orm_img = pack_orm_texture(
                roughness_u8=roughness_u8, metal_arr=metal_arr, ao_arr=ao_arr, default_metallic=mat.metallic_factor
            )

        return base_img, normal_img, orm_img, effective_alpha

    def build_pbr_images(self, mat: MaterialDef) -> tuple[Image.Image | None, Image.Image | None, Image.Image | None]:
        """Return (base_color_img, normal_img, orm_img) resized for web glTF delivery."""
        base_img, normal_img, orm_img, _ = self.build_pbr_data(mat)
        return base_img, normal_img, orm_img
