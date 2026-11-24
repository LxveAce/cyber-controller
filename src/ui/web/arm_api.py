"""The routes for the arm gate of a board whose firmware gates its attacks (LxveOS).

``GET /api/arm`` says what the board on a port last said of its gate, in words.
"""
from __future__ import annotations

import time
from typing import Callable

from flask import jsonify, request

from src.core import arm_gate

NO_BOARD = "No board on that port."


def register(app, *, dm, requires_auth, known_port: Callable[[str], bool]) -> None:
    """Add the routes to *app*. Everything they need of the app is handed in. *dm* is the device
    manager, and *known_port* says whether the app knows a port."""

    @app.route("/api/arm")
    @requires_auth
    def api_arm_state():
        port = request.args.get("port", "")
        if not port or not known_port(port):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
        device = dm.get_device(port)
        if device is None:
            return jsonify({"error": NO_BOARD}), 404
        return jsonify(arm_gate.view(device, time.monotonic()))
