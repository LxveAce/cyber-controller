"""Private aircraft evidence from authorized records, before audience projection.

The resolver supplies a document key and a revisioned source. Route points start
at its ordinal. File rows use original CSV line numbers or JSON array offsets.
Only timed route samples can share a segment. Snapshot markers never have one.
"""

import csv
import hmac
import io
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime

from ..aircraft.captures import TRACK_HEADER
from ..field import codec
from ..field.aircraft import Aircraft, AircraftPoint
from ..remote_id import RemoteIdDetection
from .place_record import Clock, Geometry, Handling, Links, Place, Position, Source

_GAP_MS = 60_000
_LOCATION = {"position", "geometry", "coordinates", "position.geometry",
             "position.geometry.coordinates", "lat", "lon"}


@dataclass(frozen=True, slots=True)
class AirRow:
    place: Place
    report_source: str
    altitude_ft: float | None = None
    message_age_ms: float | None = None
    position_age_ms: float | None = None
    longitude_step: float | None = None
    pilot_location_present: bool | None = None


def _number(value, parse=codec.number):
    try:
        return parse(value)
    except ValueError:
        return None


def _ms(seconds):
    value = _number(seconds, codec.epoch)
    if value is not None and value * 1000 <= 253402300799999:
        return value * 1000
    return None


def _subtract_ms(stamp, delta):
    if stamp is not None and delta is not None and stamp >= delta:
        return stamp - delta
    return None


def _geometry(lat, lon, *, drone=False):
    if lat is None and lon is None:
        return "no_position", None
    try:
        point = Geometry.point(lat=lat, lon=lon)
    except ValueError:
        return "invalid", None
    if drone and 0 in point.coordinates:
        return "no_position", None
    if not drone and max(abs(lat), abs(lon)) <= 0.000001:
        return "no_position", None
    return "placed", point


def _leg(previous, subject, event, stamp, geometry, reason):
    if geometry is None:
        previous[subject] = None
        return None, reason, None
    lon = geometry.coordinates[0]
    segment, step = event, None
    prior = previous.get(subject)
    if not reason and prior is not None:
        last_stamp, last_lon, last_segment = prior
        if stamp <= last_stamp:
            reason = "clock_reversal"
        elif stamp - last_stamp > _GAP_MS:
            reason = "silence"
        else:
            segment = last_segment
            step = (lon - last_lon + 180) % 360 - 180
    elif not reason and subject in previous:
        reason = "missing_span"
    previous[subject] = stamp, lon, segment
    return segment, reason, step


def _csv_time(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.timestamp() if stamp.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _csv_number(value):
    try:
        return float(value)
    except ValueError:
        return None


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class AirSource:
    scope_key: bytes
    source: Source
    links: Links = Links()
    handling: Handling = Handling(scope="local")

    def _handle(self, *parts):
        return hmac.digest(self.scope_key, json.dumps(parts, sort_keys=True).encode(),
                           "sha256").hex()

    def _subject(self, address):
        if isinstance(address, str) and re.fullmatch("[a-fA-F0-9]{6}", address):
            return self._handle("aircraft", address.upper())
        return None

    def _row(self, source, links, method, *, lat=None, lon=None, stamp=None, heard=None,
             now=None, basis="imported_utc", state=None, ft=None, datum="unknown",
             speed=None, course=None, gap=False, report_source=None, drone_alt=None,
             pilot_present=None, previous=None):
        drone = method == "remote_id"
        handling = self.handling
        if drone and "pilot" not in handling.withheld:
            handling = replace(handling, withheld=(*handling.withheld, "pilot"))
        position_age = _subtract_ms(now, stamp)
        if _LOCATION.intersection(handling.withheld):
            state = "withheld"
        geometry = None
        if state is None:
            state, geometry = _geometry(lat, lon, drone=drone)
            if geometry and stamp is None:
                state, geometry = "unsupported", None
            elif geometry and method in ("latest", "dump1090") and now is not None:
                if stamp > now:
                    state, geometry = "future_fix", None
                elif position_age > _GAP_MS:
                    state, geometry = "stale", None

        ft = _number(ft)
        altitude = ft * 0.3048 if ft is not None else _number(drone_alt)
        if state == "withheld" or {"altitude", "altM", "position.altM"}.intersection(
                handling.withheld):
            ft = altitude = None
        speed = _number(speed, codec.nonnegative)
        event = self._handle("air", source.to_json(), links.subject, method)
        reason = "recorded" if gap else None
        segment = step = None
        if previous is not None:
            segment, reason, step = _leg(previous, links.subject, event, stamp, geometry, reason)
        clock = Clock(basis=basis if stamp is not None else "unknown", segment=segment,
                      observedUtcMs=stamp, receivedUtcMs=heard, gapBefore=reason is not None,
                      breakReason=reason)
        position = Position(role="reported_subject", state=state, geometry=geometry,
                            method=method, fixUtcMs=stamp, altM=altitude,
                            datum=datum if altitude is not None else None)
        seen = dict(kind="aircraft", snapshotOnly=previous is None,
                    course=_number(course, codec.heading),
                    speedMps=speed * (1852 / 3600) if speed is not None else None)
        place = Place(scope_key=self.scope_key, source=source, event=event, links=links,
                      time=clock, position=position, seen=seen, handling=handling)
        return AirRow(place, report_source or source.family, altitude_ft=ft,
                      message_age_ms=_subtract_ms(now, heard), position_age_ms=position_age,
                      longitude_step=step, pilot_location_present=pilot_present)

    def route(self, points: Iterable[AircraftPoint | dict]) -> Iterator[AirRow]:
        """One selected route in recorder order, with no invented receipt times."""
        samples = ((n, self.links.subject, p.to_json() if isinstance(p, AircraftPoint) else p)
                   for n, p in enumerate(points, self.source.ordinal))
        yield from self._trail(samples, "route")

    def _trail(self, samples, method):
        previous = {}
        for ordinal, subject, point in samples:
            source = replace(self.source, ordinal=ordinal)
            links = replace(self.links, subject=subject)
            yield self._row(source, links, method, lat=point.get("lat"), lon=point.get("lon"),
                            stamp=_ms(point.get("time_utc")), previous=previous,
                            basis="host" if method == "route" else "imported_utc",
                            ft=point.get("alt_ft"), speed=point.get("gs_kt"),
                            course=point.get("track_deg"), gap=point.get("gap_before") is True)

    def capture(self, kind: str, data: bytes) -> Iterator[AirRow]:
        """Read reviewed capture bytes. Raw frames alone have no decoded positions."""
        if kind == "avr":
            yield self._row(self.source, self.links, "avr", state="unsupported")
            return
        if kind != "track":
            raise ValueError("Unsupported aircraft capture")
        with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", newline="") as stream:
            rows = csv.reader(stream, strict=True)
            try:
                if next(rows, None) != TRACK_HEADER.strip().split(","):
                    raise ValueError("Invalid track header")
                yield from self._trail(self._csv_samples(rows), "track_csv")
            except (csv.Error, UnicodeError):
                raise ValueError("Invalid aircraft track CSV") from None

    def _csv_samples(self, rows):
        for cells in rows:
            if not cells:
                continue
            if len(cells) != 10 or not (subject := self._subject(cells[1])):
                raise ValueError("Invalid aircraft track row")
            yield rows.line_num, subject, dict(
                time_utc=_csv_time(cells[0]), lat=_csv_number(cells[3]),
                lon=_csv_number(cells[4]), alt_ft=_csv_number(cells[5]),
                gs_kt=_csv_number(cells[6]), track_deg=_csv_number(cells[7]),
            )

    def drive(self, plane: Aircraft | dict, *, now_s=None) -> Iterator[AirRow]:
        """Read one checkpoint or a summary from the existing aircraft file readers."""
        if isinstance(plane, dict):
            plane = Aircraft.from_json(plane)
        links = replace(self.links, subject=self.links.subject or self._subject(plane.icao))
        heard = _ms(plane.last_seen)
        now = _ms(now_s) if now_s is not None else heard
        for name, point in (("closest", plane.closest), ("furthest", plane.furthest)):
            if point is not None:
                yield self._row(self.source, links, name, report_source=plane.source,
                                lat=point.lat, lon=point.lon, stamp=_ms(point.time_utc),
                                heard=heard, now=now, ft=point.alt_ft, speed=point.gs_kt,
                                course=point.track_deg, gap=point.gap_before)
        # The summary readers copy the closest sample into the last-position fields.
        if plane.source == "import" and plane.closest is not None:
            return
        baro = plane.alt_baro_ft is not None
        yield self._row(self.source, links, "latest", report_source=plane.source,
                        lat=plane.lat, lon=plane.lon, stamp=_ms(plane.pos_time), heard=heard,
                        now=now, state=None if plane.position_valid else "no_position",
                        ft=plane.alt_baro_ft if baro else plane.alt_geom_ft,
                        datum="barometric" if baro else "ellipsoid",
                        speed=plane.gs_kt, course=plane.track_deg)

    def dump1090(self, document: dict) -> Iterator[AirRow]:
        """Use UTC epoch seconds in now, subtracting seen and seen_pos independently."""
        if not isinstance(document, dict) or not isinstance(document.get("aircraft"), list):
            raise ValueError("Invalid aircraft snapshot")
        now = _ms(document.get("now"))
        for ordinal, item in enumerate(document["aircraft"]):
            source = replace(self.source, ordinal=ordinal)
            if not isinstance(item, dict) or not (subject := self._subject(item.get("hex"))):
                yield self._row(source, Links(session=self.links.session), "dump1090",
                                state="invalid", report_source="dump1090")
                continue
            baro = _number(item.get("alt_baro"))
            geom = _number(item.get("alt_geom"))
            ft, datum = _number(item.get("altitude")), "unknown"
            if baro is not None:
                ft, datum = baro, "barometric"
            elif geom is not None:
                ft, datum = geom, "ellipsoid"
            yield self._row(source, replace(self.links, subject=subject), "dump1090",
                            report_source="dump1090", lat=item.get("lat"), lon=item.get("lon"),
                            stamp=_subtract_ms(now, _ms(item.get("seen_pos"))),
                            heard=_subtract_ms(now, _ms(item.get("seen"))), now=now,
                            ft=ft, datum=datum, speed=item.get("gs", item.get("speed")),
                            course=item.get("track"))

    def remote_id(self, detection: RemoteIdDetection | dict, *, report_s=None,
                  received_s=None) -> AirRow:
        """Keep only the drone report and the existing pilot presence indication."""
        if isinstance(detection, RemoteIdDetection):
            lat, lon = detection.drone_lat, detection.drone_long
            altitude = detection.drone_altitude
            present = detection.has_pilot_location
        else:
            lat, lon = detection.get("drone_lat"), detection.get("drone_long")
            altitude = detection.get("drone_altitude")
            present = bool(detection.get("pilot_lat") and detection.get("pilot_long"))
            if detection.get("kind") == "pilot" or detection.get("has_drone_location") is False:
                lat = lon = altitude = None
        heard = _ms(received_s)
        return self._row(replace(self.source, family="remote_id"), self.links, "remote_id",
                         lat=lat, lon=lon, stamp=_ms(report_s), heard=heard, now=heard,
                         drone_alt=altitude or None, datum="msl", pilot_present=present)
