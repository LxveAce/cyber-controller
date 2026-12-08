"""Drive trails kept as bounded GeoJSON files in the app's own folder."""

from __future__ import annotations

import json

MOST_BYTES = 1024 * 1024
MOST_POINTS = 5000


class NotATrail(Exception):
    """A request or file cannot make a drive trail. The words are for the person."""


def to_geojson(points) -> dict:
    coords = [[lon, lat] for lat, lon in points]
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"kind": "drive-trail"},
         "geometry": {"type": "LineString", "coordinates": coords}}]}


def _in_range(lat, lon) -> bool:
    return (type(lat) in (int, float) and type(lon) in (int, float)
            and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0)


def read(data: bytes) -> list[tuple[float, float]]:
    """Read a whole trail file or refuse it, skipping invalid coordinates as Qt does."""
    if len(data) > MOST_BYTES:
        raise NotATrail("The file is larger than 1 MB, more than a drive trail is read from, "
                       "so it was not opened.")
    try:
        document = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise NotATrail("The file is not GeoJSON that can be read, so it was not opened.") from None

    points = []
    features = document.get("features", []) if isinstance(document, dict) else []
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
            if not _in_range(lat, lon):
                continue
            points.append((float(lat), float(lon)))
            if len(points) > MOST_POINTS:
                raise NotATrail(f"The file has {len(points)} points. A trail holds at most "
                                 "5000, so it was not opened.")
    if not points:
        raise NotATrail("The file holds no drive trail: no line of points on the map.")
    return points

