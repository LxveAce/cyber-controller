"""Read broadcast availability without exposing a reusable send plan."""

from flask import abort, current_app

from ..kit.dispatch import fixed_view


def _availability(call):
    if "api_broadcast_intents" not in current_app.view_functions:
        abort(503)
    response = fixed_view(current_app, "api_broadcast_intents", "/api/broadcast/intents")
    if response.status_code != 200:
        abort(response)
    intents = response.get_json()
    for intent in intents:
        plan = intent["plan"]
        if plan["words"]:
            plan["words"] = "[withheld]"
        for board in plan["boards"]:
            board["lines"] = ["[withheld]"] * len(board["lines"])
    return intents


def bind(services):
    return {"broadcast.look": _availability}
