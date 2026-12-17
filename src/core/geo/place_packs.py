"""Private local map sources. The host supplies reviewed rights and closes each lease."""

import hashlib
import io
import json
import math
import os
import re
import sqlite3
import stat
import struct
import zlib
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from threading import RLock

from .. import local_paths, map_tiles
from ..field import files
from . import place_vector
from .pmtiles import reader, tile

Key = tuple[int, int, int]
LIMIT = map_tiles.MAX_TILE_BYTES
MERCATOR = 85.05112878
FORMATS = {tile.TileType.MVT: "pbf", tile.TileType.JPEG: "jpg", tile.TileType.PNG: "png"}
CODECS = {tile.Compression.NONE: "raw", tile.Compression.GZIP: "gzip"}


@dataclass(frozen=True, repr=False)
class Rights:
    source: str
    version: str
    origin: str
    credit: str
    licence: str
    view: bool = False
    copy: bool = False
    expires: date | None = None
    snapshot: date | None = None
    notices: tuple[str, ...] = ()

    def permits(self, *, copying=False):
        return (self.view is True and (not copying or self.copy is True)
                and (self.expires is None or date.today() <= self.expires)
                and all(isinstance(v, str) and v.isprintable() and len(v) <= 4096
                        and v.strip().lower() not in ("", "unknown")
                        for v in (self.source, self.version, self.origin, self.credit,
                                  self.licence, *self.notices)))


@dataclass(frozen=True, repr=False)
class Folder:
    """Reviewed XYZ keys and SHA-256 values, even when stored in TMS order."""

    scheme: str
    extension: str
    bounds: tuple[float, float, float, float]
    tiles: tuple[tuple[Key, str], ...]
    projection: str = "EPSG:3857"


@dataclass(frozen=True, repr=False)
class Tile:
    data: bytes
    mime: str
    vector: place_vector.VectorTile | None = None


def _require(condition, reason="Invalid map pack"):
    if not condition:
        raise ValueError(reason)


def valid_key(key):
    return (type(key) is tuple and len(key) == 3 and all(type(v) is int for v in key)
            and 0 <= key[0] <= 19 and 0 <= min(key[1:]) <= max(key[1:]) < 1 << key[0])


def local_path(path):
    text = os.fspath(path)
    _require(local_paths.is_local_path(text) and not re.search(r"[{}]", text), "Unsafe map path")
    path = Path(text)
    for part in path.parts[1:]:
        _require(local_paths.is_local_filename(part) and not part.endswith((" ", "."))
                 and part.split(".")[0].rstrip().upper() not in local_paths.DEVICE_NAMES)
    if os.name == "nt":
        import ctypes
        _require(ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 6))
    return path


def check_path(path, *, folder=False, paired_stage=None):
    path = local_path(path)
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        _require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        if part != path or folder:
            _require(stat.S_ISDIR(info.st_mode))
        else:
            _require(stat.S_ISREG(info.st_mode))
            if info.st_nlink != 1:
                _require(info.st_nlink == 2 and paired_stage is not None and paired_stage(path, info))
    return info


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def held(path, *, paired_stage=None):
    original = _stamp(check_path(path, paired_stage=paired_stage))
    with path.open("rb", buffering=0) as stream:
        opened = _stamp(os.fstat(stream.fileno()))
        _require(original[:4] == opened[:4], "Map file changed")

        def verify():
            _require(opened == _stamp(os.fstat(stream.fileno()))
                     and original == _stamp(check_path(path, paired_stage=paired_stage)),
                     "Map file changed")
        verify()
        yield stream, verify


@contextmanager
def staged(part, data):
    """Keep the exclusive staging file only until publication or failure."""
    parent = check_path(part.parent, folder=True)
    fd = files._open_private_append(part, exclusive=True)
    created = os.fstat(fd)
    try:
        files._write_private(fd, data)
        _require(os.path.samestat(created, check_path(part)), "Map staging file changed")
        yield
    finally:
        with suppress(FileNotFoundError):
            if (os.path.samestat(parent, check_path(part.parent, folder=True))
                    and os.path.samestat(created, part.lstat())):
                part.unlink()


def _inflate(data, cap, gzip=True):
    inflater = zlib.decompressobj(31 if gzip else 15)
    try:
        raw = inflater.decompress(data, cap + 1)
    except zlib.error:
        raise ValueError("Invalid compressed map data") from None
    _require(inflater.eof and not inflater.unused_data and len(raw) <= cap, "Invalid map expansion")
    return raw


def _object(data):
    def unique(pairs):
        result = dict(pairs)
        _require(len(result) == len(pairs))
        return result

    try:
        obj = json.loads(data, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise ValueError("Invalid map metadata") from None
    _require(type(obj) is dict)
    return obj


def bounds(values):
    if isinstance(values, str):
        values = [float(n) for n in values.split(",")]
    _require(isinstance(values, (tuple, list)) and len(values) == 4
             and all(type(v) in (int, float) and math.isfinite(v) for v in values))
    w, s, e, n = values
    _require(-180 <= w < e <= 180 and -MERCATOR - 1e-6 <= s < n <= MERCATOR + 1e-6,
             "Expected Web Mercator bounds")
    return tuple(values)


def _zoom(value):
    _require(type(value) in (str, int) and re.fullmatch(r"[0-9]{1,2}", str(value)))
    return int(value)


def _metadata(meta, fmt, low, high, box, scheme):
    _require(0 <= low <= high <= 19 and fmt in FORMATS.values(), "Unsupported map format")
    _require(meta.get("scheme", scheme) == scheme and meta.get("format", fmt) == fmt
             and _zoom(meta.get("minzoom", low)) == low and _zoom(meta.get("maxzoom", high)) == high)
    for field in ("projection", "crs", "srs"):
        _require(meta.get(field, "EPSG:3857") in ("EPSG:3857", "3857", "webmercator"))
    if "bounds" in meta:
        _require(all(abs(a - b) <= 1e-6 for a, b in zip(bounds(meta["bounds"]), box)))
    if fmt != "pbf":
        return {}
    layers = meta.get("vector_layers")
    _require(type(layers) is list and 0 < len(layers) <= place_vector.MAX_LAYERS)
    schema = {}
    for layer in layers:
        _require(type(layer) is dict)
        name, fields = layer.get("id"), layer.get("fields")
        _require(type(name) is str and name not in schema and type(fields) is dict
                 and len(fields) <= place_vector.MAX_KEYS)
        for label in (name, *fields):
            place_vector.validate_mapping({"roads": {"layer": label}})
        _require(all(type(v) is str and len(v) <= 256 for v in fields.values()))
        schema[name] = tuple(fields)
    return schema


def _directory(raw, header, start, end):
    stream = io.BytesIO(raw)

    def number():
        value = 0
        for shift in range(0, 70, 7):
            b = stream.read(1)
            _require(b and (shift < 63 or b[0] <= 1))
            value |= (b[0] & 127) << shift
            if b[0] < 128:
                return value
        raise ValueError("Invalid directory integer")

    count = number()
    _require(0 < count <= min(65536, len(raw) // 4))
    entries = []
    current = 0
    for i in range(count):
        delta = number()
        current += delta
        _require((not i or delta) and start <= current < end)
        entries.append(tile.Entry(current, 0, 0, 0))
    for i, item in enumerate(entries):
        item.run_length = number()
        stop = entries[i + 1].tile_id if i + 1 < count else end
        _require(item.tile_id + item.run_length <= stop)
    for item in entries:
        item.length = number()
        _require(0 < item.length <= LIMIT)
    prior_end = 0
    for i, item in enumerate(entries):
        offset = number()
        _require(i or offset)
        item.offset = offset - 1 if offset else prior_end
        prior_end = item.offset + item.length
        _require(prior_end <= header["tile_data_length" if item.run_length else "leaf_directory_length"])
    _require(not stream.read(1))
    return entries


class PMIndex:
    """Read only the selected directory branches from a size-bound range reader."""

    def __init__(self, read, size):
        self.read = read
        raw = read(0, 127)
        _require(len(raw) == 127 and raw[:8] == b"PMTiles\x03" and raw[96] <= 1)
        h = self.header = reader.Reader(reader.MemorySource(raw)).header()
        _require(h["internal_compression"] in CODECS and h["tile_compression"] in CODECS
                 and h["tile_type"] in FORMATS, "Unsupported PMTiles codec")
        self.format = FORMATS[h["tile_type"]]
        self.compression = CODECS[h["tile_compression"]]
        self.low, self.high = h["min_zoom"], h["max_zoom"]
        _require(0 <= self.low <= self.high <= 19 and h["center_zoom"] <= 19)
        self.bounds = bounds([h[k + "_e7"] / 1e7 for k in ("min_lon", "min_lat", "max_lon", "max_lat")])
        spans = []
        for name in ("root", "metadata", "leaf_directory", "tile_data"):
            pos, length = h[name + "_offset"], h[name + "_length"]
            if name == "leaf_directory" and not length:
                continue
            _require(127 <= pos < pos + length <= size)
            spans.append((pos, pos + length))
        spans.sort()
        _require(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])))
        _require(h["root_offset"] + h["root_length"] <= 16384 and h["metadata_length"] <= LIMIT)
        self.start = tile.zxy_to_tileid(self.low, 0, 0)
        self.end = tile.zxy_to_tileid(self.high + 1, 0, 0)
        self.root = _directory(self._internal(h["root_offset"], h["root_length"]), h,
                               self.start, self.end)
        counts = (h["tile_contents_count"], h["tile_entries_count"], h["addressed_tiles_count"])
        known = [n for n in counts if n]
        _require(known == sorted(known) and all(n <= self.end - self.start for n in known))
        if all(e.run_length for e in self.root):
            actual = (len({(e.offset, e.length) for e in self.root}), len(self.root),
                      sum(e.run_length for e in self.root))
            _require(all(not n or n == a for n, a in zip(counts, actual)))
        self.metadata = _object(self._internal(h["metadata_offset"], h["metadata_length"]))
        self.schema = _metadata(self.metadata, self.format, self.low, self.high, self.bounds, "xyz")

    def _internal(self, pos, length):
        data = self.read(pos, length)
        _require(len(data) == length)
        return _inflate(data, 4 * LIMIT) if self.header["internal_compression"] == tile.Compression.GZIP else data

    def locate(self, ids):
        found = {}
        seen = set()
        h = self.header

        def visit(entries, keys, end, depth):
            children = {}
            for key in keys:
                item = tile.find_tile(entries, key)
                if item is None:
                    continue
                if item.run_length:
                    found[key] = (h["tile_data_offset"] + item.offset, item.length)
                else:
                    children.setdefault(item, []).append(key)
            if not children:
                return
            for i, item in enumerate(entries):
                if item not in children:
                    continue
                _require(depth < 4 and item.offset not in seen and len(seen) < 512,
                         "Invalid or excessive PMTiles branches")
                seen.add(item.offset)
                stop = entries[i + 1].tile_id if i + 1 < len(entries) else end
                raw = self._internal(h["leaf_directory_offset"] + item.offset, item.length)
                child = _directory(raw, h, item.tile_id, stop)
                _require(child[0].tile_id == item.tile_id)
                visit(child, children[item], stop, depth + 1)

        visit(self.root, ids, self.end, 1)
        return found


def _png(data):
    _require(data.startswith(b"\x89PNG\r\n\x1a\n"))
    pos = 8
    body = bytearray()
    for i in range(4096):
        _require(pos + 12 <= len(data))
        size, kind = struct.unpack_from(">I4s", data, pos)
        stop = pos + 8 + size
        _require(stop + 4 <= len(data) and zlib.crc32(data[pos + 4:stop])
                 == int.from_bytes(data[stop:stop + 4], "big"))
        block = data[pos + 8:stop]
        pos = stop + 4
        if not i:
            _require(kind == b"IHDR" and size == 13)
            w, h, depth, color, codec, mode, interlace = struct.unpack(">IIBBBBB", block)
            channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
            _require(w == h == 256 and channels and codec == mode == 0 and interlace in (0, 1)
                     and (depth in (8, 16) and (color != 3 or depth == 8)
                          or depth in (1, 2, 4) and color in (0, 3)))
        elif kind == b"IDAT":
            body.extend(block)
        elif kind == b"IEND":
            _require(not size and pos == len(data))
            passes = [(256, 256)] if not interlace else [
                (32, 32), (32, 32), (64, 32), (64, 64), (128, 64), (128, 128), (256, 128)]
            rows = [(w * channels * depth + 7) // 8 + 1 for w, h in passes for _ in range(h)]
            raw = _inflate(body, sum(rows), False)
            _require(len(raw) == sum(rows))
            offset = 0
            for row in rows:
                _require(raw[offset] <= 4)
                offset += row
            return
        else:
            _require(kind not in (b"IHDR", b"acTL", b"iCCP", b"zTXt", b"iTXt"))
    raise ValueError("Invalid PNG")


def _jpeg(data):
    _require(data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"))
    pos = 2
    frame = False
    scans = 0
    for _ in range(2048):
        _require(pos + 2 <= len(data) and data[pos] == 255)
        marker = data[pos + 1]
        pos += 2
        if marker == 217:
            _require(scans and pos == len(data))
            return
        size = int.from_bytes(data[pos:pos + 2], "big")
        _require(size >= 2 and pos + size <= len(data))
        if marker in (192, 193, 194):
            _require(not frame and size >= 11 and data[pos + 2:pos + 7] == b"\x08\x01\x00\x01\x00"
                     and data[pos + 7] in (1, 3, 4) and size == 8 + 3 * data[pos + 7])
            frame = True
        elif marker == 218:
            scans += 1
            _require(frame and scans <= 64 and size >= 8)
            match = re.search(rb"\xff[^\x00\xd0-\xd7]", data[pos + size:])
            _require(match and match.start())
            pos += match.start()
        else:
            _require(marker in (196, 219, 221, 254) or 224 <= marker <= 239)
        pos += size
    raise ValueError("Invalid JPEG")


def decode(data, fmt, compression, schema, mapping=None):
    _require(type(data) is bytes and 0 < len(data) <= LIMIT)
    if fmt == "pbf":
        vector = place_vector.read_vector_tile(data, compression=compression, mapping=mapping)
        _require(vector.layers.keys() <= schema.keys(), "Undeclared vector layer")
        return Tile(data, "application/vnd.mapbox-vector-tile", vector)
    if compression == "gzip":
        data = _inflate(data, LIMIT)
    else:
        _require(compression == "raw")
    if fmt == "png":
        _png(data)
        return Tile(data, "image/png")
    _require(fmt == "jpg")
    _jpeg(data)
    return Tile(data, "image/jpeg")


class _MBTiles:
    def __init__(self, stack, path, stream):
        self.path = path
        self.check()
        stream.seek(0)
        header = stream.read(100)
        _require(len(header) == 100 and header.startswith(b"SQLite format 3\0")
                 and header[18:20] == b"\x01\x01", "Expected a closed SQLite file")
        db = self.db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1",
                                       uri=True, check_same_thread=False)
        stack.callback(db.close)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, LIMIT + 1024)
        db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 32)
        db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 16384)
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        tables = set()
        objects = self.query("SELECT type,name,sql FROM sqlite_schema LIMIT 33")
        _require(len(objects) <= 32)
        for kind, name, sql in objects:
            _require(kind in ("table", "index") and (sql is None or
                     not re.search(r"\b(virtual|generated|attach|select|trigger|check|as)\b", sql, re.I)))
            if kind == "table":
                tables.add(name)
        _require(tables == {"tiles", "metadata"})
        _require([r[1] for r in self.query("PRAGMA table_info(metadata)")] == ["name", "value"])
        cols = ("zoom_level", "tile_column", "tile_row", "tile_data")
        _require({r[1] for r in self.query("PRAGMA table_info(tiles)")} == set(cols))
        indexes = self.query("PRAGMA index_list(tiles)")
        _require(any(unique and not partial and tuple(r[2] for r in self.query(
            "SELECT * FROM pragma_index_info(?)", (name,))) == cols[:3]
                     for _, name, unique, _, partial in indexes), "Missing unique tile index")
        meta = {}
        total = 0
        for name, value in self.query("SELECT name,value FROM metadata LIMIT 129"):
            _require(type(name) is str and type(value) is str and name.lower() not in meta)
            total += len(name) + len(value)
            _require(total <= LIMIT and len(meta) < 128)
            meta[name.lower()] = value
        _require(meta.get("name") and "format" in meta and meta.get("spec_version", "1.3") == "1.3")
        if "json" in meta:
            extra = _object(meta["json"])
            _require(not extra.keys() & meta.keys())
            meta.update(extra)
        low = self.query("SELECT min(zoom_level) FROM tiles")[0][0]
        high = self.query("SELECT max(zoom_level) FROM tiles")[0][0]
        _require(type(low) is type(high) is int)
        self.low, self.high = low, high
        self.bounds = bounds(meta["bounds"]) if "bounds" in meta else (-180, -MERCATOR, 180, MERCATOR)
        self.format = meta["format"]
        self.compression = meta.get("compression", "auto" if self.format == "pbf" else "raw")
        _require(self.compression in ("gzip", "raw") or self.format == "pbf" and self.compression == "auto")
        self.schema = _metadata(meta, self.format, low, high, self.bounds, "tms")
        self.metadata = meta

    def check(self):
        for suffix in ("-wal", "-journal", "-shm"):
            _require(not os.path.lexists(str(self.path) + suffix), "Live map database")

    def query(self, sql, args=()):
        steps = iter(range(200))
        self.db.set_progress_handler(lambda: next(steps, None) is None, 1000)
        rows = []
        size = 0
        for row in self.db.execute(sql, args):
            size += sum(len(v) for v in row if isinstance(v, (bytes, str)))
            _require(size <= LIMIT + 1024 and len(rows) < 128)
            rows.append(row)
        return rows

    def get(self, z, x, y):
        rows = self.query("SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? "
                          "AND tile_row=? LIMIT 2", (z, x, (1 << z) - 1 - y))
        _require(len(rows) <= 1 and (not rows or type(rows[0][0]) is bytes))
        return rows[0][0] if rows else None


class Pack:
    def __init__(self, path, rights, *, digest=None, folder=None, mapping=None):
        self.path = local_path(path)
        self.rights = rights
        self._lock = RLock()
        self._stack = ExitStack()
        self._closed = False
        self.folder = folder
        try:
            if folder is None:
                self._file()
            else:
                self._folder(folder)
            _require(digest is None or self.digest == digest, "Map digest changed")
            for key, expected in (("attribution", rights.credit), ("license", rights.licence),
                                  ("source", rights.origin)):
                if key in self.metadata:
                    value = self.metadata[key]
                    _require(isinstance(value, str) and len(value) <= 4096)
                    if rights.permits():
                        _require(value == expected or value in rights.notices, "Review map provenance")
            if "date" in self.metadata:
                stamp = date.fromisoformat(self.metadata["date"])
                _require(rights.snapshot in (None, stamp), "Map date changed")
            self.mapping = None if mapping is None else place_vector.validate_mapping(mapping, self.schema)
            self.verify()
        except BaseException:
            self.close()
            raise

    def _folder(self, spec):
        self._root = _stamp(check_path(self.path, folder=True))
        _require(spec.scheme in ("xyz", "tms") and spec.extension in ("png", "jpeg", "jpg")
                 and spec.projection == "EPSG:3857" and 0 < len(spec.tiles) <= 100000)
        self.bounds = bounds(spec.bounds)
        self._tiles = dict(spec.tiles)
        _require(len(self._tiles) == len(spec.tiles) and all(
            valid_key(k) and re.fullmatch("[a-f0-9]{64}", v) for k, v in spec.tiles))
        self.low, self.high = min(self._tiles)[0], max(self._tiles)[0]
        self.format = "jpg" if spec.extension == "jpeg" else spec.extension
        self.compression = "raw"
        self.schema = {}
        self.metadata = {}
        self.digest = hashlib.sha256(json.dumps(
            [spec.scheme, spec.extension, self.bounds, sorted(spec.tiles)]).encode()).hexdigest()

    def _file(self):
        self.stream, self._verify = self._stack.enter_context(held(self.path))
        size = os.fstat(self.stream.fileno()).st_size
        _require(0 < size <= 1 << 40)
        self.digest = hashlib.file_digest(self.stream, "sha256").hexdigest()
        self._verify()
        if self.path.suffix.lower() == ".mbtiles":
            self.index = _MBTiles(self._stack, self.path, self.stream)
        else:
            self.index = PMIndex(self._read, size)
        self.low, self.high = self.index.low, self.index.high
        self.format, self.bounds = self.index.format, self.index.bounds
        self.schema, self.compression = self.index.schema, self.index.compression
        self.metadata = self.index.metadata

    def verify(self):
        _require(not self._closed, "Map closed")
        if self.folder:
            _require(_stamp(check_path(self.path, folder=True)) == self._root)
        else:
            self._verify()
            if isinstance(self.index, _MBTiles):
                self.index.check()

    def _read(self, offset, length):
        self.stream.seek(offset)
        data = self.stream.read(length)
        _require(len(data) == length)
        return data

    def _get(self, z, x, y):
        if self.folder:
            digest = self._tiles.get((z, x, y))
            if not digest:
                return None
            row = y if self.folder.scheme == "xyz" else (1 << z) - 1 - y
            path = self.path / str(z) / str(x) / f"{row}.{self.folder.extension}"
            with held(path) as (stream, verify):
                data = stream.read(LIMIT + 1)
                verify()
            _require(hashlib.sha256(data).hexdigest() == digest, "Folder tile changed")
            return data
        if isinstance(self.index, _MBTiles):
            return self.index.get(z, x, y)
        key = tile.zxy_to_tileid(z, x, y)
        span = self.index.locate([key]).get(key)
        return self._read(*span) if span else None

    def get(self, z, x, y):
        _require(valid_key((z, x, y)), "Invalid XYZ key")
        with self._lock:
            self.verify()
            if not self.rights.permits():
                raise PermissionError("Map rights required")
            data = self._get(z, x, y) if self.low <= z <= self.high else None
            self.verify()
            if data is not None:
                return decode(data, self.format, self.compression, self.schema, self.mapping)

    def close(self):
        with self._lock:
            self._closed = True
            self._stack.close()


@contextmanager
def open_pack(path, rights: Rights, **options):
    try:
        pack = Pack(path, rights, **options)
    except (sqlite3.Error, TypeError, OverflowError, KeyError, RecursionError):
        raise ValueError("Invalid map pack") from None
    try:
        yield pack
    finally:
        pack.close()
