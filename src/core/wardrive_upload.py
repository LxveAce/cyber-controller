"""Upload WigleWifi-1.6 CSV to WiGLE or WDG Wars with explicit opt-in. Require a saved token for
the selected service. Send only to its fixed HTTPS endpoint, never a supplied URL. WiGLE uses
the encoded Basic token. WDG Wars uses a 64-hex X-API-Key.

The Wardrive tab writes a WigleWifi-1.6 CSV; this module hands it straight to a wardriving upload service so
the operator never has to open a browser. It's opt-in and credential-gated: nothing is sent until a per-service
token is set in Settings, and each upload only ever targets that service's one fixed HTTPS endpoint below —
there is no user-supplied URL, so it can't be pointed anywhere else.

Two services are supported, both taking the same WigleWifi CSV the Wardrive tab already produces:
- **WiGLE** (wigle.net): the "Encoded for use" token as HTTP ``Authorization: Basic``.
- **WDG Wars** (wdgwars.pl): a 64-hex API key in the ``X-API-Key`` header.

The pure pieces (multipart build, response parse, credential check, provider table) are unit-tested with no
network; the one network call is guarded so an offline device reports a clean error instead of raising.
"""
from __future__ import annotations

import codecs
import http.client
import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Optional, Tuple

DEFAULT_TIMEOUT = 60.0            # a wardrive CSV can be large; give the upload room but don't hang forever.
_BOUNDARY = "----CyberControllerWardriveBoundary7MA4YWxkTrZu0gW"
#: The largest file one upload sends. WiGLE states no limit of its own on its public pages.
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
#: What the first line of a WiGLE CSV starts with.
_WIGLE_FIRST_LINE = b"WigleWifi-"


class UploadError(Exception):
    """An upload could not be completed (offline, bad credentials, the service rejected the file). The caller
    surfaces the message and leaves the CSV on disk to retry later."""


class NotAWardriveFile(UploadError):
    """The file is not one this module sends: it is larger than one upload, or (as
    :class:`NotAWigleCsv`) not a WiGLE CSV where only one is taken. Nothing was sent."""


class NotAWigleCsv(NotAWardriveFile):
    """The file was not sent: the caller takes only a WiGLE CSV, and this one is not. Nothing was
    sent."""


# Compatibility name for callers that import WigleError.
WigleError = UploadError


def _looks_ok_2xx(status: int) -> bool:
    return 200 <= status < 300


def _b(s: str) -> bytes:
    return s.encode("utf-8")


def build_multipart(filename: str, filedata: bytes, extra_fields: "Optional[Dict[str, str]]" = None,
                    boundary: str = _BOUNDARY) -> "Tuple[str, bytes]":
    """Build a ``multipart/form-data`` body carrying the CSV under the ``file`` field (plus any extra text
    fields, e.g. ``donate=on`` for WiGLE). Returns ``(content_type, body_bytes)``. Pure + unit-testable."""
    parts: list[bytes] = []
    for name, value in (extra_fields or {}).items():
        parts.append(_b(f"--{boundary}\r\n"))
        parts.append(_b(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'))
        parts.append(_b(f"{value}\r\n"))
    parts.append(_b(f"--{boundary}\r\n"))
    parts.append(_b(f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'))
    parts.append(_b("Content-Type: text/csv\r\n\r\n"))
    parts.append(filedata)
    parts.append(_b(f"\r\n--{boundary}--\r\n"))
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


def parse_wigle_response(text: str) -> Dict[str, Any]:
    """WiGLE's JSON reply -> ``{"transid": ..., "message": ...}`` on success, or raise :class:`UploadError`
    with WiGLE's own message on a rejection. WiGLE returns ``{"success": true, "results":[{"transid": ...}]}``
    (older responses put ``transid`` at the top level); a failure carries ``success: false`` + ``message``."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise UploadError(f"WiGLE returned a non-JSON response: {text[:120]!r}") from exc
    if not isinstance(data, dict):
        raise UploadError("WiGLE returned an unexpected response")
    if not data.get("success", False):
        raise UploadError(str(data.get("message") or "WiGLE rejected the upload"))
    transid = ""
    results = data.get("results")
    if isinstance(results, list) and results and isinstance(results[0], dict):
        transid = str(results[0].get("transid") or "")
    transid = transid or str(data.get("transid") or "")
    return {"transid": transid, "message": str(data.get("message") or "uploaded")}


def parse_wdgwars_response(text: str) -> Dict[str, Any]:
    """The caller verified HTTP 2xx. Accept unfamiliar success formats and extract a JSON
    message or ID when available. Raise only for an explicit JSON error or success:false.
    """
    text = (text or "").strip()
    if not text:
        return {"transid": "", "message": "uploaded"}
    try:
        data = json.loads(text)
    except ValueError:
        return {"transid": "", "message": text[:200]}     # plain-text "OK"-style body on a 2xx = success
    if isinstance(data, dict):
        if data.get("success") is False or data.get("error"):
            raise UploadError(str(data.get("message") or data.get("error") or "WDG Wars rejected the upload"))
        tid = str(data.get("id") or data.get("transid") or data.get("session") or "")
        return {"transid": tid, "message": str(data.get("message") or data.get("status") or "uploaded")}
    return {"transid": "", "message": "uploaded"}


class Provider:
    """A wardriving upload target: a fixed HTTPS endpoint, how to attach the credential, and how to read the
    reply. Code-controlled (the operator picks a key, never a URL), so it is not an SSRF surface."""

    def __init__(self, key: str, label: str, url: str,
                 auth: "Callable[[str], Tuple[str, str]]", parse: "Callable[[str], Dict[str, Any]]",
                 extra_fields: "Optional[Dict[str, str]]" = None) -> None:
        self.key = key
        self.label = label
        self.url = url
        self._auth = auth
        self._parse = parse
        self.extra_fields = extra_fields or {}

    def auth_header(self, token: str) -> "Tuple[str, str]":
        return self._auth(token)

    def parse(self, text: str) -> Dict[str, Any]:
        return self._parse(text)


PROVIDERS: "Dict[str, Provider]" = {
    "wigle": Provider(
        "wigle", "WiGLE", "https://api.wigle.net/api/v2/file/upload",
        auth=lambda t: ("Authorization", f"Basic {t}"), parse=parse_wigle_response),
    "wdgwars": Provider(
        "wdgwars", "WDG Wars", "https://wdgwars.pl/api/upload-csv",
        auth=lambda t: ("X-API-Key", t), parse=parse_wdgwars_response),
}
DEFAULT_PROVIDER = "wigle"


def get_provider(key: str) -> Provider:
    return PROVIDERS.get((key or "").strip().lower(), PROVIDERS[DEFAULT_PROVIDER])


def provider_choices() -> "list[Tuple[str, str]]":
    """(key, label) pairs for the UI provider selector, in a stable order."""
    return [(k, p.label) for k, p in PROVIDERS.items()]


def is_configured(token: "str | None") -> bool:
    """Offer upload only when the token is nonempty."""
    return bool((token or "").strip())


def _is_wigle_csv(data: bytes) -> bool:
    """Whether *data* is a WiGLE CSV: its first line that is not blank, with a UTF-8 byte order
    mark taken off, starts with ``WigleWifi-``."""
    return data.removeprefix(codecs.BOM_UTF8).lstrip().startswith(_WIGLE_FIRST_LINE)


def upload_csv(csv_path: str, token: str, *, provider: str = DEFAULT_PROVIDER, donate: bool = False,
               timeout: float = DEFAULT_TIMEOUT, any_format: bool = False) -> Dict[str, Any]:
    """Upload the WigleWifi CSV at *csv_path* to the chosen *provider* using *token*. Returns the parsed
    result (a ``transid``/``message``) and the ``format`` the file was sent as; raises
    :class:`UploadError` on any failure (no token, unreadable file, offline, non-2xx, rejection).
    Never raises anything else.

    A file larger than :data:`MAX_UPLOAD_BYTES` is never sent, and a file that is not a WiGLE CSV
    is sent only when *any_format* says the caller takes one: both raise
    :class:`NotAWardriveFile` before anything leaves the computer."""
    prov = get_provider(provider)
    token = (token or "").strip()
    if not token:
        raise UploadError(f"no {prov.label} token set — add it in Settings ▸ Wardrive uploads first")
    # A pasted token may contain internal line breaks even after stripping. Reject it here
    # because http.client can include the entire header value in a logged exception.
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in token):
        raise UploadError(f"that {prov.label} token looks malformed (it has a line break or control "
                          f"character) — re-copy the value as a single line")
    if not prov.url.lower().startswith("https://"):   # Never upload over plaintext.
        raise UploadError("refusing to upload over a non-HTTPS endpoint")
    name = os.path.basename(csv_path)
    try:
        with open(csv_path, "rb") as fh:
            data = fh.read(MAX_UPLOAD_BYTES + 1)
    except OSError as exc:
        raise UploadError(f"could not read {name}: {exc}") from exc
    if not data:
        raise UploadError("the wardrive CSV is empty — capture some APs first")
    if len(data) > MAX_UPLOAD_BYTES:
        raise NotAWardriveFile(f"{name} is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB, "
                               "more than one upload sends from here, so nothing was sent.")
    wigle = _is_wigle_csv(data)
    if not (wigle or any_format):
        raise NotAWigleCsv(f"{name} is not a WiGLE CSV: its first line does not start with "
                           "WigleWifi. Only a WiGLE CSV is sent from here, so nothing was sent.")
    sent_as = {"format": "WiGLE CSV" if wigle else "not a WiGLE CSV, sent as it is"}

    fields = dict(prov.extra_fields)
    if donate and prov.key == "wigle":
        fields["donate"] = "on"
    content_type, body = build_multipart(name, data, fields)
    hdr_name, hdr_val = prov.auth_header(token)
    req = urllib.request.Request(
        prov.url, data=body, method="POST",
        headers={
            hdr_name: hdr_val,
            "Content-Type": content_type,
            "Accept": "application/json",
            "User-Agent": "CyberController-Wardrive/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — fixed https endpoint
            status = getattr(resp, "status", 200)
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body_txt = ""
        try:
            body_txt = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        if exc.code in (401, 403):
            raise UploadError(f"{prov.label} rejected the token ({exc.code}) — check the token in Settings") from exc
        try:
            return prov.parse(body_txt)   # a JSON error body -> its message
        except UploadError:
            raise
        except Exception as exc2:  # noqa: BLE001
            raise UploadError(f"{prov.label} upload failed (HTTP {exc.code})") from exc2
    except urllib.error.URLError as exc:
        # urllib raises it only while it connects and sends.
        raise UploadError(f"couldn't reach {prov.label} (offline?): {exc}") from exc
    except (OSError, http.client.HTTPException) as exc:
        # These come while the answer is awaited or read, after the whole request went out.
        raise UploadError(f"{prov.label} gave no answer the app could read after the whole file "
                          f"went out ({exc}). The file may have arrived. Look at your uploads on "
                          f"{prov.label} before you send it again.") from exc
    if not _looks_ok_2xx(status):
        raise UploadError(f"{prov.label} upload failed (HTTP {status})")
    return {**prov.parse(raw), **sent_as}
