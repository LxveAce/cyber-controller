"""No line a board prints names it a Flipper.

A board prints names other people choose: a network, a phone's probe, a portal's field. Every
word the Flipper's parser used to look for can stand inside such a name, and a board named a
Flipper gets its DTR line held high, which on the usual reset circuit holds the boot pin low.
A Flipper is known only by its answer to the word identify sends it (tests/test_identify_flipper.py)
or by a person's mark, and a person's mark stays.
"""
from __future__ import annotations

import pytest

from src.core.handshake import detect_firmware, firmware_proof
from src.models.device import Device
from src.protocols.flipper import FlipperProtocol

WELCOME = "Welcome to Flipper Zero Command Line Interface!"

#: Lines a nearby network or phone can have written onto a board's console, and lines a Flipper's
#: own words are made of.
NAMED_LINES = [
    ">: x",
    " >: x",
    ">: ",
    "-61 Ch: 6 BSSID: 02:00:00:00:00:01 ESSID: >: x",
    "AP: >: x BSSID: 02:00:00:00:00:01 Ch: 6 RSSI: -61",
    "NFC:Type:x|UID:0",
    "NFC: Type: Mifare Classic 1K | UID: 04:AB:CD:EF",
    "RFID: Type: EM4100 | Data: 01 02 03 04 05",
    "SubGhz:",
    "SubGhz: Protocol: Princeton | Key: 0x001234 | Freq: 433.92MHz",
    "Power: Battery: 85% | Charging: No | Voltage: 4.1V",
    "Flipper Zero",
    "flipper zero",
    "Flipper Zero fw 1.0.0",
    WELCOME,
    "\x1b[1;37m" + WELCOME,
]


@pytest.mark.parametrize("line", NAMED_LINES)
def test_no_line_makes_a_board_a_flipper(line):
    assert FlipperProtocol().identify(line) is False


def test_ten_rows_of_networks_named_like_the_prompt_name_no_flipper():
    rows = [f"-{50 + n} Ch: {n} BSSID: 02:00:00:00:00:{n:02x} ESSID: >: x" for n in range(1, 11)]
    assert detect_firmware(rows) != "flipper"


def test_every_line_at_once_names_no_flipper():
    assert detect_firmware(NAMED_LINES) != "flipper"


@pytest.mark.parametrize("line", NAMED_LINES)
def test_a_board_not_known_is_given_no_firmware_by_a_flippers_words(line):
    assert firmware_proof([line] * 10, Device(port="COM7")) == ("", "")


def test_a_firmware_a_person_set_for_a_flipper_is_kept_whatever_the_board_prints():
    device = Device(port="COM7", firmware="flipper", firmware_forced=True)
    assert firmware_proof(["-61 Ch: 6 BSSID: 02:00:00:00:00:01 ESSID: >: x", "Marauder"],
                          device) == ("", "")
    assert device.firmware == "flipper" and device.firmware_forced is True
