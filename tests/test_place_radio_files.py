"""Offline radio file projections and private exchange using synthetic records."""

import csv
import io
import json
from dataclasses import replace
from hashlib import sha256

import pytest
from defusedxml import ElementTree

from src.core import wardrive_import
from src.core.drive import summary_csv
from src.core.field.source import FileKind, SourceFile
from src.core.geo.place_privacy import MapAccess
from src.core.geo.place_radio_files import (
    CSV_HEADER, PREVIEW_ROWS, RadioReview, column_preview, kismet_snapshot,
    read_handheld_file, read_radio_file,
)
from src.core.geo.place_record import Handling
from src.core.toolkit import survey_files as survey
from src.version import __version__


ACCESS = MapAccess(user="reader", document="file", session="session", revision=4,
                   local=True, role="operator", audience="private")
MAC = "02:00:00:00:00:01"
STAMP = "2026-01-01 00:00:00"
KEY = b"synthetic"


def read(data, **kwargs):
    return read_radio_file(data if isinstance(data, bytes) else data.encode(), scope_key=KEY, **kwargs)


def lines(*records):
    stream = io.StringIO(newline="")
    csv.writer(stream).writerows(records)
    return stream.getvalue()


def wigle(*changes, version="1.6"):
    header = survey.WIGLE_16 if version == "1.6" else survey.WIGLE_14
    columns = ("Extra", *reversed(header))
    base = dict(MAC=MAC, SSID='=SUM(1,2) "test"', AuthMode="@text", FirstSeen=STAMP,
                Channel=6, Frequency=2437, RSSI=-44, CurrentLatitude=0, CurrentLongitude=-73.25,
                AltitudeMeters=-3.5, AccuracyMeters=2, RCOIs="1234", MfgrId=13,
                Type="WIFI", Extra="ignored")
    return lines(("WigleWifi-" + version, "model=Test"), columns,
                 *[[(base | diff)[key] for key in columns] for diff in changes])


def exchange(source, format="csv", *, limit=5, **options):
    review = RadioReview(ACCESS, source, **options)
    preview = review.preview(ACCESS, destination="output", confirmed=True, format=format, limit=limit)
    data = review.export(ACCESS, destination="output", current_digest=source.digest,
                         sha256_hex=preview["sha256"], confirmed=True)
    assert sha256(data).hexdigest() == preview["sha256"]
    return preview, data


@pytest.mark.parametrize("version", ["1.4", "1.6"])
def test_reordered_wigle_preserves_repeats_fields_and_exact_omissions(version):
    original = wigle({}, {"Type": "BLE", "Channel": 0, "Frequency": "", "SSID": " +test"},
                     {"Type": "BT", "Channel": 0, "Frequency": "", "SSID": "BT"},
                     {"CurrentLatitude": "", "CurrentLongitude": ""},
                     {"CurrentLongitude": 0}, {"CurrentLatitude": ""},
                     {"RSSI": -300}, version=version)
    source = read("\ufeff" + original)
    assert source.schema == "WigleWifi-" + version
    assert source.columns[0] == ("Extra", None)
    assert source.rejected == (8, 9)
    assert [p.source.ordinal for p in source.places] == [3, 4, 5, 6, 7]
    assert [p.position.state for p in source.places] == ["placed"] * 3 + ["no_fix"] * 2
    wifi, ble, bt, *_ = source.places
    assert wifi.position.role == "receiver"
    assert wifi.position.geometry.coordinates == (-73.25, 0)
    assert (ble.seen["kind"], bt.seen["kind"]) == ("ble", "bt")
    assert wifi.time.basis == "unknown" and wifi.time.observedUtcMs is None
    assert source.rows[0].raw_time == STAMP
    assert source.rows[0].name == '=SUM(1,2) "test"'
    assert MAC not in json.dumps(wifi.to_json())
    assert read(original, writer_utc=True).places[0].time.observedUtcMs == 1767225600000
    assert read_radio_file(("\ufeff" + original).encode(), scope_key=b"other").places[0].id != wifi.id

    preview, data = exchange(source, "wigle", limit=1)
    assert preview["count"] == 3
    assert preview["sample_omitted"] == 2
    assert preview["omitted"] == {"invalid_field": 2, "no_fix": 2}
    assert preview["changes"] == {"formula_cells": 5}
    result = wardrive_import.read_wigle_file(data.decode())
    assert result.preamble["appRelease"] == __version__
    assert result.preamble["model"] == "CyberController"
    assert result.header == survey.WIGLE_16 and result.bad == 0
    assert [row["Type"] for row in result.rows] == ["WIFI", "BLE", "BT"]
    first = result.rows[0]
    assert first["SSID"] == "'" + source.rows[0].name
    assert first["AuthMode"] == "'@text"
    assert first["RSSI"] == "-44" and first["CurrentLongitude"] == "-73.25"
    assert first["AltitudeMeters"] == "-3.5" and float(first["AccuracyMeters"]) == 2
    assert first["FirstSeen"] == STAMP
    assert (first["Frequency"], first["RCOIs"], first["MfgrId"]) == (
        ("2437", "1234", "13") if version == "1.6" else ("", "", ""))
    assert result.rows[1]["SSID"] == "' +test"
    assert len(read(data).rows) == 3 and not read(data).omissions

    preview, data = exchange(source)
    assert preview["omitted"] == {"invalid_field": 2}
    assert preview["count"] == 5 and preview["roles"] == {"receiver": 5}
    again = read(data)
    assert not again.omissions
    assert again.rows[0].name == first["SSID"]
    assert again.rows[0].raw_time == STAMP
    assert again.places[-1].position.geometry is None
    assert again.places[0].seen == wifi.seen
    assert again.places[0].position == wifi.position
    assert "ignored" not in data.decode()


def test_summary_extrema_are_never_observations():
    row = (MAC, "WIFI", "test", "OPEN", 1, 2412, "2.4", STAMP, "2026-01-01 00:00:30",
           12, 10, -32, 5, 6, STAMP, -81, 7, 8, "2026-01-01 00:00:20")
    source = read(summary_csv.write([row, (*row[:11], *[""] * 8)]), writer_utc=True)
    a, b, c = source.places
    assert [p.position.method for p in (a, b, c)] == ["strongest", "weakest", "summary"]
    assert a.position.role == b.position.role == c.position.role == "aggregate"
    assert a.source.ordinal == b.source.ordinal == 1
    assert a.id != b.id and a.seen["count"] == b.seen["count"] == 12
    assert b.time.validToUtcMs - a.time.validFromUtcMs == 30000
    assert c.position.state == "no_position"
    preview, data = exchange(source)
    assert preview["count"] == 3
    for old, new in zip(source.places, read(data).places, strict=True):
        assert old.position == new.position and old.time == new.time
        assert old.seen.get("signal") == new.seen.get("signal")
    preview, data = exchange(source, "wigle")
    assert preview["omitted"] == {"aggregate": 3}
    assert not wardrive_import.read_wigle_file(data.decode()).rows


def test_native_milliseconds_and_div_representatives_survive_flat_csv():
    source = read(lines(("ssid", "epoch_ms", "lon", "bssid", "lat", "hdop", "ch", "rssi_dbm"),
                        ("one", 1700000000123, -80, MAC, 1, 0.8, 6, -61),
                        ("two", 1700000000456, 0, MAC, 2, 1.1, 11, -38),
                        ("bad", 123, "nan", MAC, 3, 1, 3, -50)))
    assert source.rejected == (4,)
    preview, data = exchange(source)
    assert preview["time_range_ms"] == (1700000000123, 1700000000456)
    assert preview["omitted"] == {"invalid_row": 1}
    first, second = read(data).places
    assert first.position.hdop == 0.8 and first.position.accuracyM is None
    assert first.position.method == "div_representative"
    assert second.position.geometry.coordinates == (0, 2)
    assert second.time.observedUtcMs == 1700000000456
    assert second.seen["signal"] == -38
    assert exchange(source, "wigle")[0]["omitted"] == {"invalid_row": 1, "aggregate": 2}


def test_kismet_networks_are_aggregate_only_and_do_not_reconstruct_time():
    network = (f"<wireless-network><BSSID>{MAC}</BSSID><gps-info>"
               "<avg-lat>0</avg-lat><avg-lon>0</avg-lon><peak-lat>1</peak-lat>"
               "<peak-lon>2</peak-lon></gps-info></wireless-network>")
    source = read(f"<detection-run>{network * 2}<wireless-network/></detection-run>")
    point, = source.places
    assert point.position.method == "netxml_peak"
    assert point.time.observedUtcMs is None and point.position.role == "aggregate"
    preview, data = exchange(source, "wigle")
    assert preview["omitted"] == {"invalid_aggregate": 1, "duplicate_network": 1, "aggregate": 1}
    assert MAC.encode() not in data
    database = dict(ok=True, format="kismet", count=1, points=[[1, 2, "test", MAC]],
                    rejected=2, skipped_oversize=1)
    db = kismet_snapshot(database, digest="a" * 64, scope_key=KEY)
    assert db.places[0].position.method == "database_average"
    assert exchange(db, "wigle")[0]["omitted"] == {
        "invalid_aggregate": 1, "oversized_device": 1, "aggregate": 1}


def test_netxml_releases_processed_networks_from_their_own_parent(monkeypatch):
    parse = ElementTree.iterparse
    containers = []

    def inspect_parents(*args, **kwargs):
        for event, node in parse(*args, **kwargs):
            if event == "end" and node.tag == "group":
                containers.append([child.tag for child in node])
            yield event, node

    monkeypatch.setattr(ElementTree, "iterparse", inspect_parents)
    group = (f"<group><note/><wireless-network><BSSID>{MAC}</BSSID>"
             "<gps-info><avg-lat>1</avg-lat><avg-lon>2</avg-lon></gps-info>"
             "</wireless-network><wireless-network/></group>")
    source = read(f"<detection-run>{group * 2}</detection-run>")
    assert containers == [["note"], ["note"]]
    assert source.places[0].position.geometry.coordinates == (2, 1)
    assert dict(source.omissions) == {"duplicate_network": 1, "invalid_aggregate": 2}


def test_phone_save_clock_is_counts_only():
    source = read("uptime_ms,radio,address,address_type,channel,rssi_dbm,family,confidence,name,evidence\n"
                  f"200,WiFi,{MAC},0,1,-30,test,1,private,detail\n"
                  f"100,BLE,{MAC},1,0,-60,test,2,private,detail\n"
                  f",BLE,{MAC},1,0,-60,test,2,private,detail\n")
    assert source.places == ()
    preview, data = exchange(source)
    assert preview["counts"] == dict(wifi=1, ble=2, missing_uptime=1, uptime_decreases=1)
    assert "uptime" in " ".join(preview["warnings"])
    assert preview["time_range_ms"] is None
    assert preview["omitted"] == {"counts_only": 3}
    assert MAC.encode() not in data and b"private" not in data


def test_uno_storage_clock_and_percentage_are_not_reception_dbm():
    stamp = "2026-01-01T00:00:00+00:00"
    row = dict(kind="wifi", address=MAC, name="test", time=stamp, lat=0, lon=0,
               channel=6, frequency=2437, signal=78, security="open")
    source = read(json.dumps([row]))
    point, = source.places
    assert point.position.geometry.coordinates == (0, 0)
    assert point.time.receivedUtcMs == 1767225600000 and point.time.observedUtcMs is None
    assert point.seen["signal"] == 78 and point.seen["unit"] == "percent"
    assert exchange(source, "wigle")[0]["omitted"] == {"zero_pair_sentinel": 1}
    row["lat"] = 1
    assert exchange(read(json.dumps([row])), "wigle")[0]["omitted"] == {"requires_measured_dbm": 1}
    header = ("time kind address name channel frequency signal rssi security lat lon "
              "action state interface bssid monitor_frequency received decoded frames "
              "beacons deauth_seen stations sent probe_responses capture_observed "
              "injection_observed note error").split()
    ble = dict(time=stamp, kind="ble", address=MAC, name="test", rssi=-45)
    source = read(lines(header, ("bad",), [ble.get(key, "") for key in header]))
    assert source.places[0].seen["unit"] == "dBm"
    assert source.places[0].position.state == "no_fix"
    assert exchange(source, "wigle")[0]["omitted"] == {"invalid_row": 1, "no_fix": 1}


def test_recorder_and_handheld_use_imported_observations_and_digest():
    text = lines(survey.RECORDER_CSV,
                 ("wifi", MAC, "sensor", "open", 6, 2437, "2.4", -55, 1700000000,
                  51, -1, "", "", "", "", ""),
                 ("ble", "", "name only", "", "", "", "", -41, 1700000000,
                  51, -1, "", "", "", "", ""))
    source = read(text)
    assert exchange(source, "wigle")[0]["omitted"] == {"missing_address": 1}
    obs = survey.read_survey_csv(text).rows[0].observation
    data = json.dumps(dict(session=dict(app_version="test"),
                           observations=[dict(obs.to_json(), seq=9, received_at=1700000001)]))
    row, = read(data).rows
    assert row.seq == 9 and row.place.time.receivedUtcMs == 1700000001000
    raw = exchange(source, "wigle")[1]
    file = SourceFile("radio.csv", FileKind.WIGLE, sha256(raw).hexdigest(), len(raw),
                      "wigle", {}, 0, "handheld", "", 1, 0, ())

    def adapter(record, content, emit):
        assert content == raw
        emit(obs)
        return record

    parsed = read_handheld_file(file, raw, read=adapter, scope_key=KEY)
    assert parsed.places[0].source.family == "handheld"
    assert parsed.places[0].time.observedUtcMs == 1700000000000
    with pytest.raises(ValueError):
        read_handheld_file(file, raw + b"x", read=adapter, scope_key=KEY)


def test_mapping_needs_explicit_axes_and_keeps_unplaced_rows():
    header = ("east", "north", "description", "unused")
    text = lines(header, (-6, 3, "-formula", "private"), ("", "", "blank", ""),
                 (4, "", "partial", ""), (2, "inf", "", ""))
    with pytest.raises(ValueError):
        read(text)
    assert column_preview(header) == tuple((key, None) for key in header)
    mapping = dict(east="lon", north="lat", description="name")
    columns = column_preview(header, mapping)
    assert columns == (("east", "lon"), ("north", "lat"), ("description", "name"), ("unused", None))
    source = read(text, mapping=mapping)
    preview, data = exchange(source)
    assert preview["columns"] == columns
    assert preview["omitted"] == {"invalid_row": 2}
    assert preview["rejected"] == (4, 5)
    assert preview["bounds"] == ((-6, -6), (3, 3))
    assert b"private" not in data
    assert data.decode().splitlines()[0] == ",".join(CSV_HEADER)
    result = read(data)
    assert result.rows[0].name == "'-formula"
    assert result.places[0].position.geometry.coordinates == (-6, 3)
    assert result.places[1].position.state == "no_position"


@pytest.mark.parametrize(("header", "mapping"), [
    (("lat", "lon"), {"lat": "lon", "lon": "lat"}),
    (("lat", "lon", "LAT"), {}),
    (("a", "b"), {"a": "lat", "b": "lat"}),
    (("a", "b"), {"a": "lat", "missing": "lon"}),
    (("a", "b"), {"a": "lat", "b": "lno"}),
])
def test_mapping_rejects_ambiguous_swaps(header, mapping):
    with pytest.raises(ValueError):
        column_preview(header, mapping)


@pytest.mark.parametrize("bad", [
    "WigleWifi-1.7\nMAC,SSID\n",
    "WigleWifi-1.6\nMAC,SSID\n",
    "WigleWifi-1.6,model=a,model=b\n" + ",".join(survey.WIGLE_16),
    "WigleWifi-1.4\nMAC,MAC\n",
    "x" * 65537,
    "<!DOCTYPE detection-run [<!ENTITY test 'text'>]><detection-run>&test;</detection-run>",
    "<detection-run>" + "<x>" * 40 + "</x>" * 40 + "</detection-run>",
    "<detection-run>",
    b"\xff",
    "[" * 18 + "]" * 18,
    json.dumps({"observations": [{"name": "x" * 65537}]}),
], ids=["version", "missing-columns", "duplicate-metadata", "duplicate-column",
        "long-row", "entity", "nesting", "unfinished", "encoding", "deep-json", "large-json"])
def test_refuse_unsupported_or_unbounded_input(bad):
    with pytest.raises(ValueError):
        read(bad)


def test_display_limit_does_not_truncate_output_or_omit_rejections(monkeypatch):
    source = read(wigle(*([{}] * (PREVIEW_ROWS + 1)), {"RSSI": "bad"}))
    review = RadioReview(ACCESS, source)
    for bad in (-1, True, PREVIEW_ROWS + 1):
        with pytest.raises(ValueError):
            review.preview(ACCESS, destination="out", confirmed=True, limit=bad)
    preview, data = exchange(source, limit=PREVIEW_ROWS)
    assert len(preview["sample"]) == PREVIEW_ROWS and preview["sample_omitted"] == 1
    assert len(read(data).rows) == PREVIEW_ROWS + 1
    assert preview["omitted"] == {"invalid_field": 1}
    monkeypatch.setattr(wardrive_import, "ROW_LIMIT", 1)
    with pytest.raises(ValueError):
        read(wigle({}, {}))
    monkeypatch.setattr(wardrive_import, "TEXT_FILE_LIMIT", 10)
    with pytest.raises(ValueError):
        read(wigle({}))


def test_local_preview_and_save_require_distinct_current_access():
    source = read(wigle({}))
    review = RadioReview(ACCESS, source)
    summary = review.summary(ACCESS)
    assert summary["count"] == 0 and "rows" not in summary and "bounds" not in summary
    remote = replace(ACCESS, local=False)
    with pytest.raises(PermissionError):
        RadioReview(remote, source).preview(remote, destination="out", confirmed=True)
    with pytest.raises(PermissionError):
        review.preview(ACCESS, destination="out")
    for change in ({"current_digest": "0" * 64}, {"destination": "other"},
                   {"sha256_hex": "0" * 64}, {"confirmed": False},
                   {"access": replace(ACCESS, revision=5)}):
        preview = review.preview(ACCESS, destination="out", confirmed=True)
        args = dict(access=ACCESS, destination="out", sha256_hex=preview["sha256"],
                    current_digest=source.digest, confirmed=True)
        with pytest.raises((PermissionError, ValueError)):
            review.export(**(args | change))
        with pytest.raises(ValueError):
            review.export(**args)
    review.close()
    with pytest.raises(PermissionError):
        review.preview(ACCESS, destination="out", confirmed=True)


@pytest.mark.parametrize("format", ["csv", "wigle"])
def test_withholding_exclusions_and_credit_apply_before_export(format):
    original = wigle({})
    for field in ("geometry", "name", "unknown"):
        source = read(original, handling=Handling(scope="local", withheld=(field,)))
        preview, data = exchange(source, format)
        assert preview["omitted"] == {"withheld": 1}
        assert not source.places and preview["bounds"] is None and MAC.encode() not in data
    source = read(original, handling=Handling(scope="local", credit="Survey team"))
    assert exchange(source, format)[0]["omitted"] == {"restricted": 1}
    assert exchange(source, format, credits=["Survey team"])[0]["credits"] == ["Survey team"]
    preview, data = exchange(source, format, credits=["Survey team"],
                             excluded=[source.places[0].links.subject])
    assert preview["omitted"] == {"restricted": 1}
    assert preview["count"] == 0 and MAC.encode() not in data
