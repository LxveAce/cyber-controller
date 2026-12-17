import gzip
import io
import json
import sqlite3
import struct
import zlib
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from src.core.geo import place_packs as packs
from src.core.geo.pmtiles import tile, writer

RIGHTS = packs.Rights("local", "1", "Survey", "Cartographer", "CC0", True, True)
BOX = (-180, -85, 180, 85)
LAYERS = {"vector_layers": [{"id": "roads", "fields": {}}]}
ROAD = bytes.fromhex("1a 18 7802 0a05 726f616473 120a 1802 2206 090202 0a0c0c 288002")


def png(color=0, size=256):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\0" + bytes([color]) * size) * size)) + chunk(b"IEND", b""))


def jpeg(level=1):
    def segment(tag, body):
        return bytes([255, tag]) + struct.pack(">H", len(body) + 2) + body
    table = b"\x01" + bytes(16)
    return (b"\xff\xd8" + segment(219, b"\0" + bytes([level]) * 64)
            + segment(192, bytes.fromhex("08 0100 0100 01 011100"))
            + segment(196, b"\0" + table + b"\x10" + table)
            + segment(218, bytes.fromhex("010100003f00")) + bytes(256) + b"\xff\xd9")


def pm(data, fmt="png", *, compressed=False, meta=None):
    output = io.BytesIO()
    w = writer.Writer(output)
    for key, payload in sorted(data.items()):
        w.write_tile(key, payload)
    kind = {"png": tile.TileType.PNG, "jpg": tile.TileType.JPEG, "pbf": tile.TileType.MVT}[fmt]
    w.finalize(dict(tile_type=kind, min_lat_e7=-850000000, max_lat_e7=850000000,
                    tile_compression=tile.Compression.GZIP if compressed else tile.Compression.NONE),
               meta if meta is not None else LAYERS if fmt == "pbf" else {})
    return output.getvalue()


def mb(path, data, fmt="png", *, index=True):
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE metadata(name TEXT,value TEXT);"
                     "CREATE TABLE tiles(zoom_level INTEGER,tile_column INTEGER,tile_row INTEGER,tile_data BLOB);")
    if index:
        db.execute("CREATE UNIQUE INDEX grid ON tiles(zoom_level,tile_column,tile_row)")
    db.executemany("INSERT INTO metadata VALUES(?,?)", [
        ("format", fmt), ("name", "External"), ("json", json.dumps(LAYERS if fmt == "pbf" else {}))])
    for key, payload in data.items():
        z, x, y = tile.tileid_to_zxy(key)
        db.execute("INSERT INTO tiles VALUES(?,?,?,?)", (z, x, (1 << z) - 1 - y, payload))
    db.commit()
    db.close()


@pytest.mark.parametrize("suffix", ["pmtiles", "mbtiles"])
@pytest.mark.parametrize("fmt,a,b", [
    ("png", png(), png(1)), ("jpg", jpeg(), jpeg(2)),
    ("pbf", gzip.compress(ROAD), gzip.compress(ROAD.replace(b"\x0c", b"\x08")))],
    ids=["png", "jpeg", "vector"])
def test_local_sources(tmp_path, suffix, fmt, a, b):
    path = tmp_path / ("foreign." + suffix)
    data = {0: a, 1: a, 2: b, 4: a}
    if suffix == "pmtiles":
        path.write_bytes(pm(data, fmt, compressed=fmt == "pbf"))
    else:
        mb(path, data, fmt)
    digest = sha256(path.read_bytes()).hexdigest()
    with packs.open_pack(path, RIGHTS, digest=digest) as pack:
        assert pack.get(0, 0, 0).data == pack.get(1, 0, 0).data == pack.get(1, 1, 0).data == a
        assert pack.get(1, 0, 1).data == b
        assert pack.get(1, 1, 1) is None
        if fmt == "pbf":
            assert pack.get(0, 0, 0).vector.canvas.lines == (((1, 1), (7, 7)),)
        with pytest.raises(ValueError):
            pack.get(1, -1, 0)
    with pytest.raises(ValueError):
        pack.get(0, 0, 0)
    assert sha256(path.read_bytes()).hexdigest() == digest


@pytest.mark.parametrize("scheme,row", [("xyz", 0), ("tms", 1)])
def test_folder(tmp_path, scheme, row):
    path = tmp_path / "1" / "0" / f"{row}.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(png())
    folder = packs.Folder(scheme, "png", BOX, (((1, 0, 0), sha256(png()).hexdigest()),))
    with packs.open_pack(tmp_path, RIGHTS, folder=folder) as pack:
        assert pack.get(1, 0, 0).data == png()
        assert pack.get(1, 0, 1) is None
        path.write_bytes(png(2))
        with pytest.raises(ValueError):
            pack.get(1, 0, 0)


def test_unsafe_names_before_lookup(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "lstat", lambda *_: pytest.fail("filesystem lookup"))
    for path in ("//host/share/x", "https://example.invalid", tmp_path / "NUL.txt",
                 tmp_path / ".." / "tile", tmp_path / "{y}"):
        with pytest.raises(ValueError):
            with packs.open_pack(path, RIGHTS):
                pytest.fail()


def test_rights_and_file_identity(tmp_path):
    path = tmp_path / "local.pmtiles"
    path.write_bytes(pm({0: png()}))
    with pytest.raises(ValueError), packs.open_pack(path, RIGHTS, digest="bad"):
        pytest.fail()
    with packs.open_pack(path, replace(RIGHTS, licence="unknown")) as pack:
        assert pack.format == "png"
        with pytest.raises(PermissionError):
            pack.get(0, 0, 0)
    with packs.open_pack(path, RIGHTS) as pack:
        with path.open("ab") as stream:
            stream.write(b"!")
        with pytest.raises(ValueError):
            pack.get(0, 0, 0)


@pytest.mark.parametrize("problem", ["wal", "view", "index", "duplicate", "projection", "trigger"])
def test_unsafe_database(tmp_path, problem):
    path = tmp_path / "local.mbtiles"
    mb(path, {0: png()}, index=problem != "index")
    if problem == "wal":
        Path(str(path) + "-wal").touch()
    elif problem != "index":
        db = sqlite3.connect(path)
        db.execute({"view": "CREATE VIEW v AS SELECT * FROM tiles",
                    "trigger": "CREATE TRIGGER t AFTER INSERT ON tiles BEGIN SELECT 1; END",
                    "duplicate": "INSERT INTO metadata VALUES('name','again')",
                    "projection": "INSERT INTO metadata VALUES('crs','EPSG:4326')"}[problem])
        db.commit()
        db.close()
    with pytest.raises(ValueError), packs.open_pack(path, RIGHTS):
        pytest.fail()


@pytest.mark.parametrize("offset,value", [(0, 0), (7, 4), (15, 255), (71, 255), (72, 9),
                                          (97, 3), (98, 4), (99, 5), (101, 20)])
def test_invalid_header(tmp_path, offset, value):
    path = tmp_path / "bad.pmtiles"
    data = bytearray(pm({0: png()}))
    data[offset] = value
    path.write_bytes(data)
    with pytest.raises(ValueError), packs.open_pack(path, RIGHTS):
        pytest.fail()


def test_raw_directory_and_loop(tmp_path):
    path = tmp_path / "raw.pmtiles"
    data = pm({0: png()})
    h = tile.deserialize_header(data)
    root = gzip.decompress(data[127:h["metadata_offset"]])
    h.update(internal_compression=tile.Compression.NONE, root_length=len(root), metadata_length=2)
    raw = bytearray(data)
    raw[127:127 + len(root)] = root
    pos = h["metadata_offset"]
    raw[pos:pos + 2] = b"{}"
    raw[:127] = tile.serialize_header(h)
    path.write_bytes(raw)
    with packs.open_pack(path, RIGHTS) as pack:
        assert pack.get(0, 0, 0).data == png()
    pointer = bytes([1, 0, 0, 5, 1])
    h.update(root_length=5, leaf_directory_length=5, leaf_directory_offset=132)
    raw[127:137] = pointer * 2
    raw[:127] = tile.serialize_header(h)
    path.write_bytes(raw)
    with packs.open_pack(path, RIGHTS) as pack, pytest.raises(ValueError):
        pack.get(0, 0, 0)


@pytest.mark.parametrize("payload", [png(size=257), png()[:-4], b"bad", gzip.compress(bytes(2 << 20))],
                         ids=["dimensions", "truncated", "bad", "expansion"])
def test_bad_payload(tmp_path, payload):
    path = tmp_path / "bad.pmtiles"
    path.write_bytes(pm({0: payload}, compressed=payload.startswith(b"\x1f")))
    with packs.open_pack(path, RIGHTS) as pack, pytest.raises(ValueError):
        pack.get(0, 0, 0)
