"""The routes of a Meshtastic node the app has connected: its status, its nodes and its messages.

``GET /api/mesh/status`` asks the hub, which runs a backend for each connected and identified
Meshtastic board. With ``?port=`` it answers for that port. Without one it answers for the only
Meshtastic port, or says that there is none, or lists the ports to choose from. A port the app
has no Meshtastic node on is not repeated back. ``GET /api/mesh/nodes`` chooses its port the
same way and gives the node list and the active channels.

The messages a node hands in reach the app's message list through the bus (:func:`register`
gives the handler of ``mesh.text``). ``POST /api/mesh/messages`` sends one as the person's own,
through :func:`src.core.mesh_messages.send`, and says what the core says. The list is in
memory: nothing of a message's text goes into the activity log, the server's log or an
exception.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from flask import jsonify, request, session

from src.core.mesh_messages import MeshMessages, MessageRefused, send
from src.ui.web import mesh_status_api
from src.ui.web.board_api import CONFIRM

#: A node's id as Meshtastic writes it: "!" and the node number in eight hex digits.
_NODE_ID = re.compile(r"![0-9a-fA-F]{8}")
NAME_THE_NODE = "Name the node by its id, such as !043ae298."
NAME_THE_CHANNEL = "Name the channel by its number, such as 0."


def node_named(value: Any) -> int | None:
    """The node number a request names by its id or by its number, or ``None`` for everyone on
    the channel.

    Raises:
        ValueError: The node is named in another shape.
    """
    if value is None:
        return None
    if isinstance(value, str) and _NODE_ID.fullmatch(value):
        return int(value[1:], 16)
    if type(value) is int and 0 <= value <= 0xFFFFFFFF:
        return value
    raise ValueError(NAME_THE_NODE)


def register(app, *, hub: Callable[[], Any], requires_auth, requires_csrf,
             now: Callable[[], float], store: MeshMessages, device_manager,
             emit: Callable[[str, dict], None], body: Callable[[], dict],
             audit: Callable[..., None], limited: Callable[[], bool],
             known_port: Callable[[str], bool]) -> Callable[[str, dict], None]:
    """Add the routes to *app*. Everything they need of the app is handed in: *hub* gives the
    app's hub, or ``None`` when it has none, *now* gives the app's clock in epoch seconds, *store*
    is the app's message list, *emit* sends a socket event to every page, *body* gives the
    request's JSON object, *audit* writes a line of the activity log, *limited* says whether a
    request is past the limit on requests and *known_port* whether the app knows a port. Gives
    the handler of the bus topic ``mesh.text``, for the app to subscribe.

    A send and a clear each write a line of the activity log: the port, and the channel, whether
    it went to one node and what the app knows of it, or how many messages were removed. Never
    the text and never the other node.

    Each message kept, that came in or went out, goes to every page as ``mesh_message`` with its
    port. A message that goes from a list at its limit to make room goes before it, as
    ``mesh_message_dropped`` with the port, its ``id`` and how many of the port have ``dropped``
    since the list was last cleared."""
    store.on_dropped = lambda port, message_id, dropped: emit(
        "mesh_message_dropped", {"port": port, "id": message_id, "dropped": dropped})

    def port_asked(value: Any, *, known: bool = True):
        """The port a request names, or the answer that says what is wrong with it. With
        *known* false a port the app no longer knows is taken, so that the messages of a board
        that is gone can still be removed."""
        port = "" if value is None else str(value)
        if not port:
            return None, (jsonify({"error": "port is required"}), 400)
        if known and not known_port(port):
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
        """The messages of a port, oldest first, with how many are kept and how many went. While
        any went, ``message`` says so in words."""
        port, wrong = port_asked(request.args.get("port"))
        if wrong:
            return wrong
        listed = store.messages(port)
        dropped = listed["dropped"]
        if dropped:
            older = "1 older one has" if dropped == 1 else f"{dropped:,} older ones have"
            listed["message"] = (
                f"The list holds the {listed['limit']:,} newest messages of this port. {older} "
                "gone from it since it was last cleared.")
        return jsonify(listed)

    @app.route("/api/mesh/messages", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_mesh_send():
        """Send a message from the node on a port as the person's own, to everyone on a channel
        or to one node, and keep it. A refusal says why in the core's words. A board at its
        Dead Man's Switch gate is a 409 with ``gated``."""
        if limited():
            return jsonify({"error": "rate limited"}), 429
        data = body()
        port, wrong = port_asked(data.get("port"))
        if wrong:
            return wrong
        try:
            to = node_named(data.get("to"))
        except ValueError:
            return jsonify({"error": NAME_THE_NODE}), 400
        channel = data.get("channel")
        if channel is not None and type(channel) is not int:
            return jsonify({"error": NAME_THE_CHANNEL}), 400
        text = data.get("text")
        try:
            sent = send(device_manager, hub(), store, port, text if isinstance(text, str) else "",
                        channel=channel, to=to)
        except MessageRefused as refusal:
            if refusal.gated:
                return jsonify({"error": str(refusal), "gated": True}), 409
            return jsonify({"error": str(refusal)}), 400
        words = sent.pop("words")
        audit("mesh_message_sent", user=session.get("user"), port=port, channel=sent["channel"],
              direct=sent["direct"], state=sent["state"])
        emit("mesh_message", {"port": port, "message": sent})
        return jsonify({"state": sent["state"], "message": sent, "words": words})

    @app.route("/api/mesh/messages/<message_id>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    def api_mesh_delete(message_id: str):
        """Remove one message of a port from the app."""
        port, wrong = port_asked(request.args.get("port"), known=False)
        if wrong:
            return wrong
        if not store.delete(port, message_id):
            return jsonify({"error": "That message is not in the list."}), 404
        return jsonify({"deleted": True})

    @app.route("/api/mesh/messages/clear", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_mesh_clear():
        """Remove every message of a port from the app, once the request says it is meant."""
        data = body()
        port, wrong = port_asked(data.get("port"), known=False)
        if wrong:
            return wrong
        if data.get(CONFIRM) is not True:
            return jsonify({"error": "confirm_required", "what": "clear-messages", "message": (
                f"This removes every message of {port} from the app. "
                "Send it again with confirm to go on.")}), 409
        removed = store.clear(port)
        audit("mesh_messages_cleared", user=session.get("user"), port=port, count=removed)
        return jsonify({"removed": removed})

    def heard(_topic: str, event: dict) -> None:
        """Keep a message the hub decoded and send it to every page."""
        kept = store.heard(event)
        if kept is not None:
            emit("mesh_message", {"port": event["port"], "message": kept})

    return heard
