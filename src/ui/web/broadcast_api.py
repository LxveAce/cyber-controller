"""The routes for one intent sent to every capable board at once.

``GET /api/broadcast/intents`` lists every intent with what each connected board would be sent
and why a board would be left out. ``POST /api/broadcast/intent`` sends one, if what would be
sent is still what the person was shown.

The broadcast engine of the device layer translates an intent into each board's own lines and
writes them, each board's on the connection its plan was made on. It is the only way these
routes reach a board.

The device layer (the hub) is built by the web runtime after the app, and a window that did not
build it has none. Every route asks for it when it is called and says so when there is none.
"""
from __future__ import annotations

from typing import Any, Callable

from flask import jsonify, request

from src.core.broadcast import BROADCAST_ACTIONS, BroadcastPlan

#: The most boards a request names.
MAX_PORTS = 64

NO_HUB = "The device layer is not running in this window."


def ports_wrong(ports: Any, known_port: Callable[[str], bool]) -> str:
    """What is wrong with *ports* as the boards an intent is for, or ``""``."""
    if not isinstance(ports, list) or not ports or not all(
            isinstance(port, str) and port for port in ports):
        return "ports must be a list of port names"
    if len(ports) > MAX_PORTS:
        return f"ports names more than {MAX_PORTS} boards"
    unknown = next((port for port in ports if not known_port(port)), None)
    if unknown is not None:
        return f"ports names a port the app does not know: {unknown}"
    return ""


def _intent(plan: BroadcastPlan) -> dict:
    return {"verb": plan.action.verb.value, "label": plan.action.label,
            "category": plan.action.category.value, "description": plan.action.description,
            "ready": len(plan.concrete), "plan": plan.to_dict(), "signature": plan.signature}


def register(app, *, hub: Callable[[], Any], requires_auth, requires_csrf,
             body: Callable[[], dict], audit_command: Callable[..., None],
             limited: Callable[[], bool], known_port: Callable[[str], bool],
             load_settings: Callable[[], dict], confirmed: Callable[[dict], bool],
             confirm_body: Callable[[str, str, str], dict]) -> None:
    """Add the routes to *app*. Everything they need of the app is handed in. *hub* gives the
    device layer, or ``None``. *known_port* says whether the app knows a port."""

    @app.route("/api/broadcast/intents")
    @requires_auth
    def api_broadcast_intents():
        named = request.args.get("ports")
        ports = None if named is None else [port.strip() for port in named.split(",")]
        if ports is not None:
            wrong = ports_wrong(ports, known_port)
            if wrong:
                return jsonify({"error": wrong}), 400
        found = hub()
        if found is None:
            return jsonify({"error": NO_HUB}), 503
        return jsonify([_intent(found.broadcast.plan(verb, ports)) for verb in BROADCAST_ACTIONS])
