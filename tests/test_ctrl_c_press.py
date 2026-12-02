"""Ctrl+C pressed on a board: the byte 0x03, written alone, admitted as a line is.

Every text path refuses a byte below 0x20, because it could carry a command of its own into a
board. A press is the one exception, made in one place. The port here is a real
``SerialConnection`` whose pyserial port is a stand-in, so what the serial layer hands to the
port is seen byte for byte and no port is opened.
"""
from __future__ import annotations

import logging

import pytest

from src.core.device_manager import (
    CTRL_C,
    DeviceManager,
    NotIdentified,
    PortGated,
    SendRefused,
    presses_in,
)
from src.core.drivers import driver_for
from src.core.serial_handler import ConnectionState, SerialConnection
from src.models.device import Device
from tests import test_node_link as node_link
from tests import test_serial_writer_inventory as inventory
from tests.ports import AUTOMATIC, PERSON, identified
from tests.support.sim_gate import PROMPT
from tests.test_target_action_run import Bench, Board


class Port:
    """Stands in for ``serial.Serial``: keeps each write it is handed as one item."""

    def __init__(self) -> None:
        self.is_open = True
        self.written: list[bytes] = []

    def write(self, payload: bytes) -> int:
        self.written.append(payload)
        return len(payload)

    def flush(self) -> None:
        pass


def real_connection(port: str = "COM-TEST") -> SerialConnection:
    """A connected ``SerialConnection`` on a stand-in port. Nothing is opened."""
    conn = SerialConnection(port)
    conn._serial = Port()
    conn._state = ConnectionState.CONNECTED
    return conn


def managed(conn, firmware: str = "flipper", *, known: bool = True) -> DeviceManager:
    """A device manager with *conn* as the live connection of a board running *firmware*,
    identified unless *known* is false."""
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.attach_connection(Device(port=conn.port, firmware=firmware), conn)
    if known:
        identified(dm, conn.port)
    return dm


# -- one name for the key ----------------------------------------------------------------------

def test_the_key_is_the_one_byte_0x03():
    assert CTRL_C == "\x03"


@pytest.mark.parametrize("line, presses", [
    (CTRL_C, 1), (CTRL_C * 3, 3), (CTRL_C * 4, 4), ("", 0), ("stopscan", 0),
    (CTRL_C + "stopscan", 0), ("stopscan" + CTRL_C, 0), (CTRL_C + "\r", 0), (" " + CTRL_C, 0),
    (CTRL_C + "\x04", 0)])
def test_a_line_made_only_of_the_key_is_that_many_presses(line, presses):
    assert presses_in(line) == presses


@pytest.mark.parametrize("line", [CTRL_C, CTRL_C * 3, f"subghz rx{CTRL_C}"],
                         ids=["one press", "three presses", "after a command"])
def test_every_text_path_still_refuses_the_key_and_writes_nothing(line):
    conn = real_connection()
    dm = managed(conn)

    with pytest.raises(ValueError, match="possible command injection"):
        dm.send_text(conn.port, line, origin=PERSON)
    with pytest.raises(ValueError, match="possible command injection"):
        conn.write(line)
    with pytest.raises(ValueError, match="possible command injection"):
        conn.write_receipt(line)
    assert conn._serial.written == []


CONTROL = [chr(code) for code in (*range(0x20), 0x7F)]


@pytest.mark.parametrize("byte", CONTROL, ids=[f"0x{ord(c):02x}" for c in CONTROL])
def test_no_line_carries_any_control_byte_to_a_board(byte):
    conn = real_connection()
    dm = managed(conn)

    with pytest.raises(ValueError, match="possible command injection"):
        dm.send_text(conn.port, f"stop{byte}scan", origin=PERSON)
    assert conn._serial.written == []


def test_a_routed_line_uses_its_flipper_device_line_ending():
    conn = real_connection()
    dm = managed(conn, firmware="flipper")
    conn.line_ending = "\n"

    dm.send_text(conn.port, "help", origin=PERSON)

    assert conn._serial.written == [b"help\r"]


# -- the manager presses it --------------------------------------------------------------------

@pytest.mark.parametrize("presses", [1, 2, 3])
def test_presses_go_in_one_write_of_0x03_with_nothing_after_them(presses):
    conn = real_connection()
    dm = managed(conn)

    dm.send_interrupt(conn.port, presses, origin=PERSON)

    assert conn._serial.written == [b"\x03" * presses]


@pytest.mark.parametrize("presses", [0, 4, -1])
def test_a_count_of_presses_outside_one_to_three_is_refused_before_anything_is_written(presses):
    conn = real_connection()
    dm = managed(conn)

    with pytest.raises(ValueError) as refused:
        dm.send_interrupt(conn.port, presses, origin=PERSON)
    assert str(refused.value) == f"Ctrl+C is pressed 1 to 3 times in one write, not {presses}."
    assert conn._serial.written == []


@pytest.mark.parametrize("presses, said", [
    (True, "True"), (False, "False"), (2.0, "2.0"), (1.5, "1.5"), ("2", "'2'"), (None, "None")])
def test_a_count_that_is_not_a_whole_number_is_refused_before_anything_is_written(presses, said):
    conn = real_connection()
    dm = managed(conn)

    with pytest.raises(ValueError) as refused:
        dm.send_interrupt(conn.port, presses, origin=PERSON)
    assert str(refused.value) == f"Ctrl+C is pressed 1 to 3 times in one write, not {said}."
    assert conn._serial.written == []


@pytest.mark.parametrize("presses", [True, 2.0, 4])
def test_a_count_is_refused_before_the_port_is_looked_at(bench, presses):
    _origin, _bound, [board] = at_its_gate(bench)

    with pytest.raises(ValueError):
        bench.dm.send_interrupt(board.port, presses, origin=PERSON)
    assert board.wire == []


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


def at_its_gate(bench):
    board = bench.plug()
    board.prints(PROMPT)
    return PERSON, None, [board]


def the_apps_own_to_a_board_not_identified(bench):
    return AUTOMATIC, None, [bench.plug(known=False)]


def on_another_connection(bench):
    board = bench.plug()
    bound = bench.dm.bind(board.port)
    replacement = Board(board.port)
    bench.replace(board, replacement)
    identified(bench.dm, board.port)
    return PERSON, bound, [board, replacement]


def closed(bench):
    board = bench.plug()
    bench.dm.close_connection(board.port)
    return PERSON, None, [board]


def never_connected(_bench):
    return PERSON, None, []


def with_its_link_down(bench):
    board = bench.plug()
    board.disconnect()
    return PERSON, None, [board]


def a_board_running(firmware):
    def plug(bench):
        return PERSON, None, [bench.plug(firmware=firmware)]
    return plug


NO_TEXT_CHANNEL = "The device on COM3 has no text command channel."


#: Each state a line is refused in, the refusal and its words.
REFUSED = {
    "at its gate": (at_its_gate, PortGated,
                    "COM3 is waiting at its Dead Man's Switch prompt. Nothing was sent. "
                    "Unlock the board first."),
    "the app's own, not identified": (
        the_apps_own_to_a_board_not_identified, NotIdentified,
        "COM3 has not been identified on this connection, so nothing was sent to it "
        "automatically. Press Identify for that board first."),
    "on another connection": (on_another_connection, SendRefused,
                              "COM3 is not the connection this was started on. "
                              "Nothing was sent."),
    "closed": (closed, SendRefused, "No active connection on COM3"),
    "never connected": (never_connected, SendRefused, "No active connection on COM3"),
    "with its link down": (with_its_link_down, SendRefused, "No active connection on COM3"),
    "a stream device": (a_board_running("meshtastic"), SendRefused, NO_TEXT_CHANNEL),
    "a control-map device": (a_board_running("bluejammer"), SendRefused, NO_TEXT_CHANNEL),
}


@pytest.mark.parametrize("case", REFUSED)
def test_a_press_is_refused_as_a_line_is_in_the_same_words_and_nothing_is_written(bench, case):
    make, kind, words = REFUSED[case]
    origin, bound, boards = make(bench)

    with pytest.raises(SendRefused) as line:
        bench.dm.send_text("COM3", "help", origin=origin, bound=bound)
    with pytest.raises(SendRefused) as press:
        bench.dm.send_interrupt("COM3", 3, origin=origin, bound=bound)

    assert type(press.value) is type(line.value) is kind
    assert str(press.value) == str(line.value) == words
    assert [board.wire for board in boards] == [[] for _board in boards]


def test_a_persons_press_goes_to_a_board_not_identified_as_their_line_does(bench):
    board = bench.plug(known=False)

    bench.dm.send_text(board.port, "help", origin=PERSON)
    bench.dm.send_interrupt(board.port, 3, origin=PERSON)

    assert board.wire == ["help", b"\x03\x03\x03"]


def test_a_press_bound_to_the_connection_it_started_on_goes(bench):
    board = bench.plug()

    bench.dm.send_interrupt(board.port, 1, origin=AUTOMATIC, bound=bench.dm.bind(board.port))

    assert board.wire == [b"\x03"]


def test_a_press_to_a_node_is_one_sealed_frame_its_node_opens_to_the_presses():
    host, host_gateway, node, node_gateway = node_link._pair()
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.attach_connection(Device(port=host.port, firmware="marauder"), host)
    heard = []
    node.on_line(heard.append)

    dm.send_interrupt(host.port, 3, origin=PERSON)

    [frame] = host_gateway.sent
    assert CTRL_C not in frame
    node_link.pump(host_gateway, node_gateway)
    assert heard == [CTRL_C * 3]


def test_a_press_tells_no_listener_of_a_command(bench):
    board = bench.plug()
    heard = []
    bench.dm.on_command_writing(lambda port, command: heard.append(("writing", command)))
    bench.dm.on_command_sent(lambda port, command: heard.append(("sent", command)))

    bench.dm.send_interrupt(board.port, 2, origin=PERSON)

    assert (heard, board.wire) == ([], [b"\x03\x03"])


# -- the driver writes it ----------------------------------------------------------------------

class FutureDevice:
    """A device of a driver kind the app has no driver for."""

    driver_type = "future-binary"
    firmware = "future-radio"


@pytest.mark.parametrize("dev", [Device(port="C", firmware="meshtastic"),
                                 Device(port="C", firmware="bluejammer"), FutureDevice()],
                         ids=["stream", "control-map", "unsupported"])
def test_a_driver_with_no_text_channel_presses_nothing_and_logs_as_for_a_line(dev, caplog):
    board = Board("C")
    driver = driver_for(dev)

    with caplog.at_level(logging.WARNING, logger="src.core.drivers"):
        line = driver.deliver_text(board, dev, "stop")
        said_for_a_line = [record.getMessage() for record in caplog.records]
        caplog.clear()
        press = driver.deliver_interrupt(board, dev, 3)

    assert (line, press) == (False, False)
    assert [record.getMessage() for record in caplog.records] == said_for_a_line
    assert len(said_for_a_line) == 1 and board.wire == []


# -- the only way the key reaches a port -------------------------------------------------------

#: The writers that put bytes on a port as they are, past the check every line passes.
AS_THEY_ARE = {"write_bytes", "write_bytes_receipt", "write_bound_bytes_receipt",
               "send_interrupt", "send_interrupt_receipt"}


def test_the_manager_and_its_drivers_write_bytes_as_they_are_in_three_places_only():
    sites = {(rel, function) for rel, function, _receiver, writer in inventory._sites()
             if writer in AS_THEY_ARE and rel in inventory.LAYER - {"core/serial_handler.py"}}

    assert sites == {
        # A framed message to a stream device, which has no command line to type into.
        ("core/device_manager.py", "DeviceManager.send_bytes"),
        ("core/drivers/__init__.py", "StreamDriver.deliver_raw"),
        # The press.
        ("core/drivers/__init__.py", "TextCliDriver.deliver_interrupt"),
    }


def test_a_press_is_written_only_by_the_manager_and_asked_for_only_by_a_run(monkeypatch):
    asked = {(rel, function) for rel, function, _receiver, writer in inventory._sites()
             if writer in {"send_interrupt", "send_interrupt_receipt"}}
    monkeypatch.setattr(inventory, "WRITERS", {"deliver_interrupt"})
    written = {(rel, function) for rel, function, _receiver, _writer in inventory._sites()}

    assert asked == {("core/action_resolver.py", "_write_lines")}
    assert written == {("core/device_manager.py", "DeviceManager.send_interrupt")}


@pytest.mark.parametrize("receiver, writer", [
    ("conn", "write"), ("conn", "write_bytes"), ("conn", "write_receipt"),
    ("dm.get_connection(port)", "write_bytes"), ("dm.get_connection(port)", "send_interrupt"),
    ("dm", "write")])
def test_the_run_may_ask_the_manager_for_a_press_and_write_nothing_itself(receiver, writer):
    added = ("core/action_resolver.py", "_write_lines", receiver, writer)

    flagged = inventory._unexplained(inventory._sites() + [added])

    assert flagged == [f"core/action_resolver.py  [_write_lines]  {receiver}.{writer}"]
