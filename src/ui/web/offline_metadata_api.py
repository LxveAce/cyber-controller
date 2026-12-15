"""Offline Data summaries for SigMF metadata, saved samples and simulated transcripts.

The Flask route supplies the content type, validated raw CONTENT_LENGTH, bounded WSGI reader and
summarize_sigmf_metadata. Return (status, body_bytes, headers) without Flask globals. Signal
media types select a receive-only decoder after the same checks.

Read only request bytes, never a file or client path. Before reading, reject invalid lengths
with 411 and lengths above the parser's 262144 bytes with 413. This keeps the global 256 KiB
limit. Read exactly the declared length in bounded chunks without probing past it (PEP 3333).
Early EOF gives incomplete-body before parsing. Zero reads nothing and passes empty input.

Errors carry fixed codes without request values. Never log or persist raw bytes, filenames,
paths or free text.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict
from typing import Any, Callable, Dict, Optional, Tuple

# The descriptor limit already matches the app's MAX_CONTENT_LENGTH.
MAX_DESCRIPTOR_BYTES = 262144
_CHUNK_BYTES = 64 * 1024
_ACCEPTED_MEDIA_TYPE = "application/octet-stream"
_REPLAY_MEDIA_TYPE = "application/vnd.cc.replay"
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


def _remote_id(text: str) -> dict | None:
    from src.core.remote_id import parse_detection_json, parse_mesh_line

    detection = parse_detection_json(text)
    event = asdict(detection) if detection else parse_mesh_line(text)
    if not event:
        return None

    fields: dict[str, str | int] = {}
    if "mac" in event:
        if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", event["mac"]):
            raise ValueError
        fields["MAC"] = event["mac"]
        fields["RSSI (dBm)"] = event["rssi"] or "Unavailable"
    if detection:
        if not re.fullmatch(r"[A-Za-z0-9 ._-]{0,32}", detection.basic_id):
            raise ValueError
        fields["Basic ID"] = detection.basic_id or "Not broadcast"
        fields["Altitude (m)"] = detection.drone_altitude or "Zero or unavailable"
    for subject in ("drone", "pilot"):
        if not detection and event["kind"] != subject:
            continue
        lat = event.get(subject + "_lat", 0)
        lon = event.get(subject + "_long", 0)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError
        position = "Unavailable"
        if lat and lon:
            position = f"{lat}, {lon}" if subject == "drone" else "Present"
        fields[subject.title() + " position"] = position
    return fields


def _subghz(text: str) -> dict | None:
    from src.core.subghz_ook import decode_ev1527, signal_from_ev1527

    pulses = json.loads(text)
    if not isinstance(pulses, list) or not pulses or any(
        type(p) not in (int, float) or not math.isfinite(p) or p <= 0 for p in pulses
    ):
        raise ValueError
    signal = signal_from_ev1527(decode_ev1527(pulses))
    if not signal:
        return None
    return {"Protocol": signal.protocol.upper(), "Pulses": len(pulses),
            "Frame bits": signal.bits, "Data nibble": signal.data_hex()}


def _ble(text: str) -> dict | None:
    from src.core.ble_beacon import parse_eddystone, parse_ibeacon

    payload = bytes.fromhex(text)
    if not payload or len(payload) > 255:
        raise ValueError
    beacon = parse_ibeacon(payload)
    if beacon:
        return {"Frame": "iBeacon", "UUID": beacon.uuid, "Major": beacon.major,
                "Minor": beacon.minor, "Measured power at 1 m (dBm)": beacon.tx_power}
    frame = parse_eddystone(payload)
    if not frame:
        return None
    fields: dict[str, str | int | float] = {"Frame": "Eddystone " + frame["frame"].upper()}
    if frame["frame"] == "tlm":
        fields.update({"Version": frame["version"], "Battery (mV)": frame["vbatt_mv"],
                       "Temperature (°C)": frame["temperature_c"], "Advertisements": frame["adv_count"],
                       "Uptime (s)": frame["uptime_s"]})
    else:
        fields["Tx power (dBm)"] = frame["tx_power"]
        if frame["frame"] == "uid":
            fields.update({"Namespace": frame["namespace"], "Instance": frame["instance"]})
        else:
            fields["URL scheme"] = frame["url"].partition(":")[0]
    return fields


_DECODERS = {
    "application/vnd.cc.remote-id": ("Drone Remote ID", _remote_id),
    "application/vnd.cc.subghz": ("Sub-GHz", _subghz),
    "application/vnd.cc.ble": ("BLE advertisement", _ble),
}


def _signal_summary(media: str, data: bytes) -> dict:
    name, decode = _DECODERS[media]
    try:
        fields = decode(data.decode("utf-8-sig").strip())
    except (ValueError, OverflowError, RecursionError):
        return {"status": "invalid", "decoder": name, "message": "Check the sample format and UTF-8 encoding."}
    if not fields:
        return {"status": "unsupported", "decoder": name, "message": "No matching frame or event found."}
    return {"status": "summarized", "decoder": name, "summary": fields}


def _replay_summary(data: bytes) -> dict:
    from src.core.drivers import TextCliDriver
    from src.core.transports import (
        ReplayConnection, ReplayMismatchError, ReplayStateError, TransportTranscript,
    )

    name = "Simulated transcript replay"
    try:
        transcript = TransportTranscript.from_bytes(data)
        replay = ReplayConnection(transcript)
        driver = TextCliDriver()
        for event in transcript.events:
            replay.advance_to(event.at_ms)
            if event.kind == "connect":
                replay.connect()
            elif event.kind == "expect_text_write":
                driver.deliver_text(replay, None, event.text)
    except (ValueError, ReplayMismatchError, ReplayStateError):
        return {"status": "invalid", "decoder": name,
                "message": "Check that the file is a CyberControllerTransportTranscript@1 in UTF-8 without a BOM."}

    evidence = replay.snapshot()
    if not evidence.complete:
        return {"status": "invalid", "decoder": name,
                "message": "The simulation stopped before the transcript finished."}
    labels = {
        "connect": "Connected",
        "tx": "Scripted write",
        "rx": "Received line",
        "disconnect": "Disconnected",
    }
    timeline = []
    for event in evidence.events:
        label = labels[event.direction]
        if event.direction == "disconnect":
            label += " (" + event.outcome.replace("_", " ") + ")"
        timeline.append(f"{event.seq}. {event.at_ms} ms  {label}")
    return {
        "status": "summarized",
        "decoder": name,
        "simulated": evidence.simulated,
        "hardware_evidence": evidence.hardware_evidence,
        "summary": {
            "Evidence": "Parser simulation only. No board was contacted.",
            "Events replayed": f"{evidence.cursor} of {evidence.total_events}",
            "Virtual time (ms)": evidence.virtual_ms,
            "Connections": evidence.incarnation,
            "Received lines": sum(e.direction == "rx" for e in evidence.events),
            "Scripted writes": len(evidence.writes),
            "Simulated timeline": "\n" + "\n".join(timeline),
        },
    }


def summarize_response(*, content_type: Optional[str], content_length: Optional[int],
                       read_body: Callable[[int], bytes],
                       summarize: Callable[[bytes], Dict[str, Any]]) -> Result:
    """read_body(limit) supplies at most limit raw bytes. For SigMF, summarize accepts text or
    bytes. Ordinary input errors do not raise. A processed request returns 200 even if the
    parser reports unsupported or invalid input. Reserve 4xx for transport and framing errors.
    """
    media = (content_type or "").split(";", 1)[0].strip().lower()
    if media not in (_ACCEPTED_MEDIA_TYPE, _REPLAY_MEDIA_TYPE) and media not in _DECODERS:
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

    if media == _ACCEPTED_MEDIA_TYPE:
        result = summarize(data)
    elif media == _REPLAY_MEDIA_TYPE:
        result = _replay_summary(data)
    else:
        result = _signal_summary(media, data)
    return 200, json.dumps(_display_safe(result)).encode("utf-8"), dict(_JSON_NO_STORE)
