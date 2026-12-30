import csv
import json
import socket
from dataclasses import replace
from xml.etree import ElementTree

import pytest

from src.core.drive import summary_csv
from src.core.drive.exports import export
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field.codec import csv_field
from src.core.field.drive import DrivePart
from src.core.field.geo import TrackPoint
from src.core.field.observation import Observation
from src.core.field.source import FileKind, SourceRef
from src.core.wardrive import WIGLE_HEADER, _csv_field, csv_line, to_wigle_row_full, wigle_time
from src.core.wardrive_import import iter_wigle_rows, read_wigle_file, sniff_kind, wardrive_points


def test_field_and_capture_csv_escaping_match():
    cells = ("a,b", 'a"b', "a\nb", "=1", "+1", "-1", "@name", "\tvalue", "\rvalue", "")
    for cell in cells:
        assert csv_field(cell) == _csv_field(cell)
    expected = b'''"a,b","a""b",a b,'=1,'+1,-1,'@name, value, value,'''
    assert csv_line(cells, numeric=(5,)).encode() == expected


def test_local_wigle_round_trip_and_legacy_points(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", lambda *args: pytest.fail("unexpected connection"))
    head = f'WigleWifi-1.6,appRelease=Quartermaster,"model=One, Two",extra=a=b\r\n{WIGLE_HEADER}\r\n'
    wifi = f'02:00:00:00:00:01,"A, ""B""",[ESS],{wigle_time(10)},1,2412,-61,1,-2,3.4,,abc,,WIFI\r\n'
    ble = f"02:00:00:00:00:02,,Misc [LE],{wigle_time(20)},0,,-48,1,-2,,0.5,,0,BLE\r\n"
    text = head + wifi + ble + wifi.replace("-61,1", "-42,3")
    assert sniff_kind("other.csv", text.encode()) is FileKind.WIGLE
    parsed = read_wigle_file(text)
    assert parsed.preamble == {"appRelease": "Quartermaster", "model": "One, Two", "extra": "a=b"}
    assert parsed.rows[0]["AccuracyMeters"] == ""
    assert parsed.rows[1]["MfgrId"] == "0"
    assert parsed.to_csv() == text.replace("\r\n", "\n")
    assert len(list(iter_wigle_rows(text))) == 3
    assert wardrive_points(text) == [(3, -2, 'A, "B"', "02:00:00:00:00:01")]
    damaged = head + wifi.replace("-61", "bad") + ble.replace("0.5", "nan") + wifi + ble.rstrip()
    result = read_wigle_file(damaged)
    assert result.bad == 3 and result.rows == (parsed.rows[0],)


@pytest.mark.parametrize("text", [
    "<html><title>Login</title></html>",
    "WigleWifi-1.6,device=test\nMAC,SSID,Type\n",
    WIGLE_HEADER + "\n",
])
def test_rejects_misleading_file_names(text):
    assert sniff_kind("drive.wigle.csv", text) is FileKind.UNKNOWN
    with pytest.raises(ValueError):
        read_wigle_file(text)
    with pytest.raises(ValueError):
        summary_csv.read(text)


@pytest.fixture
def survey(tmp_path):
    store = SessionStore(tmp_path, app_version="2.5")
    session = store.create("live", "Survey")
    wifi = Observation(
        kind="wifi", address="02:00:00:00:00:AA", address_type="", name='=A, "B"<&\n',
        name_hex=None, auth="[ESS]", auth_raw=None, channel=1, frequency_mhz=2412,
        band="2.4", rssi=-70, rssi_estimated=False, flags=None, mfgr_id=None, rcois="xyz",
        heard_at=10, received_at=10, lat=1, lon=-2, alt_m=3.25, accuracy_m=None,
        source=SourceRef("import", "example", via="", hops=None, air=False), session_id=session.id, seq=1,
    )
    ble = replace(wifi, kind="ble", name="tag", auth="", mfgr_id=0, channel=None,
                  frequency_mhz=None, band="", rcois="", seq=2)
    rows = [wifi, ble, replace(wifi, heard_at=20, lat=0, rssi=-40, seq=3),
            replace(wifi, name="", heard_at=30, lat=None, lon=None, alt_m=None, rssi=-10, seq=4)]
    store.append(session.id, "observations", [obs.to_json() for obs in rows])
    store.append(session.id, "track", [
        TrackPoint(10, 1, -2, None, None, None).to_json(),
        TrackPoint(20, 0, -2, 0, None, None).to_json(),
    ])
    part = DrivePart(1, "one.csv", FileKind.WIGLE, 2, 0, None, "complete", 10)
    store.save(replace(session, parts=(part, replace(part, index=2, filename="two.csv", rows=1))))
    return store, session.id


def test_session_wigle_and_parts(survey):
    front, key = Front(survey[0], None, ""), survey[1]
    name, data, mime, _ = export(front, key, "wigle")
    assert name.endswith(".wigle.csv") and mime == "text/csv"
    parsed = read_wigle_file(data.decode())
    assert parsed.preamble["device"] == "cyber-controller" and parsed.preamble["appRelease"] == "2.5"
    assert len(parsed.rows) == 3 and parsed.bad == 0
    assert parsed.rows[0]["SSID"] == "'=A, \"B\"<& "
    assert parsed.rows[0]["CurrentLongitude"] == "-2.0000000"
    assert parsed.rows[1]["AuthMode"] == "Misc [LE]" and parsed.rows[1]["MfgrId"] == "0"
    assert read_wigle_file(export(front, key, "wigle", 2)[1].decode()).rows == (parsed.rows[2],)
    with pytest.raises(ValueError):
        export(front, key, "wigle", 3)
    with pytest.raises(ValueError):
        export(front, key, "other")


def test_summary_counts_and_extremes_across_parts(survey):
    front, key = Front(survey[0], None, ""), survey[1]
    text = export(front, key, "summary")[1].decode()
    assert sniff_kind("log.wigle.csv", text) is FileKind.SUMMARY
    assert wardrive_points(text) == []
    summary = summary_csv.read(text)
    assert len(summary.header) == 19 and summary.bad == 0
    wifi, ble = summary.rows
    assert wifi["Name"].startswith("'=") and wifi["Security"] == "OPEN"
    assert (wifi["Sightings"], wifi["LogRows"]) == ("3", "2")
    assert (wifi["StrongestRSSI"], wifi["WeakestRSSI"]) == ("-40", "-70")
    assert wifi["StrongestLatitude"] == "0.0000000" and wifi["LastSeen"] == wigle_time(30)
    assert ble["Type"] == "BLE" and ble["StrongestTime"] == ble["WeakestTime"]
    assert summary_csv.write(summary.rows) == text
    assert summary_csv.read(text + "partial").bad == 1


def test_record_and_map_exports(survey):
    front, key = Front(survey[0], None, ""), survey[1]
    records = json.loads(export(front, key, "json")[1])
    assert len(records["observations"]) == 4 and records["observations"][3]["lat"] is None
    rows = list(csv.DictReader(export(front, key, "csv")[1].decode().splitlines()))
    assert len(rows) == 4 and rows[0]["name"].startswith("'=") and float(rows[0]["lon"]) == -2
    features = json.loads(export(front, key, "geojson")[1])["features"]
    assert len(features) == 4
    assert features[3]["geometry"] == {"type": "LineString", "coordinates": [[-2, 1], [-2, 0]]}
    kml = ElementTree.fromstring(export(front, key, "kml")[1])
    assert kml.findtext(".//{*}name") == records["observations"][0]["name"]
    gpx = ElementTree.fromstring(export(front, key, "gpx")[1])
    points = gpx.findall(".//{*}trkpt")
    assert len(points) == 2 and points[0].find("{*}ele") is None
    assert points[1].findtext("{*}time").endswith("Z")


@pytest.fixture
def labeled(survey):
    store, session_id = survey
    ble = Observation.from_json(store.read(session_id, "observations", 1, 1).rows[0])
    tag = replace(ble, address=None, label="A<&", name="", seq=5)
    rows = [tag, replace(tag, seq=6, rssi=-31), replace(tag, seq=7, label="B"),
            replace(tag, seq=8, kind="bt", address="", label=None, name="A<&")]
    store.append(session_id, "observations", [obs.to_json() for obs in rows])
    return survey


def test_labels_group_without_becoming_addresses(labeled):
    front, key = Front(labeled[0], None, ""), labeled[1]
    text = export(front, key, "summary")[1].decode()
    summary = summary_csv.read(text)
    assert summary.bad == 0
    assert [(row["Type"], row["Name"], row["Sightings"]) for row in summary.rows if not row["MAC"]] == [
        ("BLE", "A<&", "2"), ("BLE", "B", "1"), ("BT", "A<&", "1"),
    ]
    assert summary.rows[2]["StrongestRSSI"] == "-31"
    assert summary.rows[2]["LogRows"] == "0"
    assert summary_csv.read(text.replace(",BLE,B,", ",WIFI,B,")).bad == 1
    assert summary_csv.read(text.replace(",BLE,B,", ",BLE,,")).bad == 1

    wigle = read_wigle_file(export(front, key, "wigle")[1].decode())
    assert wigle.preamble["omittedNoAddress"] == "4"
    assert len(wigle.rows) == 3 and wigle.bad == 0
    assert "omittedNoAddress" not in read_wigle_file(
        export(front, key, "wigle", 1)[1].decode()).preamble


def test_label_and_missing_address_survive_downloads(labeled):
    front, key = Front(labeled[0], None, ""), labeled[1]
    data = json.loads(export(front, key, "json")[1])
    tag = Observation.from_json(data["observations"][4])
    assert tag.address is None and tag.label == "A<&"
    assert to_wigle_row_full(tag) is None
    rows = list(csv.DictReader(export(front, key, "csv")[1].decode().splitlines()))
    assert rows[4]["address"] == "" and rows[4]["label"] == tag.label
    point = json.loads(export(front, key, "geojson")[1])["features"][3]["properties"]
    assert point["address"] is None and point["label"] == tag.label
    kml = ElementTree.fromstring(export(front, key, "kml")[1])
    mark = kml.findall(".//{*}Placemark")[3]
    assert mark.findtext("{*}name") == tag.label and not mark.findtext("{*}description")
    assert len(ElementTree.fromstring(export(front, key, "gpx")[1]).findall(".//{*}trkpt")) == 2
    for fmt in ("wigle", "summary", "csv", "geojson", "kml", "json"):
        assert tag.key.encode() not in export(front, key, fmt)[1]
