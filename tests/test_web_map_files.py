from __future__ import annotations

import builtins
import json
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask.wrappers import Request

from src.core import local_paths, wardrive_import
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.wardrive_import import import_file
from src.ui.web import gate_api
from src.ui.web.app import create_app
from tests.test_map_file_fuzz import DIV_SEED, WIGLE_SEED, XML_SEED
from tests.test_map_file_fuzz import _database as _seed_database

CSV = (
    "WigleWifi-1.4,appRelease=1\n"
    "MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,"
    "AltitudeMeters,AccuracyMeters,Type\n"
    "AA:BB:CC:DD:EE:01,Home,[ESS],2020,6,-42,47.6,-122.3,0,0,WIFI\n"
)

NOT_HERE = ("A map file can be read only at this computer, in the app's own window "
            "or a browser on it; nothing was read.")


@pytest.fixture
def signed_in_map_client(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    made = []

    def create(**options):
        app, _ = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                            **options)
        made.append(app)
        client = app.test_client()
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = app.extensions["cc_web_credentials"].generation
            session["csrf"] = "test-token"
        return client

    yield create
    for app in made:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


@pytest.mark.parametrize("body", ["not JSON", None], ids=["invalid-json", "no-body"])
@pytest.mark.parametrize("place", ["remote", *gate_api._FORWARDED, "trusted-proxy"])
def test_route_refuses_requests_not_made_here_before_reading_body_or_disk(
        signed_in_map_client, monkeypatch, body, place):
    client = signed_in_map_client(**({"trusted_proxies": ["127.0.0.1"]}
                                  if place == "trusted-proxy" else {}))
    headers = {"X-CSRF-Token": "test-token"}
    if place in gate_api._FORWARDED:
        headers[place] = "host.invalid"
    address = "192.0.2.45" if place == "remote" else "127.0.0.1"

    def touched(*_args, **_kwargs):
        pytest.fail("the request body or local file was read")

    with monkeypatch.context() as patched:
        patched.setattr(Request, "get_json", touched)
        patched.setattr(local_paths, "refusal", touched)
        patched.setattr(Path, "lstat", touched)
        patched.setattr(builtins, "open", touched)
        patched.setattr(sqlite3, "connect", touched)
        response = client.post("/api/maps/import-file", data=body,
                               content_type="application/json", headers=headers,
                               environ_base={"REMOTE_ADDR": address})
    assert response.status_code == 403
    assert response.get_json() == {"ok": False, "code": "not_here", "message": NOT_HERE}


def test_route_refuses_remote_path_before_judging_it(signed_in_map_client, monkeypatch):
    client = signed_in_map_client()

    def touched(*_args, **_kwargs):
        pytest.fail("the remote path was judged or opened")

    with monkeypatch.context() as patched:
        patched.setattr(local_paths, "refusal", touched)
        patched.setattr(Path, "lstat", touched)
        patched.setattr(builtins, "open", touched)
        patched.setattr(sqlite3, "connect", touched)
        response = client.post("/api/maps/import-file", json={"path": "C:/absent.csv"},
                               headers={"X-CSRF-Token": "test-token"},
                               environ_base={"REMOTE_ADDR": "192.0.2.45"})
    assert response.status_code == 403
    assert response.get_json() == {"ok": False, "code": "not_here", "message": NOT_HERE}


def test_route_keeps_login_answer_before_origin_check(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    app, _ = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool())
    try:
        response = app.test_client().post("/api/maps/import-file", data="not JSON",
                                          content_type="application/json",
                                          environ_base={"REMOTE_ADDR": "192.0.2.45"})
        assert response.status_code == 401
        assert response.get_data(as_text=True) == "Authentication required.\n"
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


@pytest.mark.parametrize("name,seed,expected", [
    ("wigle", WIGLE_SEED, "wigle"),
    ("div_native", DIV_SEED, "div_native"),
    ("netxml", XML_SEED, "netxml"),
    ("kismet", None, "kismet"),
])
def test_route_imports_each_format_from_this_computer_without_forwarding(
        tmp_path, signed_in_map_client, name, seed, expected):
    path = tmp_path / name
    if seed is None:
        _seed_database(path)
    else:
        path.write_bytes(seed.encode("utf-8"))
    client = signed_in_map_client()
    response = client.post("/api/maps/import-file", json={"path": str(path)},
                           headers={"X-CSRF-Token": "test-token"})
    assert response.status_code == 200
    assert response.get_json() == import_file(str(path))
    assert response.get_json()["format"] == expected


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


@pytest.mark.parametrize("path", [
    "\\/host.invalid/share/x.csv",
    "/\\host.invalid\\share\\x.csv",
    "/\\?\\UNC\\host.invalid\\share\\x.csv",
    "\\/?/UNC/host.invalid/share/x.csv",
    "/\\.\\pipe\\x",
    "\\/./COM3",
    "/\\.\\PhysicalDrive0",
])
def test_mixed_separator_shares_and_devices_never_reach_file_system(path, monkeypatch):
    called = []

    def stood_in(*args, **kwargs):
        called.append((args, kwargs))
        raise FileNotFoundError("filesystem call was stood in")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "lstat", stood_in)
        patched.setattr(Path, "stat", stood_in)
        patched.setattr(Path, "open", stood_in)
        patched.setattr(os, "stat", stood_in)
        patched.setattr(os.path, "isfile", stood_in)
        patched.setattr(builtins, "open", stood_in)
        result = import_file(path)
    assert result["code"] == "invalid_path"
    assert called == []


def test_full_local_path_with_spaces_and_other_scripts_imports_with_either_separator(tmp_path):
    path = tmp_path / "Drive 空 白.wiglecsv"
    path.write_bytes(CSV.encode("utf-8"))
    for spelling in (str(path), str(path).replace("\\", "/")):
        result = import_file(spelling)
        assert result["ok"] is True
        assert result["points"] == [[47.6, -122.3, "Home", "AA:BB:CC:DD:EE:01"]]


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


def test_text_size_refusal_reads_only_header_from_held_file(tmp_path, monkeypatch):
    path = tmp_path / "large.wiglecsv"
    path.write_bytes(CSV.encode("utf-8"))
    monkeypatch.setattr(wardrive_import, "TEXT_FILE_LIMIT", len(CSV.encode()) - 1)
    original = builtins.open
    reads = []

    class WatchedFile:
        def __init__(self, source):
            self.source = source

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.source.__exit__(*args)

        def read(self, amount=-1):
            reads.append(amount)
            return self.source.read(amount)

        def fileno(self):
            return self.source.fileno()

    def watched(name, *args, **kwargs):
        return WatchedFile(original(name, *args, **kwargs))

    with monkeypatch.context() as patched:
        patched.setattr(builtins, "open", watched)
        assert import_file(str(path))["code"] == "too_large"
    assert reads == [16]


def test_database_size_refusal_checks_held_file_before_reading(tmp_path, monkeypatch):
    path = tmp_path / "large.kismet"
    path.write_bytes(b"SQLite format 3\x00" + b"x" * 20)
    monkeypatch.setattr(wardrive_import, "DATABASE_FILE_LIMIT", len(path.read_bytes()) - 1)
    original = builtins.open
    reads = []

    class WatchedFile:
        def __init__(self, source):
            self.source = source

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.source.__exit__(*args)

        def fileno(self):
            return self.source.fileno()

        def read(self, amount=-1):
            reads.append(amount)
            return self.source.read(amount)

    with monkeypatch.context() as patched:
        patched.setattr(builtins, "open", lambda name, *args, **kwargs: WatchedFile(
            original(name, *args, **kwargs)))
        assert import_file(str(path))["code"] == "too_large"
    assert reads == []


def test_text_size_refusal_uses_fstat_when_earlier_size_is_stale(tmp_path, monkeypatch):
    path = tmp_path / "growing.wiglecsv"
    path.write_bytes(CSV.encode("utf-8"))
    info = path.lstat()
    original = Path.lstat
    monkeypatch.setattr(wardrive_import, "TEXT_FILE_LIMIT", 100)

    def old_size(self):
        if self == path:
            return SimpleNamespace(st_mode=info.st_mode, st_size=100,
                                   st_dev=info.st_dev, st_ino=info.st_ino)
        return original(self)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "lstat", old_size)
        assert import_file(str(path))["code"] == "too_large"


def test_text_read_limit_catches_bytes_added_after_fstat(tmp_path, monkeypatch):
    path = tmp_path / "growing.wiglecsv"
    path.write_bytes(CSV.encode("utf-8")[:30])
    monkeypatch.setattr(wardrive_import, "TEXT_FILE_LIMIT", 100)
    original = builtins.open

    class GrowingFile:
        def __init__(self, source):
            self.source = source
            self.reads = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.source.__exit__(*args)

        def fileno(self):
            return self.source.fileno()

        def read(self, amount=-1):
            self.reads += 1
            return self.source.read(amount) if self.reads == 1 else b"A" * 101

    with monkeypatch.context() as patched:
        patched.setattr(builtins, "open", lambda name, *args, **kwargs: GrowingFile(
            original(name, *args, **kwargs)))
        assert import_file(str(path)).get("code") == "too_large"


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


def test_database_import_leaves_file_bytes_unchanged(tmp_path, monkeypatch):
    path = tmp_path / "sample.kismet"
    _database(path, 1)
    before = path.read_bytes()
    assert before[:16] == b"SQLite format 3\x00"
    original = sqlite3.connect
    opened = []

    def observed(name, *args, **kwargs):
        opened.append((name, kwargs.get("uri")))
        return original(name, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(sqlite3, "connect", observed)
        result = import_file(str(path))
    assert result["ok"] is True, result
    assert result["format"] == "kismet"
    assert result["count"] == 1
    assert opened == [(path.resolve().as_uri() + "?mode=ro&immutable=1", True)]
    assert path.read_bytes() == before


def test_actual_point_ceiling_accepts_5000_and_refuses_5001(tmp_path):
    path = tmp_path / "many.wiglecsv"
    header = CSV.rsplit("\n", 2)[0] + "\n"
    rows = [f"AA:BB:CC:{number >> 16 & 255:02X}:{number >> 8 & 255:02X}:{number & 255:02X},"
            "Name,[ESS],2020,6,-40,47.6,-122.3,0,0,WIFI\n"
            for number in range(5001)]
    path.write_bytes((header + "".join(rows[:5000])).encode("utf-8"))
    assert import_file(str(path))["count"] == 5000
    path.write_bytes((header + "".join(rows)).encode("utf-8"))
    assert import_file(str(path))["code"] == "too_many_points"
