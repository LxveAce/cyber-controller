"""A drive trail is a bounded GeoJSON file in the app's kept folder."""

from __future__ import annotations

import json
import random

import pytest

from src.core import map_trails
from src.ui.qt.flock_heatmap_tab import trail_from_geojson, trail_to_geojson


def _bytes(points):
    return json.dumps(trail_to_geojson(points)).encode("utf-8")


def test_the_core_and_qt_read_each_others_coordinate_order():
    points = [(37.8, -122.4), (38.2, -121.9), (-12.3, 42.6)]
    doc = map_trails.to_geojson(points)
    assert doc == trail_to_geojson(points)
    assert doc["features"][0]["geometry"]["coordinates"][0] == [-122.4, 37.8]
    assert map_trails.read(_bytes(points)) == points
    assert trail_from_geojson(doc) == points
    assert map_trails.read(json.dumps(doc, indent=2).encode()) == points


def test_the_reader_keeps_good_points_and_refuses_whole_over_a_bound():
    points = [(1.0, 2.0), (3.0, 4.0)]
    doc = trail_to_geojson(points)
    coords = doc["features"][0]["geometry"]["coordinates"]
    coords[1:1] = [[2, 1, 100], ["x", 2], [True, 2], [None, 2],
                   [float("nan"), 2], [float("inf"), 2], [-float("inf"), 2],
                   [10**400, 2], [0, 91], [181, 0], [2]]
    doc["features"].append(trail_to_geojson([(5.0, 6.0)])["features"][0])
    assert map_trails.read(json.dumps(doc).encode()) == [(1.0, 2.0), (1.0, 2.0),
                                                          (3.0, 4.0), (5.0, 6.0)]
    assert map_trails.read(b"\xef\xbb\xbf" + _bytes(points)) == points
    assert len(map_trails.read(_bytes([(1.0, 2.0)] * 5000))) == 5000
    padded = _bytes(points).ljust(map_trails.MOST_BYTES, b" ")
    assert map_trails.read(padded) == points
    with pytest.raises(map_trails.NotATrail, match="larger than 1 MB"):
        map_trails.read(padded + b" ")
    with pytest.raises(map_trails.NotATrail, match="at most 5000"):
        map_trails.read(_bytes([(1.0, 2.0)] * 5001))


@pytest.mark.parametrize("data, words", [
    (b"", "not GeoJSON"), (b"\xff", "not GeoJSON"),
    (b"not json {{{", "not GeoJSON"), (b"[" * 100000, "not GeoJSON"),
    (b"{}", "no drive trail"),
    (b'{"features":[]}', "no drive trail"),
    (b'{"features":[{"geometry":{"type":"Point","coordinates":[1,2]}}]}',
     "no drive trail"),
    (b'{"features":[{"geometry":{"type":"LineString","coordinates":[['
     + b"1" * 5000 + b',2]]}}]}', "not GeoJSON"),
], ids=["empty", "not-utf8", "not-json", "nested", "no-features",
        "empty-features", "point-geometry", "huge-integer"])
def test_the_reader_has_one_refusal_type_for_broken_files(data, words):
    with pytest.raises(map_trails.NotATrail, match=words):
        map_trails.read(data)


def _judge(data):
    if len(data) > 1024 * 1024:
        return None
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        return None
    points = []
    features = doc.get("features", []) if isinstance(doc, dict) else []
    for feature in features if isinstance(features, list) else []:
        if not isinstance(feature, dict):
            continue
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict) or geometry.get("type") != "LineString":
            continue
        coordinates = geometry.get("coordinates")
        for coordinate in coordinates if isinstance(coordinates, list) else []:
            if not isinstance(coordinate, list) or len(coordinate) < 2:
                continue
            lon, lat = coordinate[:2]
            if not all(type(value) in (int, float) for value in (lat, lon)):
                continue
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                points.append((float(lat), float(lon)))
                if len(points) > 5000:
                    return None
    return points or None


def test_seeded_broken_files_match_an_independent_judge():
    for seed in range(300):
        rng = random.Random(seed)
        doc = trail_to_geojson([(rng.uniform(-90, 90), rng.uniform(-180, 180))
                                for _ in range(rng.randint(1, 60))])
        data = json.dumps(doc).encode()
        for _ in range(rng.randint(1, 3)):
            choice = rng.randrange(10)
            if choice == 0:
                data = data[:rng.randrange(len(data) + 1)]
            elif choice == 1:
                at = rng.randrange(len(data))
                data = data[:at] + bytes([rng.randrange(256)]) + data[at + 1:]
            elif choice == 2:
                data = b"[" * 50000 + data + b"]" * 50000
            elif choice in (3, 4, 5):
                value = rng.choice(["NaN", "Infinity", "true", "null", '"x"',
                                    "1" * 400, "1" * 5000, "[1]", "[1,2,3]"])
                data = data.replace(b"[[", b"[[" + value.encode() + b",", 1)
            elif choice == 6:
                data = data.replace(b'"LineString"', b'"Point"')
            elif choice == 7:
                data = data.replace(b'"features": [', b'"features": 1, "old": [')
            elif choice == 8:
                data = (b"\xef\xbb\xbf" + data if rng.randrange(2)
                        else data.decode(errors="replace").encode("utf-16"))
            else:
                data = data.ljust(1024 * 1024 + 1, b" ")
        expected = _judge(data)
        if expected is None:
            with pytest.raises(map_trails.NotATrail):
                map_trails.read(data)
        else:
            assert map_trails.read(data) == expected, seed
