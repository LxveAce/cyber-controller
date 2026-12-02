"""The routes for the firmware files a person brings: hand one over, list them, delete one.

A file is handed over as the bytes of the request, with its name in the address. Every other
request of the app is held to 256 KiB. This one has a limit of its own, and it does not widen
that one: it reads the bytes itself, straight from the server, as many as the request said it
has and no more, and never through the parts of the framework that hold the general limit. The
length a request declares is read strictly, and a request that declares none, or more than the
store takes, is answered before one byte is read.

The next bytes of a file are waited for half a minute and no longer. A sender that goes away
without closing its connection would otherwise hold the request, its half of a file and the
app's close without end. One that keeps bringing bytes, however slowly, is not ended. The limit
is set before anything is answered: after a refusal, which reads nothing, the server reads off
what the sender still sends, and that waits no longer either.

Each route is held to a signed-in session and the request token. The token of the route that
takes a file is looked for in the request's header only, so that the body is not read to find
one.

A file is handed over only at this computer: the app open to this computer alone, the request
from this computer, and no proxy in between. A signed-in device on the network lists the files
and deletes one, and brings none: with a file of its own choosing and a place of its own
choosing it could put anything on a board that is plugged into this computer.
"""
from __future__ import annotations

import functools
from typing import Callable, Optional

from flask import jsonify, request, session

from src.core import firmware_files
from src.ui.web.gate_api import asked_here, refusals

_MEDIA_TYPE = "application/octet-stream"
#: How long the next bytes of a file are waited for. A sender that brings nothing for this
#: long is taken for gone. Without a limit the request, its half of a file and the app's close
#: would wait for it without end.
_SECONDS_FOR_A_PIECE = 30


def declared_length(raw, most: int) -> Optional[int]:
    """The length a request declares in its ``Content-Length``, or None when it declares none
    that can be read. A length over *most* comes back as ``most + 1``, whatever it is.

    The server's own field is read, and not the framework's number, which turns a length it
    cannot read into 0. That would be a file of no bytes where it is a request that did not
    say. The digits are held against *most* as text first, so a number of any length is never
    made into one.
    """
    if not isinstance(raw, str) or not raw or not raw.isascii() or not raw.isdigit():
        return None
    digits, limit = raw.lstrip("0") or "0", str(most)
    if len(digits) > len(limit) or (len(digits) == len(limit) and digits > limit):
        return most + 1
    return int(digits)


def _waits_for_no_piece_without_end(view):
    """Set the limit on the request's socket before anything of *view* can answer. The server
    the app runs on reads a body with no limit of time, and hands the request's socket in. The
    limit stays on the socket afterwards: that server closes every connection once it has
    answered."""
    @functools.wraps(view)
    def limited(*args, **kwargs):
        connection = request.environ.get("werkzeug.socket")
        if connection is not None:
            connection.settimeout(_SECONDS_FOR_A_PIECE)
        return view(*args, **kwargs)

    return limited


def register(app, *, requires_auth, requires_csrf, requires_csrf_header,
             audit: Callable[..., None], limited: Callable[[], bool],
             local_only: bool, behind_proxy: bool) -> None:
    """Add the routes to *app*. Everything they need of the app is handed in.
    ``gate_api.asked_here`` says what the two flags mean."""

    def no_such(name: str):
        return jsonify({"error": f"There is no firmware file called {name}."}), 404

    @app.route("/api/firmware-files", methods=["POST"])
    @_waits_for_no_piece_without_end
    @requires_auth
    @requires_csrf_header
    @refusals
    def api_firmware_file_take():
        """Take the bytes of the request into the store as a firmware file, and say what it is.
        The name the file came with is in the address, as ``name``."""
        asked_here(local_only, behind_proxy, "A firmware file is handed over")
        if limited():
            return jsonify({"error": "rate limited"}), 429
        if (request.content_type or "").split(";", 1)[0].strip().lower() != _MEDIA_TYPE:
            return jsonify({"error": f"A file is sent as {_MEDIA_TYPE}."}), 415
        length = declared_length(request.environ.get("CONTENT_LENGTH"), firmware_files.MOST_BYTES)
        if length is None:
            return jsonify({"error": "The request does not say how long the file is."}), 411
        if length > firmware_files.MOST_BYTES:
            return jsonify({"error": "The file is larger than "
                                     f"{firmware_files.MOST_BYTES // (1024 * 1024)} MB, the "
                                     "largest that is taken."}), 413
        try:
            name = firmware_files.take(request.args.get("name", ""), length,
                                       request.environ["wsgi.input"].read)
        except firmware_files.NotTaken as why:
            return jsonify({"error": str(why)}), 400
        except firmware_files.NotWritten as why:
            return jsonify({"error": str(why)}), 500
        except TimeoutError:
            return jsonify({"error": "The file stopped arriving. Nothing more of it came for "
                                     f"{_SECONDS_FOR_A_PIECE} seconds, so nothing of it was "
                                     "kept."}), 408
        audit("firmware_file_add", user=session.get("user"), name=name, size=length)
        what = firmware_files.what_is(name)
        if what is None:
            # Another request deleted it between its arrival and this look at it.
            return no_such(name)
        return jsonify({"name": name, "size": length, **what._asdict()})

    @app.route("/api/firmware-files")
    @requires_auth
    def api_firmware_files():
        """The files in the store, the newest first, each with what it says it is."""
        try:
            files = firmware_files.known()
        except OSError as refused:
            return jsonify({"error": (
                "The firmware files could not be listed. The system said: "
                f"{refused.strerror}. No file was removed. Check that this computer can read "
                "the firmware-files folder, then try again.")}), 500
        return jsonify({"files": files})

    @app.route("/api/firmware-files/<name>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    def api_firmware_file_delete(name: str):
        """Remove one file from the store. One that the system does not let go of stays, and
        the answer says that it is in use."""
        try:
            deleted = firmware_files.delete(name)
        except firmware_files.NotDeleted as why:
            return jsonify({"error": str(why)}), 409
        if not deleted:
            return no_such(name)
        audit("firmware_file_delete", user=session.get("user"), name=name)
        return jsonify({"deleted": name})
