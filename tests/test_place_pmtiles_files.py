import gzip
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest

import build
from src.core.geo.pmtiles import reader, tile, writer

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "__init__.py": (111, "3e97c43913c07fabe6659d67bf6500a0d44901f31469d8db474366a7e06d739c"),
    "reader.py": (2480, "a0f12fc75f5a6fc4950d90ecdec976f07c6366e0eaf28232a1dd413935b55b0e"),
    "tile.py": (8525, "3b72e470e5d953fa588d03582422b0daadbfc82273df19fe0c7c1b78f0f4a558"),
    "writer.py": (4295, "57525685fccb4057984427002f2eef8ddf99563a050d7c027b997f3e423d815c"),
}


def test_wheel_inventory():
    package = ROOT / "src/core/geo/pmtiles"
    assert {p.name for p in package.iterdir() if p.name != "__pycache__"} == set(FILES)
    for name, expected in FILES.items():
        data = (package / name).read_bytes().replace(b"\r\n", b"\n")
        assert (len(data), sha256(data).hexdigest()) == expected


def test_frozen_notice(monkeypatch):
    monkeypatch.setattr("scripts.build_installer.radio_options", list)
    maps = ROOT / "src/config/maps"
    notice = (maps / "PMTiles-LICENSE.txt").read_bytes().replace(b"\r\n", b"\n")
    assert sha256(notice[:1713]).hexdigest() == (
        "0371c38f338835f7fc13ed71176f3d92144e22c8b736a31cced57adbbeb647b3")
    assert b"32248f65ac1bb19f1e03ed196b82aec3c296f29af04824a9158ab2479ebb59d7" in notice
    assert b"ec3d69a55220793cb4b2074ebe202df25f9cb417" in notice
    for onedir in (True, False):
        args = build._assemble_command(onedir, available=lambda _: False)
        assert any(a == "--add-data" and b in {f"{maps}{s}src/config/maps" for s in ":;"}
                   for a, b in zip(args, args[1:]))


def test_round_trip():
    output = BytesIO()
    pack = writer.Writer(output)
    for i in (0, 1, 3):
        pack.write_tile(i, b"same" if i < 2 else b"other")
    pack.finalize(dict(tile_type=tile.TileType.PNG, tile_compression=tile.Compression.NONE),
                  {"name": "Example"})
    source = reader.MemorySource(output.getvalue())
    result = reader.Reader(source)
    assert result.header()["version"] == 3
    assert result.header()["tile_entries_count"] == 2
    assert result.metadata() == {"name": "Example"}
    assert result.get(0, 0, 0) == result.get(1, 0, 0) == b"same"
    assert result.get(1, 0, 1) is None
    assert result.get(1, 1, 1) == b"other"


def test_sparse_gzip_round_trip():
    shared = gzip.compress(b"roads", mtime=0)
    tiles = [
        ((0, 0, 0), shared),
        ((1, 1, 1), gzip.compress(b"water", mtime=0)),
        ((19, 1234, 5678), shared),
    ]
    output = BytesIO()
    pack = writer.Writer(output)
    for xyz, payload in tiles:
        pack.write_tile(tile.zxy_to_tileid(*xyz), payload)
    pack.finalize(dict(tile_type=tile.TileType.MVT, tile_compression=tile.Compression.GZIP),
                  {"attribution": "Synthetic example"})

    source = reader.MemorySource(output.getvalue())
    result = reader.Reader(source)
    header = result.header()
    assert header["tile_compression"] == tile.Compression.GZIP
    assert (header["min_zoom"], header["max_zoom"]) == (0, 19)
    assert header["addressed_tiles_count"] == 3
    assert header["tile_contents_count"] == 2
    assert result.metadata()["attribution"] == "Synthetic example"
    assert list(reader.all_tiles(source)) == tiles
    assert result.get(19, 1234, 5678) == shared
    assert result.get(19, 1234, 5679) is None


@pytest.mark.parametrize(("prefix", "error"), [
    (b"Invalid\x03", tile.MagicNumberNotFound),
    (b"PMTiles\x02", tile.SpecVersionUnsupported),
])
def test_rejects_invalid_header(prefix, error):
    source = reader.MemorySource(prefix.ljust(127, b"\x00"))
    with pytest.raises(error):
        reader.Reader(source).header()
