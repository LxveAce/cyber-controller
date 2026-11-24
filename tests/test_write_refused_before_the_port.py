"""A write the app's own layers refuse before anything is handed to the port says so.

It carries the receipt of a write the port took none of, as a write that returned zero does.
Its type and its words stay as they were. A run reads the receipt and tells the line as
refused, not as a line that may be on the board.

The port is a real ``SerialConnection`` on a stand-in pyserial port: nothing is opened.
"""
from __future__ import annotations

import types

import pytest

from src.core.action_resolver import send_held
from src.core.device_manager import DeviceManager
from src.core.node_link import NodeLink
from src.core.serial_handler import (
    ConnectionState,
    ManagedSerialLease,
    ManagedSerialUnavailable,
    WriteDisposition,
    WriteErrorCode,
    WriteReceipt,
)
from src.models.device import Device
from tests import test_node_link as node_link
from tests.ports import PERSON
from tests.test_ctrl_c_press import Port, managed, real_connection

NOT_CONNECTED = "Not connected to COM-TEST"


def none_of(requested: int) -> WriteReceipt:
    """The receipt of a write of *requested* bytes of which the port took none."""
    return WriteReceipt(WriteDisposition.DEFINITELY_NOT_WRITTEN, requested, 0,
                        WriteErrorCode.ZERO_WRITE)


class ChangingPort(Port):
    """A port whose connection changes under the write as the write asks whether it is open."""

    def __init__(self, conn) -> None:
        self.conn = conn
        super().__init__()

    @property
    def is_open(self) -> bool:
        self.conn._state_generation += 1
        return True

    @is_open.setter
    def is_open(self, _value: bool) -> None:
        pass


def never_connected(conn):
    conn._serial = None
    return RuntimeError, NOT_CONNECTED


def set_aside(conn):
    conn._write_quarantined = True
    return RuntimeError, "Serial transport is quarantined; reconnect required"


def still_connecting(conn):
    conn._state = ConnectionState.CONNECTING
    return RuntimeError, NOT_CONNECTED


def closed_under_it(conn):
    conn._serial.is_open = False
    return RuntimeError, NOT_CONNECTED


def changed_as_it_was_looked_at(conn):
    conn._serial = ChangingPort(conn)
    return RuntimeError, "Serial connection changed before write"


def held_by_a_stream_of_its_own(conn):
    conn._managed_stream = types.SimpleNamespace(lease=object())
    return ManagedSerialUnavailable, "Exclusive managed serial admission refused"


#: Each state the serial layer refuses a write in before it hands the port anything.
REFUSED = {"never connected": never_connected, "set aside": set_aside,
           "still connecting": still_connecting, "closed under it": closed_under_it,
           "changed as it was looked at": changed_as_it_was_looked_at,
           "held by a stream of its own": held_by_a_stream_of_its_own}

#: Each way into a write, and how many bytes it asks the port to take.
WRITES = {
    "a line": (lambda conn: conn.write("help"), 5),
    "a line's receipt": (lambda conn: conn.write_receipt("help"), 5),
    "a press": (lambda conn: conn.send_interrupt(), 1),
    "a press's receipt": (lambda conn: conn.send_interrupt_receipt(), 1),
    "bytes": (lambda conn: conn.write_bytes(b"\x01\x02"), 2),
    "bytes' receipt": (lambda conn: conn.write_bytes_receipt(b"\x01\x02"), 2),
}


@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("state", REFUSED)
def test_a_write_refused_before_the_port_says_none_of_it_was_written(state, write):
    conn = real_connection()
    kind, words = REFUSED[state](conn)
    attempt, requested = WRITES[write]
    port = conn._serial

    with pytest.raises(kind) as refused:
        attempt(conn)

    assert (type(refused.value), str(refused.value)) == (kind, words)
    assert refused.value.receipt == none_of(requested)
    assert port is None or port.written == []


def test_a_write_made_while_another_is_under_way_says_none_of_it_was_written():
    conn = real_connection()
    inner: list[RuntimeError] = []

    class Reentering(Port):
        def write(self, payload: bytes) -> int:
            try:
                conn.write_bytes(b"inner")
            except RuntimeError as refused:
                inner.append(refused)
            return super().write(payload)

    conn._serial = Reentering()

    conn.write_bytes(b"outer")

    [refused] = inner
    assert (type(refused), str(refused)) == (RuntimeError, "Serial write already in progress")
    assert refused.receipt == none_of(5)
    assert conn._serial.written == [b"outer"]


def test_a_stream_s_write_whose_stream_ended_as_its_port_was_looked_at_says_so():
    conn = real_connection()
    lease = ManagedSerialLease(object())

    class Retiring(Port):
        @property
        def write(self):
            stream.retired = True
            return lambda payload: Port.write(self, payload)

    conn._serial = Retiring()
    stream = types.SimpleNamespace(lease=lease, retired=False, serial_handle=conn._serial,
                                   serial_incarnation=conn._serial_incarnation)
    conn._managed_stream = stream

    with pytest.raises(ManagedSerialUnavailable) as refused:
        conn.write_bound_bytes_receipt(lease, lease.incarnation, b"abc")

    assert str(refused.value) == "Managed serial changed before write"
    assert refused.value.receipt == none_of(3)
    assert conn._serial.written == []


def test_a_write_of_no_bytes_refused_before_the_port_carries_no_receipt():
    conn = real_connection()
    conn._serial = None

    with pytest.raises(RuntimeError, match=NOT_CONNECTED) as refused:
        conn.write_bytes(b"")

    assert not hasattr(refused.value, "receipt")


def test_a_write_the_port_was_handed_still_cannot_be_told_from_one_it_took():
    conn = real_connection()

    class Failing(Port):
        def write(self, payload: bytes) -> int:
            super().write(payload)
            raise OSError("the port went away")

    conn._serial = Failing()

    with pytest.raises(OSError) as failed:
        conn.write("help")

    assert failed.value.receipt.disposition is WriteDisposition.DELIVERY_UNCERTAIN


# -- a node's link -----------------------------------------------------------------------------

def test_a_node_s_link_refuses_a_line_longer_than_its_frame_and_says_none_of_it_was_written():
    host, gateway, _node, _node_gateway = node_link._pair()

    with pytest.raises(ValueError) as line:
        host.write("x" * 230)
    with pytest.raises(ValueError) as payload:
        host.write_bytes(b"x" * 220)

    assert str(line.value) == ("payload 231B exceeds the node MTU budget (219B); "
                               "fragmentation is not implemented yet")
    assert (line.value.receipt, payload.value.receipt) == (none_of(231), none_of(220))
    assert gateway.sent == []
    host.write_bytes(b"x" * 219)
    assert len(gateway.sent) == 1


# -- what a run tells ----------------------------------------------------------------------------

def run(dm, port, *lines):
    return send_held(dm, port, dm.bind(port), lines, PERSON)


def test_a_run_tells_a_line_the_serial_layer_refused_before_the_port_as_refused():
    conn = real_connection()
    dm = managed(conn, "marauder")
    dm.on_command_sent(lambda _port, _line: setattr(conn, "_write_quarantined", True))

    assert run(dm, conn.port, "stopscan", "scanap") == ("partly", 1, (
        "1 of 2 commands went to COM-TEST. The next was not sent: Serial transport is "
        "quarantined; reconnect required. The rest were not sent."))
    assert conn._serial.written == [b"stopscan\n"]
    assert run(dm, conn.port, "stopscan") == (
        "refused", 0, "Serial transport is quarantined; reconnect required")


def node_on(gateway) -> tuple[DeviceManager, NodeLink]:
    host = NodeLink(gateway, node_link.KEY, 1, role="host")
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.attach_connection(Device(port=host.port, firmware="marauder"), host)
    return dm, host


def test_a_run_tells_a_line_longer_than_a_node_s_frame_as_refused():
    gateway = node_link.MockGateway()
    dm, host = node_on(gateway)
    host.connect()

    assert run(dm, host.port, "x" * 230) == ("refused", 0, (
        "payload 231B exceeds the node MTU budget (219B); fragmentation is not implemented yet"))
    assert gateway.sent == []


def test_a_run_tells_a_line_a_node_s_gateway_refused_before_its_port_as_refused():
    gateway = real_connection()
    dm, host = node_on(gateway)
    gateway._write_quarantined = True

    assert run(dm, host.port, "stopscan") == (
        "refused", 0, "Serial transport is quarantined; reconnect required")
    assert gateway._serial.written == []
