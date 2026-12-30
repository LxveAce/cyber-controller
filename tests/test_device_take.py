"""A board's word on its gate and on its attacks, taken by a device from an old event."""
from __future__ import annotations

from src.models.device import Device
from src.protocols.lxveos import LxveOSProtocol


def test_a_line_that_brings_an_answer_key_of_its_own_answers_no_question():
    """A nearby device can print such a line through a network's name."""
    said = LxveOSProtocol().parse_line("LXVEOS/1 arm state=safe answer=1")
    assert (said.event_type, said.data["answer"]) == ("arm_state", "1")
    board = Device(port="COM9", arm_state="armed")

    assert board.apply_arm_state(said.data) is False
    assert (board.arm_state, board.not_taken, board.arm_said) == ("armed", "", 0)
