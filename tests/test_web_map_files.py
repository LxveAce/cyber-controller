from __future__ import annotations

import builtins
import json
import sqlite3
from pathlib import Path

import pytest

from src.core import wardrive_import
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.wardrive_import import import_file
from src.ui.web.app import create_app

CSV = (
    "WigleWifi-1.4,appRelease=1\n"
    "MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,"
    "AltitudeMeters,AccuracyMeters,Type\n"
    "AA:BB:CC:DD:EE:01,Home,[ESS],2020,6,-42,47.6,-122.3,0,0,WIFI\n"
)


def test_core_imports_a_person_chosen_file(tmp_path):
    path = tmp_path / "drive.wiglecsv"
    path.write_text(CSV, encoding="utf-8")

    result = import_file(str(path))

    assert result == {
        "ok": True,
        "format": "wigle",
        "count": 1,
        "points": [[47.6, -122.3, "Home", "AA:BB:CC:DD:EE:01"]],
    }


def test_route_requires_sign_in_and_request_token(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    path = tmp_path / "drive.wiglecsv"
    path.write_text(CSV, encoding="utf-8")
    app, _ = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    try:
        app.config["map_points"] = ["existing layer"]
        client = app.test_client()
        url = "/api/maps/import-file"
        assert client.post(url, json={"path": str(path)}).status_code == 401
        assert client.post(url, json={"path": str(tmp_path / "absent.csv")}).status_code == 401
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = app.extensions["cc_web_credentials"].generation
            session["csrf"] = "test-token"
        assert client.post(url, json={"path": str(path)}).status_code == 403
        assert client.post(url, json={"path": str(tmp_path / "absent.csv")}).status_code == 403
        response = client.post(url, json={"path": str(path)},
                               headers={"X-CSRF-Token": "test-token"})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.get_json() == import_file(str(path))
        hostile_name = "=1+1\n<script>alert(1)</script>"
        path.write_bytes(CSV.replace("Home", '"' + hostile_name + '"').encode("utf-8"))
        hostile = client.post(url, json={"path": str(path)},
                              headers={"X-CSRF-Token": "test-token"})
        assert hostile.status_code == 200
        assert hostile.get_json()["points"][0][2] == hostile_name
        absent = client.post(url, json={"path": str(tmp_path / "absent.csv")},
                             headers={"X-CSRF-Token": "test-token"})
        assert absent.status_code == 404
        assert absent.get_json()["code"] == "not_found"
        empty = tmp_path / "empty.wiglecsv"
        empty.write_bytes(CSV.rsplit("\n", 2)[0].encode("utf-8") + b"\n")
        no_points = client.post(url, json={"path": str(empty)},
                                headers={"X-CSRF-Token": "test-token"})
        assert no_points.status_code == 422
        assert no_points.get_json()["code"] == "no_points"
        assert no_points.get_json()["ok"] is False
        assert "points" not in no_points.get_json()
        assert app.config["map_points"] == ["existing layer"]
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def test_refuses_bad_paths_without_opening_them(tmp_path, monkeypatch):
    attempted = []

    def forbidden(*args, **kwargs):
        attempted.append(args)
        raise AssertionError("a refused path reached the file system")

    with monkeypatch.context() as patched:
        patched.setattr(builtins, "open", forbidden)
        patched.setattr(Path, "stat", forbidden)
        for path in (None, "", "https://example.invalid/log.csv", r"\\server\share\log.csv",
                     r"C:\capture\CON.txt", r"C:\capture\COM1.log", r"\\.\PhysicalDrive0"):
            result = import_file(path)
            assert result["ok"] is False
            assert result["code"] == "invalid_path"
    assert attempted == []


def test_distinguishes_missing_directory_unreadable_and_unknown(tmp_path, monkeypatch):
    assert import_file(str(tmp_path / "absent.csv"))["code"] == "not_found"
    assert import_file(str(tmp_path))["code"] == "not_file"
    unknown = tmp_path / "unknown.txt"
    unknown.write_text("ordinary text", encoding="utf-8")
    assert import_file(str(unknown))["code"] == "unsupported"
    with monkeypatch.context() as patched:
        original = builtins.open

        def unreadable(path, *args, **kwargs):
            if str(path) == str(unknown):
                raise PermissionError("private location")
            return original(path, *args, **kwargs)

        patched.setattr(builtins, "open", unreadable)
        result = import_file(str(unknown))
    assert result["code"] == "unreadable"
    assert "private location" not in result["message"]


@pytest.mark.parametrize("kind,content,limit_name", [
    ("text", CSV.encode(), "TEXT_FILE_LIMIT"),
    ("database", b"SQLite format 3\x00" + b"x" * 20, "DATABASE_FILE_LIMIT"),
])
def test_refuses_entire_file_over_its_named_ceiling(tmp_path, monkeypatch, kind, content, limit_name):
    path = tmp_path / kind
    path.write_bytes(content)
    monkeypatch.setattr(wardrive_import, limit_name, len(content) - 1)
    result = import_file(str(path))
    assert result["ok"] is False
    assert result["code"] == "too_large"
    assert str(len(content) - 1) in result["message"]
    assert "points" not in result


def _database(path, count):
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE KISMET (db_version INT); INSERT INTO KISMET VALUES (8);"
        "CREATE TABLE devices (phyname TEXT, devmac TEXT, avg_lat REAL, avg_lon REAL, "
        "type TEXT, device BLOB);"
    )
    for number in range(count):
        mac = f"AA:BB:CC:DD:{number // 256:02X}:{number % 256:02X}"
        device = json.dumps({"dot11.device": {"dot11.device.last_beaconed_ssid": f"AP{number}"}})
        connection.execute("INSERT INTO devices VALUES (?,?,?,?,?,?)",
                           ("IEEE802.11", mac, 47.6, -122.3, "Wi-Fi AP", device))
    connection.commit()
    connection.close()


@pytest.mark.parametrize("format_name", ["text", "database"])
def test_refuses_whole_import_above_point_ceiling(tmp_path, monkeypatch, format_name):
    path = tmp_path / format_name
    if format_name == "text":
        path.write_text(CSV + CSV.splitlines()[-1].replace("EE:01", "EE:02"), encoding="utf-8")
    else:
        _database(path, 2)
    monkeypatch.setattr(wardrive_import, "POINT_LIMIT", 1)
    result = import_file(str(path))
    assert result["ok"] is False
    assert result["code"] == "too_many_points"
    assert "1" in result["message"]
    assert "points" not in result


def test_database_import_leaves_file_bytes_unchanged(tmp_path):
    path = tmp_path / "sample.kismet"
    _database(path, 1)
    before = path.read_bytes()
    result = import_file(str(path))
    assert result["format"] == "kismet"
    assert result["count"] == 1
    assert path.read_bytes() == before
