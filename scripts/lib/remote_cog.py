"""Read a window of a remote Cloud-Optimized GeoTIFF with plain HTTP range requests.

Build-time helper only (no GDAL/rasterio needed): tifffile parses the header through a seekable
file object backed by httpx range requests, then only the tiles covering the window are fetched
and decoded with tifffile/imagecodecs.
"""
from __future__ import annotations

import io

import httpx
import numpy as np


class HttpRangeFile(io.RawIOBase):
    """Seekable, read-only file over HTTP with a block cache (enough for tifffile to parse a COG header)."""

    def __init__(self, url: str, block: int = 1 << 18):
        self.url, self.block, self.pos, self.cache = url, block, 0, {}
        self.client = httpx.Client(timeout=120, follow_redirects=True)
        r = self.client.head(url)
        r.raise_for_status()
        self.size = int(r.headers["content-length"])

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos

    def _blk(self, i: int) -> bytes:
        if i not in self.cache:
            a = i * self.block
            b = min(self.size, a + self.block) - 1
            r = self.client.get(self.url, headers={"Range": f"bytes={a}-{b}"})
            r.raise_for_status()
            self.cache[i] = r.content
        return self.cache[i]

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        out = bytearray()
        while n > 0 and self.pos < self.size:
            i, o = divmod(self.pos, self.block)
            chunk = self._blk(i)[o:o + n]
            out += chunk
            self.pos += len(chunk)
            n -= len(chunk)
        return bytes(out)

    def readinto(self, b):
        d = self.read(len(b))
        b[:len(d)] = d
        return len(d)

    def get_range(self, offset: int, length: int) -> bytes:
        r = self.client.get(self.url, headers={"Range": f"bytes={offset}-{offset + length - 1}"})
        r.raise_for_status()
        return r.content


def read_window(url: str, col0: int, row0: int, cols: int, rows: int, page_index: int = 0):
    """Return (array, page) for pixel window [row0:row0+rows, col0:col0+cols] of the given IFD."""
    import tifffile
    f = HttpRangeFile(url)
    tf = tifffile.TiffFile(f)
    page = tf.pages[page_index]
    tw, th = page.tilewidth, page.tilelength
    across = -(-page.imagewidth // tw)
    out = np.full((rows, cols), np.nan, dtype=np.float32)
    offsets, counts = page.dataoffsets, page.databytecounts
    for ty in range(row0 // th, (row0 + rows - 1) // th + 1):
        for tx in range(col0 // tw, (col0 + cols - 1) // tw + 1):
            idx = ty * across + tx
            if counts[idx] == 0:
                continue
            raw = f.get_range(offsets[idx], counts[idx])
            tile, _, _ = page.decode(raw, idx)
            tile = np.asarray(tile).reshape(th, tw)
            y0, x0 = ty * th, tx * tw
            ys, ye = max(row0, y0), min(row0 + rows, y0 + th)
            xs, xe = max(col0, x0), min(col0 + cols, x0 + tw)
            out[ys - row0:ye - row0, xs - col0:xe - col0] = tile[ys - y0:ye - y0, xs - x0:xe - x0]
    return out, page
