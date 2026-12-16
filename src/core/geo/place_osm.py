"""Interactive standard streets for the workspace's reviewed map POST.

Keep one OsmClient for the app. Include Review.subject() in the start
handler's subjects. Only Places.grant can publish the callbacks. Places
checks login, consent, view order, visible XYZ membership and the remaining
request and byte allowances before handing over each key.
"""

import hashlib
import json
import re
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from email.utils import parsedate_to_datetime
from http.client import HTTPSConnection
from threading import Event, Lock
from urllib.request import parse_http_list

from src.version import __version__

from ..map_tiles import MAX_TILE_BYTES
from .place_privacy import MapAccess

_HOST = "tile.openstreetmap.org"
ENDPOINT = f"https://{_HOST}/{{z}}/{{x}}/{{y}}.png"
POLICY = "osm-standard-2026-12-16"
USER_AGENT = f"CyberController/{__version__} (+https://github.com/LxveAce/cyber-controller/issues)"
_ORIGIN = re.compile(r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::([1-9][0-9]{0,4}))?/")
_CACHE_BYTES = 64 << 20
_CACHE_FIELDS = ("cache-control", "expires", "etag", "last-modified", "vary")


class Unavailable(Exception):
    """No location, origin or upstream error may escape to the caller."""


class _Cancelled(Unavailable):
    """This view ended. A newer view may still use the grant."""


@dataclass(frozen=True, slots=True, repr=False)
class View:
    revision: int
    bounds: tuple[float, float, float, float]
    zoom: int
    action: str


@dataclass(frozen=True, slots=True, repr=False)
class Review:
    access: MapAccess
    origin: str
    initial: View
    navigate: bool
    ttl: int
    requests: int
    byte_limit: int
    per_second: int
    endpoint: str = ENDPOINT
    policy: str = POLICY

    def subject(self) -> str:
        data = json.dumps(asdict(self), sort_keys=True, allow_nan=False)
        return "osm-" + hashlib.sha256(data.encode()).hexdigest()


@dataclass(frozen=True, slots=True, repr=False)
class Live:
    """Trusted host state, resolved independently of the browser's batch."""

    access: MapAccess
    view: View
    policy: str
    outbound: bool
    foreground: bool
    locked: bool
    screen_safe: bool


def _allowed(review: Review, live: Live | None) -> bool:
    if (live is None or live.access != review.access or live.policy != POLICY
            or live.outbound is not True or live.foreground is not True
            or live.locked is not False or live.screen_safe is not False):
        return False
    view = live.view
    if (type(view.bounds) is not tuple or len(view.bounds) != 4
            or not all(type(n) in (int, float) and -180 <= n <= 180 for n in view.bounds)):
        return False
    west, south, east, north = view.bounds
    return (type(view.revision) is int and view.revision > 0
            and type(view.zoom) is int and 0 <= view.zoom <= 19
            and -85.05112878 <= south < north <= 85.05112878 and east - west not in (0, -360)
            and (view == review.initial and view.action == "select"
                 or review.navigate is True and view.revision > review.initial.revision
                 and view.action in ("pan", "zoom")))


def _date(value):
    try:
        stamp = parsedate_to_datetime(value)
        if stamp.tzinfo is not None:
            return stamp.timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return None


def _seconds(value: str):
    return int(value) if re.fullmatch(r"[0-9]{1,15}", value) else None


@dataclass(frozen=True, slots=True, repr=False)
class _Entry:
    data: bytes
    fields: dict[str, str]
    expires: float

    def validators(self):
        headers = {}
        tag = self.fields.get("etag", "")
        if re.fullmatch(r'(?:W/)?"[!#-~]*"', tag):
            headers["If-None-Match"] = tag
        modified = self.fields.get("last-modified", "")
        if _date(modified) is not None and modified.isprintable() and modified.isascii():
            headers["If-Modified-Since"] = modified
        return headers


def _entry(data, headers, old, now, wall, elapsed):
    # A 304 updates representation metadata, but Date and Age describe this exchange.
    fields = old.fields.copy() if old else {}
    for name in _CACHE_FIELDS:
        if name in headers:
            fields[name] = headers[name]
    if sum(map(len, fields.values())) > 4096:
        return None
    directives = {}
    for part in parse_http_list(fields.get("cache-control", "").lower()):
        name, _, value = part.strip().partition("=")
        name = name.strip()
        if name in directives and name == "max-age":
            return None
        value = value.strip()
        directives[name] = value[1:-1] if value.startswith('"') and value.endswith('"') else value
    vary = {name.strip().lower() for name in fields.get("vary", "").split(",")}
    if "no-store" in directives or vary - {"", "accept", "accept-encoding", "user-agent"}:
        return None
    date = _date(headers["date"]) if "date" in headers else wall
    age = _seconds(headers.get("age", "0"))
    lifetime = 0
    if "max-age" in directives:
        lifetime = _seconds(directives["max-age"]) or 0
    elif "expires" in fields and date is not None:
        lifetime = (_date(fields["expires"]) or 0) - date
    remaining = 0
    if "no-cache" not in directives and age is not None and date is not None:
        remaining = max(0, lifetime - max(wall - date, age + elapsed))
    return _Entry(data, fields, now + remaining)


class _Cache:
    """One person's transient responses in order of last use."""

    def __init__(self):
        self.entries = {}
        self.size = 0

    def store(self, key, entry):
        prior = self.entries.pop(key, None)
        if prior:
            self.size -= len(prior.data)
        if entry is None or len(entry.data) > _CACHE_BYTES:
            return
        while self.size + len(entry.data) > _CACHE_BYTES or len(self.entries) >= 4096:
            oldest = next(iter(self.entries))
            self.size -= len(self.entries.pop(oldest).data)
        self.entries[key] = entry
        self.size += len(entry.data)


def _png(response, limit, check):
    if (response.getheader("Content-Type", "").split(";")[0].strip().lower() != "image/png"
            or response.getheader("Content-Encoding", "identity").lower() != "identity"
            or response.getheader("Content-Range") is not None):
        raise Unavailable
    size = response.getheader("Content-Length")
    if size is not None and (not 0 < (_seconds(size) or 0) <= limit or response.chunked):
        raise Unavailable
    data = bytearray()
    while len(data) < limit:
        check()
        part = response.read1(min(16384, limit - len(data)))
        if not part:
            break
        data.extend(part)
    if (size is not None and len(data) != int(size)
            or size is None and len(data) == limit
            or not data.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + b"\0\0\1\0" * 2)
            or not data.endswith(b"\0\0\0\0IEND\xaeB\x60\x82")):
        raise Unavailable
    return bytes(data)


class OsmClient:
    """A private HTTP cache in app memory. No offline read or cache export."""

    def __init__(self, *, connection=HTTPSConnection, clock=time.monotonic,
                 wall=time.time, sleep=time.sleep):
        self._connection = connection
        self._clock = clock
        self._wall = wall
        self._sleep = sleep
        self._caches = defaultdict(_Cache)
        self._lock = Lock()
        self._next = self._blocked = 0

    def grant(self, places, call, review: Review, *, current: Callable[[], Live | None]):
        """Register with the one-use review gate. No connection opens here.

        current must check the person's enabled choice, outbound permission,
        disclosure and active local Map view on every call. Return None on
        revocation or loss of access. Use Places.revoke(user) on stop or lock.
        """
        origin = _ORIGIN.fullmatch(review.origin)
        access = review.access
        if (not origin or int(origin[1] or 80) > 65535
                or review.endpoint != ENDPOINT or review.policy != POLICY
                or access.local is not True or access.audience != "map/files"
                or access.role != "operator" or access != places.access(call.document_id)
                or review.subject() not in call.subjects
                or type(review.navigate) is not bool
                or type(review.ttl) is not int or not 1 <= review.ttl <= 300
                or type(review.per_second) is not int or not 1 <= review.per_second <= 10
                or self._clock() < self._blocked):
            raise Unavailable
        live = current()
        if not _allowed(review, live) or live.view != review.initial:
            raise Unavailable
        stopped = Event()

        def active(revision, bounds, zoom):
            if stopped.is_set():
                return False
            try:
                state = current()
                if _allowed(review, state):
                    view = state.view
                    return (view.revision, view.bounds, view.zoom) == (revision, bounds, zoom)
            except Exception:
                pass
            stopped.set()
            return False

        def tile(key, referer, permitted, allowance):
            def check():
                if stopped.is_set() or permitted() is not True:
                    raise _Cancelled

            if not referer or referer != review.origin:
                raise Unavailable
            # One in-flight request per app also serializes revalidation and throttling.
            with self._lock:
                check()
                try:
                    return self._tile(review, key, referer, allowance, check)
                except _Cancelled:
                    raise
                except Exception:
                    stopped.set()
                    raise Unavailable from None

        return places.grant(call, active=active, tile=tile, ttl=review.ttl,
                            requests=review.requests, byte_limit=review.byte_limit)

    def _tile(self, review, key, referer, allowance, check):
        z, x, y = key
        if (not all(type(v) is int for v in key) or not 0 <= z <= 19
                or not 0 <= x < 1 << z or not 0 <= y < 1 << z
                or not 0 < allowance <= MAX_TILE_BYTES or self._clock() < self._blocked):
            raise Unavailable
        cache = self._caches[review.access.user]
        old = cache.entries.get(key)
        if old and self._clock() < old.expires:
            if len(old.data) > allowance:
                raise Unavailable
            check()
            cache.store(key, old)
            return old.data
        headers = {"User-Agent": USER_AGENT, "Referer": referer,
                   "Accept": "image/png", "Accept-Encoding": "identity"}
        validators = old.validators() if old else {}
        delay = self._next - self._clock()
        if delay > 0:
            self._sleep(delay)
        check()
        connection = self._connection(_HOST, timeout=3)
        try:
            connection.connect()
            connection.auto_open = False
            check()
            started = self._clock()
            self._next = started + 1 / review.per_second
            connection.request("GET", f"/{z}/{x}/{y}.png", headers=headers | validators)
            with connection.getresponse() as response:
                if response.status not in (200, 304):
                    self._refused(response)
                    raise Unavailable
                check()
                fields = {name: value for name in (*_CACHE_FIELDS, "date", "age")
                          if (value := response.getheader(name)) is not None}
                if response.status == 304:
                    tag = validators.get("If-None-Match")
                    if (not validators or len(old.data) > allowance
                            or tag and fields.get("etag", tag) != tag):
                        raise Unavailable
                    data = old.data
                else:
                    old = None
                    data = _png(response, allowance, check)
        finally:
            connection.close()
        check()
        now = self._clock()
        cache.store(key, _entry(data, fields, old, now, self._wall(), now - started))
        return data

    def _refused(self, response):
        value = response.getheader("Retry-After", "")
        if value or response.status == 429:
            delay = _seconds(value)
            if delay is None:
                stamp = _date(value)
                delay = stamp - self._wall() if stamp is not None else 60
            self._blocked = self._clock() + max(1, delay)
