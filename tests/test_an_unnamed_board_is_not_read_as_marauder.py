"""A board whose firmware nobody named has no parser: what it prints stays raw lines, so a line
shaped like a Marauder access point row makes no target until the firmware is known."""
from __future__ import annotations

from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.models.device import Device
from tests.test_target_action_run import Board

AP_ROW = "AP: HomeNet BSSID: AA:BB:CC:DD:EE:01 Ch: 6 RSSI: -42"


def _hub_with(firmware: str) -> tuple[CrossCommHub, Board]:
    hub = CrossCommHub(DeviceManager(identify_on_connect=lambda: False))
    board = Board("COM5")
    board.is_connected = True
    hub.dm.attach_connection(Device(port="COM5", firmware=firmware), board)
    return hub, board


def test_an_unnamed_board_printing_an_access_point_row_makes_no_target():
    hub, board = _hub_with("")

    board.prints(AP_ROW)

    assert hub.pool.all() == []


def test_the_same_row_makes_a_target_once_the_board_is_named_marauder():
    hub, board = _hub_with("")
    hub.dm.set_firmware("COM5", "marauder", forced=True)

    board.prints(AP_ROW)

    assert [target.ssid for target in hub.pool.all()] == ["HomeNet"]
