"""Marauder can print scan rows during a help reply. A network name can supply a whole line when
the serial reader splits on CR or LF. Repeating the row can outnumber the board's own two
distinctive lines, so a majority alone proves nothing. The reply follows Marauder v1.20.0
(CommandLine.cpp:270,277-369 and WiFiScan.cpp:7582-7678). The board only echoes status.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core import serial_handler
from src.core.handshake import probe_device
from src.core.serial_handler import (
    ConnectionState,
    SerialConnection,
    WriteDisposition,
    WriteReceipt,
)
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols import driver_type_for, get_protocol
from tests.support.sim_marauder import HELP
from tests.test_bytes_are_heard import _Reads
from tests.test_identify_says_when_two_firmwares_answer import kept, two
from tests.test_lxveos_read_as_printed import _Devices, _Kept

PORT = "NO-SUCH-PORT-FOR-A-TEST"
HEAD = b"-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: "
TAIL = b" 31 04 \r\n"
HOME = HEAD + b"HomeNet" + TAIL
MIDDLE = len(HELP) // 2

#: What a name holds, the firmware that claims its row, and the firmware that claims it cut out
#: whole ("" for none).
CLAIMS = [
    ("[DIV]", "esp32-div", "esp32-div"),
    ("[IOT]", "halehound", "halehound"),
    ("nRF24", "bluejammer", "bluejammer"),
    ("[flockyou]", "flock-you", "flock-you"),
    ("drone:rssi:", "", "drone-mesh"),
    ("csi presence=1", "", "csi-sensor"),
    ("ToRadio", "meshtastic", "meshtastic"),
    ("AT+", "", "bw16"),
    ("ready", "", "esp_at"),
    ("LXNODE/1 link tier=lora", "", "lxvenode"),
    ("Marauder", "marauder", "marauder"),
    ("scanall", "marauder", "marauder"),
    ("LXVEOS/1 status tx=0", "", "lxveos"),
]
PLACES = ["first", "middle", "last", "in all three"]
#: The line ends the reader cuts a line at, on each side of a whole claim in a name.
ENDS = [b"\n", b"\r\n", b"\r"]
END_IDS = ["LF", "CRLF", "CR"]


def crlf(*lines: str) -> bytes:
    return b"".join(line.encode() + b"\r\n" for line in lines)


class _Board:
    """The board can print before the first write as well as in reply to each command."""

    def __init__(self, conn: SerialConnection, answers: dict[str, bytes]) -> None:
        self._conn, self._answers, self.written = conn, answers, []
        self._port = _Reads(conn, [])
        conn._serial = self._port

    def prints(self, data: bytes) -> None:
        self._port._reads.append(data)
        self._conn._stop_event.clear()
        self._conn._reader_loop()

    def write_receipt(self, command: str) -> WriteReceipt:
        self.written.append(command)
        self.prints(self._answers[command])
        size = len(command) + 1
        return WriteReceipt(WriteDisposition.HOST_WRITE_COMPLETE, size, size)


def identify(monkeypatch, help_answer: bytes, status_answer: bytes, *, device=None,
             before_each=b""):
    """Return the probe result, device and pool. The board prints before_each just before each
    write.
    """
    monkeypatch.setattr(serial_handler, "time", SimpleNamespace(monotonic=lambda: 100.0))
    device = device or Device(port=PORT)
    conn = SerialConnection(PORT)
    pool = _Kept()
    TargetIngestor(pool, _Kept(), _Devices(device)).reconcile(
        conn, get_protocol(device.firmware or "marauder"), is_current=lambda: True)
    board = _Board(conn, {"help": help_answer, "status": status_answer})
    conn.write_receipt = board.write_receipt
    conn._set_state(ConnectionState.CONNECTED)

    def admitted(put):
        if before_each:
            board.prints(before_each)
        return put()

    result = probe_device(conn, device, admitted=admitted, timeout=0, settle=0)
    assert board.written == ["help", "status"]
    return result, device, pool


def placed(name: bytes, place: str) -> "tuple[bytes, bytes, bytes]":
    row = HEAD + name + TAIL
    return tuple(row if place in (where, "in all three") else b""
                 for where in ("first", "middle", "last"))


def answer(name: bytes, place: str) -> "tuple[bytes, bytes]":
    """Marauder's answers to ``help`` and ``status`` with a row of *name* in *place*."""
    first, middle, last = placed(name, place)
    return (first + crlf("#help") + HOME + crlf(*HELP[:MIDDLE]) + middle + crlf(*HELP[MIDDLE:]),
            crlf("#status") + last)


def named_after(claimant: str) -> "tuple[str, str]":
    """Conflicting lines from two command interpreters leave a new board unidentified, regardless
    of their order.
    """
    if not claimant or claimant == "marauder":
        return "marauder", ""
    if driver_type_for(claimant) != "text-cli":
        return "marauder", "no-cli"
    return "", "two"


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("claim, in_row, whole", CLAIMS, ids=[c for c, _, _ in CLAIMS])
def test_a_name_in_its_row(monkeypatch, claim, in_row, whole, place):
    name = claim.encode()
    assert len(name) <= 32
    result, device, pool = identify(monkeypatch, *answer(name, place))
    firmware, not_sure = named_after(in_row)
    assert (result.firmware, result.not_sure) == (firmware, not_sure)
    assert (device.firmware, device.driver_type) == (firmware, "text-cli")
    assert len(pool) >= 1


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("end", ENDS, ids=END_IDS)
@pytest.mark.parametrize("claim, in_row, whole", CLAIMS, ids=[c for c, _, _ in CLAIMS])
def test_a_name_cut_out_whole_by_its_line_ends(monkeypatch, claim, in_row, whole, end, place):
    name = end + claim.encode() + end
    assert len(name) <= 32
    result, device, _ = identify(monkeypatch, *answer(name, place))
    assert claim in result.lines
    firmware, not_sure = named_after(whole)
    assert (result.firmware, result.identified, result.not_sure) == (
        firmware, bool(firmware), not_sure)
    assert (device.firmware, device.driver_type) == (firmware, "text-cli")
    if firmware:
        # The banner is the first line of the answer the named firmware claims.
        claimed = get_protocol(firmware).identify
        assert result.banner == next(ln.strip() for ln in result.lines if claimed(ln.strip()))
        assert result.banner in (claim, "scanall")
    else:
        assert (result.banner, device.fw_banner) == ("", "")
        assert "so the app took neither" in result.note


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("end", ENDS, ids=END_IDS)
@pytest.mark.parametrize("echo", ["#help", "#status"])
def test_an_echo_a_name_writes_whole_is_dropped_as_an_echo(monkeypatch, echo, end, place):
    result, device, _ = identify(monkeypatch, *answer(end + echo.encode() + end, place))
    assert (result.firmware, result.identified, result.not_sure, result.banner) == (
        "marauder", True, "", "scanall")
    assert device.firmware == "marauder"


def rows_only(name: bytes, place: str) -> "tuple[bytes, bytes]":
    """Only echoes and scan rows, with no distinctive reply from the board."""
    first, middle, last = placed(name, place)
    return first + crlf("#help") + HOME + middle + HOME, crlf("#status") + last


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("end", ENDS, ids=END_IDS)
@pytest.mark.parametrize("had", ["", "ghost-esp"])
def test_limit_a_whole_line_names_a_board_whose_answer_has_no_line_of_its_own(
        monkeypatch, had, end, place):
    # A name alone can still identify the board when no other line contradicts it.
    result, device, _ = identify(monkeypatch, *rows_only(end + b"AT+" + end, place),
                                 device=Device(port=PORT, firmware=had))
    assert (result.firmware, result.identified, result.not_sure) == ("bw16", True, "")
    assert device.firmware == "bw16"


def test_marauder_s_answer_after_a_line_just_before_help_still_names_it(monkeypatch):
    # The row printed just before status falls inside the answer, and is said.
    result, device, _ = identify(monkeypatch, *answer(b"HomeNet", "middle"),
                                 before_each=HEAD + b"[DIV]" + TAIL)
    assert (result.identified, result.firmware, result.not_sure) == (True, "marauder", "no-cli")
    assert device.firmware == "marauder"


def test_flock_you_s_own_line_does_not_give_its_network_name_to_marauder(monkeypatch):
    output = crlf(
        "[flockyou] scanning (ch=6 mode=wifi det=1)",
        '[flockyou] DETECT-SSID type=beacon mac=aa:bb:cc:11:22:33 '
        'ssid="flock scanall" rssi=-50 ch=6 count=1',
    )
    result, device, _ = identify(monkeypatch, output, b"")
    assert (result.firmware, result.not_sure, device.firmware) == (
        "flock-you", "", "flock-you")


def test_a_known_marauder_cannot_claim_scanall_inside_a_flock_you_line(monkeypatch):
    result, device, _ = identify(
        monkeypatch, crlf('[flockyou] ssid="flock scanall"'), b"",
        device=Device(port=PORT, firmware="marauder"),
    )
    assert (result.firmware, result.not_sure, device.firmware) == (
        "", "no-cli", "marauder")


def test_air_supplied_at_lines_name_no_firmware_on_a_first_sighting(monkeypatch):
    # Three whole lines of BW16's from a name outnumber Marauder's own two.
    result, device, _ = identify(monkeypatch, *answer(b"\nAT+\n", "in all three"))
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "two")
    assert device.firmware == ""
    assert result.note == two("BW16 (RTL8720DN)", "ESP32 Marauder")


# GhostESP v2.2.2 answers a bare `help` with its categories (cmd_help.c:893-927), a build with
# none of the optional parts.
GHOST_HELP = b"".join(line.encode() + b"\n" for line in (
    "", "Ghost ESP Command Categories:", "",
    *(f"  help {name:<10}- {what}" for name, what in (
        ("wifi", "Wi-Fi commands"), ("ble", "Bluetooth/BLE commands"),
        ("comm", "ESP32 communication commands"), ("sd", "SD card commands"),
        ("led", "LED/RGB commands"), ("gps", "GPS commands"),
        ("shell", "Headless shell commands"), ("wigle", "WiGLE commands"),
        ("misc", "Miscellaneous commands"), ("portal", "Evil Portal commands"),
        ("printer", "Printer commands"), ("cast", "YouTube cast commands"),
        ("capture", "Wi-Fi packet capture commands"), ("beacon", "Beacon spam commands"),
        ("attack", "Attack/flood commands"), ("all", "All commands"))),
    "", "Type 'help <category>' for details on that category.", ""))


def test_a_name_that_writes_marauder_while_ghostesp_answers_names_neither(monkeypatch):
    # GhostESP's own line and the name's tie. Marauder, first in the registry, is said first.
    result, device, _ = identify(monkeypatch, GHOST_HELP + HEAD + b"Marauder" + TAIL, b"")
    assert (result.firmware, result.not_sure, device.firmware) == ("", "two", "")
    assert result.note == two("ESP32 Marauder", "Ghost ESP")


def test_a_ghostesp_board_known_as_such_keeps_it_unproven(monkeypatch):
    # Its own line is there, and so is the name's: the answer proves neither.
    result, device, _ = identify(monkeypatch, GHOST_HELP + HEAD + b"Marauder" + TAIL, b"",
                                 device=Device(port=PORT, firmware="ghost-esp"))
    assert (result.firmware, result.not_sure, device.firmware) == ("", "two", "ghost-esp")
    assert result.note == kept("ESP32 Marauder", "Ghost ESP", "Ghost ESP")
    assert result.banner == ""


def test_a_board_known_as_marauder_keeps_it_whatever_a_name_writes(monkeypatch):
    # A line of a firmware with no command line is said, and Marauder is kept, proven. A line of
    # another firmware with a command line leaves Marauder kept and unproven.
    for claim, _, whole in CLAIMS:
        result, device, _ = identify(monkeypatch, *answer(b"\n" + claim.encode() + b"\n", "first"),
                                     device=Device(port=PORT, firmware="marauder"))
        firmware, said = "marauder", ""
        if whole and driver_type_for(whole) != "text-cli":
            said = "no-cli"
        elif whole not in ("", "marauder"):
            firmware, said = "", "two"
        assert (result.firmware, result.not_sure, device.firmware) == (firmware, said, "marauder")
        assert result.note.endswith(" The app kept ESP32 Marauder.") == (said == "no-cli")
        assert result.note.endswith(
            " and kept ESP32 Marauder. This answer does not prove it.") == (said == "two")
