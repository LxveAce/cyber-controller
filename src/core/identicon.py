"""Map a MAC, BSSID, node id or basic-id to a symmetric grid and accent colour. The same key
keeps its avatar across views and sessions. Only the UI needs Qt to render the pixmap. No I/O
or randomness.
"""
from __future__ import annotations

import colorsys
import hashlib
from dataclasses import dataclass


@dataclass(frozen=True)
class Identicon:
    """A resolved identicon: a symmetric ``grid``x``grid`` cell mask + an RGB accent colour.

    ``cells[row][col]`` is True where the accent colour paints; the grid is left/right mirrored so
    the face is symmetric (the GitHub-identicon convention). ``color`` is an ``(r, g, b)`` 0-255
    tuple chosen for contrast on a dark UI (fixed saturation + lightness, hue from the key).
    """

    key: str
    grid: int
    cells: tuple[tuple[bool, ...], ...]
    color: tuple[int, int, int]


def _digest(key: str) -> bytes:
    """A stable digest of the normalised key. Case/separator-insensitive so ``AA:BB:..`` and
    ``aabb..`` (the same MAC in different notations) get the SAME face."""
    norm = key.strip().lower().replace(":", "").replace("-", "").replace(" ", "")
    return hashlib.sha256(norm.encode("utf-8")).digest()


def _color_from(digest: bytes) -> tuple[int, int, int]:
    """Pick an accent colour from the digest: hue spans the wheel, but saturation + lightness are
    pinned to a legible band so every identicon reads clearly on a dark ground (no near-black, no
    washed-out pastel). Deterministic."""
    hue = digest[0] / 255.0
    r, g, b = colorsys.hls_to_rgb(hue, 0.62, 0.68)
    return (round(r * 255), round(g * 255), round(b * 255))


def identicon(key: str, grid: int = 5) -> Identicon:
    """Build a symmetric Identicon from successive digest bits. Mirror the left columns around
    the middle column of the default 5x5 grid. Blank keys share the digest of the empty
    string so unnamed objects still render.
    """
    if grid < 1:
        raise ValueError("grid must be >= 1")
    digest = _digest(key)
    half = (grid + 1) // 2
    bits: list[bool] = []
    # The first two digest bytes are reserved for colour.
    for i in range(grid * half):
        byte = digest[2 + (i % (len(digest) - 2))]
        bits.append(bool((byte >> (i % 8)) & 1))
    rows: list[tuple[bool, ...]] = []
    for r in range(grid):
        left = [bits[r * half + c] for c in range(half)]
        full = [left[c] if c < half else left[grid - 1 - c] for c in range(grid)]
        rows.append(tuple(full))
    return Identicon(key=key, grid=grid, cells=tuple(rows), color=_color_from(digest))
