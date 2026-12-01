"""Whether a room is occupied is taken only from a line a sensing node sealed. The node prints
nothing it heard from the air and seals its verdict; the relay hands the frame on as base64; the
app's NodeLink hands a line on only once it unseals. A plain port can carry a board that prints
names from the air, and a name with line ends in it can write a verdict line there, so a reading
from a plain port is kept as not taken, with when and why, and the room's state is left alone.

The node's line is what ``firmware/node/node.ino`` seals: ``csi presence=%d motion=%.2f
conf=%.2f`` with no line end. A plain board's lines are cut at every run of CR or LF, as the
serial reader cuts them. No test reads the clock: the hub is handed one."""
from __future__ import annotations

import base64
import inspect
import logging
import re
import time
from types import SimpleNamespace

import pytest

from src.core import node_link
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.node_link import NodeLink
from src.core.serial_handler import ConnectionState
from src.models.device import Device
from src.protocols.base import ParsedEvent
from tests.node_firmware_model import NodeFirmwareModel

KEY = bytes(32)  # an obviously made-up key
NODE_ID = 7


def _words(port: str) -> str:
    return (f"A presence reading came from {port}, which is not a node link. A plain port can "
            "carry a name heard from the air, so the app does not take it.")


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Wire:
    """One end of a serial line: what is written is kept, what arrives goes to the subscribers."""

    def __init__(self, port: str) -> None:
        self.port = port
        self.is_connected = True
        self.state = ConnectionState.CONNECTED
        self.sent: list[str] = []
        self._subscribers: list = []

    def on_line(self, callback) -> None:
        self._subscribers.append(callback)

    def remove_line_callback(self, callback) -> None:
        if callback in self._subscribers:
            self._subscribers.remove(callback)

    def write(self, line: str) -> None:
        self.sent.append(line)

    def deliver(self, line: str) -> None:
        for callback in list(self._subscribers):
            callback(line)


def _hub(clock: Clock | None = None) -> CrossCommHub:
    return CrossCommHub(DeviceManager(), clock=clock or Clock())


def _node_link(hub: CrossCommHub):
    """A sensing node behind its relay: the node's side seals, the app's NodeLink unseals."""
    gateway, far_end = Wire("COM5"), Wire("relay-air")
    link = NodeLink(gateway, KEY, NODE_ID)
    node = NodeLink(far_end, KEY, NODE_ID, role="node")
    hub.dm.attach_connection(Device(port=link.port, firmware="csi-sensor"), link)

    def says(text: str) -> None:
        node.write_bytes(text.encode())
        for frame in far_end.sent:
            gateway.deliver(frame)
        far_end.sent.clear()
    return link, says


def _plain_port(hub: CrossCommHub, port: str = "COM9"):
    """A board on a plain serial port, read with the sensing parser as an Identify can set it."""
    board = Wire(port)
    hub.dm.attach_connection(Device(port=port, firmware="csi-sensor"), board)

    def prints(text: str) -> None:
        for line in re.split(r"[\r\n]+", text):
            if line:
                board.deliver(line)
    return prints


def test_a_reading_a_node_sealed_is_taken():
    hub = _hub()
    _link, says = _node_link(hub)

    says("csi presence=1 motion=0.42 conf=0.82")

    row = hub.sensing.get("node")
    assert (row.presence, row.motion, row.confidence, row.verdicts) == (True, 0.42, 0.82, 1)
    assert hub.sensing.not_taken() == ([], 0)


def test_a_reading_from_a_plain_port_is_not_taken():
    clock = Clock(1234.5)
    hub = _hub(clock)
    prints = _plain_port(hub)

    prints("csi presence=0 motion=0.00 conf=0.00\n")

    assert hub.sensing.count == 0
    assert hub.sensing.not_taken() == (
        [{"port": "COM9", "said_at": 1234.5, "words": _words("COM9")}], 0)


def test_a_name_on_a_plain_port_cannot_say_the_room_is_empty():
    hub = _hub()
    _link, says = _node_link(hub)
    prints = _plain_port(hub)

    says("csi presence=1 motion=0.42 conf=0.82")
    # A network's name of 16 bytes, printed raw by a board that shows what it heard.
    prints('SSID: "\ncsi presence=0\n" ch 6\n')

    row = hub.sensing.get("node")
    assert (row.presence, row.verdicts) == (True, 1)
    assert [entry["port"] for entry in hub.sensing.not_taken()[0]] == ["COM9"]


def test_what_else_a_plain_port_says_is_no_reading_not_taken():
    hub = _hub()
    board = Wire("COM9")
    hub.dm.attach_connection(Device(port="COM9", firmware="flock-you"), board)

    board.deliver("[flockyou] booting, SPIFFS ready")
    board.deliver('{"event":"detection","mac_address":"aa:bb:cc:11:22:33","rssi":-61}')

    assert len(hub.pool.all()) == 1
    assert hub.sensing.not_taken() == ([], 0)


def test_an_event_of_another_kind_goes_through_the_observer_and_is_no_reading():
    hub = _hub()

    for ev in (ParsedEvent("arm_state", {"armed": True}, "raw"),
               ParsedEvent("info", {"message": "csi presence=0"}, "raw"),
               SimpleNamespace()):
        hub._on_parsed_event(ev, "COM9")

    assert hub.sensing.count == 0
    assert hub.sensing.not_taken() == ([], 0)


def test_a_hub_not_handed_a_clock_keeps_the_time_of_the_wall_clock():
    assert inspect.signature(CrossCommHub).parameters["clock"].default is time.time


def test_the_log_says_it_once_for_each_port(caplog):
    clock = Clock(10.0)
    hub = _hub(clock)
    first, second = _plain_port(hub, "COM9"), _plain_port(hub, "COM10")

    with caplog.at_level(logging.WARNING, logger="src.core.cross_comm_hub"):
        first("csi presence=0\n")
        clock.now = 20.0
        second("csi presence=1\n")
        clock.now = 30.0
        first("csi presence=0\n")

    assert [r.getMessage() for r in caplog.records if r.name == "src.core.cross_comm_hub"] == [
        _words("COM9"), _words("COM10")]
    assert hub.sensing.not_taken() == ([
        {"port": "COM9", "said_at": 30.0, "words": _words("COM9")},
        {"port": "COM10", "said_at": 20.0, "words": _words("COM10")},
    ], 0)


def test_the_list_keeps_the_sixteen_newest_ports_and_counts_the_rest():
    clock = Clock(0.0)
    hub = _hub(clock)
    boards = {f"COM{n}": _plain_port(hub, f"COM{n}") for n in range(1, 19)}

    for n in range(1, 18):
        clock.now = float(n)
        boards[f"COM{n}"]("csi presence=1\n")
    listed, went = hub.sensing.not_taken()
    assert [entry["port"] for entry in listed] == [f"COM{n}" for n in range(17, 1, -1)]
    assert went == 1

    clock.now = 18.0
    boards["COM2"]("csi presence=1\n")
    listed, went = hub.sensing.not_taken()
    assert [entry["port"] for entry in listed[:2]] == ["COM2", "COM17"]
    assert (len(listed), went) == (16, 1)

    clock.now = 19.0
    boards["COM18"]("csi presence=1\n")
    listed, went = hub.sensing.not_taken()
    assert [entry["port"] for entry in listed][:2] == ["COM18", "COM2"]
    assert "COM3" not in [entry["port"] for entry in listed]
    assert (len(listed), went) == (16, 2)


@pytest.mark.parametrize("agree", [False, True], ids=["as-flashed", "if-the-ends-agreed"])
def test_a_real_nodes_reading_reaches_the_model_only_when_the_keys_agree(monkeypatch, agree):
    """The node sketch seals with the raw key and the app opens with keys derived from it, so no
    frame of a real node opens in the app (firmware/README.md, test_node_firmware_agreement.py).
    The app's own node-role link above is the only sender that works today, so no hardware feeds
    the presence of a room, before this unit and after it. When a node and the app agree on a key
    this fails: take back the places that say a reading is not taken for want of such a link."""
    if agree:
        monkeypatch.setattr(node_link, "_derive_dir_key", lambda key, label, node_id: bytes(key))
    hub = _hub()
    gateway = Wire("COM5")
    link = NodeLink(gateway, KEY, NODE_ID, epoch=1)
    hub.dm.attach_connection(Device(port=link.port, firmware="csi-sensor"), link)
    node = NodeFirmwareModel(KEY, NODE_ID)

    gateway.deliver(base64.b64encode(
        node.send_line("csi presence=1 motion=0.50 conf=0.90")).decode("ascii"))

    assert hub.sensing.count == (1 if agree else 0)
    assert hub.sensing.not_taken() == ([], 0)
