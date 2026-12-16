"""Server projections of a single authorized map selection.

The host supplies fresh access on each call and closes the projection on lock,
sign-out, detach or close. Replace it when the selection, source rights, ignore
rules or revision change. Only the result of project() belongs on the wire.
"""

import hmac
import secrets
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from threading import Lock
from time import monotonic

from ..toolkit.coverage_grid import CoverageSample, build_grid
from .place_record import Place

_EXACT = ("revealed", "private_file", "private_picture")
_DENIED = "This map view is unavailable. Return to the map and check access."
_SUMMARY = "Small groups and private details are hidden. Repeated exports can reveal a route."


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class MapAccess:
    """Authenticated workspace evidence, never request fields."""

    user: str
    session: str
    document: str
    revision: int
    audience: str
    role: str
    local: bool


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class CoverageReview:
    """Server review of this selection, including home and journey end zones.

    Bands are keyed by approved sample ID. Each links.session must identify an
    independent visit. Zones use south, west, north, east in degrees.
    """

    bands: Mapping[str, str]
    protected_zones: tuple[tuple[float, float, float, float], ...]
    identifying: bool

    def permits(self, ring: list) -> bool:
        (west, south), _, (east, north), *_ = ring
        for s, w, n, e in self.protected_zones:
            if not (-90 <= s <= n <= 90 and -180 <= w <= 180 and -180 <= e <= 180):
                return False
            if south > n or north < s:
                continue
            if w > e:
                e += 360
            if any(west + shift <= e and east + shift >= w for shift in (-360, 0, 360)):
                return False
        return True


def _coverage(rows: list[Place], review: CoverageReview) -> list[dict]:
    if review.identifying is not False:
        return []
    bands = defaultdict(list)
    for p in rows:
        band = review.bands.get(p.id)
        point = p.position.geometry
        channel, scale = p.seen.get("channel"), p.seen.get("scale")
        if (not band or p.seen["kind"] != "coverage" or p.position.role != "receiver"
                or not point or point.type != "Point" or not p.links.session
                or p.source.family not in ("survey", "spectrum") or p.time.observedUtcMs is None
                or not channel or scale not in ("dBm", "dBFS")):
            continue
        lon, lat = point.coordinates
        bands[band].append(CoverageSample(p.links.session, p.source.family,
                                         p.time.observedUtcMs / 1000, lat, lon,
                                         channel, scale, signal=None))
    cells = []
    for samples in bands.values():
        grid = build_grid(tuple(samples), resolution_deg=0.1)
        for feature in grid.geojson(min_visits=2, min_samples=2)["features"]:
            geometry = feature["geometry"]
            if review.permits(geometry["coordinates"][0]):
                props = feature["properties"]
                cells.append(dict(geometry=geometry, visits=props["visits"],
                                  samples=props["samples"]))
    return cells


def _allowed(p: Place, excluded: frozenset[str], credits: frozenset[str]) -> bool:
    if p.handling.scope not in ("local", "shared"):
        return False
    credit = p.handling.credit
    if credit is not None and (not credit.strip() or credit not in credits):
        return False
    # A withheld location can still explain a missing point. Other unknown
    # restrictions cannot safely be interpreted as permission for sibling fields.
    if p.handling.withheld and not (
        p.position.state == "withheld" and set(p.handling.withheld) <= {"geometry", "operator"}
    ):
        return False
    return excluded.isdisjoint((
        p.id, p.event, p.links.subject, p.links.session, p.links.run,
        p.source.device, p.source.receiver, p.source.via, p.source.file,
        p.links.packet.capture if p.links.packet else None,
    ))


def _rows(places: Iterable[Place], excluded: frozenset[str],
          credits: frozenset[str]) -> tuple[Place, ...]:
    unique = {}
    blocked = set()
    for p in places:
        if unique.setdefault(p.id, p) != p or not _allowed(p, excluded, credits):
            blocked.add(p.id)
    # A query, unlike an explicit contributor list, cannot prove which rows it used.
    restricted = bool(excluded or blocked) or any(
        p.position.state == "withheld" for p in unique.values()
    )
    allowed = [p for p in unique.values() if p.id not in blocked
               and not (restricted and p.links.query)]
    roots = {p.id for p in allowed if not p.links.contributors and p.position.state != "withheld"}
    return tuple(p for p in allowed if roots.issuperset(p.links.contributors))


def _credits(rows: Iterable[Place]) -> list[str]:
    return sorted({p.handling.credit for p in rows if p.handling.credit})


@dataclass(frozen=True, slots=True)
class _Reveal:
    context: str
    expires: float


class MapProjection:
    """One document's aliases and short-lived permission for a private view.

    The resolver supplies reviewed public credit strings and excluded references.
    Local sources stay private. Only sources explicitly marked shared contribute
    to screen-safe counts, pictures and files.
    """

    def __init__(self, access: MapAccess, places: Iterable[Place], *,
                 excluded: Iterable[str] = (), credits: Iterable[str] = (),
                 coverage: CoverageReview | None = None, clock: Callable[[], float] = monotonic):
        if not (access.user and access.session and access.document and access.audience
                and access.role in ("operator", "viewer")):
            raise PermissionError(_DENIED)
        self._access = access
        self._rows = _rows(places, frozenset(excluded), frozenset(credits))
        self._key = secrets.token_bytes(32)
        self._coverage = replace(coverage, bands=dict(coverage.bands)) if coverage else None
        self._clock = clock
        self._lock = Lock()
        self._closed = False
        self._grant: _Reveal | None = None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._grant = None

    def _check(self, access: MapAccess, context: str) -> None:
        if (self._closed or access != self._access
                or context not in ("masked", "remote", "file", "picture", *_EXACT)
                or context != "remote" and (access.role != "operator" or access.local is not True)):
            self._grant = None
            raise PermissionError(_DENIED)

    def reveal(self, access: MapAccess, *, confirmed: bool, context: str = "revealed") -> None:
        """Call only after the host confirms this selection for this purpose."""
        with self._lock:
            self._check(access, context)
            self._grant = None
            if confirmed is not True or context not in _EXACT:
                raise PermissionError(_DENIED)
            self._grant = _Reveal(context, self._clock() + 60)

    def project(self, access: MapAccess, context: str = "masked") -> dict:
        """Return fresh JSON fields, with no raw fallback on a stale or denied view."""
        with self._lock:
            self._check(access, context)
            if context not in _EXACT:
                self._grant = None
            grant = self._grant
            if context in _EXACT and (
                not grant or grant.context != context or not self._clock() < grant.expires
            ):
                self._grant = None
                raise PermissionError(_DENIED)

        if context in ("remote", "picture", "file"):
            result = self._summary(context)
        else:
            result = dict(context=context, count=len(self._rows), credits=_credits(self._rows),
                          rows=[self._detail(p, context) for p in self._rows],
                          warning="Private session. Revealing locations may identify a journey.")

        with self._lock:
            self._check(access, context)
            if grant is not None:
                if self._grant is not grant or not self._clock() < grant.expires:
                    raise PermissionError(_DENIED)
                if context != "revealed":
                    self._grant = None
        return result

    def _summary(self, context: str) -> dict:
        rows = [p for p in self._rows if p.handling.scope == "shared"
                and not p.links.contributors and p.position.state != "withheld"]
        if len({p.event for p in rows}) < 2:
            rows = []
        result = dict(context=context, count=len(rows), warning=_SUMMARY, credits=_credits(rows))
        if context != "remote" and self._coverage is not None:
            cells = _coverage(rows, self._coverage)
            if cells:
                result["cells"] = cells
        return result

    def _detail(self, p: Place, context: str) -> dict:
        row = dict(kind=p.seen["kind"], role=p.position.role, state=p.position.state)
        if context in ("masked", "revealed"):
            subject = p.links.subject or p.id
            row["id"] = hmac.digest(self._key, p.id.encode(), "sha256").hex()
            alias = hmac.digest(self._key, b"alias:" + subject.encode(), "sha256")
            row["alias"] = "Place " + alias.hex()[:12]
        if context != "masked" and p.position.state != "withheld":
            if p.position.geometry is not None:
                row["geometry"] = p.position.geometry.to_json()
            row["observedUtcMs"] = p.time.observedUtcMs
            row["receivedUtcMs"] = p.time.receivedUtcMs
            row["gapBefore"] = p.time.gapBefore
            row["accuracyM"] = p.position.accuracyM
            row["errorBasis"] = p.position.errorBasis
        return row
