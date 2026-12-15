"""Decode Mode S replies and accumulate confirmed airborne ADS-B reports."""

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from os import read
from threading import Lock
from time import monotonic, sleep, time
from typing import NamedTuple

from ..field.files import BoundedTable, LineBuffer
from ..field.geo import Fix
from . import avr

_MAX_TRACKS = 4000
_CHUNK_SIZE = 65536
_DIRECT = (11, 17, 18)
_Point = tuple[float, float]


class _Cpr(NamedTuple):
    time: float
    odd: int
    lat: float
    lon: float


@dataclass(frozen=True, slots=True)
class ModeSMessage:
    """One observation. Address-parity replies still need a history check."""

    icao: str
    df: int
    time_utc: float
    type_code: int | None = None
    flight: str | None = None
    category: str | None = None
    alt_baro: int | None = None
    alt_geom: int | None = None
    gs: float | None = None
    track: float | None = None
    mag_heading: float | None = None
    ias: int | None = None
    tas: int | None = None
    baro_rate: int | None = None
    geom_rate: int | None = None
    geom_delta: int | None = None
    emergency: int | None = None
    squawk: str | None = None
    cpr: _Cpr | None = None


def _syndrome(frame: bytes) -> int:
    # The parity bytes already occupy the low 24 bits of the dividend.
    bits = int.from_bytes(frame, "big")
    while bits.bit_length() > 24:
        bits ^= 0x1FFF409 << (bits.bit_length() - 25)
    return bits


def _bits(code: int, *positions: int) -> int:
    value = 0
    for pos in positions:
        value = (value << 1) | ((code >> pos) & 1)
    return value


def _squawk(code: int) -> str:
    return f"{_bits(code, 7, 9, 11, 1, 3, 5, 8, 10, 12, 0, 2, 4):04o}"


def _ungray(code: int) -> int:
    value = 0
    while code:
        value ^= code
        code >>= 1
    return value


def _altitude(code: int) -> int | None:
    if not code or code & 0x40:
        return None
    if code & 0x10:
        steps = ((code >> 2) & 0x7E0) | ((code >> 1) & 0x10) | (code & 0xF)
        return steps * 25 - 1000
    coarse = _ungray(_bits(code, 4, 2, 0, 11, 9, 7, 5, 3, 1))
    fine = _ungray(_bits(code, 12, 10, 8))
    if fine in (0, 5, 6):
        return None
    if fine == 7:
        fine = 5
    if coarse % 2:
        fine = 6 - fine
    feet = coarse * 500 + fine * 100 - 1300
    return feet if feet >= -1200 else None


def _callsign(me: int) -> str | None:
    letters = []
    for shift in range(42, -1, -6):
        char = (me >> shift) & 63
        if 1 <= char <= 26:
            letters.append(chr(64 + char))
        elif char == 32 or 48 <= char <= 57:
            letters.append(chr(char))
        else:
            return None
    return "".join(letters).strip() or None


def _velocity(me: int, subtype: int) -> dict:
    values = {}
    scale = 4 if subtype in (2, 4) else 1
    x, y = (me >> 32) & 1023, (me >> 21) & 1023
    if subtype <= 2:
        if x and y:
            east = (x - 1) * scale * (-1 if me & (1 << 42) else 1)
            north = (y - 1) * scale * (-1 if me & (1 << 31) else 1)
            values["gs"] = round(math.hypot(east, north), 1)
            if east or north:
                values["track"] = round(math.degrees(math.atan2(east, north)) % 360, 1)
    else:
        if me & (1 << 42):
            values["mag_heading"] = round(x * 360 / 1024, 1)
        if y:
            values["tas" if me & (1 << 31) else "ias"] = (y - 1) * scale

    rate = (me >> 10) & 511
    if rate:
        key = "baro_rate" if me & (1 << 20) else "geom_rate"
        values[key] = (rate - 1) * (-64 if me & (1 << 19) else 64)
    delta = me & 127
    if delta:
        values["geom_delta"] = (delta - 1) * (-25 if me & 128 else 25)
    return values


def decode(frame_hex: str, now: float) -> ModeSMessage | None:
    if not avr.FRAME_HEX.fullmatch(frame_hex):
        return None
    frame = bytes.fromhex(frame_hex)
    df = frame[0] >> 3
    formats = (4, 5, 11) if len(frame) == 7 else (17, 18, 20, 21)
    if df not in formats:
        return None
    syndrome = _syndrome(frame)
    if df not in _DIRECT:
        code = int.from_bytes(frame[2:4], "big") & 0x1FFF
        address = f"{syndrome:06X}"
        if df in (4, 20):
            return ModeSMessage(address, df, now, alt_baro=_altitude(code))
        return ModeSMessage(address, df, now, squawk=_squawk(code))

    if syndrome or (df == 18 and frame[0] & 7):
        return None
    icao = frame[1:4].hex().upper()
    if df == 11:
        return ModeSMessage(icao, df, now)

    me = int.from_bytes(frame[4:11], "big")
    tc, subtype = me >> 51, (me >> 48) & 7
    if 1 <= tc <= 4:
        category = "DCBA"[tc - 1] + str(subtype)
        return ModeSMessage(icao, df, now, tc, flight=_callsign(me), category=category)
    if 9 <= tc <= 18 or 20 <= tc <= 22:
        ac12 = (me >> 36) & 0xFFF
        feet = _altitude(((ac12 & 0xFC0) << 1) | (ac12 & 63))
        lat, lon = (me >> 17) & 0x1FFFF, me & 0x1FFFF
        cpr = _Cpr(now, (me >> 34) & 1, lat / 131072, lon / 131072) if lat or lon else None
        return ModeSMessage(icao, df, now, tc, cpr=cpr,
                            alt_baro=feet if tc <= 18 else None,
                            alt_geom=feet if tc >= 20 else None)
    if tc == 19 and 1 <= subtype <= 4:
        return ModeSMessage(icao, df, now, tc, **_velocity(me, subtype))
    if tc == 28 and subtype == 1:
        code = (me >> 32) & 0x1FFF
        return ModeSMessage(icao, df, now, tc, emergency=(me >> 45) & 7,
                            squawk=_squawk(code) if code else None)
    return ModeSMessage(icao, df, now, tc)


def _zones(lat: float) -> int:
    lat = abs(lat)
    if lat < 1e-9:
        return 59
    if lat >= 87:
        return 2 if lat == 87 else 1
    angle = 1 - (1 - math.cos(math.pi / 30)) / math.cos(math.radians(lat)) ** 2
    return math.floor(math.tau / math.acos(angle))


def _distance(a: _Point, b: _Point) -> float:
    lat1, lat2 = math.radians(a[0]), math.radians(b[0])
    half_lon = math.radians(a[1] - b[1]) / 2
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(half_lon) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(min(1, h)))


def _nearest(x: float) -> int:
    return math.floor(x + 0.5)


def _global(current: _Cpr, other: _Cpr) -> _Point | None:
    even, odd = (other, current) if current.odd else (current, other)
    j = _nearest(59 * even.lat - 60 * odd.lat)
    latitudes = []
    for sample in (even, odd):
        zones = 60 - sample.odd
        lat = 360 / zones * (j % zones + sample.lat)
        if lat >= 270:
            lat -= 360
        if abs(lat) > 90:
            return None
        latitudes.append(lat)
    nl = _zones(latitudes[0])
    if nl != _zones(latitudes[1]):
        return None
    m = _nearest((nl - 1) * even.lon - nl * odd.lon)
    n = max(1, nl - current.odd)
    lon = 360 / n * (m % n + current.lon)
    return latitudes[current.odd], (lon + 180) % 360 - 180


def _local(current: _Cpr, ref: _Point) -> _Point | None:
    dy = 360 / (60 - current.odd)
    lat = dy * (_nearest(ref[0] / dy - current.lat) + current.lat)
    if abs(lat) > 90:
        return None
    dx = 360 / max(1, _zones(lat) - current.odd)
    lon = dx * (_nearest(ref[1] / dx - current.lon) + current.lon)
    point = lat, (lon + 180) % 360 - 180
    return point if _distance(point, ref) <= 333.36 else None


@dataclass(slots=True)
class _Position:
    pair: list[_Cpr | None] = field(default_factory=lambda: [None, None])
    reference: _Point | None = None
    at: float = 0
    confirmed: bool = False

    def update(self, sample: _Cpr, receiver: Fix | None) -> _Point | None:
        if any(old and old.time > sample.time for old in self.pair):
            return None
        self.pair[sample.odd] = sample
        other = self.pair[1 - sample.odd]
        elapsed = sample.time - self.at
        ref = self.reference if elapsed <= 600 else None
        point = None
        if other and sample.time - other.time <= 10:
            point = _global(sample, other)
        global_pair = point is not None
        if point is None and ref is not None:
            point = _local(sample, ref)
        if point is None:
            return None
        if receiver and receiver.lat is not None and receiver.lon is not None:
            if _distance(point, (receiver.lat, receiver.lon)) > 450:
                if global_pair:
                    self.reference = None
                    self.confirmed = False
                return None

        self.confirmed = ref is not None and _distance(point, ref) <= 2 + 0.6 * elapsed
        self.reference, self.at = point, sample.time
        return point if self.confirmed else None


class CprResolver:
    """Resolve airborne positions for a stream of interleaved aircraft."""

    def __init__(self):
        self._positions = BoundedTable(_MAX_TRACKS, lambda row: (row["time"],))

    def resolve(self, icao: str, msg: ModeSMessage, receiver_fix: Fix | None) -> _Point | None:
        if msg.cpr is None or icao.upper() != msg.icao:
            return None
        row = self._positions.get(msg.icao)
        if row is None:
            row = {"time": msg.time_utc, "position": _Position()}
            self._positions.put(msg.icao, row)
        row["time"] = max(row["time"], msg.time_utc)
        return row["position"].update(msg.cpr, receiver_fix)


@dataclass(slots=True)
class _Contact:
    icao: str
    last: float
    good: int = 0
    messages: int = 0
    values: dict = field(default_factory=dict)
    previous_code: str | None = None
    previous_alt: int | None = None
    baro_time: float = 0
    emergency: int | None = None
    geom_delta: int | None = None
    position: _Position = field(default_factory=_Position)

    def record(self, msg: ModeSMessage, receiver: Fix | None) -> None:
        direct = msg.df in _DIRECT
        self.last = msg.time_utc
        self.messages += 1
        if direct:
            self.good += 1
            for name in ("flight", "category", "alt_geom", "gs", "track", "mag_heading",
                         "ias", "tas", "baro_rate", "geom_rate"):
                value = getattr(msg, name)
                if value is not None:
                    self.values[name] = value
            if msg.gs == 0:
                self.values.pop("track", None)
            if msg.emergency is not None:
                self.emergency = msg.emergency
            if msg.geom_delta is not None:
                self.geom_delta = msg.geom_delta
            if msg.cpr:
                self.position.update(msg.cpr, receiver)

        if msg.squawk is not None:
            if direct or msg.squawk == self.previous_code:
                self.values["squawk"] = msg.squawk
            self.previous_code = msg.squawk

        alt = msg.alt_baro
        if alt is not None:
            prior = self.values.get("alt_baro")
            limit = 500 + 100 * (msg.time_utc - self.baro_time)
            if (direct or (self.previous_alt is not None and abs(alt - self.previous_alt) <= 100)
                    or (prior is not None and abs(alt - prior) <= limit)):
                self.values["alt_baro"] = alt
                self.baro_time = msg.time_utc
        if msg.df in (4, 20):
            self.previous_alt = alt

    def report(self, now: float) -> dict:
        result = dict(self.values, hex=self.icao.lower(), messages=self.messages,
                      seen=round(max(0.0, now - self.last), 1))
        pos = self.position
        if pos.confirmed and pos.reference is not None and now - pos.at <= 60:
            lat, lon = pos.reference
            result.update(lat=round(lat, 6), lon=round(lon, 6), seen_pos=round(max(0.0, now - pos.at), 1))
        return result


class ReplyHistory:
    """Count known replies immediately. Only direct frames establish an address."""

    def __init__(self):
        self._tracks = BoundedTable(_MAX_TRACKS, lambda row: (row["contact"].last,))
        self._next_expiry = math.inf

    def _age(self, now: float) -> None:
        if now <= self._next_expiry:
            return
        active = BoundedTable(_MAX_TRACKS, lambda row: (row["contact"].last,))
        self._next_expiry = math.inf
        for row in self._tracks.rows():
            contact = row["contact"]
            if now - contact.last <= 300:
                active.put(contact.icao, row)
                self._next_expiry = min(self._next_expiry, contact.last + 300)
        self._tracks = active

    def admit(self, msg: ModeSMessage, receiver_fix: Fix | None = None) -> bool:
        row = self._tracks.get(msg.icao)
        now = msg.time_utc
        if row is None or now - row["contact"].last > 300:
            if msg.df not in _DIRECT:
                return False
            if row is None and self._tracks.stats()["count"] >= _MAX_TRACKS:
                self._age(now)
                if self._tracks.stats()["count"] >= _MAX_TRACKS:
                    return False
            contact = _Contact(msg.icao, now)
            self._tracks.put(msg.icao, {"contact": contact})
            self._next_expiry = min(self._next_expiry, now + 300)
        else:
            contact = row["contact"]
            if now < contact.last:
                return False
        contact.record(msg, receiver_fix)
        return True

    def reports(self, now: float) -> list[dict]:
        self._age(now)
        contacts = (row["contact"] for row in self._tracks.rows())
        return [c.report(now) for c in contacts if c.good >= 2 and now - c.last <= 60]


class Decoder:
    """Consume rtl_adsb stdout chunks. Return syntactic frames for capture."""

    def __init__(self):
        self._lock = Lock()
        self._lines = LineBuffer(80)
        self._history = ReplyHistory()
        self._window = -math.inf
        self._remaining = 0
        self.frames = self.accepted = self.dropped = 0

    def read_batch(self, output: int, receiver_fix: Fix | None,
                   on_frames: Callable[[float, list[str]], None] | None = None) -> bool:
        """Read once from nonblocking decoder output. False means EOF."""
        try:
            chunk = read(output, _CHUNK_SIZE)
        except BlockingIOError:
            sleep(0.05)
            return True
        if not chunk:
            return False
        now = time()
        frames = self.feed(chunk, now, receiver_fix)
        if frames and on_frames:
            on_frames(now, frames)
        sleep(0.05)
        return True

    def feed(self, chunk: bytes, now: float, receiver_fix: Fix | None = None) -> list[str]:
        if len(chunk) > _CHUNK_SIZE:
            raise ValueError("decoder chunk exceeds 65536 bytes")
        with self._lock:
            clock = monotonic()
            if clock - self._window >= 1:
                self._window, self._remaining = clock, 2000
            before = self._lines.dropped
            lines = self._lines.feed(chunk)
            count = min(len(lines), self._remaining)
            self._remaining -= count
            self.dropped += self._lines.dropped - before + len(lines) - count
            frames = []
            for line in lines[:count]:
                if not line.startswith("*"):
                    continue
                parsed = avr.parse(line)
                if parsed is None:
                    continue
                _, frame = parsed
                frames.append(frame)
                msg = decode(frame, now)
                if msg and self._history.admit(msg, receiver_fix):
                    self.accepted += 1
            self.frames += len(frames)
            return frames

    def reports(self, now: float) -> list[dict]:
        with self._lock:
            return self._history.reports(now)
