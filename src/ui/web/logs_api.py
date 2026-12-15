"""The routes for the app's own log files: list them, delete one.

Any signed-in session lists them. One is deleted by its name with the request token, never the
file the app writes to now. When every file is full, nothing more is written to a file until
one is deleted, and the list says so. No answer names a path.

The app's own folder is listed. When the app was started with a log file of another name or
place, the list says that the log is written elsewhere, and does not name where.
"""
from __future__ import annotations

from typing import Callable

from flask import jsonify, session

from src.core import kept_files, log_files


def _picture() -> dict:
    handler = log_files.writing()
    files, file_bytes = ((handler.files, handler.file_bytes) if handler is not None
                         else (log_files.FILES, log_files.FILE_BYTES))
    full = handler is not None and handler.still_full()
    picture = {"files": log_files.known(), "limit_bytes": files * file_bytes, "full": full,
               "not_written": handler.not_written if handler is not None else 0,
               "elsewhere": handler is not None and not log_files.writes_here(handler)}
    if full:
        picture["message"] = log_files.full_words(files, file_bytes)
    faults = log_files.launcher_faults()
    if faults:
        picture["launcher_faults"] = faults
    return picture


def register(app, *, requires_auth, requires_csrf, audit: Callable[..., None]) -> None:

    @app.route("/api/logs")
    @requires_auth
    def api_logs():
        return jsonify(_picture())

    @app.route("/api/logs/<name>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    def api_log_delete(name: str):
        try:
            deleted = log_files.delete(name)
        except kept_files.NotDeleted as why:
            return jsonify({"error": str(why)}), 409
        if not deleted:
            return jsonify({"error": f"There is no log file called {name}."}), 404
        audit("log_file_delete", user=session.get("user"), name=name)
        return jsonify(_picture())
