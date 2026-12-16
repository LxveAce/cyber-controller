"""Synthetic MVT payloads for local street rendering."""

import gzip
import math
import struct

import pytest

from src.core.geo import place_vector as vector
from src.core.geo.place_vector import Label, VectorTileError, read_vector_tile, validate_mapping


def _n(value):
    if value < 128:
        return bytes([value])
    return bytes([128 | (value % 128)]) + _n(value // 128)


def _field(number, body):
    return _n(number * 8 + 2) + _n(len(body)) + body


def _string(text):
    return _field(1, text.encode())


def _layer(name, *features, extent=256, keys=(), values=(), version=2):
    return _field(3, b"\x78" + _n(version) + _string(name)
                  + b"".join(_field(2, feature) for feature in features)
                  + b"".join(_field(3, key.encode()) for key in keys)
                  + b"".join(_field(4, value) for value in values)
                  + b"\x28" + _n(extent))


def _feature(kind, geometry, tags=()):
    props = _field(2, b"".join(map(_n, tags))) if tags else b""
    return props + b"\x18" + _n(kind) + _field(4, geometry)


def _geometry(kind, *paths):
    x = y = 0
    words = []
    for path in paths:
        words.append(8 * len(path) + 1 if kind == 1 else 9)
        for i, (u, v) in enumerate(path):
            if i == 1 and kind != 1:
                words.append(8 * (len(path) - 1) + 2)
            for d in (u - x, v - y):
                words.append(abs(d) * 2 - int(d < 0))
            x, y = u, v
        if kind == 3:
            words.append(15)
    return b"".join(map(_n, words))


def _point(x, y, value=0):
    return _feature(1, _geometry(1, [(x, y)]), (0, value))


def _box(a, b, c, d):
    return [(a, b), (c, b), (c, d), (a, d)]


@pytest.mark.parametrize("compression", ["raw", "gzip"])
def test_streets_at_tile_edges_and_independent_layer_extents(compression):
    road = _geometry(2, [(-32, 128), (544, 128)], [(64, 0), (64, 512)])
    water = _geometry(3, _box(-100, -100, 4200, 4200), _box(1024, 1024, 3072, 3072)[::-1])
    buildings = _geometry(3, _box(48, 48, 80, 80), _box(0, 0, 4, 4))
    raw = (_layer("roads", _feature(2, road, (0, 0)), extent=512,
                  keys=["name"], values=[_string("South Street")])
           + _layer("water", _feature(3, water), extent=4096)
           + _layer("buildings", _feature(3, buildings), extent=64)
           + _layer("places", _point(0, 0), _point(511, 511, 1), extent=512,
                    keys=["name"], values=[_string("Port"), _string("Hill")]))
    data = gzip.compress(raw) if compression == "gzip" else raw
    tile = read_vector_tile(data, compression=compression)
    assert tile == read_vector_tile(data)
    assert tile.gl_bytes == raw
    assert tile.losses == {}
    assert tile.canvas.lines == (((0, 64), (256, 64)), ((32, 0), (32, 256)))
    lake, block, corner = tile.canvas.polygons
    assert lake.layer == "water"
    assert lake.exterior[0] == lake.exterior[-1]
    assert set(lake.exterior) == set(_box(0, 0, 256, 256))
    assert lake.holes == (((64, 192), (192, 192), (192, 64), (64, 64), (64, 192)),)
    assert block.layer == corner.layer == "buildings"
    assert set(block.exterior) == set(_box(192, 192, 256, 256))
    assert set(corner.exterior) == set(_box(0, 0, 16, 16))
    assert tile.canvas.labels == (Label("Port", 0, 0), Label("Hill", 255.5, 255.5))


def test_no_bridge_between_clipped_lines_or_fill_from_an_offscreen_hole():
    route = _geometry(2, [(-3, -3), (64, 64), (320, 64), (320, 128), (128, 128)],
                      [(-1, 0), (-1, 100)], [(0, 256), (256, 256)])
    lake = _geometry(3, _box(-64, -64, 300, 300), _box(-32, 16, 16, 32)[::-1],
                     _box(270, 100, 280, 150)[::-1])
    outside = _geometry(3, _box(256, 12, 260, 32))
    tile = read_vector_tile(_layer("roads", _feature(2, route))
                            + _layer("water", _feature(3, lake), _feature(3, outside)))
    assert tile.canvas.lines == (((0, 0), (64, 64), (256, 64)),
                                 ((256, 128), (128, 128)), ((0, 256), (256, 256)))
    polygon, = tile.canvas.polygons
    hole, = polygon.holes
    assert set(hole) == set(_box(0, 16, 16, 32))
    assert hole[0] == hole[-1]


def test_island_within_a_hole_has_its_own_exterior():
    coast = _geometry(3, _box(0, 0, 256, 256), _box(16, 16, 240, 240)[::-1],
                      _box(64, 64, 128, 128))
    lake, island = read_vector_tile(_layer("water", _feature(3, coast))).canvas.polygons
    assert len(lake.holes) == 1 and not island.holes
    assert set(island.exterior) == set(_box(64, 64, 128, 128))


def test_sparse_labels_glyph_coverage_and_omissions():
    towns = _layer("places", _point(0, 0), _point(63, 63), _point(64, 64, 1),
                   _point(256, 100), _point(0, 256), _point(-1, 1), _point(128, 128, 2),
                   _feature(1, _geometry(1, [(80, 80)])), keys=["name"],
                   values=[_string("Ås"), _string("Ὄρος"), _string("京都")])
    road = _layer("roads", _feature(2, _geometry(2, [(2, 5), (5, 5)]), (0, 0)),
                  keys=["name"], values=[_string("道")])
    tile = read_vector_tile(towns + road)
    assert tile.canvas.labels == (Label("Ås", 0, 0), Label("Ὄρος", 64, 64))
    assert tile.canvas.lines == (((2, 5), (5, 5)),)
    assert tile.losses == {"thinned_labels": 1, "outside_labels": 3,
                           "missing_labels": 1, "unsupported_labels": 2}
    assert "京都".encode() not in tile.gl_bytes and "道".encode() not in tile.gl_bytes
    assert read_vector_tile(tile.gl_bytes).canvas == tile.canvas


def test_only_mapped_geometry_and_field_survive_gl_rebuild():
    line = _geometry(2, [(0, 0), (1, 2)])
    raw = (_layer("paths", b"\x08\x2a" + _feature(2, line, (0, 0, 1, 1)),
                  _point(3, 4), keys=["private", "name:en"],
                  values=[_string("Unrelated"), _string("Main"), _string("Unused")])
           + _layer("other", _point(0, 0), keys=["other"], values=[_string("Private")]))
    mapping = {"roads": {"layer": "paths", "label": "name:en"}}
    schema = read_vector_tile(raw).layers
    assert validate_mapping(mapping, schema) == mapping
    tile = read_vector_tile(raw, mapping=mapping)
    assert tile.losses == {"unsupported_features": 2}
    assert tile.gl_bytes == _layer("roads", _feature(2, line, (0, 0)),
                                   keys=["name"], values=[_string("Main")])
    assert tile.layers == {"paths": ("private", "name:en"), "other": ("other",)}
    assert "paths" not in repr(tile) and "Main" not in repr(tile)
    assert read_vector_tile(_layer("other"), mapping=mapping).gl_bytes == b""


def test_mapped_places_multipoint_and_unlabelled_roads():
    data = (_layer("city", _feature(1, _geometry(1, [(0, 0), (90, 90)]), (0, 0)),
                   values=[_string("A")], keys=["title"])
            + _layer("track", _feature(2, _geometry(2, [(0, 0), (10, 10)]))))
    tile = read_vector_tile(data, mapping={"places": {"layer": "city", "label": "title"},
                                           "roads": {"layer": "track"}})
    assert tile.canvas.labels == (Label("A", 0, 0), Label("A", 90, 90))
    assert not tile.losses
    assert read_vector_tile(tile.gl_bytes).canvas == tile.canvas


@pytest.mark.parametrize("mapping", [
    {}, [], {"roads": "road"}, {"style": {"layer": "roads"}},
    {"water": {"layer": "pond", "label": "field"}}, {"places": {"layer": "town"}},
    {"roads": {"layer": "ways", "paint": "script"}}, {"roads": {"layer": "https://host"}},
    {"roads": {"layer": "ways", "label": ["get", "name"]}},
    {"roads": {"layer": "__proto__"}}, {"roads": {"layer": "javascript:run"}},
    {"roads": {"layer": "r"}, "water": {"layer": "r"}},
])
def test_mapping_is_data_only(mapping):
    with pytest.raises(VectorTileError):
        read_vector_tile(_layer("roads"), mapping=mapping)


def test_pack_schema_and_sparse_feature_missing_fields_are_visible():
    with pytest.raises(VectorTileError, match="Missing mapped layer"):
        validate_mapping({"roads": {"layer": "ways"}}, {})
    with pytest.raises(VectorTileError, match="Missing mapped label"):
        validate_mapping({"places": {"layer": "town", "label": "title"}}, {"town": ("en",)})
    with pytest.raises(VectorTileError, match="Invalid mapped layer fields"):
        validate_mapping({"places": {"layer": "town", "label": "title"}}, {"town": "subtitle"})
    tile = read_vector_tile(_layer("places", _feature(1, b"\x09\x00\x00")))
    assert tile.losses == {"missing_labels": 1}
    assert not tile.gl_bytes and not tile.canvas.labels


@pytest.mark.parametrize("data,reason", [
    (b"", "Empty"),
    (b"\x80", "varint"),
    (b"\x9a\x00\x00", "varint"),
    (b"\x1a\xff\xff\xff\xff\x10", "varint"),
    (b"\x1a\xff\xff\xff\xff\x0f", "Truncated"),
    (_field(3, b"\x78" + b"\xff" * 9 + b"\x02"), "varint"),
    (_field(3, b"\x78" + b"\x80" * 10 + b"\x00"), "varint"),
    (_field(3, _string("roads") + b"\x78\x02"), "Missing layer"),
    (_field(3, b"\x28\x01\x78\x02"), "Missing layer"),
    (_field(3, _string("roads") + b"\x28\x01"), "Missing layer"),
    (_field(3, _string("roads") * 2), "Duplicate layer"),
    (_layer("a") * 2, "Duplicate vector layer"),
    (_layer("a", extent=0), "extent"),
    (_layer("a", extent=vector.MAX_EXTENT + 1), "extent"),
    (_layer("a", version=1), "version"),
    (_layer("a", keys=["x", "x"]), "Duplicate layer key"),
    (_layer("a", values=[b""]), "Missing vector value"),
    (_layer("a", values=[_string("a") * 2]), "Multiple fields"),
    (_layer("a", values=[b"\x38\x02"]), "boolean"),
    (_layer("a", values=[b"\x15" + struct.pack("<f", math.inf)]), "Non-finite"),
    (_layer("a", values=[b"\x19" + struct.pack("<d", math.nan)]), "Non-finite"),
    (_layer("roads", b"\x18\x02"), "Missing"),
    (_layer("roads", _field(4, b"\x09\x00\x00")), "Missing"),
    (_layer("roads", b"\x18\x02" * 2), "Duplicate feature"),
    (_layer("roads", b"\x1a\x01\x02"), "wire type"),
    (_layer("roads", _point(0, 0)), "Missing feature"),
    (_layer("roads", _feature(1, b"\x09\x00\x00", [0])), "varint"),
    (_layer("roads", _feature(1, b"\x09\x00\x00", [0, 0] * 2),
            keys=["x"], values=[_string("a")]), "duplicate feature tags"),
    (_layer("roads", _point(1, 2, 1), keys=["x"], values=[_string("a")]), "Missing feature"),
    (_layer("roads") + _field(7, b"other"), "Unexpected"),
])
def test_reject_bad_messages_even_outside_style(data, reason):
    with pytest.raises(VectorTileError, match=reason):
        read_vector_tile(data)


@pytest.mark.parametrize("data", [
    b"\xff", b"Name\x00", b"Name\n", b"<script>alert(1)</script>", b"//example.invalid",
    b"JAvaScript:run()", b"data:image/png", b"file:///path", b"{z}", "a\u202eb".encode(),
    b"a" * (vector.MAX_STRING_BYTES + 1),
])
def test_reject_unsafe_unselected_text_without_echo(data):
    with pytest.raises(VectorTileError) as caught:
        read_vector_tile(_layer("private", values=[_field(1, data)]))
    assert data not in str(caught.value).encode()
    assert "private" not in str(caught.value)


def test_all_scalar_types_checked_but_never_forwarded():
    values = [b"\x15" + struct.pack("<f", 3.5), b"\x19" + struct.pack("<d", 1.0),
              b"\x20" + _n(2**64 - 1), b"\x28\x00", b"\x30\x01", b"\x38\x01"]
    tile = read_vector_tile(_layer("places", _point(2, 3), keys=["name"], values=values))
    assert not tile.gl_bytes
    assert tile.losses == {"missing_labels": 1}


@pytest.mark.parametrize("kind,geometry", [
    (0, b"\x09\x00\x00"), (4, b"\x09\x00\x00"), (1, b"\x09\x00"),
    (1, b"\x01"), (1, b"\x09\x00\x00" * 2), (1, b"\x0f"),
    (1, _geometry(1, [(513, 0)])), (2, _geometry(2, [(-256, 0), (-257, 0)])),
    (2, b"\x09\x00\x00"), (2, b"\x09\x00\x00\x0a\x00\x00"),
    (2, b"\x11\x00\x00\x02\x02\x0a\x02\x02"),
    (3, _geometry(3, [(0, 0), (10, 10)])),
    (3, _geometry(3, [(0, 0), (1, 1), (2, 2)])),
    (3, _geometry(3, _box(0, 0, 24, 24))[:-1]),
    (3, _geometry(3, _box(0, 0, 24, 24))[:-1] + b"\x17"),
    (3, _geometry(3, _box(0, 0, 24, 24)[::-1])),
    (3, _geometry(3, _box(0, 0, 24, 24) + [(0, 0)])),
    (3, _geometry(3, [(0, 0), (20, 0), (10, 10), (20, 20), (10, 10), (0, 20)])),
    (3, _geometry(3, [(0, 0), (20, 0), (10, 0), (10, 10), (0, 10)])),
    (3, _geometry(3, [(0, 0), (20, 0), (0, 20), (10, 20)])),
    (3, _geometry(3, _box(1, 1, 20, 20), _box(30, 30, 40, 40)[::-1])),
    (3, _geometry(3, _box(1, 1, 20, 20), _box(10, 10, 30, 15)[::-1])),
    (3, _geometry(3, _box(1, 1, 20, 20), _box(10, 10, 30, 15))),
    (3, _geometry(3, _box(1, 1, 20, 20), _box(2, 2, 18, 18))),
    (3, _geometry(3, _box(1, 1, 20, 20), _box(2, 2, 18, 18)[::-1], _box(3, 3, 8, 8)[::-1])),
])
def test_reject_invalid_geometry_before_returning_partial_output(kind, geometry):
    good = _layer("places", _point(1, 2), keys=["name"], values=[_string("City")])
    with pytest.raises(VectorTileError):
        read_vector_tile(good + _layer("unknown", _feature(kind, geometry)))


def test_gzip_framing_declared_compression_and_size_limits():
    data = _layer("water")
    zipped = gzip.compress(data)
    for corrupt in (zipped[:-1], zipped + b"trailing", zipped * 2,
                    zipped[:-8] + b"\0" * 8, gzip.compress(b"")):
        with pytest.raises(VectorTileError):
            read_vector_tile(corrupt)
    for payload, codec in [(data, "gzip"), (zipped, "raw"), (data, "brotli")]:
        with pytest.raises(VectorTileError):
            read_vector_tile(payload, compression=codec)
    with pytest.raises(VectorTileError, match="expansion"):
        read_vector_tile(gzip.compress(b"a" * (vector.MAX_EXPANDED_BYTES + 1)))
    with pytest.raises(VectorTileError, match="oversized"):
        read_vector_tile(b"x" * (vector.MAX_TILE_BYTES + 1))


def test_limits_apply_before_traversing_large_collections():
    with pytest.raises(VectorTileError, match="layers"):
        read_vector_tile(b"".join(_layer(str(i)) for i in range(vector.MAX_LAYERS + 1)))
    with pytest.raises(VectorTileError, match="keys"):
        read_vector_tile(_layer("a", keys=map(str, range(vector.MAX_KEYS + 1))))
    with pytest.raises(VectorTileError, match="values"):
        read_vector_tile(_layer("a", values=[b"\x38\x00"] * (vector.MAX_VALUES + 1)))
    with pytest.raises(VectorTileError, match="tags"):
        size = vector.MAX_TAGS + 1
        tags = [n for i in range(size) for n in (i, 0)]
        read_vector_tile(_layer("a", _feature(1, b"\x09\x00\x00", tags),
                                keys=map(str, range(size)), values=[_string("A")]))
    with pytest.raises(VectorTileError, match="features"):
        read_vector_tile(_layer("a", *([b""] * (vector.MAX_FEATURES + 1))))
    with pytest.raises(VectorTileError, match="command limit"):
        read_vector_tile(_layer("a", _feature(1, _n(8 * (vector.MAX_COMMANDS + 1) + 1))))


def test_feature_and_command_limits_span_layers():
    point = _feature(1, b"\x09\x00\x00")
    many = [point] * (vector.MAX_FEATURES // 2 + 1)
    with pytest.raises(VectorTileError, match="features"):
        read_vector_tile(_layer("a", *many) + _layer("b", *many))
    count = vector.MAX_COMMANDS // 2 + 1
    points = _feature(1, _n(count * 8 + 1) + b"\x00\x00" * count)
    with pytest.raises(VectorTileError, match="command limit"):
        read_vector_tile(_layer("a", points) + _layer("b", points))


def test_table_and_property_limits_span_layers():
    values = [b"\x38\x00"] * vector.MAX_VALUES
    layers = vector.MAX_TILE_VALUES // vector.MAX_VALUES + 1
    with pytest.raises(VectorTileError, match="values"):
        read_vector_tile(b"".join(_layer(str(i), values=values) for i in range(layers)))
    keys = [str(i) for i in range(vector.MAX_TAGS)]
    tags = [n for i in range(vector.MAX_TAGS) for n in (i, 0)]
    points = [_feature(1, b"\x09\x00\x00", tags)] * (vector.MAX_TILE_TAGS // len(tags) + 1)
    with pytest.raises(VectorTileError, match="tags"):
        read_vector_tile(b"".join(_layer(str(i), *points, keys=keys, values=[b"\x38\x00"])
                                  for i in range(2)))


def test_polygon_comparison_limit_on_many_aligned_edges():
    boundary = [(0, 0)] + [(10, y) for y in range(1500)] + [(0, 1500)]
    with pytest.raises(VectorTileError, match="complexity"):
        read_vector_tile(_layer("water", _feature(3, _geometry(3, boundary)), extent=2048))
