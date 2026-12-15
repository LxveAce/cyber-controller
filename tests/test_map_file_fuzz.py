"""Malformed files for each local map import format."""

from __future__ import annotations

import builtins
import csv
import io
import json
import sqlite3
from xml.sax.saxutils import escape

import pytest

from src.core.wardrive_import import import_file

WIGLE_SEED = (
    "WigleWifi-1.4,count=1\n"
    "MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,"
    "AltitudeMeters,AccuracyMeters,Type\n"
    "AA:BB:CC:DD:EE:01,Name,[ESS],2020,6,-40,47.6,-122.3,0,0,WIFI\n"
)
DIV_SEED = (
    "epoch_ms,utc,date,lat,lon,alt_m,fix,sats,hdop,radio,ssid,bssid,ch,rssi_dbm,auth\n"
    "1,12:00:00,2020-01-01,47.6,-122.3,0,1,8,1,WIFI,Name,AA:BB:CC:DD:EE:01,6,-40,WPA2\n"
)
XML_SEED = (
    '<detection-run count="1"><wireless-network number="1" type="infrastructure">'
    "<SSID><essid>Name</essid></SSID><BSSID>AA:BB:CC:DD:EE:01</BSSID>"
    "<gps-info><avg-lat>47.6</avg-lat><avg-lon>-122.3</avg-lon></gps-info>"
    "</wireless-network></detection-run>"
)
DB_SCHEMA = (
    "CREATE TABLE KISMET (db_version INT, declared_count INT);"
    "INSERT INTO KISMET VALUES (8, 1);"
    "CREATE TABLE devices (phyname TEXT, devmac TEXT, avg_lat REAL, avg_lon REAL, "
    "type TEXT, device BLOB);"
)
DB_ROW = ("IEEE802.11", "AA:BB:CC:DD:EE:01", 47.6, -122.3, "Wi-Fi AP",
          {"dot11.device": {"dot11.device.last_beaconed_ssid": "Name"}})
PATH_VALUE = r"C:\evil\other.kismet"
HOSTILE_NAME = " \n<script>alert(1)</script>\x01=HYPERLINK(\"file:///x\")\r名前\t "
XML_NAME = HOSTILE_NAME.replace("\x01", "").replace("\r", "")


def _csv_with_name(seed, name):
    lines = seed.splitlines()
    row = next(csv.reader([lines[-1]]))
    row[1 if seed.startswith("WigleWifi") else 10] = name
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(row)
    return "\n".join(lines[:-1]) + "\n" + output.getvalue()


def _database(path, row=DB_ROW, declared_count=1):
    connection = sqlite3.connect(path)
    connection.executescript(DB_SCHEMA)
    connection.execute("UPDATE KISMET SET declared_count=?", (declared_count,))
    connection.execute("INSERT INTO devices VALUES (?,?,?,?,?,?)", (*row[:5], json.dumps(row[5])))
    connection.commit()
    connection.close()


@pytest.mark.parametrize("name,seed", [
    ("wigle", WIGLE_SEED), ("div_native", DIV_SEED), ("netxml", XML_SEED),
])
def test_every_truncation_of_small_text_seed_returns_a_result(tmp_path, name, seed):
    path = tmp_path / name
    data = seed.encode("utf-8")
    for cut in range(len(data)):
        path.write_bytes(data[:cut])
        result = import_file(str(path))
        assert isinstance(result["ok"], bool), (name, cut)


def test_every_truncation_of_small_database_seed_returns_a_result(tmp_path):
    complete = tmp_path / "complete.kismet"
    _database(complete)
    data = complete.read_bytes()
    path = tmp_path / "cut.kismet"
    for cut in range(len(data)):
        path.write_bytes(data[:cut])
        result = import_file(str(path))
        assert isinstance(result["ok"], bool), cut


@pytest.mark.parametrize("name,body", [
    ("wigle", WIGLE_SEED.replace("47.6", "wrong", 1)),
    ("div_native", DIV_SEED.replace("47.6", "wrong", 1)),
    ("netxml", XML_SEED.replace("47.6", "wrong", 1)),
    ("netxml", XML_SEED.replace("Name", "A\x01B", 1)),
    ("wigle", WIGLE_SEED.replace("count=1", "count=999999999")),
    ("div_native", DIV_SEED.replace("1,12:00", "999999999,12:00")),
    ("netxml", XML_SEED.replace('count="1"', 'count="999999999"')),
    ("wigle", WIGLE_SEED + "A" * (1024 * 1024) + "\n"),
    ("div_native", DIV_SEED + "A" * (1024 * 1024) + "\n"),
    ("netxml", XML_SEED.replace("</detection-run>", "<!--" + "A" * (1024 * 1024)
                               + "--></detection-run>")),
], ids=["wigle-wrong", "div-wrong", "xml-wrong", "xml-control", "wigle-count", "div-count",
        "xml-count", "wigle-long", "div-long", "xml-long"])
def test_wrong_types_false_counts_and_long_lines_do_not_escape(tmp_path, name, body):
    path = tmp_path / name
    path.write_bytes(body.encode("utf-8"))
    assert isinstance(import_file(str(path))["ok"], bool)


@pytest.mark.parametrize("name,body", [
    ("wigle", _csv_with_name(WIGLE_SEED, HOSTILE_NAME)),
    ("div_native", _csv_with_name(DIV_SEED, HOSTILE_NAME)),
    ("netxml", XML_SEED.replace("<essid>Name</essid>",
                                f"<essid>{escape(XML_NAME)}</essid>")),
])
def test_text_formats_keep_name_as_data_byte_for_byte(tmp_path, name, body):
    path = tmp_path / name
    path.write_bytes(body.encode("utf-8"))
    result = import_file(str(path))
    assert result["points"][0][2] == (XML_NAME if name == "netxml" else HOSTILE_NAME)


def test_database_keeps_name_as_data_byte_for_byte(tmp_path):
    path = tmp_path / "name.kismet"
    row = (*DB_ROW[:5], {"dot11.device": {"dot11.device.last_beaconed_ssid": HOSTILE_NAME}})
    _database(path, row)
    assert import_file(str(path))["points"][0][2] == HOSTILE_NAME


@pytest.mark.parametrize("seed", [WIGLE_SEED, DIV_SEED])
def test_path_like_value_in_each_csv_field_never_opens_it(tmp_path, monkeypatch, seed):
    path = tmp_path / "local.csv"
    fields = next(csv.reader([seed.splitlines()[-1]]))
    original = builtins.open
    opened = []

    def observed(name, *args, **kwargs):
        opened.append(str(name))
        return original(name, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(builtins, "open", observed)
        for index in range(len(fields)):
            changed = fields.copy()
            changed[index] = PATH_VALUE
            output = io.StringIO(newline="")
            csv.writer(output, lineterminator="\n").writerow(changed)
            path.write_text("\n".join(seed.splitlines()[:-1]) + "\n" + output.getvalue(),
                            encoding="utf-8")
            assert isinstance(import_file(str(path))["ok"], bool)
    assert opened == [str(path)] * len(fields)


def test_path_like_value_in_each_xml_text_field_never_opens_it(tmp_path, monkeypatch):
    path = tmp_path / "local.netxml"
    original = builtins.open
    opened = []

    def observed(name, *args, **kwargs):
        opened.append(str(name))
        return original(name, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(builtins, "open", observed)
        for value in ("Name", "AA:BB:CC:DD:EE:01", "47.6", "-122.3", 'count="1"',
                      'number="1"', 'type="infrastructure"'):
            path.write_text(XML_SEED.replace(value, escape(PATH_VALUE), 1), encoding="utf-8")
            assert isinstance(import_file(str(path))["ok"], bool)
    assert opened == [str(path)] * 7


def test_database_wrong_types_count_and_path_fields_do_not_open_another_file(tmp_path,
                                                                            monkeypatch):
    original_open = builtins.open
    original_connect = sqlite3.connect

    def checked_import(path):
        opened = []
        connected = []

        def observed_open(name, *args, **kwargs):
            opened.append(str(name))
            return original_open(name, *args, **kwargs)

        def observed_connect(name, *args, **kwargs):
            connected.append(str(name))
            return original_connect(name, *args, **kwargs)

        with monkeypatch.context() as patched:
            patched.setattr(builtins, "open", observed_open)
            patched.setattr(sqlite3, "connect", observed_connect)
            result = import_file(str(path))
        assert opened == [str(path)]
        assert len(connected) == 1
        assert connected[0].startswith(path.resolve().as_uri() + "?mode=ro&immutable=1")
        return result

    for index in range(5):
        path = tmp_path / f"field-{index}.kismet"
        row = list(DB_ROW)
        row[index] = PATH_VALUE
        _database(path, tuple(row), declared_count=999999999)
        assert isinstance(checked_import(path)["ok"], bool)
    path = tmp_path / "json.kismet"
    _database(path, (*DB_ROW[:5], {"dot11.device": {"dot11.device.last_beaconed_ssid":
                                              PATH_VALUE}}))
    assert checked_import(path)["points"][0][2] == PATH_VALUE


def test_database_long_name_does_not_escape(tmp_path):
    path = tmp_path / "long.kismet"
    _database(path, (*DB_ROW[:5], {"dot11.device": {"dot11.device.last_beaconed_ssid":
                                              "A" * (1024 * 1024)}}))
    assert isinstance(import_file(str(path))["ok"], bool)
