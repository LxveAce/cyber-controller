from __future__ import annotations

import io

from src.core.device_manager import DeviceManager
from src.core.wardrive_multi import MultiWardriveController
from src.models.device import Device
from tests.ports import identified
from tests.test_ctrl_c_press import real_connection


def test_the_end_of_a_wardrive_writes_nothing_to_a_flipper_and_raises_nothing():
    conn = real_connection("COM4")
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.attach_connection(Device(port="COM4", firmware="flipper"), conn, owner="devices")
    identified(dm, "COM4")
    run = MultiWardriveController(dm, io.StringIO())
    run.add_board("COM4", firmware="flipper")
    run.start()
    assert run.errors == []
    conn._serial.written.clear()

    run.stop()

    # A line of presses is no line: the serial layer refuses it before it writes a byte.
    assert conn._serial.written == []
    assert conn.is_connected
