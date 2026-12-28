"""Read and convert local map logs using the same checks for both interfaces."""

import hashlib
import os
import stat
from pathlib import Path

from src.core import kept_files, local_paths, wardrive, wardrive_import, wardrive_planner
from src.core.field import files
from src.core.wardrive_import import POINT_LIMIT, TEXT_FILE_LIMIT, ImportFailure

_EXPORTS = {
    "kml": wardrive.wigle_csv_to_kml,
    "gpx": wardrive.wigle_csv_to_gpx,
    "geojson": wardrive.wigle_csv_to_geojson,
}


def _read_log(path: str, *, kind: str = "WiGLE CSV",
              expected: tuple[int, str] | None = None) -> bytes:
    why = local_paths.refusal(path)
    if why:
        raise ImportFailure("invalid_path", why)
    chosen = Path(path)
    before = chosen.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ImportFailure("not_file", "Choose a regular file.")
    with chosen.open("rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or not os.path.samestat(before, info):
            raise ImportFailure("changed", "The log changed. Choose it again.")
        if info.st_size > TEXT_FILE_LIMIT:
            raise ImportFailure("too_large", f"Choose a {kind} of at most 16 MiB.")
        body = source.read(info.st_size + 1)
        if info.st_mtime_ns != os.fstat(source.fileno()).st_mtime_ns or len(body) != info.st_size:
            raise ImportFailure("changed", "The log changed. Choose it again.")
        if expected:
            digest = hashlib.sha256(body).hexdigest()
            wardrive_import.verify_saved_log(chosen, info, expected, digest)
    return body


def _save_copy(folder: kept_files.Kept, stem: str, data: bytes) -> str:
    path = folder.take_name(stem)
    try:
        files.atomic_write_private(Path(path), data)
    finally:
        folder.let_go(path)
    return path


def _save_export(text: str, kind: str) -> str:
    data = _EXPORTS[kind](text).encode("utf-8")
    return _save_copy(kept_files.Kept("map-exports", "." + kind), "wardrive", data)


def _convert_file(data: dict, *, expected: tuple[int, str] | None = None) -> dict:
    path = data.get("path")
    if not isinstance(path, str) or not path or "\x00" in path:
        raise ImportFailure("invalid_path", "Choose a local WiGLE CSV.")
    kind = data.get("format")
    nodes = data.get("nodes", 3)
    if "format" in data:
        if not isinstance(kind, str) or kind not in _EXPORTS:
            raise ImportFailure("invalid", "Choose KML, GPX or GeoJSON.")
        if not isinstance(data.get("digest"), str) or set(data) - {"path", "format", "digest"}:
            raise ImportFailure("invalid", "Analyze the log before saving an export.")
    elif type(nodes) is not int or not 1 <= nodes <= 5000 or set(data) - {"path", "nodes"}:
        raise ImportFailure("invalid", "Choose a whole number of nodes from 1 to 5,000.")

    body = _read_log(path, expected=expected)
    digest = expected[1] if expected else hashlib.sha256(body).hexdigest()
    return _convert_body(data, body, digest)


def _convert_body(data: dict, body: bytes, digest: str) -> dict:
    kind = data.get("format")
    nodes = data.get("nodes", 3)
    if kind and data["digest"] != digest:
        raise ImportFailure("changed", "The log changed. Analyze it again before saving.")
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = body.decode("latin-1")
    if wardrive_import.sniff_wardrive_format(text) != "wigle":
        raise ImportFailure("unsupported", "Analysis and export require a WiGLE CSV.")
    count = len(wardrive.wigle_csv_to_points(text))
    if count > POINT_LIMIT:
        raise ImportFailure("too_many_points", f"File exceeds the {POINT_LIMIT}-point limit.")
    if kind:
        if not count:
            raise ImportFailure("no_points", "No mappable points to export.")
        try:
            saved = _save_export(text, kind)
        except (OSError, ValueError) as error:
            raise ImportFailure(
                "save_failed", "Could not save the export in the app's folder.") from error
        return {"ok": True, "saved": saved}
    summary = wardrive.summarize_wigle_csv(text)
    if not summary["networks"]:
        raise ImportFailure("no_networks", "No readable networks in this WiGLE CSV.")
    return {"ok": True, "summary": summary, "plan": wardrive_planner.format_plan(text, nodes),
            "count": count, "digest": digest}
