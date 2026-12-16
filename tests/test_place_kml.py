"""Synthetic overlays and in-memory archives only."""

from dataclasses import replace
import hashlib
from io import BytesIO
import stat
import struct
from xml.etree import ElementTree as ET
import zipfile
import zlib

import pytest

from src.core.geo import place_kml as kml
from src.core.geo.place_geometry import Feature, Leg
from src.core.geo.place_kml import KmlFeature, read_archive, read_kml, read_kmz, write_kml, write_kmz
from src.core.geo.place_record import Clock, Geometry, Position


NS = {"": "http://www.opengis.net/kml/2.2"}
GX = "http://www.google.com/kml/ext/2.2"
POINT = "<Point><coordinates>12,0</coordinates></Point>"
TRACK = """<gx:Track><altitudeMode>absolute</altitudeMode>
<when>1970-01-01T01:00:00+01:00</when><when>1970-01-01T01:00:01.125+01:00</when>
<gx:coord>12 0 -1</gx:coord><gx:coord>13 4 0</gx:coord></gx:Track>"""


def document(content):
    return f'<kml xmlns="{NS[""]}" xmlns:gx="{GX}"><Document>{content}</Document></kml>'.encode()


def placemark(content):
    return document(f"<Placemark>{content}</Placemark>")


def archive(*files, method=zipfile.ZIP_DEFLATED):
    data = BytesIO()
    with zipfile.ZipFile(data, "w", compression=method) as output:
        for name, payload in files:
            output.writestr(name, payload)
    return data.getvalue()


@pytest.mark.parametrize("write,read", [(write_kml, read_kml), (write_kmz, read_kmz)])
def test_labels_credit_and_timed_track_as_portable_line_and_points(write, read):
    review = read_kml(placemark(
        "<name>East &amp; West &lt; 5 &gt; 2 \"α\"</name>"
        '<ExtendedData><Data name="credit"><value>A &amp; B</value></Data>'
        '<Data name="role"><value>receiver</value></Data></ExtendedData>' + TRACK))
    assert not review.losses
    leg, = review.items
    first, last = leg.vertices
    assert first.label == 'East & West < 5 > 2 "α"'
    assert first.credit == last.credit == "A & B"
    assert first.position.geometry.coordinates == (12, 0)
    assert first.position.role == "receiver"
    assert (first.position.altM, last.position.altM, last.position.datum) == (-1, 0, "msl")
    assert first.time.observedUtcMs == 0 and first.time.offsetMs == 3600000
    assert last.time.observedUtcMs == 1125 and last.time.segment == first.time.segment
    result = write(review.items)
    saved = read(result.data)
    assert not result.losses and not saved.losses
    assert saved.digest == hashlib.sha256(result.data).hexdigest()
    assert saved.items == review.items
    raw = result.data if read is read_kml else read_archive(result.data)["doc.kml"]
    assert b"East &amp; West &lt; 5 &gt; 2" in raw
    root = ET.fromstring(raw)
    assert root.findtext(".//LineString/coordinates", namespaces=NS) == "12.0,0.0 13.0,4.0"
    assert [t.text for t in root.findall(".//TimeStamp/when", NS)] == [
        "1970-01-01T00:00:00Z", "1970-01-01T00:00:01.125Z"]
    assert root.findtext(".//Point/altitudeMode", namespaces=NS) == "absolute"
    assert root.findtext(".//Point/coordinates", namespaces=NS) == "12.0,0.0,-1.0"
    assert b"gx:Track" not in raw


def test_area_hole_span_and_allowlisted_properties():
    body = """<TimeSpan><begin>1970-01-01T00:00:00Z</begin><end>1970-01-01T00:00:03Z</end></TimeSpan>
    <ExtendedData><Data name="sourceAlias"><value>a2</value></Data>
    <Data name="privateNote"><value>omitted</value></Data>
    <Data name="accuracyM"><value>4.5</value></Data>
    <Data name="errorBasis"><value>reported</value></Data></ExtendedData>
    <Polygon><outerBoundaryIs><LinearRing><coordinates>0,0 6,0 6,6 0,6 0,0</coordinates>
    </LinearRing></outerBoundaryIs><innerBoundaryIs><LinearRing>
    <coordinates>1,1 1,2 2,2 2,1 1,1</coordinates>
    </LinearRing></innerBoundaryIs></Polygon>"""
    review = read_kml(placemark(body))
    assert review.losses == {"unknown_properties": 1}
    area, = review.items
    assert area.time.observedUtcMs is None
    assert (area.time.validFromUtcMs, area.time.validToUtcMs) == (0, 3000)
    assert area.position.geometry.coordinates[1][2] == (2, 2)
    assert area.position.accuracyM == 4.5 and area.source_alias == "a2"
    result = write_kml([area])
    assert b"omitted" not in result.data and b"TimeSpan" in result.data
    assert read_kml(result.data).items == (area,)


def test_track_breaks_and_dateline_are_preserved_without_bridging():
    data = placemark(f"<gx:MultiTrack>{TRACK}{TRACK}</gx:MultiTrack>")
    a, b = read_kml(data).items
    assert a.vertices[0].time.segment != b.vertices[0].time.segment
    first, last = a.vertices
    east = replace(first, position=replace(first.position, geometry=Geometry.point(lon=179, lat=0)))
    west = replace(last, position=replace(last.position, geometry=Geometry.point(lon=-179, lat=4)))
    gap = replace(west, time=replace(west.time, gapBefore=True))
    missing = Feature(Position(role="receiver", state="no_fix"))
    result = write_kml([Leg((east, west, first, gap, missing, *b.vertices))])
    assert result.losses == {"null_geometry": 1}
    assert read_kml(result.data).items == (Leg((east, west)), Leg((first,)), Leg((gap,)), b)
    assert b"180.0,2.0" in result.data and b"-180.0,2.0" in result.data
    with pytest.raises(ValueError):
        read_kml(result.data.replace(b"180.0,2.0", b"178.0,2.0", 1))


@pytest.mark.parametrize("bad", ["", "<gx:coord/>", "<gx:coord> </gx:coord>"])
def test_misaligned_track_is_quarantined_without_zipping_a_prefix(bad):
    track = TRACK.replace("<gx:coord>12 0 -1</gx:coord>", bad)
    result = read_kml(document(f"<Placemark>{track}</Placemark><Placemark>{POINT}</Placemark>"))
    assert result.losses == {"misaligned_track": 1}
    row, = result.items
    assert row.time.observedUtcMs is None


def test_unsupported_height_styles_and_descriptions_are_reported():
    review = read_kml(document("""
    <Style id="s"><LineStyle><width>2</width></LineStyle></Style>
    <Placemark><styleUrl>#s</styleUrl><description>private</description>
    <Point><altitudeMode>relativeToGround</altitudeMode><coordinates>2,4,9</coordinates></Point>
    </Placemark><Placemark><Point><coordinates>4,2,0</coordinates></Point></Placemark>"""))
    assert review.losses == {"unsupported_altitude": 2, "styling": 2, "descriptions": 1}
    assert all(row.position.altM is None for row in review.items)
    row = review.items[0]
    other = replace(row, position=replace(row.position, altM=123, datum="ellipsoid"))
    result = write_kml([other])
    assert result.losses == {"unsupported_altitude": 1}
    assert b"123" not in result.data and b"private" not in result.data
    assert read_kml(result.data).items == (row,)


def test_track_height_uses_parent_mode_and_counts_late_omissions():
    track = TRACK.replace("<altitudeMode>absolute</altitudeMode>", "").replace("12 0 -1", "12 0")
    clamped = read_kml(placemark(track))
    assert clamped.losses == {"unsupported_altitude": 1}
    assert clamped.items[0].vertices[1].position.altM is None
    absolute = read_kml(placemark("<gx:MultiTrack><altitudeMode>absolute</altitudeMode>"
                                  + track + "</gx:MultiTrack>"))
    assert not absolute.losses
    assert [v.position.altM for v in absolute.items[0].vertices] == [None, 0]


def test_track_validity_is_independent_of_observation_times():
    review = read_kml(placemark("<TimeSpan><end>1970-01-01T00:00:10Z</end></TimeSpan>" + TRACK))
    assert not review.losses
    leg, = review.items
    assert [(row.time.observedUtcMs, row.time.validToUtcMs) for row in leg.vertices] == [
        (0, 10000), (1125, 10000)]
    assert read_kml(write_kml(review.items).data).items == review.items


def test_projected_label_clock_and_point_fields_round_trip():
    pos = Position(geometry=Geometry.point(lon=0, lat=-90), role="reference", state="placed",
                   method="direct", sure=False, quality="3d", satellites=6, hdop=0.4)
    row = KmlFeature(pos, Clock(basis="gps", observedUtcMs=500.75, validToUtcMs=600),
                     "a1", label="A & B")
    assert read_kml(write_kml([row]).data).items == (row,)
    with pytest.raises(ValueError):
        write_kml([{"geometry": pos.geometry}])


@pytest.mark.parametrize("body", [
    "<NetworkLink><Link><href>outside</href></Link></NetworkLink>",
    "<Style><IconStyle><Icon><href>file:///outside</href></Icon></IconStyle></Style>",
    "<styleUrl>other.kml#style</styleUrl>",
    "<description><![CDATA[<script>alert(1)</script>]]></description>",
    '<ExtendedData><Data name="url"><value>hidden</value></Data></ExtendedData>',
    '<ExtendedData><Data name="other"><value>https://outside</value></Data></ExtendedData>',
    '<ExtendedData><Data name="crs"><value>other</value></Data></ExtendedData>',
    '<name xmlns="foreign">name</name>', '<Point href="outside"/>',
    "<TimeStamp><when>1970-01-01T00:00:00</when></TimeStamp>",
    "<TimeSpan><begin>1970-01-02T00:00:00Z</begin><end>1970-01-01T00:00:00Z</end></TimeSpan>",
    "<Point><coordinates>NaN,0</coordinates></Point>",
    "<Point><coordinates>181,0</coordinates></Point>",
    "<Point><coordinates>1,2,3,4</coordinates></Point>",
    "<Point><coordinates>1,2 3,4</coordinates></Point>",
    "<LineString><coordinates>1,2</coordinates></LineString>",
    "<Polygon><outerBoundaryIs><LinearRing><coordinates>0,0 2,0 1,1 1,2</coordinates>"
    "</LinearRing></outerBoundaryIs></Polygon>",
    "<name>first</name><name>second</name>", "<name>" + "x" * (kml.MAX_FIELD + 1) + "</name>",
])
def test_refuse_resources_bad_shapes_and_ambiguous_fields(body):
    with pytest.raises(ValueError, match="^Invalid or unsupported KML$"):
        read_kml(placemark(body))


@pytest.mark.parametrize("prefix", [
    b'<!DOCTYPE kml [<!ENTITY a "expanded">]>',
    b'<!DOCTYPE kml SYSTEM "outside">',
    b'<?xml-stylesheet href="outside"?>',
    b'<?xml version="1.0" encoding="utf-16"?>',
])
def test_no_external_xml_or_expansion(prefix):
    with pytest.raises(ValueError):
        read_kml(prefix + placemark(POINT))


def test_xml_depth_bytes_and_vertex_limits(monkeypatch):
    with pytest.raises(ValueError):
        read_kml(document("<Folder>" * 15 + "</Folder>" * 15))
    monkeypatch.setattr(kml, "MAX_VERTICES", 1)
    with pytest.raises(ValueError):
        read_kml(placemark(TRACK))
    with pytest.raises(ValueError):
        read_kml(b" " * (kml.MAX_BYTES + 1))
    monkeypatch.setattr(kml, "MAX_BYTES", 120)
    with pytest.raises(ValueError):
        write_kml(read_kml(placemark(POINT)).items)


@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_package_reader_keeps_relative_names_and_bytes_but_kmz_requires_one_overlay(method):
    entries = {"MANIFEST/manifest.xml": b"<manifest/>", "overlays/a.kml": placemark(POINT),
               "routes/b.gpx": b"<gpx/>", "reports/p.cot": b"<event/>"}
    data = archive(*entries.items(), method=method)
    assert read_archive(data) == entries
    with pytest.raises(ValueError):
        read_kmz(data)


@pytest.mark.parametrize("name", [
    "../doc.kml", "a/../doc.kml", "a/./doc.kml", "a//doc.kml", "/doc.kml", "C:/doc.kml",
    "a\\doc.kml", "doc:old.kml", "a./b.kml", "aux.kml", "CON/doc.kml", "a%2fb.kml",
    "hidden.zip", "item.kmz", "tool.exe", ".hidden.kml",
])
def test_refuse_unsafe_member_names_without_extraction(name):
    # ZipInfo normalizes separators on Windows. Set both header names on the wire.
    raw = name.encode("ascii")
    data = archive(("x" * len(raw), placemark(POINT))).replace(b"x" * len(raw), raw)
    with pytest.raises(ValueError, match="^Invalid or unsupported local archive$"):
        read_archive(data)


def test_reject_aliases_links_nested_archives_and_corruption():
    raw = placemark(POINT)
    link = zipfile.ZipInfo("doc.kml")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    data = archive(("doc.kml", raw))
    for bad in (archive(("doc.kml", raw), ("DOC.kml", raw)), archive((link, raw)),
                archive(("doc.kml", data)), archive(("doc.xml", b"<x/>" + data)),
                data[:-1], data.replace(b"doc.kml", b"xoc.kml", 1),
                data.replace(b"doc.kml", b"d\x00c.kml"), data + b"junk"):
        with pytest.raises(ValueError):
            read_archive(bad)


def test_member_count_total_expansion_and_understated_size():
    with pytest.raises(ValueError):
        read_archive(archive(*[(f"{i}.xml", b"<x/>") for i in range(kml.MAX_MEMBERS + 1)]))
    large = b"<x/>" + b" " * (kml.MAX_BYTES // 2)
    with pytest.raises(ValueError):
        read_archive(archive(("a.xml", large), ("b.xml", large)))
    forged = bytearray(archive(("a.xml", large)))
    central = forged.index(b"PK\x01\x02")
    for base in (14, central + 16):
        struct.pack_into("<I", forged, base, zlib.crc32(b"<x/>"))
        struct.pack_into("<I", forged, base + 8, 4)
    with pytest.raises(ValueError):
        read_archive(bytes(forged))
