"""Receive-only signal finder for observations already reaching the field hub."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import pairwise
from math import isfinite
from statistics import median
from threading import RLock
from time import time
from typing import Literal

from src.core.ble_beacon import Calibration, calibration
from src.core.field.codec import epoch, latitude, longitude, mac, number
from src.core.field.files import BoundedTable, LiveRing
from src.core.geo.place_measure import LineMeasurement, measure

WORDS = ("VERY COLD", "COLD", "WARM", "WARMER", "HOT", "VERY HOT", "HOLY MOLY!")
MARGINS = (40, 32, 24, 16, 8, 0)
NEARBY = 500
MINUTE = 60
#: The seconds and rows of a hunt that are kept to look back on.
SPAN = 30
ROWS = 900
#: The one source that is told of a reading heard again unchanged.
REPEATING = "host_ble:default"
_KINDS = {"wifi": "wifi", "ble": "bluetooth", "bt": "bluetooth"}

State = Literal["idle", "waiting", "live", "coasting", "searching", "lost"]


@dataclass(frozen=True)
class Radio:
    """What a hunt follows. An empty part is one no report has stated yet."""

    kind: Literal["wifi", "bluetooth", ""]
    address_type: Literal["public", "random", ""]
    address: str

    @property
    def id(self) -> str:
        return f"{self.kind}:{self.address_type}:{self.address}"

    def fits(self, other: Radio) -> bool:
        return (self.address == other.address
                and (self.kind == other.kind or not (self.kind and other.kind))
                and (self.address_type == other.address_type
                     or not (self.address_type and other.address_type)))

    def filled(self, other: Radio) -> Radio:
        return replace(self, kind=self.kind or other.kind,
                       address_type=self.address_type or other.address_type)


@dataclass(frozen=True)
class SourceRead:
    name: str
    total: int
    rate: float
    rssi: float
    at: float
    heard: float
    leads: bool


@dataclass(frozen=True)
class Nearby:
    radio: Radio
    name: str
    channel: int | None
    total: int
    at: float
    heard: float
    rssi: float
    source: str


@dataclass(frozen=True)
class Heard:
    n: int
    at: float
    source: str
    raw: float
    smoothed: float


@dataclass(frozen=True)
class Marker:
    n: int
    at: float
    what: Literal["reset", "scale", "address"]
    value: str


@dataclass(frozen=True)
class Candidate:
    """Another device with the name and maker of the one followed."""

    radio: Radio
    name: str
    first_at: float
    at: float
    rssi: float


@dataclass(frozen=True)
class Reference:
    stated: Calibration
    radio: Radio
    source: str


@dataclass(frozen=True)
class Look:
    as_of: float
    since: float
    state: State
    radio: Radio | None
    name: str
    started: float
    heard: float | None
    repeated: bool
    raw: float | None
    raw_source: str | None
    smoothed: float | None
    peak: float | None
    level: int | None
    trend: str
    trim: int
    moves: int
    sources: tuple[SourceRead, ...]
    nearby: tuple[Nearby, ...]
    crowded: bool
    unaddressed: int
    history: tuple[Heard | Marker, ...]
    dropped: int
    comparable: bool
    candidates: tuple[Candidate, ...]
    reference: Reference | None


class Following(Exception):
    """Another radio is followed, and its hunt goes on."""

    def __init__(self, radio: Radio):
        super().__init__(f"Finder is following {radio.address}.")
        self.radio = radio


class _Lately:
    """Counts what came in the last *span* seconds."""

    def __init__(self, span):
        self.span = span
        self._stamps = deque()

    def add(self, stamp, now):
        self._stamps.append(stamp)
        while self._stamps and now - self._stamps[0] > self.span:
            self._stamps.popleft()

    def count(self, now):
        return sum(now - stamp <= self.span for stamp in self._stamps)


class _History:
    """The last seconds of a hunt, its rows counted from the start."""

    def __init__(self):
        self._rows = deque()
        self._lost = _Lately(SPAN)
        self._count = 0

    def add(self, kind, at, *facts, now):
        self._count += 1
        self._rows.append(kind(self._count, at, *facts))
        while self._rows and now - self._rows[0].at > SPAN:
            self._rows.popleft()
        if len(self._rows) > ROWS:
            oldest = self._rows.popleft()
            if isinstance(oldest, Heard):
                self._lost.add(oldest.at, now)

    def rows(self, now):
        # A receiver may hand a reading over late, and the page draws them in order of time.
        return tuple(sorted((row for row in self._rows if now - row.at <= SPAN), key=lambda row: row.at))

    def dropped(self, now):
        return self._lost.count(now)


class _Source:
    """What one receiver gave of the device followed."""

    def __init__(self):
        self.newest = []
        self.lately = _Lately(10)
        self.total = 0

    def add(self, heard, rssi, now):
        # A late report takes its place in time, so it never stands for the newest.
        self.newest = sorted([*self.newest, (heard, rssi)], key=lambda row: row[0])[-5:]
        self.lately.add(heard, now)
        self.total += 1

    @property
    def last(self):
        return self.newest[-1]


def _named(source):
    return f"{getattr(source, 'family', 'unknown')}:{getattr(source, 'id', '')}"


class Finder:
    def __init__(self, hub, position, repeats: Callable[[str, float], float | None] | None = None):
        self.position = position
        self._repeats = repeats
        self._lock = RLock()
        self._since = time()
        self._nearby = BoundedTable(NEARBY, lambda row: self._worth(row, time()))
        self._crowded_at = None
        self._unaddressed = _Lately(MINUTE)
        self._reset(None, self._since)
        self._unsubscribe = hub.subscribe("observation", self._on_observation)

    def _reset(self, radio, now):
        self.key = radio and radio.address
        self.radio = radio
        self.name = ""
        self.started = now
        self.peak = None
        self.trim = 0
        self.moves = 0
        self.fingerprint = None
        self.reference = None
        self.history = LiveRing(240)
        self._recorded = _History()
        self.trail = LiveRing(900)
        self._measure_afresh()

    def _measure_afresh(self):
        """What was measured of one address says nothing of the next."""
        self.sources = {}
        self.smoothed = None
        self.level = 0
        self.rise = 0.0
        self.best = None
        self._pending_level = None
        self._pending_count = 0
        self._heard_until = 0.0
        self._measured_from = self.history.since(0).next_cursor

    def start(self, key):
        if not isinstance(key, str) or not key.strip() or len(key) > 160:
            raise ValueError("a device key is required")
        with self._lock:
            self._reset(Radio("", "", key.strip().upper()), time())
            return self.read(0)

    def begin(self, radio: Radio) -> Look:
        """Follow *radio*, or go on when it is the one followed. Raises ValueError for one no
        report could be of, and Following while another is followed."""
        if radio.kind not in ("wifi", "bluetooth") or radio.kind == "wifi" and radio.address_type:
            raise ValueError("a Wi-Fi or Bluetooth device is required")
        radio = replace(radio, address=mac(radio.address))
        with self._lock:
            now = time()
            if self.radio is not None:
                if not self.radio.fits(radio):
                    raise Following(self.radio)
                return self.look(now=now)
            row = self._row(radio)
            first = self._first(row, now) if row else []
            self._reset(radio.filled(row["radio"]) if first else radio, now)
            self._follow(row, first, now)
            return self.look(now=now)

    def _first(self, row, now):
        """A row's last readings, oldest first, of the sources that still hear it. A beacon that
        lies still gives no new one, so these start the meter."""
        return sorted((last for name, last in row["last"].items()
                       if now - self._source_heard(name, last.heard_at, row["radio"].address, now) < 10),
                      key=lambda last: last.heard_at)

    def _follow(self, row, first, now):
        if row:
            self._know(row)
        for observation in first:
            self._take(observation, now)

    def pin(self, id: str) -> Look:
        """Go on with a candidate, named by its radio's id. Raises LookupError when it is none now."""
        with self._lock:
            now = time()
            row = next((row for row in self._alike(now) if row["radio"].id == id), None)
            if row is None:
                raise LookupError(id)
            self._change_address(row["radio"], now)
            # A person may have chosen another device, whose peak is its own.
            self.peak = None
            self._follow(row, self._first(row, now), now)
            return self.look(now=now)

    def _change_address(self, radio, now):
        self.radio = radio
        self.moves += 1
        self._measure_afresh()
        self._recorded.add(Marker, now, "address", radio.address, now=now)

    def stop(self):
        with self._lock:
            self._reset(None, time())

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self.key is not None

    def cancel_all(self):
        self.stop()

    def close(self):
        self.stop()
        self._unsubscribe()

    def _on_observation(self, observation):
        now = time()
        with self._lock:
            address = str(getattr(observation, "address", None) or "").upper()
            heard = getattr(observation, "heard_at", None)
            rssi = getattr(observation, "rssi", None)
            if not isinstance(heard, (float, int)) or not isfinite(heard) or heard > now + 2 or now - heard > 10:
                return
            if not address:
                self._unaddressed.add(heard, now)
                return
            if not isinstance(rssi, (float, int)) or not isfinite(rssi) or not -105 <= rssi <= -5:
                return
            kind = _KINDS.get(getattr(observation, "kind", ""), "")
            stated = getattr(observation, "address_type", "") if kind == "bluetooth" else ""
            if self.radio is not None:
                self._heard(now)
            row = self._list(Radio(kind, stated, address), observation, now)
            radio = row["radio"]
            if self.radio is None:
                return
            if self.radio.fits(radio):
                self.radio = self.radio.filled(radio)
            elif self._moves_to(radio, now):
                self._change_address(radio, now)
            else:
                return
            self._know(row)
            self._take(observation, now)

    def _slots(self, radio):
        return [(radio.kind, radio.address, slot) for slot in (0, 1)]

    def _row(self, radio):
        """The row the reports of *radio* join: of those that fit it, the one heard last."""
        now = time()
        rows = [row for slot in self._slots(radio)
                if (row := self._nearby.get(slot)) and row["radio"].fits(radio)]
        return max(rows, key=lambda row: self._row_heard(row, now), default=None)

    def _list(self, radio, observation, now):
        """Note a report in its row, and give that row."""
        row = self._row(radio)
        source = _named(getattr(observation, "source", None))
        if row is None:
            # An address has two rows at most, a public and a random one: a report that states
            # its type takes a row that had none, and one that states none joins what is there.
            # The key leaves the type out, which a later report may still state.
            slot = next(slot for slot in self._slots(radio) if self._nearby.get(slot) is None)
            if self._nearby.stats()["count"] == NEARBY:
                leaves = min(self._nearby.rows(), key=lambda row: self._worth(row, now))
                if now - self._row_heard(leaves, now) <= MINUTE:
                    self._crowded_at = now
            row = {"radio": radio, "total": 0, "last": {source: observation}, "said": {},
                   "first_at": observation.heard_at, "first_rssi": observation.rssi, "varies": False}
            self._nearby.put(slot, row)
        row["radio"] = row["radio"].filled(radio)
        row["first_at"] = min(row["first_at"], observation.heard_at)
        row["total"] += 1
        name = getattr(observation, "name", "")
        payload = getattr(observation, "advertisement_hex", None)
        stated = calibration(bytes.fromhex(payload)) if payload else None
        for part, value in (
                ("name", name), ("channel", getattr(observation, "channel", None)),
                # Not every receiver hands over a name's bytes.
                ("name_hex", name and (getattr(observation, "name_hex", None) or name.encode(errors="replace").hex())),
                ("maker", getattr(observation, "mfgr_id", None)),
                ("reference", stated and Reference(stated, row["radio"], source))):
            if value not in (None, "") and observation.heard_at >= row["said"].get(part, (0,))[0]:
                row["said"][part] = observation.heard_at, value
        row["varies"] = row["varies"] or observation.rssi != row["first_rssi"]
        row["last"][source] = max(observation, row["last"].get(source, observation), key=lambda last: last.heard_at)
        return row

    @staticmethod
    def _said(row, part, otherwise=None):
        """What the device of a row stated last of itself. A report may leave a part out."""
        return row["said"].get(part, (0, otherwise))[1]

    def _fingerprint(self, row):
        name, maker = self._said(row, "name_hex"), self._said(row, "maker")
        return None if row["radio"].kind != "bluetooth" or not name or maker is None else (name, maker)

    def _know(self, row):
        """Take what the device followed says of itself from its row."""
        self.name = self._said(row, "name", "")
        self.fingerprint = self._fingerprint(row)
        self.reference = self._said(row, "reference")

    def _worth(self, row, now):
        """The least leaves a full table. A hunt has to remember which devices like the one
        followed were heard beside it."""
        followed = self.radio is not None and self.radio.fits(row["radio"])
        alike = self.fingerprint is not None and self._fingerprint(row) == self.fingerprint
        return followed or alike, self._row_heard(row, now)

    def _source_heard(self, name, at, address, now):
        """When a source last heard the radio it read at *at*, a repeat of that reading included."""
        if name != REPEATING or self._repeats is None:
            return at
        age = self._repeats(address, at)
        return at if age is None else max(at, now - age)

    def _row_heard(self, row, now):
        return max(self._source_heard(name, last.heard_at, row["radio"].address, now)
                   for name, last in row["last"].items())

    def _heard(self, now):
        """When the device followed was last heard, and whether that was a repeat."""
        if not self.sources:
            return None, False
        heard = max(self._source_heard(name, source.last[0], self.radio.address, now)
                    for name, source in self.sources.items())
        # A repeat is forgotten when its scan ends, and the device was heard until then all the same.
        self._heard_until = max(self._heard_until, heard)
        return heard, heard > max(source.last[0] for source in self.sources.values())

    def _alike(self, now):
        """The rows of other devices with the name and maker of the one followed."""
        if self.radio is None or self.radio.kind != "bluetooth" or self.fingerprint is None:
            return []
        return [row for row in self._nearby.rows()
                if self._fingerprint(row) == self.fingerprint and not self.radio.fits(row["radio"])
                and now - self._row_heard(row, now) <= SPAN]

    def _moves_to(self, radio, now):
        """Whether *radio* is the device followed under its next address: the one device of its
        name and maker, and first heard after the one followed was last heard."""
        if self.radio.address_type != "random" or not self.sources or now - self._heard_until < 6:
            return False
        return [row["radio"] for row in self._alike(now)
                if row["varies"] and row["first_at"] > self._heard_until and row["radio"].address_type != "public"] == [radio]

    def _take(self, observation, now):
        """Move the meter by a report of the device followed."""
        heard, rssi = observation.heard_at, float(observation.rssi)
        source = _named(getattr(observation, "source", None))
        self.sources.setdefault(source, _Source()).add(heard, rssi, now)
        lead = self._lead(now)
        if lead is None:
            return
        value = median(row[1] for row in self._recent(lead, now))
        self.smoothed = value if self.smoothed is None else self.smoothed * 0.6 + value * 0.4
        self.history.add((heard, self.smoothed))
        self._recorded.add(Heard, heard, source, rssi, self.smoothed, now=now)
        if self.peak is None or self.smoothed > self.peak:
            self.peak = self.smoothed
        measured = self._measured()
        if len(measured) >= 8:
            baseline = median(value for _, value in measured)
            self.best = baseline if self.best is None else self.best * 0.9 + baseline * 0.1
            self.rise = max(0.0, min(32.0, self.best - (self._reference() - 8)))
        self._update_level()
        fix = self.position.nearest(heard)
        if fix is not None and getattr(fix, "sure", False):
            self.trail.add({"time": heard, "lat": fix.lat, "lon": fix.lon, "rssi": self.smoothed, "level": self.level})

    def _measured(self):
        """The smoothed values of the address followed now."""
        return self.history.since(self._measured_from).rows

    def _recent(self, name, now):
        """A source's readings of the last ten seconds. One heard again counts by its repeat."""
        *older, last = self.sources[name].newest
        recent = [row for row in older if now - row[0] <= 10]
        if now - self._source_heard(name, last[0], self.radio.address, now) <= 10:
            recent.append(last)
        return recent

    def _lead(self, now):
        candidates = []
        for name in self.sources:
            rows = self._recent(name, now)
            if rows:
                candidates.append((len(rows), max(row[0] for row in rows), name))
        return max(candidates)[2] if candidates else None

    def _raw(self):
        """The newest reading and the source that took it."""
        if not self.sources:
            return None, None
        name, source = max(self.sources.items(), key=lambda item: item[1].last[0])
        return source.last[1], name

    def _reference(self):
        return -36 if self.radio.kind == "wifi" else -48

    def _scale(self):
        """The signal the meter shows and the bounds of its levels."""
        reference = self._reference()
        return self.smoothed + self.trim + self.rise, [reference - margin for margin in MARGINS]

    def _update_level(self):
        value, boundaries = self._scale()
        desired = sum(value >= boundary for boundary in boundaries)
        if desired < self.level and value >= boundaries[self.level - 1] - 3:
            desired = self.level
        if desired == self.level:
            self._pending_level = None
            self._pending_count = 0
        else:
            self._pending_count = self._pending_count + 1 if desired == self._pending_level else 1
            self._pending_level = desired
            if self._pending_count >= 2 or len(self._measured()) <= 3:
                self.level = desired
                self._pending_level = None
                self._pending_count = 0

    def mark_reset(self) -> Look:
        """Take the peak from here. The trail and the history stay."""
        with self._lock:
            self.peak = self.smoothed
            self.best = None
            self.rise = 0.0
            self._mark("reset", "")
            return self.look()

    def _mark(self, what, value):
        if self.radio is not None:
            now = time()
            self._recorded.add(Marker, now, what, value, now=now)

    def reset_peak(self):
        with self._lock:
            self.mark_reset()
            self.trail = LiveRing(900)

    def trim_scale(self, amount):
        with self._lock:
            self.trim = max(-20, min(20, self.trim + int(amount)))
            self._mark("scale", f"{self.trim:+d}")
            if self.smoothed is not None:
                value, boundaries = self._scale()
                self.level = sum(value >= boundary for boundary in boundaries)
                self._pending_level = None
                self._pending_count = 0

    def _state(self, now) -> State:
        if self.radio is None:
            return "idle"
        heard, _ = self._heard(now)
        if heard is None:
            return "waiting"
        age = now - heard
        if age <= 2.5:
            return "live"
        if self.radio.address_type == "random" and age >= 6 and self.fingerprint is not None:
            return "searching"
        return "coasting" if age <= 12 else "lost"

    def _trend(self, now):
        recent = [row for row in self._measured() if now - row[0] <= 30]
        if len(recent) < 4:
            return "--"
        half = len(recent) // 2
        delta = sum(value for _, value in recent[half:]) / len(recent[half:]) - sum(value for _, value in recent[:half]) / half
        return "WARMER" if delta > 2 else "COLDER" if delta < -2 else "STEADY"

    def _source_reads(self, now):
        lead = self._lead(now)
        return tuple(SourceRead(
            name=name, total=source.total, rate=source.lately.count(now) / source.lately.span,
            rssi=source.last[1], at=source.last[0],
            heard=self._source_heard(name, source.last[0], self.radio.address, now), leads=name == lead)
            for name, source in self.sources.items())

    def _nearby_now(self, now):
        found = []
        for row in self._nearby.rows():
            heard = self._row_heard(row, now)
            if now - heard <= MINUTE:
                source, last = max(row["last"].items(), key=lambda item: item[1].heard_at)
                found.append(Nearby(row["radio"], self._said(row, "name", ""), self._said(row, "channel"), row["total"],
                                    last.heard_at, heard, float(last.rssi), source))
        return tuple(sorted(found, key=lambda near: near.heard, reverse=True))

    def _candidates(self, now):
        found = []
        for row in self._alike(now):
            last = max(row["last"].values(), key=lambda last: last.heard_at)
            found.append(Candidate(row["radio"], self._said(row, "name", ""), row["first_at"], last.heard_at, float(last.rssi)))
        return tuple(sorted(found, key=lambda candidate: candidate.at, reverse=True))

    def look(self, *, now: float | None = None) -> Look:
        """The hunt and what is heard now, as one record."""
        with self._lock:
            now = time() if now is None else now
            state = self._state(now)
            heard, repeated = self._heard(now)
            holds = state in ("live", "coasting", "searching")
            raw, raw_source = self._raw() if holds else (None, None)
            return Look(
                as_of=now, since=self._since, state=state, radio=self.radio, name=self.name,
                started=self.started, heard=heard, repeated=repeated,
                raw=raw, raw_source=raw_source, smoothed=self.smoothed if holds else None,
                peak=self.peak, level=self.level if holds else None, trend=self._trend(now),
                trim=self.trim, moves=self.moves, sources=self._source_reads(now),
                nearby=self._nearby_now(now),
                crowded=self._crowded_at is not None and now - self._crowded_at <= MINUTE,
                unaddressed=self._unaddressed.count(now),
                history=self._recorded.rows(now), dropped=self._recorded.dropped(now),
                comparable=self.fingerprint is not None, candidates=self._candidates(now),
                reference=self.reference)

    def read(self, cursor=0, *, now=None):
        with self._lock:
            now = time() if now is None else now
            heard, _ = self._heard(now)
            age = None if heard is None else max(0.0, now - heard)
            state = self._state(now)
            if state in ("idle", "waiting"):
                state = "starting" if state == "waiting" and now - self.started < 0.25 else "listening"
            page = self.history.since(int(cursor))
            recent = [row for row in self.history.items() if now - row[0] <= 30]
            return {"key": self.key, "address": self.radio and self.radio.address, "state": state,
                    "rssi": self._raw()[0] if state == "live" else None,
                    "smoothed": self.smoothed if state in ("live", "coasting", "searching") else None,
                    "level": self.level if state in ("live", "coasting", "searching") else 0,
                    "word": WORDS[self.level] if state in ("live", "coasting") else state.upper(),
                    "peak": self.peak, "age_s": age, "trend": self._trend(now),
                    "trim": self.trim, "moves": self.moves, "rise": self.rise,
                    "lookalikes": len(self._alike(now)) if state == "searching" else 0,
                    "history": page.rows, "next_cursor": page.next_cursor, "dropped": page.dropped,
                    "trace": [{"age_s": now - stamp, "rssi": value} for stamp, value in recent],
                    "trail": self.trail.items(),
                    "sources": [{"name": source.name, "count": source.total, "age_s": now - source.at,
                                 "rssi": source.rssi, "rate": source.rate}
                                for source in self._source_reads(now)]}


@dataclass(frozen=True)
class _Reading:
    time: float
    rssi: float
    position: tuple[float, float] | None
    fix_time: float | None

    @property
    def stale(self):
        return self.fix_time is not None and abs(self.time - self.fix_time) > 5


def _recording(text):
    if not text.isascii() or len(text) > 49152:
        raise ValueError("Use up to 48 KiB of numeric text.")
    lines = text.strip().splitlines()
    if not 1 <= len(lines) <= 900:
        raise ValueError("Use 1 to 900 samples.")
    readings = []
    for index, line in enumerate(lines, 1):
        try:
            stamp, power, lat, lon, fix = (part.strip() for part in line.split(","))
            stamp = epoch(float(stamp))
            if readings and stamp <= readings[-1].time:
                raise ValueError
            position = None
            if lat or lon:
                position = longitude(float(lon)), latitude(float(lat))
            readings.append(_Reading(stamp, number(float(power), -105, -5), position,
                                     epoch(float(fix)) if fix else None))
        except ValueError:
            raise ValueError(f"Check the five fields and time order on row {index}.") from None
    return readings


def _leg(start, end):
    if start == end or (start[1] == end[1] and
                        (abs(start[1]) == 90 or abs(start[0] - end[0]) == 360)):
        return LineMeasurement(0, None)
    return measure({"type": "LineString", "coordinates": [start, end]})


def _peak_area(readings):
    """Use the strongest recorded fix as the anchor, never extrapolate a transmitter."""
    best = max(readings, key=lambda r: r.rssi)
    if best.rssi - min(r.rssi for r in readings) < 6:
        return None
    near = {r.position for r in readings if best.rssi - r.rssi <= 3}
    radius = max(_leg(best.position, point).length_m for point in near)
    leg = _leg(readings[-1].position, best.position)
    confidence = "Low"
    if len(near) >= 2 and radius <= 25:
        confidence = "High" if len(near) >= 3 and radius <= 10 else "Moderate"
    bearing = leg.initial_bearing_deg if leg.length_m > radius else None
    return dict(lon=best.position[0], lat=best.position[1], rssi=best.rssi,
                support=len(near), radius_m=radius, confidence=confidence,
                range_m=leg.length_m, bearing_deg=bearing)


def review_trail(text, *, overview=False):
    """Review one offline test course. Fix ages are relative to each observation."""
    readings = _recording(text)
    if overview:
        return dict(count=len(readings), duration_s=readings[-1].time - readings[0].time)
    segments = []
    previous = None
    unplaced = stale = gaps = 0
    for row in readings:
        if row.position is None or row.fix_time is None:
            unplaced += 1
            previous = None
            continue
        if row.stale:
            stale += 1
            previous = None
            continue
        if previous is not None and row.time - previous.time > 30:
            gaps += 1
            previous = None
        if previous is None:
            segments.append([])
        segments[-1].append(row.position)
        previous = row
    peak = walked = None
    if len(readings) > 1 and not (unplaced or stale or gaps):
        walked = sum(_leg(a, b).length_m for a, b in pairwise(segments[0]))
        if walked:
            peak = _peak_area(readings)
    return dict(segments=segments, count=len(readings), unplaced=unplaced, stale=stale,
                gaps=gaps, walked_m=walked, peak=peak)


def build(ctx):
    repeats = getattr(ctx.service("host_ble"), "repeat_age", None)
    return Finder(ctx.hub, ctx.service("position"), repeats)
