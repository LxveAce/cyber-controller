"""List firmware and whether this computer can flash it. GET /api/firmware-list returns rows in
flash_badges.Row.as_dict() form in list order, with local tools and cats in display order. The
flash route checks this same list, so refusal messages match.

``GET /api/firmware-list`` answers ``{"rows": [...], "cats": [...]}``: each row as
``flash_badges.Row.as_dict()`` gives it, in the list's order, with the tools of this computer,
and the groups the rows are in, in the order a page shows them. The flash route asks the same
list before it starts, so a program reads here the words a refused flash answers with.

The route only reads. It writes nothing to the activity log, starts no program, asks nothing of
the network and gives no path of the computer, so it takes a signed-in session and no request
token.
"""
from __future__ import annotations

from flask import jsonify

from src.core import flash_badges


def register(app, *, requires_auth) -> None:
    """Add the route to *app*. Everything it needs of the app is handed in."""

    @app.route("/api/firmware-list")
    @requires_auth
    def api_firmware_list():
        listing = flash_badges.rows()
        return jsonify({"rows": [row.as_dict() for row in listing],
                        "cats": flash_badges.categories(listing)})
