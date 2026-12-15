"""The route that cracks a capture file of this computer, named by its full path.

The file is read where it is: nothing is uploaded, copied or written over. The path and the
wordlist are each taken only as a full path on a drive of this computer, before the file
system is asked about either. The crack asks the same yes for each run as the crack of a saved
capture, and shares its one crack at a time, its Stop and the app's close.

A file of this computer is chosen at this computer, and what the route answers tells what is on
its disk and the key of a network a file holds. So the route is taken only from a request made
here (:func:`gate_api.made_here`), asked before the body is read. Its token is taken from
the ``X-CSRF-Token`` header alone, so that no check reads the body before that question.

A run of a file belongs to no saved capture. Its events carry ``"key": ""``, and nothing of
Captured Handshakes is changed by it. They name the file and the wordlist and carry the key, so
they go only to the sockets made at this computer (:data:`HERE`). A run of a saved capture is
told to every signed-in socket: a device that may start it may read its key in the captures.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable

from flask import jsonify, request, session

from src.core import crack_pipeline, local_paths, tool_process
from src.core.lifecycle import ScopeClosedError, dispatch_owned
from src.ui.web import gate_api

log = logging.getLogger(__name__)

ONLY_HERE = ("A capture file is cracked by its path only at this computer: in the app's own "
             "window, or in a browser on it. Nothing was read on this computer. A capture in "
             "Captured Handshakes can still be cracked from this device.")
#: The room of the sockets made at this computer, joined at their connect.
HERE = "made-at-this-computer"
NOT_STARTED = "The crack could not be started, so nothing was cracked. Start it again."


def register(app, socketio, *, requires_auth, requires_csrf_header, audit: Callable[..., None],
             owner: dict, owner_lock: threading.Lock, start_lock: threading.Lock,
             closing: threading.Event, closing_answer: Callable[[], Any],
             reserve: Callable[[str], Callable[[], None]], behind_proxy: bool) -> None:
    """Add the route to *app*. *owner* is the app's one crack: its ``busy``, ``stop``,
    ``handle``, ``key`` and ``wordlist``, read and written under *owner_lock*. A run is
    reserved with *reserve* and then claimed, both under *start_lock*, and not once *closing*
    is set: a close that begins afterwards waits for it. A run that starts is written to the
    activity log with *audit*, by the names of its files and never their paths.
    :func:`gate_api.made_here` says what *behind_proxy* means."""

    @app.route("/api/crack/file", methods=["POST"])
    @requires_auth
    @requires_csrf_header
    def api_crack_file():
        """Start a dictionary crack of the capture file at ``path`` with ``engine`` (native,
        hashcat or aircrack) and ``wordlist``, streamed on ``crack_log`` and ended with one
        ``crack_done``, both to :data:`HERE`. Refused without ``consent: true``."""
        if not gate_api.made_here(behind_proxy):
            return jsonify({"error": ONLY_HERE}), 403
        data = request.get_json(force=True, silent=True)
        if not isinstance(data, dict):
            data = {}
        if data.get("consent") is not True:
            return jsonify({"error": "per-run authorized-use consent is required"}), 403
        path = str(data.get("path", "")).strip()
        refused = local_paths.refusal(path)
        if refused:
            return jsonify({"error": refused}), 400
        engine = str(data.get("engine", "native")).strip().lower() or "native"
        if engine not in crack_pipeline.ENGINES:
            return jsonify({"error": crack_pipeline.CHOOSE_AN_ENGINE}), 400
        wordlist = str(data.get("wordlist", "")).strip()
        try:
            crack_pipeline.validate_crack_input(path, engine)
            crack_pipeline.validate_wordlist(wordlist)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        with start_lock, owner_lock:
            if closing.is_set():
                return closing_answer()
            if owner["busy"]:
                return jsonify({"error": "a crack is already running"}), 409
            try:
                release = reserve("crack")
            except ScopeClosedError:
                return closing_answer()
            except Exception:  # noqa: BLE001 -- nothing was claimed, and the person is told
                log.exception("A crack of a capture file could not be reserved")
                return jsonify({"error": NOT_STARTED}), 500
            owner.update(busy=True, stop=False, key="", wordlist=wordlist)
        audit("crack_file_run", user=session.get("user"), capture=os.path.basename(path),
              wordlist=os.path.basename(wordlist), engine=engine)

        def emit(line: str) -> None:
            socketio.emit("crack_log", {"line": str(line)}, to=HERE)

        def done(result: dict) -> None:
            socketio.emit("crack_done", result, to=HERE)

        def register_proc(handle: tool_process.CaptureHandle) -> None:
            with owner_lock:
                owner["handle"] = handle
                stopped = owner["stop"]
            if stopped:
                handle.cancel()

        def worker() -> None:
            try:
                emit(f"[consent affirmed] {os.path.basename(path)} · "
                     f"{os.path.basename(wordlist)} · engine={engine}")
                res = crack_pipeline.crack_file(path, wordlist, engine, emit,
                                                should_stop=lambda: owner["stop"],
                                                on_proc=register_proc)
                if res.cracked:
                    shown = crack_pipeline.recovered_key_text(res.password, res.password_hex)
                    emit(f"RECOVERED -> {res.ssid or res.bssid}: {shown}")
                    done({"cracked": True, "key": "", "ssid": res.ssid, "password": res.password,
                          "password_hex": res.password_hex, "detail": res.detail})
                else:
                    emit(f"[done] {res.detail}")
                    done({"cracked": False, "key": "", "detail": res.detail})
            except Exception as exc:  # noqa: BLE001 -- said in the log, never taken for a result
                emit(f"[error] {exc}")
                done({"cracked": False, "key": "", "detail": str(exc)})

        def end() -> None:
            with owner_lock:
                owner.update(busy=False, handle=None, key="", wordlist="")
            release()

        dispatch_owned(socketio.start_background_task, worker, end)
        return jsonify({"started": True}), 202
