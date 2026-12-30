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
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlsplit

_BOUNDARY = "----CyberControllerWardriveBoundary7MA4YWxkTrZu0gW"
_USER_AGENT = "CyberController-Wardrive/1.0"
#: The largest file one upload sends. WiGLE states no limit of its own on its public pages.
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
#: What the first line of a WiGLE CSV starts with.
_WIGLE_FIRST_LINE = b"WigleWifi-"


class UploadStopped(Exception):
    """The next request was stopped before it left this computer."""


class AnswerLost(OSError):
    """The request went out but its answer could not be read."""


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


class Provider:
    """A fixed HTTPS endpoint and the credential it accepts."""

    def __init__(self, key: str, label: str, url: str,
                 auth: Callable[[str], Tuple[str, str]]) -> None:
        self.key = key
        self.label = label
        self.url = url
        self._auth = auth

    def auth_header(self, token: str) -> "Tuple[str, str]":
        return self._auth(token)


PROVIDERS: "Dict[str, Provider]" = {
    "wigle": Provider(
        "wigle", "WiGLE", "https://api.wigle.net/api/v2/file/upload",
        auth=lambda t: ("Authorization", f"Basic {t}")),
    "wdgwars": Provider(
        "wdgwars", "WDG Wars", "https://wdgwars.pl/api/upload-csv",
        auth=lambda t: ("X-API-Key", t)),
}


def _is_wigle_csv(data: bytes) -> bool:
    """Whether *data* is a WiGLE CSV: its first line that is not blank, with a UTF-8 byte order
    mark taken off, starts with ``WigleWifi-``."""
    return data.removeprefix(codecs.BOM_UTF8).lstrip().startswith(_WIGLE_FIRST_LINE)


DONE, DUPLICATE, REJECTED, NOTHING, AUTH, RETRY = "done", "duplicate", "rejected", "nothing", "auth", "retry"

UNCONFIRMED = "unconfirmed"
UNSURE = "{label} answered without confirming. Check your uploads there before sending again."
LOST = ("{label} gave no answer after the whole file went out. "
        "Check your uploads there before sending again.")
JOB = ("WDG Wars queued the file as job {job} and had not finished when the app last asked. "
       "Check your uploads there before sending again.")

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
_JOB_WAITS = (2.0, 3.0, 3.0, 3.0, 3.0, 3.0, 3.0)
_pause = time.sleep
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


def outcome(state: str, detail: str, ref: str = "") -> dict[str, str]:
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
        try:
            reply = connection.getresponse()
            return reply.status, reply.read(REPLY_LIMIT).decode("utf-8", "replace")
        except (OSError, http.client.HTTPException):
            raise AnswerLost() from None
    finally:
        connection.close()


def _call(transport, method: str, url: str, headers: Dict[str, str], body: "bytes | None",
          timeout: float) -> "Tuple[int, str]":
    try:
        return transport(method, url, headers, body, timeout)
    except AnswerLost:
        raise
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
    except (ValueError, RecursionError):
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


def wigle_outcome(status: int, text: str) -> dict[str, str]:
    """Only a positive receipt or an explicit duplicate establishes delivery."""
    if 300 <= status < 400:
        return outcome(REJECTED, "WiGLE asked for a redirect. The file was not forwarded.")
    answer = _json(text)
    reason = _reason(answer)
    if 200 <= status < 300:
        if answer.get("success") is True:
            return outcome(DONE, "WiGLE took the file", _wigle_ref(answer))
        if answer.get("success") is not False:
            return outcome(UNCONFIRMED, UNSURE.format(label="WiGLE"))
        refused = outcome(REJECTED, f"WiGLE refused the file: {reason or 'no reason given'}")
    else:
        refused = _refusal("WiGLE", status, reason)
    said = reason.lower()
    if refused["state"] == REJECTED and ("already" in said or "duplicate" in said):
        return outcome(DUPLICATE, "WiGLE already had this file")
    return refused


def wdgwars_outcome(status: int, text: str, *,
                    path: str = _WDGWARS_FILE_PATHS[0]) -> dict[str, str]:
    """The older endpoint returns counts. The newer one only creates a job."""
    if 300 <= status < 400:
        return outcome(REJECTED, "WDG Wars asked for a redirect. The file was not forwarded.")
    answer = _json(text)
    if not 200 <= status < 300:
        if status == 409 and "duplicate" in text.lower():
            return outcome(DUPLICATE, "WDG Wars already had this file")
        return _refusal("WDG Wars", status, _reason(answer))

    ok, error = answer.get("ok"), answer.get("error")
    if ok is False or (ok is not True and isinstance(error, str) and error):
        reason = _reason(answer) or "no reason given"
        return outcome(REJECTED, f"WDG Wars refused the file: {reason}")
    if ok is True and path == _WDGWARS_FILE_PATHS[0]:
        job = _count(answer, "job_id")
        if job:
            return outcome(UNCONFIRMED, JOB.format(job=job), str(job))
    if ok is True and path == _WDGWARS_FILE_PATHS[1] and not error:
        for field in ("imported", "captured", "updated", "duplicates"):
            value = answer.get(field)
            if type(value) is int and value >= 0:
                return outcome(DONE, "WDG Wars took the file")
    return outcome(UNCONFIRMED, UNSURE.format(label="WDG Wars"))


def wdgwars_job_outcome(status: int, text: str, job: int) -> dict[str, str] | None:
    """A job read can settle this file only when it identifies the same job."""
    answer = _json(text)
    if status != 200 or answer.get("ok") is not True:
        return None
    if "job_id" in answer and _count(answer, "job_id") != job:
        return None
    if answer.get("status") == "done":
        return outcome(DONE, "WDG Wars took the file", str(job))
    if answer.get("status") == "failed":
        result = answer.get("result")
        reason = _reason(answer) or (_reason(result) if isinstance(result, dict) else "")
        return outcome(REJECTED, f"WDG Wars refused the file: {reason or 'no reason given'}")
    return None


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


def _send_wdgwars_file(name: str, data: bytes, auth: Tuple[str, str], file_type: str,
                       transport, timeout: float, posted) -> dict[str, str]:
    content_type, body = build_multipart(name, data, file_type=file_type)
    headers = _headers(auth, content_type)
    for path in _WDGWARS_FILE_PATHS:
        status, text = _call(transport, "POST", _WDGWARS + path, headers, body, timeout)
        if status not in (404, 405):
            break
    queued = wdgwars_outcome(status, text, path=path)
    if not queued["ref"]:
        return queued
    if posted is not None:
        posted(queued)

    job = int(queued["ref"])
    url = f"{_WDGWARS}/api/v2/upload-job/{job}"
    for delay in _JOB_WAITS:
        _pause(delay)
        try:
            status, text = _call(transport, "GET", url, _headers(auth), None, TEST_TIMEOUT)
        except UploadStopped:
            break
        except (_Unreachable, AnswerLost):
            continue
        result = wdgwars_job_outcome(status, text, job)
        if result is not None:
            return result
    return queued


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
              sent: int = 0, donate: bool = False, any_format: bool = False,
              timeout: float = SEND_TIMEOUT,
              posted: Callable[[dict[str, str]], None] | None = None) -> dict[str, str]:
    """Send one finished file to ``service`` and say how it went, as ``{"state", "detail", "ref"}``.

    ``kind`` is the file's kind as the field records name it (``wigle``, ``aircraft_gz``,
    ``mesh_gz``). A WiGLE CSV larger than :data:`MAX_UPLOAD_BYTES` is not sent. The key never
    appears in the answer. For mesh files, ``sent`` counts eligible nodes already processed.
    With ``any_format`` a nonempty file can go in place of a CSV and the result names its format.
    A missing file raises ``FileNotFoundError``. A stop before sending raises ``UploadStopped``.
    WDG Wars can take the file before it finishes the job. ``posted`` receives that job's
    unconfirmed outcome before the first wait, so an interruption need not lose the number."""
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
        if any_format and not data:
            return outcome(NOTHING, "The file is empty. Nothing was sent.")
        if not any_format and not has_data_row(data[:CSV_HEAD]):
            return outcome(NOTHING, "Nothing to send. The file has no rows")
    try:
        result = _deliver(provider, kind, _attachment_name(Path(name or path).name), data, key,
                          _keeping_back(transport, key), progress, sent, donate, timeout, posted)
    except (AnswerLost, _Unreachable) as exc:
        if isinstance(exc, AnswerLost) and kind != "mesh_gz":
            result = outcome(UNCONFIRMED, LOST.format(label=provider.label))
        else:
            result = outcome(RETRY, f"{provider.label} could not be reached. Try again when online")
    if any_format and kind == "wigle":
        result["format"] = "WiGLE CSV" if _is_wigle_csv(data) else "not a WiGLE CSV, sent as it is"
    return result


def _deliver(provider: Provider, kind: str, name: str, data: bytes, key: str, transport, progress,
             sent: int, donate: bool, timeout: float, posted) -> dict[str, str]:
    auth = provider.auth_header(key)
    if kind == "mesh_gz":
        return _send_wdgwars_mesh(data, key, auth, transport, progress, sent)
    if provider.key == "wigle":
        content_type, body = build_multipart(name, data, {"donate": "on"} if donate else None)
        headers = _headers(auth, content_type)
        status, text = _call(transport, "POST", provider.url, headers, body, timeout)
        return wigle_outcome(status, text)
    file_type = "application/gzip" if kind == "aircraft_gz" else "text/csv"
    return _send_wdgwars_file(name, data, auth, file_type, transport, timeout, posted)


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
    except (_Unreachable, AnswerLost):
        return {"ok": False, "state": RETRY, "detail": f"{known.label} could not be reached. Try again when online"}
    if status == 200:
        if known.key == "wigle" and _json(text).get("success") is False:
            return {"ok": False, "state": AUTH, "detail": "WiGLE did not accept the key"}
        return {"ok": True, "state": "ok", "detail": f"{known.label} accepted the key"}
    refused = _refusal(known.label, status, what="the key check")
    return {"ok": False, "state": refused["state"], "detail": refused["detail"]}
