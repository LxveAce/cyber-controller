"""Local navigation between a map selection and an existing workspace record.

The host keeps references in the private document and supplies a fresh index
of permitted relations on each use. Only Destination.to_json() goes to the
workspace. The host restores selection by handle, never by a displayed name.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from secrets import token_hex
from typing import Literal

from .place_privacy import MapAccess
from .place_record import Place


class Host(StrEnum):
    INVENTORY = "inventory"
    LIBRARY = "library"
    SURVEY = "survey"
    REPORTS = "reports"
    MESH = "mesh"
    EVIDENCE = "evidence"
    ALERTS = "alerts"


_ROUTES = {
    Host.INVENTORY: "/work/devices/inventory?pane=health",
    Host.LIBRARY: "/work/capture/library",
    Host.SURVEY: "/work/operate/survey",
    Host.REPORTS: "/work/reports/drive-report",
    Host.MESH: "/work/devices/mesh",
    Host.EVIDENCE: "/work/analyze/evidence",
    Host.ALERTS: "/work/devices/inventory?pane=alerts",
}


class Unavailable(StrEnum):
    ABSENT = "No linked record is available."
    STALE = "Source changed. Reopen the record."
    FORBIDDEN = "This view cannot open the linked record."
    UNPLACED = "The record has no mapped position."


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class PlaceLink:
    """One server-side relation pinned when the source was reviewed."""

    host: Host
    access: MapAccess
    place: Place
    handle: str = field(default_factory=lambda: token_hex(24), init=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class Destination:
    host: Host
    handle: str = field(repr=False)
    source_revision: str = field(repr=False)

    @property
    def href(self) -> str:
        return _ROUTES[self.host]

    def to_json(self) -> dict[str, str]:
        return {"host": self.host.value, "href": self.href, "handle": self.handle}


def _has_relation(host: Host, place: Place) -> bool:
    source, links = place.source, place.links
    match host:
        case Host.INVENTORY:
            return bool(source.device or source.receiver)
        case Host.LIBRARY | Host.REPORTS:
            return bool(links.session or links.run or source.file)
        case Host.SURVEY:
            return bool(links.run or links.session or links.query)
        case Host.MESH:
            return place.seen["kind"] == "mesh" and links.subject is not None
        case Host.EVIDENCE | Host.ALERTS:
            return bool(place.event)


def resolve_link(
    host: Host,
    link: PlaceLink | None,
    *,
    access: MapAccess,
    context: Literal["masked", "revealed"],
    authorized: Mapping[tuple[Host, str], Place],
) -> Destination | Unavailable:
    """Resolve against already open records allowed by the current projection.

    Index by (host, handle) only after checking target access, exclusions,
    credits and contributor rights. Omit expired or revoked entries. A matching
    event alone grants no access, even for an alert or evidence record.
    """
    if (context not in ("masked", "revealed") or access.local is not True
            or access.role != "operator" or type(access.revision) is not int
            or not (access.user and access.session and access.document and access.audience)):
        return Unavailable.FORBIDDEN
    if link is None:
        return Unavailable.ABSENT
    if not isinstance(host, Host) or link.host is not host:
        return Unavailable.FORBIDDEN
    if access != link.access:
        if replace(access, revision=link.access.revision) == link.access:
            return Unavailable.STALE
        return Unavailable.FORBIDDEN

    place = link.place
    if (place.handling.scope not in ("local", "shared") or place.handling.withheld
            or place.position.state == "withheld"):
        return Unavailable.FORBIDDEN
    if not _has_relation(host, place):
        return Unavailable.ABSENT
    if place.position.state != "placed":
        return Unavailable.UNPLACED

    current = authorized.get((host, link.handle))
    if current is None:
        return Unavailable.FORBIDDEN
    # A changed packet locator can keep the same place ID.
    if current != place:
        return Unavailable.STALE
    return Destination(host=host, handle=link.handle, source_revision=place.source.revision)
