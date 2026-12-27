"""Manage builds kept for offline flashing and check GitHub for newer releases. Each flashed build
has a record beside it. At 2 GB the store refuses further downloads until someone makes room.
Use names only. Never accept or return paths. All routes require sign-in, and deletion and
update checks also need the request token.
"""
from __future__ import annotations

from typing import Callable

from flask import jsonify, session

from src.core import downloads, flash_core, kept_builds, kept_files


def register(app, *, requires_auth, requires_csrf, audit: Callable[..., None]) -> None:

    @app.route("/api/downloads")
    @requires_auth
    def api_downloads():
        """The kept downloads, the newest first."""
        return jsonify(kept_builds.inventory())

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

    @app.route("/api/firmware-updates", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_firmware_updates():
        """Ask GitHub for the latest release of each firmware a download is kept of. A kept
        download whose record names no firmware is named, and is not checked."""
        return jsonify(kept_builds.compare(kept_builds.rows(downloads.kept())))
