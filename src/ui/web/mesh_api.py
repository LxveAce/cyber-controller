"""The routes of a Meshtastic node the app has connected: its status and its messages.

Status and node queries use the requested port or the only Meshtastic port. If there is no
single choice, report no nodes or list the ports. Never echo an unknown port. Node lists include
active channels.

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
             store: MeshMessages, known_port: Callable[[str], bool]) -> Callable[[str, dict], None]:
    """Add the routes to *app*. *hub* gives the app's hub, or ``None`` when it has none, *now*
    gives the app's clock in epoch seconds, *store* is the app's message list and *known_port*
    says whether the app knows a port. Gives the handler of the bus topic ``mesh.text``, for the
    app to subscribe."""

    def port_asked(value: Any):
        """The port a request names, or the answer that says what is wrong with it."""
        port = "" if value is None else str(value)
        if not port:
            return None, (jsonify({"error": "port is required"}), 400)
        if not known_port(port):
            return None, (jsonify({"error": f"Unknown/unregistered port: {port}"}), 400)
        return port, None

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

    @app.route("/api/mesh/messages")
    @requires_auth
    def api_mesh_messages():
        """The messages of a port, oldest first, with how many are kept and how many were not."""
        port, wrong = port_asked(request.args.get("port"))
        if wrong:
            return wrong
        return jsonify(store.messages(port))

    def heard(_topic: str, event: dict) -> None:
        store.heard(event)

    return heard
