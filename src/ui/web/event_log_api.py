"""The route that reads what the target list and the routing rules did since the app started.

``GET /api/event-log`` gives the hub's event history (:class:`src.core.cross_comm.EventHistory`)
to any signed-in session, as the activity log and the Meshtastic messages are given. A page asks
with ``after``, the number of the last record it holds, and gets the records after it, oldest
first. Each kind of record says how many went to make room and whether any went after the
page's cursor. The route publishes nothing and sends nothing.

Every text of a record came from a board, the air or a person: a page shows each as text, and
never as markup.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from flask import jsonify, request

#: The longest cursor taken. A history numbers fewer records than twenty digits can write.
_AFTER = re.compile(r"[0-9]{1,20}")
AFTER_WRONG = "after is the number of the last record the page holds: a whole number from 0."


def register(app, *, hub: Callable[[], Any], requires_auth) -> None:
    """Add the route to *app*. *hub* gives the app's hub, or ``None`` when it has none."""

    @app.route("/api/event-log")
    @requires_auth
    def api_event_log():
        after = request.args.get("after", "0")
        if not _AFTER.fullmatch(after):
            return jsonify({"error": AFTER_WRONG}), 400
        held = hub()
        if held is None:
            return jsonify({"kept": False})
        return jsonify({"kept": True, **held.events.read(int(after))})
