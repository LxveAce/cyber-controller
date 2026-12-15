"""CSV line endings and incomplete snippets at the file-import boundary."""

import csv
import io

import pytest

from src.core import wardrive_import as wi

MACS = ("AA:BB:CC:00:00:01", "AA:BB:CC:00:00:02")
DIV = ["epoch_ms", "lat", "lon", "ssid", "bssid", "rssi", "channel", "auth"]
WIGLE = ["MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "RSSI",
         "CurrentLatitude", "CurrentLongitude", "AltitudeMeters", "AccuracyMeters", "Type"]


def _csv(rows, ending):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator=ending)
    writer.writerows(rows)
    return stream.getvalue()


def _list(kind, ending):
    if kind == "div":
        rows = [DIV]
        rows += [["1700000000000", str(40.5 + n / 10), str(-74.5 - n / 10),
                  f"Place {n}", MACS[n], "-60", "6", "WPA2"] for n in range(2)]
    elif kind in ("wigle-preheader", "wigle-header"):
        rows = ([WIGLE] if kind == "wigle-header" else
                [["WigleWifi-1.4", "count=2"], WIGLE])
        rows += [[MACS[n], f"Place {n}", "[ESS]", "2020", "6", "-40",
                  str(40.5 + n / 10), str(-74.5 - n / 10), "0", "0", "WIFI"]
                 for n in range(2)]
    elif kind == "wigle-no-header-14":
        rows = [["WigleWifi-1.4", "count=2"]]
        rows += [[MACS[n], f"Place {n}", "[ESS]", "2020", "6", "-40",
                  str(40.5 + n / 10), str(-74.5 - n / 10), "0", "0", "WIFI"]
                 for n in range(2)]
    else:
        rows = [["WigleWifi-1.6", "count=2"]]
        rows += [[MACS[n], f"Place {n}", "[ESS]", "2020", "6", "2412", "-40",
                  str(40.5 + n / 10), str(-74.5 - n / 10), "0", "0", "0", "0", "WIFI"]
                 for n in range(2)]
    return _csv(rows, ending)


@pytest.mark.parametrize("kind", ["div", "wigle-preheader", "wigle-header",
                                   "wigle-no-header-14", "wigle-no-header-16"])
def test_cr_only_list_keeps_both_exact_points(tmp_path, kind):
    path = tmp_path / "carriage-return-only.csv"
    path.write_bytes(_list(kind, "\r").encode("utf-8"))
    answer = wi.import_file(str(path))
    assert answer.get("format") == ("div_native" if kind == "div" else "wigle")
    assert answer.get("count") == 2
    assert answer["points"] == [[40.5 + n / 10, -74.5 - n / 10,
                                 f"Place {n}", MACS[n]] for n in range(2)]


def test_cr_only_header_without_points_is_an_empty_list(tmp_path):
    path = tmp_path / "empty-wigle.csv"
    path.write_bytes(_csv([WIGLE], "\r").encode("utf-8"))
    assert wi.import_file(str(path)).get("code") == "no_points"


def test_cr_only_header_with_unmappable_row_is_an_empty_list(tmp_path):
    rows = [WIGLE, [MACS[0], "No fix", "[ESS]", "2020", "6", "-40",
                    "0", "0", "0", "0", "WIFI"]]
    path = tmp_path / "unmappable-wigle.csv"
    path.write_bytes(_csv(rows, "\r").encode("utf-8"))
    assert wi.import_file(str(path)).get("code") == "no_points"


@pytest.mark.parametrize("kind", ["div", "wigle-preheader", "wigle-header",
                                   "wigle-no-header-14", "wigle-no-header-16", "netxml"])
@pytest.mark.parametrize("ending", ["\n", "\r", "\r\n"])
def test_latin1_with_utf8_bom_keeps_format_and_name(tmp_path, kind, ending):
    if kind == "netxml":
        text = ('<?xml version="1.0" encoding="ISO-8859-1"?>' + ending +
                '<detection-run><wireless-network><SSID><essid>Café</essid></SSID>'
                '<BSSID>AA:BB:CC:00:00:01</BSSID><gps-info><avg-lat>40.5</avg-lat>'
                '<avg-lon>-74.5</avg-lon></gps-info></wireless-network></detection-run>')
    else:
        text = _list(kind, ending).replace("Place 0", "Café 0")
    path = tmp_path / "latin1-with-bom.txt"
    path.write_bytes(b"\xef\xbb\xbf" + text.encode("latin-1"))
    answer = wi.import_file(str(path))
    assert answer.get("format") == ("div_native" if kind == "div" else
                                    "netxml" if kind == "netxml" else "wigle")
    assert answer.get("count") == (1 if kind == "netxml" else 2)
    assert answer["points"][0][2] == ("Café" if kind == "netxml" else "Café 0")


@pytest.mark.parametrize("head", ['"open quote', '"quoted\rline",other\rheader',
                                  "\x00,first\rsecond", "X" * 4096, "\r\n\r"])
def test_sniff_any_incomplete_head_returns_a_format_or_unknown(head):
    try:
        answer = wi.sniff_wardrive_format(head)
    except Exception:
        answer = "raised"
    assert answer in {
        "netxml", "div_native", "wigle", "unknown"}
