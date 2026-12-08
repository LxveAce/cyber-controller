"""When a board's answer has lines of two firmwares with a command line, Identify names neither
and says why.

A board that scans prints names other devices chose, and a name with a line end in it writes a
whole line of another firmware's. Counting lines cannot tell which of them is the board's own, so
a board not known yet is named nothing. STOP ALL then sends it nothing and says so at every skip.
The result names the two it saw: the one most lines name, then the one most of the rest name,
ties to the first in the registry. A firmware the board already had, whose own line is in the
answer, is kept as before and is not doubted.

Marauder's answer to ``help`` is the one of ``tests/support/sim_marauder.py`` (CommandLine.cpp
:263-369, v1.20.0), in which ``scanall`` and ``sniffpmkid`` are Marauder's own lines.
"""
from __future__ import annotations

import pytest

from src.models.device import Device
from tests.support.sim_marauder import HELP
from tests.test_identify_names_no_firmware_without_a_command_line import PORT, asked, row

#: A whole line of another firmware with a command line, as a name with line ends writes it,
#: the firmware and the name a person reads for it.
OTHERS = [
    ("AT+", "bw16", "BW16 (RTL8720DN)"),
    ("ready", "esp_at", "ESP-AT (Espressif)"),
    ("LXNODE/1 link tier=lora", "lxvenode", "lxvenode"),
    ("LXVEOS/1 status tx=0", "lxveos", "LxveOS"),
]
IDS = [firmware for _, firmware, _ in OTHERS]
MARAUDER = "ESP32 Marauder"


def two(first: str, second: str) -> str:
    """What a board not known yet is told when *first* and *second* both claim its lines."""
    return (f"{PORT} printed lines that name both {first} and {second}. A device nearby can send "
            "a name that looks like a firmware's own line, so the app took neither. STOP ALL "
            "sends this board nothing until it is named. Identify can name it when its answer "
            "names one firmware.")


@pytest.mark.parametrize("line, firmware, display", OTHERS, ids=IDS)
def test_another_firmware_s_line_in_marauder_s_answer_is_said(line, firmware, display):
    device = Device(port=PORT)
    result, _ = asked(device, line, *HELP)
    assert (result.identified, result.firmware, result.banner) == (False, "", "")
    assert (result.not_sure, result.note) == ("two", two(MARAUDER, display))
    assert (device.firmware, device.fw_banner) == ("", "")


@pytest.mark.parametrize("line, firmware, display", OTHERS, ids=IDS)
def test_lines_that_outnumber_the_board_s_own_name_neither_and_say_so(line, firmware, display):
    device = Device(port=PORT)
    result, _ = asked(device, "scanall", line, line)
    assert (result.identified, result.firmware, result.banner) == (False, "", "")
    assert (result.not_sure, result.note) == ("two", two(display, MARAUDER))
    assert device.firmware == ""


def test_a_tie_names_the_first_firmware_in_the_registry_first():
    result, _ = asked(Device(port=PORT), "ready", "scanall")
    assert (result.firmware, result.not_sure) == ("", "two")
    assert result.note == two(MARAUDER, "ESP-AT (Espressif)")


def test_the_other_firmware_named_is_the_one_of_most_lines():
    result, _ = asked(Device(port=PORT), "AT+", "ready", "ready", *HELP)
    assert (result.firmware, result.not_sure) == ("", "two")
    assert result.note == two(MARAUDER, "ESP-AT (Espressif)")


@pytest.mark.parametrize("line, firmware, display", OTHERS, ids=IDS)
def test_a_firmware_the_board_had_and_whose_line_is_there_is_kept_undoubted(
        line, firmware, display):
    device = Device(port=PORT, firmware="marauder")
    result, _ = asked(device, line, line, line, *HELP)
    assert (result.identified, result.firmware, result.banner) == (True, "marauder", "scanall")
    assert (result.not_sure, result.note) == ("", "")


def test_a_firmware_chosen_by_hand_is_kept_undoubted():
    device = Device(port=PORT, firmware="esp_at", firmware_forced=True)
    result, _ = asked(device, "ready", *HELP)
    assert (result.identified, result.firmware, result.not_sure) == (True, "esp_at", "")


def test_one_firmware_with_a_command_line_and_a_name_of_none_is_said():
    result, _ = asked(Device(port=PORT), row("[DIV]"), row("HomeNet"), *HELP)
    assert (result.firmware, result.not_sure) == ("marauder", "no-cli")
    assert result.note == (
        f"{PORT} printed a line that names ESP32-DIV, which has no command line. A device nearby "
        f"can send a name that looks like such a line. The app took {MARAUDER}.")


def test_two_firmwares_with_a_command_line_are_said_before_a_name_of_none():
    result, _ = asked(Device(port=PORT), row("[DIV]"), row("[DIV]"), row("[DIV]"), "ready",
                      "scanall", "ready")
    assert (result.firmware, result.not_sure) == ("", "two")
    assert result.note == two("ESP-AT (Espressif)", MARAUDER)
