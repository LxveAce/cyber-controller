"""HTTP routes of the saved macros: list, read, create, replace and delete.

Running, stopping and recording a macro write to a device, so those routes live with the send
gate in :mod:`src.ui.web.app`. A refusal from a route here carries an ``error`` word the page
branches on and a ``message`` it can show.
"""
from __future__ import annotations

import functools
import logging
from typing import Any, Callable

from flask import jsonify, session
from werkzeug.exceptions import HTTPException

from src.core.macro_catalog import (
    MacroCatalog,
    MacroChanged,
    MacroInvalid,
    MacroLocked,
    MacroNameTaken,
    MacroNotFound,
)
from src.security.macro_storage_owner import StorageUnavailable

log = logging.getLogger(__name__)

LOCKED = ("“Encrypt saved macros” is on and the access gate is locked. Unlock the gate to "
          "open or save encrypted macros.")


def refusal(error: Exception) -> tuple[dict[str, Any], int] | None:
    """The answer for a failure the catalog names, or None for one it does not."""
    if isinstance(error, MacroInvalid):
        return {"error": "invalid", "field": error.field, "message": error.message}, 400
    if isinstance(error, MacroNotFound):
        return {"error": "not_found", "message": "That macro no longer exists."}, 404
    if isinstance(error, MacroNameTaken):
        return {"error": "name_taken", "field": "name",
                "message": "Another macro already uses this name. Choose a different one."}, 409
    if isinstance(error, MacroChanged):
        return {"error": "changed_elsewhere",
                "message": "This macro was changed somewhere else after you opened it. Nothing "
                           "was saved. Reload it, or save yours as a new macro."}, 409
    if isinstance(error, MacroLocked):
        return {"error": "locked", "message": LOCKED}, 423
    if isinstance(error, StorageUnavailable):
        return {"error": "busy",
                "message": "The encrypted store is in use by another operation. Try again."}, 503
    if isinstance(error, OSError):
        return {"error": "storage",
                "message": "The macro file could not be written or removed. Another program "
                           "may have it open."}, 500
    return None


def _firmwares() -> list[dict[str, str]]:
    """The firmwares the editor offers for a macro, by the names the app shows for them."""
    from src.protocols import PROTOCOL_DISPLAY_NAMES

    shown: dict[str, str] = {}
    for name, label in PROTOCOL_DISPLAY_NAMES.items():
        shown.setdefault(label, name)  # "generic" and "raw" are one entry
    return [{"name": name, "label": label} for label, name in shown.items()]


def register(app, *, catalog: MacroCatalog, recorder: Any, requires_auth: Callable,
             requires_csrf: Callable, json_body: Callable[[], dict],
             audit: Callable[..., None]) -> None:
    """Add the saved-macro routes to *app*."""

    def answered(view):
        @functools.wraps(view)
        def wrapper(*args, **kwargs):
            try:
                return view(*args, **kwargs)
            except HTTPException:
                raise  # a body over the size limit, for one: Flask answers those itself
            except Exception as error:  # noqa: BLE001 -- every other failure gets a JSON answer
                answer = refusal(error)
                if answer is None:
                    log.exception("macro request failed")
                    answer = {"error": "internal",
                              "message": "The macros could not be read."}, 500
                elif answer[1] == 500:
                    log.warning("macro storage failed: %s", error)
                return jsonify(answer[0]), answer[1]
        return wrapper

    @app.route("/api/macros")
    @requires_auth
    @answered
    def api_macros():
        """Every saved macro in both stores, the files that were left out and why, where a new
        macro would be saved, and the recording in progress. File paths never leave the
        server: an entry is known by its store and file stem."""
        entries, skipped = catalog.listing()
        encrypting = catalog.encrypting()
        return jsonify({
            "macros": [entry.to_json() for entry in entries],
            "skipped": skipped,
            "store": {"encrypting": encrypting,
                      "unlocked": encrypting and catalog.unlocked()},
            "recording": recorder.recording_status(),
            "firmwares": _firmwares(),
        })

    @app.route("/api/macros/<entry_id>")
    @requires_auth
    @answered
    def api_macro(entry_id: str):
        try:
            entry, macro = catalog.get(entry_id)
        except MacroInvalid as invalid:
            # Nothing is wrong with the request. It is the file that no longer holds a macro.
            return jsonify({"error": "unreadable", "message":
                            "The file no longer holds a valid macro. " + invalid.message}), 422
        created_at = macro.pop("created_at")
        return jsonify({"entry": entry.to_json(), "macro": macro, "created_at": created_at})

    @app.route("/api/macros", methods=["POST"])
    @requires_auth
    @requires_csrf
    @answered
    def api_macro_create():
        entry = catalog.create(json_body().get("macro"))
        audit("macro_saved", user=session.get("user"), macro=entry.id, created=True)
        return jsonify({"entry": entry.to_json()}), 201

    @app.route("/api/macros/<entry_id>", methods=["PUT"])
    @requires_auth
    @requires_csrf
    @answered
    def api_macro_replace(entry_id: str):
        data = json_body()
        entry = catalog.update(entry_id, data.get("macro"), data.get("revision"))
        audit("macro_saved", user=session.get("user"), macro=entry.id, created=False)
        return jsonify({"entry": entry.to_json()})

    @app.route("/api/macros/<entry_id>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    @answered
    def api_macro_delete(entry_id: str):
        catalog.delete(entry_id, json_body().get("revision"))
        audit("macro_deleted", user=session.get("user"), macro=entry_id)
        return "", 204
