"""Upload WigleWifi-1.6 CSV to WiGLE or WDG Wars with explicit opt-in. Require a saved token for
the selected service. Send only to its fixed HTTPS endpoint, never a supplied URL. WiGLE uses
the encoded Basic token. WDG Wars uses a 64-hex X-API-Key.

Multipart construction, parsing and credential checks work offline. Network failures return
errors without raising. The queue records send_file outcomes and also supports aircraft
archives and mesh nodes for WDG Wars. test_key checks a saved key with its service.
"""
from __future__ import annotations

import base64
import codecs
import gzip
import hashlib
import hmac
import http.client
import io
import json
import math
import os
import re
import secrets
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlsplit

DEFAULT_TIMEOUT = 60.0            # a wardrive CSV can be large; give the upload room but don't hang forever.
_BOUNDARY = "----CyberControllerWardriveBoundary7MA4YWxkTrZu0gW"
_USER_AGENT = "CyberController-Wardrive/1.0"
#: The largest file one upload sends. WiGLE states no limit of its own on its public pages.
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
#: What the first line of a WiGLE CSV starts with.
_WIGLE_FIRST_LINE = b"WigleWifi-"


class UploadError(Exception):
    """An upload could not be completed (offline, bad credentials, the service rejected the file). The caller
    surfaces the message and leaves the CSV on disk to retry later."""


class UploadStopped(UploadError):
    """The upload was stopped before the request left this computer."""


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
                    boundary: str = _BOUNDARY, file_type: str = "text/csv") -> "Tuple[str, bytes]":
    """Return (content_type, body_bytes) for multipart/form-data with the file in ``file`` and
    optional text fields such as donate=on. No I/O.
    """
    parts: list[bytes] = []
    for name, value in (extra_fields or {}).items():
        parts.append(_b(f"--{boundary}\r\n"))
        parts.append(_b(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'))
        parts.append(_b(f"{value}\r\n"))
    parts.append(_b(f"--{boundary}\r\n"))
    parts.append(_b(f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'))
    parts.append(_b(f"Content-Type: {file_type}\r\n\r\n"))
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
               timeout: float = DEFAULT_TIMEOUT, any_format: bool = False,
               check_stop: Callable[[], None] | None = None) -> Dict[str, Any]:
    """Upload the WigleWifi CSV at *csv_path* to the chosen *provider* using *token*. Returns the parsed
    result (a ``transid``/``message``) and the ``format`` the file was sent as; raises
    :class:`UploadError` on any failure (no token, unreadable file, offline, non-2xx, rejection).
    After file preparation, *check_stop* can raise :class:`UploadStopped` to cancel the request.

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
            "User-Agent": _USER_AGENT,
        },
    )
    if check_stop is not None:
        check_stop()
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


# What a service did with one file. The first four are final; "auth" waits for a working key and
# "retry" for another attempt.
DONE, DUPLICATE, REJECTED, NOTHING, AUTH, RETRY = "done", "duplicate", "rejected", "nothing", "auth", "retry"

UPLOAD_HOSTS = ("api.wigle.net", "wdgwars.pl", "wardrift.net")
ACCEPTS = {"wigle": ("wigle",), "wdgwars": ("wigle", "aircraft_gz", "mesh_gz")}
REPLY_LIMIT = 64 * 1024
CSV_HEAD = 64 * 1024
SEND_TIMEOUT = 180.0
TEST_TIMEOUT = 30.0
MESH_BATCH = 1000
MESH_FILE_LIMIT = 64 * 1024 * 1024
# Sightings dated before 2024 come from a clock that was never set; after 2100, from a broken one.
EARLIEST_SIGHTING = 1704067200
LATEST_SIGHTING = 4102444800

_WDGWARS = "https://wdgwars.pl"
_WDGWARS_FILE_PATHS = ("/api/v2/upload-csv", "/api/upload-csv")
_KEY_CHECKS = {"wigle": "https://api.wigle.net/api/v2/profile/user", "wdgwars": _WDGWARS + "/api/me"}
_MASK = "•" * 4
_MESH_IDS = {"meshtastic": re.compile(r"[0-9a-f]{8}"), "meshcore": re.compile(r"[0-9a-f]{16}")}
_MESH_PUBLIC_KEY = re.compile(r"[0-9a-f]{64}")
_MESH_ROLES = ("COMPANION", "REPEATER", "ROOM_SERVER", "SENSOR")
_MESHTASTIC_REPEATERS = ("ROUTER", "ROUTER_LATE", "ROUTER_CLIENT", "REPEATER")
_MESHTASTIC_SENSORS = ("SENSOR", "LOST_AND_FOUND")
_MESH_COUNTS = ("imported", "already_seen", "merged", "rejected")


class _Unreachable(Exception):
    """The service gave no answer at all."""


def mask_key(value: "str | None") -> str:
    """A saved key as the page may show it: dots, then the last four characters of a long one."""
    value = (value or "").strip()
    if not value:
        return ""
    return _MASK + value[len(value) - 4:] if len(value) > 8 else _MASK


def outcome(state: str, detail: str, ref: str = "") -> Dict[str, str]:
    return {"state": state, "detail": detail, "ref": ref}


def https_request(method: str, url: str, headers: Dict[str, str], body: "bytes | None",
                  timeout: float) -> "Tuple[int, str]":
    """One request to an upload service, answering ``(status, reply text)``.

    The host must be one of :data:`UPLOAD_HOSTS` and a redirect is handed back as it came, so a key
    only ever reaches the service it belongs to. Network trouble raises ``OSError`` or
    ``http.client.HTTPException``."""
    target = urlsplit(url)
    if target.scheme != "https" or target.hostname not in UPLOAD_HOSTS or target.port is not None:
        raise ValueError("not an upload endpoint")
    connection = http.client.HTTPSConnection(target.hostname, timeout=timeout)
    try:
        connection.request(method, target.path, body=body, headers=headers)
        reply = connection.getresponse()
        return reply.status, reply.read(REPLY_LIMIT).decode("utf-8", "replace")
    finally:
        connection.close()


def _call(transport, method: str, url: str, headers: Dict[str, str], body: "bytes | None",
          timeout: float) -> "Tuple[int, str]":
    try:
        return transport(method, url, headers, body, timeout)
    except (OSError, http.client.HTTPException):
        # The original error is dropped: its text can repeat a header, and the key is in one.
        raise _Unreachable() from None


def _keeping_back(transport, key: str):
    """The transport, with the key taken out of every reply: a service can repeat what it was sent."""
    def ask(method, url, headers, body, timeout):
        status, text = transport(method, url, headers, body, timeout)
        return status, text.replace(key, _MASK)
    return ask


def _headers(auth: "Tuple[str, str]", content_type: str = "") -> Dict[str, str]:
    headers = {auth[0]: auth[1], "Accept": "application/json", "User-Agent": _USER_AGENT}
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def _key_problem(label: str, token: "str | None") -> str:
    """Why this key cannot go in a header, or "" when it can."""
    token = (token or "").strip()
    if not token:
        return f"No {label} key is saved"
    if len(token) > 200 or not all("!" <= c <= "~" for c in token):
        return f"The saved {label} key has a space, a line break or an unusual character. Save it again as one line"
    return ""


def _json(text: str) -> Dict[str, Any]:
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _words(value: Any, limit: int = 120) -> str:
    """Text from a reply or a file, made fit to show: printable, on one line, short."""
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:limit]


def _reason(answer: Dict[str, Any]) -> str:
    for name in ("message", "error", "detail", "reason"):
        said = _words(answer.get(name))
        if said:
            return said
    return ""


def _count(answer: Dict[str, Any], name: str) -> int:
    value = answer.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _finite(value: Any) -> "float | None":
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _refusal(label: str, status: int, reason: str = "", what: str = "the file") -> Dict[str, str]:
    if status in (401, 403):
        return outcome(AUTH, f"{label} did not accept the key (HTTP {status})")
    if status in (408, 425, 429) or status >= 500:
        return outcome(RETRY, f"{label} is busy (HTTP {status}). Try again later")
    if status == 413:
        return outcome(REJECTED, f"{label} says {what} is too large")
    return outcome(REJECTED, f"{label} refused {what} (HTTP {status})" + (f": {reason}" if reason else ""))


def _wigle_ref(answer: Dict[str, Any]) -> str:
    results = answer.get("results")
    listed = results.get("transids") if isinstance(results, dict) else results
    for entry in listed if isinstance(listed, list) else ():
        if isinstance(entry, dict):
            return _words(str(entry.get("transId") or entry.get("transid") or ""), 64)
    return _words(str(answer.get("transid") or ""), 64)


def wigle_outcome(status: int, text: str) -> Dict[str, str]:
    """WiGLE's answer to a file. A refusal that says the file is already there counts as delivered."""
    answer = _json(text)
    if status == 200 and answer.get("success") is not False:
        return outcome(DONE, "WiGLE took the file", _wigle_ref(answer))
    reason = _reason(answer)
    if status == 200:
        refused = outcome(REJECTED, f"WiGLE refused the file: {reason or 'no reason given'}")
    else:
        refused = _refusal("WiGLE", status, reason)
    said = reason.lower()
    if refused["state"] == REJECTED and ("already" in said or "duplicate" in said):
        return outcome(DUPLICATE, "WiGLE already had this file")
    return refused


def wdgwars_outcome(status: int, text: str) -> Dict[str, str]:
    """WDG Wars' answer to a CSV or an aircraft archive."""
    answer = _json(text)
    reason = _reason(answer)
    if status in (200, 201, 202):
        if answer.get("ok") is False or answer.get("success") is False or answer.get("error"):
            return outcome(REJECTED, f"WDG Wars refused the file: {reason or 'no reason given'}")
        return outcome(DONE, "WDG Wars took the file", _words(str(answer.get("job_id") or ""), 64))
    if status == 409 and "duplicate" in text.lower():
        return outcome(DUPLICATE, "WDG Wars already had this file")
    return _refusal("WDG Wars", status, reason)


def has_data_row(head: bytes) -> bool:
    """Whether the start of a WiGLE CSV shows a row below its two heading lines."""
    lines = [line for line in head.splitlines() if line.strip()]
    return len(lines) >= 3 and lines[0].startswith(_WIGLE_FIRST_LINE)


def _mesh_role(network: str, role: Any) -> str:
    role = str(role or "").upper()
    if network == "meshcore":
        return role if role in _MESH_ROLES else "REPEATER"
    if role in _MESHTASTIC_REPEATERS:
        return "REPEATER"
    return "SENSOR" if role in _MESHTASTIC_SENSORS else "COMPANION"


def _mesh_record(node: Dict[str, Any]) -> "Dict[str, Any] | None":
    network, node_id = node.get("network"), node.get("node_id")
    shape = _MESH_IDS.get(network) if isinstance(network, str) else None
    if shape is None or not isinstance(node_id, str) or not shape.fullmatch(node_id):
        return None
    public_key = node.get("public_key")
    if network == "meshcore" and not (isinstance(public_key, str) and _MESH_PUBLIC_KEY.fullmatch(public_key)
                                      and public_key.startswith(node_id)):
        return None
    reported = node.get("reported")
    reported = reported if isinstance(reported, dict) else {}
    lat, lon = _finite(reported.get("lat")), _finite(reported.get("lon"))
    if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180 or (abs(lat) < 1e-6 and abs(lon) < 1e-6):
        return None
    first_seen = _finite(node.get("first_seen"))
    if first_seen is None or not EARLIEST_SIGHTING <= first_seen < LATEST_SIGHTING:
        return None
    best = node.get("best")
    best = best if isinstance(best, dict) else {}
    hops = node.get("hops", best.get("hops"))
    record = {
        "node_id": node_id, "node_type": _mesh_role(network, node.get("role")),
        "name": _words(node.get("name"), 64) or node_id,
        "lat": round(lat, 6), "lon": round(lon, 6),
        "rssi": _finite(node.get("rssi", best.get("rssi"))),
        "first_seen": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(first_seen)),
        # WDG Wars files every mesh node under this one type, whichever network it was heard on.
        "type": "MESHCORE", "network": network,
    }
    if network == "meshcore":
        record["public_key"] = public_key
    if isinstance(hops, int) and not isinstance(hops, bool):
        record["path_hops"] = hops
    return record


def wdgwars_mesh_records(document: Dict[str, Any]) -> "list[Dict[str, Any]]":
    """The nodes of a mesh file that WDG Wars can place: each at the position it reported for itself.

    Where the receiver stood is never sent, and a node that gave no position of its own is left out."""
    nodes = document.get("nodes")
    records = (_mesh_record(node) for node in (nodes if isinstance(nodes, list) else ()) if isinstance(node, dict))
    return [record for record in records if record is not None]


def wdgwars_mesh_body(records: "list[Dict[str, Any]]", key: str, nonce: str = "") -> bytes:
    """The signed envelope WDG Wars takes mesh nodes in: the records in base64, a nonce, and the
    HMAC-SHA256 of nonce then data under the person's own key."""
    nonce = nonce or secrets.token_hex(8)
    payload = {"networks": [], "aircraft": [], "meshcore_nodes": records}
    data = base64.b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(key.encode("utf-8"), (nonce + data).encode("ascii"), hashlib.sha256).hexdigest()
    return json.dumps({"data": data, "nonce": nonce, "sig": sig}, separators=(",", ":")).encode("ascii")


class MeshTally:
    """Adds up what WDG Wars said about each batch of one mesh file."""

    def __init__(self) -> None:
        self.counts = dict.fromkeys(_MESH_COUNTS, 0)
        self.skipped = 0
        self.reasons: Dict[str, int] = {}

    def add(self, status: int, text: str, size: int) -> "Dict[str, str] | None":
        """Count the reply to a batch of ``size`` nodes. Returns the outcome that ends the upload,
        or None to go on with the next batch."""
        answer = _json(text)
        if status == 413 and answer.get("error") != "payload-too-large":
            return outcome(RETRY, "WDG Wars is busy (HTTP 413). Try again later")
        if status != 200:
            return _refusal("WDG Wars", status, _reason(answer), what="the nodes")
        if answer.get("ok") is False or answer.get("error"):
            return outcome(REJECTED, f"WDG Wars refused the nodes: {_reason(answer) or 'no reason given'}")
        counts = {name: _count(answer, "meshcore_" + name) for name in _MESH_COUNTS}
        if not any(counts.values()):
            note = " ".join(str(answer.get(name) or "") for name in ("info", "message", "note")).lower()
            if "already uploaded recently" in note or "no new processing" in note:
                self.skipped += size
                return None
            return outcome(REJECTED, f"WDG Wars answered but took none of the {size} nodes")
        for name, count in counts.items():
            self.counts[name] += count
        reasons = answer.get("meshcore_reject_reasons")
        for reason, count in (reasons.items() if isinstance(reasons, dict) else ()):
            if isinstance(count, int) and not isinstance(count, bool) and count > 0:
                word = re.sub(r"[^a-z0-9_]", "", str(reason).lower())[:24] or "other"
                self.reasons[word] = self.reasons.get(word, 0) + count
        return None

    def result(self, sent: int, left_out: int) -> Dict[str, str]:
        taken = self.counts["imported"] + self.counts["merged"]
        seen, refused = self.counts["already_seen"], self.counts["rejected"]
        main = sorted(self.reasons.items(), key=lambda item: -item[1])[:3]
        why = " (" + ", ".join(f"{word} {count}" for word, count in main) + ")" if main else ""
        if taken == 0 and refused and not seen and not self.skipped:
            return outcome(REJECTED, f"WDG Wars refused all {refused} nodes{why}")
        if taken + refused == 0:
            return outcome(DUPLICATE, f"WDG Wars already had the {sent} nodes")
        parts = [f"{taken} new"]
        if seen:
            parts.append(f"{seen} already seen")
        if refused:
            parts.append(f"{refused} refused{why}")
        detail = "WDG Wars took " + ", ".join(parts)
        return outcome(DONE, detail + (f". {left_out} gave no position" if left_out else ""))


def _attachment_name(name: str) -> str:
    kept = "".join(c if " " <= c <= "~" and c not in '"\\' else "_" for c in name).strip()
    return kept or "upload"


def _send_wdgwars_file(name: str, data: bytes, auth: "Tuple[str, str]", file_type: str, transport) -> Dict[str, str]:
    content_type, body = build_multipart(name, data, file_type=file_type)
    headers = _headers(auth, content_type)
    for path in _WDGWARS_FILE_PATHS:
        status, text = _call(transport, "POST", _WDGWARS + path, headers, body, SEND_TIMEOUT)
        if status not in (404, 405):
            break
    return wdgwars_outcome(status, text)


def _send_wdgwars_mesh(data: bytes, key: str, auth: "Tuple[str, str]", transport, progress,
                       sent: int) -> Dict[str, str]:
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as archive:
            plain = archive.read(MESH_FILE_LIMIT + 1)
        document = json.loads(plain.decode("utf-8")) if len(plain) <= MESH_FILE_LIMIT else None
    except (OSError, EOFError, ValueError, zlib.error):
        document = None
    if not isinstance(document, dict) or not isinstance(document.get("nodes"), list):
        return outcome(REJECTED, "The mesh file cannot be read")
    records = wdgwars_mesh_records(document)
    if not records:
        return outcome(NOTHING, "Nothing to send. No node gave its own position")
    headers = _headers(auth, "application/json")
    tally = MeshTally()
    sent = min(max(sent, 0), len(records))
    for start in range(sent, len(records), MESH_BATCH):
        batch = records[start:start + MESH_BATCH]
        status, text = _call(transport, "POST", _WDGWARS + "/api/upload", headers,
                             wdgwars_mesh_body(batch, key), SEND_TIMEOUT)
        ended = tally.add(status, text, len(batch))
        if ended is not None:
            return ended
        if progress is not None:
            progress(start + len(batch), len(records))
    return tally.result(len(records) - sent, len(document["nodes"]) - len(records))


def send_file(service: str, path: "str | os.PathLike[str]", token: str, *, kind: str, name: str = "",
              transport=https_request, progress: "Callable[[int, int], None] | None" = None,
              sent: int = 0) -> Dict[str, str]:
    """Send one finished file to ``service`` and say how it went, as ``{"state", "detail", "ref"}``.

    ``kind`` is the file's kind as the field records name it (``wigle``, ``aircraft_gz``,
    ``mesh_gz``). A WiGLE CSV larger than :data:`MAX_UPLOAD_BYTES` is not sent. The key never
    appears in the answer. For mesh files, ``sent`` counts eligible nodes already processed.
    A missing file raises ``FileNotFoundError``. A canceled request raises ``UploadStopped``."""
    provider = PROVIDERS.get(service)
    if provider is None or service not in ACCEPTS:
        return outcome(REJECTED, "Unknown upload service")
    if kind not in ACCEPTS[service]:
        return outcome(NOTHING, f"{provider.label} does not take this kind of file")
    problem = _key_problem(provider.label, token)
    if problem:
        return outcome(AUTH, problem)
    key = token.strip()
    try:
        with open(path, "rb") as file:
            data = file.read(MAX_UPLOAD_BYTES + 1 if kind == "wigle" else -1)
    except FileNotFoundError:
        raise
    except OSError:
        return outcome(RETRY, "The file could not be read")
    if kind == "wigle":
        if len(data) > MAX_UPLOAD_BYTES:
            limit = MAX_UPLOAD_BYTES // (1024 * 1024)
            return outcome(REJECTED, f"The file is larger than {limit} MB, more than one upload sends")
        if not has_data_row(data[:CSV_HEAD]):
            return outcome(NOTHING, "Nothing to send. The file has no rows")
    try:
        return _deliver(provider, kind, _attachment_name(name or Path(path).name), data, key,
                        _keeping_back(transport, key), progress, sent)
    except _Unreachable:
        return outcome(RETRY, f"{provider.label} could not be reached. Try again when online")


def _deliver(provider: Provider, kind: str, name: str, data: bytes, key: str, transport, progress,
             sent: int) -> Dict[str, str]:
    auth = provider.auth_header(key)
    if kind == "mesh_gz":
        return _send_wdgwars_mesh(data, key, auth, transport, progress, sent)
    if provider.key == "wigle":
        content_type, body = build_multipart(name, data)
        status, text = _call(transport, "POST", provider.url, _headers(auth, content_type), body, SEND_TIMEOUT)
        return wigle_outcome(status, text)
    file_type = "application/gzip" if kind == "aircraft_gz" else "text/csv"
    return _send_wdgwars_file(name, data, auth, file_type, transport)


def test_key(provider: str, token: str, *, transport=https_request) -> Dict[str, Any]:
    """Ask a service whether it accepts a key, sending no survey data.

    Answers ``{"ok", "state", "detail"}``; the key is never part of the answer."""
    known = PROVIDERS.get((provider or "").strip().lower())
    url = _KEY_CHECKS.get(known.key) if known is not None else None
    if known is None or url is None:
        return {"ok": False, "state": REJECTED, "detail": "Unknown upload service"}
    problem = _key_problem(known.label, token)
    if problem:
        return {"ok": False, "state": AUTH, "detail": problem}
    key = token.strip()
    try:
        status, text = _call(_keeping_back(transport, key), "GET", url, _headers(known.auth_header(key)), None,
                             TEST_TIMEOUT)
    except _Unreachable:
        return {"ok": False, "state": RETRY, "detail": f"{known.label} could not be reached. Try again when online"}
    if status == 200:
        if known.key == "wigle" and _json(text).get("success") is False:
            return {"ok": False, "state": AUTH, "detail": "WiGLE did not accept the key"}
        return {"ok": True, "state": "ok", "detail": f"{known.label} accepted the key"}
    refused = _refusal(known.label, status, what="the key check")
    return {"ok": False, "state": refused["state"], "detail": refused["detail"]}
