"""Offline incident imports for HUNT. The Flask route passes the content type, validated raw
CONTENT_LENGTH and a bounded WSGI reader. Without Flask globals, import_response checks the
request and returns (status, body_bytes, headers) using import_incidents and the
default-redacted export_bytes.

Read request bytes only, never a client path. Reject lengths over 2 MiB before reading. The
global 256 KiB limit stays in place because per-request max_content_length overrides aren't
reliable across supported Flask 3.x versions.

Read exactly the declared length in bounded chunks. PEP 3333 permits the server to simulate EOF
there. Never probe past it. The server handles framing discrepancies and timeouts. Early EOF
gives incomplete-body before parsing. Zero reads nothing and yields the empty report.

Use fixed error codes without request values. Never log or persist upload bytes, names, paths or
free text.
"""
from __future__ import annotations

import json
from typing import Callable, Dict, Optional, Tuple

from src.core.incident_export import export_bytes
from src.core.incident_import import MAX_FILE_BYTES, import_incidents

ROUTE_MAX_BYTES = MAX_FILE_BYTES  # 2 MiB
_CHUNK_BYTES = 64 * 1024
_ACCEPTED_MEDIA_TYPE = "application/octet-stream"
_JSON_NO_STORE = {"Content-Type": "application/json", "Cache-Control": "no-store"}

Result = Tuple[int, bytes, Dict[str, str]]


def validated_content_length(raw: Optional[str]) -> Optional[int]:
    """Parse raw WSGI CONTENT_LENGTH as nonempty ASCII digits. Return None for anything else,
    including signed values, so the route answers 411. Werkzeug would turn invalid or negative
    lengths into a valid empty body (0).

    Strip leading zeros and compare as text before int() to avoid Python's digit limit. Return
    ROUTE_MAX_BYTES + 1 for any excess since all oversized requests get 413 before a read.
    """
    if not isinstance(raw, str) or not raw or not raw.isascii() or not raw.isdigit():
        return None
    digits = raw.lstrip("0") or "0"
    cap = str(ROUTE_MAX_BYTES)
    if len(digits) > len(cap) or (len(digits) == len(cap) and digits > cap):
        return ROUTE_MAX_BYTES + 1
    return int(digits)


class _IncompleteBody(Exception):
    """The upload ended before the declared length."""


class _InvalidBodyStream(Exception):
    """The reader returned too many bytes or a value other than bytes or bytearray."""


def _error(status: int, code: str) -> Result:
    """Fixed JSON error code without request data."""
    return status, json.dumps({"error": code}).encode("utf-8"), dict(_JSON_NO_STORE)


def _read_declared_body(read_body: Callable[[int], bytes], length: int) -> bytes:
    """Read the validated length (0 through ROUTE_MAX_BYTES), accumulating partial reads without
    probing beyond it. Zero reads nothing. Early EOF raises _IncompleteBody. A wrong type or
    excess bytes raise _InvalidBodyStream.
    """
    data = bytearray()
    while len(data) < length:
        requested = min(_CHUNK_BYTES, length - len(data))
        chunk = read_body(requested)
        if not isinstance(chunk, (bytes, bytearray)) or len(chunk) > requested:
            raise _InvalidBodyStream
        if not chunk:
            raise _IncompleteBody
        data.extend(chunk)
    return bytes(data)


def import_response(*, content_type: Optional[str], content_length: Optional[int],
                    read_body: Callable[[int], bytes]) -> Result:
    """Validate the request shape and produce the redacted report response. ``read_body(limit)`` returns at most
    ``limit`` bytes from the raw request body. Never raises on ordinary input."""
    media = (content_type or "").split(";", 1)[0].strip().lower()
    if media != _ACCEPTED_MEDIA_TYPE:
        return _error(415, "unsupported-content-type")

    # Reject oversized uploads before reading any bytes.
    if type(content_length) is not int or content_length < 0:
        return _error(411, "length-required")
    if content_length > ROUTE_MAX_BYTES:
        return _error(413, "payload-too-large")

    try:
        data = _read_declared_body(read_body, content_length)
    except _IncompleteBody:
        return _error(400, "incomplete-body")
    except _InvalidBodyStream:
        return _error(400, "invalid-body")

    # The default export redacts private fields.
    return 200, export_bytes(import_incidents(data)), dict(_JSON_NO_STORE)
