"""Drive trails kept as bounded GeoJSON files in the app's own folder."""

from __future__ import annotations

import json
import os
import secrets
import stat
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from src.core import kept_files
from src.core.storage import paths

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
    """Another save held the trails folder for longer than a save waits."""

    def __init__(self, name: str):
        super().__init__(f"Another save of a trail kept the trails folder busy, so {name} was "
                         "not saved. Any trail kept under that name is as it was. You can try "
                         "again.")


class NotWritten(Exception):
    """The system refused a write. The words are for the person."""


class Changed(Exception):
    """A source or destination changed after selection."""


def to_geojson(points, *, breaks=()) -> dict:
    coords = [[lon, lat] for lat, lon in points]
    edges = [0, *breaks, len(coords)]
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"kind": "drive-trail"},
         "geometry": {"type": "LineString", "coordinates": coords[start:end]}}
        for start, end in zip(edges, edges[1:])]}


def _in_range(lat, lon) -> bool:
    return (type(lat) in (int, float) and type(lon) in (int, float)
            and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0)


def read(data: bytes) -> list[tuple[float, float]]:
    """Read a whole trail file or refuse it, skipping invalid coordinates as Qt does."""
    return read_segments(data)[0]


def read_segments(data: bytes):
    """Keep the first index after each break so invalid vertices never create a line."""
    if len(data) > MOST_BYTES:
        raise NotATrail("The file is larger than 1 MB, more than a drive trail is read from, "
                       "so it was not opened.")
    try:
        document = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise NotATrail("The file is not GeoJSON that can be read, so it was not opened.") from None

    points = []
    breaks = []
    skipped = 0
    features = document.get("features", []) if isinstance(document, dict) else []
    for feature in features if isinstance(features, list) else []:
        if not isinstance(feature, dict):
            continue
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict) or geometry.get("type") != "LineString":
            continue
        coordinates = geometry.get("coordinates")
        start = True
        for coordinate in coordinates if isinstance(coordinates, list) else []:
            if (not isinstance(coordinate, list) or len(coordinate) < 2
                    or not _in_range(coordinate[1], coordinate[0])):
                start = True
                skipped += 1
                continue
            lon, lat = coordinate[:2]
            if start and points:
                breaks.append(len(points))
            start = False
            points.append((float(lat), float(lon)))
            if len(points) > MOST_POINTS:
                raise NotATrail("The file has more than 5000 points. A trail holds at most "
                                 "5000, so it was not opened.")
    if not points:
        raise NotATrail("The file holds no drive trail: no line of points on the map.")
    return points, breaks, skipped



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


def _kept_spelling(folder: str, typed_name: str) -> str | None:
    typed_path = os.path.join(folder, typed_name)
    if not os.path.isfile(typed_path) or os.path.islink(typed_path):
        return None
    names = sorted(os.listdir(folder), key=lambda name: (name != typed_name, name))
    for name in names:
        path = _STORE.path_of(name)
        if path is not None and os.path.samefile(path, typed_path):
            return name
    return None


@contextmanager
def held_source(path: Path, *, growing=False):
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise Changed
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        if not os.path.samestat(before, info) or info.st_nlink != 1:
            raise Changed
        yield stream, info.st_size
        after = path.lstat()
        if (not os.path.samestat(info, after) or after.st_nlink != 1
                or after.st_size < info.st_size
                or not growing and (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
            raise Changed


def contents(name: str) -> bytes:
    path = _STORE.path_of(name)
    if path is None:
        raise FileNotFoundError
    with held_source(Path(path)) as (stream, size):
        data = stream.read(MOST_BYTES + 1)
        if len(data) != min(size, MOST_BYTES + 1):
            raise Changed
        return data


def _digest(name):
    data = contents(name)
    if len(data) > MOST_BYTES:
        raise Changed
    return sha256(data).hexdigest()


def destination(name: str, replace: bool) -> tuple[str, str]:
    """Find the spelling and bytes the person is about to review, without creating a folder."""
    typed = _stem(name) + ".geojson"
    folder = paths.kept(_STORE.name)
    if folder.is_symlink() or folder.is_junction():
        raise Changed
    existing = _kept_spelling(str(folder), typed)
    if replace:
        if existing is None:
            raise Changed
        return existing, _digest(existing)
    if existing or os.path.lexists(folder / typed):
        raise NameTaken(typed)
    return typed, ""


def save(name, points, *, replace_name: str = "", expected_digest=None, breaks=()) -> str:
    """Write a whole part, then, holding the folder's names, decide what it may replace and
    move it onto its name."""
    stem = _stem(name)
    checked = _validated(points)
    content = json.dumps(to_geojson(checked, breaks=breaks), separators=(",", ":")).encode("utf-8")
    if len(content) > MOST_BYTES:
        raise NotATrail("The trail is larger than 1 MB, so it was not saved.")
    file_name = stem + ".geojson"
    part = None
    try:
        folder = _STORE.folder()
        for _ in range(3):
            candidate = os.path.join(folder, secrets.token_hex(8) + ".part")
            try:
                f = open(candidate, "xb")
            except FileExistsError:
                continue
            part = candidate
            break
        else:
            raise NotWritten("The trail could not be written after three part names were "
                             "already in use, so it was not saved. Any trail kept under that "
                             "name before is as it was.")
        with f:
            kept_files.secure_file(part)
            f.write(content)
        typed = os.path.join(folder, file_name)
        try:
            with kept_files.names_locked(folder):
                kept_name = _kept_spelling(folder, file_name)
                if (replace_name and expected_digest is not None
                        and (kept_name != replace_name or _digest(kept_name) != expected_digest)):
                    raise Changed
                if kept_name is not None and replace_name != kept_name:
                    raise NameTaken(kept_name)
                if (kept_name is None and os.path.lexists(typed)
                        and (os.path.islink(typed) or not os.path.isdir(typed))
                        and replace_name != file_name):
                    raise NameTaken(file_name)
                saved_name = kept_name or file_name
                os.replace(part, os.path.join(folder, saved_name))
        except kept_files.NamesBusy:
            raise NameInProgress(file_name) from None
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
    return saved_name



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
