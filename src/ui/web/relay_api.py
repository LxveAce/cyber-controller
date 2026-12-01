"""The route by which a person says what the board an LxveNode relays runs.

``POST /api/device/relayed-firmware`` takes a port and a firmware's name, or an empty name to read
the far board's lines as plain text again. The node's own lines never choose it: a name the far
board prints can write any of them.
"""
from __future__ import annotations

from typing import Any, Callable

from flask import jsonify

from src.ui.web.target_actions_api import NO_HUB

NOT_A_NAME = "firmware is the name of a firmware, or empty."


def register(app, *, hub: Callable[[], Any], requires_auth, requires_csrf,
             body: Callable[[], dict], known_port: Callable[[str], bool]) -> None:
    """Add the route to *app*. *hub* gives the device layer, or ``None``. *known_port* says
    whether the app knows a port."""

    @app.route("/api/device/relayed-firmware", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_relayed_firmware():
        data = body()
        port, name = data.get("port"), data.get("firmware")
        if not isinstance(port, str) or not port or not known_port(port):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
        if not isinstance(name, str):
            return jsonify({"error": NOT_A_NAME}), 400
        found = hub()
        if found is None:
            return jsonify({"error": NO_HUB}), 503
        try:
            kept = found.set_relayed_firmware(port, name)
        except ValueError as refusal:
            return jsonify({"error": str(refusal)}), 400
        return jsonify({"port": port, "relayed_firmware": kept})
