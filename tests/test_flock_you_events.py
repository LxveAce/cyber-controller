"""Flock-You's upstream main.cpp emits JSON and a human-readable mirror. Only JSON
establishes a detection. Malformed input must never stop the parser.
"""
from __future__ import annotations

import json

import pytest

from src.core.target_ingest import TargetIngestor
from src.models.target import Target, TargetType
from src.protocols import (
    PROTOCOL_DISPLAY_NAMES,
    PROTOCOLS,
    get_protocol,
    get_protocol_module,
    list_protocols,
)
from src.protocols.base import ParsedEvent
from src.protocols.events import AlprSeen, LineKind, Mac, TextLine
from src.protocols.flock_you import FlockYouProtocol

# Real emit shapes (from upstream main.cpp emitDetectionJSON + dualPrintf DETECT lines).
JSON_LINE = (
    '{"event":"detection","detection_method":"wifi_wildcard_probe_ie_sig","protocol":"wifi_2_4ghz",'
    '"mac_address":"AA:BB:CC:11:22:33","oui":"AABBCC","device_name":"","rssi":-61,"channel":6,'
    '"frequency":2437,"ssid":"FlockCam"}'
)
HUMAN_SSID = '[flockyou] DETECT-SSID type=probe mac=AA:BB:CC:11:22:33 ssid="FlockCam" rssi=-55 ch=6 count=3'
HUMAN_OUI = "[flockyou] DETECT-OUI mac=DE:AD:BE:EF:00:11 oui=DEADBE rssi=-70 ch=1 addr=addr2 count=1"


@pytest.fixture
def proto() -> FlockYouProtocol:
    return FlockYouProtocol()


def test_registered_under_flock_you():
    assert "flock-you" in PROTOCOLS
    assert PROTOCOLS["flock-you"] is FlockYouProtocol
    assert "flock-you" in PROTOCOL_DISPLAY_NAMES


def test_get_protocol_resolves_both_spellings():
    # The profile binds protocol="flock_you"; get_protocol must normalise the underscore.
    assert isinstance(get_protocol("flock_you"), FlockYouProtocol)
    assert isinstance(get_protocol("flock-you"), FlockYouProtocol)


def test_passive_sensor_is_not_text_cli():
    # A passive sensor has no command channel. Classifying it as a CLI would send an unsolicited
    # probe.
    proto = FlockYouProtocol()
    assert proto.driver_type != "text-cli"
    assert proto.get_commands() == []


def test_profile_binds_the_parser():
    from pathlib import Path

    cfg = json.loads(
        (Path(__file__).resolve().parents[1] / "src/config/profiles/flock_you.json").read_text("utf-8")
    )
    assert cfg["protocol"] == "flock_you"
    assert isinstance(get_protocol(cfg["protocol"]), FlockYouProtocol)


def test_json_detection_parses_to_alpr_found(proto):
    ev = proto.parse_line(JSON_LINE)
    assert ev == AlprSeen(address=Mac("AA:BB:CC:11:22:33"), name="FlockCam",
                          rssi=-61, channel=6, oui="AABBCC",
                          method="wifi_wildcard_probe_ie_sig", frequency="2437")


def test_json_with_leading_whitespace(proto):
    ev = proto.parse_line("   " + JSON_LINE + "  ")
    assert isinstance(ev, AlprSeen) and ev.address == "AA:BB:CC:11:22:33"


def test_json_missing_optional_fields_degrades_not_raises(proto):
    ev = proto.parse_line('{"event":"detection","mac_address":"11:22:33:44:55:66"}')
    assert isinstance(ev, AlprSeen) and ev.address == "11:22:33:44:55:66"
    assert ev.rssi is ev.channel is None
    assert ev.frequency == ""


@pytest.mark.parametrize(("key", "field", "limit"), [
    ("ssid", "name", 64), ("device_name", "name", 64), ("detection_method", "method", 64),
    ("oui", "oui", 32), ("frequency", "frequency", 32),
])
def test_optional_text_is_kept_whole_or_unknown(proto, key, field, limit):
    row = {"mac_address": "11:22:33:44:55:66", key: "9" * limit}
    assert getattr(proto.parse_line(json.dumps(row)), field) == row[key]
    row[key] += "9"
    assert getattr(proto.parse_line(json.dumps(row)), field) == ""


@pytest.mark.parametrize(("field", "lo", "hi"), [("rssi", -128, 127), ("channel", 1, 999999999)])
def test_reading_limits(proto, field, lo, hi):
    def reading(value):
        line = json.dumps({"mac_address": "11:22:33:44:55:66", field: value})
        return getattr(proto.parse_line(line), field)

    assert reading(lo) == lo and reading(hi) == hi
    for invalid in (lo - 1, hi + 1, "inf", "NaN", "missing", True):
        assert reading(invalid) is None


def test_drifted_decimal_readings_keep_the_integer_part(proto):
    line = '{"mac_address":"11:22:33:44:55:66","rssi":"-61.9","channel":"6.1","frequency":2437.5}'
    event = proto.parse_line(line)
    assert (event.rssi, event.channel, event.frequency) == (-61, 6, "2437")


def test_human_ssid_line(proto):
    # Shown, not a detection: the human line prints a name raw, and its JSON line follows.
    ev = proto.parse_line(HUMAN_SSID)
    assert ev == TextLine(kind=LineKind.INFO, text=HUMAN_SSID.removeprefix("[flockyou] "))


def test_human_oui_line(proto):
    ev = proto.parse_line(HUMAN_OUI)
    assert ev == TextLine(kind=LineKind.INFO, text=HUMAN_OUI.removeprefix("[flockyou] "))


@pytest.mark.parametrize(
    "line",
    [
        "",
        "   ",
        "random serial noise not from flockyou",
        '{"event":"detection","mac_address":',  # truncated JSON
        "{not even json",
        "[flockyou]",  # bare tag
        '{"event":"other","foo":1}',  # JSON, but not a detection
    ],
)
def test_tolerant_never_raises(proto, line):
    proto.parse_line(line)


def test_status_line_is_info_not_target(proto):
    ev = proto.parse_line("[flockyou] booting, SPIFFS ready, hopping 11/6/1")
    assert isinstance(ev, TextLine) and ev.kind is LineKind.INFO
    assert "SPIFFS" in ev.text


def test_truncated_json_does_not_become_a_target(proto):
    ev = proto.parse_line('{"event":"detection","mac_address":')
    # Malformed JSON with no human/status shape -> noise, not a phantom ALPR target.
    assert ev is None


def test_non_detection_json_ignored(proto):
    assert proto.parse_line('{"event":"heartbeat","uptime":1234}') is None


def test_identify(proto):
    assert proto.identify(HUMAN_OUI) is True
    assert proto.identify(JSON_LINE) is True
    assert proto.identify("SSID: HomeWiFi | BSSID: ...") is False


def test_passive_no_commands(proto):
    assert proto.get_commands() == []
    assert proto.capabilities == frozenset({"wifi", "gps"})


def test_ingest_alpr_event_to_target():
    ev = ParsedEvent(
        event_type="alpr_found",
        data={"mac": "AA:BB:CC:11:22:33", "ssid": "FlockCam", "rssi": -61, "channel": 6,
              "oui": "AABBCC", "detection_method": "wifi_wildcard_probe_ie_sig", "frequency": 2437},
        raw=JSON_LINE,
    )
    t = TargetIngestor._event_to_target(ev, "COM7")
    assert t is not None
    assert t.target_type is TargetType.ALPR
    assert t.mac == "aa:bb:cc:11:22:33"
    assert t.ssid == "FlockCam"
    assert t.channel == 6
    assert t.device_source == "COM7"
    assert t.extra["oui"] == "AABBCC"
    assert t.extra["detection_method"] == "wifi_wildcard_probe_ie_sig"
    assert t.key == "alpr:aa:bb:cc:11:22:33"  # dedup key namespaced by type


def test_ingest_alpr_without_ssid_falls_back_to_method():
    ev = ParsedEvent(
        event_type="alpr_found",
        data={"mac": "DE:AD:BE:EF:00:11", "ssid": "", "detection_method": "wifi_oui_addr2"},
        raw="",
    )
    t = TargetIngestor._event_to_target(ev, "COM3")
    assert t is not None and t.ssid == "wifi_oui_addr2"


def test_ingest_alpr_empty_mac_dropped():
    ev = ParsedEvent(event_type="alpr_found", data={"mac": "", "ssid": "x"}, raw="")
    assert TargetIngestor._event_to_target(ev, "COM3") is None


def test_end_to_end_line_to_target():
    proto = FlockYouProtocol()
    ev = proto.parse_line(JSON_LINE)
    t = TargetIngestor._event_to_target(ev, "COM9")
    assert t is not None and t.target_type is TargetType.ALPR and t.mac == "aa:bb:cc:11:22:33"
    assert type(t.extra["frequency"]) is int and t.extra["frequency"] == 2437


def test_no_protocol_arms_alpr():
    """ALPR detections are for awareness only. No firmware may offer actions for them."""
    offenders = []
    for name in list_protocols():
        mod = get_protocol_module(name)
        actions = getattr(mod, "TARGET_ACTIONS", None) if mod else None
        if isinstance(actions, dict) and TargetType.ALPR in actions:
            offenders.append(name)
    assert not offenders, f"TargetType.ALPR must have no attack actions, but these declare them: {offenders}"


def test_human_oui_end_to_end():
    ev = FlockYouProtocol().parse_line(HUMAN_OUI)
    assert TargetIngestor._event_to_target(ev, "COM4") is None


def test_alpr_target_roundtrips_through_dict():
    t = Target(mac="AA:BB:CC:11:22:33", target_type=TargetType.ALPR, ssid="FlockCam",
               extra={"oui": "AABBCC"})
    back = Target.from_dict(t.to_dict())
    assert back.target_type is TargetType.ALPR and back.mac == t.mac and back.ssid == "FlockCam"


def test_nested_mac_address_is_dropped_not_phantom():
    """A drifted line with a typed/nested mac_address must not manufacture a garbage-MAC target."""
    ev = FlockYouProtocol().parse_line('{"event":"detection","mac_address":{"x":1},"rssi":-61}')
    t = TargetIngestor._event_to_target(ev, "COM4") if ev is not None else None
    assert t is None


def test_float_rssi_truncates_not_zeroed():
    ev = FlockYouProtocol().parse_line(
        '{"event":"detection","mac_address":"AA:BB:CC:11:22:33","rssi":-61.5,"channel":6}'
    )
    assert isinstance(ev, AlprSeen) and ev.rssi == -61  # truncated, not defaulted to 0
