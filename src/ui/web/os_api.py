"""Authenticated local routes for prepared Software OS writes."""

from __future__ import annotations

from flask import jsonify, request, session

from src.core.os_work import OSWorkService
from src.ui.web import gate_api


def register(app, socketio, *, requires_auth, requires_csrf, body, local_only, behind_proxy):
    work = OSWorkService(lambda event: socketio.emit("os_work", event))

    def local_request():
        gate_api.asked_here(local_only, behind_proxy, "The OS writer is used")

    @app.route("/api/os/choices")
    @requires_auth
    @gate_api.refusals
    def os_choices():
        local_request()
        return jsonify(work.choices(session["csrf"]))

    @app.route("/api/os/work", methods=["POST"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def os_start():
        local_request()
        data = body()
        if not isinstance(data.get("image_id"), str) or not isinstance(data.get("selection"), str):
            return jsonify({"error": "choose an OS and a drive from the current list"}), 400
        try:
            work_id = work.start(data.get("image_id"), data.get("selection"), session["csrf"])
        except KeyError:
            return jsonify({"error": "unknown OS image"}), 404
        except ValueError as exc:
            code = 409 if "busy" in str(exc) else 400
            return jsonify({"error": str(exc)}), code
        return jsonify({"work_id": work_id}), 202

    @app.route("/api/os/work/status")
    @requires_auth
    @gate_api.refusals
    def os_status():
        local_request()
        try:
            return jsonify(work.status(request.args.get("work_id", ""), session["csrf"]))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 404

    @app.route("/api/os/work/confirm", methods=["POST"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def os_confirm():
        local_request()
        data = body()
        if any(not isinstance(data.get(key), str)
               for key in ("work_id", "confirmation", "erase_question")):
            return jsonify({"error": "confirmation is incomplete"}), 400
        try:
            work.confirm(data.get("work_id"), session["csrf"], data.get("confirmation", ""),
                         data.get("erase_question", ""), data.get("ack_unverified") is True)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 409
        return jsonify({"status": "writing"}), 202

    @app.route("/api/os/work/cancel", methods=["POST"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def os_cancel():
        local_request()
        data = body()
        if not isinstance(data.get("work_id"), str):
            return jsonify({"error": "OS work id is required"}), 400
        try:
            work.cancel(data["work_id"], session["csrf"])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 409
        return jsonify({"status": "cancelled"}), 200

    return work
