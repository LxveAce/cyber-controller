"""A line is said to look like one of the Flipper parser's six tagged formats only when it has
all of that format's parts, and a line with half of one is a plain line.

Text another device chose can hold any piece of a format. What the parser says of a line is a
label for the person reading the terminal and for nothing else, so the label is held to the
whole format.
"""
from __future__ import annotations

import pytest

from src.protocols.flipper import FlipperProtocol

SUBGHZ = "SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234 | Freq: 433.92MHz"
NFC = "NFC: Type: Mifare Classic 1K | UID: 04:AB:CD:EF"
RFID = "RFID: Type: EM4100 | Data: 01 02 03 04 05"
IR = "IR: Protocol: NEC | Address: 0x04 | Command: 0x08"
BT = "BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55"
POWER = "Power: Battery: 85% | Charging: No | Voltage: 4.1V"
IN_ORDER = [("subghz", SUBGHZ), ("nfc", NFC), ("rfid", RFID), ("ir", IR), ("bt", BT),
            ("power", POWER)]

#: For each format, lines that have all of it but one part.
HALF = {
    "subghz": [
        "SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234",
        "SubGhz: Protocol: Princeton | Bit: 24 | Freq: 433.92MHz",
        "SubGhz: Princeton | Bit: 24 | Key: 0x001234 | Freq: 433.92MHz",
        "SubGhz: Protocol: | Bit: 24 | Key: 0x001234 | Freq: 433.92MHz",
        "Protocol: Princeton | Bit: 24 | Key: 0x001234 | Freq: 433.92MHz",
        "SubGhz: Protocol: Princeton Bit: 24 | Key: 0x001234 | Freq: 433.92MHz",
        "SubGhz: Protocol: Princeton | Bit: 24 | Key: | Freq: 433.92MHz",
        "SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234 Freq: 433.92MHz",
        "SubGhz: Protocol: Princeton | Bit: 24 | 0x001234 | Freq: 433.92MHz",
        "SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234 | 433.92MHz",
        "SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234 | Freq: MHz",
        "SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234 | Freq: 433.92",
    ],
    "nfc": [
        "NFC: Type: Mifare Classic 1K",
        "NFC: Type: Mifare Classic 1K | ATQA: 0004",
        "NFC: Mifare Classic 1K | UID: 04:AB:CD:EF",
        "Type: Mifare Classic 1K | UID: 04:AB:CD:EF",
        "NFC: Type: Mifare Classic 1K UID: 04:AB:CD:EF",
        "NFC: Type: Mifare Classic 1K | 04:AB:CD:EF",
        "NFC: Type: Mifare Classic 1K | UID:",
        "NFC: Type: Mifare Classic 1K | UID: zz",
        "NFC: Type:| UID: 04:AB:CD:EF",
        "NFC: Type: " + "a" * 65 + " | UID: 04:AB:CD:EF",
    ],
    "rfid": [
        "RFID: Type: EM4100",
        "RFID: EM4100 | Data: 01 02 03 04 05",
        "Type: EM4100 | Data: 01 02 03 04 05",
        "RFID: Type: | Data: 01 02 03 04 05",
        "RFID: Type: EM4100 Data: 01 02 03 04 05",
        "RFID: Type: EM4100 | 01 02 03 04 05",
        "RFID: Type: EM4100 | Data:",
    ],
    "ir": [
        "IR: Protocol: NEC | Address: 0x04",
        "IR: NEC | Address: 0x04 | Command: 0x08",
        "Protocol: NEC | Address: 0x04 | Command: 0x08",
        "IR: Protocol: | Address: 0x04 | Command: 0x08",
        "IR: Protocol: NEC Address: 0x04 | Command: 0x08",
        "IR: Protocol: NEC | 0x04 | Command: 0x08",
        "IR: Protocol: NEC | Address: | Command: 0x08",
        "IR: Protocol: NEC | Address: 0x04 Command: 0x08",
        "IR: Protocol: NEC | Address: 0x04 | 0x08",
        "IR: Protocol: NEC | Address: 0x04 | Command:",
    ],
    "bt": [
        "BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF",
        "BT: MyDevice | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55",
        "Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55",
        "BT: Name: MyDevice MAC: AA:BB:CC:DD:EE:FF | RSSI: -55",
        "BT: Name: MyDevice | AA:BB:CC:DD:EE:FF | RSSI: -55",
        "BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:F | RSSI: -55",
        "BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF0 | RSSI: -55",
        "BT: Name: MyDevice | MAC: ZZ:BB:CC:DD:EE:FF | RSSI: -55",
        "BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF RSSI: -55",
        "BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF | -55",
        "BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF | RSSI:",
        "BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF | RSSI: x",
        "BT: Name:| MAC: AA:BB:CC:DD:EE:FF | RSSI: -55",
        "BT: Name: " + "a" * 65 + " | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55",
    ],
    "power": [
        "Power: Battery: 85% | Charging: No",
        "Power: 85% | Charging: No | Voltage: 4.1V",
        "Battery: 85% | Charging: No | Voltage: 4.1V",
        "Power: Battery: 85 | Charging: No | Voltage: 4.1V",
        "Power: Battery: % | Charging: No | Voltage: 4.1V",
        "Power: Battery: 85% Charging: No | Voltage: 4.1V",
        "Power: Battery: 85% | No | Voltage: 4.1V",
        "Power: Battery: 85% | Charging: | Voltage: 4.1V",
        "Power: Battery: 85% | Charging: No Voltage: 4.1V",
        "Power: Battery: 85% | Charging: No | 4.1V",
        "Power: Battery: 85% | Charging: No | Voltage: V",
        "Power: Battery: 85% | Charging: No | Voltage: 4.1",
    ],
}
HALF_LINES = [line for lines in HALF.values() for line in lines]


@pytest.mark.parametrize("line", HALF_LINES)
def test_a_line_with_half_of_a_format_is_a_plain_line(line):
    event = FlipperProtocol().parse_line(line)

    assert event.event_type == "info"
    assert event.data == {"message": line}


@pytest.mark.parametrize("name, line", IN_ORDER)
def test_the_whole_of_each_format_is_named(name, line):
    assert FlipperProtocol().parse_line(line).data["looks_like"] == name


@pytest.mark.parametrize("line", [
    "BT: Name: " + "a" * 64 + " | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55",
    "BT: Name: a | MAC: AA:BB:CC:DD:EE:FF | RSSI: 0",
    "BT: Name: a | MAC: aa:bb:cc:dd:ee:ff | RSSI: -100",
])
def test_a_bluetooth_line_at_the_edge_of_its_format_is_named(line):
    assert FlipperProtocol().parse_line(line).data["looks_like"] == "bt"


def test_a_name_of_64_characters_is_the_longest_an_nfc_type_can_be():
    line = "NFC: Type: " + "a" * 64 + " | UID: 04"

    assert FlipperProtocol().parse_line(line).data["looks_like"] == "nfc"


def test_the_battery_tags_are_read_in_whatever_case_they_are_written():
    line = "POWER: BATTERY: 85% | CHARGING: NO | VOLTAGE: 4.1V"

    assert FlipperProtocol().parse_line(line).data["looks_like"] == "power"


@pytest.mark.parametrize("name, line", IN_ORDER)
def test_a_format_is_found_after_other_text_and_before_other_text(name, line):
    assert FlipperProtocol().parse_line("-61 " + line).data["looks_like"] == name
    assert FlipperProtocol().parse_line(line + " (x)").data["looks_like"] == name


@pytest.mark.parametrize("at", range(len(IN_ORDER)))
def test_a_line_that_holds_several_formats_is_named_by_the_first_in_the_order(at):
    line = " ".join(text for _name, text in IN_ORDER[at:])

    assert FlipperProtocol().parse_line(line).data["looks_like"] == IN_ORDER[at][0]
