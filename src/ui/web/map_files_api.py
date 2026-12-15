"""Web route for reading a person-chosen local wardrive file."""

from __future__ import annotations

from flask import jsonify, request

from src.core import wardrive_import
from src.ui.web import gate_api


def register(app, *, requires_auth, requires_csrf, behind_proxy: bool) -> None:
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
