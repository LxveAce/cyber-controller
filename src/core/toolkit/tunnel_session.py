"""Offline evidence from one native Tunnel session, without retaining messages."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import json
import math
import re
from typing import NamedTuple


MAX_SESSION_BYTES = 16 * 1024 * 1024
MAX_LINE_BYTES = 8192  # The recorder reserves the last byte for LF.
_SCHEMA = 1
_FIRMWARE = "0.6.1"
_OBSERVATIONS = ("wifi", "ble", "lora")
_BOARDS = {
    "Seeed Studio Wio Tracker L2 Pro": "Wio Tracker L2 Pro",
    "Heltec V4-R8 Expansion V2": "Heltec V4-R8",
    "Cardputer ADV + LoRa-1262 U214": "Cardputer ADV",
}
_COVERAGE = (
    "meshtastic_listen_ms", "meshcore_listen_ms", "meshtastic_received",
    "meshcore_received", "switches", "hop_deferrals", "hop_timeouts", "hop_interruptions",
)


class SessionCounts(NamedTuple):
    ingress_drops: int
    log_drops: int
    storage_errors: int
    radio_errors: int
    ui_skips: int
    flush_max_ms: int


@dataclass(frozen=True)
class TunnelSessionReview:
    """Only the validated prefix contributes to the totals. Record numbers start at one.

    Quiet means no observations were logged in this mode. The recorder writes
    the end marker before its last flush and close, so a file cannot prove
    either operation succeeded or that the surroundings were silent.
    """

    recorded_board: str | None = None
    label_matches: bool | None = None
    schema: int | None = None
    firmware: str | None = None
    capture_mode: str | None = None
    start_counts: SessionCounts | None = None
    end_counts: SessionCounts | None = None
    wifi: int = 0
    ble: int = 0
    lora: int = 0
    lora_received: int | None = None
    first_damaged_record: int | None = None
    reasons: tuple[str, ...] = ()

    @property
    def variant(self) -> str | None:
        return _BOARDS[self.recorded_board] if self.recorded_board else None

    @property
    def status(self) -> str:
        if self.start_counts is None:
            return "refused"
        if self.reasons or self.end_counts is None:
            return "uncertain"
        return "observations" if self.wifi + self.ble + self.lora else "quiet"


class _Damage(Exception):
    pass


def _unique_object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise _Damage("Duplicate JSON field.")
        result[key] = value
    return result


def _finite(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise _Damage("Invalid JSON number.")
    return number


def _uint(value: object, maximum: int = 0xFFFFFFFF) -> bool:
    return type(value) is int and 0 <= value <= maximum


def _record(line: bytes, number: int) -> dict:
    if len(line) > MAX_LINE_BYTES:
        raise _Damage("Record exceeds the writer's line limit.")
    if not line.endswith(b"\n"):
        raise _Damage("Torn tail. The last record has no line ending.")
    try:
        row = json.loads(
            line.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_constant=_finite, parse_float=_finite,
        )
    except (ValueError, RecursionError):
        raise _Damage("Invalid UTF-8 or JSON record.") from None
    if not isinstance(row, dict):
        raise _Damage("Expected a JSON object.")
    if type(row.get("schema")) is not int or row["schema"] != _SCHEMA:
        raise _Damage("Missing or unsupported session schema.")
    if not _uint(row.get("seq")) or row["seq"] != number:
        raise _Damage("Missing or out-of-order sequence number.")
    session = row.get("session")
    if not isinstance(session, str) or not re.fullmatch("[0-9a-f]{8}", session) or session == "00000000":
        raise _Damage("Invalid session identifier.")
    if row.get("capture_mode") not in ("wardriver", "recon"):
        raise _Damage("Missing or unsupported capture mode.")
    if not _uint(row.get("monotonic_ms"), 2**64 - 1):
        raise _Damage("Invalid recorder time.")
    if "utc" not in row or (row["utc"] is not None and not isinstance(row["utc"], str)):
        raise _Damage("Invalid UTC field.")
    if row.get("timestamp_basis") != "gnss_latest_sentence" or "utc_age_ms" not in row:
        raise _Damage("Missing or unsupported time reference.")
    if row["utc_age_ms"] is not None and not _uint(row["utc_age_ms"], 0xFFFFFFFE):
        raise _Damage("Invalid UTC age.")
    gps = row.get("gps")
    if not isinstance(gps, dict) or not isinstance(gps.get("valid"), bool) or not (
        {"age_ms", "lat", "lon", "alt_m", "hdop", "sats"} <= gps.keys()
    ):
        raise _Damage("Missing or invalid GPS fields.")
    if not _uint(gps["sats"], 65535) or (gps["age_ms"] is not None and not _uint(gps["age_ms"], 0xFFFFFFFE)):
        raise _Damage("Invalid GPS counters.")
    if gps["valid"]:
        if not (type(gps["lat"]) in (int, float) and -90 <= gps["lat"] <= 90
                and type(gps["lon"]) in (int, float) and -180 <= gps["lon"] <= 180):
            raise _Damage("Invalid GPS coordinates.")
    elif any(gps[key] is not None for key in ("lat", "lon", "alt_m")):
        raise _Damage("GPS fields disagree with the fix status.")
    if any(key in row and key != row.get("type") for key in _OBSERVATIONS):
        raise _Damage("Observation fields disagree with the record type.")
    return row


def _marker_counts(row: dict) -> SessionCounts:
    board = row.get("board")
    if not isinstance(board, str) or board not in _BOARDS:
        raise _Damage("Missing or unsupported recorded board.")
    if row.get("firmware") != _FIRMWARE:
        raise _Damage("Missing or unsupported firmware version.")
    counts = row.get("counts")
    if not isinstance(counts, dict) or not all(_uint(counts.get(k)) for k in SessionCounts._fields):
        raise _Damage("Missing or invalid recorder counters.")
    return SessionCounts(*(counts[k] for k in SessionCounts._fields))


def _received(row: dict) -> int:
    coverage = row.get("lora_coverage")
    if not isinstance(coverage, dict) or not all(_uint(coverage.get(k)) for k in _COVERAGE):
        raise _Damage("Missing or invalid LoRa coverage counters.")
    return coverage["meshtastic_received"] + coverage["meshcore_received"]


def _counter_warnings(start: SessionCounts, end: SessionCounts) -> list[str]:
    warnings = []
    if any(after < before for before, after in zip(start, end)):
        warnings.append("Recorder counters went backwards.")
    if end.ingress_drops > start.ingress_drops:
        warnings.append("The recorder dropped incoming observations.")
    if end.log_drops > start.log_drops:
        warnings.append("The recorder dropped log records.")
    if end.storage_errors > start.storage_errors:
        warnings.append("Storage errors increased during recording.")
    if end.radio_errors > start.radio_errors:
        warnings.append("Radio errors increased during recording.")
    return warnings


def _check_observation(row: dict) -> None:
    kind = row["type"]
    data = row.get(kind)
    if any(key in row for key in ("board", "counts", "firmware", "lora_coverage")):
        raise _Damage("Unexpected session marker fields on an observation.")
    if not isinstance(data, dict) or type(data.get("rssi")) is not int:
        raise _Damage("Missing or invalid observation fields.")
    if kind == "wifi":
        frame = data.get("wifi_frame")
        if type(frame) is not bool or not isinstance(data.get("tx_address" if frame else "bssid"), str):
            raise _Damage("Invalid Wi-Fi observation.")
        if not frame:
            return
        raw, size, limit = data.get("raw_frame_hex"), data.get("captured_len"), 1024
    elif kind == "ble":
        raw, size, limit = data.get("payload_hex"), data.get("captured_len"), 512
    else:
        if row["capture_mode"] == "recon":
            raise _Damage("Unexpected LoRa record in recon mode.")
        if type(data.get("decoder_version")) is not int or data["decoder_version"] != 2:
            raise _Damage("Missing or unsupported LoRa decoder version.")
        raw, size, limit = data.get("raw_hex"), data.get("length"), 255
        if size == 0:
            raise _Damage("Empty LoRa observation.")
    if not (_uint(size, limit) and isinstance(raw, str) and len(raw) == size * 2
            and re.fullmatch("[0-9a-f]*", raw) and _uint(data.get("original_len"), 65535)
            and data["original_len"] >= size):
        raise _Damage("Invalid observation length or encoding.")


def review_tunnel_session(
    data: bytes, *, board_label: str | None = None, write_failure_reported: bool = False
) -> TunnelSessionReview:
    """Review one saved JSONL byte string. Compare a label without returning it.

    Only recorder fields identify the variant. Labels may use the full board
    name or its short variant. A mismatch does not change the recorded evidence.
    Set write_failure_reported only for a separate recorder failure report
    for this session, including a failed flush or close after the end marker.
    """
    if not isinstance(data, bytes) or len(data) > MAX_SESSION_BYTES:
        return TunnelSessionReview(reasons=("Expected up to 16 MiB of session bytes.",))

    stream = BytesIO(data)
    start = end = received = damaged = None
    board = mode = session = None
    totals = dict.fromkeys(_OBSERVATIONS, 0)
    reasons = []
    number = 0
    while line := stream.readline(MAX_LINE_BYTES + 1):
        number += 1
        try:
            if end is not None:
                raise _Damage("Unexpected data after the session end.")
            row = _record(line, number)
            kind = row.get("type")
            if start is None:
                if kind != "session_start":
                    raise _Damage("Expected a session start record.")
                start = _marker_counts(row)
                board, mode, session = row["board"], row["capture_mode"], row["session"]
                continue
            if row["session"] != session or row["capture_mode"] != mode:
                raise _Damage("Session identifier or capture mode changed.")
            if kind == "session_end":
                if row.get("board") != board:
                    raise _Damage("Session markers disagree on the recorded board.")
                counts = _marker_counts(row)
                received = _received(row)
                end = counts
                reasons.extend(_counter_warnings(start, end))
                if received != totals["lora"]:
                    reasons.append("LoRa receive total disagrees with the saved records.")
            elif isinstance(kind, str) and kind in totals:
                _check_observation(row)
                totals[kind] += 1
            else:
                raise _Damage("Unexpected record type within the session.")
        except _Damage as error:
            damaged = number
            reasons.append(str(error))
            break

    if number == 0:
        reasons.append("Empty session.")
    elif end is None and damaged is None:
        reasons.append("Missing session end record.")
    if write_failure_reported:
        reasons.append("A separate recorder report indicates a write failure.")
    if start is None:
        return TunnelSessionReview(first_damaged_record=damaged, reasons=tuple(reasons))
    return TunnelSessionReview(
        recorded_board=board,
        label_matches=None if board_label is None else board_label in (board, _BOARDS[board]),
        schema=_SCHEMA, firmware=_FIRMWARE, capture_mode=mode,
        start_counts=start, end_counts=end, lora_received=received,
        first_damaged_record=damaged, reasons=tuple(reasons), **totals,
    )
