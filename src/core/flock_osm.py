"""OpenStreetMap ALPR locations for the DeFlock map. Parse Overpass JSON offline.
Only a separate user request may fetch it. Mark imported CameraDetection records
with detection_method="osm-overpass" and zero RSSI, channel and frequency so they
cannot pass for live RF sightings. Like
Flock-You detection, this is awareness-only — it maps where cameras are, never an attack path.
OSM data is ODbL-licensed: attribution is required wherever it is shown or exported.

Overpass elements contain nodes with integer ids and coordinates. A
DeFlock ALPR node carries ``man_made=surveillance`` + ``surveillance:type=ALPR`` + ``manufacturer``
(e.g. "Flock Safety") and/or ``operator``, often ``direction``. All tag values are strings.
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request

from src.core.flock import CameraDetection

#: Distinguish OSM imports from radio detections.
OSM_DETECTION_METHOD = "osm-overpass"

#: Keep the Overpass host fixed so user input can't redirect requests.
OVERPASS_ENDPOINT = "https://overpass-api.de/api/interpreter"
#: Descriptive User-Agent (Overpass asks callers to identify themselves).
OVERPASS_UA = "cyber-controller flock-osm (awareness-only ALPR map; ODbL)"
#: Attribution the UI must surface wherever OSM-sourced cameras are shown or exported.
ODBL_ATTRIBUTION = "© OpenStreetMap contributors — ODbL (via the Overpass API)"
#: Widest box, in degrees of latitude or longitude, that one query may ask the shared free
#: Overpass API for.
MAX_SPAN_DEG = 2.0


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


def build_overpass_query(bbox: "tuple[float, float, float, float]", *,
                         limit: int = 2000, timeout: int = 60) -> str:
    """Return an OverpassQL JSON query for up to *limit* nodes tagged
    ``man_made=surveillance`` and ``surveillance:type=ALPR``. Supply *bbox* in decimal
    degrees, south, west, north, east, no wider or taller than :data:`MAX_SPAN_DEG`.
    """
    s, w, n, e = (float(x) for x in bbox)
    if not (-90.0 <= s <= n <= 90.0 and -180.0 <= w <= e <= 180.0):
        raise ValueError(f"invalid bbox (need S<=N in [-90,90], W<=E in [-180,180]): {bbox}")
    if n - s > MAX_SPAN_DEG or e - w > MAX_SPAN_DEG:
        raise ValueError(f"The area is too large. Zoom in to {MAX_SPAN_DEG:g} degrees or less "
                         "on each side before importing cameras.")
    return (
        f"[out:json][timeout:{max(1, int(timeout))}];"
        f'node["man_made"="surveillance"]["surveillance:type"="ALPR"]'
        f"({s},{w},{n},{e});"
        f"out {max(1, int(limit))};"
    )


def _default_fetch(url: str, *, timeout: int = 90) -> str:
    """The real Overpass GET (urllib + descriptive UA). GATED: reached only via a user-initiated
    fetch when the cache is cold — never at import/startup. Fixed https host, so no SSRF surface."""
    req = urllib.request.Request(url, headers={"User-Agent": OVERPASS_UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _cache_fresh(path: str, max_age_secs: int) -> bool:
    try:
        return (time.time() - os.path.getmtime(path)) < max_age_secs
    except OSError:
        return False


def fetch_alpr_geojson(bbox: "tuple[float, float, float, float]", cache_path: "str | None" = None,
                       *, fetcher=None, max_age_secs: int = 86400) -> dict:
    """USER-INITIATED import of ALPR camera locations for *bbox* → a cameras GeoJSON collection.

    GATED — call ONLY on an explicit user action, NEVER auto-run. Respects the shared free Overpass
    API: if *cache_path* holds a response younger than *max_age_secs* (default 24h) it is reused
    with NO network call (the offline cache IS the rate-limit); else ONE query is fetched + cached
    atomically. *fetcher(url)->str* overrides the network (tests inject it). Awareness-only, drives
    no device; callers surface :data:`ODBL_ATTRIBUTION` wherever the cameras are shown or exported.
    """
    if cache_path and _cache_fresh(cache_path, max_age_secs):
        with open(cache_path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    url = OVERPASS_ENDPOINT + "?data=" + urllib.parse.quote(build_overpass_query(bbox))
    geojson = geojson_from_overpass(json.loads((fetcher or _default_fetch)(url)))
    if cache_path:
        tmp = cache_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(geojson, fh)
        os.replace(tmp, cache_path)
    return geojson
