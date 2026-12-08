"""Web route for reading a person-chosen local wardrive file."""

from __future__ import annotations

from flask import jsonify, request

from src.core import wardrive_import


def register(app, requires_auth, requires_csrf) -> None:
    @app.route("/api/maps/import-file", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_map_file_import():
        body = request.get_json(silent=True)
        path = body.get("path") if isinstance(body, dict) else None
        result = wardrive_import.import_file(path)
        response = jsonify(result)
        response.headers["Cache-Control"] = "no-store"
        status = {"invalid_path": 400, "not_file": 400, "not_found": 404,
                  "unreadable": 403, "too_large": 413}.get(result.get("code"), 422)
        return response, 200 if result["ok"] else status
