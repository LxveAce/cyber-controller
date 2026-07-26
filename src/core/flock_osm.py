"""OpenStreetMap ALPR locations for the DeFlock map. Parse Overpass JSON offline.
Only a separate user request may fetch it. Mark imported CameraDetection records
with detection_method="osm-overpass" and zero RSSI, channel and frequency so they
cannot pass for live RF sightings. Like
Flock-You detection, this is awareness-only — it maps where cameras are, never an attack path.
OSM data is ODbL-licensed: attribution is required wherever it is shown or exported.

Grounded on a real Overpass response (verified 2026-07-26): the top-level object carries an
``elements`` array of ``{"type": "node", "id": int, "lat": float, "lon": float, "tags": {...}}``; a
DeFlock ALPR node carries ``man_made=surveillance`` + ``surveillance:type=ALPR`` + ``manufacturer``
(e.g. "Flock Safety") and/or ``operator``, often ``direction``. All tag values are strings.
"""
from __future__ import annotations

from src.core.flock import CameraDetection

#: Distinguish OSM imports from radio detections.
OSM_DETECTION_METHOD = "osm-overpass"


def _is_num(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def cameras_from_overpass(overpass: dict) -> "list[CameraDetection]":
    """Read ``man_made=surveillance`` nodes with numeric coordinates even if the
    response includes unrelated entries. Use ``osm:<id>`` as the stable key, label by
    operator or manufacturer and keep RF values at zero. Skip malformed entries without
    I/O.
    """
    out: "list[CameraDetection]" = []
    elements = overpass.get("elements") if isinstance(overpass, dict) else None
    for el in elements or []:
        if not isinstance(el, dict) or el.get("type") != "node":
            continue
        lat, lon = el.get("lat"), el.get("lon")
        if not (_is_num(lat) and _is_num(lon)):
            continue  # a camera with no location isn't a map point
        tags = el.get("tags")
        tags = tags if isinstance(tags, dict) else {}
        if tags.get("man_made") != "surveillance":
            continue  # Ignore unrelated OSM nodes.
        label = tags.get("operator") or tags.get("manufacturer") or ""
        out.append(CameraDetection(
            mac=f"osm:{el.get('id')}",
            lat=float(lat),
            lon=float(lon),
            ssid=str(label),
            detection_method=OSM_DETECTION_METHOD,
            count=1,
        ))
    return out


def geojson_from_overpass(overpass: dict) -> dict:
    """Return the cameras as a GeoJSON FeatureCollection for the Flock heatmap."""
    return {
        "type": "FeatureCollection",
        "features": [cam.to_feature() for cam in cameras_from_overpass(overpass)],
    }
