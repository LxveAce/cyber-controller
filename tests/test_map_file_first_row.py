"""Blank and marked rows before a wardrive list's first useful row."""

import pytest

from src.core import wardrive_import as wi

MARK = "\ufeff"
MAC = "AA:BB:CC:DD:EE:01"
POINT = [40.1, -74.1, "home", MAC]
WIGLE = ("WigleWifi-1.4,appRelease=1,model=x{e}"
         "MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,"
         "AltitudeMeters,AccuracyMeters,Type{e}"
         "aa:bb:cc:dd:ee:01,home,[WPA2],2026-01-01 00:00:00,6,-50,40.1,-74.1,5,3,WIFI{e}")
DIV = ("epoch_ms,lat,lon,ssid,bssid{e}"
       "1700000000000,40.1,-74.1,home,aa:bb:cc:dd:ee:01{e}")
BARE = "aa:bb:cc:dd:ee:01,home,[WPA2],2026-01-01 00:00:00,6,-50,40.1,-74.1,5,3,WIFI{e}"
FORMATS = {"wigle": (WIGLE, "wigle"), "div": (DIV, "div_native"),
           "bare": (BARE, "wigle")}
FRONTS = {
    "nothing": "",
    "empty": "{e}",
    "two-empty": "{e}{e}",
    "blank": " {e}",
    "tab": "\t{e}",
    "mark-line": MARK + "{e}",
    "mark-header": MARK,
    "two-marks-header": MARK + MARK,
    "mark-blank": MARK + " {e}",
}
ENDINGS = {"LF": "\n", "CRLF": "\r\n", "CR": "\r"}


@pytest.mark.parametrize("kind", FORMATS)
@pytest.mark.parametrize("ending", ENDINGS)
@pytest.mark.parametrize("front", FRONTS)
def test_import_and_readers_keep_first_useful_row(tmp_path, kind, ending, front):
    body, expected_format = FORMATS[kind]
    text = (FRONTS[front] + body).replace("{e}", ENDINGS[ending])
    assert wi.sniff_wardrive_format(text) == expected_format
    path = tmp_path / "front.csv"
    path.write_bytes(text.encode("utf-8"))
    answer = wi.import_file(str(path))
    assert (answer.get("format"), answer.get("count"), answer.get("points")) == (
        expected_format, 1, [POINT])

    decoded = path.read_bytes().decode("utf-8-sig")
    assert wi.sniff_wardrive_format(decoded) == expected_format
    if kind == "div":
        assert wi.div_native_to_points(decoded) == [tuple(POINT)]
    else:
        rows = list(wi.iter_wigle_rows(decoded))
        assert len(rows) == 1
        assert (rows[0]["mac"].upper(), rows[0]["lat"], rows[0]["lon"], rows[0]["ssid"]) == (
            MAC, "40.1", "-74.1", "home")
        assert wi._has_wigle_header(decoded) is (kind == "wigle")


@pytest.mark.parametrize("ending", ENDINGS.values())
def test_two_field_empty_row_still_settles_format(ending):
    assert wi.sniff_wardrive_format("," + ending + WIGLE.replace("{e}", ending)) == "unknown"


@pytest.mark.parametrize("ending", ENDINGS.values())
@pytest.mark.parametrize("kind", FORMATS)
def test_quoted_empty_first_row_still_settles_format(ending, kind):
    body, _ = FORMATS[kind]
    assert wi.sniff_wardrive_format('""' + ending + body.replace("{e}", ending)) == "unknown"


@pytest.mark.parametrize("kind", ["wigle", "div", "bare"])
@pytest.mark.parametrize("ending", ENDINGS.values())
def test_multiple_marks_after_blank_front_keep_the_point(tmp_path, kind, ending):
    body, expected_format = FORMATS[kind]
    text = body.replace("{e}", ending).replace("home", "Café")
    path = tmp_path / "front-with-marks.csv"
    path.write_bytes(ending.encode("ascii") + (MARK * 2).encode("utf-8") +
                     text.encode("latin-1"))
    answer = wi.import_file(str(path))
    assert (answer.get("format"), answer.get("count")) == (expected_format, 1)
    assert answer["points"][0][2] == "Café"


@pytest.mark.parametrize("ending", ENDINGS.values())
def test_xml_declaration_after_blank_front_keeps_declared_encoding(tmp_path, ending):
    body = ('<?xml version="1.0" encoding="ISO-8859-1"?>' + ending +
            '<detection-run><wireless-network><SSID><essid>Café</essid></SSID>'
            '<BSSID>AA:BB:CC:DD:EE:01</BSSID><gps-info><avg-lat>40.1</avg-lat>'
            '<avg-lon>-74.1</avg-lon></gps-info></wireless-network></detection-run>')
    path = tmp_path / "front.xml"
    path.write_bytes(ending.encode("ascii") + body.encode("latin-1"))
    answer = wi.import_file(str(path))
    assert (answer.get("format"), answer.get("count"), answer.get("points")) == (
        "netxml", 1, [POINT[:2] + ["Café", POINT[3]]])
