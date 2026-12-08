"""Bounds and exact placement for files made in this test's folder."""

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.core import wardrive_import as wi

WIGLE_FIELDS = ["MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "RSSI",
                "CurrentLatitude", "CurrentLongitude", "AltitudeMeters", "AccuracyMeters", "Type"]
DIV_FIELDS = ["epoch_ms", "utc", "date", "lat", "lon", "alt_m", "fix", "sats", "hdop",
              "radio", "ssid", "bssid", "ch", "rssi_dbm", "auth"]
MAC = "AA:BB:CC:DD:EE:01"


def database(path, rows=1):
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE KISMET (db_version INT); INSERT INTO KISMET VALUES (8);"
                      "CREATE TABLE devices (phyname TEXT, devmac TEXT, avg_lat REAL, "
                      "avg_lon REAL, type TEXT, device BLOB);")
    for n in range(rows):
        mac = f"AA:BB:CC:DD:{n // 256:02X}:{n % 256:02X}"
        device = json.dumps({"dot11.device": {"dot11.device.last_beaconed_ssid": f"AP {n}"}})
        con.execute("INSERT INTO devices VALUES (?,?,?,?,?,?)",
                    ("IEEE802.11", mac, 47.6, -122.3, "Wi-Fi AP", device))
    con.commit()
    con.close()


def kismet_shape_database(path, rows):
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE KISMET (kismet_version TEXT, db_version INT, db_module TEXT);"
        "INSERT INTO KISMET VALUES ('synthetic', 8, 'kismetlog');"
        "CREATE TABLE devices (first_time INT, last_time INT, devkey TEXT, phyname TEXT, "
        "devmac TEXT, strongest_signal INT, min_lat REAL, min_lon REAL, max_lat REAL, "
        "max_lon REAL, avg_lat REAL, avg_lon REAL, bytes_data INT, type TEXT, device BLOB, "
        "UNIQUE(phyname, devmac) ON CONFLICT REPLACE);")
    for n in range(rows):
        mac = f"AA:BB:CC:DD:{n // 256:02X}:{n % 256:02X}"
        device = json.dumps({"dot11.device": {"dot11.device.last_beaconed_ssid": f"AP {n}"}})
        con.execute("INSERT INTO devices VALUES (0,0,?,?,?,?,?,?,?,?,?, ?,0,?,?)",
                    (mac.replace(":", ""), "IEEE802.11", mac, -40,
                     47.6, -122.3, 47.6, -122.3, 47.6, -122.3,
                     "Wi-Fi AP", device))
    con.commit()
    con.close()


def view_database(path, select):
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE KISMET (db_version INT); INSERT INTO KISMET VALUES (8);")
    con.execute("CREATE VIEW devices AS " + select)
    con.commit()
    con.close()


@pytest.mark.parametrize("select", [
    "SELECT 'IEEE802.11' phyname, 'bad' devmac, 47.6 avg_lat, -122.3 avg_lon, "
    "'Wi-Fi AP' type, zeroblob(200*1024*1024) device",
    "WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<10000000) "
    "SELECT 'IEEE802.11' phyname, 'bad' devmac, 47.6 avg_lat, -122.3 avg_lon, "
    "'noise' type, '{}' device FROM n",
    "WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM n) "
    "SELECT 'IEEE802.11' phyname, 'bad' devmac, 47.6 avg_lat, -122.3 avg_lon, "
    "'noise' type, '{}' device FROM n",
], ids=["large-value", "many-rows", "endless"])
def test_view_work_is_refused_in_seconds_without_changing_file(tmp_path, select):
    path = tmp_path / "view.kismet"
    view_database(path, select)
    before = path.read_bytes()
    command = [sys.executable, "-c",
               "import json,sys; from src.core.wardrive_import import import_file; "
               "print(json.dumps(import_file(sys.argv[1])))", str(path)]
    started = time.monotonic()
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=5)
    except subprocess.TimeoutExpired:
        pytest.fail("a view kept the database reader busy for five seconds")
    assert time.monotonic() - started < 5
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["code"] == "unsupported"
    assert path.read_bytes() == before


@pytest.mark.parametrize("schema", ["devices-view", "KISMET-view", "devices-virtual"])
def test_only_ordinary_kismet_tables_are_read(tmp_path, schema):
    path = tmp_path / "not-ordinary.kismet"
    con = sqlite3.connect(path)
    if schema == "devices-view":
        con.executescript("CREATE TABLE KISMET (db_version INT); INSERT INTO KISMET VALUES (8);"
                          "CREATE VIEW devices AS SELECT 'IEEE802.11' phyname;")
    elif schema == "KISMET-view":
        con.executescript("CREATE VIEW KISMET AS SELECT 8 db_version;"
                          "CREATE TABLE devices (phyname TEXT);")
    else:
        con.executescript("CREATE TABLE KISMET (db_version INT); INSERT INTO KISMET VALUES (8);"
                          "CREATE VIRTUAL TABLE devices USING fts5(phyname,device);")
    con.commit()
    con.close()
    answer = wi.import_file(str(path))
    assert answer["code"] == "unsupported"
    assert "Kismet capture" in answer["message"]


def test_sql_step_budget_refuses_and_closes_connection(tmp_path, monkeypatch):
    path = tmp_path / "steps.kismet"
    database(path, 100)
    closed = []
    connect = sqlite3.connect

    class WatchedConnection(sqlite3.Connection):
        def close(self):
            closed.append(True)
            return super().close()

    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: connect(
        *args, factory=WatchedConnection, **kwargs))
    monkeypatch.setattr(wi, "SQL_STEP_LIMIT", 10)
    monkeypatch.setattr(wi, "_SQL_PROGRESS_INTERVAL", 1)
    assert wi.import_file(str(path)).get("code") == "read_too_long"
    assert closed == [True]


def test_row_budget_has_its_own_refusal(tmp_path, monkeypatch):
    path = tmp_path / "rows.kismet"
    database(path, 10)
    monkeypatch.setattr(wi, "ROW_LIMIT", 3)
    assert wi.import_file(str(path)).get("code") == "too_many_rows"


def test_overlong_device_value_is_skipped_and_counted(tmp_path, monkeypatch):
    path = tmp_path / "values.kismet"
    database(path, 3)
    con = sqlite3.connect(path)
    con.execute("UPDATE devices SET device=? WHERE devmac=?", ("x" * 10000,
                                                       "AA:BB:CC:DD:00:01"))
    con.commit()
    con.close()
    monkeypatch.setattr(wi, "DEVICE_VALUE_LIMIT", 1024)
    answer = wi.import_file(str(path))
    assert answer["count"] == 2
    assert answer["skipped_oversize"] == 1


def test_value_bound_counts_utf8_bytes_before_reading_value(tmp_path, monkeypatch):
    path = tmp_path / "utf8-value.kismet"
    database(path, 2)
    con = sqlite3.connect(path)
    con.execute("UPDATE devices SET device=? WHERE devmac=?", ("é" * 50,
                                                       "AA:BB:CC:DD:00:01"))
    con.commit()
    con.close()
    monkeypatch.setattr(wi, "DEVICE_VALUE_LIMIT", 90)
    answer = wi.import_file(str(path))
    assert answer.get("count") == 1
    assert answer.get("skipped_oversize") == 1


def test_genuine_ten_thousand_device_table_stays_within_step_budget(tmp_path):
    path = tmp_path / "long-drive.kismet"
    kismet_shape_database(path, 10000)
    used = {}
    points = wi.kismet_db_to_points(str(path), stats=used)
    assert len(points) == 10000
    assert 0 < used["steps"] < wi.SQL_STEP_LIMIT
    print("ten thousand devices used", used["steps"], "SQLite steps")


def test_fstat_checks_replacement_size_after_first_look(tmp_path, monkeypatch):
    chosen = tmp_path / "chosen.kismet"
    chosen.write_bytes(b"short")
    later = tmp_path / "later.kismet"
    later.write_bytes(b"SQLite format 3\x00" + b"x" * 64)
    original = Path.lstat
    swapped = False

    def after_look(self):
        nonlocal swapped
        info = original(self)
        if self == chosen and not swapped:
            swapped = True
            os.replace(later, chosen)
        return info

    monkeypatch.setattr(Path, "lstat", after_look)
    monkeypatch.setattr(wi, "DATABASE_FILE_LIMIT", 32)
    assert wi.import_file(str(chosen))["code"] in {"too_large", "changed"}


def test_replacement_with_another_kind_is_not_imported(tmp_path, monkeypatch):
    chosen = tmp_path / "chosen.csv"
    chosen.write_text("WigleWifi-1.4\n", encoding="utf-8")
    later = tmp_path / "later.kismet"
    database(later)
    original = Path.lstat
    swapped = False

    def after_look(self):
        nonlocal swapped
        info = original(self)
        if self == chosen and not swapped:
            swapped = True
            os.replace(later, chosen)
        return info

    monkeypatch.setattr(Path, "lstat", after_look)
    answer = wi.import_file(str(chosen))
    assert answer["code"] == "changed"
    assert "points" not in answer


def test_sqlite_open_error_is_not_an_empty_capture(tmp_path, monkeypatch):
    path = tmp_path / "unreadable.kismet"
    path.write_bytes(b"SQLite format 3\x00" + b"x" * 64)
    monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_k: (_ for _ in ()).throw(
        PermissionError("test stand-in")))
    assert wi.import_file(str(path))["code"] == "unreadable"


def test_sqlite_query_error_discards_partial_points(tmp_path, monkeypatch):
    path = tmp_path / "query-error.kismet"
    database(path, 2)
    connect = sqlite3.connect

    class BrokenCursor:
        def __init__(self, cursor):
            self.cursor = cursor
            self.read = 0

        def fetchone(self):
            self.read += 1
            if self.read == 2:
                raise sqlite3.OperationalError("disk I/O error")
            return self.cursor.fetchone()

    class BrokenConnection(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            cursor = super().execute(sql, *args, **kwargs)
            return BrokenCursor(cursor) if sql.startswith("SELECT rowid") else cursor

    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: connect(
        *args, factory=BrokenConnection, **kwargs))
    answer = wi.import_file(str(path))
    assert answer["code"] == "unreadable"
    assert "points" not in answer


def test_sqlite_name_identity_is_checked_after_read(tmp_path, monkeypatch):
    path = tmp_path / "identity.kismet"
    database(path)
    stat = Path.stat

    def changed(chosen, *args, **kwargs):
        info = stat(chosen, *args, **kwargs)
        if chosen == path and kwargs.get("follow_symlinks", True):
            class OtherIdentity:
                st_dev = info.st_dev
                st_ino = info.st_ino + 1

            return OtherIdentity()
        return info

    monkeypatch.setattr(Path, "stat", changed)
    assert wi.import_file(str(path)).get("code") == "changed"


def test_held_database_cannot_be_replaced_without_refusal(tmp_path, monkeypatch):
    path = tmp_path / "held.kismet"
    later = tmp_path / "replacement.kismet"
    database(path)
    database(later)
    original = wi.kismet_db_to_points
    attempted = []

    def replace_while_held(name, **options):
        try:
            os.replace(later, path)
        except PermissionError:
            attempted.append("blocked")
        else:
            attempted.append("replaced")
        return original(name, **options)

    monkeypatch.setattr(wi, "kismet_db_to_points", replace_while_held)
    answer = wi.import_file(str(path))
    print("held replacement was", attempted[0])
    assert attempted == ["blocked"] or (attempted == ["replaced"] and
                                        answer.get("code") == "changed")
    if attempted == ["blocked"]:
        assert answer.get("points") == [[47.6, -122.3, "AP 0", "AA:BB:CC:DD:00:00"]]


def test_active_wal_is_refused_without_changing_sidecars(tmp_path):
    path = tmp_path / "still-open.kismet"
    database(path, 0)
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("INSERT INTO devices VALUES (?,?,?,?,?,?)",
                ("IEEE802.11", MAC, 47.6, -122.3, "Wi-Fi AP", "{}"))
    con.commit()
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    try:
        answer = wi.import_file(str(path))
        assert answer["code"] == "capture_open"
        assert "Close Kismet" in answer["message"]
        assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    finally:
        con.close()


@pytest.mark.parametrize("kind", ["wigle", "div"])
def test_reordered_header_places_point_at_named_coordinates(tmp_path, kind):
    if kind == "wigle":
        values = {"MAC": MAC, "SSID": "Name", "AuthMode": "[ESS]", "FirstSeen": "2020",
                  "Channel": "6", "RSSI": "-40", "CurrentLatitude": "47.6",
                  "CurrentLongitude": "-122.3", "AltitudeMeters": "0", "AccuracyMeters": "0",
                  "Type": "WIFI"}
        text = "WigleWifi-1.4\n" + ",".join(reversed(WIGLE_FIELDS)) + "\n" + ",".join(
            values[k] for k in reversed(WIGLE_FIELDS)) + "\n"
    else:
        values = dict.fromkeys(DIV_FIELDS, "1")
        values.update(lat="47.6", lon="-122.3", ssid="Name", bssid=MAC, radio="WIFI")
        text = ",".join(reversed(DIV_FIELDS)) + "\n" + ",".join(
            values[k] for k in reversed(DIV_FIELDS)) + "\n"
    path = tmp_path / "reordered.csv"
    path.write_text(text, encoding="utf-8")
    assert wi.import_file(str(path)).get("points") == [[47.6, -122.3, "Name", MAC]]


def test_named_wigle_1_4_layout_places_rows_without_column_names(tmp_path):
    path = tmp_path / "headerless.csv"
    row = f"{MAC},Name,[ESS],2020,6,-40,47.6,-122.3,0,0,WIFI\n"
    path.write_text("WigleWifi-1.4\n" + row, encoding="utf-8")
    assert wi.import_file(str(path))["points"] == [[47.6, -122.3, "Name", MAC]]
    ambiguous = f"{MAC},Name,[ESS],2020,6,-40,-50,47.6,-70.01,0,WIFI,extra,extra,WIFI\n"
    path.write_text("WigleWifi-1.4\n" + ambiguous, encoding="utf-8")
    answer = wi.import_file(str(path))
    assert answer["points"] == [[-50.0, 47.6, "Name", MAC]]


def test_bare_ambiguous_wigle_row_needs_column_names(tmp_path):
    ambiguous = f"{MAC},Name,[ESS],2020,6,-40,-50,47.6,-70.01,0,WIFI,extra,extra,WIFI\n"
    path = tmp_path / "bare-ambiguous.csv"
    path.write_text(ambiguous, encoding="utf-8")
    assert wi.import_file(str(path)).get("code") == "unsupported"


@pytest.mark.parametrize("kind", ["wigle", "div"])
def test_latin1_csv_name_keeps_its_letter(tmp_path, kind):
    if kind == "wigle":
        text = "WigleWifi-1.4\n" + ",".join(WIGLE_FIELDS) + "\n" + (
            f"{MAC},Zoë,[ESS],2020,6,-40,47.6,-122.3,0,0,WIFI\n")
    else:
        values = dict.fromkeys(DIV_FIELDS, "1")
        values.update(lat="47.6", lon="-122.3", ssid="Zoë", bssid=MAC, radio="WIFI")
        text = ",".join(DIV_FIELDS) + "\n" + ",".join(values[k] for k in DIV_FIELDS) + "\n"
    path = tmp_path / "latin1.csv"
    path.write_bytes(text.encode("latin-1"))
    assert wi.import_file(str(path))["points"][0][2] == "Zoë"


def test_genuine_netxml_doctype_and_latin1_are_read_without_fetch(tmp_path, monkeypatch):
    path = tmp_path / "capture.netxml"
    path.write_bytes((
        '<?xml version="1.0" encoding="ISO-8859-1"?>\n'
        '<!DOCTYPE detection-run SYSTEM "http://kismetwireless.net/kismet-3.1.0.dtd">\n'
        f'<detection-run><wireless-network><SSID><essid>Zoë</essid></SSID><BSSID>{MAC}'
        '</BSSID><gps-info><avg-lat>47.6</avg-lat><avg-lon>-122.3</avg-lon>'
        '</gps-info></wireless-network></detection-run>').encode("latin-1"))
    monkeypatch.setattr("urllib.request.urlopen", lambda *_a, **_k: pytest.fail("network fetch"))
    assert wi.import_file(str(path)).get("points") == [[47.6, -122.3, "Zoë", MAC]]


def test_genuine_netxml_doctype_as_first_line_is_read(tmp_path, monkeypatch):
    path = tmp_path / "doctype-first.netxml"
    path.write_bytes((
        '<!DOCTYPE detection-run SYSTEM "http://kismetwireless.net/kismet-3.1.0.dtd">\n'
        f'<detection-run><wireless-network><SSID><essid>Name</essid></SSID><BSSID>{MAC}'
        '</BSSID><gps-info><avg-lat>47.6</avg-lat><avg-lon>-122.3</avg-lon>'
        '</gps-info></wireless-network></detection-run>').encode("utf-8"))
    monkeypatch.setattr("urllib.request.urlopen", lambda *_a, **_k: pytest.fail("network fetch"))
    assert wi.import_file(str(path)).get("points") == [[47.6, -122.3, "Name", MAC]]


@pytest.mark.parametrize("kind,format_name", [
    ("wigle", "wigle"), ("div", "div_native"), ("xml", "netxml"),
    ("kismet", "kismet"),
])
def test_ten_ordinary_points_in_each_format_are_exact(tmp_path, kind, format_name):
    path = tmp_path / f"ten-{kind}"
    expected = []
    lines = []
    for n in range(10):
        mac = f"AA:BB:CC:DD:{n // 256:02X}:{n % 256:02X}"
        name = f"AP {n}"
        expected.append([47.6, -122.3, name, mac])
        if kind == "wigle":
            lines.append(f"{mac},{name},[ESS],2020,6,-40,47.6,-122.3,0,0,WIFI")
        elif kind == "div":
            lines.append(f"1,12:00,2020,47.6,-122.3,0,1,8,1,WIFI,{name},{mac},6,-40,WPA2")
        elif kind == "xml":
            lines.append(f"<wireless-network><SSID><essid>{name}</essid></SSID><BSSID>{mac}"
                         "</BSSID><gps-info><avg-lat>47.6</avg-lat><avg-lon>-122.3</avg-lon>"
                         "</gps-info></wireless-network>")
    if kind == "kismet":
        database(path, 10)
    else:
        text = ("WigleWifi-1.4\n" + ",".join(WIGLE_FIELDS) + "\n" + "\n".join(lines)
                if kind == "wigle" else
                ",".join(DIV_FIELDS) + "\n" + "\n".join(lines)
                if kind == "div" else
                "<detection-run>" + "".join(lines) + "</detection-run>")
        path.write_bytes(text.encode("utf-8"))
    assert wi.import_file(str(path)) == {"ok": True, "format": format_name,
                                         "count": 10, "points": expected}


@pytest.mark.xfail(reason="E9j third part owns the Windows drive-qualified path rule", strict=True)
def test_root_relative_windows_path_waits_for_e9j(monkeypatch):
    monkeypatch.setattr(Path, "lstat", lambda _self: pytest.fail("path reached disk"))
    assert wi.import_file("/capture/map.csv")["code"] == "invalid_path"
