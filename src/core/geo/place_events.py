"""Private historical rows for the map. Project each Place before disclosure.

The resolver supplies original ordinals, opaque links, the current ignore
decision and any evidence of staleness. It retains labels and raw tags.
"""

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from functools import cache
import hmac
import json

from ..alerts.categories import load_categories
from ..alerts.classify import GRADES
from ..field import codec
from ..field.alert import Alert
from ..flock import CameraDetection
from ..flock_osm import OSM_DETECTION_METHOD
from ..tail_detect import TailHit
from .place_record import Clock, Geometry, Handling, Links, Place, Position, Source


_OSM_CREDIT = "© OpenStreetMap contributors (ODbL 1.0) https://www.openstreetmap.org/copyright"
_LOCATION = {"geometry", "coordinates", "position", "lat", "lon", "latitude", "longitude",
             "receiver", "reference", "operator"}


@cache
def _categories():
    return frozenset(row["key"] for row in load_categories())


@dataclass(frozen=True, slots=True, repr=False)
class EventRow:
    place: Place
    category: str | None = None
    persistence: float | None = None
    element_id: int | None = None
    snapshot: date | None = None


def _sighting_ms(value):
    # The local writer records UTC to whole seconds. The peak fix has only a time of day.
    if value == "":
        return None
    try:
        stamp = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        raise ValueError("Invalid local sighting time") from None
    return stamp.replace(tzinfo=UTC).timestamp() * 1000


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class EventSource:
    """One authorized record. A stale fix differs from an old, valid observation."""

    scope_key: bytes
    source: Source
    ignored: bool
    stale: bool = False
    links: Links = Links()
    handling: Handling = Handling(scope="local")

    def __post_init__(self):
        codec.boolean(self.ignored)
        codec.boolean(self.stale)
        if self.handling.credit is not None:
            raise ValueError("Camera attribution belongs to the reviewed extract")

    def _place(self, role, method, clock, seen, *, lat=None, lon=None, state=None, credit=None):
        handling = self.handling
        if credit is not None:
            handling = replace(handling, credit=credit)
        geometry = None
        if handling.withheld:
            state = "withheld"
        elif self.stale:
            state = "stale"
        elif state is None:
            if lat is None and lon is None:
                state = "no_position"
            else:
                try:
                    geometry = Geometry.point(lat=lat, lon=lon)
                    state = "placed"
                except ValueError:
                    state = "invalid"
        identity = json.dumps([self.source.to_json(), method], sort_keys=True).encode()
        event = hmac.digest(self.scope_key, identity, "sha256").hex()
        return Place(scope_key=self.scope_key, source=self.source, links=self.links, event=event,
                     time=clock, position=Position(role=role, state=state, method=method,
                                                   geometry=geometry),
                     seen=seen, handling=handling)

    def _excluded(self):
        return self.ignored or any(key.split(".", 1)[0] not in _LOCATION
                                   for key in self.handling.withheld)

    def alert(self, record: Alert | dict) -> EventRow | None:
        """Use only the receiver stored with the event, including for camera alerts."""
        if self._excluded():
            return None
        alert = Alert.from_json(record.to_json() if isinstance(record, Alert) else record)
        receiver = alert.receiver or {}
        clock = Clock(basis="imported_utc", observedUtcMs=alert.time_utc * 1000,
                      validFromUtcMs=alert.first_seen * 1000, validToUtcMs=alert.last_seen * 1000)
        seen = dict(kind="alert", count=alert.count, confidence=GRADES[alert.confidence])
        place = self._place("receiver", "saved_alert", clock, seen,
                            lat=receiver.get("lat"), lon=receiver.get("lon"))
        return EventRow(place, category=alert.category if alert.category in _categories() else None)

    def recurrence(self, hit: TailHit, *, start_ms=None, end_ms=None) -> EventRow | None:
        """Only the resolver can supply the saved window bounds. Counts cannot date a hit."""
        if self._excluded():
            return None
        if (start_ms is None) != (end_ms is None):
            raise ValueError("Incomplete recurrence interval")
        clock = Clock(basis="unknown" if start_ms is None else "imported_utc",
                      validFromUtcMs=start_ms, validToUtcMs=end_ms)
        seen = dict(kind="event", count=hit.windows)
        place = self._place("aggregate", "repeat_windows", clock, seen)
        return EventRow(place, persistence=codec.number(hit.persistence, 0, 1))

    def local_sighting(self, sighting: CameraDetection) -> EventRow | None:
        """The strongest signal marks a receiver sample within the saved interval."""
        if self._excluded():
            return None
        if (sighting.mac.strip().casefold().startswith("osm:") or
                sighting.detection_method.strip().casefold() == OSM_DETECTION_METHOD):
            raise ValueError("Community features require a reviewed source")
        first = _sighting_ms(sighting.first_seen)
        last = _sighting_ms(sighting.last_seen)
        clock = Clock(basis="unknown" if first is None and last is None else "imported_utc",
                      validFromUtcMs=first, validToUtcMs=last)
        signal = codec.rssi(sighting.rssi) or None
        seen = dict(kind="radio", signal=signal, unit="dBm" if signal is not None else None,
                    channel=codec.integer(sighting.channel) or None,
                    frequencyMHz=codec.integer(sighting.frequency) or None)
        if codec.integer(sighting.count):
            seen["count"] = sighting.count
        state = "no_fix" if (sighting.lat, sighting.lon) == (0, 0) else None
        place = self._place("receiver", "unverified_strongest", clock, seen,
                            lat=sighting.lat, lon=sighting.lon, state=state)
        return EventRow(place)

    def community_camera(self, node: dict, *, reviewed_revision: str,
                         snapshot: date) -> EventRow | None:
        """Read a node from a reviewed OSM snapshot. Its date is not an observation."""
        if self._excluded():
            return None
        if reviewed_revision != self.source.revision or type(snapshot) is not date:
            raise ValueError("Expected the reviewed camera snapshot")
        if not isinstance(node, dict) or node.get("type") != "node":
            raise ValueError("Expected a community node")
        element_id = codec.integer(node.get("id"), 1)
        version = codec.integer(node.get("version"), 1)
        tags = node.get("tags")
        known = (isinstance(tags, dict) and tags.get("man_made") == "surveillance"
                 and tags.get("surveillance:type") == "ALPR"
                 and node.get("visible", True) is True
                 and not any(tags.get(key) == "yes" for key in ("disused", "removed", "abandoned")))
        seen = dict(kind="reference", featureVersion=str(version))
        credit = f"{_OSM_CREDIT} · {snapshot.isoformat()}"
        place = self._place("reference", "osm_node", Clock(basis="unknown"), seen,
                            lat=node.get("lat"), lon=node.get("lon"), credit=credit,
                            state=None if known else "unsupported")
        return EventRow(place, category="alpr" if known else None,
                        element_id=element_id, snapshot=snapshot)
