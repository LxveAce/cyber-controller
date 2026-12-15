"""A known WiGLE version fixes the layout until a column header replaces it."""

import csv
import io

import pytest

from src.core import wardrive_import as wi

MAC = "AA:BB:CC:DD:EE:01"
W14 = ["MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "RSSI",
       "CurrentLatitude", "CurrentLongitude", "AltitudeMeters", "AccuracyMeters", "Type"]
W16 = ["MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "Frequency", "RSSI",
       "CurrentLatitude", "CurrentLongitude", "AltitudeMeters", "AccuracyMeters",
       "RCOIs", "MFGrid", "Type"]
VALUES = dict(MAC=MAC, SSID="home", AuthMode="[ESS]", FirstSeen="2026", Channel="6",
              Frequency="2412", RSSI="-50", CurrentLatitude="31.01",
              CurrentLongitude="-71.01", AltitudeMeters="0", AccuracyMeters="0",
              RCOIs="0", MFGrid="0", Type="WIFI")


def _csv(rows, ending="\n"):
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator=ending).writerows(rows)
    return stream.getvalue()


def test_declared_wigle_layout_rejects_row_fitting_only_other_layout(tmp_path):
    row = [MAC, "Misplaced", "[ESS]", "2026", "6", "-50", "-40",
           "50", "200", "0", "", "", "", "WIFI"]
    text = _csv([["WigleWifi-1.6"], row])
    path = tmp_path / "declared.csv"
    path.write_bytes(text.encode())
    assert wi.import_file(str(path)).get("code") == "unsupported"
    assert wi.wardrive_points(text) == []


@pytest.mark.parametrize("version,fields", [("1.4", W14), ("1.6", W16)])
def test_named_layout_reads_rows_without_column_names(tmp_path, version, fields):
    text = _csv([[f"WigleWifi-{version}", "appRelease=1"],
                 [VALUES[field] for field in fields]])
    path = tmp_path / "named.csv"
    path.write_bytes(text.encode())
    point = [31.01, -71.01, "home", MAC]
    assert wi.import_file(str(path)) == {
        "ok": True, "format": "wigle", "count": 1, "points": [point],
    }
    assert wi.wardrive_points(text) == [tuple(point)]


@pytest.mark.parametrize("version,fields", [("1.4", W16), ("1.6", W14)])
def test_other_layout_is_not_a_fallback_for_named_version(tmp_path, version, fields):
    text = _csv([[f"WigleWifi-{version}"], [VALUES[field] for field in fields]])
    path = tmp_path / "other.csv"
    path.write_bytes(text.encode())
    assert wi.import_file(str(path)).get("code") == "unsupported"
    assert wi.wardrive_points(text) == []


@pytest.mark.parametrize("version,fields", [("1.4", W16), ("1.6", W14)])
def test_column_names_replace_named_version(tmp_path, version, fields):
    text = _csv([[f"WigleWifi-{version}"], fields, [VALUES[field] for field in fields]])
    path = tmp_path / "columns.csv"
    path.write_bytes(text.encode())
    point = [31.01, -71.01, "home", MAC]
    assert wi.import_file(str(path)) == {
        "ok": True, "format": "wigle", "count": 1, "points": [point],
    }
    assert wi.wardrive_points(text) == [tuple(point)]


@pytest.mark.parametrize("fields", [W14, W16])
def test_unknown_version_uses_bare_row_rule(tmp_path, fields):
    text = _csv([["WigleWifi-1.7"], [VALUES[field] for field in fields]])
    path = tmp_path / "unknown.csv"
    path.write_bytes(text.encode())
    point = [31.01, -71.01, "home", MAC]
    assert wi.import_file(str(path)) == {
        "ok": True, "format": "wigle", "count": 1, "points": [point],
    }
    assert wi.wardrive_points(text) == [tuple(point)]


def test_named_version_resolves_row_fitting_both_layouts(tmp_path):
    row = [MAC, "Named", "[ESS]", "2026", "6", "-50", "-40",
           "50", "-70", "0", "", "0", "0", "WIFI"]
    text = _csv([["WigleWifi-1.6"], row])
    path = tmp_path / "named-ambiguous.csv"
    path.write_bytes(text.encode())
    assert wi.import_file(str(path))["points"] == [[50.0, -70.0, "Named", MAC]]


@pytest.mark.parametrize("second_fields", [W14, list(reversed(W14))])
def test_second_wigle_header_rebinds_same_or_other_order(tmp_path, second_fields):
    later = {**VALUES, "MAC": "AA:BB:CC:DD:EE:02", "SSID": "later",
             "CurrentLatitude": "31.02", "CurrentLongitude": "-71.02"}
    text = _csv([["WigleWifi-1.6"], W14, [VALUES[field] for field in W14],
                 second_fields, [later[field] for field in second_fields]])
    path = tmp_path / "joined.csv"
    path.write_bytes(text.encode())
    expected = [[31.01, -71.01, "home", MAC],
                [31.02, -71.02, "later", "AA:BB:CC:DD:EE:02"]]
    assert wi.import_file(str(path))["points"] == expected
    assert wi.wardrive_points(text) == [tuple(point) for point in expected]
