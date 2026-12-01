"""Live GPS position tracker for the web UI.

Fed one raw serial line at a time from every connected device, with the port it came from (attached
as a line callback at connect time). It keeps the most recent valid NMEA fix of each port plus a
monotonic timestamp, so a reader like the Flock GPS-follow map can ask "where am I now, which board
said so, whether the app can be sure of it, and how stale is that?" without touching serial.

A board that prints the names of what it hears can be made to print a GPS sentence by a network's
name. So each fix is kept with what the air rule said of its port when the fix was taken, and only
a port that is known to run nothing that prints what other devices send gives a sure fix.

Thread-safe: the update() calls run on device reader threads; snapshot() runs on Flask request threads.
Cheap by design — non-NMEA lines (the vast majority of a firmware's chatter) are rejected before any
parse, so attaching this to a busy serial stream costs almost nothing.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from functools import reduce
from operator import xor
from typing import Callable, Optional

from src.core.wardrive import GpsFix, parse_nmea

_SUM = re.compile(r"[0-9A-Fa-f]{2}")


def sum_is_right(line: str) -> bool:
    """False when the sentence carries a checksum and it is not the XOR of the characters between
    ``$`` and the first ``*``, written as two hex digits. A sentence with no ``*`` has none to fail.

    A device can compute the sum, so a right one says nothing of who sent the line: it drops a line
    the reader cut or mixed.
    """
    body, star, written = line.strip()[1:].partition("*")
    if not star:
        return True
    if _SUM.fullmatch(written) is None:
        return False
    return int(written, 16) == reduce(xor, map(ord, body), 0)


# What the air rule knows of a port: the names of what its board showed running that prints what
# other devices send; an empty tuple when it is known that nothing such runs; None when not known.
AirNames = Optional[tuple[str, ...]]


@dataclass(frozen=True)
class PortFix:
    fix: GpsFix
    at: float  # the tracker's clock when the fix was taken
    air: AirNames  # the air rule's answer for the port at that moment

    @property
    def sure(self) -> bool:
        return self.air == ()

    def why(self, port: str) -> str:
        if self.air is None:
            return (f"The position came from {port}. The app does not know what {port} is running. "
                    "If it prints what other devices send, a device nearby could have sent this "
                    "position as a name.")
        names = ", ".join(self.air)
        return (f"The position came from {port}, which is running {names} and prints what other "
                "devices send. A device nearby could have sent it as a name.")


class GpsTracker:
    """Holds the latest GPS fix seen on each connected device's serial stream."""

    def __init__(self, prints_from_air: Callable[[str], AirNames],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._prints_from_air = prints_from_air
        self._clock = clock
        self._lock = threading.Lock()
        # Oldest first: a port that gives a fix moves to the end, so the last entry is the newest.
        self._fixes: dict[str, PortFix] = {}

    def update(self, line: str, port: str) -> None:
        """Feed one serial line of *port*. Stores it only if it parses to a valid GPS fix.

        Fast-rejects anything that isn't a GGA/RMC sentence before the parser runs, so this stays
        cheap on a firmware pumping scan/attack chatter that has nothing to do with GPS.
        """
        if not line or ("GGA" not in line and "RMC" not in line) or not sum_is_right(line):
            return
        try:
            fix = parse_nmea(line)
        except Exception:
            return
        if fix is not None and fix.has_fix:
            air = self._prints_from_air(port)
            with self._lock:
                self._fixes.pop(port, None)
                self._fixes[port] = PortFix(fix, self._clock(), air)

    def snapshot(self, max_age_s: float = 30.0) -> dict:
        """The fix to follow as a plain dict for JSON, with the port it came from and whether the
        app can be sure of it, or an honest no-fix when there is none or the newest is stale.

        The fix is the newest sure one within *max_age_s*, else the newest one, marked not sure
        with ``why``. A fix older than *max_age_s* is reported as no-fix (with ``stale``/``age_s``)
        so the map stops following a position the device is no longer confirming.
        """
        with self._lock:
            held = list(self._fixes.items())
        if not held:
            return {"has_fix": False}
        now = self._clock()
        age = now - held[-1][1].at
        if age > max_age_s:
            return {"has_fix": False, "stale": True, "age_s": round(age, 1)}
        fresh = [(port, held_fix) for port, held_fix in held if now - held_fix.at <= max_age_s]
        port, chosen = next(
            ((port, held_fix) for port, held_fix in reversed(fresh) if held_fix.sure), fresh[-1])
        fix = chosen.fix
        answer = {
            "has_fix": True,
            "port": port,
            "sure": chosen.sure,
            "lat": round(fix.lat, 6),
            "lon": round(fix.lon, 6),
            "utc": fix.utc,
            "sats": fix.sats,
            "age_s": round(now - chosen.at, 1),
        }
        if not chosen.sure:
            answer["why"] = chosen.why(port)
        return answer

    def reset(self) -> None:
        """Drop the held fixes (used by tests)."""
        with self._lock:
            self._fixes.clear()
