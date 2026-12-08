"""The Kismet value bound also works with SQLite before octet_length()."""

import json
import re
import sqlite3

import pytest

from src.core import wardrive_import as wi


def _device(name, byte_count, *, blob):
    value = json.dumps({"dot11.device": {"dot11.device.last_beaconed_ssid": name}},
                       ensure_ascii=False)
    value += " " * (byte_count - len(value.encode("utf-8")))
    assert len(value.encode("utf-8")) == byte_count
    return value.encode("utf-8") if blob else value


def _database(path, limit):
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE KISMET (db_version INT); INSERT INTO KISMET VALUES (8);"
                      "CREATE TABLE devices (phyname TEXT, devmac TEXT, avg_lat REAL, "
                      "avg_lon REAL, type TEXT, device BLOB);")
    for n, (blob, size) in enumerate((
            (False, limit - 1), (False, limit), (False, limit + 1),
            (True, limit - 1), (True, limit), (True, limit + 1))):
        con.execute("INSERT INTO devices VALUES (?,?,?,?,?,?)",
                    ("IEEE802.11", f"AA:BB:CC:DD:00:{n:02X}", 47.6, -122.3,
                     "Wi-Fi AP", _device("Café", size, blob=blob)))
    con.commit()
    con.close()


@pytest.mark.parametrize("version", [(3, 37, 0), (3, 49, 1)], ids=["older", "newer"])
def test_blob_and_text_share_byte_bound_on_both_sqlite_forms(tmp_path, monkeypatch, version):
    path = tmp_path / "six-values.kismet"
    limit = 100
    _database(path, limit)
    monkeypatch.setattr(sqlite3, "sqlite_version_info", version)
    monkeypatch.setattr(wi, "DEVICE_VALUE_LIMIT", limit)
    if version < (3, 43, 0):
        connect = sqlite3.connect

        class OlderConnection(sqlite3.Connection):
            def execute(self, sql, parameters=(), /):
                if "octet_length" in sql:
                    raise sqlite3.OperationalError("no such function: octet_length")
                return super().execute(sql, parameters)

        monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: connect(
            *args, factory=OlderConnection, **kwargs))
    answer = wi.import_file(str(path))
    assert answer.get("count") == 4
    assert answer["skipped_oversize"] == 2
    assert [point[2] for point in answer["points"]] == ["Café"] * 4


def test_older_sqlite_statements_use_only_its_supported_functions(tmp_path, monkeypatch):
    path = tmp_path / "statements.kismet"
    _database(path, 100)
    statements = []
    connect = sqlite3.connect

    class WatchedConnection(sqlite3.Connection):
        def execute(self, sql, parameters=(), /):
            statements.append(sql)
            return super().execute(sql, parameters)

    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 37, 0))
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: connect(
        *args, factory=WatchedConnection, **kwargs))
    assert wi.import_file(str(path))["count"] == 6
    assert len(statements) == 10  # two schema checks, version, rows, and six values
    calls = {name.lower() for sql in statements
             for name in re.findall(r"\b([A-Za-z_][A-Za-z_0-9]*)\s*\(", sql)}
    assert calls == {"substr", "length", "cast"}
