"""A newline in a network name can forge a second firmware's help line. Ambiguous replies
leave new boards unknown, with no automatic sends and an explicit STOP ALL omission. Keep
prior identifications unproven and preserve manual choices. Marauder output follows
sim_marauder.py and upstream CommandLine.cpp v1.20.0.
"""
from __future__ import annotations

import pytest

from src.models.device import Device
from tests.test_identify_a_name_through_the_reader import PLACES, PORT, answer, identify

MARAUDER = "ESP32 Marauder"
BW16 = "BW16 (RTL8720DN)"


def kept(first: str, second: str, had: str) -> str:
    """What a board known to run *had* is told when *first* and *second* claim its lines."""
    return (f"{PORT} printed lines that name both {first} and {second}. A device nearby can send "
            f"a name that looks like a firmware's own line, so the app took neither and kept "
            f"{had}. This answer does not prove it.")


@pytest.mark.parametrize("place", PLACES)
def test_a_board_known_as_ghostesp_keeps_it_unproven(monkeypatch, place):
    result, device, _ = identify(monkeypatch, *answer(b"\nAT+\n", place),
                                 device=Device(port=PORT, firmware="ghost-esp"))
    first, second = (BW16, MARAUDER) if place == "in all three" else (MARAUDER, BW16)
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "two")
    assert result.note == kept(first, second, "Ghost ESP")
    assert (device.firmware, device.fw_banner) == ("ghost-esp", "")


def test_a_firmware_chosen_by_hand_gets_its_own_note_and_not_the_two(monkeypatch):
    device = Device(port=PORT, firmware="bruce", firmware_forced=True)
    result, device, _ = identify(monkeypatch, *answer(b"\nAT+\n", "middle"), device=device)
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "")
    assert result.note == (
        f"The answer named {MARAUDER}, but you chose Bruce. Your choice is unverified and "
        "remains in use. A name the board prints from the air could have supplied that answer.")
    assert (device.firmware, device.firmware_forced) == ("bruce", True)
