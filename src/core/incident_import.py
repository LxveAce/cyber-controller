"""Read a caller-selected AntiHunter SD ``incidents.jsonl`` file from bytes, in memory and
within fixed limits.

Validate each physical line before classifying it. Require exactly one JSON object with
unsigned 32-bit ``ts`` and ``epoch`` (no booleans) and strings ``node``, ``src``, ``type``
and ``raw``. Missing, extra or invalid fields make the line malformed with a fixed reason
containing no input. Never substitute a null clock. Only valid records with unknown types
count as unsupported.

Keep only the fixed CC label, line position and both clocks. No raw text or identifiers may
reach search, errors or the default export.

This is an independent reader written to the observed shape; no upstream code is copied or
translated, and recognizing the shape does not authenticate the producer — an unknown
firmware/variant stays unknown.

Incomplete control-character escaping can split records. Never repair or join lines. Count
blank, malformed, unsupported and admitted lines separately. Partial or empty input cannot
establish an all-clear. Keep uptime, claimed RTC epoch and peer logger receipt separate with
their uncertainties. They share no global timeline.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_LINE_BYTES = 16 * 1024
MAX_LINES = 10_000

# These are display labels only. Count other well-formed types as unsupported.
SUPPORTED_TYPES = frozenset({
    "EVILTWIN", "BEACON_FORGE", "DEAUTH_FORGE", "DEAUTH_FLOOD", "PROBE_FLOOD", "CSA_SPOOF", "SSID_CONFUSION",
})

REQUIRED_FIELDS = frozenset({"ts", "epoch", "node", "src", "type", "raw"})
_TEXT_FIELDS = ("node", "src", "type", "raw")
_CLOCK_FIELDS = ("ts", "epoch")

# The reported clocks cannot establish a global event order.
CLOCK_UNCERTAINTY = {
    "global_chronology": "unsupported",
    "ts": "relative uptime; no boot identifier, cannot order across reboots",
    "epoch": "claimed RTC epoch; presence is not accuracy",
    "peer": "peer rows carry the local logger's receipt time, a separate domain",
}


@dataclass
class IncidentEvent:
    """An admitted observation keeps only its fixed label, position and two validated clocks.
    Never retain raw text, node or source IDs, addresses or coordinates.
    """

    line: int                       # 1-based physical line position = distinct event identity
    category: str                   # a fixed CC label from SUPPORTED_TYPES
    ts: int                         # claimed relative uptime, validated unsigned 32-bit
    epoch: int                      # claimed RTC epoch, validated unsigned 32-bit


@dataclass
class IncidentReport:
    file_sha256: str                # digest of the exact file bytes = report identity
    file_bytes: int
    truncated: bool = False
    truncation_reason: Optional[str] = None
    final_line_without_newline: bool = False
    events: List[IncidentEvent] = field(default_factory=list)
    unsupported: List[Dict[str, Any]] = field(default_factory=list)   # line number and fixed reason
    malformed: List[Dict[str, Any]] = field(default_factory=list)     # line number and fixed reason
    counts: Dict[str, int] = field(default_factory=dict)              # admitted/blank/malformed/unsupported/total
    clock_uncertainty: Dict[str, str] = field(default_factory=lambda: dict(CLOCK_UNCERTAINTY))


def _schema_error(obj: Dict[str, Any]) -> Optional[str]:
    """Return a fixed reason if *obj* is not exactly the accepted six-field record with the right scalar
    domains, else ``None``. The reason names the failing rule only and carries no input value.

    ``type(x) is int`` excludes ``bool`` (``type(True)`` is ``bool``) and every JSON float, so a boolean or a
    fractional/infinite clock is rejected as an invalid clock rather than silently coerced. Because the type
    check is the first operand of the ``or``, an out-of-domain comparison never runs on a non-integer value."""
    if obj.keys() != REQUIRED_FIELDS:
        return "invalid-field-set"
    if any(type(obj[key]) is not str for key in _TEXT_FIELDS):
        return "invalid-string-field"
    if any(type(obj[key]) is not int or not 0 <= obj[key] <= 0xFFFFFFFF for key in _CLOCK_FIELDS):
        return "invalid-clock-field"
    return None


def import_incidents(data: bytes) -> IncidentReport:
    """Parse *data* (the caller-selected file's exact bytes) into a normalized report. Never raises on ordinary
    malformed content; over-limit inputs are recorded, not partially parsed."""
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("import_incidents expects the file bytes")
    data = bytes(data)
    report = IncidentReport(file_sha256=hashlib.sha256(data).hexdigest(), file_bytes=len(data))
    counts = {"total_lines": 0, "admitted": 0, "blank": 0, "malformed": 0, "unsupported": 0}

    if len(data) > MAX_FILE_BYTES:
        report.truncated = True
        report.truncation_reason = "file-exceeds-2MiB; not parsed"
        report.counts = counts
        return report

    raw_lines = data.split(b"\n")
    report.final_line_without_newline = bool(raw_lines) and raw_lines[-1] != b"" and not data.endswith(b"\n")
    if raw_lines and raw_lines[-1] == b"":
        raw_lines = raw_lines[:-1]   # a trailing newline does not create an empty final record

    if len(raw_lines) > MAX_LINES:
        report.truncated = True
        report.truncation_reason = f"file-exceeds-{MAX_LINES}-lines; parsed the first {MAX_LINES}"
        raw_lines = raw_lines[:MAX_LINES]

    for index, raw in enumerate(raw_lines, start=1):
        counts["total_lines"] += 1
        if len(raw) > MAX_LINE_BYTES:
            counts["malformed"] += 1
            report.malformed.append({"line": index, "reason": "line-exceeds-16KiB"})
            continue
        if raw.strip() == b"":
            counts["blank"] += 1
            continue
        try:
            obj = json.loads(raw)          # never repaired; a broken control-char line just fails here
        except (ValueError, UnicodeDecodeError, RecursionError):
            counts["malformed"] += 1
            report.malformed.append({"line": index, "reason": "invalid-json"})
            continue
        if not isinstance(obj, dict):
            counts["malformed"] += 1
            report.malformed.append({"line": index, "reason": "not-an-object"})
            continue

        # Only a well-formed record can be unsupported. Reject bad clocks instead of replacing
        # them with null.
        schema_reason = _schema_error(obj)
        if schema_reason is not None:
            counts["malformed"] += 1
            report.malformed.append({"line": index, "reason": schema_reason})
            continue

        category = obj["type"]
        if category not in SUPPORTED_TYPES:
            counts["unsupported"] += 1             # well-formed record; position + fixed reason, type text dropped
            report.unsupported.append({"line": index, "reason": "unsupported-type"})
            continue

        # Never retain node, src or raw text.
        report.events.append(IncidentEvent(line=index, category=category,
                                           ts=obj["ts"], epoch=obj["epoch"]))
        counts["admitted"] += 1

    report.counts = counts
    return report
