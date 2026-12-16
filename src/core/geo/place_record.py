"""Private Place v1 records derived from authorized source rows.

The resolver supplies opaque references and a fresh key per user and document.
It keeps raw clocks, original units and source identifiers. The JSON here is
for local round trips. Apply the audience's projection before disclosure.
"""

from collections.abc import Mapping
from dataclasses import InitVar, asdict, dataclass, field, fields
import hmac
import json
from types import MappingProxyType
from typing import Self

from ..field.codec import (
    Record, boolean, checked, choice, heading, integer, latitude, longitude,
    nonnegative, note, number, optional, pattern, sequence,
)
from ..toolkit.survey_log import PacketLocator


_ref = pattern(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,127}")
_utc = optional(lambda v: number(v, 0, 253402300799999))
_MAX_VERTICES = 100_000


def _read(cls, value):
    if type(value) is cls:
        return value
    if not isinstance(value, dict):
        raise ValueError("Expected a record")
    try:
        return cls(**value)
    except TypeError:
        raise ValueError("Missing or unexpected field") from None


class _Fields(Record):
    """Apply the field codecs to direct construction as well as JSON input."""

    def __post_init__(self):
        for spec in fields(self):
            parsed = spec.metadata["parse"](getattr(self, spec.name))
            object.__setattr__(self, spec.name, parsed)

    @classmethod
    def from_json(cls, value: dict) -> Self:
        return _read(cls, value)


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class Source(_Fields):
    family: str = checked(_ref)
    revision: str = checked(_ref)
    stream: str = checked(_ref)
    ordinal: int = checked(integer)
    device: str | None = checked(optional(_ref), default=None)
    receiver: str | None = checked(optional(_ref), default=None)
    via: str | None = checked(optional(_ref), default=None)
    file: str | None = checked(optional(_ref), default=None)


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class Links(_Fields):
    session: str | None = checked(optional(_ref), default=None)
    run: str | None = checked(optional(_ref), default=None)
    subject: str | None = checked(optional(_ref), default=None)
    packet: PacketLocator | None = checked(optional(lambda v: _read(PacketLocator, v)), default=None)
    contributors: tuple[str, ...] = checked(sequence(_ref, 1024), default=())
    query: str | None = checked(optional(_ref), default=None)
    policy: str | None = checked(optional(_ref), default=None)

    def __post_init__(self):
        _Fields.__post_init__(self)
        if self.packet is not None:
            _ref(self.packet.capture)
        if self.policy is not None and len(set(self.contributors)) < 2:
            raise ValueError("A derived join needs both source records")

    def to_json(self) -> dict:
        row = Record.to_json(self)
        if self.packet is not None:
            row["packet"] = asdict(self.packet)
        return row


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class Clock(_Fields):
    basis: str = checked(choice("gps", "host", "imported_utc", "local_offset", "uptime", "unknown"))
    observedUtcMs: float | None = checked(_utc, default=None)
    receivedUtcMs: float | None = checked(_utc, default=None)
    offsetMs: float | None = checked(optional(number), default=None)
    uncertaintyMs: float | None = checked(optional(nonnegative), default=None)
    segment: str | None = checked(optional(_ref), default=None)
    gapBefore: bool = checked(boolean, default=False)
    clockRun: str | None = checked(optional(_ref), default=None)
    breakReason: str | None = checked(optional(_ref), default=None)
    uptimeMs: float | None = checked(optional(nonnegative), default=None)
    validFromUtcMs: float | None = checked(_utc, default=None)
    validToUtcMs: float | None = checked(_utc, default=None)

    def __post_init__(self):
        _Fields.__post_init__(self)
        if self.basis in ("uptime", "unknown") and self.observedUtcMs is not None:
            raise ValueError("No UTC observation on this clock")
        if self.basis == "local_offset" and self.offsetMs is None:
            raise ValueError("Missing declared offset")
        if self.validFromUtcMs is not None and self.validToUtcMs is not None:
            if self.validToUtcMs < self.validFromUtcMs:
                raise ValueError("Reversed validity interval")


_PARTS = {"MultiPoint": "Point", "LineString": "Point", "MultiLineString": "LineString",
          "Polygon": "Ring", "MultiPolygon": "Polygon", "Ring": "Point"}


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class Geometry(Record):
    type: str
    coordinates: tuple
    crs: InitVar[str] = "WGS84"

    @classmethod
    def point(cls, *, lat: float, lon: float) -> Self:
        return cls(type="Point", coordinates=(lon, lat))

    @classmethod
    def from_json(cls, value: dict) -> Self:
        return _read(cls, value)

    def __post_init__(self, crs):
        choice("WGS84", "CRS84", "EPSG:4326")(crs)
        choice("Point", "MultiPoint", "LineString", "MultiLineString", "Polygon",
               "MultiPolygon")(self.type)
        remaining = _MAX_VERTICES

        def read(kind, items):
            nonlocal remaining
            if not isinstance(items, (tuple, list)) or not items:
                raise ValueError("Empty or missing coordinates")
            if kind == "Point":
                if len(items) != 2 or remaining == 0:
                    raise ValueError("Invalid point dimension or vertex limit exceeded")
                remaining -= 1
                return longitude(items[0]), latitude(items[1])
            if len(items) > remaining:
                raise ValueError("Too many vertices")
            parts = tuple(read(_PARTS[kind], part) for part in items)
            if kind == "LineString" and len(parts) < 2:
                raise ValueError("Incomplete line")
            if kind == "Ring" and (len(parts) < 4 or parts[0] != parts[-1]):
                raise ValueError("Incomplete polygon ring")
            return parts

        object.__setattr__(self, "coordinates", read(self.type, self.coordinates))

    def check_source(self, family: str) -> None:
        if family not in ("nmea", "wardrive", "remote_id"):
            return

        def missing(kind, coordinates):
            if kind == "Point":
                return 0 in coordinates if family == "remote_id" else coordinates == (0, 0)
            return any(missing(_PARTS[kind], part) for part in coordinates)

        if missing(self.type, self.coordinates):
            raise ValueError("Source reported no position")


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class Position(_Fields):
    role: str = checked(choice("receiver", "reported_subject", "reference", "planned",
                               "aggregate", "approximate_endpoint"))
    state: str = checked(choice("placed", "no_fix", "no_position", "future_fix", "gap", "stale",
                                "untrusted", "poor_accuracy", "invalid", "unsupported", "withheld"))
    geometry: Geometry | None = checked(optional(Geometry.from_json), default=None)
    method: str = checked(_ref, default="unknown")
    fixUtcMs: float | None = checked(_utc, default=None)
    ageMs: float | None = checked(optional(nonnegative), default=None)
    quality: str | None = checked(optional(choice("none", "2d", "3d", "dgps")), default=None)
    sure: bool | None = checked(optional(boolean), default=None)
    accuracyM: float | None = checked(optional(nonnegative), default=None)
    errorBasis: str | None = checked(optional(choice("reported", "estimated", "precision_cell",
                                                    "unknown")), default=None)
    hdop: float | None = checked(optional(nonnegative), default=None)
    satellites: int | None = checked(optional(integer), default=None)
    altM: float | None = checked(optional(number), default=None)
    datum: str | None = checked(optional(choice("msl", "ellipsoid", "barometric", "unknown")),
                                default=None)

    def __post_init__(self):
        _Fields.__post_init__(self)
        if (self.state == "placed") != (self.geometry is not None):
            raise ValueError("Only placed rows have geometry")
        if self.state == "withheld" and self.altM is not None:
            raise ValueError("Withheld position has altitude")
        if self.errorBasis == "estimated" and self.method == "unknown":
            raise ValueError("Estimated error needs a method")
        if self.accuracyM is not None and self.errorBasis is None:
            raise ValueError("Missing error basis")


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class Handling(_Fields):
    scope: str = checked(_ref)
    credit: str | None = checked(optional(note), default=None)
    withheld: tuple[str, ...] = checked(sequence(_ref, 128), default=())


_RADIO = dict(channel=integer, frequencyMHz=nonnegative, signal=number, unit=_ref,
              estimated=boolean, band=_ref, addressType=_ref)
_SEEN = {
    "wifi": _RADIO, "ble": _RADIO, "bt": _RADIO, "radio": _RADIO,
    "track": dict(speedMps=nonnegative, course=heading),
    "aircraft": dict(altM=number, course=heading, speedMps=nonnegative, snapshotOnly=boolean),
    "mesh": dict(reportUtcMs=_utc, network=_ref, mqtt=boolean, precisionBits=integer),
    "alert": dict(confidence=number),
    "coverage": dict(scale=_ref, dwellMs=nonnegative, channel=integer),
    "reference": dict(featureVersion=_ref),
    "planned": {}, "endpoint": {}, "event": {},
}


def _seen(value) -> Mapping:
    if not isinstance(value, Mapping):
        raise ValueError("Expected observation fields")
    kind = _ref(value.get("kind"))
    if kind not in _SEEN:
        raise ValueError("Unknown observation kind")
    schema = _SEEN[kind]
    if value.keys() - schema.keys() - {"kind", "count"}:
        raise ValueError("Unexpected observation field")
    result = {"kind": kind}
    if "count" in value:
        result["count"] = integer(value["count"], 1)
    for key, parse in schema.items():
        if key in value:
            result[key] = optional(parse)(value[key])
    if result.get("signal") is not None and not result.get("unit"):
        raise ValueError("Missing signal measurement")
    return MappingProxyType(result)


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class Place:
    scope_key: InitVar[bytes]
    event: str
    source: Source
    links: Links
    time: Clock
    position: Position
    seen: Mapping = field(hash=False)
    handling: Handling
    id: str = field(init=False)
    version: int = field(init=False, default=1)

    def __post_init__(self, scope_key: bytes):
        if type(scope_key) is not bytes or not scope_key:
            raise ValueError("Missing document key")
        _ref(self.event)
        for name, cls in (("source", Source), ("links", Links), ("time", Clock),
                          ("position", Position), ("handling", Handling)):
            object.__setattr__(self, name, _read(cls, getattr(self, name)))
        object.__setattr__(self, "seen", _seen(self.seen))
        pos = self.position
        geometry = pos.geometry
        if pos.role == "planned" and self.time.observedUtcMs is not None:
            raise ValueError("A plan has no observed time")
        if pos.state == "withheld" and self.seen.get("altM") is not None:
            raise ValueError("Withheld position has altitude")
        if geometry is not None:
            location_fields = {"position", "geometry", "coordinates", "position.geometry",
                               "position.geometry.coordinates", "lat", "lon"}
            if location_fields.intersection(self.handling.withheld):
                raise ValueError("Geometry is withheld")
            if geometry.type != "Point" and not (self.links.contributors or self.links.query):
                raise ValueError("Missing shape evidence")
            geometry.check_source(self.source.family)
        identity = ["place", self.version, self.source.to_json(), self.event, pos.role]
        payload = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        object.__setattr__(self, "id", hmac.digest(scope_key, payload, "sha256").hex())

    def to_json(self) -> dict:
        return {"version": self.version, "id": self.id, "event": self.event,
                "source": self.source.to_json(), "links": self.links.to_json(),
                "time": self.time.to_json(), "position": self.position.to_json(),
                "seen": dict(self.seen), "handling": self.handling.to_json()}

    @classmethod
    def from_json(cls, value: dict, *, scope_key: bytes) -> Self:
        if not isinstance(value, dict) or value.keys() != {f.name for f in fields(cls)}:
            raise ValueError("Invalid place fields")
        integer(value["version"], 1, 1)
        place = cls(scope_key=scope_key, **{f.name: value[f.name] for f in fields(cls) if f.init})
        if place.id != value["id"]:
            raise ValueError("Place identity mismatch")
        return place
