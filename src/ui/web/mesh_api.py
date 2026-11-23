"""The routes of a Meshtastic node the app has connected: its status and its messages.

``GET /api/mesh/status`` asks the hub, which runs a backend for each connected and identified
Meshtastic board. With ``?port=`` it answers for that port. Without one it answers for the only
Meshtastic port, or says that there is none, or lists the ports to choose from. A port the app
has no Meshtastic node on is not repeated back. ``GET /api/mesh/nodes`` chooses its port the
same way and gives the node list and the active channels.

The messages a node hands in reach the app's message list through the bus (:func:`register`
gives the handler of ``mesh.text``). The list is in memory: nothing of a message's text goes
into the activity log, the server's log or an exception.
"""
from __future__ import annotations

from typing import Any, Callable

from flask import jsonify, request

from src.core.mesh_messages import MeshMessages
from src.ui.web import mesh_status_api


def register(app, *, hub: Callable[[], Any], requires_auth, now: Callable[[], float],
             store: MeshMessages) -> Callable[[str, dict], None]:
    """Add the routes to *app*. *hub* gives the app's hub, or ``None`` when it has none, *now*
    gives the app's clock in epoch seconds, and *store* is the app's message list. Gives the
    handler of the bus topic ``mesh.text``, for the app to subscribe."""

    @app.route("/api/mesh/status")
    @requires_auth
    def api_mesh_status():
        """The status of the asked port's Meshtastic node, or of the only one."""
        port = request.args.get("port") or None
        return jsonify(mesh_status_api.status_for(hub(), port, now=now()))

    @app.route("/api/mesh/nodes")
    @requires_auth
    def api_mesh_nodes():
        """The nodes and the active channels of the asked port's Meshtastic node, or of the
        only one."""
        port = request.args.get("port") or None
        return jsonify(mesh_status_api.nodes_for(hub(), port, now=now()))

    def heard(_topic: str, event: dict) -> None:
        store.heard(event)

    return heard
