"""For an LxveNode, the arm gate reads what prints from the air and the line that stops it in
the table of the firmware a person said the far board runs. A node with none chosen is read by
every table, as before."""
from __future__ import annotations

import pytest

from src.core import arm_gate
from src.models.device import Device
from tests.test_arm_gate_reads_the_tables import KEYBOARD, PORTAL, another_table  # noqa: F401


def relay(behind: str, *running: str, firmware: str = "lxvenode") -> Device:
    return Device(port="COM9", firmware=firmware, relayed_firmware=behind, connected=True,
                  arm_state="armed", arm_state_since=0.0, seen_running=running)


def test_a_relay_of_lxveos_is_told_lxveos_s_stop_line(another_table):  # noqa: F811
    node = relay("lxveos", PORTAL)
    entry = arm_gate.not_known(node)
    assert (entry["why"], entry["what"]) == ("not_taken", [PORTAL])
    for words in (entry["words"], arm_gate.view(node, 1.0)["words"]):
        assert "Type evilportal stop in its terminal" in words and "Type stop" not in words


def test_a_relay_of_lxveos_counts_only_what_lxveos_prints_from_the_air(another_table):  # noqa: F811
    node = relay("lxveos", KEYBOARD)
    assert arm_gate.not_known(node)["why"] == "relayed"
    assert "Type badble stop in its terminal" in arm_gate.view(node, 1.0)["words"]


def test_a_relay_of_another_firmware_is_read_in_that_firmware_s_table(another_table):  # noqa: F811
    entry = arm_gate.not_known(relay("zz-other", KEYBOARD))
    assert (entry["why"], entry["what"]) == ("not_taken", [KEYBOARD])
    assert "Type stop in its terminal" in entry["words"]


def test_a_relay_of_a_firmware_with_no_gate_seen_to_run_something_is_listed(another_table):  # noqa: F811
    node = Device(port="COM9", firmware="lxvenode", relayed_firmware="zz-other", connected=True,
                  seen_running=(KEYBOARD,))
    entry = arm_gate.not_known(node)
    assert (entry["why"], entry["what"]) == ("not_taken", [KEYBOARD])


@pytest.mark.parametrize(("behind", "firmware"), [("", "lxvenode"), ("lxveos", "marauder")])
def test_a_relay_with_no_firmware_chosen_and_a_board_that_is_no_relay_read_every_table(
        another_table, behind, firmware):  # noqa: F811
    entry = arm_gate.not_known(relay(behind, KEYBOARD, firmware=firmware))
    assert (entry["why"], entry["what"]) == ("not_taken", [KEYBOARD])
    assert "Type stop in its terminal" in entry["words"]
