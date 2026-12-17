"""Private viewport for a reviewed recording held by the workspace resolver."""

import math
import re
from concurrent.futures import CancelledError
from dataclasses import dataclass
from itertools import batched
from threading import Lock
from weakref import WeakValueDictionary

from flask import abort, current_app, request, session

from src.core.geo.place_drive import DrivePage
from src.core.geo.place_index import MAX_PAGE, MAX_ROWS, PlaceIndex
from src.core.geo.place_privacy import MapAccess, MapProjection
from src.core.geo.place_record import Place


@dataclass(frozen=True, repr=False)
class Selection:
    """Trusted source for a file or run reference, including its reviewed exclusions."""

    records: tuple[Place, ...]
    excluded: tuple[str, ...] = ()
    credits: tuple[str, ...] = ()
    dropped: int = 0
    track: bool = False


def _source(host, call):
    refs = session["workspace"][call.document_id][2]
    if len(refs) != 1 or not refs.keys() <= {"file", "run"}:
        abort(403)
    kind, handle = next(iter(refs.items()))
    ref = host.resolve(kind, handle)
    if not ref or call.document.objects != (handle,):
        abort(403)
    source = ref.source
    if isinstance(source, DrivePage):
        records = source.places
        track = not source.dropped and all(p.seen["kind"] == "track" for p in records)
        source = Selection(records, dropped=source.dropped, track=track)
    if not isinstance(source, Selection) or len(source.records) > MAX_ROWS:
        abort(403)
    return kind, source


def _classify(call):
    data = call.request
    action, member = data["action"], data["member"]
    if (action not in {"open", "view", "page", "cell", "locate", "leaves"}
            or not re.fullmatch(r"[a-z_]{0,32}", data["kind"])
            or not 0 <= data["offset"] <= MAX_ROWS
            or not -1 <= data["start"] <= 253402300799999
            or not -1 <= data["end"] <= 253402300799999
            or data["end"] != -1 and data["end"] <= max(0, data["start"])):
        abort(400)
    if action == "open":
        if data["selection"] or member:
            abort(400)
    elif not data["reveal"] or not re.fullmatch(r"[a-f0-9]{32}", data["selection"]):
        abort(400)
    patterns = {"cell": r"[a-f0-9]{32}", "locate": r"[a-f0-9]{64}",
                "leaves": r"[a-f0-9]{64}(?:,[a-f0-9]{64}){0,199}"}
    if not re.fullmatch(patterns.get(action, ""), member):
        abort(400)
    return {"READ"}, set()


def _view(index, access, rev, data):
    bounds = [data[key] for key in ("south", "west", "north", "east")]
    return index.view(access, rev, bounds, zoom=data["zoom"], canvas=True)


@dataclass(repr=False)
class _Viewport:
    access: MapAccess
    index: PlaceIndex
    positions: dict
    expires: float

    def permitted(self):
        host = current_app.extensions["cc_places"]
        return host.clock() < self.expires and host.access(self.access.document) == self.access

    def read(self, access, data):
        if access != self.access or not self.permitted():
            abort(403)
        rev, member = data["selection"], data["member"]
        action, offset = data["action"], data["offset"]
        if action == "view":
            return {"index": _view(self.index, access, rev, data)}
        if action == "leaves":
            return {"page": self.index.resolve(access, rev, member.split(","))}
        if action == "locate":
            if member not in self.positions:
                abort(403)
            offset = self.positions[member] // MAX_PAGE * MAX_PAGE
        cell = member if action == "cell" else None
        page = self.index.page(access, rev, offset=offset, cell=cell)
        return {"page": page}


def _overlays(details, positions):
    remaining = 100000
    batch, vertices = [], 0
    for key in positions:
        row = details[key]
        geometry = row.get("geometry")
        if not geometry or geometry["type"] in {"Point", "MultiPoint"}:
            continue
        coords = geometry["coordinates"]
        paths = {"LineString": [coords], "MultiLineString": coords, "Polygon": coords}
        rings = paths.get(geometry["type"])
        if rings is None:
            rings = [ring for polygon in coords for ring in polygon]
        count = sum(len(ring) for ring in rings)
        # Keep even full precision coordinate pairs below the host's 1 MiB lease.
        if count > min(remaining, 16000):
            continue
        if vertices + count > 16000 or len(batch) == MAX_PAGE:
            yield batch
            batch, vertices = [], 0
        vertices += count
        remaining -= count
        layer = "plan" if row["role"] == "planned" else "line"
        batch.append(dict(id=key, layer=layer, geometry=geometry))
    if batch:
        yield batch


def _open(host, access, call):
    kind, source = _source(host, call)
    data = call.request
    projection = MapProjection(access, source.records, excluded=source.excluded,
                               credits=source.credits, clock=host.clock)
    expires = host.clock() + 60

    def current():
        if host.clock() < expires:
            return host.access(access.document)
        return None

    try:
        if not data["reveal"]:
            masked = projection.project(access)
            return None, dict(context="masked", count=masked["count"], warning=masked["warning"])
        projection.reveal(access, confirmed=data["reveal"])
        projected = projection.project(access, "revealed")
        index = PlaceIndex(access, current=current)
        index.append(access, projection, dropped=source.dropped)
    finally:
        projection.close()
    roles = {"receiver", "reported_subject", "reference", "planned", "aggregate"}
    summary = index.select(access, roles=roles, kinds=[data["kind"]] if data["kind"] else None,
                           start=None if data["start"] == -1 else data["start"],
                           end=None if data["end"] == -1 else math.nextafter(data["end"], 0))
    rev = summary["revision"]
    details = {row["id"]: row for row in projected["rows"]}
    positions = {}
    for offset in range(0, summary["total"], MAX_PAGE):
        for i, row in enumerate(index.page(access, rev, offset=offset)["rows"]):
            positions[row["id"]] = offset + i
    if source.track and len(details) == len(source.records):
        for order, row in enumerate(details.values()):
            row["order"] = order
    view = _Viewport(access, index, positions, expires)
    cells = _view(index, access, rev, data)
    leases = []
    for group in batched(index.chunks(access, rev), 8):
        for chunk in group:
            for point in chunk["points"]:
                row = details[point["id"]]
                point.update(accuracyM=row["accuracyM"], gapBefore=row["gapBefore"])
                if "order" in row:
                    point["order"] = row["order"]
        leases.append(host.lease(access, "projection", {"chunks": group},
                                 permitted=view.permitted, ttl=60))
    if summary["nonPoint"]:
        summary["omittedShapes"] = summary["nonPoint"]
        for group in _overlays(details, positions):
            summary["omittedShapes"] -= len(group)
            leases.append(host.lease(access, "projection", {"chunks": [], "shapes": group},
                                     permitted=view.permitted, ttl=60))
    if not leases:
        leases.append(host.lease(access, "projection", {"chunks": []},
                                 permitted=view.permitted, ttl=60))
    return view, dict(context="revealed", source=kind, credits=projected["credits"],
                      summary=summary, chunks=leases, page=index.page(access, rev),
                      index=cells,
                      remainingMs=max(0, int((expires - host.clock()) * 1000)))


def bind(services):
    # The host's revocable leases own the index. A new selection supersedes the old one.
    views = WeakValueDictionary()
    opening = {}
    lock = Lock()

    def read(call):
        if (call.scope != "map" or call.access.role != "operator"
                or not call.access.capabilities.get("local")):
            abort(403)
        if request.get_json()["revision"] != call.document.revision:
            abort(409)
        host = current_app.extensions["cc_places"]
        access = host.access(call.document_id)
        if access.user != call.user or access.revision != call.document.revision:
            abort(403)
        try:
            if call.request["action"] == "open":
                ticket = object()
                with lock:
                    opening[access] = ticket
                    old = views.pop(access, None)
                    if old:
                        old.expires = 0
                try:
                    view, result = _open(host, access, call)
                    with lock:
                        if opening.get(access) is not ticket:
                            if view:
                                view.expires = 0
                            abort(409)
                        if view:
                            views[access] = view
                finally:
                    with lock:
                        if opening.get(access) is ticket:
                            opening.pop(access)
            else:
                with lock:
                    view = views.get(access)
                if not view:
                    abort(403)
                result = view.read(access, call.request)
            if view and not view.permitted():
                abort(403)
            return result
        except PermissionError:
            abort(403)
        except CancelledError:
            abort(409)
        except ValueError:
            abort(400)

    read.classify = _classify
    return {"places.view": read}
