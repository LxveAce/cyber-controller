"""Read this session's target, routing and action histories. Any signed-in session can query the
hub's EventHistory. Pass the last record number as after to get newer records oldest first. Each
kind reports its drop count and whether any loss followed the cursor. actions=1 adds the full
separate action history with its own cursor.

The route publishes nothing and sends nothing. Every text of a record came from a board, the air
or a person: a page shows each as text, and never as markup.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from flask import jsonify, request

from src.core import redaction
from src.core.field.files import LiveRing

#: The longest cursor taken. A history numbers fewer records than twenty digits can write.
_AFTER = re.compile(r"[0-9]{1,20}")
AFTER_WRONG = "after is the number of the last record the page holds: a whole number from 0."
_ACTION_LIMIT = 200
_OUTCOMES = {"success", "sent", "failed", "partial", "unknown", "skipped", "held"}


def _action_label(value: Any) -> str:
    if type(value) is not str or len(value) > 160 or not value.isprintable():
        return ""
    if any(redaction.names_a_secret(word) for word in value.split()):
        return "[removed]"
    # Device ports and target addresses identify the row on this signed-in page.
    masked = redaction.redact(value, redaction.Known())
    if masked.removed.keys() - {"port", "mac"} or masked.key_lines:
        return "[removed]"
    return value


def register(app, *, hub: Callable[[], Any], requires_auth,
             now: Callable[[], float]) -> Callable[[str, dict], None]:
    """Register the read route and return the listener for ``action.executed``."""
    actions = LiveRing(_ACTION_LIMIT)

    def record_action(_topic: str, event: dict) -> None:
        if not isinstance(event, dict):
            return
        # The older publisher reports only completed sends, under "device" without a status.
        device = _action_label(event.get("device"))
        status = event.get("status", "sent" if device else "unknown")
        action = _action_label(event.get("action"))
        if event.get("source") == "broadcast":
            action = "Broadcast"
        elif action in (event.get("command"), event.get("detail")):
            action = "Device command"
        actions.add({
            "at": now(),
            "action": action or "Action",
            "port": _action_label(event.get("port")) or device,
            "target": _action_label(event.get("target_ssid")) or _action_label(event.get("target_mac")),
            "status": status if type(status) is str and status in _OUTCOMES else "unknown",
        })

    @app.route("/api/event-log")
    @requires_auth
    def api_event_log():
        after = request.args.get("after", "0")
        if not _AFTER.fullmatch(after):
            return jsonify({"error": AFTER_WRONG}), 400
        held = hub()
        if held is None:
            return jsonify({"kept": False})
        result = {"kept": True, **held.events.read(int(after))}
        if request.args.get("actions") == "1":
            page = actions.since(0)
            records = [dict(row, sequence=i) for i, row in enumerate(page.rows, page.dropped + 1)]
            result["actions"] = {"records": records, "latest": page.next_cursor,
                                 "limit": _ACTION_LIMIT, "dropped": page.dropped}
        return jsonify(result)

    return record_action
