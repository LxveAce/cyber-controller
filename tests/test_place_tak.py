"""Synthetic local files for the static marker and planned overlay profiles."""

import hashlib
from dataclasses import replace
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from src.core.geo import place_tak as tak
from src.core.geo.place_geometry import Feature, Leg
from src.core.geo.place_record import Clock, Geometry, Position

EVENT = b"""<event version="2.0" uid="private-id" type="b-m-p-s-m" how="h-g-i-g-o"
 time="1970-01-01T00:00:02.125Z" start="1970-01-01T00:00:03Z"
 stale="1970-01-01T00:00:10Z">
 <point lat="0" lon="-100.25" hae="-12.75" ce="0" le="7.5"/>
 <detail><color argb="-1"/><contact callsign="private-name"/>
 <remarks>private text</remarks><extra value="private-data"/></detail>
</event>"""
MANIFEST = "MANIFEST/manifest.xml"
XML = b"""<MissionPackageManifest version="2">
 <Configuration>
  <Parameter name="uid" value="example"/>
  <Parameter name="name" value="Plan"/>
  <Parameter name="remarks" value="Credit: Local survey"/>
 </Configuration>
 <Contents><Content zipEntry="points/one.cot" ignore="false">
  <Parameter name="uid" value="private-id"/>
 </Content></Contents>
</MissionPackageManifest>"""


def archive(manifest=XML, point=EVENT, **extra):
    out = BytesIO()
    with ZipFile(out, "w", ZIP_DEFLATED) as z:
        z.writestr(MANIFEST, manifest)
        z.writestr("points/one.cot", point)
        for path, data in extra.items():
            z.writestr(path, data)
    return out.getvalue()


def plan():
    return tak.CotPoint(
        Position(role="planned", state="placed", geometry=Geometry.point(lon=0, lat=-12),
                 altM=-6, datum="ellipsoid"),
        Clock(basis="unknown", validFromUtcMs=3000, validToUtcMs=10000),
        event_utc_ms=2125, ce_m=0, le_m=4.5, argb=-1, source_alias="private-alias",
    )


def test_expired_point_is_still_a_placed_reference_without_an_observation():
    review = tak.read_cot(EVENT)
    assert review.digest == hashlib.sha256(EVENT).hexdigest()
    point, = review.items
    assert (point.uid, point.cot_type, point.how) == ("private-id", "b-m-p-s-m", "h-g-i-g-o")
    assert point.time == Clock(basis="imported_utc", validFromUtcMs=3000, validToUtcMs=10000)
    assert point.event_utc_ms == 2125
    assert [point.status_at(t) for t in (2999, 3000, 9999, 10000, 15000)] == [
        "future", "current", "current", "historical", "historical"]
    assert point.position.role == "reference"
    assert point.position.geometry.coordinates == (-100.25, 0)
    assert (point.position.altM, point.position.datum) == (-12.75, "ellipsoid")
    assert (point.ce_m, point.le_m, point.argb) == (0, 7.5, -1)
    assert point.position.accuracyM is point.position.hdop is None
    assert review.losses == {"private_detail": 2, "unknown_detail": 1}
    assert "private" not in repr(review.items)
    with pytest.raises(ValueError):
        tak.write_cot(point)


def test_only_explicit_error_and_ellipsoid_measurements_survive():
    point = plan()
    saved = tak.write_cot(point)
    assert b"private" not in saved.data
    assert saved.losses["source_alias"] == 1
    again, = tak.read_cot(saved.data).items
    assert again.uid and again.uid != tak.read_cot(tak.write_cot(point).data).items[0].uid
    assert again.event_utc_ms == 2125
    assert again.time.validFromUtcMs == 3000 and again.time.validToUtcMs == 10000
    assert (again.ce_m, again.le_m, again.argb, again.position.altM) == (0, 4.5, -1, -6)
    pos = replace(point.position, datum="msl", hdop=1, accuracyM=0, errorBasis="reported")
    unknown = tak.write_cot(replace(point, position=pos, ce_m=None, le_m=None))
    assert unknown.data.count(b'"999999"') == 3
    assert unknown.losses["unsupported_altitude"] == 1
    assert unknown.losses["hdop"] == unknown.losses["accuracyM"] == 1
    imported, = tak.read_cot(unknown.data.replace(b"999999", b"999999.0")).items
    assert imported.position.altM is imported.position.datum is None
    assert imported.ce_m is imported.le_m is None


@pytest.mark.parametrize("before,after", [
    (b'2.0"', b'3.0"'), (b'b-m-p-s-m', b'a-f-G'), (b'h-g-i-g-o', b'm-g'),
    (b'uid="private-id"', b'uid=""'), (b'lat="0"', b'lat="91"'),
    (b'-100.25', b'NaN'), (b' le="7.5"', b''), (b'ce="0"', b'ce="-1"'),
    (b'10Z', b'03Z'), (b'02.125Z', b'02.125'), (b'03Z', b'03+01:00'),
    (b'<point', b'<point datum="MSL"'), (b'<detail>', b'<detail required="true">'),
    (b'<extra', b'<extra mustUnderstand="true"'), (b'<extra', b'<plugin'),
    (b'<extra', b'<extra must-understand="1"'), (b'<contact', b'<contact required="yes"'),
    (b'<detail>', b'<detail xmlns:x="urn:unsupported">'),
    (b'<extra', b'<track'), (b'<extra', b'<settings'), (b'<extra', b'<link'),
    (b'<extra', b'<extra href="https://example.invalid"'),
    (b'<extra', b'<extra><required/></extra><extra'), (b'<detail>', b'<detail/><detail>'),
    (b'<event', b'<!DOCTYPE event><event'), (b'<event', b'<?apply now?><event'),
])
def test_incomplete_active_or_unrecognized_semantics_fail_closed(before, after):
    with pytest.raises(ValueError) as failure:
        tak.read_cot(EVENT.replace(before, after))
    assert "private" not in str(failure.value)
    assert "-100.25" not in str(failure.value)


@pytest.mark.parametrize("data", [b"\xbf\x01\xbf\x08\x01", b"\x0a\x00", b"not XML"])
def test_binary_is_not_an_xml_point(data):
    with pytest.raises(ValueError, match="protobuf"):
        tak.read_cot(data)


def test_unsupported_output_cannot_substitute_clocks_geometry_or_measurements():
    point = plan()
    for change in (
        dict(time=Clock(basis="unknown")), dict(event_utc_ms=10000), dict(ce_m=-2),
        dict(le_m=999999), dict(cot_type="plugin"), dict(how="m-g"),
        dict(position=replace(point.position, altM=999999)),
        dict(position=Position(role="planned", state="withheld")),
        dict(position=replace(point.position, geometry=Geometry(
            type="LineString", coordinates=((0, 0), (1, 1))))),
    ):
        with pytest.raises(ValueError):
            tak.write_cot(replace(point, **change))


def test_independent_manifest_preserves_inventory_credit_and_losses():
    data = archive()
    review = tak.read_package(data)
    assert review.digest == hashlib.sha256(data).hexdigest()
    assert review.credit == "Local survey"
    entry, = review.inventory
    assert entry.path == "points/one.cot"
    assert entry.digest == hashlib.sha256(EVENT).hexdigest()
    assert entry.count == 1
    assert review.items[0].status_at(10001) == "historical"
    assert review.losses == {"private_detail": 2, "unknown_detail": 1}
    for hidden in ("private-id", "private-name", "private text", "private-data", "-100.25"):
        assert hidden not in repr(review)


def test_unmarked_package_notes_are_not_attribution():
    review = tak.read_package(archive(XML.replace(b"Credit: Local survey", b"private notes")))
    assert review.credit is None
    assert review.losses["missing_attribution"] == review.losses["private_remarks"] == 1


def test_explicit_plan_reuses_neither_source_identity_nor_private_detail():
    imported, = tak.read_cot(EVENT).items
    approved = replace(imported, position=replace(imported.position, role="planned"))
    output = tak.write_cot(approved)
    assert b"private" not in output.data
    assert output.losses["replaced_uid"] == 1
    again, = tak.read_cot(output.data).items
    assert again.argb == -1
    assert again.time == imported.time
    assert again.status_at(10000) == "historical"


@pytest.mark.parametrize("field,expected", [
    ("hae", (None, None, 0, 7.5)),
    ("ce", (-12.75, "ellipsoid", None, 7.5)),
    ("le", (-12.75, "ellipsoid", 0, None)),
])
def test_package_preserves_independent_unknown_measurements_and_expiry(field, expected):
    event = ET.fromstring(EVENT)
    event.find("point").set(field, "999999.0")
    source, = tak.read_package(archive(point=ET.tostring(event))).items
    approved = replace(source, position=replace(source.position, role="planned"))
    saved = tak.write_package([approved], profile="cot", credit="Local survey")
    assert saved.losses == {"replaced_uid": 1}
    with ZipFile(BytesIO(saved.data)) as package:
        manifest = ET.fromstring(package.read(MANIFEST))
        entry, = manifest.findall("Contents/Content")
        uid = entry.find("Parameter[@name='uid']").get("value")
        marker = ET.fromstring(package.read(entry.get("zipEntry")))
        assert uid == marker.get("uid") and uid != source.uid
        assert marker.find("point").get(field) == "999999"
        assert all(b"private" not in package.read(path) for path in package.namelist())
    restored, = tak.read_package(saved.data).items
    for point in (source, restored):
        assert (point.position.altM, point.position.datum, point.ce_m, point.le_m) == expected
        assert point.event_utc_ms == 2125
        assert point.time == Clock(basis="imported_utc", validFromUtcMs=3000, validToUtcMs=10000)
        assert point.status_at(10000) == "historical"


def test_oversize_documents_and_too_many_markers_refuse_the_whole_plan():
    with pytest.raises(ValueError):
        tak.read_cot(EVENT + b" " * 65536)
    with pytest.raises(ValueError):
        tak.write_package([plan()] * 64, profile="cot", credit="Local")


@pytest.mark.parametrize("profile", ["cot", "gpx", "kml"])
def test_packages_contain_only_declared_plans_and_credit(profile):
    point = plan()
    a = Feature(point.position)
    b = Feature(replace(a.position, geometry=Geometry.point(lon=40, lat=0)))
    items = {"cot": (point, replace(point, position=b.position)),
             "gpx": (Leg((a, b)),), "kml": (a, b)}
    saved = tak.write_package(items[profile], profile=profile, credit="A & B")
    with ZipFile(BytesIO(saved.data)) as z:
        root = ET.fromstring(z.read(MANIFEST))
        assert root.tag == "MissionPackageManifest" and root.attrib == {"version": "2"}
        paths = [node.attrib["zipEntry"] for node in root.findall("Contents/Content")]
        assert set(z.namelist()) == {MANIFEST, *paths}
        assert all(path.endswith("." + profile) for path in paths)
        assert all(b"private" not in z.read(name) for name in z.namelist())
    review = tak.read_package(saved.data)
    assert review.credit == "A & B"
    assert [e.path for e in review.inventory] == paths
    assert sum(e.count for e in review.inventory) == len(review.items)
    rows = review.items[0].vertices if profile == "gpx" else review.items
    assert [row.position.geometry.coordinates for row in rows] == [(0, -12), (40, 0)]
    if profile == "cot":
        assert rows[0].uid != rows[1].uid
        assert rows[0].le_m == 4.5 and rows[0].status_at(10000) == "historical"
        assert saved.losses["source_alias"] == 2
    if profile == "kml":
        assert saved.losses["unsupported_altitude"] == 2


@pytest.mark.parametrize("old,new", [
    (b'version="2"', b'version="5"'), (b'one.cot', b'other.cot'),
    (b'private-id', b'different'), (b'ignore="false"', b'ignore="true"'),
    (b'<Contents>', b'<Contents required="true">'),
    (b'<Configuration>', b'<Configuration><Parameter name="onReceiveImport" value="true"/>'),
    (b'<Configuration>', b'<Configuration><Parameter name="settings" value="x"/>'),
    (b'<Configuration>', b'<Configuration><Parameter name="uid" value="second"/>'),
    (b'<Contents>', b'<Contents><Content zipEntry="points/one.cot"/>'),
    (b'</Content>', b'<Parameter name="attachment" value="x"/></Content>'),
    (b'</Contents>', b'<Content zipEntry="missing.gpx"/></Contents>'),
    (b'</Contents>', b'<Settings/></Contents>'),
])
def test_manifest_must_resolve_exactly_and_have_no_actions(old, new):
    with pytest.raises(ValueError):
        tak.read_package(archive(XML.replace(old, new)))


@pytest.mark.parametrize("path,payload", [
    ("hidden.xml", b"<settings/>"), ("extra.cot", EVENT), ("../extra.cot", EVENT),
    ("POINTS/ONE.COT", EVENT), ("attachment.jpg", b"image"),
    ("attachments/photo.cot", EVENT.replace(b"private-id", b"other-id")),
    ("plan/Settings/other.cot", EVENT.replace(b"private-id", b"other-id")),
    ("other.cot", b"\xbf\x01\xbf\x08\x01"),
    ("other.cot", EVENT.replace(b"private-id", b"other-id").replace(
        b"<extra", b'<extra mustUnderstand="true"')),
    ("other.cot", b"<settings/>"), ("extra.xml", b"<preferences/>"),
    ("nested.kml", archive()),
    ("plan.kml", b"<settings/>"), ("plan.gpx", b"<gpx/>"), ("nested.cot", b"PK\x03\x04"),
])
def test_undeclared_or_disguised_members_never_become_overlays(path, payload):
    extra = {path: payload}
    with pytest.raises(ValueError):
        tak.read_package(archive(**extra))
    declared = XML.replace(b"</Contents>", f'<Content zipEntry="{path}"/></Contents>'.encode())
    with pytest.raises(ValueError):
        tak.read_package(archive(declared, **extra))


def test_no_arbitrary_payloads_or_unreviewed_roles():
    point = plan()
    for profile in ("gpx", "kml", "cot", "protobuf"):
        for items in ((), (EVENT,), (tak.read_cot(EVENT).items[0],)):
            with pytest.raises(ValueError):
                tak.write_package(items, profile=profile, credit="Local")
    with pytest.raises(ValueError):
        tak.write_package([point], profile="protobuf", credit="Local")
    with pytest.raises(ValueError):
        tak.write_package([point], profile="cot", credit="")
