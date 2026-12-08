"""Each complete DIV header binds the columns that follow it."""

import csv
import io

import pytest

from src.core import wardrive_import as wi

MAC = "AA:BB:CC:DD:EE:01"
DIV = ["epoch_ms", "lat", "lon", "ssid", "bssid"]


def _csv(rows, ending="\n"):
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator=ending).writerows(rows)
    return stream.getvalue()


def test_later_div_header_rebinds_columns(tmp_path):
    second = ["epoch_ms", "lon", "lat", "ssid", "bssid"]
    text = _csv([DIV, ["1700000000000", "31.01", "-71.01", "first", MAC],
                 second, ["1700000000001", "-71.02", "31.02", "second",
                          "AA:BB:CC:DD:EE:02"]])
    path = tmp_path / "joined.csv"
    path.write_bytes(text.encode())
    expected = [[31.01, -71.01, "first", MAC],
                [31.02, -71.02, "second", "AA:BB:CC:DD:EE:02"]]
    assert wi.import_file(str(path))["points"] == expected
    assert wi.wardrive_points(text) == [tuple(point) for point in expected]


@pytest.mark.parametrize("second", [
    DIV,
    ["epoch_ms", "lon", "lat", "ssid", "bssid"],
    [" \ufeff epoch_ms", "lon", "lat", "ssid", "bssid"],
])
def test_each_complete_header_sets_its_own_columns(tmp_path, second):
    first = dict(epoch_ms="1700000000000", lat="31.01", lon="-71.01",
                 ssid="first", bssid=MAC)
    later = dict(epoch_ms="1700000000001", lat="31.02", lon="-71.02",
                 ssid="second", bssid="AA:BB:CC:DD:EE:02")
    text = _csv([DIV, [first[name] for name in DIV], second,
                 [later[name.strip().lstrip("\ufeff").strip()] for name in second]])
    path = tmp_path / "joined.csv"
    path.write_bytes(text.encode())
    expected = [[31.01, -71.01, "first", MAC],
                [31.02, -71.02, "second", "AA:BB:CC:DD:EE:02"]]
    assert wi.import_file(str(path))["points"] == expected
    assert wi.wardrive_points(text) == [tuple(point) for point in expected]


def test_reordered_header_from_start_keeps_named_coordinates(tmp_path):
    fields = ["epoch_ms", "lon", "lat", "ssid", "bssid"]
    values = dict(epoch_ms="1700000000000", lat="31.01", lon="-71.01",
                  ssid="home", bssid=MAC)
    text = _csv([fields, [values[field] for field in fields]])
    path = tmp_path / "reordered.csv"
    path.write_bytes(text.encode())
    point = [31.01, -71.01, "home", MAC]
    assert wi.import_file(str(path))["points"] == [point]
    assert wi.wardrive_points(text) == [tuple(point)]
