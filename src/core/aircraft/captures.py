"""Local aircraft tracks and raw receiver frames."""

import csv
import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import RLock

from .. import install
from ..field import files
from ..field.aircraft import AircraftPoint
from ..field.codec import csv_field, epoch, latitude, longitude, text
from ..field.geo import read_clocks
from . import avr
from .files import STEM, csv_number, stem_time


TRACK_HEADER = (
    "Time,ICAO,Callsign,Latitude,Longitude,AltitudeFt,SpeedKt,Heading,VerticalRateFpm,Squawk\n"
)
_SUFFIX = {"track": ".track.csv", "avr": ".frames.avr"}
_KINDS = {suffix: kind for kind, suffix in _SUFFIX.items()}
_NAME = rf"({STEM})(\.track\.csv|\.frames\.avr)"
_PART = re.compile(rf"\.{_NAME}\.part(\.tmp)?")
_LIMIT = 128 * 1024 * 1024
_TICKS = 12_000_000
_MIN_TIME = 1704067200


def gps_sample(status) -> tuple[float, int | None] | None:
    """How far a dated fix is ahead of the monotonic clock and, as it arrived, the system clock.

    The second is None when the clocks stalled at its arrival too.
    """
    at = status.get("utc_monotonic")
    if not status.get("usable") or at is None or status["utc"] < _MIN_TIME:
        return None
    received = status.get("utc_received")
    return status["utc"] - at, None if received is None else round(status["utc"] - received)


def clock_shift(offset, arrival) -> int | None:
    """Whole seconds the system clock is behind GPS, from *arrival* while the clocks stall."""
    pair = read_clocks(time.time, time.monotonic)
    if pair is None:
        return arrival
    system, monotonic = pair
    return round(monotonic + offset - system)


def _point(row) -> tuple[str, str, AircraftPoint]:
    if isinstance(row, dict):
        return row["icao"], row.get("callsign", ""), AircraftPoint.from_json(row)
    icao, callsign, point = row
    return icao, callsign, point


def _routes(routes):
    if isinstance(routes, dict):
        for icao, points in routes.items():
            for point in points:
                yield icao, "", point
    else:
        for row in routes:
            yield _point(row)


def _track_line(icao, callsign, point, shift):
    if not re.fullmatch("[0-9a-fA-F]{6}", icao):
        raise ValueError("Invalid aircraft address")
    seconds, millis = divmod(int(point.time_utc * 1000), 1000)
    stamp = datetime.fromtimestamp(seconds + shift, UTC)
    name = " ".join(text(callsign).split())
    cells = (
        f"{stamp:%Y-%m-%dT%H:%M:%S}.{millis:03}Z",
        csv_field(icao.upper()), csv_field(name),
        csv_number(point.lat, ".6f"), csv_number(point.lon, ".6f"),
        csv_number(point.alt_ft), csv_number(point.gs_kt, ".1f"),
        csv_number(point.track_deg, ".1f"), csv_number(point.vert_rate_fpm),
        csv_field(point.squawk),
    )
    return (",".join(cells) + "\n").encode("ascii", "replace")


def _sync(path):
    with path.open("r+b") as stream:
        os.fsync(stream.fileno())


def _geojson(path):
    features = []
    with path.open(encoding="ascii", newline="") as source:
        for row in csv.DictReader(source):
            lat = latitude(float(row.pop("Latitude")))
            lon = longitude(float(row.pop("Longitude")))
            features.append({"type": "Feature", "properties": row,
                             "geometry": {"type": "Point", "coordinates": [lon, lat]}})
    return json.dumps({"type": "FeatureCollection", "features": features}).encode()


@dataclass
class _Capture:
    stem: str
    base: int
    size: int
    synced: float
    shift: int
    dated: bool  # GPS time set the shift
    uncorrected: bool = False  # the rewrite to GPS time failed and is not tried again


class CaptureLibrary:
    def __init__(self, root, *, position=None):
        self.root = Path(root)
        self._position = position
        self._offset = None
        self._active: _Capture | None = None
        self._lock = RLock()
        self.reason = ""

    def status(self):
        with self._lock:
            active = self._active
            return {"active": active is not None, "stem": active.stem if active else None,
                    "bytes": active.size if active else 0, "reason": self.reason,
                    "raw": bool(active and self._part(active.stem, "avr").stat().st_size)}

    @property
    def shift(self):
        """Whole seconds the recording's times are ahead of the system clock."""
        active = self._active
        return active.shift if active else 0

    def _part(self, stem, kind):
        return self.root / f".{stem}{_SUFFIX[kind]}.part"

    def _unused(self, base):
        name = datetime.fromtimestamp(base, UTC).strftime("quartermaster_%Y%m%d-%H%M%S")
        stem = name
        serial = 0
        while any(os.path.lexists(path) for kind, suffix in _SUFFIX.items()
                  for path in (self.root / (stem + suffix), self._part(stem, kind))):
            serial += 1
            stem = f"{name}-{serial}"
        return stem

    def _clock(self):
        """The time now and the seconds the system clock is behind GPS, None while not known."""
        arrival = None
        if self._position is not None:
            sample = gps_sample(self._position.status())
            if sample is not None:
                self._offset, arrival = sample
        shift = None if self._offset is None else clock_shift(self._offset, arrival)
        return time.time() + (shift or 0), shift

    def start(self, routes, frames) -> str:
        """Seed with (ICAO, callsign, AircraftPoint) and (UTC seconds, frame hex) rows."""
        with self._lock:
            if self._active:
                return self._active.stem
            self.reason = ""
            now, known = self._clock()
            shift = known or 0
            if now < _MIN_TIME:
                raise ValueError("Set the clock or wait for GPS time before recording")
            self.root.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.root).free < 32 * 1024 * 1024:
                raise OSError("Capture needs 32 MiB of free space")
            points = sorted(_routes(routes), key=lambda item: item[2].time_utc)
            recent = files.LiveRing(20_000)
            for frame in frames:
                recent.add(frame)
            history = recent.items()
            base = int(min(now, min((epoch(t) + shift for t, _ in history), default=now),
                           points[0][2].time_utc + shift if points else now))
            stem = self._unused(base)
            track = TRACK_HEADER.encode() + b"".join(_track_line(*p, shift) for p in points)
            raw = "".join(avr.format(round((t + shift - base) * _TICKS), data)
                          for t, data in history).encode("ascii")
            files.atomic_write(self._part(stem, "track"), track)
            files.atomic_write(self._part(stem, "avr"), raw)
            active = self._active = _Capture(
                stem, base, len(track) + len(raw), time.monotonic(), shift,
                known is not None)
            self._check_limits()
            # A first GPS fix during that check renames the recording.
            return active.stem

    def add_point(self, point):
        with self._lock:
            if self._active:
                self._append("track", _track_line(*_point(point), self._active.shift))

    def add_frame(self, ticks, frame_hex):
        """Live ticks are relative to the filename second at 12 MHz."""
        with self._lock:
            if self._active:
                self._append("avr", avr.format(ticks, frame_hex).encode("ascii"))

    def _append(self, kind, data):
        active = self._active
        try:
            active.size += files.append_bytes(self._part(active.stem, kind), data)
            self._check_limits()
        except OSError as exc:
            self._active = None
            self.reason = f"Capture interrupted: {exc.strerror or 'storage error'}"
            raise

    def _check_limits(self):
        active = self._active
        if active.size >= _LIMIT:
            self.reason = "Capture reached 128 MiB"
            self.stop()
        elif time.monotonic() - active.synced >= 5:
            for kind in _SUFFIX:
                _sync(self._part(active.stem, kind))
            active.synced = time.monotonic()
            if shutil.disk_usage(self.root).free < 16 * 1024 * 1024:
                self.reason = "Less than 16 MiB free"
                self.stop()
            else:
                self._correct_clock()

    def _correct_clock(self):
        active = self._active
        if active.dated or active.uncorrected or self._position is None:
            return
        _, shift = self._clock()
        if shift is None:
            return
        delta = shift - active.shift
        if abs(delta) < 2:
            active.dated = True
            return
        stem = self._unused(active.base + delta)
        original = self._part(active.stem, "track")
        revised = self._part(stem, "track")
        try:
            with original.open("rb") as source:
                data = bytearray(source.readline())
                for line in source:
                    stamp, rest = line.split(b",", 1)
                    shifted = datetime.fromisoformat(stamp.decode()) + timedelta(seconds=delta)
                    data.extend(shifted.strftime("%Y-%m-%dT%H:%M:%S.%f")[:23].encode())
                    data.extend(b"Z," + rest)
            files.atomic_write(revised, data)
            files.promote(self._part(active.stem, "avr"), self._part(stem, "avr"))
        except (OSError, ValueError, OverflowError):
            active.uncorrected = True
            self.reason = "GPS time correction failed. Recording with original times."
            if revised.exists():
                files.remove_file(revised, reason="Unfinished GPS correction")
            return
        active.stem = stem
        active.base += delta
        active.shift += delta
        active.dated = True
        files.remove_file(original, reason="Track saved with corrected GPS times")

    def _finish(self, stem, kind, *, interrupted=False):
        part = self._part(stem, kind)
        if part.is_symlink() or not part.is_file():
            return False
        size = part.stat().st_size
        if interrupted:
            if size > _LIMIT + 1024:
                raise OSError("Oversized capture part")
            data = part.read_bytes()
            size = data.rfind(b"\n") + 1
            if size and size != len(data):
                files.atomic_write(part, data[:size])
        if size <= (len(TRACK_HEADER) if kind == "track" else 0):
            files.remove_file(part, reason="Capture ended without complete data rows")
            return False
        _sync(part)
        files.promote(part, self.root / (stem + _SUFFIX[kind]))
        return True

    def stop(self):
        with self._lock:
            if not self._active:
                return
            self._correct_clock()
            stem = self._active.stem
            self._active = None
            errors = []
            for kind in _SUFFIX:
                try:
                    self._finish(stem, kind)
                except OSError as exc:
                    errors.append(exc)
            if errors:
                self.reason = "Could not finish all capture files"
                raise OSError(self.reason) from errors[0]

    def recover(self) -> list[str]:
        recovered = []
        with self._lock:
            for path in sorted(self.root.glob(".quartermaster_*.part*")):
                match = _PART.fullmatch(path.name)
                if not match or path.is_symlink() or not path.is_file():
                    continue
                stem, suffix, temporary = match.groups()
                if self._active and stem == self._active.stem:
                    continue
                try:
                    if temporary:
                        files.remove_file(path, reason="Incomplete clock rewrite")
                    elif self._finish(stem, _KINDS[suffix], interrupted=True):
                        recovered.append(stem + suffix)
                except OSError:
                    self.reason = "Some interrupted capture files could not be recovered"
        return recovered

    def list(self) -> list[dict]:
        groups = {}
        with self._lock:
            for path in sorted(self.root.glob("quartermaster_*")):
                match = re.fullmatch(_NAME, path.name)
                if not match or path.is_symlink() or not path.is_file():
                    continue
                stem, suffix = match.groups()
                if stem not in groups:
                    try:
                        start = stem_time(stem)
                    except ValueError:
                        start = None
                    groups[stem] = dict(stem=stem, epoch=start, types=[], bytes=0)
                groups[stem]["types"].append(_KINDS[suffix])
                groups[stem]["bytes"] += path.stat().st_size
        return [groups[key] for key in sorted(groups, reverse=True)]

    def _final(self, stem, kind):
        if not re.fullmatch(STEM, stem) or kind not in _SUFFIX:
            raise ValueError("Invalid capture name or type")
        path = self.root / (stem + _SUFFIX[kind])
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("Capture must be a regular file")
        return path

    def read(self, stem, kind) -> bytes:
        with self._lock:
            if kind == "geojson":
                return _geojson(self._final(stem, "track"))
            return self._final(stem, kind).read_bytes()

    def delete(self, stem):
        """Remove the group after the caller has confirmed the selection."""
        with self._lock:
            paths = [self._final(stem, kind) for kind in _SUFFIX]
            errors = []
            for path in paths:
                if path.is_file():
                    try:
                        files.remove_file(path, reason="Confirmed capture removal")
                    except OSError as exc:
                        errors.append(exc)
            if errors:
                raise OSError("Could not remove all capture files") from errors[0]

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._active is not None

    def cancel_all(self):
        self.stop()

    def close(self):
        self.stop()


def build(ctx):
    library = CaptureLibrary(install.aircraft_dir() / "captures", position=ctx.service("position"))
    library.recover()
    return library
