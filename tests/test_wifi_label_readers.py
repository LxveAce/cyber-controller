import pytest

from src.core import wardrive
from src.core.cross_comm import TargetPool
from src.core.hostradio.wifi_sweep import _summary_auth
from src.core.wifi_analyzer import WifiAnalyzerModel
from src.models.target import Target, TargetType

ADDRESS = "02:00:00:00:00:ab"


@pytest.mark.parametrize("later", ["?", "Unknown", "[UNKNOWN][ESS]", "", "OPEN"])
def test_repeat_sightings_in_the_list(later):
    pool = TargetPool()
    first = Target(ADDRESS, TargetType.AP, encryption="wpa2", vendor="Example")
    pool.add(first)
    pool.add(Target(ADDRESS, TargetType.AP, encryption=later, vendor="Unknown"))
    assert pool.get(first.key).encryption == ("OPEN" if later == "OPEN" else "wpa2")
    assert pool.get(first.key).vendor == "Example"


@pytest.mark.parametrize("later", ["?", "Unknown", "[UNKNOWN][ESS]", "", "OPEN"])
def test_repeat_sightings_in_the_analyzer(later):
    model = WifiAnalyzerModel()
    model.observe("ap_found", {"bssid": ADDRESS, "auth": "wpa2"}, now=1)
    row = model.observe("ap_found", {"bssid": ADDRESS, "auth": later}, now=2)
    assert row.encryption == ("OPEN" if later == "OPEN" else "wpa2")


@pytest.mark.parametrize("text", [
    "", "WPS", "Authentication : WAPI-PSK", "Authentication : Future\nEncryption : None",
    "Encryption : None", "NOT OPEN", "OPENISH", "WPA20", "OVERPOWERED",
])
def test_unrecognized_summary_is_blank(text):
    assert _summary_auth(text) == ""


@pytest.mark.parametrize("text, expected", [
    ("OPEN", "[ESS]"), ("Authentication : Open\nEncryption : None", "[ESS]"),
    ("Authentication : Open\nEncryption : WEP", "[WEP][ESS]"),
    ("WPA2 WPA3", "[WPA2-PSK-CCMP][RSN-SAE-CCMP][ESS]"),
])
def test_known_summary(text, expected):
    assert _summary_auth(text) == expected


@pytest.mark.parametrize("line", [
    "-40 Ch: 1 02:00:00:aa:bb:0a ESSID: A 11 04",
    f"BSSID: {ADDRESS} | RSSI: -53 | ESSID: Home",
    f"BSSID: {ADDRESS} | Security: WPA2_PSK | ESSID: Lab",
    f"BSSID: {ADDRESS} | Security: Future | ESSID: Open",
    f"ESSID: OPEN | BSSID: {ADDRESS} | RSSI: -54",
    f"BSSID: {ADDRESS} | ESSID: OPEN | RSSI: -54",
    f"BSSID: {ADDRESS} | Security: Enhanced Open",
])
def test_missing_or_unrecognized_legacy_field_is_blank(line):
    assert wardrive.parse_marauder_ap(line).auth == ""


def test_explicit_open_in_a_legacy_field():
    assert wardrive.parse_marauder_ap(f"BSSID: {ADDRESS} | Security: Open").auth == "[ESS]"
