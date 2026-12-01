"""What a person said runs behind an LxveNode stays with that board's record. When the node's
port goes away and the same board comes back, or another record of the same port is put over
its own, the choice is given back with it, as what the board ran and whether it ended armed
are. Another board on the port, or a board a person removed, gets none. A new start of the app
keeps nothing: the device's answer then shows an empty choice. Lines are LxveOS's as
lxveos_cli.c of 3b1c401 prints them (:1881)."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import arm_gate
from src.models.device import Device
from tests.test_relayed_firmware import ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

ARMED = "arm state: armed"
NOT_READ = ("COM9 is an LxveNode. The app does not know what the board behind it runs, so it "
            "cannot say whether that board is armed. Say what it runs.")


def board(serial="N1", firmware="lxvenode") -> Device:
    return Device(port="COM9", firmware=firmware, serial_number=serial, vid="303A", pid="1001")


@pytest.fixture
def chosen(ws):  # noqa: F811
    """COM9, an LxveNode whose far board a person said runs LxveOS, unplugged."""
    ws.connect(board())
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    ws.dm.remove_device("COM9", gone=True)
    return ws


def plug(ws, device: Device):  # noqa: F811
    """*device* found on COM9 again, and connected. Gives its stand-in connection."""
    ws.dm.add_device(device)
    return ws.dm.open_connection("COM9", owner="web")


def test_the_same_node_back_on_its_port_is_read_by_the_firmware_chosen_before(chosen):
    back = board()
    plug(chosen, back).emit(ARMED)
    assert (back.relayed_firmware, back.arm_state) == ("lxveos", "armed")


def test_the_same_node_back_before_it_is_identified_keeps_the_choice_for_then(chosen):
    back = board(firmware="")
    conn = plug(chosen, back)
    chosen.dm.set_firmware("COM9", "lxvenode")
    conn.emit(ARMED)
    assert (back.relayed_firmware, back.arm_state) == ("lxveos", "armed")


@pytest.mark.parametrize("serial", ["N2", ""])
def test_another_board_on_the_port_is_given_no_choice(chosen, serial):
    other = board(serial)
    plug(chosen, other).emit(ARMED)
    assert (other.relayed_firmware, other.arm_state) == ("", "")
    assert arm_gate.not_known(other)["words"] == NOT_READ


def test_a_record_put_over_the_node_s_own_keeps_the_choice(ws):  # noqa: F811
    ws.connect(board())
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    over = board()
    ws.dm.add_device(over)
    assert over.relayed_firmware == "lxveos"


def test_a_record_that_comes_with_a_choice_of_its_own_keeps_its_own(ws):  # noqa: F811
    ws.connect(board())
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    over = Device(port="COM9", firmware="lxvenode", relayed_firmware="marauder")
    ws.dm.add_device(over)
    assert over.relayed_firmware == "marauder"


def test_a_node_a_person_removed_takes_its_choice_with_it(ws):  # noqa: F811
    ws.connect(board())
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    ws.dm.remove_device("COM9")
    back = board()
    ws.dm.add_device(back)
    assert back.relayed_firmware == ""


def test_a_new_start_of_the_app_shows_no_choice(ws):  # noqa: F811
    ws.node()
    ws.start()
    listed = ws.client.get("/api/devices").get_json()
    devices = listed if isinstance(listed, list) else listed["devices"]
    assert [d["relayed_firmware"] for d in devices if d["port"] == "COM9"] == [""]
