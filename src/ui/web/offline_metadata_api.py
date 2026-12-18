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
from io import BytesIO
from typing import Any, Callable, Dict, Optional, Tuple

# The descriptor limit already matches the app's MAX_CONTENT_LENGTH.
MAX_DESCRIPTOR_BYTES = 262144
# Leave space for base64 and the workspace command envelope within 64 KiB.
MAX_INSPECTION_BYTES = 45 * 1024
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


def _packet_counts(records) -> dict:
    count = captured = shortened = 0
    for record in records:
        size = len(record.data)
        count += 1
        captured += size
        shortened += size < record.original_length
    return {"Packets": count, "Captured bytes": captured, "Shortened packets": shortened}


def inspect_capture(data: bytes) -> dict:
    """Check framing or core descriptors. Only aggregate fields reach the shared reply."""
    from src.core.sigmf_metadata import summarize_sigmf_metadata
    from src.core.toolkit.block_file import BlockFile, BlockFileError, UnknownBlock
    from src.core.toolkit.classic_file import ClassicFile, ClassicFileError

    if not data or len(data) > MAX_INSPECTION_BYTES:
        return dict(status="invalid", message="Choose a nonempty file up to 45 KiB.")

    if data.lstrip().startswith(b"{"):
        result = summarize_sigmf_metadata(data)
        if result["status"] != "summarized":
            reason = {
                "json_parse": "Invalid or truncated JSON. Choose a complete SigMF descriptor.",
                "unsupported_version": "Choose SigMF version 1.2.6.",
                "unsupported_required_extension": "This SigMF file requires an unsupported extension.",
                "invalid_utf8": "Choose a UTF-8 SigMF descriptor.",
            }.get(result["diagnostics"][0]["code"], "Check the SigMF core fields and sample order.")
            return dict(status=result["status"], message=reason)
        meta = result["summary"]
        fields = {"Format": "SigMF 1.2.6", "Data type": meta["datatype"]["raw"],
                  "Channels": meta["num_channels"],
                  "Sample rate (Hz)": meta["recognized_global"].get("core:sample_rate"),
                  "Captures": meta["captures"]["count"], "Annotations": meta["annotations"]["count"]}
    elif data.startswith(b"\x0a\x0d\x0d\x0a"):
        try:
            sections = BlockFile.from_bytes(data, max_block_size=MAX_INSPECTION_BYTES).sections
        except BlockFileError:
            return dict(status="invalid", message="Invalid or truncated PCAPNG block. Check the source file.")
        if any((section.major, section.minor) != (1, 0) for section in sections):
            return dict(status="unsupported", message="Choose PCAPNG version 1.0.")
        skipped = [block for section in sections for block in section.blocks
                   if isinstance(block, UnknownBlock)]
        if any(block.block_type == 2 for block in skipped):
            return dict(status="unsupported", message="Use simple or enhanced PCAPNG packet blocks.")
        records = [record for section in sections for record in section.packets]
        for record in records:
            limit = record.interface.snap_length or record.original_length
            if len(record.data) > limit or (record.simple and len(record.data) != min(
                    limit, record.original_length)):
                return dict(status="invalid", message="Packet length disagrees with the interface limit.")
        fields = {"Format": "PCAPNG 1.0", "Sections": len(sections),
                  "Interfaces": sum(len(s.interfaces) for s in sections),
                  "Uninterpreted blocks": len(skipped), **_packet_counts(records)}
    else:
        try:
            capture = ClassicFile(BytesIO(data))
            header = capture.header
            fields = {"Format": "PCAP 2.4", "Link type": header.link_type & 0xffff,
                      "Snapshot length (bytes)": header.snaplen, "Byte order": header.byte_order,
                      "Timestamp precision": header.precision, **_packet_counts(capture)}
        except ClassicFileError as error:
            if str(error).startswith(("unknown", "unsupported")):
                return dict(status="unsupported", message="Choose PCAP 2.4, PCAPNG 1.0 or SigMF 1.2.6.")
            return dict(status="invalid", message="Invalid or truncated PCAP. Check lengths and timestamps.")
    return dict(status="summarized", size=len(data), summary=_display_safe(fields))


def _reported_fields(text: str) -> dict | None:
    from src.core.remote_id import detection_from_fields, parse_mesh_line

    if text.startswith("{"):
        report = json.loads(text)
        detection = detection_from_fields(report)
        if not detection:
            return None
        event = asdict(detection)
        for key in ("mac", "basic_id", "operator_id"):
            if not isinstance(report.get(key, ""), str):
                raise ValueError
        for key in ("drone_lat", "drone_long", "pilot_lat", "pilot_long", "speed_mps",
                    "drone_altitude", "rssi"):
            if key in report and type(report[key]) not in (float, int):
                raise ValueError
        event["operator_id"] = report.get("operator_id")
        event["speed_mps"] = report.get("speed_mps")
        message = "Detector JSON"
    else:
        event = parse_mesh_line(text)
        if not event:
            return None
        message = "Mesh " + event["kind"] + " report"
    fields = {"Source": "Reported by sensor", "Message type": message}
    if "mac" in event:
        if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", event["mac"]):
            raise ValueError
        fields["MAC"] = event["mac"]
        fields["RSSI (dBm)"] = event["rssi"] or None
    if "drone_altitude" in event:
        fields["Altitude (m)"] = event["drone_altitude"] or None
    for key, label in (("basic_id", "Basic ID"), ("operator_id", "Operator ID")):
        value = event.get(key) or ""
        if value and not re.fullmatch(r"[A-Za-z0-9 ._-]{1,32}", value):
            raise ValueError
        fields[label] = value.strip() or None
    speed = event.get("speed_mps")
    if speed is not None and not 0 <= speed < 255:
        raise ValueError
    fields["Horizontal speed (m/s)"] = speed
    for subject, label in (("drone", "Drone position"), ("pilot", "Operator position")):
        lat = event.get(subject + "_lat", 0)
        lon = event.get(subject + "_long", 0)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError
        fields[label] = (lat, lon) if lat and lon else None
    return fields


def _remote_id(text: str, *, shared: bool = True) -> dict | None:
    from src.core.remote_id import decode_remote_id

    if text.startswith(("{", "Drone:", "Pilot:")):
        fields = _reported_fields(text)
        if not fields:
            return None
    else:
        sample = decode_remote_id(bytes.fromhex(text))
        if not sample:
            return None
        fields = {
            "Source": "Decoded from raw bytes",
            "Message type": ", ".join(sample.messages),
            "Basic ID": sample.basic_id,
            "Drone position": sample.position,
            "Horizontal speed (m/s)": sample.speed_mps,
            "Operator ID": sample.operator_id,
            "Operator position": sample.operator_position,
        }
    fields["Aircraft information"] = "Self-reported and unverified"
    visible = {"Source", "Message type", "Horizontal speed (m/s)", "Aircraft information"}
    for name, value in fields.items():
        if value is None:
            fields[name] = "Unknown"
        elif shared and name not in visible:
            fields[name] = "Masked"
        elif isinstance(value, tuple):
            fields[name] = f"{value[0]}, {value[1]}"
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


def _signal_summary(name: str, decode: Callable[[str], dict | None], data: bytes) -> dict:
    try:
        fields = decode(data.decode("utf-8-sig").strip())
    except (ValueError, OverflowError, RecursionError):
        return {"status": "invalid", "decoder": name, "message": "Check the sample format and UTF-8 encoding."}
    if not fields:
        return {"status": "unsupported", "decoder": name, "message": "No matching frame or event found."}
    return {"status": "summarized", "decoder": name, "summary": fields}


def remote_id_summary(sample: str, *, shared: bool) -> dict:
    name, decode = _DECODERS["application/vnd.cc.remote-id"]
    return _signal_summary(name, lambda text: decode(text, shared=shared), sample.encode("utf-8"))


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
        result = _signal_summary(*_DECODERS[media], data)
    return 200, json.dumps(_display_safe(result)).encode("utf-8"), dict(_JSON_NO_STORE)
