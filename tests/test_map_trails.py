"""A drive trail is a bounded GeoJSON file in the app's kept folder."""

from __future__ import annotations

from src.core import map_trails
from src.ui.qt.flock_heatmap_tab import trail_from_geojson, trail_to_geojson


def test_the_core_and_qt_read_each_others_coordinate_order():
    points = [(37.8, -122.4), (38.2, -121.9), (-12.3, 42.6)]
    doc = map_trails.to_geojson(points)
    assert doc == trail_to_geojson(points)
    assert trail_from_geojson(doc) == points
