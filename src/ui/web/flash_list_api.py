"""The route that gives the firmware list: every firmware of the app, whether the workspace can
flash it on this computer, and why not.

``GET /api/firmware-list`` answers ``{"rows": [...], "cats": [...]}``: each row as
``flash_badges.Row.as_dict()`` gives it, in the list's order, with the tools of this computer,
and the groups the rows are in, in the order a page shows them. The flash route asks the same
list before it starts, so a program reads here the words a refused flash answers with.

The list route starts no program and asks nothing of the network. Its requirement records can
name the selected local tool path, so the route takes a signed-in session. The separate
requirements request starts a bounded version probe only when ``check_versions=1`` is asked.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from flask import jsonify, request

from src.core import flash_badges, flash_inventory


def refusal(row: flash_badges.Row, unproven: Any) -> dict[str, Any] | None:
    """The 409 answer to a flash of *row*, or None where the flash goes on.

    A row the list offers goes on. A firmware no board has shown flashed with its tool yet
    (``why`` "not shown") goes on where the request says it is meant, with *unproven* the literal
    ``true``; without it the answer asks for that word (``confirm_required``). Every other reason
    is refused whatever the request says, because nothing can work there.
    """
    if not row.reason or (row.why == "not shown" and unproven is True):
        return None
    answer: dict[str, Any] = {"error": row.reason, "why": row.why, "key": row.key}
    if row.why == "not shown":
        answer["confirm_required"] = True
    return answer


def register(app, *, requires_auth, profiles: Mapping[str, Path]) -> None:
    """Add the route to *app*. Everything it needs of the app is handed in: *profiles* are the
    firmware profiles the app read at its start, which its flash route knows."""

    @app.route("/api/firmware-list")
    @requires_auth
    def api_firmware_list():
        listing = flash_badges.rows(paths=profiles)
        return jsonify({"rows": [row.as_dict() for row in listing],
                        "cats": flash_badges.categories(listing)})

    @app.route("/api/firmware-requirements")
    @requires_auth
    def api_firmware_requirements():
        profile_id = request.args.get("profile_id", "")
        build = request.args.get("build", "")
        check = request.args.get("check_versions", "0")
        if (len(profile_id) > 100 or len(build) > 120 or not build.isprintable()
                or check not in ("0", "1")):
            return jsonify({"error": "invalid request"}), 400
        for path in profiles.values():
            raw = flash_badges._read(path)
            if raw and raw.get("id") == profile_id:
                return jsonify(flash_inventory.for_profile(raw, build, check_versions=check == "1"))
        return jsonify({"error": "unknown profile"}), 404
