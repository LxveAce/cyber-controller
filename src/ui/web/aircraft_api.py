"""Live aircraft viewer and local captures."""

import csv
import re

from flask import Response, abort, make_response, request

from src.core.aircraft.feed import SOURCES
from src.core.aircraft.files import STEM
from src.core.aircraft.tracker import range_bearing
from src.core.field.codec import Page, integer
from src.ui.web import field_wiring, gate_api

_FORMATS = {
    "track": ("track.csv", "text/csv"),
    "avr": ("frames.avr", "application/octet-stream"),
    "geojson": ("geojson", "application/geo+json"),
}


def _fail(status, message):
    abort(make_response({"ok": False, "reason": message}, status))


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        _fail(400, "Expected a JSON object.")
    return data


def _started(answer):
    """The answer of a start, which STOP ALL may have overtaken."""
    return answer, 409 if answer.get("stopped") else 200


def _bounds():
    try:
        cursor = integer(int(request.args.get("cursor", 0)))
        limit = integer(int(request.args.get("limit", 500)), 1, 500)
    except ValueError:
        _fail(400, "Use a nonnegative cursor and a limit from 1 to 500.")
    return cursor, limit


def _page(rows):
    cursor, limit = _bounds()
    items = rows[cursor:cursor + limit]
    return dict(Page(items, cursor + len(items), 0).to_json(), total=len(rows))


def _sample(points):
    kept = []
    interval = 1
    previous = None
    gap = False
    for point in points:
        stamp = point["time_utc"]
        if previous and (point["gap_before"] or stamp - previous["time_utc"] > 120):
            if previous["time_utc"] - kept[-1]["time_utc"] >= 1:
                kept.append(dict(previous, gap_before=gap))
            gap = True
        if not kept or stamp - kept[-1]["time_utc"] >= interval:
            kept.append(dict(point, gap_before=gap))
            gap = False
        if len(kept) > 240:
            reduced = [kept[0]]
            for i in range(2, len(kept), 2):
                broken = kept[i]["gap_before"] or kept[i - 1]["gap_before"]
                reduced.append(dict(kept[i], gap_before=broken))
            if len(kept) % 2 == 0:
                gap |= kept[-1]["gap_before"]
            kept = reduced
            interval *= 2
        previous = point
    if previous and previous["time_utc"] - kept[-1]["time_utc"] >= 1:
        kept.append(dict(previous, gap_before=gap))
    return kept


def register(app, ctx):
    def service(name="aircraft"):
        instance = ctx.service(name)
        if instance is None:
            _fail(503, "Aircraft service not available.")
        return instance

    def selected(icao):
        if not re.fullmatch("[0-9a-fA-F]{6}", icao):
            _fail(400, "Expected a six-digit hexadecimal ICAO address.")
        row = service().detail(icao.upper())
        if row is None:
            _fail(404, "This aircraft is no longer in the live list.")
        return row

    def receiver():
        position = ctx.service("position")
        return position.current() if position else None

    @app.route("/api/aircraft/state")
    @ctx.requires_auth
    def aircraft_state():
        return service().status()

    field_wiring.admitted_on_arrival(app, "aircraft_viewer", "stopped", ctx.admit)

    @app.route("/api/aircraft/viewer", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def aircraft_viewer(*, stopped=field_wiring.not_admitted):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Aircraft reception starts")
        data = _body()
        source = data.get("source")
        receiver_id = data.get("receiver_id", "")
        if source is not None and source not in SOURCES:
            _fail(400, "Unknown aircraft source.")
        if not isinstance(receiver_id, str) or len(receiver_id) > 64:
            _fail(400, "Invalid receiver.")
        return _started(service().start_viewer(source, receiver_id, stopped=stopped))

    @app.route("/api/aircraft/viewer/stop", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def aircraft_viewer_stop():
        return service().stop_viewer()

    @app.route("/api/aircraft/list")
    @ctx.requires_auth
    def aircraft_list():
        return service().list(*_bounds()).to_json()

    @app.route("/api/aircraft/<icao>")
    @ctx.requires_auth
    def aircraft_detail(icao):
        row = selected(icao)
        if row.get("position_valid") and row["distance_km"] is None:
            fix = receiver()
            if fix:
                distance, bearing = range_bearing(fix, row["lat"], row["lon"])
                return dict(row, distance_km=distance, bearing=bearing)
        return row

    @app.route("/api/aircraft/<icao>/route")
    @ctx.requires_auth
    def aircraft_route(icao):
        row = selected(icao)
        points = service().route(row["icao"])
        fix = receiver()
        center = {"lat": fix.lat, "lon": fix.lon} if fix else None
        return dict(_page(_sample(points)), receiver=center, positions=len(points))

    field_wiring.admitted_on_arrival(app, "aircraft_capture", "stopped", ctx.admit)

    @app.route("/api/aircraft/capture", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    def aircraft_capture(*, stopped=field_wiring.not_admitted):
        on = _body().get("on")
        if type(on) is not bool:
            _fail(400, "Choose whether to record.")
        if on and (refused := gate_api.refusal()):
            return refused
        return _started(service().capture(on, stopped=stopped))

    @app.route("/api/aircraft/captures")
    @ctx.requires_auth
    def aircraft_captures():
        try:
            return _page(service("capture_library").list())
        except OSError:
            _fail(503, "Could not list aircraft captures.")

    @app.route("/api/aircraft/captures/<stem>/<kind>")
    @ctx.requires_auth
    @gate_api.refusals
    def aircraft_download(stem, kind):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Aircraft captures can be saved")
        if kind not in _FORMATS or not re.fullmatch(STEM, stem):
            _fail(400, "Invalid capture name or type.")
        try:
            data = service("capture_library").read(stem, kind)
        except FileNotFoundError:
            _fail(404, "Capture not found.")
        except (OSError, ValueError, KeyError, TypeError, csv.Error):
            _fail(422, "Could not read this capture.")
        suffix, mime = _FORMATS[kind]
        response = Response(data, mimetype=mime)
        response.headers.set("Content-Disposition", "attachment", filename=f"{stem}.{suffix}")
        response.cache_control.no_store = True
        return response

    @app.route("/api/aircraft/captures/<stem>", methods=["DELETE"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def aircraft_delete(stem):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Aircraft captures can be deleted")
        if not re.fullmatch(STEM, stem) or _body().get("confirm") is not True:
            _fail(400, "Confirm deletion of the selected capture.")
        try:
            service("capture_library").delete(stem)
        except (OSError, ValueError):
            _fail(409, "Could not remove all capture files. Check the library.")
        return {"ok": True}
