"""Status, nodes and messages for connected, identified Meshtastic boards.

Status and node queries use the requested port or the only Meshtastic port. If there is no
single choice, report no nodes or list the ports. Never echo an unknown port. Node lists include
active channels.

The hub delivers mesh.text through the bus. Send the user's own messages through
src.core.mesh_messages.send and report its result. Keep messages in memory. Never include their
text in the activity log, server log or exceptions.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Callable

from flask import jsonify, request, session

from src.core.mesh_messages import MeshMessages, MessageRefused, send
from src.ui.web import field_wiring, mesh_status_api
from src.ui.web.board_api import CONFIRM

#: A node's id as Meshtastic writes it: "!" and the node number in eight hex digits.
_NODE_ID = re.compile(r"![0-9a-fA-F]{8}")
NAME_THE_NODE = "Name the node by its id, such as !043ae298."
NAME_THE_CHANNEL = "Name the channel by its number, such as 0."


def node_named(value: Any) -> int | None:
    """Return the node number from an id or number, or None for a channel broadcast. Other forms
    raise ValueError.
    """
    if value is None:
        return None
    if isinstance(value, str) and _NODE_ID.fullmatch(value):
        return int(value[1:], 16)
    if type(value) is int and 0 <= value <= 0xFFFFFFFF:
        return value
    raise ValueError(NAME_THE_NODE)


@dataclass(frozen=True)
class MeshDesk:
    store: MeshMessages
    transmit: Callable
    clear: Callable
    limited: Callable


def register(app, *, hub: Callable[[], Any], requires_auth, requires_csrf,
             now: Callable[[], float], store: MeshMessages, device_manager,
             emit: Callable[[str, dict], None], body: Callable[[], dict],
             audit: Callable[..., None], limited: Callable[[], bool],
             known_port: Callable[[str], bool]) -> Callable[[str, dict], None]:
    """Return the mesh.text handler for the app to subscribe. *hub* may return None, *now* gives
    epoch seconds and *store* holds messages. *body* reads JSON, *limited* checks the request
    limit and *known_port* checks port names.

    *audit* records the port. For sends include the channel, whether the message was direct
    and the outcome. For clears include the count removed. Never log the text or other node.

    Use *emit* to send each kept incoming or outgoing message and its port to every page as
    mesh_message. If a full list drops a message, send mesh_message_dropped with its port and id
    first. The list response includes the drop count.
    """
    store.on_dropped = lambda port, message_id: emit(
        "mesh_message_dropped", {"port": port, "id": message_id})

    def transmit(port, text, *, channel, to, reviewed=None, stopped=None):
        sent = send(device_manager, hub(), store, port, text, channel=channel, to=to,
                    reviewed=reviewed, stopped=stopped)
        words = sent.pop("words")
        try:
            audit("mesh_message_sent", user=session.get("user"), port=port, channel=sent["channel"],
                  direct=sent["direct"], state=sent["state"])
            emit("mesh_message", {"port": port, "message": sent})
        except Exception as error:
            # The write has already happened. Never invite another send on a notification error.
            logging.getLogger(__name__).warning("Mesh notification failed (%s)", type(error).__name__)
        return {"state": sent["state"], "message": sent, "words": words}

    def clear(port, expected=None):
        removed = store.clear(port, expected=expected)
        audit("mesh_messages_cleared", user=session.get("user"), port=port, count=removed)
        return removed

    app.extensions["cc_mesh"] = MeshDesk(store, transmit, clear, limited)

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
    def api_mesh_send(*, stopped=field_wiring.not_admitted):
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
            return jsonify(transmit(port, text if isinstance(text, str) else "",
                                    channel=channel, to=to, stopped=stopped))
        except MessageRefused as refusal:
            if refusal.gated:
                return jsonify({"error": str(refusal), "gated": True}), 409
            return jsonify({"error": str(refusal)}), 409 if refusal.overtaken else 400

    field_wiring.admitted_on_arrival(
        app, "api_mesh_send", "stopped", device_manager.stop_order.admit)

    @app.route("/api/mesh/messages/<message_id>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    def api_mesh_delete(message_id: str):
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
        return jsonify({"removed": clear(port)})

    def heard(_topic: str, event: dict) -> None:
        """Keep a message the hub decoded and send it to every page."""
        kept = store.heard(event)
        if kept is not None:
            emit("mesh_message", {"port": event["port"], "message": kept})

    return heard
