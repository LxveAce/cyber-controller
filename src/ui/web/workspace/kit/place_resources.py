"""Private map handles for workspace handlers. No resource GET starts a service."""

import hashlib
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from flask import Response, abort, g, request, send_file, session
from werkzeug.exceptions import HTTPException

from src.core.geo.place_links import Destination, resolve_link
from src.core.geo.place_privacy import MapAccess
from src.core.geo.place_vector import read_vector_tile
from src.core.map_tiles import image_mime, lonlat_to_tile_frac
from src.security.web_auth import csrf_valid

from .decisions import Decisions
from .registry import MAX_INTEGER, _unique_keys

ASSETS = {
    "place-gl.js": "text/javascript",
    "place-fallback.js": "text/javascript",
    "libre/maplibre-gl.mjs": "text/javascript",
    "libre/maplibre-gl-worker.mjs": "text/javascript",
    "libre/maplibre-gl.css": "text/css",
    "libre/LICENSE.txt": "text/plain",
    "streets.json": "application/json",
    "fonts/OFL.txt": "text/plain",
    **{f"fonts/Noto Sans Regular/{start}-{start + 255}.pbf": "application/x-protobuf"
       for start in (0, 256, 512, 768, 7680, 8192)},
}
MVT = "application/vnd.mapbox-vector-tile"
TILE_LIMIT = 1 << 20


class Reviews(Decisions):
    """Carry the door's accepted decision only into this request's handler."""

    def accepts(self, challenge, key):
        if not super().accepts(challenge, key):
            return False
        g.place_review = hashlib.sha256(key.encode()).digest()
        return True


@dataclass(frozen=True, repr=False)
class Reference:
    kind: str
    source: object
    version: str
    current: Callable[[], str | None]
    owner: MapAccess
    expires: float


@dataclass(frozen=True, repr=False)
class Lease:
    access: MapAccess
    expires: float
    kind: str
    mime: str
    data: bytes
    permitted: Callable[[], bool]


@dataclass(repr=False)
class Grant:
    access: MapAccess
    origin: str
    expires: float
    active: Callable
    tile: Callable
    remaining: int
    budget: int
    view: int = 0


def _login():
    return hashlib.sha256(json.dumps([session["csrf"], session["cred_gen"]]).encode()).hexdigest()


def _batch():
    if (request.query_string or not request.is_json
            or not 0 < (request.content_length or 0) <= 65536):
        abort(400)
    try:
        batch = json.loads(request.get_data(), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        abort(400)
    if (not isinstance(batch, dict)
            or batch.keys() != {"grant", "view", "bounds", "zoom", "keys", "manual", "foreground"}
            or batch["manual"] is not True or batch["foreground"] is not True
            or not isinstance(batch["grant"], str)
            or type(batch["view"]) is not int or not 0 < batch["view"] <= MAX_INTEGER):
        abort(400)
    z, bounds, keys = batch["zoom"], batch["bounds"], batch["keys"]
    if (type(z) is not int or not 0 <= z <= 19
            or not isinstance(bounds, list) or len(bounds) != 4
            or not all(type(n) in (float, int) and -180 <= n <= 180 for n in bounds)
            or not isinstance(keys, list) or not 1 <= len(keys) <= 64):
        abort(400)
    west, south, east, north = bounds
    if not -85.05112878 <= south < north <= 85.05112878 or (east - west) in (0, -360):
        abort(400)
    left, top = lonlat_to_tile_frac(north, west, z)
    right, bottom = lonlat_to_tile_frac(south, east, z)
    n = 1 << z
    if west > east:
        right += n
    seen = set()
    for key in keys:
        if (not isinstance(key, list) or len(key) != 3 or not all(type(v) is int for v in key)
                or tuple(key) in seen):
            abort(400)
        level, x, y = key
        if (level != z or not 0 <= x < n or not 0 <= y < n
                or y >= bottom or y + 1 <= top
                or not any(i < right and i + 1 > left for i in (x, x + n))):
            abort(400)
        seen.add(tuple(key))
    return batch


class Places:
    """Per-app storage. Only trusted local handlers supply readers and permission checks."""

    def __init__(self, documents):
        self.documents = documents
        self.clock = time.monotonic
        self._lock = Lock()
        self._entries = {}
        self.online_commands = set()

    def _store(self, entry):
        token = secrets.token_urlsafe(24)
        with self._lock:
            now = self.clock()
            self._entries = {key: item for key, item in self._entries.items() if item.expires > now}
            if len(self._entries) >= 512:
                abort(429)
            if isinstance(entry, Lease) and sum(
                len(item.data) for item in self._entries.values() if isinstance(item, Lease)
            ) + len(entry.data) > 64 << 20:
                abort(429)
            self._entries[token] = entry
        return token

    def access(self, document):
        slot = session.get("workspace", {}).get(document)
        if (not session.get("authenticated") or not slot or slot[0] != session.get("user")
                or self.documents.role() != "operator"):
            abort(403)
        user, page, refs = slot[:3]
        if not self.documents.authorize(page, refs):
            abort(403)
        current = self.documents.document(user, page, refs)
        if current is None:
            abort(403)
        return MapAccess(user=user, session=_login(), document=document, revision=current.revision,
                         audience=page + "/" + refs.get("pane", ""), role="operator", local=True)

    def reference(self, document, kind, source, *, current, ttl=300):
        """Pin an authorized source. current returns its live revision or None on denial."""
        owner = self.access(document)
        version = current()
        if (kind not in {"file", "run", "device", "filter"} or not 0 < ttl <= 300
                or not isinstance(version, str) or not version):
            abort(403)
        return self._store(Reference(kind, source, version, current, owner, self.clock() + ttl))

    def resolve(self, kind, token):
        with self._lock:
            ref = self._entries.get(token)
        if (not isinstance(ref, Reference) or ref.kind != kind or ref.expires <= self.clock()
                or session.get("user") != ref.owner.user or _login() != ref.owner.session
                or self.documents.role() != "operator"
                or ref.owner.document not in session.get("workspace", {})):
            return None
        try:
            valid = self.access(ref.owner.document) == ref.owner and ref.current() == ref.version
        except Exception:
            valid = False
        if valid and self.clock() < ref.expires:
            return ref
        with self._lock:
            self._entries.pop(token, None)
        return None

    def link(self, document, host, link, *, authorized, context="masked"):
        result = resolve_link(host, link, access=self.access(document), context=context,
                              authorized=authorized)
        return result.to_json() if isinstance(result, Destination) else {"reason": result.value}

    def lease(self, access, kind, data, *, permitted, ttl=30):
        """One opaque key per checked tile or authorized projection chunk."""
        if not 0 < ttl <= 60 or self.access(access.document) != access or permitted() is not True:
            abort(403)
        if kind == "projection":
            if not isinstance(data, dict):
                abort(400)
            data = json.dumps(data, allow_nan=False, separators=(",", ":")).encode()
            mime = "application/json"
        elif kind in ("raster", "vector") and isinstance(data, bytes) and 0 < len(data) <= TILE_LIMIT:
            if kind == "vector":
                data = read_vector_tile(data, compression="raw").gl_bytes
                mime = MVT
            else:
                mime = image_mime(data)
                if not mime:
                    abort(400)
        else:
            abort(400)
        if not 0 < len(data) <= TILE_LIMIT:
            abort(400)
        return self._store(Lease(access, self.clock() + ttl, kind, mime, data, permitted))

    def grant(self, call, *, active, tile, ttl, requests, byte_limit):
        """Only a confirmed Online streets handler can continue its reviewed service.

        active verifies ongoing consent, disclosure scope, policy, limits and foreground
        eligibility for this view. tile receives one XYZ, the genuine Referer and a
        cancellation check. It must honor the remaining transfer allowance itself.
        """
        review = g.pop("place_review", None)
        if (not review or call.command["id"] not in self.online_commands
                or call.scope != "map-files" or not call.subjects
                or set(call.command["dangerClass"]) != {"SHARES", "WRITES"}
                or not 0 < ttl <= 300 or type(requests) is not int or not 1 <= requests <= 4096
                or type(byte_limit) is not int or not 0 < byte_limit <= 256 << 20):
            abort(403)
        key = call.decision_key(request.get_json()["registryRevision"])
        access = self.access(call.document_id)
        if (review != hashlib.sha256(key.encode()).digest() or access.audience != "map/files"
                or access.revision != call.document.revision or access.user != call.user):
            abort(403)
        return self._store(Grant(access, request.host_url, self.clock() + ttl, active, tile,
                                 requests, byte_limit))

    def revoke(self, user, document=None):
        with self._lock:
            self._entries = {
                token: item for token, item in self._entries.items()
                if isinstance(item, Reference) or item.access.user != user
                or document is not None and item.access.document != document
            }

    def _current(self, token, expected):
        with self._lock:
            entry = self._entries.get(token)
        if (not isinstance(entry, expected) or entry.expires <= self.clock()
                or request.headers.get("X-Workspace-Document") != entry.access.document
                or request.headers.get("X-Workspace-Revision") != str(entry.access.revision)
                or self.access(entry.access.document) != entry.access):
            abort(403)
        return entry

    def _continue(self, batch, referer):
        token, view = batch["grant"], batch["view"]
        grant = self._current(token, Grant)
        if referer != grant.origin:
            abort(403)
        with self._lock:
            if view <= grant.view or len(batch["keys"]) > grant.remaining:
                abort(409)
            grant.view = view

        def active():
            with self._lock:
                if (self._entries.get(token) is not grant or grant.expires <= self.clock()
                        or grant.view != view):
                    return False
            return (self.access(grant.access.document) == grant.access
                    and grant.active(view, tuple(batch["bounds"]), batch["zoom"]) is True)

        tiles = []
        for key in batch["keys"]:
            if not active():
                abort(403)
            with self._lock:
                if grant.view != view or not grant.remaining or grant.budget <= 0:
                    abort(409)
                grant.remaining -= 1
                allowance = min(grant.budget, TILE_LIMIT)
                grant.budget -= allowance
            data = grant.tile(tuple(key), referer, active, allowance)
            if not isinstance(data, bytes) or not 0 < len(data) <= allowance or not active():
                abort(403)
            with self._lock:
                grant.budget += allowance - len(data)
            tiles.append(self.lease(grant.access, "raster", data, permitted=active))
        return {"view": view, "tiles": tiles}

    def register(self, bp, field):
        @bp.before_app_request
        def stop_interactive():
            # Also catch a stop from a different window, before waiting for its receipt.
            if (request.method != "POST" or not session.get("authenticated")
                    or request.endpoint not in {"workspace.invoke", "api_broadcast_intent"}):
                return
            with self._lock:
                if not any(isinstance(entry, Grant) for entry in self._entries.values()):
                    return
            token = request.headers.get("X-CSRF-Token")
            if request.endpoint == "workspace.invoke" and not csrf_valid(session.get("csrf"), token):
                return
            try:
                body = request.get_json(force=True, silent=True)
            except RecursionError:
                return
            if not isinstance(body, dict):
                return
            if request.endpoint == "workspace.invoke":
                stop = body.get("id") == "stop-all"
            else:
                stop = body.get("verb") == "stop_all"
                token = token or body.get("_csrf")
            if stop and csrf_valid(session.get("csrf"), token):
                self.revoke(session["user"])

        @bp.get("/api/work/maps/assets/<path:name>")
        @field.requires_auth
        def map_asset(name):
            if name not in ASSETS or request.query_string:
                abort(404)
            path = Path(__file__).resolve().parents[2] / "static"
            for part in ("maps", *name.split("/")):
                path = path / part
                if path.is_symlink() or path.is_junction():
                    abort(404)
            if not path.is_file() or path.stat().st_nlink != 1:
                abort(404)
            return send_file(path, mimetype=ASSETS[name])

        @bp.get("/api/work/maps/raster", defaults={"kind": "raster"})
        @bp.get("/api/work/maps/vector", defaults={"kind": "vector"})
        @bp.get("/api/work/maps/projection", defaults={"kind": "projection"})
        @field.requires_auth
        def map_resource(kind):
            if request.query_string:
                abort(404)
            token = request.headers.get("X-Map-Lease")
            entry = self._current(token, Lease)
            try:
                permitted = entry.kind == kind and entry.permitted() is True
            except Exception:
                permitted = False
            with self._lock:
                if not permitted or self._entries.get(token) is not entry or entry.expires <= self.clock():
                    abort(403)
            return Response(entry.data, mimetype=entry.mime)

        @bp.post("/api/work/maps/close")
        @field.requires_auth
        @field.requires_csrf_header
        def close_map():
            document = request.headers.get("X-Workspace-Document")
            if not document or request.query_string or request.content_length:
                abort(400)
            self.revoke(session["user"], document)
            return "", 204

        @bp.post("/api/work/maps/interactive")
        @field.requires_auth
        @field.requires_csrf_header
        def interactive():
            origin = request.host_url
            referer = request.headers.get("Referer")
            if (referer != origin or request.headers.get("Origin") != origin.rstrip("/")
                    or request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
                abort(403)
            if field.limited():
                abort(429)
            batch = _batch()
            try:
                return self._continue(batch, referer)
            except HTTPException as error:
                abort(error.code)
            except Exception:
                # A service exception can contain an exact tile address.
                abort(503)
