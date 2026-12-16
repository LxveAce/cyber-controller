"""Review recorded XIAO replies from experimental firmware 0.6.0 (MIT).

These are unverified component reports. Optical indications can have unrelated
causes and cannot identify a device or establish that a camera is present.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

MAX_RECORD_BYTES = 32 * 1024
_VERSION = "0.6.0"

_HEALTH = {
    "camera": ("cameraReady", "cameraDecodeErrors", "cameraFrames", "analysisFrames"),
    "storage": ("sd", "sdFree", "sdTotal", "logErrors"),
    "gps": ("fix", "sats", "gpsChars", "gpsGood", "gpsFail"),
    "audio": ("buzzer", "muted"),
    "infrared": ("irEn", "irPaused", "irClipped", "irGaps", "irDroppedEvents"),
    "recorder": ("rec", "recAudio", "recFrames", "recSecs"),
}
_STATUS = {
    "wifi": ("wifiReady", "wifiScanning"),
    "ble": ("bleReady", "bleScanning", "ble"),
    "capture": ("capture", "captureFull", "dropped", "logErrors"),
    "memory": ("freeHeap", "minFreeHeap"),
}
_FLAGS = frozenset((
    "cameraReady sd fix buzzer muted irEn irPaused irClipped rec recAudio "
    "wifiReady wifiScanning bleReady bleScanning ble capture captureFull"
).split())
_COMMON = {"exclusiveModes", "opticalActive", "profile", "logErrors"}
_HEALTH_KEYS = _COMMON.union(*_HEALTH.values(), (
    "version time uptime lat lon hdop detected freq duty confidence fps captureFps "
    "cameraWidth cameraHeight cameraAnalysisMs cameraAliased amp wave logged "
    "wd wdScan wdWifiLogged wdBleLogged wdErrors wdNoFix wdLogged wdTotal wdNew "
    "irProfile irDet irPresent irFreq irDuty irAmp irWave irRaw irBaseline irPulseMs "
    "irSampleHz irNoise radioNearby radioAlert alprAlert fusion radioEvents recent"
).split())
_STATUS_KEYS = _COMMON.union(*_STATUS.values(), (
    "supported mode wifiFramesSeen bleAdvertisementsSeen bleIntervalMs bleWindowMs "
    "axonReminderSeconds hop channel packets events audibleAlerts alertRequests watch target"
).split())


@dataclass(frozen=True)
class ComponentReading:
    category: str
    field: str
    value: bool | int | None


@dataclass(frozen=True)
class NoirHealth:
    reply: Literal["health", "status"]
    age_ms: int | None
    freshness: Literal["fresh", "stale", "unknown"]
    reported: tuple[ComponentReading, ...]
    unknown_fields: tuple[tuple[str, int], ...]

    @property
    def current(self) -> tuple[ComponentReading, ...]:
        if self.freshness != "fresh":
            return ()
        return tuple(item for item in self.reported if item.value is not None)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Repeated field.")
    return fields


def _finite(number: str) -> float:
    value = float(number)
    if not math.isfinite(value):
        raise ValueError("Invalid number.")
    return value


def _check_depth(text: str) -> None:
    depth = 0
    quoted = escaped = False
    for char in text:
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char in "[{":
            depth += 1
            if depth > 8:
                raise ValueError("Reply exceeds eight levels of JSON nesting.")
        elif not quoted and char in "]}":
            depth -= 1


def _reply(data: str | bytes | Sequence[bytes]) -> dict[str, object]:
    if isinstance(data, str):
        if len(data) > MAX_RECORD_BYTES:
            raise ValueError("Reply is too large.")
        try:
            data = data.encode()
        except UnicodeError:
            raise ValueError("Reply must be UTF-8.") from None
    chunks = (data,) if isinstance(data, bytes) else data
    if not isinstance(chunks, Sequence) or len(chunks) > MAX_RECORD_BYTES:
        raise ValueError("Expected a bounded sequence of reply bytes.")
    raw = bytearray()
    for chunk in chunks:
        if not isinstance(chunk, bytes):
            raise ValueError("Expected reply bytes.")
        if len(raw) + len(chunk) > MAX_RECORD_BYTES:
            raise ValueError("Reply is too large.")
        raw.extend(chunk)
    if not raw.endswith(b"\n") or raw.count(b"\n") != 1 or b"\r" in raw[:-2]:
        raise ValueError("Expected one complete newline-terminated reply.")
    try:
        text = raw.decode()
    except UnicodeError:
        raise ValueError("Reply must be UTF-8.") from None
    _check_depth(text)
    try:
        fields = json.loads(
            text, object_pairs_hook=_unique_fields, parse_float=_finite, parse_constant=_finite
        )
    except (ValueError, RecursionError):
        raise ValueError("Invalid JSON reply. Use unique fields and finite numbers.") from None
    if not isinstance(fields, dict):
        raise ValueError("Expected a JSON object.")
    return fields


def _reading(fields: dict[str, object], category: str, key: str) -> ComponentReading:
    if key not in fields:
        return ComponentReading(category, key, None)
    value = fields[key]
    if key in _FLAGS:
        if type(value) is not bool:
            raise ValueError(f"Expected a boolean for {key}.")
    elif type(value) is not int or not 0 <= value < 2**32:
        raise ValueError(f"Expected an unsigned 32-bit count for {key}.")
    return ComponentReading(category, key, value)


def _category(key: str) -> str:
    for prefix, category in (
        ("camera", "camera"), ("sd", "storage"), ("gps", "gps"), ("ir", "infrared"),
        ("rec", "recorder"), ("wifi", "wifi"), ("ble", "ble"), ("capture", "capture"),
    ):
        if key.startswith(prefix):
            return category
    return "other"


def review_noir_health(
    data: str | bytes | Sequence[bytes],
    *,
    recorded_at_ms: int | None,
    now_ms: int,
    max_age_ms: int,
    firmware_version: str | None = None,
) -> NoirHealth:
    """Read one recorded reply, optionally split across byte chunks.

    Use capture and review times on the same clock. Neither GPS time nor
    uptime dates the recording. Status needs the build from the same capture
    because only health carries its version. Unknown counts cover top-level
    fields only. Missing readings have value None.
    """
    times = (now_ms, max_age_ms) if recorded_at_ms is None else (now_ms, max_age_ms, recorded_at_ms)
    if any(type(number) is not int or number < 0 for number in times):
        raise ValueError("Use nonnegative integer milliseconds.")
    age = None if recorded_at_ms is None else now_ms - recorded_at_ms
    if age is not None and age < 0:
        raise ValueError("Recording time is in the future.")

    fields = _reply(data)
    if firmware_version not in (None, _VERSION) or fields.get("version", _VERSION) != _VERSION:
        raise ValueError("Unsupported firmware version.")
    if fields.get("exclusiveModes") is not True:
        raise ValueError("Unrecognized health or status format.")
    health_keys = fields.keys() & (_HEALTH_KEYS - _COMMON)
    status_keys = fields.keys() & (_STATUS_KEYS - _COMMON)
    if health_keys and status_keys:
        raise ValueError("Mixed health and status fields.")
    kind: Literal["health", "status"]
    if fields.get("version") == _VERSION and health_keys - {"version"}:
        kind, groups, known = "health", _HEALTH, _HEALTH_KEYS
    elif fields.get("supported") is True and fields.get("mode") in ("dashboard", "field"):
        if firmware_version is None:
            raise ValueError("Status requires the recorded firmware version.")
        kind, groups, known = "status", _STATUS, _STATUS_KEYS
    else:
        raise ValueError("Expected versioned health or supported radio status.")

    readings = tuple(_reading(fields, group, key) for group, keys in groups.items() for key in keys)
    unknown = Counter(_category(key) for key in fields.keys() - known)
    freshness: Literal["unknown", "stale", "fresh"] = "unknown"
    if age is not None:
        freshness = "stale" if age > max_age_ms else "fresh"
    return NoirHealth(kind, age, freshness, readings, tuple(sorted(unknown.items())))
