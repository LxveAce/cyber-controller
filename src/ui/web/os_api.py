"""Authenticated local routes for prepared Software OS writes."""

from __future__ import annotations

import ipaddress

from flask import abort, jsonify, request, session

from src.core.os_work import OSWorkService


def register(app, socketio, *, requires_auth, requires_csrf, body, local_only):
    work = OSWorkService(lambda event: socketio.emit("os_work", event))

    def local_request():
        try:
            loopback = ipaddress.ip_address(request.remote_addr).is_loopback
        except (TypeError, ValueError):
            loopback = False
        if not local_only or not loopback:
            abort(403)

    @app.route("/api/os/choices")
    @requires_auth
    def os_choices():
        local_request()
        return jsonify(work.choices(session["csrf"]))

    @app.route("/api/os/work", methods=["POST"])
    @requires_auth
    @requires_csrf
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
    def os_status():
        local_request()
        try:
            return jsonify(work.status(request.args.get("work_id", ""), session["csrf"]))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 404

    @app.route("/api/os/work/confirm", methods=["POST"])
    @requires_auth
    @requires_csrf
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

    return work
