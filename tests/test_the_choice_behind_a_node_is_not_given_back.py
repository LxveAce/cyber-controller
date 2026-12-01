"""What a person said runs behind an LxveNode holds for the node's record while the record stays:
a connection closed and opened again keeps it. The app is never sure that a node back on its
port is the board it was, nor that the board behind it is the same: USB bridges of one model can
share a serial number, and the far board is reached by radio. A choice given back wrongly would
read a far line as safer than the worst reading of every catalog, so none is given back: not when
the port comes back, not to a record put over the node's own. The node is then read as one with
nothing named. A new start of the app keeps nothing either. Lines are LxveOS's as lxveos_cli.c of
3b1c401 prints them (:1881)."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import arm_gate, safety
from src.models.device import Device
from tests.test_relayed_firmware import ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.test_what_a_relay_s_far_board_raises import NOT_READ

ARMED = "arm state: armed"
# LxveOS's stop of its portal reads as safe there, and as lab-only by the worst reading.
STOP = "evilportal stop"


def board(serial="0001", firmware="lxvenode") -> Device:
    # A CP2102, the bridge of the Heltec LoRa V3 (src/core/device_detect.py).
    return Device(port="COM9", firmware=firmware, serial_number=serial, vid="10C4", pid="EA60")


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


def test_the_choice_stays_while_the_node_s_record_stays(ws):  # noqa: F811
    node = board()
    ws.connect(node)
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    ws.dm.close_connection("COM9")
    ws.dm.open_connection("COM9", owner="web").emit(ARMED)
    assert (node.relayed_firmware, node.arm_state) == ("lxveos", "armed")


@pytest.mark.parametrize("serial", ["0001", "N2", ""])
def test_a_node_back_on_its_port_is_given_no_choice_whatever_its_usb_identity(chosen, serial):
    back = board(serial)
    plug(chosen, back).emit(ARMED)
    assert (back.relayed_firmware, back.arm_state) == ("", "")
    assert arm_gate.not_known(back)["words"] == NOT_READ
    assert safety.command_danger(STOP, back.firmware, back.relays) == "lab-only"


def test_a_node_away_with_only_a_choice_is_not_kept(chosen):
    assert chosen.dm.list_gone() == []


def test_a_record_put_over_the_node_s_own_is_given_no_choice(ws):  # noqa: F811
    ws.connect(board())
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    over = board()
    ws.dm.add_device(over)
    assert over.relayed_firmware == ""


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
