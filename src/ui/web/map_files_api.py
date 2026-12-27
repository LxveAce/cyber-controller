"""Preview, analyze and export local wardrive logs and camera files."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import stat
from pathlib import Path

from flask import jsonify, request

from src.core import flock_osm, kept_files, wardrive, wardrive_import
from src.core.map_logs import _convert_file, _read_log, _save_copy
from src.core.storage import paths
from src.core.wardrive_import import POINT_LIMIT, ImportFailure
from src.ui.web import gate_api

_CAMERA_EXPORTS = kept_files.Kept("flock", ".csv")
_CAMERA_FIELDS = ("mac", "ssid", "oui", "detection_method", "rssi", "channel",
                  "frequency", "utc", "first_seen", "last_seen", "count")
_CAMERA_COLUMNS = ("source", "lat", "lon", *_CAMERA_FIELDS)
_CAMERA_NUMBERS = {"rssi", "channel", "frequency", "count"}
_CAMERA_FORMATS = (".geojson", ".json")


def _camera_folder() -> Path:
    folder = paths.kept(_CAMERA_EXPORTS.name)
    for directory in (folder.parent, folder):
        try:
            info = directory.lstat()
        except FileNotFoundError:
            break
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_reparse_tag", 0):
            raise ImportFailure("invalid_path", "The app's camera folder must be a local directory.")
    return folder


def _camera_listing() -> dict:
    folder = _camera_folder()
    entries = []
    truncated = False
    if folder.exists():
        with os.scandir(folder) as items:
            for item in items:
                if not item.name.lower().endswith((*_CAMERA_FORMATS, ".csv")):
                    continue
                try:
                    info = item.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                if len(entries) == 200:
                    truncated = True
                    break
                entries.append({"name": item.name, "size": info.st_size})
    entries.sort(key=lambda entry: entry["name"].casefold())
    return {"ok": True, "folder": str(folder), "files": entries, "truncated": truncated}


def _camera_row(feature) -> list | None:
    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        return None
    geometry = feature.get("geometry")
    if not isinstance(geometry, dict) or geometry.get("type") != "Point":
        return None
    coords = geometry.get("coordinates")
    if not isinstance(coords, list) or len(coords) < 2:
        return None
    lon, lat = coords[:2]
    if not (type(lon) in (int, float) and -180 <= lon <= 180
            and type(lat) in (int, float) and -90 <= lat <= 90):
        return None
    props = feature.get("properties")
    if props is None:
        props = {}
    if not isinstance(props, dict):
        return None
    values = {}
    for key in _CAMERA_FIELDS:
        value = props.get(key)
        if key in _CAMERA_NUMBERS:
            values[key] = value if type(value) is int and abs(value) < 2**53 else ""
        else:
            values[key] = wardrive.clean_csv_text(value).strip() if isinstance(value, str) else ""
    source = props.get("source")
    community = (values["detection_method"].casefold() == flock_osm.OSM_DETECTION_METHOD
                 or values["mac"].casefold().startswith("osm:")
                 or (isinstance(source, str) and source.strip().casefold() in
                     ("osm", "openstreetmap", flock_osm.OSM_DETECTION_METHOD)))
    label = "OpenStreetMap" if community else "Local file (unverified)"
    return [label, f"{lat:.6f}", f"{lon:.6f}", *values.values()]


def _camera_csv(rows: list[list]) -> bytes:
    numeric = tuple(i for i, name in enumerate(_CAMERA_COLUMNS)
                    if name in _CAMERA_NUMBERS or name in ("lat", "lon"))
    lines = [wardrive.csv_line((*_CAMERA_COLUMNS, "attribution"))]
    for row in rows:
        credit = flock_osm.ODBL_ATTRIBUTION if row[0] == "OpenStreetMap" else ""
        lines.append(wardrive.csv_line((*row, credit), numeric))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _camera_file(data: dict) -> dict:
    if data == {"action": "folder"}:
        return _camera_listing()
    action = data.get("action")
    path = data.get("path")
    fields = {"action", "path", "digest"} if action == "export" else {"action", "path"}
    if action not in ("review", "export") or set(data) - fields:
        raise ImportFailure("invalid", "Choose a camera file to review or export.")
    if action == "export" and not isinstance(data.get("digest"), str):
        raise ImportFailure("invalid", "Review the file before exporting.")
    if not isinstance(path, str) or "\x00" in path or not path.lower().endswith(_CAMERA_FORMATS):
        raise ImportFailure("invalid_path", "Choose a local camera GeoJSON file (.geojson or .json).")
    body = _read_log(path, kind="camera file")
    digest = hashlib.sha256(body).hexdigest()
    if action == "export" and data["digest"] != digest:
        raise ImportFailure("changed", "The camera file changed. Review it again before saving.")
    collection = json.loads(body.decode("utf-8-sig"))
    if not (isinstance(collection, dict) and collection.get("type") == "FeatureCollection"
            and isinstance(collection.get("features"), list)):
        raise ImportFailure("unsupported", "Choose a GeoJSON FeatureCollection of camera points.")
    features = collection["features"]
    if len(features) > POINT_LIMIT:
        raise ImportFailure("too_many_points", f"Choose a file with at most {POINT_LIMIT:,} features.")
    rows = [row for feature in features if (row := _camera_row(feature)) is not None]
    if not rows:
        raise ImportFailure("no_points", "No camera points with valid coordinates to review.")
    if action == "review":
        attribution = flock_osm.ODBL_ATTRIBUTION if any(row[0] == "OpenStreetMap" for row in rows) else ""
        return {"ok": True, "columns": _CAMERA_COLUMNS, "rows": rows, "digest": digest,
                "rejected": len(features) - len(rows), "attribution": attribution}

    try:
        _camera_folder()
        saved = _save_copy(_CAMERA_EXPORTS, "flock-cameras", _camera_csv(rows))
    except OSError as error:
        raise ImportFailure("save_failed", "Could not save the CSV in the camera folder.") from error
    return {"ok": True, "saved": saved}


def _file_response(result: dict):
    response = jsonify(result)
    response.headers["Cache-Control"] = "no-store"
    status = {"invalid": 400, "invalid_path": 400, "not_file": 400, "not_found": 404,
              "unreadable": 403, "save_failed": 403, "too_large": 413,
              "changed": 409}.get(result.get("code"), 422)
    return response, 200 if result["ok"] else status


def register(app, *, requires_auth, requires_csrf, behind_proxy: bool) -> None:
    @app.route("/api/maps/camera-file", methods=["POST"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def api_map_camera_file():
        gate_api.asked_here(app.extensions["cc_field"].local_only, behind_proxy,
                            "Camera files can be viewed or exported")
        body = request.get_json(silent=True)
        try:
            result = _camera_file(body if isinstance(body, dict) else {})
        except ImportFailure as error:
            result = {"ok": False, "code": error.code, "message": error.message}
        except (ValueError, RecursionError):
            result = {"ok": False, "code": "parse_error", "message": "Could not read this GeoJSON."}
        except FileNotFoundError:
            result = {"ok": False, "code": "not_found", "message": "That camera file was not found."}
        except OSError:
            result = {"ok": False, "code": "unreadable", "message": "Cannot read the camera file or folder."}
        return _file_response(result)

    @app.route("/api/maps/import-file", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_map_file_import():
        if not gate_api.made_here(behind_proxy):
            response = jsonify({
                "ok": False, "code": "not_here",
                "message": "A map file can be read only at this computer, in the app's own "
                           "window or a browser on it; nothing was read.",
            })
            response.headers["Cache-Control"] = "no-store"
            return response, 403
        body = request.get_json(silent=True)
        path = body.get("path") if isinstance(body, dict) else None
        result = wardrive_import.import_file(path)
        response = jsonify(result)
        response.headers["Cache-Control"] = "no-store"
        status = {"invalid_path": 400, "not_file": 400, "not_found": 404,
                  "unreadable": 403, "too_large": 413, "capture_open": 409,
                  "changed": 409}.get(result.get("code"), 422)
        return response, 200 if result["ok"] else status

    @app.route("/api/maps/convert-file", methods=["POST"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def api_map_file_convert():
        gate_api.asked_here(app.extensions["cc_field"].local_only, behind_proxy,
                            "A log can be analyzed or exported")
        body = request.get_json(silent=True)
        try:
            result = _convert_file(body if isinstance(body, dict) else {})
        except ImportFailure as error:
            result = {"ok": False, "code": error.code, "message": error.message}
        except (csv.Error, ValueError):
            result = {"ok": False, "code": "parse_error", "message": "Could not read this WiGLE CSV."}
        except FileNotFoundError:
            result = {"ok": False, "code": "not_found", "message": "That log was not found."}
        except OSError:
            result = {"ok": False, "code": "unreadable", "message": "The app cannot read that log."}
        return _file_response(result)
