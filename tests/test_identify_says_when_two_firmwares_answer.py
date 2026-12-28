"""A nearby name can supply a whole firmware line, so counting lines cannot settle conflicting CLI
replies. Counts and registry order only decide which names appear first in the report. A known
firmware stays unconfirmed. An unknown board stays unnamed and STOP ALL reports the skip. A
manual choice limits the probe to that firmware. The Marauder reply follows v1.20.0
(CommandLine.cpp:263-369).
"""
from __future__ import annotations

from contextlib import nullcontext

import pytest

from src.core import broadcast
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import Origin
from src.models.device import Device
from tests.support.sim_marauder import HELP
from tests.test_broadcast import _Bus
from tests.test_firmware_choice_stop_lock import LineBoard
from tests.test_identify_names_no_firmware_without_a_command_line import PORT, asked, row
from tests.test_target_action_run import Bench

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
            "a name that looks like a firmware's own line, so the app took neither. While the "
            "board has no name, a new press of STOP ALL sends it nothing. Identify can name it "
            "when its answer names one firmware.")


def kept(first: str, second: str, had: str) -> str:
    """What a board known to run *had* is told when *first* and *second* claim its lines."""
    return (f"{PORT} printed lines that name both {first} and {second}. A device nearby can send "
            f"a name that looks like a firmware's own line, so the app took neither and kept "
            f"{had}. This answer does not prove it.")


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


@pytest.mark.parametrize("held", [False, True], ids=["port free", "port held"])
@pytest.mark.parametrize("had", ["", "generic", "raw", "unknown"])
def test_a_board_told_that_a_press_sends_it_nothing_gets_nothing(monkeypatch, had, held):
    """These are the names under which a board is told so. Any other name is kept, and said."""
    result, _ = asked(Device(port=PORT, firmware=had), "ready", *HELP)
    assert result.note == two(MARAUDER, "ESP-AT (Espressif)")
    monkeypatch.setattr(broadcast, "WAIT_SECONDS", 0.0)
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, had, board=LineBoard(PORT), known=False)
    engine = BroadcastEngine(bench.dm, _Bus(), answer_seconds=0)
    with bench.dm.hold(PORT, bench.dm.bind(PORT)) if held else nullcontext():
        engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=Origin.PERSON)
        assert bench.dm.waiting_stop(PORT) is None
    assert board.wire == []


def test_a_tie_names_the_first_firmware_in_the_registry_first():
    result, _ = asked(Device(port=PORT), "ready", "scanall")
    assert (result.firmware, result.not_sure) == ("", "two")
    assert result.note == two(MARAUDER, "ESP-AT (Espressif)")


def test_the_other_firmware_named_is_the_one_of_most_lines():
    result, _ = asked(Device(port=PORT), "AT+", "ready", "ready", *HELP)
    assert (result.firmware, result.not_sure) == ("", "two")
    assert result.note == two(MARAUDER, "ESP-AT (Espressif)")


@pytest.mark.parametrize("line, firmware, display", OTHERS, ids=IDS)
def test_a_firmware_the_board_had_and_whose_line_is_there_is_kept_unproven(
        line, firmware, display):
    device = Device(port=PORT, firmware="marauder")
    result, _ = asked(device, line, line, line, *HELP)
    assert (result.identified, result.firmware, result.banner) == (False, "", "")
    assert (result.not_sure, result.note) == ("two", kept(display, MARAUDER, MARAUDER))
    assert device.firmware == "marauder"


def test_a_firmware_chosen_by_hand_stays_unproven_when_two_answer():
    device = Device(port=PORT, firmware="esp_at", firmware_forced=True)
    result, _ = asked(device, "ready", *HELP)
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "two")
    assert MARAUDER in result.note and "ESP-AT (Espressif)" in result.note
    assert "does not prove it" in result.note
    assert (device.firmware, device.firmware_forced) == ("esp_at", True)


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
