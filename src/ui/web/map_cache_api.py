"""Offline XYZ tiles and local requests to fill visible gaps.

Both same-origin GETs work offline. Tile math stops at coordinate checks for any projection. The
provider list includes id, label, attribution, max_zoom and default id. The cache names both PNG
and JPEG files .png, so read the image type from the bytes. Return 204 for a miss, 404 for an
unknown provider, 400 for invalid coordinates and 502 for bad signatures, oversized or
unreadable tiles.

Only a confirmed local POST can use a reviewed selection, once, against the source saved in
settings.
"""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from threading import Lock

from flask import Response, jsonify, request

from src.config import settings
from src.core import map_tiles
from src.ui.web import gate_api

MAX_TILE_BYTES = map_tiles.MAX_TILE_BYTES
MAX_VIEW_TILES = 64


def tile_providers_response():
    """Return only built-in providers and the default id. Omit paths, locations, cache contents and
    upstream URLs.
    """
    providers = [
        {"id": p.key, "label": p.label, "attribution": p.attribution, "max_zoom": p.max_zoom}
        for p in map_tiles.PROVIDERS.values()
    ]
    return jsonify({"providers": providers, "default": map_tiles.DEFAULT_PROVIDER})


def _coord_in_range(z: int, x: int, y: int, max_zoom: int) -> bool:
    if z < map_tiles.MIN_ZOOM or z > max_zoom:
        return False
    n = 1 << z
    return 0 <= x < n and 0 <= y < n


def tile_response(provider: str, z: int, x: int, y: int, cache_root=None):
    """Serve one cached tile. ``cache_root`` is an internal test seam (never request-derived),
    defaulting to the standard cache root."""
    # get_provider() falls back to the default and could serve the wrong provider's tiles.
    prov = map_tiles.PROVIDERS.get(provider)
    if prov is None:
        return jsonify({"error": "unknown tile provider"}), 404
    # Reject coordinates outside the provider's grid before building a cache path.
    max_zoom = min(map_tiles.MAX_ZOOM, prov.max_zoom)
    if not _coord_in_range(z, x, y, max_zoom):
        return jsonify({"error": "tile coordinate out of range"}), 400
    # A miss here must never trigger a download or a cache write.
    cache = map_tiles.TileCache(provider, root=cache_root)
    status, data = cache.read_bounded(x, y, z, MAX_TILE_BYTES)
    if status == "missing":
        return Response(status=204)  # Leave the tile blank.
    if status != "ok":
        return jsonify({"error": "cached tile is not usable"}), 502
    mime = map_tiles.image_mime(data)
    if mime is None:
        return jsonify({"error": "cached tile is not a usable image"}), 502
    return Response(data, mimetype=mime)


@dataclass(frozen=True)
class _Review:
    provider: map_tiles.Provider
    zoom: int
    missing: tuple[tuple[int, int], ...]
    number: str
    expires: float


def _review(body: dict) -> _Review | None:
    if set(body) != {"action", "provider", "zoom", "bounds", "missing"}:
        return None
    key, z, bounds, missing = body["provider"], body["zoom"], body["bounds"], body["missing"]
    provider = map_tiles.PROVIDERS.get(key) if isinstance(key, str) else None
    if (not provider or type(z) is not int or not isinstance(bounds, list)
            or len(bounds) != 4 or any(type(n) is not int for n in bounds)
            or not isinstance(missing, list) or not 1 <= len(missing) <= MAX_VIEW_TILES):
        return None
    x0, y0, x1, y1 = bounds
    limit = min(map_tiles.MAX_ZOOM, provider.max_zoom)
    if (not _coord_in_range(z, x0, y0, limit) or not _coord_in_range(z, x1, y1, limit)
            or x1 < x0 or y1 < y0 or (x1 - x0 + 1) * (y1 - y0 + 1) > MAX_VIEW_TILES):
        return None
    for pair in missing:
        if (not isinstance(pair, list) or len(pair) != 2 or any(type(n) is not int for n in pair)
                or not x0 <= pair[0] <= x1 or not y0 <= pair[1] <= y1):
            return None
    tiles = tuple((x, y) for x, y in missing)
    if len(set(tiles)) != len(tiles):
        return None
    return _Review(provider, z, tiles, secrets.token_hex(16), time.monotonic() + 300)


def register(app, ctx):
    latest_review = None
    busy = Lock()

    def configured(provider):
        source = ctx.load_settings().get("maps")
        return isinstance(source, dict) and source.get("tile_provider") == provider.key

    @app.route("/api/maps/tile-cache", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def api_map_tile_cache():
        nonlocal latest_review
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "The tile source and downloads are managed")
        if request.content_length is None or request.content_length > 8192:
            return jsonify(error="invalid"), 400
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="invalid"), 400
        if not busy.acquire(blocking=False):
            return jsonify(error="busy"), 409
        try:
            if body.get("action") == "review":
                review = _review(body)
                if not review:
                    return jsonify(error="invalid"), 400
                if not map_tiles.web_cache_available():
                    return jsonify(error="storage"), 409
                if not configured(review.provider):
                    ctx.patch_settings({"maps": {"tile_provider": review.provider.key}})
                if not settings.last_change_written():
                    return jsonify(error="settings"), 503
                latest_review = review
                return jsonify(review=review.number, count=len(review.missing), cap=MAX_VIEW_TILES,
                               provider=review.provider.key, attribution=review.provider.attribution)

            if (set(body) != {"action", "review", "count", "confirm"} or body["action"] != "download"
                    or body["confirm"] is not True or type(body["count"]) is not int):
                return jsonify(error="invalid"), 400
            review = latest_review
            if (not review or body["review"] != review.number or body["count"] != len(review.missing)
                    or time.monotonic() >= review.expires):
                return jsonify(error="stale"), 409
            latest_review = None
            if not configured(review.provider):
                return jsonify(error="stale"), 409
            if not map_tiles.web_cache_available():
                return jsonify(error="storage"), 409
            saved = cached = 0
            deadline = time.monotonic() + 20
            for x, y in review.missing:
                if time.monotonic() >= deadline:
                    break
                with ctx.starting() as open_for_work:
                    if not open_for_work:
                        break
                status = map_tiles.acquire_tile(review.provider, x, y, review.zoom)
                saved += status == "saved"
                cached += status == "cached"
            return jsonify(saved=saved, cached=cached, failed=len(review.missing) - saved - cached)
        except (OSError, ValueError):
            return jsonify(error="settings"), 503
        finally:
            busy.release()
