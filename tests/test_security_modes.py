from itertools import product

import pytest

from src.core.drive import report
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field.observation import Observation
from src.core.field.security import Security, SecurityLabel, parse_security
from src.core.hostradio import wifi_sweep
from tests.test_drive_report import saved, sighting
from tests.test_security_table import CIPHERS, ESP, LABELS, READERS
from tests.test_survey_security_label import incidents

# Driver codes in field/radio_units.py and survey strings in test_survey_security_label.py.
DRIVER = {
    "Open": ("OPEN",),
    "WEP": ("WEP",),
    "WPA": ("WPA_PSK",),
    "WPA2": ("WPA2_PSK", "WPA_WPA2_PSK"),
    "WPA3": ("WPA3_PSK", "WPA3_EXT_PSK", "WPA3_EXT_PSK_MIXED_MODE", "DPP"),
    "WPA2/3": ("WPA2_WPA3_PSK",),
    "EAP": ("WPA2_ENTERPRISE", "WPA3_ENT_192", "WPA3_ENTERPRISE", "WPA2_WPA3_ENTERPRISE",
            "WPA_ENTERPRISE"),
    "WAPI": ("WAPI_PSK",),
    "OWE": ("OWE",),
    "Unknown": ("UNKNOWN",),
}
# test_lxveos_grammar_holds_every_value_the_firmware_prints.py lists all nine auth words.
LXVEOS = {
    "Open": ("open",), "WEP": ("wep",), "WPA": ("wpa",), "WPA2": ("wpa2", "wpa/2"),
    "EAP": ("wpa2-ent",), "WPA3": ("wpa3",), "WPA2/3": ("wpa2/3",), "Unknown": ("?",),
}
# nmcli, netsh and iw examples in test_hostradio_wifi.py and words in wifi_sweep._summary_auth.
HOST = {
    "WPA": ("WPA1",),
    "WPA2": ("WPA2-Personal",),
    "WPA2/3": ("WPA2 WPA3", "[WPA2-PSK-CCMP+TKIP][RSN-SAE-CCMP+TKIP][ESS]"),
    "EAP": ("802.1X", "WPA3-ENT", "ENTERPRISE"),
    "WPA3": ("SAE",),
}
# Exact variants of the separated forms, including the abbreviated management labels.
VARIANTS = {
    "WPA": ("WPAPSK", "WPA1PSK"),
    "WPA2": ("WPA2PSK", "WPAWPA2", "WPAWPA2PSK", "RSNA", "RSNAPSK", "RSNPSK"),
    "WPA2/3": ("WPA2/3", "WPA2WPA3", "WPA2WPA3PSK", "PSK+SAE"),
    "WPA3": ("WPA3SAE", "WPA3PSK"),
    "WAPI": ("WAPIPSK", "WAPICERT", "WAPI_CERT"),
    "EAP": ("MGT", "ENT", "WPA2-MGT", "WPA2EAP", "WPA3EAP", "WPAEAP", "WPA2Enterprise",
            "WPA3Enterprise", "IEEE802.1X"),
}
MEANINGS = {
    "Open": Security.OPEN, "Unknown": Security.UNKNOWN, "WEP": Security.WEP,
    "WPA": Security.WPA, "WPA2": Security.WPA2, "WPA3": Security.WPA3,
    "WPA2/3": Security.WPA3, "OWE": Security.WPA3, "WAPI": Security.WAPI,
    "EAP": Security.ENTERPRISE,
}


def spellings():
    for text, _, mode, *_ in LABELS:
        if isinstance(text, str):
            yield text, mode
    for source in (DRIVER, LXVEOS, HOST, VARIANTS):
        for mode, labels in source.items():
            for label in labels:
                yield label, mode
    for code, cipher, wps in product(ESP, sorted(set(CIPHERS.values())), ("", "[WPS]")):
        yield ESP[code].format(cipher=cipher) + wps + "[ESS]", READERS[code][0]


def check_label(text, mode):
    label = SecurityLabel.of(text)
    assert label.text == text
    assert label.means is parse_security(text) is MEANINGS[mode]
    assert label.report_mode == mode
    assert label.is_open == (mode == "Open")
    assert label.is_protected == (mode not in ("Open", "Unknown"))
    assert label.known == (mode != "Unknown")
    assert (label.grade == "open") == label.is_open
    if not label.known:
        assert label.grade == "unknown"
        assert label.summary_word == text
    drive = report._Report()
    drive.add(Observation.from_json(sighting(auth=text)))
    data = drive.summary()
    assert [row["mode"] for row in data["security"] if row["count"]] == [mode]
    counts = data["wigle"]
    assert counts["open"] == int(mode == "Open")
    assert counts["wep"] == int(mode == "WEP")
    assert counts["wpa"] == int(mode in ("WPA", "WPA2", "WPA3", "WPA2/3", "OWE", "EAP"))
    assert counts["other"] == int(mode in ("Unknown", "WAPI"))


@pytest.mark.parametrize("text, mode", sorted(dict(spellings()).items()))
def test_source_and_joined_labels(text, mode):
    check_label(text, mode)


@pytest.mark.parametrize("text", [
    "[]", "[ESS][]", "[OPEN", "NONE?", "not open", "unknown-none", "[ESS][FAKE]",
    "OPENISH", "NONESUCH", "WPA20", "WPA2PSKish", "not-WPA2", "OVERPOWERED",
    "WEPON", "UNSAE", "RSNAX", "CHEAP", "[FAKE-WPA3][ESS]", "FAKE-WPS-TKIP",
    "[ESS-WPS]", "[ESS/IBSS]", "OPEN-WPA2", "[NONE][WEP]", "OPEN OPEN",
    "fake802.1X", "MGT42", "DPPed", "WAPIX", "WPA4", "WPA2/30", "[WPS]",
])
def test_unknowns_are_neither_open_nor_protected(text):
    check_label(text, "Unknown")


@pytest.mark.parametrize("code, mode", [(8, "WAPI"), (-1, "Unknown"), (17, "Unknown"),
                                        (18, "Unknown"), (255, "Unknown")])
def test_node_preserves_driver_meaning(code, mode):
    for wps in (False, True):
        check_label(SecurityLabel.from_esp_auth(code, 4, wps=wps).text, mode)


def test_saved_groups_and_points(tmp_path):
    store = SessionStore(tmp_path)
    labels = ["WAPI", "MGT", "802.1X", "RSNA", "WPA2/3", "OWE", "DPP", "CHEAP", "", "Open"]
    rows = [sighting(i, auth=text) for i, text in enumerate(labels, 1)]
    result = report.build_report(Front(store, None, ""), saved(store, *rows))
    assert {r["mode"]: r["count"] for r in result["security"] if r["count"]} == {
        "WAPI": 1, "EAP": 2, "WPA2": 1, "WPA2/3": 1, "OWE": 1, "WPA3": 1,
        "Unknown": 2, "Open": 1,
    }
    assert result["score"] == round((200 + 70 + 88 + 80 + 100) / 10)
    assert result["wigle"]["open"] == 1


@pytest.mark.parametrize("text, points", [
    ("[WPA2-PSK-TKIP][WPS][ESS]", 45),
    ("[WPA2-PSK-CCMP+TKIP][WPS][ESS]", 60),
    ("[WPA-PSK-TKIP][ESS]", 25),
    ("[WEP][WPS][ESS]", 0),
    ("WAPI", 0),
    ("WPA2/3", 88),
    ("MGT", 100),
    ("OWE", 80),
])
def test_report_points_use_parsed_flags(text, points):
    drive = report._Report()
    drive.add(Observation.from_json(sighting(auth=text)))
    assert drive.points == points


@pytest.mark.parametrize("text, mode", [
    ("[WPA2-PSK-CCMP-128][ESS]", "WPA2"),
    ("[WPA2-PSK-CCMP][ESS][MFPC]", "WPA2"),
    ("[WPA2-PSK-CCMP][ESS][P2P]", "WPA2"),
    ("[WPA2-FT/PSK-CCMP][ESS]", "WPA2"),
    ("WPA2-FT/PSK-CCMP", "WPA2"),
    ("[RSN-OWE-CCMP][RSN-SAE-CCMP][ESS]", "OWE"),
    ("WPA2-PSK AES", "WPA2"),
    ("WPA2-PSK SHA256", "WPA2"),
    ("WPA2-EAP SHA384", "EAP"),
    ("[FAKE-WPA3][WPA2-PSK-CCMP][ESS]", "WPA2"),
    ("[FAKE-EAP][WEP][ESS]", "WEP"),
    ("[WPA20]", "Unknown"),
    ("[WPA2][OTHER-NONE][ESS]", "Unknown"),
    ("[FAKE][OPEN][ESS]", "Unknown"),
    ("[WPA2][OTHER-OPEN][ESS]", "Unknown"),
    ("[WPA2][FAKE", "Unknown"),
    ("WPA2-PSK-MYSTERY", "Unknown"),
])
def test_suite_boundaries_and_board_words(text, mode):
    check_label(text, mode)


def test_iw_keeps_enterprise_with_an_unfamiliar_roaming_method():
    batch = wifi_sweep._Batch("fixture", 10, {})
    wifi_sweep._iw(batch, """BSS 02:ab:00:00:00:01(on wifi0)
        freq: 2412
        signal: -48 dBm
        SSID: Lab
        RSN:
            * Authentication suites: IEEE 802.1X FT/IEEE 802.1X""")
    row, = batch.rows
    assert row.auth == "[WPA2-EAP-CCMP][RSN-FTIEEE-CCMP][ESS]"
    check_label(row.auth, "EAP")


def rsn_label(*selectors):
    suite = bytes.fromhex("000fac04")
    body = b"\x01\x00" + suite + b"\x01\x00" + suite + len(selectors).to_bytes(2, "little")
    body += b"".join(bytes.fromhex("000fac" if code else "004096") + bytes([code])
                     for code in selectors)
    return wifi_sweep.security_from_elements(bytes([48, len(body)]) + body, 0x11)


@pytest.mark.parametrize("other", [0, 14, 16, 23])
def test_enterprise_with_an_unknown_selector(other):
    text = rsn_label(1, other)
    assert text == f"[WPA2-EAP-CCMP][RSN-{other}-CCMP][ESS]"
    check_label(text, "EAP")


def test_psk_with_an_unknown_selector():
    text = rsn_label(2, 7)
    assert text == "[WPA2-PSK-CCMP][RSN-7-CCMP][ESS]"
    check_label(text, "WPA2")


@pytest.mark.parametrize("code", [0, 7, 10, 14, 15, 16, 17, 21, 22, 23, 26])
def test_unidentified_method_proves_protection_only(code):
    text = rsn_label(code)
    assert text == f"[RSN-{code}-CCMP][ESS]"
    label = SecurityLabel.of(text)
    assert label.is_protected and label.known and not label.is_open
    assert label.grade == "unknown"
    drive = report._Report()
    drive.add(Observation.from_json(sighting(auth=text)))
    data = drive.summary()
    assert data["score"] == 0
    assert [r["mode"] for r in data["security"] if r["count"]] == ["Protected (method unknown)"]
    assert data["wigle"]["other"] == 1


@pytest.mark.parametrize("methods", [(17,), (1, 14)])
def test_open_copy_of_a_protected_network_still_warns(tmp_path, methods):
    rows = incidents("[ESS]", rsn_label(*methods), "host_wifi", tmp_path)
    assert [row["incident"] for row in rows] == ["eviltwin"]
