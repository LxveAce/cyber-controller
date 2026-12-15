"""A Quartermaster node and a Dragon Detector are known by their own lines, and what a node
hears reaches the Hunt tables."""
from __future__ import annotations

from functools import reduce
from operator import xor

import pytest

from src.core import device_detect, handshake, safety
from src.core.ble_fact_projection import project_addressed
from src.core.broadcast import BroadcastVerb, broadcast_capability
from src.core.qmnode import wire
from src.core.target_ingest import TargetIngestor
from src.models.target import TargetType
from src.protocols import (
    PROTOCOL_DISPLAY_NAMES,
    driver_type_for,
    get_protocol,
    holds_dtr_for,
    quartermaster_node,
)
from src.protocols.dragon_detector import DragonDetectorProtocol
from src.protocols.quartermaster_node import QuartermasterNodeProtocol


def marked(body: str) -> str:
    return f"@{body}*{reduce(xor, body.encode('ascii'), 0):02X}"


HELLO = marked("H,1,a1b2c3d4e5f6,1.3.0,0.2,8,0,c5-8mb,wifi24+wifi5+ble+espnow,US,4,idle")
NETWORK = marked("W,7,120,AA:BB:CC:DD:EE:FF,-61,6,2437,3,4,4,0002,436f66666565")
DEVICE = marked("B,8,40,11:22:33:44:55:66,1,-70,03,004c,54616721")
STATUS = marked("S,9,60000,12,950,31,18,0,4,151000,run")
RELAYED = marked("R,0a0b0c0d0e0f,@W,2,300,AA:BB:CC:DD:EE:01,-80,36,5180,6,4,4,0000,")
ALERT = "ALERT Flipper: Flipper Zero / -61 dBm / name"


def test_both_are_registered_without_a_public_name():
    assert isinstance(get_protocol("quartermaster-node"), QuartermasterNodeProtocol)
    assert isinstance(get_protocol("dragon-detector"), DragonDetectorProtocol)
    assert not {"quartermaster-node", "dragon-detector"} & set(PROTOCOL_DISPLAY_NAMES)
    assert driver_type_for("quartermaster-node") == "text-cli"
    assert holds_dtr_for("quartermaster-node") is False


def test_a_network_heard_becomes_a_hunt_row_and_keeps_its_record():
    event = get_protocol("quartermaster-node").parse_line(NETWORK)

    assert event.event_type == "ap_found"
    assert isinstance(event.data["qm"], wire.WifiSeen) and event.data["qm"].mhz == 2437
    assert event.data["frame"].seq == 7
    target = TargetIngestor._event_to_target(event, "COM7")
    assert (target.target_type, target.mac, target.ssid) == (
        TargetType.AP, "AA:BB:CC:DD:EE:FF", "Coffee")
    assert (target.rssi, target.channel, target.encryption) == (-61, 6, "WPA2_PSK")


def test_a_device_heard_becomes_a_hunt_row_the_journal_takes():
    event = get_protocol("quartermaster-node").parse_line(DEVICE)

    assert event.event_type == "ble_found"
    assert isinstance(event.data["qm"], wire.BleSeen)
    target = TargetIngestor._event_to_target(event, "COM7")
    assert (target.target_type, target.mac, target.ssid) == (
        TargetType.BLE, "11:22:33:44:55:66", "Tag!")
    fact = project_addressed(
        event.data, {"port": "COM7", "firmware": "quartermaster-node", "connection_id": "1"})
    assert fact is not None and fact["address_type"] == "random"


def test_a_sighting_a_hub_passed_on_keeps_whose_it_was():
    event = get_protocol("quartermaster-node").parse_line(RELAYED)

    assert event.event_type == "ap_found"
    assert event.data["qm"].origin == "0a0b0c0d0e0f"
    assert event.data["ssid"] == "" and event.data["encryption"] == "WPA3_PSK"


@pytest.mark.parametrize("line, kind", [(HELLO, wire.Hello), (STATUS, wire.Status)])
def test_every_other_record_is_handed_on_as_itself(line, kind):
    event = get_protocol("quartermaster-node").parse_line(line)

    assert event.event_type == "qm_record" and isinstance(event.data["qm"], kind)
    assert TargetIngestor._event_to_target(event, "COM7") is None


def test_a_marked_line_that_cannot_be_used_is_told_apart_from_noise():
    parser = get_protocol("quartermaster-node")
    damaged = parser.parse_line(NETWORK[:-2] + "00")

    assert damaged.event_type == "qm_damaged" and "qm" not in damaged.data
    assert damaged.data["frame"].sum_ok is False
    newer = parser.parse_line(HELLO.replace("@H,1,", "@H,2,"))
    assert newer.event_type == "qm_damaged"
    for noise in ("", "   ", "ESP-ROM:esp32c5-eco2-20250121", "rst:0x1 (POWERON)", marked("Z,1")):
        assert parser.parse_line(noise) is None


def test_only_a_whole_checksummed_line_names_the_node():
    parser = get_protocol("quartermaster-node")

    assert parser.identify(HELLO) and parser.identify(NETWORK)
    assert not parser.identify(HELLO[:-2] + "00") and not parser.identify("@H,1,")
    assert quartermaster_node.is_hello(HELLO) and not quartermaster_node.is_hello(NETWORK)
    assert handshake.detect_firmware([HELLO, STATUS]) == "quartermaster-node"
    assert device_detect.match_firmware("boot\n" + HELLO + "\n") == (
        "quartermaster-node", "1.3.0")


def test_the_commands_are_labelled_in_words_and_none_is_marked_dangerous():
    parser = get_protocol("quartermaster-node")
    by_name = {info.name: info for info in parser.get_commands()}

    assert {name for name, info in by_name.items() if info.category == "node"} == {
        "#HELLO", "#START", "#STOP", "#IDENT", "#LED", "#REBOOT", "#PLAN"}
    assert {name for name, info in by_name.items() if info.category == "hub"} == {
        "#HUB", "#PAIR", "#ADMIT", "#FORGET", "#UNPAIR", "#TO", "#AIR", "#USB"}
    assert "#BOOTLOADER" not in by_name
    for name, info in by_name.items():
        assert info.danger == "" and safety.classify(name, info) == safety.SAFE
        if info.category == "hub":
            assert "encrypted radio" in info.description
    assert "probe requests" in by_name["#PLAN"].description
    assert "<psk>" in by_name["#HUB"].args
    sent = quartermaster_node.command_line("HUB", "6", "00112233445566778899aabbccddeeff")
    assert parser.command_info(sent) == by_name["#HUB"]
    assert safety.command_danger(sent, "quartermaster-node") == safety.SAFE


def test_a_command_is_written_with_its_checksum_and_no_line_end():
    parser = get_protocol("quartermaster-node")

    assert quartermaster_node.command_line("#IDENT", "10") == "#IDENT,10*7F"
    assert parser.format_command("#IDENT", {"seconds": "10"}) == "#IDENT,10*7F"
    assert parser.format_command("#LED,none") == quartermaster_node.command_line("LED", "none")
    with pytest.raises(ValueError):
        quartermaster_node.command_line("IDENT", "1,2")


def test_stop_all_reaches_a_node_and_no_name_can_write_its_lines():
    module, row = broadcast_capability("quartermaster-node", BroadcastVerb.STOP_ALL)

    assert module is quartermaster_node and row == ((), "#STOP")
    assert QuartermasterNodeProtocol.HEARS.air_writes is False
    assert not QuartermasterNodeProtocol.HEARS.from_air


def test_a_detector_s_lines_are_its_own_and_nothing_of_them_is_read_yet():
    detector = get_protocol("dragon-detector")

    assert detector.protocol_name == "dragon-detector"
    assert detector.identify(ALERT) and detector.identify("BADGE_INFO 2.4.1")
    assert not detector.identify("ALERT") and not detector.identify("an ALERT Flipper: x")
    assert detector.parse_line(ALERT) is None and detector.get_commands() == []
    assert handshake._own_line(ALERT) == "dragon-detector"
    assert handshake._claims([ALERT]) == {"dragon-detector": 1}
    assert device_detect.match_firmware("BADGE_INFO 2.4.1\n" + ALERT) == (
        "dragon-detector", "2.4.1")
