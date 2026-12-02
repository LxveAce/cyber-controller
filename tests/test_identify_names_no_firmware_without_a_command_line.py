"""Identify takes no firmware that has no command line over one that has, from text.

Identify asks a board ``help``. A firmware with no command line (ESP32-DIV, HaleHound,
BlueJammer, Flock-You, the drone mesh, the CSI sensor, and Meshtastic by its text) cannot answer
it, and a board that scans prints names other devices chose, which can hold such a line. So
such lines outweigh no line of a firmware with a command line, and never rename a board known to
run one. When nothing with a command line is in play, a board not known yet is named by them as
before: it is how such a board gets its firmware at all. A Meshtastic node chosen by hand is
still proven by its framed answer.

Marauder's answer to ``help`` is the one of ``tests/support/sim_marauder.py`` (CommandLine.cpp
:263-369, v1.20.0): the echo, then the list, in which only ``scanall`` and ``sniffpmkid`` are
Marauder's own. A network's row is what WiFiScan.cpp:7582-7678 prints for an access point.
"""
from __future__ import annotations

import pytest

from src.core.broadcast import BroadcastVerb
from src.core.handshake import detect_firmware, firmware_proof, probe_commands_for, probe_device
from src.models.device import Device
from src.protocols import driver_type_for, get_protocol_module
from tests.support.sim_marauder import HELP
from tests.test_meshtastic_autodetect import _from_radio_my_info, _StreamConn

PORT = "NO-SUCH-PORT-FOR-A-TEST"
STREAM_BANNER = "meshtastic/firmware (StreamAPI)"


def row(name: str) -> str:
    """A network's row as the reader hands it over."""
    return f"-50 Ch: 6 aa:bb:cc:11:22:33 ESSID: {name} 31 04 "


#: A line a name can write that a firmware with no command line claims, the firmware, and the
#: name a person reads for it.
NAMED = [
    (row("[DIV]"), "esp32-div", "ESP32-DIV"),
    (row("[IOT]"), "halehound", "HaleHound"),
    (row("nRF24"), "bluejammer", "BlueJammer-V2 (lab-only)"),
    (row("[flockyou]"), "flock-you", "Flock-You (ALPR detector)"),
    ("drone:rssi:", "drone-mesh", "drone-mesh"),
    ("csi presence=1", "csi-sensor", "csi-sensor"),
    (row("ToRadio"), "meshtastic", "Meshtastic"),
]
IDS = [firmware for _, firmware, _ in NAMED]


class _Board:
    """A board that answers each line it is written with its own lines, at once."""

    def __init__(self, answers: dict[str, list[str]]) -> None:
        self.answers, self.written, self._cbs = answers, [], []
        self.raw = False

    def on_line(self, cb) -> None:
        self._cbs.append(cb)

    def remove_line_callback(self, cb) -> None:
        self._cbs.remove(cb)

    def write(self, command: str) -> None:
        self.written.append(command)
        for line in self.answers.get(command, []):
            for cb in list(self._cbs):
                cb(line)


def _run(put):
    return put()


def asked(device: Device, *help_answer: str):
    """*device* after it answered ``help`` with *help_answer* and ``status`` with its echo."""
    board = _Board({"help": ["#help", *help_answer], "status": ["#status"]})
    result = probe_device(board, device, admitted=_run, timeout=0, settle=0)
    return result, board


def as_before(firmware: str, line: str) -> "tuple[bool, str, str, str]":
    """Identified, the health and the banner a board named *firmware* by *line* gets, as before:
    a stream firmware gets its canonical banner and no command line."""
    if driver_type_for(firmware) == "stream":
        return True, firmware, "no-cli", STREAM_BANNER
    return True, firmware, "alive", line.strip()


@pytest.mark.parametrize("line, firmware, display", NAMED, ids=IDS)
def test_a_board_not_known_is_named_by_such_lines_when_nothing_else_answers(
        line, firmware, display):
    device = Device(port=PORT)
    result, board = asked(device, line, line, line)
    assert (result.identified, result.firmware, result.health, result.banner) == as_before(
        firmware, line)
    assert (result.not_sure, result.note) == ("", "")
    assert (device.firmware, device.fw_banner, device.driver_type) == (
        firmware, result.banner, driver_type_for(firmware))
    assert board.written == ["help", "status"] and board.raw is False


@pytest.mark.parametrize("line, firmware, display", NAMED, ids=IDS)
def test_the_board_s_own_line_names_it_whatever_such_lines_outnumber_it(line, firmware, display):
    device = Device(port=PORT)
    result, _ = asked(device, line, line, line, "scanall")
    assert (result.identified, result.firmware, result.banner) == (True, "marauder", "scanall")
    assert (result.not_sure, result.note) == ("no-cli", took(display, "ESP32 Marauder"))
    assert (device.firmware, device.fw_banner, device.driver_type) == (
        "marauder", "scanall", "text-cli")


@pytest.mark.parametrize("line, firmware, display", NAMED, ids=IDS)
def test_marauder_s_whole_answer_names_it_with_such_lines_in_it(line, firmware, display):
    device = Device(port=PORT)
    result, _ = asked(device, line, *HELP, line)
    assert (result.firmware, result.not_sure) == ("marauder", "no-cli")
    assert result.note == took(display, "ESP32 Marauder")


def such_a_line(display: str) -> str:
    return (f"{PORT} printed a line that names {display}, which has no command line. A device "
            "nearby can send a name that looks like such a line. ")


def kept(display: str, known: str) -> str:
    return such_a_line(display) + f"The app kept {known}."


def took(display: str, taken: str) -> str:
    return such_a_line(display) + f"The app took {taken}."


def test_the_words_name_the_firmware_of_most_lines_and_promise_no_hand():
    result, _ = asked(Device(port=PORT), row("ToRadio"), row("[DIV]"), row("[DIV]"), "AT+")
    assert (result.firmware, result.not_sure) == ("bw16", "no-cli")
    assert result.note == took("ESP32-DIV", "BW16 (RTL8720DN)")
    assert "by hand" not in result.note


@pytest.mark.parametrize("line, firmware, display", NAMED, ids=IDS)
def test_a_board_known_by_another_firmware_keeps_it(line, firmware, display):
    # The firmware it had is no proof either: the board said nothing Marauder says.
    device = Device(port=PORT, firmware="marauder")
    result, _ = asked(device, line, line)
    assert (result.identified, result.firmware, result.banner) == (False, "", "")
    assert (result.not_sure, result.note) == ("no-cli", kept(display, "ESP32 Marauder"))
    assert (device.firmware, device.driver_type, device.fw_banner) == ("marauder", "text-cli", "")


@pytest.mark.parametrize("line, firmware, display", NAMED, ids=IDS)
def test_a_board_known_by_another_firmware_whose_line_is_there_keeps_it_and_says_so(
        line, firmware, display):
    device = Device(port=PORT, firmware="marauder")
    result, _ = asked(device, line, line, line, "scanall")
    assert (result.identified, result.firmware, result.banner) == (True, "marauder", "scanall")
    assert (result.not_sure, result.note) == ("no-cli", kept(display, "ESP32 Marauder"))
    assert (device.firmware, device.driver_type) == ("marauder", "text-cli")


KNOWN = [("ghost-esp", "Ghost ESP"), ("bruce", "Bruce"), ("lxveos", "LxveOS"),
         ("bw16", "BW16 (RTL8720DN)"), ("esp_at", "ESP-AT (Espressif)"),
         ("lxvenode", "lxvenode"), ("flipper", "Flipper Zero")]


@pytest.mark.parametrize("known, shown", KNOWN, ids=[k for k, _ in KNOWN])
def test_no_board_known_to_run_a_firmware_with_a_command_line_is_renamed_by_such_lines(
        known, shown):
    device = Device(port=PORT, firmware=known)
    result, _ = asked(device, row("[DIV]"), row("[DIV]"), row("ToRadio"))
    assert (result.identified, result.firmware) == (False, "")
    assert (result.not_sure, result.note) == ("no-cli", kept("ESP32-DIV", shown))
    assert (device.firmware, device.driver_type) == (known, "text-cli")


def test_a_firmware_chosen_by_hand_is_kept_and_such_lines_are_said():
    device = Device(port=PORT, firmware="marauder", firmware_forced=True)
    result, _ = asked(device, row("ToRadio"), row("ToRadio"))
    assert (result.identified, result.not_sure) == (False, "no-cli")
    assert result.note == kept("Meshtastic", "ESP32 Marauder")
    assert (device.firmware, device.driver_type) == ("marauder", "text-cli")


def test_a_text_answer_naming_meshtastic_names_a_board_not_known_as_before():
    # Meshtastic's own banner (tests/test_meshtastic_autodetect.py).
    device = Device(port=PORT)
    result, board = asked(device, "Meshtastic v2.7.15", "S:B:43,2.7.15.567b8ea,heltec-v3,"
                          "meshtastic/firmware")
    assert (result.identified, result.firmware, result.health, result.banner) == (
        True, "meshtastic", "no-cli", STREAM_BANNER)
    assert (device.firmware, device.driver_type, device.health) == (
        "meshtastic", "stream", "no-cli")
    # What was written is counted: a result with nothing written proves nothing.
    assert board.written == ["help", "status"] and result.sent == 2


def test_a_text_answer_naming_meshtastic_leaves_a_board_known_as_marauder_a_text_board():
    device = Device(port=PORT, firmware="marauder")
    result, board = asked(device, "Meshtastic v2.7.15", "S:B:43,2.7.15.567b8ea,heltec-v3,"
                          "meshtastic/firmware")
    assert (result.identified, result.not_sure) == (False, "no-cli")
    assert result.note == kept("Meshtastic", "ESP32 Marauder")
    assert (device.firmware, device.driver_type, device.fw_banner) == ("marauder", "text-cli", "")
    assert board.raw is False


def test_a_meshtastic_node_chosen_by_hand_is_still_proven_by_its_framed_answer():
    device = Device(port=PORT, firmware="meshtastic", firmware_forced=True)
    result = probe_device(_StreamConn(reply_frame=_from_radio_my_info()), device, admitted=_run,
                          timeout=0.3)
    assert (result.identified, result.health, result.not_sure) == (True, "no-cli", "")


@pytest.mark.parametrize("line, firmware, display", NAMED, ids=IDS)
def test_the_count_takes_such_a_firmware_only_when_none_with_a_command_line_answers(
        line, firmware, display):
    assert detect_firmware([line] * 3) == firmware
    assert detect_firmware([line] * 3 + ["scanall"]) == "marauder"
    assert firmware_proof([line] * 3, Device(port=PORT)) == (firmware, line.strip())
    assert firmware_proof([line] * 3, Device(port=PORT, firmware="marauder")) == ("", "")


def test_a_firmware_tag_at_the_start_owns_the_whole_line():
    assert detect_firmware(["[DIV] scanall"]) == "esp32-div"
    assert detect_firmware(['[flockyou] ssid="flock scanall"']) == "flock-you"
    assert firmware_proof(
        ['[flockyou] ssid="flock scanall"'], Device(port=PORT, firmware="marauder")
    ) == ("", "")


def test_a_tie_between_such_firmwares_goes_to_the_first_as_before():
    # HaleHound comes before ESP32-DIV in the registry.
    assert firmware_proof([row("[DIV]"), row("[IOT]")], Device(port=PORT)) == (
        "halehound", row("[IOT]").strip())
    assert detect_firmware([row("[DIV]"), row("[DIV]"), row("[IOT]")]) == "esp32-div"


def test_a_board_known_by_a_firmware_with_no_command_line_gives_way_as_before():
    device = Device(port=PORT, firmware="esp32-div")
    assert firmware_proof([row("ToRadio")] * 2, device) == ("meshtastic", row("ToRadio").strip())
    assert firmware_proof([row("[DIV]"), row("ToRadio")] * 2, device) == (
        "esp32-div", row("[DIV]").strip())
    assert firmware_proof([row("ToRadio"), "scanall"], device) == ("marauder", "scanall")


def test_a_line_of_no_firmware_says_nothing():
    result, _ = asked(Device(port=PORT), row("HomeNet"), "unknown command")
    assert (result.identified, result.not_sure, result.note) == (False, "", "")


def test_a_board_whose_own_answer_no_firmware_claims_is_named_by_a_name_not_closed():
    # Not closed. A board seen the first time whose own answer no firmware claims, near a device
    # that sends a name holding [DIV], is named ESP32-DIV, as before. The app then writes it
    # nothing, and STOP ALL has nothing to send it. Only a way to choose the firmware by hand
    # in the workspace can undo it.
    device = Device(port=PORT)
    result, _ = asked(device, row("[DIV]"), "unknown command", "> ")
    assert (result.identified, result.firmware, result.not_sure) == (True, "esp32-div", "")
    assert (device.firmware, device.driver_type) == ("esp32-div", "controlmap")
    assert probe_commands_for(device) == []
    assert BroadcastVerb.STOP_ALL not in get_protocol_module("esp32-div").BROADCAST_CAPABILITIES
