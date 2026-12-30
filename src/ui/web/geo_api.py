"""Authenticated offline map queries."""

from dataclasses import astuple
from functools import wraps

from flask import request

from src.core import map_tiles
from src.core.field.codec import integer
from src.core.field.survey_area import Bounds
from src.core.geo import layers


def register(app, ctx):
    def with_survey(view):
        @wraps(view)
        def query():
            front = ctx.service("survey")
            if front is None:
                return {"error": "session storage not available"}, 503
            try:
                return view(front)
            except ValueError:
                return {"error": "invalid map query"}, 400
            except FileNotFoundError:
                return {"error": "session not found"}, 404
            except OSError:
                return {"error": "session storage not available"}, 503
        return query

    @app.route("/api/geo/state")
    @ctx.requires_auth
    def geo_state():
        return dict(kinds=layers.KINDS, tile_cache_present=map_tiles.default_cache_root().is_dir())

    @app.route("/api/geo/layers")
    @ctx.requires_auth
    @with_survey
    def geo_layers(front):
        cursor = integer(int(request.args.get("cursor", 0)))
        limit = integer(int(request.args.get("limit", 500)), low=1, high=500)
        sessions = front.sessions()
        rows = [dict(id=s.id, state=s.state) for s in sessions[cursor:cursor + limit]]
        end = cursor + len(rows)
        return dict(kinds=layers.KINDS, sessions=rows, next_cursor=end, more=end < len(sessions))

    @app.route("/api/geo/points")
    @ctx.requires_auth
    @with_survey
    def geo_points(front):
        args = request.args
        bbox = layers.WORLD
        if "bbox" in args:
            bbox = tuple(float(value) for value in args["bbox"].split(","))
            if len(bbox) != 4:
                raise ValueError("invalid bounds")
        kinds = frozenset(key for group in args.getlist("kinds") for key in group.split(",") if key)
        limit = int(args.get("limit", layers.MAX_POINTS))
        area = front.area(Bounds(*bbox), layers=kinds or None, session=args.get("session") or None,
                          limit=limit)
        points = [dict(lat=p.lat, lon=p.lon, time=p.time, kind=p.layer, session=p.session,
                       count=p.count, label=p.label) for p in area.points]
        return dict(points=points, total=area.total, merged=area.merged,
                    bounds=astuple(area.bounds) if area.bounds else None)

    @app.route("/api/geo/tracks")
    @ctx.requires_auth
    @with_survey
    def geo_tracks(front):
        return layers.tracks(front, request.args.get("session"), request.args.get("icao") or None)
