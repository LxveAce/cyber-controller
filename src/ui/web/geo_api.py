"""Authenticated offline map queries."""

from functools import wraps

from flask import request

from src.core import map_tiles
from src.core.field.codec import integer
from src.core.geo import layers


def register(app, ctx):
    def with_store(view):
        @wraps(view)
        def query():
            store = ctx.service("drive_store")
            if store is None:
                return {"error": "session storage not available"}, 503
            try:
                return view(store)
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
    @with_store
    def geo_layers(store):
        cursor = integer(int(request.args.get("cursor", 0)))
        limit = integer(int(request.args.get("limit", 500)), low=1, high=500)
        sessions = store.list()
        rows = [dict(id=s.id, state=s.state) for s in sessions[cursor:cursor + limit]]
        end = cursor + len(rows)
        return dict(kinds=layers.KINDS, sessions=rows, next_cursor=end, more=end < len(sessions))

    @app.route("/api/geo/points")
    @ctx.requires_auth
    @with_store
    def geo_points(store):
        args = request.args
        bbox = layers.WORLD
        if "bbox" in args:
            bbox = tuple(float(value) for value in args["bbox"].split(","))
        kinds = [key for group in args.getlist("kinds") for key in group.split(",") if key]
        limit = int(args.get("limit", layers.MAX_POINTS))
        return layers.points(store, bbox, kinds, args.get("session"), limit)

    @app.route("/api/geo/tracks")
    @ctx.requires_auth
    @with_store
    def geo_tracks(store):
        return layers.tracks(store, request.args.get("session"), request.args.get("icao") or None)
