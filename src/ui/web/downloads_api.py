"""The routes for what the app keeps of its downloads: list them, delete one.

Every build a flash wrote is kept with a record beside it, so that a flash with no network can
write it again (``src/core/downloads.py``). The store refuses a download once it holds 2 GB, and
these are the way to make room. A download is asked for by its name, and no path is given or
taken. Each route is held to a signed-in session, and the delete to the request token.
"""
from __future__ import annotations

import os
from typing import Callable

from flask import jsonify, session

from src.core import downloads, flash_core, kept_files, releases


def _row(name: str, record: downloads.Record) -> dict:
    """A kept download as a page or a script is told of it: its name, what its record says it
    is, its size, and when it was kept, in ISO 8601 and UTC."""
    when = downloads.kept_on(record)
    return {"name": name, "firmware": record.firmware, "release": record.release,
            "build": record.build, "chip": record.chip, "label": record.label,
            "size": record.size, "when": "" if when is None else releases.iso(when.timestamp())}


def register(app, *, requires_auth, requires_csrf, audit: Callable[..., None]) -> None:
    """Add the routes to *app*. Everything they need of the app is handed in."""

    @app.route("/api/downloads")
    @requires_auth
    def api_downloads():
        """The kept downloads, the newest first."""
        warnings = []
        root = downloads.folder()
        recovery_dir = os.path.join(root, ".recovery")
        if (os.path.isdir(recovery_dir)
                and os.path.realpath(recovery_dir) == os.path.join(os.path.realpath(root),
                                                                    ".recovery")):
            for name in os.listdir(recovery_dir):
                if ":" in name or kept_files.is_device_name(name):
                    continue
                path = os.path.join(root, name)
                if not os.path.isfile(path):
                    try:
                        downloads.record_of(path)
                    except downloads.Refused as why:
                        warnings.append(str(why))
        try:
            rows = [_row(name, record) for name, record in downloads.kept()]
        except downloads.Refused:
            rows = []
            for name in os.listdir(root):
                try:
                    record = downloads.kept_as(name)
                except downloads.Refused as why:
                    warnings.append(str(why))
                else:
                    if record is not None:
                        rows.append(_row(name, record))
        answer = {"downloads": sorted(rows, key=lambda row: (row["when"], row["name"]),
                                      reverse=True)}
        if warnings:
            answer["storage_warning"] = " ".join(
                f"{why} Check this computer's storage, then refresh this list. Keep the saved "
                "copy and record if the problem remains." for why in warnings)
        return jsonify(answer)

    @app.route("/api/downloads/<name>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    def api_download_delete(name: str):
        """Remove one kept download and its record. One that a flash is using, or that the
        system does not let go of, stays, and the answer says why."""
        try:
            deleted = flash_core.delete_download(name)
        except kept_files.NotDeleted as why:
            return jsonify({"error": str(why)}), 409
        if not deleted:
            return jsonify({"error": f"There is no kept download called {name}."}), 404
        audit("kept_download_delete", user=session.get("user"), name=name)
        return jsonify({"deleted": name})
