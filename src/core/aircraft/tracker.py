"""Merge decoder reports into one sighting per ICAO address."""

import math
import re
import time

from ..field import codec
from ..field.aircraft import Aircraft, AircraftPoint
from ..field.files import BoundedTable, LiveRing

_VIEWER_LIMIT = 400


def range_bearing(fix, lat, lon) -> tuple[float, str]:
    start, end = math.radians(fix.lat), math.radians(lat)
    delta = math.radians(lon - fix.lon)
    east = math.cos(end) * math.sin(delta)
    north = math.cos(start) * math.sin(end) - math.sin(start) * math.cos(end) * math.cos(delta)
    dot = math.sin(start) * math.sin(end) + math.cos(start) * math.cos(end) * math.cos(delta)
    km = 6371.0088 * math.atan2(math.hypot(east, north), dot)
    sector = math.floor(math.atan2(east, north) * 4 / math.pi + 0.5)
    return km, ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[sector % 8]


def _value(value, parse=codec.number, default=None):
    if value is not None:
        try:
            return parse(value)
        except ValueError:
            pass
    return default


def _label(value, pattern):
    if isinstance(value, str) and re.fullmatch(pattern, value.strip()):
        return value.strip()
    return ""


def _extreme(previous, point, nearer):
    if previous is None:
        return point
    if point is None or point.distance_km is None:
        return previous
    if previous.distance_km is None:
        return point
    if nearer and point.distance_km < previous.distance_km:
        return point
    if not nearer and point.distance_km > previous.distance_km:
        return point
    return previous


class AircraftTracker:
    def __init__(self, *, drive=False):
        self._drive = drive
        capacity = 1 << 24 if drive else _VIEWER_LIMIT
        self._tracks = BoundedTable(capacity, lambda row: (row["aircraft"].last_seen, row["seq"]))
        self.seq = 0
        self._decoder = 0
        self.last_added: AircraftPoint | None = None

    def new_decoder(self):
        self._decoder += 1

    @property
    def dropped(self) -> int:
        return self._tracks.retired

    def snapshot(self) -> list[Aircraft]:
        return [row["aircraft"] for row in self._tracks.rows()]

    def changes(self, cursor: int) -> list[tuple[int, Aircraft]]:
        return sorted((row["seq"], row["aircraft"]) for row in self._tracks.rows()
                      if row["seq"] > cursor)

    def get(self, icao) -> Aircraft | None:
        row = self._tracks.get(icao.upper())
        return row["aircraft"] if row else None

    def route(self, icao) -> list[AircraftPoint]:
        row = self._tracks.get(icao.upper())
        return row["route"].items() if row and row["route"] else []

    def _position(self, report, at, fix, previous):
        lat = _value(report.get("lat"), codec.latitude)
        lon = _value(report.get("lon"), codec.longitude)
        if lat is None or lon is None or max(abs(lat), abs(lon)) <= 0.000001:
            return None
        gap = False
        if previous:
            elapsed = at - previous.time_utc
            if elapsed <= 0 or (elapsed < 0.3 and lat == previous.lat and lon == previous.lon):
                return None
            gap = elapsed > 60
        km = None
        if fix and fix.lat is not None and fix.lon is not None:
            km, _ = range_bearing(fix, lat, lon)
            if self._drive and km > 600:
                return None
        return lat, lon, km, gap

    def update(self, report, *, now=None, source="external", fix=None, since=0.0) -> Aircraft | None:
        self.last_added = None
        if not isinstance(report, dict) or source not in ("external", "readsb", "dump1090", "rtl_adsb"):
            return None
        address = report.get("hex")
        if not isinstance(address, str) or not re.fullmatch("[a-fA-F0-9]{6}", address):
            return None
        now = time.time() if now is None else _value(now, codec.epoch)
        seen = _value(report.get("seen"), codec.nonnegative, 0)
        if now is None or now - seen < since:
            return None
        heard = now - seen
        icao = address.upper()
        row = self._tracks.get(icao) or {}
        old = row.get("aircraft")
        if old and heard < old.last_seen:
            return None
        if not old and not self._drive and self._tracks.stats()["count"] == _VIEWER_LIMIT:
            if heard < min(item.last_seen for item in self.snapshot()):
                return None

        count = _value(report.get("messages"), codec.integer)
        prior = row.get("counter")
        expired = old and not self._drive and heard - old.last_seen > 300
        restarted = old and (row["decoder"] != self._decoder or old.source != source or (
            count is not None and prior is not None and count < prior))
        current = old if not (expired or restarted) else None
        unchanged_raw_counter = source == "rtl_adsb" and count is not None and count == prior
        if current and unchanged_raw_counter:
            return None
        messages = old.messages if old and not expired else 0
        if count is None:
            messages += int(not old or heard > old.last_seen)
        else:
            messages += count - (prior if current and prior is not None else 0)
        messages = min(messages, 2**63 - 1)

        callsign = _label(report.get("flight"), "[A-Z0-9 ]{1,8}") or (current.callsign if current else "")
        squawk = _label(report.get("squawk"), "[0-7]{4}") or (current.squawk if current else None)
        category = _label(report.get("category"), "[A-D][1-7]") or (old.category if old else "")
        strength = _value(report.get("rssi"))
        strongest = old.rssi_strongest if old else None
        weakest = old.rssi_weakest if old else None
        if strength is not None:
            strongest = strength if strongest is None else max(strength, strongest)
            weakest = strength if weakest is None else min(strength, weakest)

        baro = _value(report.get("alt_baro"), default=current.alt_baro_ft if current else None)
        speed = _value(report.get("gs"), codec.nonnegative, current.gs_kt if current else None)
        if not self._drive or "alt_baro" not in report:
            baro = _value(report.get("altitude"), default=baro)
        if self._drive and report.get("alt_baro", report.get("altitude")) == "ground":
            baro = None
        if not self._drive or "gs" not in report:
            speed = _value(report.get("speed"), codec.nonnegative, speed)
        airspeed = _value(report.get("tas"), codec.nonnegative)
        if airspeed is None:
            airspeed = _value(report.get("ias"), codec.nonnegative,
                              current.airspeed_kt if current else None)
        geom = _value(report.get("alt_geom"))
        delta = _value(report.get("geom_delta"))
        if geom is None and baro is not None and delta is not None:
            geom = _value(baro + delta)
        if geom is None and current:
            geom = current.alt_geom_ft
        track = _value(report.get("track"), codec.heading, current.track_deg if current else None)
        heading = _value(report.get("mag_heading"), codec.heading, current.mag_heading_deg if current else None)
        rate = _value(report.get("baro_rate"), default=_value(report.get("geom_rate")))
        if rate is None and current:
            rate = current.vert_rate_fpm

        at = now - _value(report.get("seen_pos"), codec.nonnegative, seen)
        previous = row.get("latest")
        position = self._position(report, at, fix, previous) if at >= since else None
        if position:
            lat, lon, km, gap = position
            self.last_added = AircraftPoint(
                time_utc=at, lat=lat, lon=lon, alt_ft=baro if baro is not None else geom,
                gs_kt=speed, track_deg=track, vert_rate_fpm=rate, squawk=squawk, rssi=strength,
                distance_km=km, gap_before=gap,
            )
        point = self.last_added
        latest = point or previous
        placements = old.placements if old and old.placements is not None else 0
        if point is not None:
            placements += 1
        aircraft = Aircraft(
            icao=icao, callsign=callsign, squawk=squawk, category=category,
            first_seen=old.first_seen if old else heard, last_seen=heard, messages=messages,
            rssi_strongest=strongest, rssi_weakest=weakest, alt_baro_ft=baro, alt_geom_ft=geom,
            gs_kt=speed, track_deg=track, mag_heading_deg=heading, vert_rate_fpm=rate,
            lat=latest.lat if latest else None, lon=latest.lon if latest else None,
            pos_time=latest.time_utc if latest else None, position_valid=latest is not None,
            source=source, closest=_extreme(old.closest if old else None, point, True),
            furthest=_extreme(old.furthest if old else None, point, False),
            airspeed_kt=airspeed, placements=placements,
        )
        if aircraft == old:
            return None
        route = row.get("route")
        if point and not self._drive:
            route = route or LiveRing(2000)
            route.add(point)
        self.seq += 1
        self._tracks.put(icao, dict(aircraft=aircraft, latest=latest, counter=count, decoder=self._decoder,
                                    route=route, seq=self.seq))
        return aircraft
