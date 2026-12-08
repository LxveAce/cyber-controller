"""A wardrive list uses its first row and each named column layout."""

import csv
import io

import pytest

from src.core import wardrive_import as wi

MAC = "AA:BB:CC:DD:EE:01"
DIV = ["epoch_ms", "lat", "lon", "ssid", "bssid"]
W14 = ["MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "RSSI",
       "CurrentLatitude", "CurrentLongitude", "AltitudeMeters", "AccuracyMeters", "Type"]
W16 = ["MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "Frequency", "RSSI",
       "CurrentLatitude", "CurrentLongitude", "AltitudeMeters", "AccuracyMeters",
       "RCOIs", "MFGrid", "Type"]


def _csv(rows, ending="\n"):
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator=ending).writerows(rows)
    return stream.getvalue()


def test_later_xml_looking_name_does_not_change_div_format(tmp_path):
    text = _csv([DIV, ["1700000000000", "31.01", "-71.01", "<wireless-network", MAC]])
    path = tmp_path / "div.csv"
    path.write_bytes(text.encode())
    point = [31.01, -71.01, "<wireless-network", MAC]
    assert wi.import_file(str(path)) == {
        "ok": True, "format": "div_native", "count": 1, "points": [point],
    }
    assert wi.wardrive_points(text) == [tuple(point)]


@pytest.mark.parametrize("marker", ["<detection-run", "<wireless-network"])
@pytest.mark.parametrize("kind,field", [
    ("div", "ssid"), ("div", "radio"),
    ("wigle14", "SSID"), ("wigle14", "AuthMode"), ("wigle14", "FirstSeen"),
    ("wigle16", "SSID"), ("wigle16", "AuthMode"), ("wigle16", "FirstSeen"),
    ("wigle16", "RCOIs"), ("wigle16", "MFGrid"),
])
def test_xml_element_name_in_list_text_remains_data(tmp_path, kind, field, marker):
    if kind == "div":
        fields = DIV + ["radio"]
        values = dict(epoch_ms="1700000000000", lat="31.01", lon="-71.01",
                      ssid="home", bssid=MAC, radio="WIFI")
        fmt = "div_native"
    else:
        fields = W14 if kind == "wigle14" else W16
        values = dict(MAC=MAC, SSID="home", AuthMode="[ESS]", FirstSeen="2026",
                      Channel="6", Frequency="2412", RSSI="-50", CurrentLatitude="31.01",
                      CurrentLongitude="-71.01", AltitudeMeters="0", AccuracyMeters="0",
                      RCOIs="0", MFGrid="0", Type="WIFI")
        fmt = "wigle"
    values[field] = marker
    text = _csv([fields, [values[name] for name in fields]])
    path = tmp_path / "name.csv"
    path.write_bytes(text.encode())
    point = [31.01, -71.01, values["ssid" if kind == "div" else "SSID"], MAC]
    assert wi.import_file(str(path)) == {
        "ok": True, "format": fmt, "count": 1, "points": [point],
    }
    assert wi.wardrive_points(text) == [tuple(point)]


@pytest.mark.parametrize("front", ["", "\n", "\ufeff", " \n\ufeff"])
def test_genuine_xml_head_keeps_declared_encoding(tmp_path, front):
    xml = ('<?xml version="1.0" encoding="ISO-8859-1"?>\n'
           '<!DOCTYPE detection-run SYSTEM "http://kismetwireless.net/kismet.netxml">\n'
           '<!-- captured network -->\n'
           '<detection-run><wireless-network><SSID><essid>CafÃ©</essid></SSID>'
           f'<BSSID>{MAC}</BSSID><gps-info><avg-lat>31.01</avg-lat>'
           '<avg-lon>-71.01</avg-lon></gps-info></wireless-network></detection-run>')
    text = front + xml
    path = tmp_path / "capture.netxml"
    path.write_bytes(front.encode("utf-8") + xml.encode("latin-1"))
    point = [31.01, -71.01, "CafÃ©", MAC]
    assert wi.import_file(str(path)) == {
        "ok": True, "format": "netxml", "count": 1, "points": [point],
    }
    assert wi.wardrive_points(text) == [tuple(point)]
