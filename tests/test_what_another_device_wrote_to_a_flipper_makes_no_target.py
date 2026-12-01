"""A Flipper's command line prints no tagged one-line format, so a line that has one is another
device's text and makes no target.

No kept release of the firmware prints `SubGhz: Protocol: ... | Key: ...`, `NFC: Type: ... |
UID: ...`, `RFID: ...`, `IR: ...`, `BT: ...` or `Power: Battery: ...`. What a Flipper does print
from the air is a Sub-GHz chat: it prints what it receives as it is, after `"\\r"` and eighty
blanks and `"\\r "` (applications/main/subghz/subghz_cli.c, subghz_chat, RX data). So a message
another device sends makes a line the app reads from the start, and a message that is one of
those formats used to make a target.
"""
from __future__ import annotations

import pytest

from src.core.cross_comm import EventBus, TargetPool
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.models.target import TargetType
from src.protocols.base import ParsedEvent
from src.protocols.flipper import TARGET_ACTIONS, FlipperProtocol

#: One line of each format the parser reads, with the name it is given.
FORMATS = {
    "a Sub-GHz signal": (
        "subghz", "SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234 | Freq: 433.92MHz"),
    "a Sub-GHz signal with its strength": (
        "subghz",
        "SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234 | Freq: 433.92 MHz | RSSI: -40.5"),
    "an NFC tag": ("nfc", "NFC:Type:x|UID:0"),
    "an NFC tag with its answer": (
        "nfc", "NFC: Type: Mifare Classic 1K | UID: 04:AB:CD:EF | ATQA: 0004 | SAK: 08"),
    "an RFID tag": ("rfid", "RFID: Type: EM4100 | Data: 01 02 03 04 05"),
    "an infrared signal": ("ir", "IR: Protocol: NEC | Address: 0x04 | Command: 0x08"),
    "a Bluetooth device": ("bt", "BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55"),
    "a battery": ("power", "Power: Battery: 85% | Charging: No | Voltage: 4.1V"),
}

WELCOME = "Welcome to Flipper Zero Command Line Interface!"


def printed_in_a_chat(message: str) -> bytes:
    """What a Flipper in a Sub-GHz chat prints when the message *message* arrives."""
    return b"\r" + b" " * 80 + b"\r " + message.encode() + b"\n"


class OneReadAtATime:
    """A port that gives its reads one at a time, then stops the reader."""

    is_open = True

    def __init__(self, conn: SerialConnection, data: bytes) -> None:
        self._conn = conn
        self._reads = [data[at:at + 64] for at in range(0, len(data), 64)]

    @property
    def in_waiting(self) -> int:
        return len(self._reads[0]) if self._reads else 0

    def read(self, _size: int) -> bytes:
        if self._reads:
            return self._reads.pop(0)
        self._conn._stop_event.set()
        return b""


def targets_made_of(data: bytes) -> list:
    """The targets the app makes of *data*, read as a Flipper's board prints it."""
    pool = TargetPool(EventBus())
    conn = SerialConnection("COM7", line_ending="\r")
    TargetIngestor(pool).attach(conn, FlipperProtocol())
    conn._serial = OneReadAtATime(conn, data)
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()
    return pool.all()


@pytest.mark.parametrize("name", FORMATS)
def test_a_line_of_a_format_no_flipper_prints_is_info_and_names_the_format(name):
    looks_like, line = FORMATS[name]

    event = FlipperProtocol().parse_line(line)

    assert event == ParsedEvent(event_type="info", raw=line,
                                data={"message": line, "looks_like": looks_like})


@pytest.mark.parametrize("name", FORMATS)
def test_the_line_a_chat_prints_of_it_is_info_too(name):
    looks_like, line = FORMATS[name]

    event = FlipperProtocol().parse_line(" " + line)

    assert event.event_type == "info" and event.data["looks_like"] == looks_like
    assert event.data["message"] == line


@pytest.mark.parametrize("name", FORMATS)
def test_a_chat_message_of_each_format_makes_no_target(name):
    _, line = FORMATS[name]
    assert targets_made_of(printed_in_a_chat(line)) == []


@pytest.mark.parametrize("name", FORMATS)
def test_a_message_between_two_lines_of_the_flipper_makes_no_target(name):
    _, line = FORMATS[name]
    data = (b"\r\n" + WELCOME.encode() + b"\r\n" + b">: " + printed_in_a_chat(line)
            + b">: " + printed_in_a_chat("hello") + b"\r\n>: ")
    assert targets_made_of(data) == []


@pytest.mark.parametrize("name", FORMATS)
def test_a_message_first_or_last_of_what_the_flipper_prints_makes_no_target(name):
    _, line = FORMATS[name]
    chat = printed_in_a_chat(line)
    assert targets_made_of(chat + b"\r\n" + WELCOME.encode() + b"\r\n") == []
    assert targets_made_of(b"\r\n" + WELCOME.encode() + b"\r\n" + chat) == []


def test_every_format_in_one_chat_makes_no_target():
    data = b"".join(printed_in_a_chat(line) for _, line in FORMATS.values())
    assert targets_made_of(data) == []


@pytest.mark.parametrize("line", [WELCOME, ">:", "Packets received 3", "Exit chat", "hello"])
def test_a_line_of_the_flippers_own_is_info_with_no_format(line):
    event = FlipperProtocol().parse_line(line)

    assert event == ParsedEvent(event_type="info", data={"message": line}, raw=line)


def test_a_blank_line_is_no_event():
    assert FlipperProtocol().parse_line(" " * 80) is None


def test_no_command_and_no_target_action_goes():
    names = {command.name.split(" <")[0] for command in FlipperProtocol().get_commands()}

    assert len(FlipperProtocol().get_commands()) == 24
    assert {"subghz tx", "subghz tx_from_file", "subghz rx", "subghz decode_raw", "rfid read",
            "rfid emulate", "rfid write", "rfid raw_emulate", "ir rx", "ir tx", "nfc"} <= names
    assert {target_type: [action.name for action in actions]
            for target_type, actions in TARGET_ACTIONS.items()} == {
        TargetType.SUBGHZ: ["SubGHz Test Signal"], TargetType.RFID: ["RFID Emulate"]}
