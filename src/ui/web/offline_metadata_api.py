"""Request-shape handler for the offline SigMF metadata summarize route (Reform > Offline Data).

The Flask route supplies the content type, validated raw CONTENT_LENGTH, bounded WSGI reader and
summarize_sigmf_metadata. Return (status, body_bytes, headers) without Flask globals. Signal
media types select a receive-only decoder after the same checks.

Read only request bytes, never a file or client path. Before reading, reject invalid lengths
with 411 and lengths above the parser's 262144 bytes with 413. This keeps the global 256 KiB
limit. Read exactly the declared length in bounded chunks without probing past it (PEP 3333).
Early EOF gives incomplete-body before parsing. Zero reads nothing and passes empty input.

* Only the caller-supplied request BYTES are read -- never a filename or a client-provided filesystem path.
* Descriptor bytes are capped at the parser's 262144-byte limit, which EQUALS the application's global
  ``MAX_CONTENT_LENGTH`` (256 KiB): this route does NOT widen the global cap. A declared ``Content-Length``
  above the cap is rejected (413) BEFORE any body read; it is validated up front from the raw
  ``CONTENT_LENGTH`` (an invalid/negative declaration -> 411, not a framework-normalized 0).
* The body is read as EXACTLY the validated declared length N (0 <= N <= cap), one bounded chunk at a time,
  requesting only the bytes still outstanding, and never probing past the declared framing (PEP 3333). An EOF
  before N bytes is a fixed ``incomplete-body`` failure raised BEFORE any parsing. N == 0 reads nothing and is
  summarized as the ordinary empty input.
* Error responses carry a FIXED code string with no supplied value. Raw bytes, filenames, paths and free text
  are never logged or persisted here, and nothing is sent outward. The SigMF parser is INJECTED (this module
  imports no parser) so tests can load it by file path without importing the app path; there is no second
  parser and no schema change.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Dict, Optional, Tuple

# The descriptor limit already matches the app's MAX_CONTENT_LENGTH.
MAX_DESCRIPTOR_BYTES = 262144
_CHUNK_BYTES = 64 * 1024
_ACCEPTED_MEDIA_TYPE = "application/octet-stream"
_JSON_NO_STORE = {"Content-Type": "application/json", "Cache-Control": "no-store"}

Result = Tuple[int, bytes, Dict[str, str]]


def validated_content_length(raw: Optional[str]) -> Optional[int]:
    """Read raw WSGI CONTENT_LENGTH because Werkzeug turns invalid or negative lengths into zero, a
    valid empty body. Only nonempty ASCII digits qualify. Return None otherwise for a 411
    response.

    Strip leading zeros and compare as text before int() to avoid Python's digit limit. Any
    excess becomes MAX_DESCRIPTOR_BYTES + 1 since the route returns 413 before reading.
    """
    if not isinstance(raw, str) or not raw or not raw.isascii() or not raw.isdigit():
        return None
    digits = raw.lstrip("0") or "0"
    cap = str(MAX_DESCRIPTOR_BYTES)
    if len(digits) > len(cap) or (len(digits) == len(cap) and digits > cap):
        return MAX_DESCRIPTOR_BYTES + 1
    return int(digits)


class _IncompleteBody(Exception):
    """EOF before the declared length means the upload was cut short."""


class _InvalidBodyStream(Exception):
    """The reader returned too many bytes or a value other than bytes or bytearray."""


def _error(status: int, code: str) -> Result:
    """Return a fixed JSON error code without request values."""
    return status, json.dumps({"error": code}).encode("utf-8"), dict(_JSON_NO_STORE)


def _read_declared_body(read_body: Callable[[int], bytes], length: int) -> bytes:
    """Accumulate partial reads up to the validated length (0 through MAX_DESCRIPTOR_BYTES). Never
    read past it or read at all for zero. Raise _IncompleteBody on early EOF and
    _InvalidBodyStream on excess bytes or a wrong type.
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


# JSON.parse can round larger integers. Send those as decimal strings so the browser
# shows the exact value without changing the parser's output.
_JS_MAX_SAFE_INT = 2 ** 53 - 1


def _display_safe(obj: Any) -> Any:
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, int):
        return str(obj) if (obj > _JS_MAX_SAFE_INT or obj < -_JS_MAX_SAFE_INT) else obj
    if isinstance(obj, list):
        return [_display_safe(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _display_safe(v) for k, v in obj.items()}
    return obj


def summarize_response(*, content_type: Optional[str], content_length: Optional[int],
                       read_body: Callable[[int], bytes],
                       summarize: Callable[[bytes], Dict[str, Any]]) -> Result:
    """read_body(limit) supplies at most limit raw bytes. For SigMF, summarize accepts text or
    bytes. Ordinary input errors do not raise. A processed request returns 200 even if the
    parser reports unsupported or invalid input. Reserve 4xx for transport and framing errors.
    """
    media = (content_type or "").split(";", 1)[0].strip().lower()
    if media != _ACCEPTED_MEDIA_TYPE:
        return _error(415, "unsupported-content-type")

    # Check the declared size before reading from the stream.
    if type(content_length) is not int or content_length < 0:
        return _error(411, "length-required")
    if content_length > MAX_DESCRIPTOR_BYTES:
        return _error(413, "payload-too-large")

    try:
        data = _read_declared_body(read_body, content_length)
    except _IncompleteBody:
        return _error(400, "incomplete-body")
    except _InvalidBodyStream:
        return _error(400, "invalid-body")

    # Accepted parser: bytes -> deterministic dict, never raises on ordinary bytes, bounded output. A genuine
    # internal programming error is deliberately NOT caught here (it must surface, not silently 200).
    result = summarize(data)
    return 200, json.dumps(_display_safe(result)).encode("utf-8"), dict(_JSON_NO_STORE)
