"""Inspect and store firmware uploads, manage kept files and check offline coverage.

The filename comes from the URL and the file from the raw request body. Read only the declared
length directly from the server so the store can set its own limit without raising Flask's 256
KiB cap. Reject missing, invalid or oversized lengths before reading.

Allow 30 seconds between pieces, with no total deadline while bytes keep coming. A stalled
sender could otherwise hold a partial file open and block shutdown. Set the timeout before any
response because the server drains the body even after a refusal.

All routes require sign-in and a request token. For uploads check only the header to avoid
reading the body. Accept files only on a loopback-only server from a request made here without a
proxy. A signed-in network device can list or delete files. Letting it supply both file and
destination would allow arbitrary writes to a connected board.
"""
from __future__ import annotations

import functools
import hashlib
from typing import Callable, Optional

from flask import jsonify, request, session

from src.core import firmware_coverage, firmware_file, firmware_files
from src.ui.web.gate_api import asked_here, refusals

_MEDIA_TYPE = "application/octet-stream"
#: A stalled upload would otherwise hold the partial file open and block shutdown.
_SECONDS_FOR_A_PIECE = 30


def declared_length(raw, most: int) -> Optional[int]:
    """Read the server's raw Content-Length so invalid or missing values return None instead of
    looking like an empty file. Compare digits as text before conversion to avoid parsing huge
    integers. Return most + 1 for any length above *most*.
    """
    if not isinstance(raw, str) or not raw or not raw.isascii() or not raw.isdigit():
        return None
    digits, limit = raw.lstrip("0") or "0", str(most)
    if len(digits) > len(limit) or (len(digits) == len(limit) and digits > limit):
        return most + 1
    return int(digits)


def _inspect_file(length: int, read: Callable[[int], bytes]) -> dict:
    if not length:
        raise firmware_files.NotTaken("The file is empty.")
    head = bytearray()
    digest = hashlib.sha256()
    remaining = length
    while remaining:
        asked = min(remaining, 64 * 1024)
        piece = read(asked)
        if not isinstance(piece, (bytes, bytearray)) or len(piece) > asked:
            raise firmware_files.NotTaken("The file did not arrive as bytes.")
        if not piece:
            raise firmware_files.NotTaken("The file stopped arriving before its end.")
        if len(head) < firmware_file.HEAD:
            head.extend(piece[:firmware_file.HEAD - len(head)])
        digest.update(piece)
        remaining -= len(piece)
    what = firmware_file.read(bytes(head))
    return {"size": length, "sha256": digest.hexdigest(), **what._asdict()}


def _waits_for_no_piece_without_end(view):
    """Set the socket timeout before *view* can reply. The server otherwise waits indefinitely for
    the body. It closes each connection after replying, so the timeout can stay set.
    """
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
    """See gate_api.asked_here for local_only and behind_proxy."""

    def no_such(name: str):
        return jsonify({"error": f"There is no firmware file called {name}."}), 404

    @app.route("/api/firmware-files", methods=["POST"])
    @app.around(_waits_for_no_piece_without_end)
    @requires_auth
    @requires_csrf_header
    @refusals
    def api_firmware_file_take():
        """Inspect the incoming bytes or keep them under the supplied name."""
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
            read = request.environ["wsgi.input"].read
            if "inspect" in request.args:
                if request.args.getlist("inspect") != ["1"]:
                    return jsonify({"error": "Invalid inspection request."}), 400
                return jsonify(_inspect_file(length, read))
            name = firmware_files.take(request.args.get("name", ""), length, read)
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
        """List kept files or check the shipped definitions against local downloads."""
        if request.args.get("coverage") == "1":
            return jsonify({"coverage": firmware_coverage.offline_coverage()})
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
