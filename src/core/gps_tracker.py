"""Track the latest valid NMEA fix and monotonic receipt time per serial port for the web UI.
The map can check the source, confidence and age without reading serial.

A board that prints the names of what it hears can be made to print a GPS sentence by a
network's name. So each fix is kept with what the air rule said of its port when the fix was
taken, and only a port that is known to run nothing that prints what other devices send gives
a sure fix.

Reader threads call update() for each line via a callback installed at connect time. Flask
request threads call snapshot(). Both are thread-safe. Most lines are not NMEA, so update()
rejects them before parsing.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import reduce
from operator import xor
from typing import Callable, Optional

from src.core.field.geo import Fix, read_clocks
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


@dataclass(frozen=True)
class _Sentence:
    kind: str
    at: float
    received: float
    second: int
    utc: float | None
    fix: Fix | None
    air: AirNames = None

    def paired(self, other: _Sentence | None) -> _Sentence:
        if (not other or self.kind == other.kind or self.at - other.at > 1.5
                or not self.fix or not other.fix or self.air != other.air):
            return self
        delta = (self.second - other.second + 43200) % 86400 - 43200
        if abs(delta) > 1:
            return self
        gga, rmc = (self, other) if self.kind == "GGA" else (other, self)
        utc = self.utc
        if self.kind == "GGA" and rmc.utc is not None:
            utc = rmc.utc + delta
        return replace(self, utc=utc, fix=replace(
            self.fix, alt_m=gga.fix.alt_m, satellites=gga.fix.satellites,
            hdop=gga.fix.hdop, quality=gga.fix.quality,
            speed_mps=rmc.fix.speed_mps, track_deg=rmc.fix.track_deg))


def _decimal(text: str) -> float | None:
    if not text:
        return None
    if not re.fullmatch(r"-?\d+(?:\.\d*)?", text):
        raise ValueError("invalid NMEA number")
    return float(text)


def _checked_sentence(line: str, port: str, parsed: GpsFix, at: float, received: float,
                      sure: bool) -> _Sentence | None:
    line = line.rstrip("\r\n")
    body, _, checksum = line.partition("*")
    if (len(line) > 128 or not line.isascii() or len(checksum) != 2
            or not re.match(r"^\$(?:G[A-Z]|BD)(?:GGA|RMC),", line)):
        return None
    parts = body.split(",")
    kind = parts[0][3:]
    gga = kind == "GGA"
    if len(parts) < 10:
        return None
    if (gga and parts[6] not in ("1", "2", "3", "4", "5")) or (not gga and parts[2] != "A"):
        return _Sentence(kind, at, received, 0, None, None)
    i = 2 if gga else 3
    if (not re.fullmatch(r"(?:[01]\d|2[0-3])[0-5]\d[0-5]\d(?:\.\d+)?", parts[1])
            or not re.fullmatch(r"\d{2}[0-5]\d(?:\.\d+)?", parts[i])
            or not re.fullmatch(r"\d{3}[0-5]\d(?:\.\d+)?", parts[i + 2])
            or parts[i + 1] not in ("N", "S") or parts[i + 3] not in ("E", "W")):
        return None
    if not parsed.has_fix:
        return _Sentence(kind, at, received, 0, None, None)
    clock = parts[1]
    second = int(clock[:2]) * 3600 + int(clock[2:4]) * 60 + int(clock[4:6])
    utc = None
    fields = dict(time_utc=received, lat=parsed.lat, lon=parsed.lon,
                  source=f"nmea:{port}", sure=sure)
    if gga:
        if parts[7] and not parts[7].isdigit():
            return None
        fields.update(quality="dgps" if parts[6] in ("2", "4", "5") else "3d",
                      satellites=int(parts[7]) if parts[7] else None,
                      hdop=_decimal(parts[8]), alt_m=_decimal(parts[9]))
    else:
        if parts[9]:
            if not re.fullmatch(r"\d{6}", parts[9]):
                return None
            day = datetime.strptime(parts[9], "%d%m%y").replace(tzinfo=timezone.utc)
            utc = day.timestamp() + second
        knots = _decimal(parts[7])
        fields.update(quality="2d", speed_mps=knots * 0.514444 if knots is not None else None,
                      track_deg=_decimal(parts[8]))
    return _Sentence(kind, at, received, second, utc, Fix.from_json(fields))


class GpsTracker:
    """Holds the latest GPS fix seen on each connected device's serial stream."""

    def __init__(self, prints_from_air: Callable[[str], AirNames],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._prints_from_air = prints_from_air
        self._clock = clock
        self._lock = threading.Lock()
        # Oldest first: a port that gives a fix moves to the end, so the last entry is the newest.
        self._fixes: dict[str, PortFix] = {}
        self._sentences: dict[str, _Sentence] = {}
        self._listeners: set[Callable[[], None]] = set()

        self._links: dict[str, int] = {}
        self._next_link = 0

    def begin_link(self, port: str) -> int:
        with self._lock:
            self._next_link += 1
            token = self._next_link
            self._links[port] = token
            listeners = self._drop(port)
        for listener in listeners:
            listener()
        return token

    def _drop(self, port):
        self._fixes.pop(port, None)
        self._sentences.pop(port, None)
        return tuple(self._listeners)

    def forget(self, port: str, *, token=None) -> None:
        with self._lock:
            if token is not None and self._links.get(port) != token:
                return
            self._links.pop(port, None)
            listeners = self._drop(port)
        for listener in listeners:
            listener()

    def links(self):
        with self._lock:
            return self._links.copy()

    def update(self, line: str, port: str, *, token=None) -> None:
        """Feed one serial line of *port*. Keep receiver health separate from map fixes.

        Fast-rejects anything that isn't a GGA/RMC sentence before the parser runs, so this stays
        cheap on a firmware pumping scan/attack chatter that has nothing to do with GPS.
        """
        # Receiver time is paired with these stamps, so no check or wait may delay them.
        at, received = self._clock(), time.time()
        if not line or ("GGA" not in line and "RMC" not in line) or not sum_is_right(line):
            return
        try:
            fix = parse_nmea(line)
        except Exception:
            return
        if fix is None:
            return
        air = self._prints_from_air(port)
        with self._lock:
            if token is not None and self._links.get(port) != token:
                return
            if fix.has_fix:
                self._fixes.pop(port, None)
                self._fixes[port] = PortFix(fix, at, air)
            try:
                sentence = _checked_sentence(line, port, fix, at, received, air == ())
            except (ValueError, OverflowError, OSError):
                return
            if sentence is None:
                return
            self._sentences[port] = replace(sentence, air=air).paired(self._sentences.get(port))
            listeners = tuple(self._listeners)
        for listener in listeners:
            listener()

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        with self._lock:
            self._listeners.add(listener)

        def unsubscribe():
            with self._lock:
                self._listeners.discard(listener)

        return unsubscribe

    def readings(self) -> dict[str, tuple[Fix | None, dict]]:
        """Keep the receipt stamp stable even as the wall clock offset changes."""
        with self._lock:
            pair = read_clocks(time.time, self._clock)
            clock = pair[1] if pair else self._clock()
            readings = {}
            for port, s in self._sentences.items():
                age = clock - s.at
                received = pair[0] - age if pair else s.received
                fix = replace(s.fix, time_utc=received) if s.fix else None
                readings[port] = fix, {"at": s.at, "age": age, "utc": s.utc, "air": s.air,
                                       "link": self._links.get(port), "received": received,
                                       "steady": pair is not None}
            return readings

    def fix_of(self, port: str) -> Fix | None:
        reading = self.readings().get(port)
        return reading[0] if reading else None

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
            self._sentences.clear()
