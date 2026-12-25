from __future__ import annotations

from src.core import map_tiles as mt

# world_px / _WORLD_PX live ABOVE flock_heatmap_tab's PyQt try-block, so they import without Qt.
from src.ui.qt.flock_heatmap_tab import _WORLD_PX, world_px


def test_world_px_constant_cannot_drift_from_the_map():
    assert mt.WORLD_PX == _WORLD_PX


def test_tile_aligns_with_world_px_projection():
    for lat, lon in [(51.5074, -0.1278), (40.7128, -74.0060), (-33.8688, 151.2093), (35.68, 139.69)]:
        wx, wy = world_px(lat, lon)
        for z in (2, 10, 16, 19):
            x, y = mt.tile_xy(lat, lon, z)
            rx, ry, sz = mt.tile_world_rect(x, y, z)
            assert rx <= wx <= rx + sz, (lat, lon, z, "x")
            assert ry <= wy <= ry + sz, (lat, lon, z, "y")
