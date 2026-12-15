"""Ordinary import shapes survive every leading front and line ending."""

import csv
import io

import pytest

from src.core import wardrive_import as wi

MAC = "AA:BB:CC:DD:EE:01"
MARK = "\ufeff"
POINT = [31.01, -71.01, "home", MAC]
DIV = ["epoch_ms", "lat", "lon", "ssid", "bssid"]
DIV_ROW = ["1700000000000", "31.01", "-71.01", "home", MAC]
W14 = ["MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "RSSI",
       "CurrentLatitude", "CurrentLongitude", "AltitudeMeters", "AccuracyMeters", "Type"]
R14 = [MAC, "home", "[ESS]", "2026", "6", "-50", "31.01", "-71.01", "0", "0", "WIFI"]
W16 = ["MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "Frequency", "RSSI",
       "CurrentLatitude", "CurrentLongitude", "AltitudeMeters", "AccuracyMeters",
       "RCOIs", "MFGrid", "Type"]
R16 = [MAC, "home", "[ESS]", "2026", "6", "2412", "-50", "31.01", "-71.01",
       "0", "0", "0", "0", "WIFI"]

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
CASES = {
    "div": ("div_native", [DIV, DIV_ROW]),
    "wigle14-first-header": ("wigle", [["WigleWifi-1.4"], W14, R14]),
    "wigle14-first-only": ("wigle", [["WigleWifi-1.4"], R14]),
    "wigle14-header-only": ("wigle", [W14, R14]),
    "wigle14-bare": ("wigle", [R14]),
    "wigle16-first-header": ("wigle", [["WigleWifi-1.6"], W16, R16]),
    "wigle16-first-only": ("wigle", [["WigleWifi-1.6"], R16]),
    "wigle16-header-only": ("wigle", [W16, R16]),
    "wigle16-bare": ("wigle", [R16]),
}


def _csv(rows, ending):
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator=ending).writerows(rows)
    return stream.getvalue()


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("ending", ENDINGS)
@pytest.mark.parametrize("front", FRONTS)
def test_each_import_shape_keeps_its_exact_point(tmp_path, case, ending, front):
    expected_format, rows = CASES[case]
    line_end = ENDINGS[ending]
    text = FRONTS[front].replace("{e}", line_end) + _csv(rows, line_end)
    path = tmp_path / "list.csv"
    path.write_bytes(text.encode("utf-8"))
    assert wi.import_file(str(path)) == {
        "ok": True, "format": expected_format, "count": 1, "points": [POINT],
    }
