import time
from dataclasses import replace

import pytest

from src.core.alerts.drive_watch import DriveWatch
from src.core.drive.recorder import _Representative
from src.core.field.hub import FieldHub
from src.core.field.observation import Observation
from src.core.field.security import Security, keep_label, parse_security
from src.core.field.source import SourceRef
from src.core.hostradio import deepscan, wifi_sweep
from src.core.hostradio.frame_rules import FrameRules
from src.core.qmnode import feed
from src.core.qmnode.wire import WifiSeen
from tests.test_board_road import board_rows

BSSID = bytes.fromhex("102233445566")
# Version 1, CCMP group, one CCMP pairwise suite, one PSK key management suite, no capabilities.
RSN = bytes([48, 20]) + bytes.fromhex("0100" "000fac04" "0100000fac04" "0100000fac02" "0000")
PRIVACY = 0x0011
OPEN = 0x0001


def beacon(capability=PRIVACY, elements=RSN, ssid=b"Home", body=True):
    radiotap = bytes.fromhex("00000800") + bytes(4)
    header = bytes.fromhex("8000" "0000") + b"\xff" * 6 + BSSID + BSSID + bytes(2)
    if not body:
        return radiotap + header
    fixed = bytes(8) + (100).to_bytes(2, "little") + capability.to_bytes(2, "little")
    return radiotap + header + fixed + bytes([0, len(ssid)]) + ssid + elements


def tshark_line(raw, ssid="Home", protected="0"):
    return "\t".join(("1700000000", "0x08", "FF:FF:FF:FF:FF:FF", "10:22:33:44:55:66",
                      "10:22:33:44:55:66", "2412", "-42", ssid, protected, raw.hex()))


def deep_label(raw):
    frame, stamp = deepscan._parse_line(tshark_line(raw), "wlan1")
    return deepscan._observation(frame, stamp).auth


def test_protected_beacon_without_protected_frame_bit_is_wpa2():
    label = deep_label(beacon())
    assert label == "[WPA2-PSK-CCMP][ESS]"
    assert parse_security(label) is Security.WPA2


def test_beacon_privacy_without_suites_is_wep_and_clear_capability_is_open():
    assert parse_security(deep_label(beacon(elements=b""))) is Security.WEP
    assert parse_security(deep_label(beacon(capability=OPEN, elements=b""))) is Security.OPEN


def test_beacon_without_capability_field_is_unknown():
    assert parse_security(deep_label(beacon(body=False))) is Security.UNKNOWN


def test_beacon_privacy_feeds_the_open_and_protected_clash_rule():
    rules = FrameRules(())
    events = []
    for capability, stamp in ((PRIVACY, 1.0), (OPEN, 2.0)):
        frame, _ = deepscan._parse_line(tshark_line(beacon(capability)), "wlan1")
        events += rules.feed(frame, stamp)
    assert [event.rule for event in events] == ["clash"]


@pytest.mark.parametrize(("text", "meaning"), [
    ("[ESS]", Security.OPEN), ("[WPS][ESS]", Security.OPEN), ("[IBSS]", Security.OPEN),
    ("OPEN", Security.OPEN), ("open", Security.OPEN), ("None", Security.OPEN),
    ("[WEP][ESS]", Security.WEP), ("WEP", Security.WEP),
    ("[WPA-PSK-TKIP][ESS]", Security.WPA), ("WPA_PSK", Security.WPA),
    ("[WPA2-PSK-CCMP][ESS]", Security.WPA2), ("WPA2_PSK", Security.WPA2),
    ("WPA_WPA2_PSK", Security.WPA2), ("[RSN-CCMP][ESS]", Security.WPA2), ("WPA2", Security.WPA2),
    ("[RSN-SAE-CCMP][ESS]", Security.WPA3), ("WPA2/WPA3", Security.WPA3),
    ("WPA2_WPA3_PSK", Security.WPA3), ("OWE", Security.WPA3),
    ("[WPA2-EAP-CCMP][ESS]", Security.ENTERPRISE), ("WPA2_ENTERPRISE", Security.ENTERPRISE),
    ("WPA3_ENT_192", Security.ENTERPRISE),
    ("", Security.UNKNOWN), ("unknown", Security.UNKNOWN), ("Misc [LE]", Security.UNKNOWN),
    (None, Security.UNKNOWN),
])
def test_every_source_dialect_has_one_meaning(text, meaning):
    assert parse_security(text) is meaning


def test_unknown_label_never_replaces_a_known_one():
    assert keep_label("[WPA2-PSK-CCMP][ESS]", "") == "[WPA2-PSK-CCMP][ESS]"
    assert keep_label("WPA2", "unknown") == "WPA2"
    assert keep_label("WPA2", "[ESS]") == "[ESS]"
    assert keep_label("", "unknown") == "unknown"


def wifi(address, auth, when, family="host_wifi"):
    return Observation(
        "wifi", address, "", "Shared network", None, auth, None, 1, 2412, "2.4", -60,
        False, None, None, "", when, when, None, None, None, None,
        SourceRef(family, "radio", via="", hops=None, air=False), None, None,
    )


def test_recorder_keeps_the_protected_label_after_an_unlabelled_sighting():
    first = wifi("10:20:30:40:50:60", "[WPA2-PSK-CCMP][ESS]", 100.0, "deepscan")
    held = _Representative(first, first)
    held.consider(replace(first, auth="unknown", source=SourceRef("board", "COM5", via="", hops=None, air=False),
                          heard_at=101.0))
    assert held.last.auth == "[WPA2-PSK-CCMP][ESS]"


def board_label(word):
    with board_rows(None) as (inputs, rows):
        inputs.publish("ap_found", dict(bssid="10:20:30:40:50:60", ssid="x",
                                       encryption=word), "COM5")
    return rows[0].auth


def node_label(auth):
    return feed._auth(WifiSeen(1, 0, "10:20:30:40:50:60", -60, 1, 2412, auth, 4, 4, 0, "x"))


SOURCES = {
    "board": (board_label("OPEN"), board_label("WPA2_PSK")),
    "host_wifi": (wifi_sweep._security([]), wifi_sweep._security([("RSN", ["PSK"], "CCMP")])),
    "deepscan": (deep_label(beacon(OPEN, b"")), deep_label(beacon())),
    "qm_node": (node_label(0), node_label(3)),
}


def incidents(open_label, protected_label, family, tmp_path):
    hub = FieldHub()
    watch = DriveWatch(hub, lambda: {"alerts": {"categories": ["eviltwin"]}}, tmp_path)
    watch.start("session")
    try:
        for address, auth in (("20:30:40:50:60:70", protected_label),
                              ("10:20:30:40:50:60", open_label)):
            for when in (100.0, 100.3, 100.6):
                hub.publish("observation", wifi(address, auth, when, family))
        until = time.monotonic() + 1
        while time.monotonic() < until and not watch.feed().rows:
            time.sleep(0.01)
        return watch.feed().rows
    finally:
        watch.stop()


@pytest.mark.parametrize("family", sorted(SOURCES))
def test_open_twin_after_protected_network_raises_incident_from_each_source(family, tmp_path):
    open_label, protected_label = SOURCES[family]
    rows = incidents(open_label, protected_label, family, tmp_path)
    assert [row["incident"] for row in rows] == ["eviltwin"]
    assert rows[0]["key"] == "10:20:30:40:50:60"


def test_unknown_label_is_not_taken_for_open_or_protected(tmp_path):
    assert incidents("[ESS]", "", "host_wifi", tmp_path) == []


def test_truncated_beacon_does_not_hide_a_privacy_clash():
    rules = FrameRules(())
    events = []
    for raw, stamp in ((beacon(PRIVACY), 1.0), (beacon(body=False), 2.0), (beacon(OPEN), 3.0)):
        frame, _ = deepscan._parse_line(tshark_line(raw), "wlan1")
        events += rules.feed(frame, stamp)
    assert [event.rule for event in events] == ["clash"]


def test_wapi_is_protected():
    assert parse_security("WAPI_PSK").is_protected
    assert parse_security("WAPI_CERT").is_protected


def test_unknown_label_on_a_later_sighting_keeps_the_access_point_protected(tmp_path):
    hub = FieldHub()
    watch = DriveWatch(hub, lambda: {"alerts": {"categories": ["eviltwin"]}}, tmp_path)
    watch.start("session")
    try:
        for when, auth in ((100.0, "WPA2_PSK"), (100.3, "WPA2_PSK"), (100.6, "unknown")):
            hub.publish("observation", wifi("20:30:40:50:60:70", auth, when, "board"))
        for when in (100.7, 101.0, 101.3):
            hub.publish("observation", wifi("10:20:30:40:50:60", "OPEN", when, "board"))
        until = time.monotonic() + 1
        while time.monotonic() < until and not watch.feed().rows:
            time.sleep(0.01)
        assert [row["incident"] for row in watch.feed().rows] == ["eviltwin"]
    finally:
        watch.stop()


def test_unknown_label_on_the_sighting_that_completes_the_pair_still_raises(tmp_path):
    hub = FieldHub()
    watch = DriveWatch(hub, lambda: {"alerts": {"categories": ["eviltwin"]}}, tmp_path)
    watch.start("session")
    try:
        for when in (100.0, 100.3):
            hub.publish("observation", wifi("20:30:40:50:60:70", "WPA2_PSK", when, "board"))
        for when in (100.4, 100.7, 101.0):
            hub.publish("observation", wifi("10:20:30:40:50:60", "OPEN", when, "board"))
        hub.publish("observation", wifi("20:30:40:50:60:70", "unknown", 101.1, "board"))
        until = time.monotonic() + 1
        while time.monotonic() < until and not watch.feed().rows:
            time.sleep(0.01)
        rows = watch.feed().rows
        assert [row["incident"] for row in rows] == ["eviltwin"]
        assert rows[0]["key"] == "10:20:30:40:50:60"
    finally:
        watch.stop()


@pytest.mark.parametrize("text", ["-", "OPN"])
def test_labels_no_source_is_known_to_write_for_open_stay_unknown(text):
    assert parse_security(text) is Security.UNKNOWN


# The firmware's own words: ESP32 Marauder, esp32_marauder/WiFiScan.cpp, security_int_to_string
# for survey lines and the access point info print.
MARAUDER_OPEN = ["[OPEN]", "Open"]
MARAUDER_PROTECTED = [
    "[WEP]", "[WPA_PSK]", "[WPA2_PSK]", "[WPA_WPA2_PSK]", "[WPA2]", "[WPA3_PSK]", "[WPA3]",
    "[WPA2_WPA3_PSK]", "[WAPI_PSK]", "WEP", "WPA", "WPA2", "WPA3", "WPA/WPA2 Mixed",
    "WPA2 Enterprise", "WPA3 Enterprise", "WAPI",
]


@pytest.mark.parametrize("text", MARAUDER_OPEN + MARAUDER_PROTECTED + ["Unknown"])
def test_marauder_words_read_as_the_firmware_means_them(text):
    meaning = parse_security(text)
    assert meaning.is_open == (text in MARAUDER_OPEN)
    assert meaning.is_protected == (text in MARAUDER_PROTECTED)
    assert meaning.known == (text != "Unknown")
