"""Offline DeFlock import uses the Overpass elements format and surveillance tags. Imported
cameras are for awareness only.
"""
from __future__ import annotations

import json

import pytest

from src.core.flock import CameraDetection
from src.core.flock_osm import (
    OSM_DETECTION_METHOD,
    build_overpass_query,
    cameras_from_overpass,
    fetch_alpr_geojson,
    geojson_from_overpass,
)

# Grounded on a real overpass-api.de response for man_made=surveillance + surveillance:type=ALPR.
SAMPLE = {
    "version": 0.6,
    "generator": "Overpass API",
    "elements": [
        {  # a real Flock Safety ALPR node (manufacturer, no explicit operator)
            "type": "node", "id": 12731641825, "lat": 33.3781454, "lon": -111.9593304,
            "tags": {
                "camera:mount": "pole", "camera:type": "fixed", "direction": "80",
                "man_made": "surveillance", "manufacturer": "Flock Safety",
                "surveillance": "public", "surveillance:type": "ALPR",
            },
        },
        {  # operator present -> operator wins over manufacturer for the label
            "type": "node", "id": 999, "lat": 33.4, "lon": -111.9,
            "tags": {"man_made": "surveillance", "operator": "City PD"},
        },
        {"type": "node", "id": 111, "tags": {"man_made": "surveillance"}},     # no coords -> skip
        {"type": "way", "id": 222, "tags": {"man_made": "surveillance"}},      # not a node -> skip
        {"type": "node", "id": 333, "lat": 1.0, "lon": 2.0, "tags": {"amenity": "cafe"}},
    ],
}


def test_parses_only_located_surveillance_nodes():
    cams = cameras_from_overpass(SAMPLE)
    assert len(cams) == 2
    assert all(isinstance(c, CameraDetection) for c in cams)


def test_camera_fields_grounded_and_awareness_only():
    cam = cameras_from_overpass(SAMPLE)[0]
    assert cam.mac == "osm:12731641825"                    # OSM node id as identity, not a MAC
    assert round(cam.lat, 6) == 33.378145 and round(cam.lon, 6) == -111.959330
    assert cam.ssid == "Flock Safety"
    assert cam.detection_method == OSM_DETECTION_METHOD    # marked DB-imported, not an RF hit
    assert cam.rssi == 0 and cam.channel == 0 and cam.frequency == 0   # a map entry has no RF data


def test_operator_tag_wins_over_manufacturer():
    cam = cameras_from_overpass(SAMPLE)[1]
    assert cam.ssid == "City PD"


def test_geojson_matches_the_existing_camera_feature_shape():
    gj = geojson_from_overpass(SAMPLE)
    assert gj["type"] == "FeatureCollection" and len(gj["features"]) == 2
    feat = gj["features"][0]
    # GeoJSON places longitude first.
    assert feat["geometry"]["coordinates"] == [-111.95933, 33.378145]
    assert feat["properties"]["mac"] == "osm:12731641825"


def test_robust_to_empty_and_garbage_input():
    assert cameras_from_overpass({}) == []
    assert cameras_from_overpass({"elements": []}) == []
    assert cameras_from_overpass({"elements": [None, 7, "x", {}]}) == []
    assert geojson_from_overpass({})["features"] == []


_BBOX = (33.3, -112.2, 33.7, -111.8)   # (south, west, north, east)


def test_build_overpass_query_has_the_grounded_tags_and_bbox():
    q = build_overpass_query(_BBOX, limit=500, timeout=45)
    assert q.startswith("[out:json][timeout:45];")
    assert '"man_made"="surveillance"' in q and '"surveillance:type"="ALPR"' in q
    assert "(33.3,-112.2,33.7,-111.8)" in q       # OverpassQL bbox order: S,W,N,E
    assert q.endswith("out 500;")


def test_build_overpass_query_rejects_a_bad_bbox():
    with pytest.raises(ValueError):
        build_overpass_query((90.0, 0.0, 10.0, 5.0))   # south > north


@pytest.mark.parametrize("bbox", [(33.0, -112.0, 35.01, -111.0), (33.0, -112.0, 34.0, -109.99),
                                  (33.0, -112.0, 35.5, -111.0), (33.0, -114.5, 34.0, -112.0),
                                  (-90.0, -180.0, 90.0, 180.0)])
def test_build_overpass_query_refuses_an_area_wider_than_the_limit(bbox):
    with pytest.raises(ValueError, match="too large"):
        build_overpass_query(bbox)


def test_build_overpass_query_takes_an_area_at_the_limit():
    assert "(33.0,-112.0,35.0,-110.0)" in build_overpass_query((33.0, -112.0, 35.0, -110.0))


def test_a_too_large_area_is_never_sent(tmp_path):
    def fetch(_url):
        raise AssertionError("a too-large area must not reach Overpass")

    with pytest.raises(ValueError, match="too large"):
        fetch_alpr_geojson((0.0, 0.0, 10.0, 10.0), str(tmp_path / "cams.geojson"), fetcher=fetch)


def test_fetch_uses_the_injected_fetcher_and_parses_to_geojson(tmp_path):
    seen = []

    def fake(url):
        seen.append(url)
        return json.dumps(SAMPLE)

    gj = fetch_alpr_geojson(_BBOX, str(tmp_path / "cams.geojson"), fetcher=fake)
    assert gj["type"] == "FeatureCollection" and len(gj["features"]) == 2
    assert len(seen) == 1 and "man_made" in seen[0]


def test_fetch_caches_and_does_not_hammer_the_api(tmp_path):
    cache = str(tmp_path / "cams.geojson")
    fetch_alpr_geojson(_BBOX, cache, fetcher=lambda _url: json.dumps(SAMPLE))

    def explode(_url):
        raise AssertionError("must NOT re-fetch while the cache is fresh")

    gj = fetch_alpr_geojson(_BBOX, cache, fetcher=explode)   # fresh cache -> no network
    assert len(gj["features"]) == 2
