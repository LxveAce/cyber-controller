"""Carry each source's security evidence through the report, export and warning."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core import wardrive, wardrive_import
from src.core.alerts.drive_watch import DriveWatch
from src.core.drive import exports, report
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.hostradio import wifi_sweep
from tests.test_drive_report import sighting
from tests.test_security_modes import rsn_label

ADDRESS = "10:20:30:40:50:60"


def windows(cipher):
    batch = wifi_sweep._Batch("fixture", 5, {})
    wifi_sweep._netsh(batch, f"""SSID 1 : Lab
 Authentication : Open
 Encryption : {cipher}
 BSSID 1 : {ADDRESS}
 Signal : 80%
 Channel : 1""")
    row, = batch.rows
    return row.auth


def linux(capability):
    batch = wifi_sweep._Batch("fixture", 5, {})
    wifi_sweep._iw(batch, f"""BSS {ADDRESS}(on wlan0)
 freq: 2412
 signal: -55 dBm
 SSID: Lab
 {capability}""")
    row, = batch.rows
    return row.auth


def legacy(fields):
    return wardrive.parse_marauder_ap(f"BSSID: {ADDRESS} {fields}").auth


def multiline(labels):
    record = wardrive._ApAccumulator()
    for line in ("ESSID: Lab", *labels, f"BSSID: {ADDRESS}"):
        assert record.feed(line) is None
    return record.feed("RSSI: -45").auth


def imported(auth):
    text = wardrive.WIGLE_HEADER + "\n" + wardrive.csv_line(
        [ADDRESS, "Lab", auth, "2026-01-01 00:00:00", 1, 2412, -50, 40, -75, 0, 0, "", "", "WIFI"],
        wardrive.WIGLE_NUMERIC,
    )
    row, = wardrive_import.iter_wigle_rows(text)
    return row["auth"]


def warned(obs, peer, tmp_path):
    watch = DriveWatch(FieldHub(), dict, tmp_path)
    watch._consider = Mock()
    for item in (obs, replace(obs, address="20:30:40:50:60:70", auth=peer)):
        for offset in (0, 0.3, 0.6):
            watch._twin(replace(item, heard_at=item.heard_at + offset))
    return any(call.kwargs["incident"] == "eviltwin" for call in watch._consider.call_args_list)


@pytest.mark.parametrize("reader, value, expected, mode, points, bucket", [
    (windows, "WEP40", "[WEP][ESS]", "WEP", 5, "wep"),
    (windows, "WEP104", "[WEP][ESS]", "WEP", 5, "wep"),
    (windows, "WEP", "[WEP][ESS]", "WEP", 5, "wep"),
    (windows, "None", "[ESS]", "Open", 0, "open"),
    (windows, "CCMP", "", "Unknown", 0, "other"),
    (windows, "Future", "", "Unknown", 0, "other"),
    (linux, "", "", "Unknown", 0, "other"),
    (linux, "capability: ESS", "[ESS]", "Open", 0, "open"),
    (linux, "capability: ESS Privacy", "[WEP][ESS]", "WEP", 5, "wep"),
    (multiline, ("Auth: OPEN", "Security: WPA2"), "", "Unknown", 0, "other"),
    (multiline, ("Security: WPA2", "Auth: OPEN"), "", "Unknown", 0, "other"),
    (legacy, "| Security: OPEN | Auth: WPA2", "", "Unknown", 0, "other"),
    (legacy, "| Security: WPA2 | Auth: OPEN", "", "Unknown", 0, "other"),
    (legacy, "| Auth: WEP | Enc: WPA2", "", "Unknown", 0, "other"),
    (legacy, "| Security: OPEN | Auth: Future", "", "Unknown", 0, "other"),
    (legacy, "| Security: OPEN | Auth: OPEN", "[ESS]", "Open", 0, "open"),
    (legacy, "| Security: WPA2-Personal", "[WPA2-PERSONAL][ESS]", "WPA2", 70, "wpa"),
    (legacy, "| Security: WPA2-Enterprise", "[WPA2-ENTERPRISE][ESS]", "EAP", 100, "wpa"),
    (legacy, "| Security: WPA3-SAE", "[WPA3-SAE][ESS]", "WPA3", 100, "wpa"),
    (legacy, "| Security: WPA-PSK", "[WPA-PSK][ESS]", "WPA", 25, "wpa"),
    (legacy, "| Security: WPA2/WPA3", "[WPA2/WPA3][ESS]", "WPA2/3", 88, "wpa"),
    (legacy, "RSSI: -45 Security: WPA2", "[WPA2][ESS]", "WPA2", 70, "wpa"),
    (legacy, "RSSI: -45 Security: OPEN", "[ESS]", "Open", 0, "open"),
    (legacy, "| Encryption: WPA3", "[WPA3][ESS]", "WPA3", 100, "wpa"),
    (legacy, "| ESSID: Lab Security: OPEN", "", "Unknown", 0, "other"),
    (legacy, "| Security: WPA2_PSK", "", "Unknown", 0, "other"),
    (rsn_label, 192, "[RSN-192-CCMP][ESS]", "Protected (method unknown)", 0, "other"),
    (imported, "[RSN-256-CCMP][ESS]", None, "Protected (method unknown)", 0, "other"),
    (imported, "WPA3-192", None, "WPA3", 100, "wpa"),
    (imported, "[RSN-PSK-CCMP-128][ESS]", None, "WPA2", 70, "wpa"),
    (imported, "[WPA2-PSK][TKIP][ESS]", None, "WPA2", 55, "wpa"),
    (imported, "[WPA2-PSK-TKIP][CCMP][ESS]", None, "WPA2", 70, "wpa"),
    (imported, "[WPA2-PSK-TKIP][CCMP-256][ESS]", None, "WPA2", 70, "wpa"),
    (imported, "[WPA2-PSK-TKIP][CCMP+TKIP][ESS]", None, "WPA2", 70, "wpa"),
    (imported, "[RSN-SAE][TKIP][ESS]", None, "WPA3", 85, "wpa"),
    (imported, "[WPA2-PSK][WPS][TKIP][ESS]", None, "WPA2", 45, "wpa"),
    (imported, "[WPA2-PSK-CCMP][VENDOR:1][ESS]", None, "WPA2", 70, "wpa"),
    (imported, "[VENDOR:!#;,][WEP]", None, "WEP", 5, "wep"),
    (imported, "[VENDOR:OPEN][WEP]", None, "Unknown", 0, "other"),
    (imported, "[WPA2][VENDOR!NONE]", None, "Unknown", 0, "other"),
    (imported, "[VENDOR:1][ESS]", None, "Unknown", 0, "other"),
    (imported, "[WPA2][BROKEN", None, "Unknown", 0, "other"),
])
def test_security_evidence(reader, value, expected, mode, points, bucket, tmp_path):
    auth = reader(value)
    obs = Observation.from_json(sighting(address=ADDRESS, auth=auth))
    drive = report._Report()
    drive.add(obs)
    result = drive.summary()
    assert [r["mode"] for r in result["security"] if r["count"]] == [mode]
    assert result["score"] == points
    csv = exports._wigle(SimpleNamespace(sources=[], app_version="1"), [obs], None)
    row, = wardrive_import.iter_wigle_rows(csv)
    assert row["auth"] == auth == (value if expected is None else expected)
    counts = wardrive.summarize_wigle_csv(csv)
    assert counts == result["wigle"]
    for key in ("open", "wpa", "wep", "other"):
        assert counts[key] == int(key == bucket)
    assert warned(obs, "[ESS]", tmp_path) == (mode not in ("Open", "Unknown"))
    assert warned(obs, "WPA2", tmp_path) == (mode == "Open")


@pytest.mark.parametrize("kind", ["ble", "bt"])
def test_bluetooth_does_not_advertise_wifi_access(kind):
    obs = Observation.from_json(sighting(kind=kind, auth="[ESS]"))
    drive = report._Report()
    drive.add(obs)
    counts = drive.summary()["wigle"]
    assert counts["open"] == 0
    assert counts["other"] == counts["networks"] == 1
