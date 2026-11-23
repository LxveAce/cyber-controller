"""The routes for what a board can do to a target that it or another board found.

``GET /api/targets/actions`` lists, for one target of the pool, each connected board's actions
with every line it would write and the danger of the whole.

The device layer (the hub) is built by the web runtime after the app, and a window that did not
build it has none. Every route asks for it when it is called and says so when there is none.
"""
from __future__ import annotations

from typing import Any, Callable

from flask import jsonify, request

from src.core import safety
from src.core.action_resolver import OfferedAction, PortActions

#: The longest target key taken. A key is a kind and an address, and far shorter.
MAX_KEY = 300

NO_HUB = "The device layer is not running in this window."
NO_RESOLVER = "Target actions could not be loaded in this run. The log says why."
GONE = "That target is no longer in the list. Scan again."
NO_BOARD = "No board is connected."
NO_ACTION = "No connected board has an action for this kind of target."


def as_one(lines) -> str:
    """The lines of an action as one command, the way the consent words show them."""
    return " ; ".join(lines)


def key_wrong(key: Any) -> str:
    """What is wrong with *key* as the key of a target, or ``""``."""
    if not isinstance(key, str) or not key:
        return "target is required"
    if len(key) > MAX_KEY:
        return f"target is longer than {MAX_KEY} characters"
    return ""


def _action(action: OfferedAction) -> dict:
    return {
        "name": action.name,
        "category": action.category.value,
        "description": action.description,
        "lines": list(action.lines),
        "danger": action.danger,
        # The words a person is asked with before a dangerous action is run.
        "label": safety.lab_only_warning_text(as_one(action.lines), action.danger)
        if action.danger else "",
        "needs_argument": action.needs_argument,
        "uses_index": action.uses_index,
    }


def _board(offer: PortActions) -> dict:
    return {"port": offer.port, "firmware": offer.firmware,
            "actions": [_action(action) for action in offer.actions]}


def register(app, *, hub: Callable[[], Any], requires_auth) -> None:
    """Add the routes to *app*. *hub* gives the device layer, or ``None``."""

    def layer():
        """The device layer, or the answer that says why there is none to act with."""
        found = hub()
        if found is None:
            return None, (jsonify({"error": NO_HUB}), 503)
        if found.action_resolver is None:
            return None, (jsonify({"error": NO_RESOLVER}), 503)
        return found, None

    @app.route("/api/targets/actions")
    @requires_auth
    def api_target_actions():
        key = request.args.get("target", "")
        wrong = key_wrong(key)
        if wrong:
            return jsonify({"error": wrong}), 400
        found, refusal = layer()
        if refusal:
            return refusal
        target = found.pool.get(key)
        if target is None:
            return jsonify({"error": GONE}), 404
        offers = found.action_resolver.offers(target)
        none = "" if offers else NO_ACTION if found.dm.list_connected() else NO_BOARD
        return jsonify({"target": target.key, "boards": [_board(offer) for offer in offers],
                        "none": none})
