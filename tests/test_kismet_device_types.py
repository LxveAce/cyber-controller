from __future__ import annotations

import json
import sqlite3

_DDL = """
CREATE TABLE KISMET (kismet_version TEXT, db_version INT, db_module TEXT);
CREATE TABLE devices (
    first_time INT, last_time INT, devkey TEXT, phyname TEXT, devmac TEXT,
    strongest_signal INT, min_lat REAL, min_lon REAL, max_lat REAL, max_lon REAL,
    avg_lat REAL, avg_lon REAL, bytes_data INT, type TEXT, device BLOB,
    UNIQUE(phyname, devmac) ON CONFLICT REPLACE
);
"""


def _make_kismet(path, rows, dtype="Wi-Fi AP"):
    """Build a version 8 database with coordinates in degrees and the same device type for every
    row.
    """
    con = sqlite3.connect(str(path))
    con.executescript(_DDL)
    con.execute("INSERT INTO KISMET VALUES ('synthetic', 8, 'kismetlog')")
    for mac, lat, lon, ssid in rows:
        dev = {"dot11.device": {"dot11.device.last_beaconed_ssid_record":
                                {"dot11.advertisedssid.ssid": ssid}}}
        con.execute(
            "INSERT INTO devices (first_time,last_time,devkey,phyname,devmac,strongest_signal,"
            "min_lat,min_lon,max_lat,max_lon,avg_lat,avg_lon,bytes_data,type,device) "
            "VALUES (0,0,?,'IEEE802.11',?,-40,?,?,?,?,?,?,0,?,?)",
            (mac.replace(":", ""), mac, lat, lon, lat, lon, lat, lon, dtype, json.dumps(dev)))
    con.commit()
    con.close()


def test_kismet_accepts_wds_and_adhoc_aps(tmp_path):
    # Kismet also reports WDS APs and Ad-Hoc cells as access points (kismet/phy_80211.cc).
    # Matching only Wi-Fi AP would miss them.
    from src.core.wardrive_import import kismet_db_to_points
    for i, dtype in enumerate(("Wi-Fi AP", "Wi-Fi WDS AP", "Wi-Fi Ad-Hoc")):
        p = tmp_path / f"t{i}.kismet"
        _make_kismet(p, [(f"AA:BB:CC:DD:EE:0{i}", 47.6, -122.3, "Net")], dtype=dtype)
        assert len(kismet_db_to_points(str(p))) == 1, dtype
    p = tmp_path / "client.kismet"
    _make_kismet(p, [("AA:BB:CC:DD:EE:09", 47.6, -122.3, "Net")], dtype="Wi-Fi Client")
    assert kismet_db_to_points(str(p)) == []
