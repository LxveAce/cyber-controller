"""XYZ tiles for the Flock map. Tile and camera coordinates share the Web Mercator plane ``[0,
WORLD_PX]`` used by flock_heatmap_tab.world_px. Tile math needs no reprojection, Qt or I/O.

Read ``~/.cyber-controller/map-tiles/<provider>/{z}/{x}/{y}.png`` first. Offline, leave
missing tiles blank. Online access requires opt-in. Respect provider policy with a
descriptive User-Agent and one request per missing tile in the current view. Cache each tile
for offline reuse. Never scrape an area.
"""
from __future__ import annotations

import math
import os
import stat
import urllib.error
import urllib.request
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from threading import Lock
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from src.core import kept_files, local_paths
from src.core.field import files

# Earth's equatorial circumference in metres. This must match flock_heatmap_tab._WORLD_PX or
# map tiles and camera markers will drift apart.
WORLD_PX: float = 40_075_016.0

TILE_SIZE: int = 256          # standard slippy-tile edge in pixels
MAX_TILE_BYTES = 1024 * 1024
MIN_ZOOM: int = 0
MAX_ZOOM: int = 19            # OSM's deepest standard raster zoom

# Latitude beyond which web-mercator is undefined (the poles map to ±infinity). Clamp to it.
_MERC_LAT_LIMIT: float = 85.05112878


# Keep URLs in code so a provider name cannot redirect a fetch. Each template carries the
# attribution required by its licence, including visible credit under OSM's ODbL.
class Provider:
    """An XYZ tile source: a ``{z}/{x}/{y}`` URL template plus its required on-map attribution."""

    def __init__(self, key: str, label: str, url_template: str, attribution: str, max_zoom: int = MAX_ZOOM):
        self.key = key
        self.label = label
        self.url_template = url_template
        self.attribution = attribution
        self.max_zoom = max_zoom

    def url(self, x: int, y: int, z: int) -> str:
        # {s} = a rotating CDN subdomain (CARTO serves a-d); {r} = the retina @2x suffix, left empty
        # for standard tiles. Both are no-ops on a template (e.g. OSM's) that lacks them.
        return (self.url_template
                .replace("{s}", "abcd"[(x + y) % 4]).replace("{r}", "")
                .replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y)))

    @property
    def host(self) -> str:
        # Resolve a real URL first, so a {s}-subdomain template yields its true host, not "{s}...".
        from urllib.parse import urlparse
        return urlparse(self.url(0, 0, 0)).hostname or ""


# CARTO basemaps are OSM-derived raster XYZ tiles from a-d CDN subdomains; the license requires
# crediting both OpenStreetMap (data) and CARTO (style). (Grounded on CARTO's basemap-styles docs.)
_CARTO_ATTR = "© OpenStreetMap contributors © CARTO"
PROVIDERS: Dict[str, Provider] = {
    "carto-dark": Provider(
        "carto-dark", "CARTO Dark Matter",
        "https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png",
        _CARTO_ATTR),
    "carto-light": Provider(
        "carto-light", "CARTO Positron",
        "https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png",
        _CARTO_ATTR),
    "carto-voyager": Provider(
        "carto-voyager", "CARTO Voyager",
        "https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png",
        _CARTO_ATTR),
    "osm": Provider(
        "osm", "OpenStreetMap",
        "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        "© OpenStreetMap contributors"),
    "osm-de": Provider(
        "osm-de", "OpenStreetMap (DE)",
        "https://tile.openstreetmap.de/{z}/{x}/{y}.png",
        "© OpenStreetMap contributors"),
}
DEFAULT_PROVIDER = "carto-dark"


def get_provider(key: str) -> Provider:
    """Resolve a provider by key, falling back to the default for an unknown key."""
    return PROVIDERS.get((key or "").strip().lower(), PROVIDERS[DEFAULT_PROVIDER])


def clamp_zoom(z: int, max_zoom: int = MAX_ZOOM) -> int:
    return max(MIN_ZOOM, min(int(z), max_zoom))


def lonlat_to_tile_frac(lat: float, lon: float, z: int) -> Tuple[float, float]:
    """Fractional tile coordinates of (lat, lon) at zoom *z* (the standard slippy formula). The integer
    parts are the tile indices; the fractions locate the point inside the tile. Latitude is clamped to the
    web-mercator limit so a bad fix can't produce a non-finite tile."""
    z = clamp_zoom(z)
    n = float(1 << z)
    lat = max(min(lat, _MERC_LAT_LIMIT), -_MERC_LAT_LIMIT)
    lat_rad = math.radians(lat)
    xf = (lon + 180.0) / 360.0 * n
    yf = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
    return xf, yf


def tile_xy(lat: float, lon: float, z: int) -> Tuple[int, int]:
    """Integer XYZ tile indices containing (lat, lon) at zoom *z*, clamped to the valid ``[0, 2^z-1]`` grid."""
    z = clamp_zoom(z)
    n = 1 << z
    xf, yf = lonlat_to_tile_frac(lat, lon, z)
    x = min(n - 1, max(0, int(math.floor(xf))))
    y = min(n - 1, max(0, int(math.floor(yf))))
    return x, y


def tile_world_rect(x: int, y: int, z: int) -> Tuple[float, float, float]:
    """The ``(world_x, world_y, size)`` rectangle a tile occupies in the shared ``world_px`` plane. Because
    both this and ``flock_heatmap_tab.world_px`` use the same normalized web-mercator × :data:`WORLD_PX`, the
    tile aligns exactly with the projected cameras. *size* is the tile's edge in world units."""
    z = clamp_zoom(z)
    size = WORLD_PX / float(1 << z)
    return x * size, y * size, size


# At zoom 17 a world-sized rectangle covers about 17 billion tiles. Reject oversized requests
# before building the list.
_MAX_TILES_HARD = 4096


def _tile_range(wx0: float, wy0: float, wx1: float, wy1: float, z: int) -> Tuple[int, int, int, int]:
    """Inclusive ``(x0, x1, y0, y1)`` tile-index range covering the (normalized, grid-clamped) world box."""
    n = 1 << clamp_zoom(z)
    size = WORLD_PX / float(n)
    lo_x, hi_x = sorted((wx0, wx1))
    lo_y, hi_y = sorted((wy0, wy1))
    x0 = max(0, min(n - 1, int(math.floor(lo_x / size))))
    x1 = max(0, min(n - 1, int(math.floor(hi_x / size))))
    y0 = max(0, min(n - 1, int(math.floor(lo_y / size))))
    y1 = max(0, min(n - 1, int(math.floor(hi_y / size))))
    return x0, x1, y0, y1


def tiles_in_world_rect(wx0: float, wy0: float, wx1: float, wy1: float, z: int) -> List[Tuple[int, int, int]]:
    """Return (x, y, z) tiles intersecting the given world rectangle. Normalize reversed bounds
    and clamp indices to the 2^z grid. Return [] above _MAX_TILES_HARD to bound memory.
    """
    z = clamp_zoom(z)
    x0, x1, y0, y1 = _tile_range(wx0, wy0, wx1, wy1, z)
    if (x1 - x0 + 1) * (y1 - y0 + 1) > _MAX_TILES_HARD:
        return []
    return [(x, y, z) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def zoom_for_world_per_px(world_per_px: float, max_zoom: int = MAX_ZOOM) -> int:
    """Pick the tile zoom whose tiles render closest to their native 256 px on screen, given how many world
    units cover one screen pixel at the current view scale. A tile spans ``WORLD_PX/2^z`` world units over
    :data:`TILE_SIZE` px, so we want ``WORLD_PX/2^z ≈ TILE_SIZE·world_per_px`` → ``z ≈ log2(WORLD_PX/(TILE_SIZE·
    world_per_px))``. Degenerate/zero input pins to the deepest zoom."""
    if world_per_px <= 0 or not math.isfinite(world_per_px):
        return clamp_zoom(max_zoom, max_zoom)
    z = math.log2(WORLD_PX / (TILE_SIZE * world_per_px))
    return clamp_zoom(int(round(z)), max_zoom)


def tiles_for_viewport(wx0: float, wy0: float, wx1: float, wy1: float, world_per_px: float,
                       max_zoom: int = MAX_ZOOM, cap: int = 80) -> Tuple[int, List[Tuple[int, int, int]]]:
    """Return ``(zoom, tiles)`` for the visible world rectangle at the given world units per
    screen pixel. At matching scale expect about (viewport_px/256+1)² tiles. Return an empty
    list above *cap* to avoid flooding the server on a scale mismatch. No I/O.
    """
    z = zoom_for_world_per_px(world_per_px, max_zoom)
    tiles = tiles_in_world_rect(wx0, wy0, wx1, wy1, z)
    if len(tiles) > cap:
        return z, []
    return z, tiles


def default_cache_root() -> Path:
    """Where cached tiles live: ``$CC_MAP_TILE_DIR`` or ``~/.cyber-controller/map-tiles``. Mirrors the
    wordlist/tools/macros dirs so all persistent CC state sits under one home folder."""
    env = os.environ.get("CC_MAP_TILE_DIR")
    if env:
        return Path(env)
    return Path.home() / ".cyber-controller" / "map-tiles"


def image_mime(data: bytes) -> Optional[str]:
    """The supported image MIME implied by *data*'s magic bytes -- content, never a filename suffix.
    PNG -> ``image/png``; JPEG -> ``image/jpeg``; anything else (e.g. an HTML error page cached with
    a 200) -> ``None``, so it is never served or cached as a tile. The cache stores either kind
    under a ``.png`` name, so the true type must be read from the bytes."""
    if len(data) < 4:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    return None


def _looks_like_png_or_jpeg(data: bytes) -> bool:
    """A cheap magic-byte check so a fetch that returned an HTML error page (rate-limit / captcha / 404 body
    with a 200) is never cached or drawn as if it were a tile."""
    return image_mime(data) is not None


class TileCache:
    """Read ``<root>/<provider>/{z}/{x}/{y}.png`` first. Fetch only missing viewport tiles with
    explicit permission per call. Provider policy requires a descriptive User-Agent and
    single-tile HTTPS requests. No bulk downloads. Missing tiles and fetch errors return None
    without raising so the map can leave the square blank.
    """

    #: A descriptive UA is required by OSM's tile policy; identify the app and give a contact URL.
    USER_AGENT = "CyberController-FlockMap/1.0 (+https://cybercontroller.org; authorized-research)"

    def __init__(self, provider: str = DEFAULT_PROVIDER, root: Optional[Path] = None,
                 timeout: float = 6.0) -> None:
        self.provider = get_provider(provider)
        self.root = Path(root) if root is not None else default_cache_root()
        self.timeout = timeout

    def path_for(self, x: int, y: int, z: int) -> Path:
        return self.root / self.provider.key / str(z) / str(x) / f"{y}.png"

    def has(self, x: int, y: int, z: int) -> bool:
        p = self.path_for(x, y, z)
        try:
            return p.is_file() and p.stat().st_size > 0
        except OSError:
            return False

    def get(self, x: int, y: int, z: int) -> Optional[bytes]:
        """Cached tile bytes, or ``None`` if not cached / unreadable."""
        p = self.path_for(x, y, z)
        try:
            if p.is_file():
                data = p.read_bytes()
                return data or None
        except OSError:
            return None
        return None

    def read_bounded(self, x: int, y: int, z: int, max_bytes: int) -> Tuple[str, Optional[bytes]]:
        """Cache-only bounded read for the web tile route. Returns ``(status, data)``: ``('ok',
        bytes)`` for a readable cached tile within *max_bytes*; ``('missing', None)`` if the
        tile is absent or empty; ``('too_large', None)`` if the file exceeds *max_bytes*;
        ``('unreadable', None)`` on an OS error. Reads at most ``max_bytes + 1`` bytes, so an
        oversized file is rejected before it is ever fully allocated. Never fetches, writes,
        or scans.
        """
        p = self.path_for(x, y, z)
        try:
            if not p.is_file():
                return ("missing", None)
            with open(p, "rb") as fh:
                data = fh.read(max_bytes + 1)
        except OSError:
            return ("unreadable", None)
        if not data:
            return ("missing", None)
        if len(data) > max_bytes:
            return ("too_large", None)
        return ("ok", data)

    def store(self, x: int, y: int, z: int, data: bytes) -> bool:
        """Cache *data* for a tile, atomically (temp file + replace so a crash mid-write can't leave a torn
        tile). Returns True on success. Rejects non-image bytes so an error page is never cached."""
        if not _looks_like_png_or_jpeg(data):
            return False
        p = self.path_for(x, y, z)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(f".png.tmp-{os.getpid()}")
            tmp.write_bytes(data)
            os.replace(tmp, p)
            return True
        except OSError:
            return False

    def fetch(self, x: int, y: int, z: int) -> Optional[bytes]:
        """Cache one HTTPS tile and return its bytes. Return None without raising on any
        failure, including timeout, non-200 or non-image responses.
        """
        url = self.provider.url(x, y, z)
        if not url.lower().startswith("https://"):   # never fetch over plaintext
            return None
        req = urllib.request.Request(url, headers={"User-Agent": self.USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 — https-only, code-controlled host
                if getattr(resp, "status", 200) != 200:
                    return None
                data = resp.read()
        except (urllib.error.URLError, OSError, ValueError):
            return None
        if not _looks_like_png_or_jpeg(data):
            return None
        self.store(x, y, z, data)
        return data

    def get_or_fetch(self, x: int, y: int, z: int, allow_network: bool = False) -> Optional[bytes]:
        """Return cached bytes first. On a miss, fetch once and cache only if allow_network is
        set. Offline or opted out, return None for a blank tile.
        """
        cached = self.get(x, y, z)
        if cached is not None:
            return cached
        if allow_network:
            return self.fetch(x, y, z)
        return None


_WEB_TILES = kept_files.Kept("map-tiles", ".png")
_PUBLISH_LOCK = Lock()


def _plain_folders(folder: Path) -> bool:
    """Reject links and junctions before following them to the next component."""
    current = Path.home()
    try:
        for part in folder.relative_to(current).parts:
            current /= part
            info = current.lstat()
            attributes = getattr(info, "st_file_attributes", 0)
            if not stat.S_ISDIR(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return False
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False
    return True


def web_cache_available() -> bool:
    """Only the app's own local cache may receive new tiles from the workspace."""
    root = default_cache_root()
    return (root == Path.home() / ".cyber-controller" / _WEB_TILES.name
            and not local_paths.refusal(str(root), folder=True) and _plain_folders(root))


def _web_tile_status(cache: TileCache, x: int, y: int, z: int) -> str:
    path = cache.path_for(x, y, z)
    if not _plain_folders(path.parent):
        return "failed"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "missing"
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return "failed"
    _, data = cache.read_bounded(x, y, z, MAX_TILE_BYTES)
    return "cached" if data and image_mime(data) else "failed"


def acquire_tile(provider: Provider, x: int, y: int, z: int) -> str:
    """Request one missing tile from the chosen source, without redirects or retries."""
    if PROVIDERS.get(provider.key) is not provider or not web_cache_available():
        return "failed"
    if any(type(value) is not int for value in (x, y, z)):
        return "failed"
    cache = TileCache(provider.key)
    try:
        status = _web_tile_status(cache, x, y, z)
        if status != "missing":
            return status
        url = urlsplit(provider.url(x, y, z))
        if url.scheme != "https" or not url.hostname:
            return "failed"
        connection = HTTPSConnection(url.hostname, timeout=3)
        try:
            connection.request("GET", url.path, headers={"User-Agent": TileCache.USER_AGENT})
            response = connection.getresponse()
            if response.status != 200:
                return "failed"
            data = response.read(MAX_TILE_BYTES + 1)
            if getattr(response, "length", None):
                return "failed"  # a short read with bytes still promised
        finally:
            connection.close()
        if len(data) > MAX_TILE_BYTES or not image_mime(data):
            return "failed"
        with _PUBLISH_LOCK:
            status = _web_tile_status(cache, x, y, z)
            if status != "missing":
                return status
            if Path(_WEB_TILES.folder()) != cache.root:
                return "failed"
            files.atomic_write_private(cache.path_for(x, y, z), data)
        return "saved"
    except (OSError, HTTPException, ValueError):
        return "failed"
