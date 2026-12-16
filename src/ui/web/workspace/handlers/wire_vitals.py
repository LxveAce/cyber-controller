"""Review saved device reports at the time of the system health snapshot."""

from dataclasses import asdict
from datetime import datetime

from src.core.health_monitor import AccessoryHealth
from src.core.toolkit.dragon_clock import SavedDragonReply, review_dragon_clock
from src.core.toolkit.noir_health import review_noir_health

from .wire_reports import _report

_MAX_AGE_MS = AccessoryHealth.expires_s * 1000


def _capture(value, now_ms):
    if not value:
        return None, None
    try:
        captured = datetime.fromisoformat(value)
        if captured.utcoffset() is None:
            raise ValueError
        stamp = int(captured.timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        raise ValueError("Use a capture time with a UTC offset.") from None
    if not 0 <= stamp <= now_ms:
        raise ValueError("Capture time must fall between the Unix epoch and this review.")
    return captured, stamp


def _clock(data, now_ms):
    if not data["clock"]:
        if data["clockTime"] or data["connection"]:
            raise ValueError("Add a saved clock reply or clear its details.")
        return None
    captured, stamp = _capture(data["clockTime"], now_ms)
    reply = SavedDragonReply(data["connection"], data["clock"], captured)
    review = review_dragon_clock([reply])
    if not review.readings:
        raise ValueError("Use a clock status or hardware reply.")
    reading, = review.readings
    age = None if stamp is None else now_ms - stamp
    freshness = "unknown" if age is None else "stale" if age > _MAX_AGE_MS else "fresh"
    return {
        **asdict(review), "age_ms": age, "freshness": freshness,
        "readings": [{
            **asdict(reading), "host_time": captured.isoformat() if captured else None,
            "valid": reading.valid, "drift_seconds": reading.drift_seconds,
            "matches_host": reading.matches_host,
            "device_time": reading.device_time.isoformat() if reading.device_time else None,
        }],
    }


def _peripheral(data, now_ms):
    if not data["peripheral"]:
        if data["peripheralTime"] or data["firmware"]:
            raise ValueError("Add a saved peripheral reply or clear its details.")
        return None
    _, stamp = _capture(data["peripheralTime"], now_ms)
    return asdict(review_noir_health(
        data["peripheral"], recorded_at_ms=stamp, now_ms=now_ms, max_age_ms=_MAX_AGE_MS,
        firmware_version=data["firmware"] or None,
    ))


def bind(services):
    health = _report("api_system_health", "/api/system-health")

    def vitals(call):
        system = health(call)
        now_ms = int(datetime.fromisoformat(system["timestamp"]).timestamp() * 1000)
        result = {"system": system, "max_age_ms": _MAX_AGE_MS}
        errors = []
        for name, check in (("clock", _clock), ("peripheral", _peripheral)):
            try:
                result[name] = check(call.request, now_ms)
            except ValueError as error:
                result[name] = None
                errors.append(f"{name.capitalize()} reply. {error}")
        if errors:
            result["error"] = " ".join(errors)
        return result

    # The route is fixed. All six fields are data for offline parsers only.
    vitals.classify = lambda call: ({"READ"}, set())
    return {"inventory.vitals": vitals}
