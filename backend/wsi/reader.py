"""Lazy, tile-based, multi-resolution WSI reader.

Reads individual tiles strictly on demand from pyramidal tiled TIFFs (via tifffile
byte-offset segment decoding — O(tile_size^2) RAM regardless of multi-GB slide size).
Includes an optional OpenSlide adapter so proprietary SVS/NDPI/MRXS slides work seamlessly
whenever libopenslide is installed on the host.
"""
from __future__ import annotations

import io
import math
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np
import tifffile
from PIL import Image

from backend.config import ENABLE_OPENSLIDE, TILE_CACHE_ITEMS, TILE_SIZE

# Optional OpenSlide support for vendor formats (.svs, .ndpi, .mrxs, .scn)
_HAS_OPENSLIDE = False
try:
    if ENABLE_OPENSLIDE:
        import openslide  # type: ignore

        _HAS_OPENSLIDE = True
except Exception:
    _HAS_OPENSLIDE = False


class _LRUTileCache:
    """Thread-safe bounded LRU cache storing encoded JPEG bytes of individual 256x256 tiles."""

    def __init__(self, max_items: int = TILE_CACHE_ITEMS) -> None:
        self.max_items = max_items
        self._data: OrderedDict[tuple[str, int, int, int, str], bytes] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: tuple[str, int, int, int, str]) -> bytes | None:
        with self._lock:
            val = self._data.get(key)
            if val is not None:
                self._data.move_to_end(key)
                self.hits += 1
            else:
                self.misses += 1
            return val

    def put(self, key: tuple[str, int, int, int, str], value: bytes) -> None:
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
            self._data[key] = value
            while len(self._data) > self.max_items:
                self._data.popitem(last=False)

    def clear_prefix(self, file_key: str) -> None:
        with self._lock:
            keys = [k for k in self._data if k[0] == file_key]
            for k in keys:
                del self._data[k]


TILE_CACHE = _LRUTileCache()


def _is_associated_ifd(page: tifffile.TiffPage, idx: int) -> str | None:
    desc = ""
    if "ImageDescription" in page.tags:
        desc = str(page.tags["ImageDescription"].value).lower()
    if "associated=label" in desc:
        return "label"
    if "associated=macro" in desc:
        return "macro"
    if idx > 0 and page.shape[0] <= 1024 and not page.is_tiled:
        if "label" in desc:
            return "label"
        if "macro" in desc:
            return "macro"
    return None


class LazyWSIReader:
    """Thread-safe lazy multi-resolution reader returning tiles & bounded ROI crops."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.file_key = str(self.path.resolve())
        self.backend = "tifffile"
        self.tile_size = TILE_SIZE
        self._lock = threading.Lock()
        self._associated_pages: dict[str, int] = {}
        self._pyramid_levels: list[dict[str, Any]] = []
        self._os_slide = None
        self._tif: tifffile.TiffFile | None = None
        self._level_pages: list[tifffile.TiffPage] = []

        if _HAS_OPENSLIDE and self.path.suffix.lower() in {".svs", ".ndpi", ".mrxs", ".scn", ".vms", ".bif"}:
            self._init_openslide()
        else:
            self._init_tifffile()

    def _init_openslide(self) -> None:
        self._os_slide = openslide.OpenSlide(str(self.path))
        self.backend = "openslide"
        base_w, base_h = self._os_slide.level_dimensions[0]
        for lvl, ((lw, lh), ds) in enumerate(
            zip(self._os_slide.level_dimensions, self._os_slide.level_downsamples)
        ):
            self._pyramid_levels.append(
                {
                    "level": lvl,
                    "width": int(lw),
                    "height": int(lh),
                    "downsample": float(ds),
                    "is_tiled": True,
                    "tile_width": TILE_SIZE,
                    "tile_height": TILE_SIZE,
                }
            )
        self.width = int(base_w)
        self.height = int(base_h)
        self._associated_pages = {k: -1 for k in self._os_slide.associated_images.keys()}

    def _init_tifffile(self) -> None:
        self._tif = tifffile.TiffFile(str(self.path))
        self.backend = "tifffile"
        pages_for_pyramid: list[tifffile.TiffPage] = []
        for idx, page in enumerate(self._tif.pages):
            assoc = _is_associated_ifd(page, idx)
            if assoc:
                self._associated_pages[assoc] = idx
                continue
            pages_for_pyramid.append(page)
            if hasattr(page, "pages") and page.pages:
                for sub_p in page.pages:
                    if isinstance(sub_p, tifffile.TiffPage):
                        pages_for_pyramid.append(sub_p)

        # Sort largest -> smallest in case pages are out of order
        pages_for_pyramid.sort(key=lambda p: p.shape[0] * p.shape[1], reverse=True)
        self._level_pages = pages_for_pyramid
        base_h, base_w = pages_for_pyramid[0].shape[:2]
        self.width = int(base_w)
        self.height = int(base_h)
        self.tile_size = (
            int(pages_for_pyramid[0].tilelength)
            if pages_for_pyramid[0].is_tiled and pages_for_pyramid[0].tilelength
            else TILE_SIZE
        )
        for lvl, page in enumerate(pages_for_pyramid):
            lh, lw = page.shape[:2]
            self._pyramid_levels.append(
                {
                    "level": lvl,
                    "width": int(lw),
                    "height": int(lh),
                    "downsample": float(base_w / max(lw, 1)),
                    "is_tiled": bool(page.is_tiled),
                    "tile_width": int(page.tilewidth) if page.is_tiled else int(lw),
                    "tile_height": int(page.tilelength) if page.is_tiled else int(lh),
                }
            )

    @property
    def level_count(self) -> int:
        return len(self._pyramid_levels)

    @property
    def levels_info(self) -> list[dict[str, Any]]:
        return list(self._pyramid_levels)

    @property
    def has_label(self) -> bool:
        return "label" in self._associated_pages

    @property
    def has_macro(self) -> bool:
        return "macro" in self._associated_pages

    def close(self) -> None:
        if self._tif is not None:
            self._tif.close()
            self._tif = None
        if self._os_slide is not None:
            self._os_slide.close()
            self._os_slide = None

    def _read_tifffile_single_tile(self, page: tifffile.TiffPage, tile_col: int, tile_row: int) -> np.ndarray:
        """Decode ONLY the single requested tile from disk via byte offset lookup."""
        tw = int(page.tilewidth)
        th = int(page.tilelength)
        lh, lw = page.shape[:2]
        c = page.shape[2] if page.ndim == 3 else 1
        tiles_across = math.ceil(lw / tw)
        tiles_down = math.ceil(lh / th)
        if tile_col < 0 or tile_row < 0 or tile_col >= tiles_across or tile_row >= tiles_down:
            return np.full((th, tw, c), 245, dtype=np.uint8)

        idx = tile_row * tiles_across + tile_col
        offset = page.dataoffsets[idx]
        bytecount = page.databytecounts[idx]
        if bytecount == 0:
            return np.full((th, tw, c), 245, dtype=np.uint8)

        with self._lock:
            fh = page.parent.filehandle
            fh.seek(offset)
            raw = fh.read(bytecount)
        decoded, _indices, _shape = page.decode(raw, idx)
        arr = np.asarray(decoded)
        if arr.ndim == 4:
            arr = arr[0]
        if arr.ndim == 2:
            arr = np.stack([arr] * 3, axis=-1)
        elif arr.shape[-1] > 3:
            arr = arr[..., :3]
        return arr.astype(np.uint8, copy=False)

    def read_region_rgb(self, x0: int, y0: int, width: int, height: int, level: int = 0) -> np.ndarray:
        """Read an RGB region `(height, width, 3)` at the requested pyramid level lazily.

        Coordinates (x0, y0) and dimensions (width, height) are expressed in THAT level's
        pixel space. Only intersecting tiles are fetched from disk!
        """
        level = max(0, min(level, self.level_count - 1))
        if self.backend == "openslide" and self._os_slide is not None:
            ds = self._pyramid_levels[level]["downsample"]
            img = self._os_slide.read_region((int(x0 * ds), int(y0 * ds)), level, (width, height)).convert("RGB")
            return np.asarray(img, dtype=np.uint8)

        page = self._level_pages[level]
        lh, lw = page.shape[:2]
        out = np.full((height, width, 3), 245, dtype=np.uint8)

        if x0 >= lw or y0 >= lh or x0 + width <= 0 or y0 + height <= 0:
            return out

        if not page.is_tiled:
            # Small overview level (typically <= 512px)
            with self._lock:
                arr = page.asarray()
            if arr.ndim == 2:
                arr = np.stack([arr] * 3, axis=-1)
            sx0, sy0 = max(0, x0), max(0, y0)
            sx1, sy1 = min(lw, x0 + width), min(lh, y0 + height)
            dx0, dy0 = sx0 - x0, sy0 - y0
            out[dy0 : dy0 + (sy1 - sy0), dx0 : dx0 + (sx1 - sx0)] = arr[sy0:sy1, sx0:sx1, :3]
            return out

        tw = int(page.tilewidth)
        th = int(page.tilelength)
        tc0 = max(0, x0 // tw)
        tc1 = min(math.ceil(lw / tw) - 1, (x0 + width - 1) // tw)
        tr0 = max(0, y0 // th)
        tr1 = min(math.ceil(lh / th) - 1, (y0 + height - 1) // th)

        for tr in range(tr0, tr1 + 1):
            for tc in range(tc0, tc1 + 1):
                tile = self._read_tifffile_single_tile(page, tc, tr)
                tile_x0 = tc * tw
                tile_y0 = tr * th
                ix0 = max(x0, tile_x0)
                iy0 = max(y0, tile_y0)
                ix1 = min(x0 + width, tile_x0 + tw, lw)
                iy1 = min(y0 + height, tile_y0 + th, lh)
                if ix1 <= ix0 or iy1 <= iy0:
                    continue
                out[iy0 - y0 : iy1 - y0, ix0 - x0 : ix1 - x0] = tile[
                    iy0 - tile_y0 : iy1 - tile_y0, ix0 - tile_x0 : ix1 - tile_x0
                ]
        return out

    def get_tile_jpeg(self, level: int, col: int, row: int, tile_size: int = TILE_SIZE, quality: int = 86) -> bytes:
        cache_key = (self.file_key, level, col, row, f"q{quality}")
        cached = TILE_CACHE.get(cache_key)
        if cached is not None:
            return cached

        level = max(0, min(level, self.level_count - 1))
        info = self._pyramid_levels[level]
        x0 = col * tile_size
        y0 = row * tile_size
        # Clip valid region inside level bounds so edge tiles return exact tile_size canvas padded white
        if x0 >= info["width"] or y0 >= info["height"]:
            arr = np.full((tile_size, tile_size, 3), 245, dtype=np.uint8)
        else:
            arr = self.read_region_rgb(x0, y0, tile_size, tile_size, level=level)

        buf = io.BytesIO()
        Image.fromarray(arr).save(buf, format="JPEG", quality=quality, optimize=False)
        data = buf.getvalue()
        TILE_CACHE.put(cache_key, data)
        return data

    def get_thumbnail_jpeg(self, max_dim: int = 512) -> bytes:
        """Read from the smallest pyramid level for instant thumbnail/minimap rendering."""
        lowest = self.level_count - 1
        info = self._pyramid_levels[lowest]
        arr = self.read_region_rgb(0, 0, info["width"], info["height"], level=lowest)
        img = Image.fromarray(arr)
        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=88)
        return buf.getvalue()

    def get_associated_image_jpeg(self, kind: str) -> bytes | None:
        if kind not in self._associated_pages:
            return None
        if self.backend == "openslide" and self._os_slide is not None:
            img = self._os_slide.associated_images[kind].convert("RGB")
        else:
            if self._tif is None:
                raise RuntimeError("TIFF reader is closed")
            page_idx = self._associated_pages[kind]
            with self._lock:
                arr = self._tif.pages[page_idx].asarray()
            img = Image.fromarray(arr[..., :3] if arr.ndim == 3 else arr)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=88)
        return buf.getvalue()

    def read_tags_summary(self) -> dict[str, Any]:
        if self.backend == "openslide" and self._os_slide is not None:
            return dict(list(self._os_slide.properties.items())[:40])
        if self._tif is None:
            raise RuntimeError("TIFF reader is closed")
        tags: dict[str, Any] = {}
        p0 = self._tif.pages[0]
        for t in p0.tags.values():
            if t.name in {"ImageDescription", "Artist", "Copyright", "DateTime", "HostComputer", "Software", "DocumentName", "Make", "Model", "XResolution", "YResolution"}:
                tags[t.name] = str(t.value)[:400]
        return tags


class ReaderPool:
    """Bounded pool of open LazyWSIReader handles to avoid reopening TIFF headers on every tile."""

    def __init__(self, max_open: int = 16) -> None:
        self._pool: OrderedDict[str, LazyWSIReader] = OrderedDict()
        self._lock = threading.Lock()
        self._max_open = max_open

    def get(self, path: Path) -> LazyWSIReader:
        key = str(Path(path).resolve())
        with self._lock:
            reader = self._pool.get(key)
            if reader is not None:
                self._pool.move_to_end(key)
                return reader
            reader = LazyWSIReader(path)
            self._pool[key] = reader
            while len(self._pool) > self._max_open:
                _, old = self._pool.popitem(last=False)
                old.close()
            return reader

    def evict(self, path: Path) -> None:
        key = str(Path(path).resolve())
        with self._lock:
            reader = self._pool.pop(key, None)
            if reader is not None:
                reader.close()
        TILE_CACHE.clear_prefix(key)


READER_POOL = ReaderPool()
