"""Aircraft summaries and route points."""

from dataclasses import dataclass

from .codec import (
    Record, boolean, checked, choice, epoch, heading, integer, latitude,
    longitude, nonnegative, number, optional, pattern, text,
)

_squawk = optional(pattern(r"[0-7]{4}|"))


@dataclass(frozen=True)
class AircraftPoint(Record):
    time_utc: float = checked(epoch)
    lat: float = checked(latitude)
    lon: float = checked(longitude)
    alt_ft: float | None = checked(optional(number))
    gs_kt: float | None = checked(optional(nonnegative))
    track_deg: float | None = checked(optional(heading))
    vert_rate_fpm: float | None = checked(optional(number))
    squawk: str | None = checked(_squawk)
    rssi: float | None = checked(optional(number))
    distance_km: float | None = checked(optional(nonnegative))
    gap_before: bool = checked(boolean)


@dataclass(frozen=True)
class Aircraft(Record):
    icao: str = checked(pattern(r"[0-9A-F]{6}"))
    callsign: str = checked(text)
    squawk: str | None = checked(_squawk)
    category: str = checked(text)
    first_seen: float = checked(epoch)
    last_seen: float = checked(epoch)
    messages: int = checked(integer)
    rssi_strongest: float | None = checked(optional(number))
    rssi_weakest: float | None = checked(optional(number))
    alt_baro_ft: float | None = checked(optional(number))
    alt_geom_ft: float | None = checked(optional(number))
    gs_kt: float | None = checked(optional(nonnegative))
    track_deg: float | None = checked(optional(heading))
    mag_heading_deg: float | None = checked(optional(heading))
    vert_rate_fpm: float | None = checked(optional(number))
    lat: float | None = checked(optional(latitude))
    lon: float | None = checked(optional(longitude))
    pos_time: float | None = checked(optional(epoch))
    position_valid: bool = checked(boolean)
    source: str = checked(choice("readsb", "dump1090", "external", "rtl_adsb", "import"))
    closest: AircraftPoint | None = checked(optional(AircraftPoint.from_json))
    furthest: AircraftPoint | None = checked(optional(AircraftPoint.from_json))
    airspeed_kt: float | None = checked(optional(nonnegative), default=None)
    placements: int | None = checked(optional(integer), default=None)
