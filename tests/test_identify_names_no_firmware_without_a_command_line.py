"""Identify names no firmware that has no command line from text a board printed.

Identify asks a board ``help``. A firmware with no command line (ESP32-DIV, HaleHound,
BlueJammer, Flock-You, the drone mesh, the CSI sensor, and Meshtastic by its text) cannot answer
it, so a line that names one is no answer. A board that scans prints names other devices chose,
and a name can hold such a line. Such a line claims nothing and outweighs nothing. A Meshtastic
node chosen by hand is still proven by its framed answer.

Marauder's answer to ``help`` is the one of ``tests/support/sim_marauder.py`` (CommandLine.cpp
:263-369, v1.20.0): the echo, then the list, in which only ``scanall`` and ``sniffpmkid`` are
Marauder's own. A network's row is what WiFiScan.cpp:7582-7678 prints for an access point.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from src.core.handshake import detect_firmware, firmware_proof, probe_device
from src.models.device import Device
from src.protocols import PROTOCOLS, driver_type_for
from tests.support.sim_marauder import HELP
from tests.test_meshtastic_autodetect import _from_radio_my_info, _StreamConn

PORT = "NO-SUCH-PORT-FOR-A-TEST"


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


def no_command_line(display: str) -> str:
    return (f"{PORT} printed a line that names {display}, which has no command line. An answer "
            "to help proves nothing about it. Choose it by hand if that is what the board runs.")


@pytest.mark.parametrize("line, firmware, display", NAMED, ids=IDS)
def test_lines_of_a_firmware_with_no_command_line_prove_nothing(line, firmware, display):
    device = Device(port=PORT)
    result, board = asked(device, line, line, line)
    assert (result.identified, result.firmware, result.alive) == (False, "", True)
    assert (result.not_sure, result.note) == ("no-cli", no_command_line(display))
    assert (result.banner, result.health) == ("", "alive")
    assert (device.firmware, device.fw_banner, device.health) == ("", "", "alive")
    assert board.written == ["help", "status"] and board.raw is False


@pytest.mark.parametrize("line, firmware, display", NAMED, ids=IDS)
def test_the_board_s_own_line_names_it_whatever_such_lines_outnumber_it(line, firmware, display):
    device = Device(port=PORT)
    result, _ = asked(device, line, line, line, "scanall")
    assert (result.identified, result.firmware, result.banner) == (True, "marauder", "scanall")
    assert (result.not_sure, result.note) == ("", "")
    assert (device.firmware, device.fw_banner, device.driver_type) == (
        "marauder", "scanall", "text-cli")


@pytest.mark.parametrize("line, firmware, display", NAMED, ids=IDS)
def test_marauder_s_whole_answer_names_it_with_such_lines_in_it(line, firmware, display):
    device = Device(port=PORT)
    result, _ = asked(device, line, *HELP, line)
    assert (result.firmware, result.not_sure) == ("marauder", "")


@pytest.mark.parametrize("line, firmware, display", NAMED, ids=IDS)
def test_a_board_known_by_another_firmware_keeps_it(line, firmware, display):
    # The firmware it had is no proof either: the board said nothing Marauder says.
    device = Device(port=PORT, firmware="marauder")
    result, _ = asked(device, line, line)
    assert (result.identified, result.not_sure) == (False, "no-cli")
    assert (device.firmware, device.driver_type, device.fw_banner) == ("marauder", "text-cli", "")


def test_a_text_answer_naming_meshtastic_leaves_the_board_a_text_board():
    # Meshtastic's own banner (tests/test_meshtastic_autodetect.py). The board stays one the
    # app writes text to, and its connection is not turned to frames.
    device = Device(port=PORT)
    result, board = asked(device, "Meshtastic v2.7.15", "S:B:43,2.7.15.567b8ea,heltec-v3,"
                          "meshtastic/firmware")
    assert (result.identified, result.not_sure) == (False, "no-cli")
    assert result.note == no_command_line("Meshtastic")
    assert (device.firmware, device.driver_type, device.fw_banner) == ("", "text-cli", "")
    assert board.raw is False


def test_a_meshtastic_node_chosen_by_hand_is_still_proven_by_its_framed_answer():
    device = Device(port=PORT, firmware="meshtastic", firmware_forced=True)
    result = probe_device(_StreamConn(reply_frame=_from_radio_my_info()), device, admitted=_run,
                          timeout=0.3)
    assert (result.identified, result.health, result.not_sure) == (True, "no-cli", "")


@pytest.mark.parametrize("line, firmware, display", NAMED, ids=IDS)
def test_the_count_leaves_a_firmware_with_no_command_line_out(line, firmware, display):
    assert detect_firmware([line] * 3) is None
    assert detect_firmware([line] * 3 + ["scanall"]) == "marauder"
    assert firmware_proof([line] * 3, Device(port=PORT)) == ("", "")


def test_a_line_of_no_firmware_says_nothing():
    result, _ = asked(Device(port=PORT), row("HomeNet"), "unknown command")
    assert (result.identified, result.not_sure, result.note) == (False, "", "")


# ── every kept answer that named a firmware with a command line names it still ─────────────

def kept_texts():
    """Every list or tuple of strings written in the tests: the answers boards gave, and more."""
    for path in sorted(Path(__file__).parent.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, (ast.List, ast.Tuple)) and node.elts
                    and all(isinstance(e, ast.Constant) and isinstance(e.value, str)
                            for e in node.elts)):
                yield f"{path.name}:{node.lineno}", [e.value for e in node.elts]


def named_by_every_firmware(lines) -> str:
    """The firmware the count named when every firmware's lines counted: the most lines, ties
    to the first."""
    said = [ln.strip() for ln in lines if ln and ln.strip()]
    best, most = "", 0
    for name, cls in PROTOCOLS.items():
        proto = cls()
        claimed = 0
        for ln in said:
            try:
                claimed += bool(proto.identify(ln))
            except Exception:  # noqa: BLE001 -- the count skipped a line a parser choked on
                pass
        if claimed > most:
            best, most = name, claimed
    return best


def test_every_kept_text_that_named_a_firmware_with_a_command_line_names_it_still():
    held = 0
    for where, lines in kept_texts():
        before = named_by_every_firmware(lines)
        if before and driver_type_for(before) == "text-cli":
            held += 1
            assert firmware_proof(lines, Device(port=PORT))[0] == before, where
    assert held >= 200
