"""Routes for drive trails kept at this computer."""

from __future__ import annotations

import os

from flask import jsonify

from src.core import kept_files, map_trails
from src.ui.web import gate_api

HERE_ONLY = ("Drive trails are listed, opened and saved only at this computer: in the app's "
             "own window, or in a browser on it. Nothing was read or saved.")


def register(app, *, requires_auth, requires_csrf, body, behind_proxy) -> None:
    @app.route("/api/maps/trails")
    @requires_auth
    def api_map_trails():
        if not gate_api.made_here(behind_proxy):
            return jsonify({"error": HERE_ONLY}), 403
        try:
            trails = map_trails.known()
        except OSError as refused:
            words = "The drive trails could not be listed."
            if refused.strerror:
                words += f" The system said: {refused.strerror}."
            return jsonify({"error": words}), 500
        return jsonify({"trails": trails})

    @requires_csrf
    def save_with_csrf():
        sent = body()
        try:
            name = map_trails.save(sent.get("name"), sent.get("points"),
                                   replace_name=(sent.get("replace")
                                                 if isinstance(sent.get("replace"), str)
                                                 else ""))
        except map_trails.NotATrail as refused:
            return jsonify({"error": str(refused)}), 400
        except map_trails.NameTaken as refused:
            return jsonify({"error": str(refused), "exists": refused.name}), 409
        except map_trails.NameInProgress as refused:
            return jsonify({"error": str(refused)}), 409
        except map_trails.NameMarkLeft as refused:
            return jsonify({"error": str(refused)}), 409
        except map_trails.NotWritten as refused:
            return jsonify({"error": str(refused)}), 500
        return jsonify({"name": name, "count": len(sent["points"])})

    @app.route("/api/maps/trails", methods=["POST"])
    @requires_auth
    def api_map_trail_save():
        if not gate_api.made_here(behind_proxy):
            return jsonify({"error": HERE_ONLY}), 403
        return save_with_csrf()

    @app.route("/api/maps/trails/<name>")
    @requires_auth
    def api_map_trail_open(name: str):
        if not gate_api.made_here(behind_proxy):
            return jsonify({"error": HERE_ONLY}), 403
        if (not name.endswith(".geojson") or name != os.path.basename(name)
                or ":" in name or kept_files.is_device_name(name)):
            return jsonify({"error": "There is no drive trail under that name."}), 404
        try:
            points = map_trails.load(name)
        except map_trails.NotATrail as refused:
            return jsonify({"error": str(refused), "name": name}), 422
        except OSError as refused:
            words = f"{name} could not be read."
            if refused.strerror:
                words += f" The system said: {refused.strerror}."
            return jsonify({"error": words}), 500
        if points is None:
            return jsonify({"error": f"There is no drive trail called {name}."}), 404
        return jsonify({"name": name, "count": len(points), "points": points})
