"""The route of the mesh card: the status of a Meshtastic node the app has connected.

``GET /api/mesh/status`` asks the hub, which runs a backend for each connected and identified
Meshtastic board. With ``?port=`` it answers for that port. Without one it answers for the only
Meshtastic port, or says that there is none, or lists the ports to choose from. A port the app
has no Meshtastic node on is not repeated back.

The route only reads what the hub already holds. It opens, probes and writes nothing.
"""
from __future__ import annotations

from typing import Any, Callable

from flask import jsonify, request

from src.ui.web import mesh_status_api


def register(app, *, hub: Callable[[], Any], requires_auth, now: Callable[[], float]) -> None:
    """Add the route to *app*. *hub* gives the app's hub, or ``None`` when it has none, and
    *now* gives the app's clock in epoch seconds."""

    @app.route("/api/mesh/status")
    @requires_auth
    def api_mesh_status():
        """The status of the asked port's Meshtastic node, or of the only one."""
        port = request.args.get("port") or None
        return jsonify(mesh_status_api.status_for(hub(), port, now=now()))
