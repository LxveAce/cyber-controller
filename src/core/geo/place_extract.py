"""One reviewed cutout from a server-pinned daily build. No network client or default source."""

import math
import os
import re
import secrets
import shutil
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path
from threading import Lock
from typing import BinaryIO
from urllib.parse import urlsplit

from .. import map_tiles
from ..field import files
from . import place_packs as packs
from .pmtiles import tile, writer

CREDIT = "© OpenStreetMap contributors"
LICENCE = "https://opendatacommons.org/licenses/odbl/1-0/"
DISCLOSURE = ("The map source sees your IP address and can infer this area and zoom range "
              "from the parts requested.")
MAX_CELLS = 8192
RANGE_TIMEOUT = 5
MIB = 1 << 20


def _require(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass(frozen=True, repr=False)
class Build:
    """One trusted catalogue entry. No field comes from the request."""

    url: str
    snapshot: date
    terms_revision: str
    clearance: str
    notices: tuple[str, ...]
    minimum: int = 0
    maximum: int = 15
    retention: str = "unknown"
    cost: str = "unknown"

    @property
    def host(self):
        return urlsplit(self.url).hostname

    @property
    def rights(self):
        return packs.Rights("protomaps", self.snapshot.isoformat(), self.url, CREDIT, LICENCE,
                            view=True, copy=True, snapshot=self.snapshot, notices=self.notices)

    def validate(self):
        target = urlsplit(self.url)
        day = self.snapshot.isoformat()
        folder, _, filename = target.path.rpartition("/")
        _require(self.url == f"https://{target.hostname}{target.path}"
                 and re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}", self.host or "")
                 and not self.host.endswith((".local", ".localhost"))
                 and re.fullmatch(r"(?:/[a-zA-Z0-9_-]+)*", folder)
                 and filename in (day + ".pmtiles", day.replace("-", "") + ".pmtiles"),
                 "Expected a pinned dated HTTPS object")
        _require(type(self.minimum) is type(self.maximum) is int
                 and 0 <= self.minimum <= self.maximum <= 15, "Invalid source zoom range")
        _require(type(self.notices) is tuple and self.rights.permits(copying=True) and self.cost == "free"
                 and all(isinstance(v, str) and v.isprintable() and v.strip().lower() not in ("", "unknown")
                         for v in (self.terms_revision, self.clearance)), "Source terms not cleared")


@dataclass(frozen=True)
class Limits:
    requests: int = 1024
    transfer: int = 96 * MIB
    output: int = 64 * MIB
    seconds: int = 120

    def validate(self):
        for n, maximum in ((self.requests, 1024), (self.transfer, 96 * MIB),
                           (self.output, 64 * MIB), (self.seconds, 120)):
            _require(type(n) is int and 0 < n <= maximum, "Invalid extraction limit")


@dataclass(frozen=True, repr=False)
class Level:
    zoom: int
    columns: tuple[tuple[int, int], ...]
    rows: tuple[int, int]

    @property
    def count(self):
        return sum(b - a for a, b in self.columns) * (self.rows[1] - self.rows[0])

    def ids(self):
        for a, b in self.columns:
            for x in range(a, b):
                for y in range(*self.rows):
                    yield tile.zxy_to_tileid(self.zoom, x, y)

    @property
    def coverage(self):
        width = 1 << self.zoom

        def lat(y):
            return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / width))))

        return tuple((a * 360 / width - 180, lat(self.rows[1]),
                      b * 360 / width - 180, lat(self.rows[0])) for a, b in self.columns)


def _level(box, z):
    west, south, east, north = box
    width = 1 << z
    x0, y0 = map_tiles.lonlat_to_tile_frac(north, west, z)
    x1, y1 = map_tiles.lonlat_to_tile_frac(south, east, z)
    top = min(width - 1, max(0, math.floor(y0)))
    bottom = min(width, max(top + 1, math.ceil(y1)))
    left = min(width - 1, math.floor(x0)) if west < 180 else width
    right = max(1, math.ceil(x1)) if east > -180 else 0
    if west < east:
        columns = ((left, max(left + 1, right)),)
    elif right >= left:
        columns = ((0, width),)
    else:
        columns = tuple((a, b) for a, b in ((0, right), (left, width)) if a < b)
    return Level(z, columns, (top, bottom))


@dataclass(frozen=True, repr=False)
class Preview:
    user: str
    document: str
    revision: int
    source: Build
    destination: Path
    parent_id: tuple[int, int]
    bounds: tuple[float, float, float, float]
    levels: tuple[Level, ...]
    limits: Limits
    available: int
    expires: float
    disclosure: str = DISCLOSURE

    @property
    def estimate(self):
        return MIB + 32768 * sum(level.count for level in self.levels)

    @property
    def staging_bytes(self):
        return self.limits.output


@dataclass(frozen=True, repr=False)
class Permission:
    """Fresh evidence from the host for this exact server-side preview."""

    preview: Preview
    source: Build
    shares: bool
    writes: bool
    network: bool
    remaining_quota: int


@dataclass(frozen=True, repr=False)
class RangeResponse:
    """The transport must disable redirects and decoding. It must honor the timeout
    across connection and body reads, aborting both immediately when cancelled().
    """

    url: str
    status: int
    headers: dict[str, str]
    body: BinaryIO
    redirected: bool = False


@dataclass(frozen=True, repr=False)
class Receipt:
    destination: Path
    digest: str
    size: int
    rights: packs.Rights
    acquired: date
    etag: str
    requests: int
    transferred: int
    present: int
    gaps: int
    contents: int
    runs: int


def _parent(destination):
    info = packs.check_path(destination.parent, folder=True)
    if os.path.lexists(destination):
        raise FileExistsError("Choose a new map name")
    return info.st_dev, info.st_ino


class Extraction:
    """Construct for a local preview. Confirm once with current host evidence."""

    def __init__(self, source, box, minimum, maximum, *, destination, user, document, revision,
                 limits=Limits()):
        source.validate()
        limits.validate()
        _require(type(user) is str and user and type(document) is str and document
                 and type(revision) is int and revision >= 0, "Missing map scope")
        _require(type(minimum) is type(maximum) is int
                 and source.minimum <= minimum <= maximum <= source.maximum, "Invalid zoom interval")
        _require(type(box) in (list, tuple) and len(box) == 4
                 and all(type(n) in (float, int) and math.isfinite(n) for n in box), "Invalid bounds")
        w, s, e, n = box
        _require(-180 <= w <= 180 and -180 <= e <= 180 and w != e and (w, e) != (180, -180)
                 and -packs.MERCATOR <= s < n <= packs.MERCATOR, "Empty or invalid bounds")
        levels = tuple(_level(box, z) for z in range(minimum, maximum + 1))
        _require(0 < sum(level.count for level in levels) <= MAX_CELLS, "Too many map cells")
        path = packs.local_path(destination)
        _require(path.suffix.lower() == ".pmtiles", "Expected a new PMTiles destination")
        self._preview = Preview(user, document, revision, source, path, _parent(path), tuple(box),
                                levels, limits, shutil.disk_usage(path.parent).free, time.monotonic() + 300)
        self._lock = Lock()
        self._used = False

    @property
    def preview(self):
        return self._preview

    def confirm(self, *, permission, cancelled, request):
        with self._lock:
            if self._used:
                raise PermissionError("Review already used")
            self._used = True
        job = _Job(self.preview, permission, cancelled, request)
        return job.run()


class _Job:
    def __init__(self, plan, permission, cancelled, request):
        self.plan = plan
        self.permission = permission
        self.cancelled = cancelled
        self.request = request
        self.deadline = min(plan.expires, time.monotonic() + plan.limits.seconds)
        self.requests = self.transferred = 0
        self.etag = self.total = None
        self.staged = 0

    def check(self):
        p = self.plan
        if self.cancelled():
            raise InterruptedError("Map extraction cancelled")
        grant = self.permission(p)
        if (not isinstance(grant, Permission) or grant.preview is not p or grant.source != p.source
                or grant.shares is not True or grant.writes is not True or grant.network is not True):
            raise PermissionError("Review map permissions again")
        if time.monotonic() >= self.deadline:
            raise TimeoutError("Map review expired")
        if _parent(p.destination) != p.parent_id:
            raise PermissionError("Map destination changed")
        if (type(grant.remaining_quota) is not int or grant.remaining_quota < p.staging_bytes
                or shutil.disk_usage(p.destination.parent).free < p.staging_bytes - self.staged):
            raise OSError("Insufficient map space")

    def read(self, offset, length):
        self.check()
        limits = self.plan.limits
        end = offset + length - 1
        _require(length > 0 and offset >= 0 and (self.total is None or end < self.total)
                 and self.transferred + length <= limits.transfer and self.requests < limits.requests,
                 "Range budget exceeded")
        headers = {"Range": f"bytes={offset}-{end}", "Accept-Encoding": "identity"}
        if self.etag:
            headers["If-Match"] = self.etag
        url = self.plan.source.url
        self.requests += 1
        timeout = min(RANGE_TIMEOUT, self.deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError("Map review expired")
        reply = self.request(url, headers, timeout, self.cancelled)
        with closing(reply.body) as body:
            h = {k.lower(): v for k, v in reply.headers.items()}
            _require(len(h) == len(reply.headers) and reply.url == url and reply.status == 206
                     and not reply.redirected and "location" not in h
                     and h.get("content-encoding", "identity").lower() == "identity"
                     and h.get("content-length", str(length)) == str(length), "Expected exact HTTPS range")
            etag = h.get("etag", "")
            match = re.fullmatch(fr"bytes {offset}-{end}/([1-9][0-9]{{0,18}})", h.get("content-range", ""))
            _require(match and int(match[1]) > end and re.fullmatch(r'"[!#-~]{1,256}"', etag),
                     "Missing range or strong validator")
            total = int(match[1])
            _require(self.etag is None or (self.etag, self.total) == (etag, total), "Source changed")
            self.total, self.etag = total, etag
            data = body.read(length + 1)
            _require(type(data) is bytes and len(data) == length, "Incorrect map range length")
            self.transferred += length
        self.check()
        return data

    def run(self):
        p = self.plan
        head = self.read(0, 127)

        def read(offset, length):
            return head if (offset, length) == (0, 127) else self.read(offset, length)

        index = packs.PMIndex(read, self.total)
        source = p.source
        _require(index.format == "pbf" and (index.low, index.high) == (source.minimum, source.maximum),
                 "Source does not match the reviewed build")
        _require(index.metadata.get("date", source.snapshot.isoformat()) == source.snapshot.isoformat(),
                 "Build date changed")
        notices = index.metadata.get("notices", [])
        _require(type(notices) is list and all(n in source.notices for n in notices),
                 "Review source notices again")
        for field, expected in (("attribution", CREDIT), ("license", LICENCE), ("source", source.url)):
            _require(index.metadata.get(field, expected) == expected
                     or index.metadata[field] in source.notices, "Review source notices again")
        ids = sorted(key for level in p.levels for key in level.ids())
        spans = index.locate(ids)
        _require(spans, "No map data in this area")
        _require(sum(size for _, size in set(spans.values())) <= p.limits.transfer - self.transferred,
                 "Insufficient transfer budget for this selection")
        payloads = {}
        for start, length, group in _groups(sorted(set(spans.values()))):
            block = self.read(start, length)
            for i, (pos, size) in enumerate(group):
                if i and i % 16 == 0:
                    self.check()
                data = block[pos - start:pos - start + size]
                packs.decode(data, index.format, index.compression, index.schema)
                payloads[pos, size] = data
            self.check()
        acquired = datetime.now(UTC).date()
        data, metadata, hashes, runs = _assemble(p, index, ids, spans, payloads, acquired)
        self.check()
        part = p.destination.with_name(secrets.token_hex(16) + ".part")
        digest = sha256(data).hexdigest()
        with packs.staged(part, data):
            self.staged = len(data)
            self.check()
            with packs.open_pack(part, source.rights, digest=digest) as pack:
                _verify(pack, ids, metadata, hashes, runs, self.check)
                self.check()
                pack.verify()
            files.promote(part, p.destination)
        return Receipt(p.destination, digest, len(data), source.rights, acquired, self.etag,
                       self.requests, self.transferred, len(spans), len(ids) - len(spans),
                       len(set(hashes.values())), runs)


def _groups(spans):
    group = []
    start = end = 0
    for pos, size in spans:
        _require(pos >= end, "Overlapping payloads")
        if group and (pos != end or pos + size - start > 4 * MIB):
            yield start, end - start, group
            group = []
        if not group:
            start = pos
        group.append((pos, size))
        end = pos + size
    if group:
        yield start, end - start, group


def _assemble(plan, index, ids, spans, payloads, acquired):
    source = plan.source
    levels = plan.levels
    hashes = {}
    offsets = {}
    entries = []
    chunks = []
    size = 0
    by_span = {span: sha256(data).hexdigest() for span, data in payloads.items()}
    for key in sorted(spans):
        span = spans[key]
        digest = hashes[key] = by_span[span]
        if digest not in offsets:
            offsets[digest] = size
            chunks.append(payloads[span])
            size += len(chunks[-1])
            _require(size <= plan.limits.output, "Map output limit exceeded")
        offset = offsets[digest]
        if entries and entries[-1].offset == offset and entries[-1].tile_id + entries[-1].run_length == key:
            entries[-1].run_length += 1
        else:
            entries.append(tile.Entry(key, offset, span[1], 1))

    coverage = []
    for level in levels:
        count = sum(key in hashes for key in level.ids())
        coverage.append({"zoom": level.zoom, "cells": level.count, "present": count,
                         "extents": [list(rect) for rect in level.coverage]})
    metadata = {
        "name": "Regional streets", "source": source.url, "date": source.snapshot.isoformat(),
        "acquired": acquired.isoformat(), "attribution": CREDIT, "license": LICENCE,
        "notices": list(source.notices), "terms_revision": source.terms_revision,
        "requested": list(plan.bounds), "coverage": coverage, "gaps": len(ids) - len(hashes),
        "vector_layers": [{"id": layer["id"], "fields": layer["fields"]}
                          for layer in index.metadata["vector_layers"]],
    }
    rects = [rect for level in levels for rect in level.coverage]
    header = dict(tile_type=tile.TileType.MVT, tile_compression=index.header["tile_compression"],
                  min_lon_e7=round(min(r[0] for r in rects) * 1e7),
                  min_lat_e7=round(min(r[1] for r in rects) * 1e7),
                  max_lon_e7=round(max(r[2] for r in rects) * 1e7),
                  max_lat_e7=round(max(r[3] for r in rects) * 1e7))
    _, root, meta, leaves = writer.finalize_header(
        header, len(hashes), entries, len(chunks), metadata, True, size)
    # The upstream writer derives zoom from run starts, even when a run crosses levels.
    header.update(min_zoom=levels[0].zoom, max_zoom=levels[-1].zoom)
    _require(header["tile_data_offset"] + size <= plan.limits.output, "Map output limit exceeded")
    return b"".join((tile.serialize_header(header), root, meta, leaves, *chunks)), metadata, hashes, len(entries)


def _verify(pack, ids, metadata, hashes, runs, check):
    header = pack.index.header
    _require(pack.metadata == metadata and pack.format == "pbf"
             and pack.low == metadata["coverage"][0]["zoom"]
             and pack.high == metadata["coverage"][-1]["zoom"]
             and header["addressed_tiles_count"] == len(hashes)
             and header["tile_entries_count"] == runs
             and header["tile_contents_count"] == len(set(hashes.values())), "Map inventory changed")
    spans = pack.index.locate(ids)
    _require(spans.keys() == hashes.keys(), "Unexpected gaps")
    checked = {}
    for key, span in spans.items():
        if span not in checked:
            check()
            item = pack.get(*tile.tileid_to_zxy(key))
            _require(item and item.vector and len(item.data) == span[1], "Invalid saved tile")
            checked[span] = sha256(item.data).hexdigest()
        _require(checked[span] == hashes[key], "Saved tile changed")
    _require(len(checked) == header["tile_contents_count"], "Incorrect deduplication")
