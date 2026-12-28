"""Serve saved XYZ tiles locally. The old download endpoint returns 410.

Both same-origin GETs work offline. Tile math stops at coordinate checks for any projection. The
provider list includes id, label, attribution, max_zoom and default id. The cache names both PNG
and JPEG files .png, so read the image type from the bytes. Return 204 for a miss, 404 for an
unknown provider, 400 for invalid coordinates and 502 for bad signatures, oversized or
unreadable tiles.
"""
from __future__ import annotations

from flask import Response, jsonify

from src.core import map_tiles
from src.ui.web import gate_api

MAX_TILE_BYTES = map_tiles.MAX_TILE_BYTES
OFF = ("Saving street tiles is turned off: the map providers' terms do not allow keeping "
       "areas for offline use. Tiles already saved on this computer still show.")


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


def register(app, ctx):
    @app.route("/api/maps/tile-cache", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def api_map_tile_cache():
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "The tile source and downloads are managed")
        return jsonify(error="off", message=OFF), 410
