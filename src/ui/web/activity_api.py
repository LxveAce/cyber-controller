"""The activity log from inside the app: its last records, whether its chain is whole, and
clearing it.

Any signed-in session reads it. It is cleared only at this computer, and a gate that is set is
asked again first, as for a change of the gate itself: the log is the record of what was done
with the app, and a device on the network must not be able to wipe it.

Clearing leaves one record, which says that the log was cleared and how many records went.
"""
from __future__ import annotations

from flask import jsonify

from src.security.audit_trail import AuditTrail
from src.ui.web.gate_api import asked_here, proved, refusals, sent

#: How many records the card is sent, newest first.
SHOWN = 200


def register(app, *, requires_auth, requires_csrf, trail: AuditTrail | None,
             local_only: bool, behind_proxy: bool) -> None:
    """Add the ``/api/activity-log`` routes to *app*. *trail* is None when the app keeps none."""

    def picture() -> dict:
        if trail is None:
            return {"kept": False}
        return {
            "kept": True,
            "path": str(trail.path) if trail.path is not None else None,
            "bytes": trail.size(),
            "limit_bytes": trail.limit_bytes,
            "older_records": trail.holds_older_records(),
            "shown": SHOWN,
            "records": [{"at": entry.timestamp, "action": entry.action, "details": entry.details}
                        for entry in reversed(trail.tail(SHOWN))],
        }

    @app.route("/api/activity-log")
    @requires_auth
    def activity_log():
        return jsonify(picture())

    @app.route("/api/activity-log/check", methods=["POST"])
    @requires_auth
    @requires_csrf
    def activity_log_check():
        if trail is None:
            return jsonify({"error": "not_kept", "message": "The app keeps no activity log."}), 404
        whole, first_bad = trail.verify_integrity()
        return jsonify({"whole": whole, "first_bad": first_bad, "records": trail.length})

    @app.route("/api/activity-log/clear", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def activity_log_clear():
        asked_here(local_only, behind_proxy, "The activity log is cleared")
        if trail is None:
            return jsonify({"error": "not_kept", "message": "The app keeps no activity log."}), 404
        proved(sent("current"))
        try:
            removed = trail.clear()
        except OSError as failed:
            return jsonify({"error": "not_cleared", "message":
                            f"The log could not be cleared ({failed}). Its older files may be "
                            "gone, and the rest is as it was."}), 500
        return jsonify({"ok": True, "removed": removed, **picture()})
