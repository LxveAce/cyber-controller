"""Drive trails kept as bounded GeoJSON files in the app's own folder."""

from __future__ import annotations

import json
import os
import secrets

from src.core import kept_files

_STORE = kept_files.Kept("trails", ".geojson")
MOST_BYTES = 1024 * 1024
MOST_POINTS = 5000
LONGEST_NAME = 80


class NotATrail(Exception):
    """A request or file cannot make a drive trail. The words are for the person."""


class NameTaken(Exception):
    """A trail already has the exact name requested without confirmation."""

    def __init__(self, name: str):
        self.name = name
        super().__init__(f"A trail called {name} is kept already, so nothing was saved. "
                         "Save it under another name, or say yes to replace that trail.")


class NameInProgress(Exception):
    """Another save holds this trail's exact name."""

    def __init__(self, name: str):
        super().__init__(f"A trail called {name} is held because another save of that name "
                         "is under way, so nothing was saved. The trail kept under that name "
                         "is as it was. You can try again.")


class NotWritten(Exception):
    """The system refused a write. The words are for the person."""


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
                raise NotATrail("The file has more than 5000 points. A trail holds at most "
                                 "5000, so it was not opened.")
    if not points:
        raise NotATrail("The file holds no drive trail: no line of points on the map.")
    return points



def _stem(name) -> str:
    if not isinstance(name, str):
        raise NotATrail("Give the trail a name. Nothing was saved.")
    stem = name.strip()
    if stem.lower().endswith(".geojson"):
        stem = stem.rsplit(".", 1)[0]
    stem = kept_files.safe_name(stem).strip(".")
    if not stem:
        raise NotATrail("Give the trail a name. Nothing was saved.")
    if len(stem) > LONGEST_NAME:
        raise NotATrail("A trail's name has at most 80 characters. Nothing was saved.")
    if kept_files.is_device_name(stem):
        stem = "_" + stem
    return stem


def _validated(points) -> list[tuple[int | float, int | float]]:
    if not isinstance(points, list) or not points:
        raise NotATrail("The trail has no point, so nothing was saved.")
    if len(points) > MOST_POINTS:
        raise NotATrail(f"The trail has {len(points)} points. A trail holds at most 5000, "
                       "so nothing was saved.")
    checked = []
    for place, point in enumerate(points, 1):
        if not (isinstance(point, list) and len(point) == 2
                and _in_range(point[0], point[1])):
            raise NotATrail(f"Point {place} of the trail is not a latitude and a longitude, "
                           "so nothing was saved.")
        checked.append((point[0], point[1]))
    return checked


def save(name, points, *, replace_name: str = "") -> str:
    """Write the whole trail to a part file before taking or replacing its name."""
    stem = _stem(name)
    checked = _validated(points)
    content = json.dumps(to_geojson(checked), separators=(",", ":")).encode("utf-8")
    file_name = stem + ".geojson"
    part = None
    try:
        folder = _STORE.folder()
        part = os.path.join(folder, secrets.token_hex(8) + ".part")
        with open(part, "wb") as f:
            kept_files.secure_file(part)
            f.write(content)
        if replace_name == file_name:
            try:
                held = _STORE.hold_name(stem)
            except FileExistsError:
                raise NameInProgress(file_name) from None
        else:
            held = _STORE.take_name(stem)
        try:
            if os.path.basename(held) != file_name:
                raise NameTaken(file_name)
            os.replace(part, held)
        finally:
            _STORE.let_go(held)
    except OSError as refused:
        words = ("The trail could not be written to the disk, so it was not saved. "
                 "Any trail kept under that name before is as it was.")
        if refused.strerror:
            words += f" The system said: {refused.strerror}."
        raise NotWritten(words) from None
    finally:
        if part is not None:
            try:
                os.remove(part)
            except FileNotFoundError:
                pass
            except OSError:
                pass
    return file_name



def load(name) -> list[tuple[float, float]] | None:
    path = _STORE.path_of(name)
    if path is None:
        return None
    with open(path, "rb") as file:
        return read(file.read(MOST_BYTES + 1))


def known() -> list[dict]:
    rows = []
    for name in os.listdir(_STORE.folder()):
        path = _STORE.path_of(name)
        if path is None:
            continue
        try:
            stat = os.stat(path)
        except OSError:
            continue
        rows.append({"name": name, "size": stat.st_size, "saved": int(stat.st_mtime)})
    return sorted(rows, key=lambda row: (row["saved"], row["name"]), reverse=True)
