"""Read Wi-Fi sensing data and control recording on a RuView server the user runs
locally or on their network. Only this module talks to RuView.

Keep only fields the app uses, as plain values. Return None for missing or mistyped
fields and integers a browser cannot represent exactly, to avoid reporting a wrong
value. Reply formats follow ruvnet/RuView at ce8d296 (crate 0.3.5).
"""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import re
import secrets
import socket
from dataclasses import dataclass
from typing import Any, NamedTuple
from urllib.parse import urlsplit

TIMEOUT_SECONDS = 2.0
MAX_REPLY_BYTES = 1024 * 1024
MAX_SAFE_INTEGER = 2 ** 53 - 1          # the largest whole number a browser holds exactly
NEVER_SEEN_MS = 999_999                 # what /api/v1/nodes reports for a node with no frame
RECORDING_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
#: Names the server's own routes use. A recording with one of them could not be addressed.
RESERVED_RECORDING_IDS = frozenset({"list", "start", "stop"})
#: Statuses the server's framework answers before a route's handler runs: a body that is not
#: JSON or not of the JSON type, a path it does not know, a method the path does not take.
REFUSED_BEFORE_HANDLER = frozenset({400, 404, 405, 415, 422})

_NOT_LOCAL = "RuView servers are expected on this computer or your local network."


class RuViewError(Exception):
    """A user-facing error of kind unreachable, timeout, no_answer, unauthorized,
    host_refused or bad_reply. no_answer means an established connection broke.
    maybe_done means the request reached the server and no reply ruled out completion.
    """

    def __init__(self, kind: str, message: str, maybe_done: bool = False) -> None:
        super().__init__(message)
        self.kind = kind
        self.maybe_done = maybe_done


@dataclass(frozen=True)
class Server:
    """Where a RuView server answers, and the token it wants if it wants one."""

    url: str
    token: str = ""


def _local(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    mapped = getattr(ip, "ipv4_mapped", None)
    ip = mapped or ip
    return ip.is_loopback or ip.is_private or ip.is_link_local


def _resolves_locally(host: str) -> bool:
    """True when *host* is, or names only, addresses on this computer or a private network."""
    try:
        return _local(host)
    except ValueError:
        pass
    try:
        found = {str(info[4][0])
                 for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except OSError:
        return False
    return bool(found) and all(_local(address) for address in found)


def check_url(raw: str) -> str:
    """The normalised base address of a RuView server, or ``ValueError`` with a sentence the
    user can read.

    Only this computer and private networks are accepted. A signed-in page must not be able to
    point the app at any host on the internet."""
    text = str(raw or "").strip()
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise ValueError("That is not an address. Use the form http://127.0.0.1:8080.") from None
    if parts.scheme not in ("http", "https"):
        raise ValueError("The address has to start with http:// or https://.")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Leave the user name and password out of the address. "
                         "A token goes in the token field.")
    host = parts.hostname
    if not host:
        raise ValueError("The address needs a host, as in http://127.0.0.1:8080.")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("Give only the server's address, with nothing after the port.")
    if not _resolves_locally(host):
        raise ValueError(_NOT_LOCAL)
    shown = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{shown}" + (f":{port}" if port is not None else "")


def _request(server: Server, method: str, path: str, body: dict | None = None) -> Any:
    """One request, and its JSON. The address is checked again each time: a name can come to
    point somewhere else after it was saved."""
    try:
        parts = urlsplit(check_url(server.url))
    except ValueError as refused:
        raise RuViewError("unreachable", str(refused)) from None
    connection_type = (http.client.HTTPSConnection if parts.scheme == "https"
                       else http.client.HTTPConnection)
    conn = connection_type(parts.hostname or "", parts.port, timeout=TIMEOUT_SECONDS)
    headers = {"Accept": "application/json"}
    if server.token:
        headers["Authorization"] = f"Bearer {server.token}"
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        try:
            conn.connect()
        except OSError:
            # Refused, no route, or no answer to the connection at all: nothing is there.
            raise RuViewError(
                "unreachable", "No RuView server answers at that address. Check that it is "
                "running and that the address and port are right.") from None
        try:
            conn.request(method, path, body=payload, headers=headers)
            reply = conn.getresponse()
            status = reply.status
            data = reply.read(MAX_REPLY_BYTES + 1)
        except (socket.timeout, TimeoutError):
            raise RuViewError("timeout", "The RuView server took the connection and did not "
                              "answer in time.", maybe_done=True) from None
        except (OSError, http.client.HTTPException):
            raise RuViewError("no_answer", "The connection to the RuView server broke before "
                              "it answered.", maybe_done=True) from None
    finally:
        conn.close()
    # The token and the Host checks run before every route.
    if status == 401:
        raise RuViewError("unauthorized", "The RuView server refused the token. Enter the token "
                          "it was started with (RUVIEW_API_TOKEN).")
    if status == 421:
        raise RuViewError(
            "host_refused", "The RuView server only answers requests addressed to localhost. "
            "Start it with --allowed-host and the name or address used here, or set "
            "SENSING_ALLOWED_HOSTS.")
    if status != 200:
        raise RuViewError("bad_reply", f"The server answered with HTTP {status}, which a RuView "
                          "server does not do for this request.",
                          maybe_done=status not in REFUSED_BEFORE_HANDLER)
    if len(data) > MAX_REPLY_BYTES:
        raise RuViewError("bad_reply", "The server's reply was larger than a RuView reply is.",
                          maybe_done=True)
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise RuViewError("bad_reply", "The server's reply was not what a RuView server "
                          "sends.", maybe_done=True) from None


def _object(server: Server, method: str, path: str, body: dict | None = None) -> dict:
    reply = _request(server, method, path, body)
    if not isinstance(reply, dict):
        raise RuViewError("bad_reply", "The server's reply was not what a RuView server sends.",
                          maybe_done=True)
    return reply


def _text(value: Any, limit: int = 200) -> str | None:
    return value[:limit] if isinstance(value, str) else None


def _flag(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _whole(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= MAX_SAFE_INTEGER else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None


def _part(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


READ_OPERATIONS = (
    ("Sensing", "/api/v1/sensing/latest"),
    ("Nodes", "/api/v1/nodes"),
    ("Vital signs", "/api/v1/vital-signs"),
    ("Models", "/api/v1/models"),
    ("LoRA profiles", "/api/v1/models/lora/profiles"),
    ("Pose", "/api/v1/pose/current"),
    ("Calibration status", "/api/v1/calibration/status"),
    ("Adaptive status", "/api/v1/adaptive/status"),
    ("Recordings", "/api/v1/recording/list"),
)

COMMAND_OPERATIONS = (
    ("Load model", "POST", "/api/v1/models/load"),
    ("Unload model", "POST", "/api/v1/models/unload"),
    ("Activate LoRA", "POST", "/api/v1/models/lora/activate"),
    ("Activate Sona", "POST", "/api/v1/model/sona/activate"),
    ("Delete model", "DELETE", "/api/v1/models/capability-check"),
    ("Start recording", "POST", "/api/v1/recording/start"),
    ("Stop recording", "POST", "/api/v1/recording/stop"),
    ("Delete recording", "DELETE", "/api/v1/recording/capability-check"),
    ("Start calibration", "POST", "/api/v1/calibration/start"),
    ("Stop calibration", "POST", "/api/v1/calibration/stop"),
    ("Cancel calibration", "POST", "/api/v1/calibration/cancel"),
    ("Reset calibration", "POST", "/api/v1/calibration/reset"),
    ("Calibrate pose", "POST", "/api/v1/pose/calibrate"),
    ("Train adaptive model", "POST", "/api/v1/adaptive/train"),
    ("Unload adaptive model", "POST", "/api/v1/adaptive/unload"),
)


def _command_availability(server: Server, method: str, path: str) -> str:
    try:
        parts = urlsplit(check_url(server.url))
    except ValueError:
        return "unknown"
    connection_type = (http.client.HTTPSConnection if parts.scheme == "https"
                       else http.client.HTTPConnection)
    conn = connection_type(parts.hostname or "", parts.port, timeout=TIMEOUT_SECONDS)
    headers = {"Authorization": f"Bearer {server.token}"} if server.token else {}
    try:
        conn.request("OPTIONS", path, headers=headers)
        reply = conn.getresponse()
        allowed = {word.strip().upper() for word in reply.getheader("Allow", "").split(",")}
        if method in allowed:
            return "available"
        if reply.status == 404:
            return "unavailable"
        return "unknown"
    except (OSError, http.client.HTTPException):
        return "unknown"
    finally:
        conn.close()


def read_capabilities(server: Server) -> list[dict[str, str]]:
    """Check safe read paths. Command support cannot be inferred from a version string."""
    operations = []
    for name, path in READ_OPERATIONS:
        try:
            _request(server, "GET", path)
            status = "available"
        except RuViewError as error:
            status = "unavailable" if error.kind == "bad_reply" and "HTTP 404" in str(error) else "unknown"
        operations.append({"name": name, "kind": "read", "status": status})
    operations.extend({"name": name, "kind": "command",
                       "status": _command_availability(server, method, path)}
                      for name, method, path in COMMAND_OPERATIONS)
    return operations


def read_status(server: Server) -> dict:
    """``/health/ready``: what the server is reading and whether frames arrive. It answers
    without a token even when the server wants one."""
    reply = _object(server, "GET", "/health/ready")
    return {
        "source": _text(reply.get("source")),
        "source_state": _text(reply.get("source_state")),
        "waiting_for_frames": _flag(reply.get("waiting_for_frames")),
        "last_frame_age_ms": _whole(reply.get("last_frame_age_ms")),
    }


def read_info(server: Server) -> dict:
    """``/api/v1/info``: the server's version. The version is the crate's, not a release tag."""
    reply = _object(server, "GET", "/api/v1/info")
    return {"version": _text(reply.get("version"), 40), "source": _text(reply.get("source"))}


def read_latest(server: Server) -> dict:
    """``/api/v1/sensing/latest``. ``state`` is ``no_data`` before the first update, ``stale``
    when the newest is older than ten seconds, else ``fresh`` with the reading."""
    reply = _object(server, "GET", "/api/v1/sensing/latest")
    status = reply.get("status")
    if status == "no data yet":
        return {"state": "no_data"}
    if status == "stale":
        return {"state": "stale", "age_ms": _number(reply.get("age_ms")),
                "source": _text(reply.get("source"))}
    features, classification = _part(reply.get("features")), _part(reply.get("classification"))
    nodes = reply.get("nodes")
    return {
        "state": "fresh",
        "source": _text(reply.get("source")),
        "tick": _whole(reply.get("tick")),
        "timestamp": _number(reply.get("timestamp")),
        "age_ms": _number(reply.get("age_ms")),
        "node_count": len(nodes) if isinstance(nodes, list) else None,
        "motion_level": _text(classification.get("motion_level")),
        "presence": _flag(classification.get("presence")),
        "confidence": _number(classification.get("confidence")),
        "mean_rssi": _number(features.get("mean_rssi")),
        "variance": _number(features.get("variance")),
        "motion_band_power": _number(features.get("motion_band_power")),
        "breathing_band_power": _number(features.get("breathing_band_power")),
        "dominant_freq_hz": _number(features.get("dominant_freq_hz")),
        "posture": _text(reply.get("posture")),
        "signal_quality_score": _number(reply.get("signal_quality_score")),
        "quality_verdict": _text(reply.get("quality_verdict")),
    }


def read_nodes(server: Server) -> list[dict]:
    """``/api/v1/nodes``, sorted by node id. The server's order is that of a hash map."""
    reply = _object(server, "GET", "/api/v1/nodes")
    rows = []
    for node in _rows(reply.get("nodes")):
        last_seen = _whole(node.get("last_seen_ms"))
        seen = last_seen is not None and last_seen < NEVER_SEEN_MS
        rows.append({
            "node_id": _whole(node.get("node_id")),
            "status": _text(node.get("status")),
            "last_seen_ms": last_seen if seen else None,
            "csi_status": _text(node.get("csi_status")),
            "csi_last_seen_ms": _whole(node.get("csi_last_seen_ms")),
            # The server reports -90 for a node it has no signal reading for.
            "rssi_dbm": _number(node.get("rssi_dbm")) if seen else None,
            "motion_level": _text(node.get("motion_level")),
            "person_count": _whole(node.get("person_count")),
            "person_count_valid": _flag(node.get("person_count_valid")),
            "position_configured": _flag(node.get("position_configured")),
        })
    return sorted(rows, key=lambda row: (row["node_id"] is None, row["node_id"] or 0))


def read_vitals(server: Server) -> dict:
    """``/api/v1/vital-signs``. The values are ``None`` unless the server publishes them, which
    needs a fresh calibration and one occupant. ``withheld`` is true when the server left the
    whole block out, as it does in its privacy mode."""
    reply = _object(server, "GET", "/api/v1/vital-signs")
    block = reply.get("vital_signs")
    vitals = _part(block)
    return {
        "withheld": not isinstance(block, dict),
        "breathing_rate_bpm": _number(vitals.get("breathing_rate_bpm")),
        "heart_rate_bpm": _number(vitals.get("heart_rate_bpm")),
        "breathing_confidence": _number(vitals.get("breathing_confidence")),
        "heartbeat_confidence": _number(vitals.get("heartbeat_confidence")),
        "signal_quality": _number(vitals.get("signal_quality")),
        "authority": _text(reply.get("authority")),
        "abstention_reason": _text(reply.get("abstention_reason"), 400),
        "source": _text(reply.get("source")),
    }


def _calibration_status(server: Server) -> tuple[dict, dict | None]:
    reply = _object(server, "GET", "/api/v1/calibration/status")
    status = reply.get("status")
    if status not in ("none", "uncalibrated", "collecting", "fresh", "stale", "expired"):
        raise RuViewError("bad_reply", "RuView did not report a known calibration state.")
    nodes = reply.get("source_node_ids")
    if not (isinstance(nodes, list) and len(nodes) <= 16
            and all(type(node) is int and 0 <= node <= 255 for node in nodes)
            and nodes == sorted(set(nodes))):
        nodes = None
    measured = {"status": status, "frame_count": _whole(reply.get("frame_count")),
                "min_frames": _whole(reply.get("min_frames")), "source_node_ids": nodes,
                "capture": None}
    for field in ("elapsed_s", "min_duration_s"):
        value = reply.get(field)
        measured[field] = value if type(value) in (int, float) and 0 <= value <= MAX_SAFE_INTEGER else None

    identity = None
    if (status in ("collecting", "uncalibrated") and reply.get("binding_mode") == "bound"
            and nodes and all(isinstance(reply.get(key), str) and 0 < len(reply[key]) <= 256
                              for key in ("boot_epoch", "session_id", "binding_digest"))
            and re.fullmatch("[0-9a-f]{64}", reply["binding_digest"])):
        identity = {key: reply[key] for key in ("boot_epoch", "session_id", "binding_digest", "source_node_ids")}
        measured["capture"] = hashlib.sha256(json.dumps([server.url, identity]).encode()).hexdigest()
    return measured, identity


def read_calibration(server: Server) -> dict:
    measured, _ = _calibration_status(server)
    return measured


def start_calibration(server: Server, node_id: int) -> bool | None:
    if type(node_id) is not int or not 0 <= node_id <= 255:
        raise ValueError("Choose a calibration node from the server's list.")
    reply = _object(server, "POST", f"/api/v1/calibration/start?source_node_id={node_id}",
                    {"binding_digest": secrets.token_hex(32), "source_node_ids": [node_id]})
    return _flag(reply.get("success"))


def stop_calibration(server: Server, capture: str) -> bool | None:
    if not isinstance(capture, str) or not re.fullmatch("[0-9a-f]{64}", capture):
        raise ValueError("Check calibration before finishing a capture.")
    try:
        measured, identity = _calibration_status(server)
    except RuViewError as error:
        raise RuViewError(error.kind, "The capture could not be checked. No finish request was sent.") from None
    if identity is None or capture != measured["capture"]:
        raise ValueError("The capture changed. Check calibration again before finishing.")
    reply = _object(server, "POST", "/api/v1/calibration/stop", identity)
    return _flag(reply.get("success"))


class Listing(NamedTuple):
    """The server's list of recordings as this app keeps it. ``left_out`` counts the rows the
    server listed that the app could not read: a recording among them is not in ``rows``."""

    rows: list[dict]
    left_out: int


def list_recordings(server: Server) -> Listing:
    """``/api/v1/recording/list``, newest first. The server counts frames by reading every
    file, so this is not for polling. Its ``path`` and ``status`` are left out: the path is the
    server's own business, and the status says "completed" for a file still being written."""
    reply = _object(server, "GET", "/api/v1/recording/list")
    listed = reply.get("recordings")
    if not isinstance(listed, list):
        raise RuViewError("bad_reply", "RuView did not return a list of recordings.")
    rows = [{
        "id": item["id"][:200],
        "size_bytes": _whole(item.get("size_bytes")),
        "frames": _whole(item.get("frames")),
        "modified_epoch": _whole(item.get("modified_epoch")),
    } for item in listed if isinstance(item, dict) and isinstance(item.get("id"), str)]
    return Listing(sorted(rows, key=lambda row: (-(row["modified_epoch"] or 0), row["id"])),
                   len(listed) - len(rows))


def check_recording_id(raw: str) -> str:
    """A recording id the app will send, or ``ValueError`` with a sentence for the user. The
    server takes any text and makes a file name of it."""
    text = raw.strip() if isinstance(raw, str) else ""
    if not RECORDING_ID.fullmatch(text):
        raise ValueError("A recording name starts with a letter or a digit and has up to 64 "
                         "letters, digits, dots, underscores or hyphens.")
    if text.lower() in RESERVED_RECORDING_IDS:
        raise ValueError(f"The server uses \"{text}\" itself. Choose another name.")
    return text


def _command(reply: dict) -> dict:
    """A recorder reply. The server reports a failure as an ordinary reply with ``success``
    false and a text, and that failure can carry the id of a recording someone else started.
    A reply without ``success`` true or false does not say whether the server did it."""
    if not isinstance(reply.get("success"), bool):
        raise RuViewError("bad_reply", "The server's reply did not say whether it did it.",
                          maybe_done=True)
    return {
        "success": reply["success"],
        "recording_id": _text(reply.get("recording_id")),
        "error": _text(reply.get("error"), 400),
        "watermark": _text(reply.get("watermark"), 40),
        "duration_secs": _whole(reply.get("duration_secs")),
    }


def start_recording(server: Server, recording_id: str) -> dict:
    """Ask the server to record under *recording_id*. The reply is returned as it is, a
    failure included. The server writes over a recording of the same name without a word and
    still answers success. It has no start that refuses a name it has, and a look at
    :func:`list_recordings` first cannot see a recording made between the two requests."""
    return _command(_object(server, "POST", "/api/v1/recording/start",
                            {"id": check_recording_id(recording_id)}))


def stop_recording(server: Server) -> dict:
    """Stop whichever recording is active on the server. It cannot be told which one."""
    return _command(_object(server, "POST", "/api/v1/recording/stop", {}))
