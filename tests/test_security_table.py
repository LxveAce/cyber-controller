from itertools import product
from pathlib import Path

import pytest

from src.core import wifi_analyzer
from src.core.drive import report, summary_csv
from src.core.field.observation import Observation
from src.core.field.security import Security, SecurityLabel, keep_label, parse_security
from src.core.hostradio import wifi_sweep
from src.core.qmnode import feed
from src.core.qmnode.wire import WifiSeen
from tests.test_drive_report import sighting

LABELS = [
    ("[ESS]", Security.OPEN, "Open", "OPEN", True, "open"),
    ("[WPS][ESS]", Security.OPEN, "Open", "[WPS][ESS]", True, "open"),
    ("[IBSS]", Security.OPEN, "Open", "[IBSS]", True, "open"),
    ("OPEN", Security.OPEN, "Open", "OPEN", True, "open"),
    ("open", Security.OPEN, "Open", "open", True, "open"),
    ("None", Security.OPEN, "Open", "None", True, "open"),
    ("[WEP][ESS]", Security.WEP, "WEP", "WEP", False, "weak"),
    ("WEP", Security.WEP, "WEP", "WEP", False, "weak"),
    ("[WPA-PSK-TKIP][ESS]", Security.WPA, "WPA", "WPA", False, "weak"),
    ("WPA_PSK", Security.WPA, "WPA", "WPA_PSK", False, "weak"),
    ("[WPA2-PSK-CCMP][ESS]", Security.WPA2, "WPA2", "WPA2", False, "strong"),
    ("WPA2_PSK", Security.WPA2, "WPA2", "WPA2_PSK", False, "strong"),
    ("WPA_WPA2_PSK", Security.WPA2, "WPA2", "WPA_WPA2_PSK", False, "strong"),
    ("[RSN-CCMP][ESS]", Security.WPA2, "WPA2", "[RSN-CCMP][ESS]", False, "strong"),
    ("WPA2", Security.WPA2, "WPA2", "WPA2", False, "strong"),
    ("[RSN-SAE-CCMP][ESS]", Security.WPA3, "WPA3", "[RSN-SAE-CCMP][ESS]", False, "strong"),
    ("[WPA-PSK-TKIP][RSN-SAE-CCMP][ESS]", Security.WPA3, "WPA2/3", "WPA", False, "strong"),
    ("[WPA2-PSK-CCMP][WPA3-SAE-CCMP][ESS]", Security.WPA3, "WPA2/3", "WPA3/WPA2", False, "strong"),
    ("WPA2/WPA3", Security.WPA3, "WPA2/3", "WPA2/WPA3", False, "strong"),
    ("WPA2_WPA3_PSK", Security.WPA3, "WPA2/3", "WPA2_WPA3_PSK", False, "strong"),
    ("OWE", Security.WPA3, "OWE", "OWE", False, "unknown"),
    ("[WPA2-EAP-CCMP][ESS]", Security.ENTERPRISE, "EAP", "WPA2", False, "strong"),
    ("WPA2_ENTERPRISE", Security.ENTERPRISE, "EAP", "WPA2_ENTERPRISE", False, "strong"),
    ("WPA3_ENT_192", Security.ENTERPRISE, "EAP", "WPA3_ENT_192", False, "strong"),
    ("", Security.UNKNOWN, "Unknown", "", False, "unknown"),
    ("unknown", Security.UNKNOWN, "Unknown", "unknown", False, "unknown"),
    ("Misc [LE]", Security.UNKNOWN, "Unknown", "Misc [LE]", False, "unknown"),
    (None, Security.UNKNOWN, "Unknown", "", False, "unknown"),
    ("[OPEN]", Security.OPEN, "Open", "[OPEN]", True, "open"),
    ("Open", Security.OPEN, "Open", "Open", True, "open"),
    ("[WEP]", Security.WEP, "WEP", "WEP", False, "weak"),
    ("[WPA_PSK]", Security.WPA, "WPA", "[WPA_PSK]", False, "weak"),
    ("[WPA2_PSK]", Security.WPA2, "WPA2", "[WPA2_PSK]", False, "strong"),
    ("[WPA_WPA2_PSK]", Security.WPA2, "WPA2", "[WPA_WPA2_PSK]", False, "strong"),
    ("[WPA2]", Security.WPA2, "WPA2", "WPA2", False, "strong"),
    ("[WPA3_PSK]", Security.WPA3, "WPA3", "[WPA3_PSK]", False, "strong"),
    ("[WPA3]", Security.WPA3, "WPA3", "WPA3", False, "strong"),
    ("[WPA2_WPA3_PSK]", Security.WPA3, "WPA2/3", "[WPA2_WPA3_PSK]", False, "strong"),
    ("[WAPI_PSK]", Security.WAPI, "WAPI", "[WAPI_PSK]", False, "unknown"),
    ("WPA", Security.WPA, "WPA", "WPA", False, "weak"),
    ("WPA3", Security.WPA3, "WPA3", "WPA3", False, "strong"),
    ("WPA/WPA2 Mixed", Security.WPA2, "WPA2", "WPA/WPA2 Mixed", False, "strong"),
    ("WPA2 Enterprise", Security.ENTERPRISE, "EAP", "WPA2 Enterprise", False, "strong"),
    ("WPA3 Enterprise", Security.ENTERPRISE, "EAP", "WPA3 Enterprise", False, "strong"),
    ("WAPI", Security.WAPI, "WAPI", "WAPI", False, "unknown"),
    ("Unknown", Security.UNKNOWN, "Unknown", "Unknown", False, "unknown"),
    ("none", Security.OPEN, "Open", "none", True, "open"),
    ("opn", Security.UNKNOWN, "Unknown", "opn", False, "unknown"),
    ("-", Security.UNKNOWN, "Unknown", "-", False, "unknown"),
    ("wep", Security.WEP, "WEP", "wep", False, "weak"),
    ("WPA2+WPS", Security.WPA2, "WPA2", "WPA2+WPS", False, "weak"),
    ("WPA-TKIP", Security.WPA, "WPA", "WPA-TKIP", False, "weak"),
    ("WPA2-PSK", Security.WPA2, "WPA2", "WPA2-PSK", False, "strong"),
    ("wpa2", Security.WPA2, "WPA2", "wpa2", False, "strong"),
    ("WPA3-SAE", Security.WPA3, "WPA3", "WPA3-SAE", False, "strong"),
    ("sae", Security.WPA3, "WPA3", "sae", False, "strong"),
    ("RSN", Security.WPA2, "WPA2", "RSN", False, "strong"),
    ("WPA2-Enterprise", Security.ENTERPRISE, "EAP", "WPA2-Enterprise", False, "strong"),
    ("   ", Security.UNKNOWN, "Unknown", "   ", False, "unknown"),
    ("???", Security.UNKNOWN, "Unknown", "???", False, "unknown"),
    ("[WPA2-PSK-CCMP][WPS]", Security.WPA2, "WPA2", "WPA2", False, "weak"),
    ("[WPA2-EAP]", Security.ENTERPRISE, "EAP", "WPA2", False, "strong"),
    (" ", Security.UNKNOWN, "Unknown", " ", False, "unknown"),
    ("OPN", Security.UNKNOWN, "Unknown", "OPN", False, "unknown"),
    ("ESS", Security.UNKNOWN, "Unknown", "ESS", False, "unknown"),
    ("WAPI_PSK", Security.WAPI, "WAPI", "WAPI_PSK", False, "unknown"),
    ("RSN-OWE", Security.WPA3, "OWE", "RSN-OWE", False, "strong"),
    ("EAP", Security.ENTERPRISE, "EAP", "EAP", False, "unknown"),
    ("garbage", Security.UNKNOWN, "Unknown", "garbage", False, "unknown"),
]


def assert_report_mode(text, mode):
    drive = report._Report()
    drive.add(Observation.from_json(sighting(auth=text)))
    assert drive.modes == {mode: 1}, text


@pytest.mark.parametrize("text, meaning, mode, summary, opened, grade", LABELS)
def test_label_readers(text, meaning, mode, summary, opened, grade):
    label = SecurityLabel.of(text)
    assert label.text == (text or "")
    assert label.means is parse_security(text) is meaning
    assert label.known is meaning.known
    assert label.is_protected is meaning.is_protected
    assert label.report_mode == mode
    assert label.summary_word == summary
    assert (label.is_open, label.grade) == (opened, grade)
    assert (wifi_analyzer.is_open(text), wifi_analyzer.security_grade(text)) == (opened, grade)
    assert_report_mode(label.text, mode)
    assert summary_csv._security(label.text) == summary


ESP = {
    -1: "[UNKNOWN]",
    0: "",
    1: "[WEP]",
    2: "[WPA-PSK-{cipher}]",
    3: "[WPA2-PSK-{cipher}]",
    4: "[WPA-PSK-{cipher}][WPA2-PSK-{cipher}]",
    5: "[WPA2-EAP-{cipher}]",
    6: "[RSN-SAE-{cipher}]",
    7: "[WPA2-PSK-{cipher}][RSN-SAE-{cipher}]",
    8: "[WAPI-PSK-{cipher}]",
    9: "[RSN-OWE-{cipher}]",
    10: "[WPA2-EAP-{cipher}]",
    11: "[RSN-SAE-{cipher}]",
    12: "[RSN-SAE-{cipher}]",
    13: "[RSN-DPP-{cipher}]",
    14: "[WPA2-EAP-{cipher}]",
    15: "[WPA2-EAP-{cipher}]",
    16: "[WPA-EAP-{cipher}]",
    17: "[UNKNOWN]",
    18: "[UNKNOWN]",
    19: "[UNKNOWN]",
}
CIPHERS = {0: "CCMP", 3: "TKIP", 4: "CCMP", 5: "CCMP+TKIP", 8: "GCMP", 9: "GCMP-256", 99: "CCMP"}


@pytest.mark.parametrize("auth, pairwise, wps", product(ESP, CIPHERS, (False, True)))
def test_esp_label(auth, pairwise, wps):
    seen = WifiSeen(1, 0, "", -60, 1, 2412, auth, pairwise, 4, 2 if wps else 0, "")
    expected = ESP[auth].format(cipher=CIPHERS[pairwise]) + ("[WPS][ESS]" if wps else "[ESS]")
    label = SecurityLabel.from_esp_auth(auth, pairwise, wps=wps)
    assert label.text == feed._auth(seen) == expected


SUITES = {
    ("RSN", (), "CCMP"): "[RSN-CCMP]",
    ("RSN", (), "TKIP"): "[RSN-TKIP]",
    ("RSN", (), ""): "[RSN]",
    ("RSN", ("PSK",), "CCMP"): "[WPA2-PSK-CCMP]",
    ("RSN", ("PSK",), "TKIP"): "[WPA2-PSK-TKIP]",
    ("RSN", ("PSK",), ""): "[WPA2-PSK]",
    ("RSN", ("EAP",), "CCMP"): "[WPA2-EAP-CCMP]",
    ("RSN", ("EAP",), "TKIP"): "[WPA2-EAP-TKIP]",
    ("RSN", ("EAP",), ""): "[WPA2-EAP]",
    ("RSN", ("SAE",), "CCMP"): "[RSN-SAE-CCMP]",
    ("RSN", ("SAE",), "TKIP"): "[RSN-SAE-TKIP]",
    ("RSN", ("SAE",), ""): "[RSN-SAE]",
    ("WPA", (), "CCMP"): "[WPA-CCMP]",
    ("WPA", (), "TKIP"): "[WPA-TKIP]",
    ("WPA", (), ""): "[WPA]",
    ("WPA", ("PSK",), "CCMP"): "[WPA-PSK-CCMP]",
    ("WPA", ("PSK",), "TKIP"): "[WPA-PSK-TKIP]",
    ("WPA", ("PSK",), ""): "[WPA-PSK]",
    ("WPA", ("EAP",), "CCMP"): "[WPA-EAP-CCMP]",
    ("WPA", ("EAP",), "TKIP"): "[WPA-EAP-TKIP]",
    ("WPA", ("EAP",), ""): "[WPA-EAP]",
    ("WPA", ("SAE",), "CCMP"): "[WPA-SAE-CCMP]",
    ("WPA", ("SAE",), "TKIP"): "[WPA-SAE-TKIP]",
    ("WPA", ("SAE",), ""): "[WPA-SAE]",
}
SUFFIXES = {
    (False, False): "[ESS]",
    (False, True): "[IBSS]",
    (True, False): "[WPS][ESS]",
    (True, True): "[WPS][IBSS]",
}


@pytest.mark.parametrize("privacy, wps, ibss", product((False, True), repeat=3))
def test_suite_labels(privacy, wps, ibss):
    for count in range(3):
        for suites in product(SUITES, repeat=count):
            tokens = dict.fromkeys(SUITES[suite] for suite in suites)
            prefix = "".join(tokens) if suites else ("[WEP]" if privacy else "")
            expected = prefix + SUFFIXES[wps, ibss]
            label = SecurityLabel.from_suites(suites, privacy=privacy, wps=wps, ibss=ibss)
            assert label.text == wifi_sweep._security(suites, privacy, wps, ibss) == expected, suites


@pytest.mark.parametrize("protocol, last", [("WPA", "[WPA-PSK-CCMP]"), ("RSN", "")])
def test_suite_limit_keeps_whole_tokens_and_suffix(protocol, last):
    suites = [
        ("RSN", ("PSK", "SAE", "EAP"), "GCMP-256"),
        ("WPA", ("PSK", "EAP"), "GCMP-256"),
        ("RSN", ("FT-PSK", "FT-SAE"), "GCMP-256"),
        (protocol, ("PSK",), "CCMP"),
    ]
    # The cap counts the 134 characters already written plus the next token before brackets.
    prefix = (
        "[WPA2-PSK-GCMP-256][RSN-SAE-GCMP-256][WPA2-EAP-GCMP-256]"
        "[WPA-PSK-GCMP-256][WPA-EAP-GCMP-256][RSN-FT-PSK-GCMP-256][RSN-FT-SAE-GCMP-256]"
    )
    assert SecurityLabel.from_suites(suites, wps=True).text == prefix + last + "[WPS][ESS]"


# A blank summary keeps the writer's exact text, including its cipher and suffix.
READERS = {
    -1: ("Unknown", "", "unknown"),
    0: ("Open", "", "open"),
    1: ("WEP", "WEP", "weak"),
    2: ("WPA", "WPA", "weak"),
    3: ("WPA2", "WPA2", "strong"),
    4: ("WPA2", "WPA2/WPA", "strong"),
    5: ("EAP", "WPA2", "strong"),
    6: ("WPA3", "", "strong"),
    7: ("WPA2/3", "WPA2", "strong"),
    8: ("WAPI", "", "unknown"),
    9: ("OWE", "", "strong"),
    10: ("EAP", "WPA2", "strong"),
    11: ("WPA3", "", "strong"),
    12: ("WPA3", "", "strong"),
    13: ("WPA3", "", "strong"),
    14: ("EAP", "WPA2", "strong"),
    15: ("EAP", "WPA2", "strong"),
    16: ("EAP", "WPA", "weak"),
    17: ("Unknown", "", "unknown"),
    18: ("Unknown", "", "unknown"),
    19: ("Unknown", "", "unknown"),
    "": ("Open", "", "open"),
    "WEP": ("WEP", "WEP", "weak"),
    "RSN": ("WPA2", "", "strong"),
    "RSN-EAP": ("EAP", "WPA2", "strong"),
    "RSN-PSK": ("WPA2", "WPA2", "strong"),
    "RSN-SAE": ("WPA3", "", "strong"),
    "WPA": ("WPA", "WPA", "weak"),
    "WPA-EAP": ("EAP", "WPA", "weak"),
    "WPA-PSK": ("WPA", "WPA", "weak"),
    "WPA-SAE": ("WPA3", "WPA", "strong"),
    "RSN RSN-EAP": ("EAP", "WPA2", "strong"),
    "RSN RSN-PSK": ("WPA2", "WPA2", "strong"),
    "RSN RSN-SAE": ("WPA3", "", "strong"),
    "RSN WPA": ("WPA2", "WPA", "strong"),
    "RSN WPA-EAP": ("EAP", "WPA", "strong"),
    "RSN WPA-PSK": ("WPA2", "WPA", "strong"),
    "RSN WPA-SAE": ("WPA3", "WPA", "strong"),
    "RSN-EAP RSN-PSK": ("EAP", "WPA2", "strong"),
    "RSN-EAP RSN-SAE": ("EAP", "WPA2", "strong"),
    "RSN-EAP WPA": ("EAP", "WPA2/WPA", "strong"),
    "RSN-EAP WPA-EAP": ("EAP", "WPA2/WPA", "strong"),
    "RSN-EAP WPA-PSK": ("EAP", "WPA2/WPA", "strong"),
    "RSN-EAP WPA-SAE": ("EAP", "WPA2/WPA", "strong"),
    "RSN-PSK RSN-SAE": ("WPA2/3", "WPA2", "strong"),
    "RSN-PSK WPA": ("WPA2", "WPA2/WPA", "strong"),
    "RSN-PSK WPA-EAP": ("EAP", "WPA2/WPA", "strong"),
    "RSN-PSK WPA-PSK": ("WPA2", "WPA2/WPA", "strong"),
    "RSN-PSK WPA-SAE": ("WPA2/3", "WPA2/WPA", "strong"),
    "RSN-SAE WPA": ("WPA3", "WPA", "strong"),
    "RSN-SAE WPA-EAP": ("EAP", "WPA", "strong"),
    "RSN-SAE WPA-PSK": ("WPA2/3", "WPA", "strong"),
    "RSN-SAE WPA-SAE": ("WPA3", "WPA", "strong"),
    "WPA WPA-EAP": ("EAP", "WPA", "weak"),
    "WPA WPA-PSK": ("WPA", "WPA", "weak"),
    "WPA WPA-SAE": ("WPA3", "WPA", "strong"),
    "WPA-EAP WPA-PSK": ("EAP", "WPA", "weak"),
    "WPA-EAP WPA-SAE": ("EAP", "WPA", "strong"),
    "WPA-PSK WPA-SAE": ("WPA2/3", "WPA", "strong"),
}


def test_readers_recognize_labels_from_both_writers():
    def check(text, key, wps):
        mode, summary, grade = READERS[key]
        opened = mode == "Open"
        if wps and mode not in ("Open", "Unknown"):
            grade = "weak"
        if not summary:
            summary = "OPEN" if text == "[ESS]" else text
        label = SecurityLabel.of(text)
        assert label.known == (mode != "Unknown"), text
        assert label.is_open is opened, text
        assert label.report_mode == mode, text
        assert label.summary_word == summary, text
        assert label.grade == grade, text
        assert_report_mode(text, mode)
        assert summary_csv._security(text) == summary, text
        assert wifi_analyzer.security_grade(text) == grade, text
        assert wifi_analyzer.is_open(text) is opened, text
        assert keep_label("WPA2", text) == (text if label.known else "WPA2")
        assert keep_label(text, "unknown") == (text if label.known else "unknown")

    for auth, pairwise, wps in product(ESP, CIPHERS, (False, True)):
        seen = WifiSeen(1, 0, "", -60, 1, 2412, auth, pairwise, 4, 2 if wps else 0, "")
        check(feed._auth(seen), auth, wps)
        check(SecurityLabel.from_esp_auth(auth, pairwise, wps=wps).text, auth, wps)

    for privacy, wps, ibss in product((False, True), repeat=3):
        for count in range(3):
            for suites in product(SUITES, repeat=count):
                text = wifi_sweep._security(suites, privacy, wps, ibss)
                names = {"-".join((protocol, *methods)) for protocol, methods, _ in suites}
                key = " ".join(sorted(names)) if names else ("WEP" if privacy else "")
                check(text, key, wps)


def test_label_rejects_inconsistent_fields():
    with pytest.raises(ValueError):
        SecurityLabel("WEP", Security.OPEN)
    with pytest.raises(TypeError):
        SecurityLabel(None, Security.UNKNOWN)


def test_newer_label_wins_unless_it_says_less():
    current = SecurityLabel.of("  wPa2 ")
    assert current.text == "  wPa2 "
    empty = SecurityLabel.of("")
    unknown = SecurityLabel.of("???")
    newer = SecurityLabel.of("[ESS]")
    assert current.after(empty) is current
    assert current.after(unknown) is current
    assert current.after(newer) is newer
    assert empty.after(unknown) is unknown
    assert unknown.after(empty) is unknown


def test_readers_leave_label_rules_to_security_label():
    src = Path(__file__).resolve().parents[1] / "src"
    drive = src / "core" / "drive"
    assert not [path for path in src.rglob("*.py") if b"_OPEN_TOKENS" in path.read_bytes()]
    assert b'"EAP" in' not in (drive / "report.py").read_bytes()
    assert b'f"[{mode}-"' not in (drive / "summary_csv.py").read_bytes()
