"""A chosen name cannot borrow proof from the earlier firmware."""
from __future__ import annotations

import pytest

from src.core.device_manager import NotIdentified, Origin, PortState
from tests.test_handshake import MARAUDER_HELP
from tests.test_target_action_run import Bench, Board

PORT = "TEST_PORT"


class LineBoard(Board):
    def set_dtr(self, value):
        self.dtr = value


def test_choice_drops_old_proof_until_its_own_identify_answers(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug(PORT, "marauder", board=LineBoard(PORT), known=True)
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED

    assert bench.dm.set_firmware(PORT, "marauder", forced=True, require_live=True)
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN
    with pytest.raises(NotIdentified):
        bench.dm.send_text(PORT, "scanap", origin=Origin.AUTOMATIC)
    assert board.wire == []

    def answer():
        board.on_write = None
        for line in MARAUDER_HELP:
            board.prints(line)

    board.on_write = answer
    result = bench.dm.identify(PORT, origin=Origin.PERSON, timeout=0, settle=0)

    assert result.identified and result.firmware == "marauder"
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED
    assert bench.dm.get_device(PORT).firmware_forced is True
