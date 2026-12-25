"""Read-only map views of drive sessions."""

from math import isqrt

from src.core.field.codec import epoch, integer, latitude, longitude, pattern
from src.core.map_tiles import lonlat_to_tile_frac


_RADIOS = ("wifi", "ble", "bt")
KINDS = (*_RADIOS, "aircraft", "mesh", "alert")
WORLD = (-90, -180, 90, 180)
MAX_POINTS = 2000
_BATCH = 4096
_icao = pattern(r"[0-9A-F]{6}")


def _sessions(store, session):
    if session:
        yield session
    else:
        for item in store.list():
            yield item.id


def _rows(store, session, stream):
    cursor = 0
    while True:
        page = store.read(session, stream, cursor, _BATCH)
        yield from page.rows
        if len(page.rows) < _BATCH or page.next_cursor <= cursor:
            return
        cursor = page.next_cursor


def _position(row, time):
    if not isinstance(row, dict):
        return None
    try:
        return dict(lat=latitude(row.get("lat")), lon=longitude(row.get("lon")),
                    time=epoch(time) if time is not None else None)
    except ValueError:
        return None


def _markers(store, session, kinds):
    if kinds.intersection(_RADIOS):
        for row in _rows(store, session, "observations"):
            kind = row.get("kind")
            if kind in _RADIOS and kind in kinds:
                yield kind, row, row.get("heard_at"), row.get("name") or row.get("address")
    if "aircraft" in kinds:
        for row in _rows(store, session, "aircraft"):
            if row.get("position_valid") is True:
                yield "aircraft", row, row.get("pos_time"), row.get("callsign") or row.get("icao")
    if "mesh" in kinds:
        for row in _rows(store, session, "mesh_nodes"):
            pos = row.get("reported")
            if isinstance(pos, dict):
                yield "mesh", pos, pos.get("time"), row.get("name") or row.get("node_id")
    if "alert" in kinds:
        latest = {}
        for index, row in enumerate(_rows(store, session, "alerts")):
            if not isinstance(row, dict):
                row = {}
            alert_id = row.get("id")
            key = alert_id if isinstance(alert_id, str) and alert_id else index
            latest[key] = row
        for row in latest.values():
            yield "alert", row.get("receiver"), row.get("time_utc"), row.get("label")


def points(store, bbox, kinds, session, limit=MAX_POINTS) -> dict:
    south, west, north, east = bbox
    if not (latitude(south) < latitude(north) and longitude(west) < longitude(east)):
        raise ValueError("invalid bounds")
    kinds = set(kinds or KINDS)
    if kinds.difference(KINDS):
        raise ValueError("unknown layer")
    limit = min(integer(limit, low=1), MAX_POINTS)
    columns = isqrt(limit)
    rows = limit // columns
    left, bottom = lonlat_to_tile_frac(south, west, 0)
    right, top = lonlat_to_tile_frac(north, east, 0)
    cells = {}

    def merge(point):
        x, y = lonlat_to_tile_frac(point["lat"], point["lon"], 0)
        col = int(columns * (x - left) / (right - left)) if right > left else 0
        row = int(rows * (y - top) / (bottom - top)) if bottom > top else 0
        key = min(col, columns - 1), min(row, rows - 1)
        if key in cells:
            cells[key]["count"] += 1
        else:
            cells[key] = point

    items = []
    total = 0
    bounds = None
    for sid in _sessions(store, session):
        for kind, row, time, label in _markers(store, sid, kinds):
            point = _position(row, time)
            if point is None:
                continue
            lat, lon = point["lat"], point["lon"]
            if not (south <= lat <= north and west <= lon <= east):
                continue
            if bounds is None:
                bounds = [lat, lon, lat, lon]
            else:
                bounds = [min(bounds[0], lat), min(bounds[1], lon),
                          max(bounds[2], lat), max(bounds[3], lon)]
            point.update(kind=kind, session=sid, count=1,
                         label=label[:64] if isinstance(label, str) else "")
            total += 1
            if total <= limit:
                items.append(point)
            else:
                if total == limit + 1:
                    for item in items:
                        merge(item)
                merge(point)

    if cells:
        items = list(cells.values())
    return dict(points=items, total=total, merged=total - len(items), bounds=bounds)


def _samples(row):
    # A checkpoint stores extrema and a last position, not the flight between them.
    samples = []
    for key in ("closest", "furthest"):
        pos = row.get(key)
        if isinstance(pos, dict):
            samples.append(_position(pos, pos.get("time_utc")))
    if row.get("position_valid") is True:
        samples.append(_position(row, row.get("pos_time")))
    result = []
    for point in samples:
        if point and point not in result:
            result.append(point)
    return sorted(result, key=lambda p: p["time"] or 0)


def _route(store, session):
    points = []
    stride = 1
    total = 0
    last = None
    for row in _rows(store, session, "track"):
        point = _position(row, row.get("time_utc"))
        if not point:
            continue
        if total % stride == 0:
            points.append(point)
            if len(points) > MAX_POINTS:
                points = [p for i, p in enumerate(points) if i % 2 == 0]
                stride *= 2
        total += 1
        last = point
    if points and last is not points[-1]:
        points.append(last)
    return dict(session=session, points=points, total=total)


def tracks(store, session, icao=None) -> dict:
    result = []
    if icao is not None:
        icao = _icao(icao.upper())
    for sid in _sessions(store, session):
        if icao is None:
            route = _route(store, sid)
            if route["points"]:
                result.append(route)
        else:
            for row in _rows(store, sid, "aircraft"):
                if row.get("icao") == icao:
                    samples = _samples(row)
                    if samples:
                        result.append(dict(session=sid, icao=icao, points=samples, snapshot_only=True))
                    break
    return dict(tracks=result)
