"""What a port's board is known to run that prints what other devices send, asked by the
port's name, by code that holds no parser: the watch of a gate's prompt asks it at the moment it
reads a prompt. The answer is one of three: not known (None), known and nothing runs (empty),
or the names. Lines are as lxveos_cli.c of 3b1c401 prints them (kept source)."""
from __future__ import annotations

import gc
import weakref

import pytest

from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols import get_protocol

# lxveos_cli.c:2027
PORTAL_UP = 'evil-portal up: OPEN AP "Free_WiFi" — captive login at http://192.168.4.1/  (armed)'
# lxveos_cli.c:2007
KARMA_UP = 'karma AP up as "HomeNet" — captive login at http://192.168.4.1/ (armed)'
PORTAL = "the evil portal"


class _Conn:
    def __init__(self, port: str) -> None:
        self.port = port
        self.is_connected = True
        self._callbacks: list = []

    def on_line(self, callback) -> None:
        self._callbacks.append(callback)

    def feed(self, line: str) -> None:
        for callback in list(self._callbacks):
            callback(line)


class _Devices:
    def __init__(self, *devices: Device) -> None:
        self._devices = {device.port: device for device in devices}

    def get_device(self, port: str):
        return self._devices.get(port)


class _Pool:
    def add(self, _target) -> None:
        pass


class _NoRecord:
    """A parser with no record of its connection."""

    protocol_name = "stand-in"

    def parse_line(self, _line):
        return None


class _Untouchable:
    """A lock that fails any caller that takes it."""

    def __enter__(self):
        raise AssertionError("the call took a lock of the ingestor's")

    def __exit__(self, *_exc):
        return False

    def __getattr__(self, _name):
        raise AssertionError("the call used the ingestor's callbacks")


def test_what_a_port_s_board_runs_that_prints_from_the_air_is_named():
    ingest = TargetIngestor(pool=_Pool(), devices=_Devices(Device(port="COM7", firmware="lxveos")))
    conn = _Conn("COM7")
    ingest.attach(conn, get_protocol("lxveos"))
    assert ingest.prints_from_air("COM7") == ()
    conn.feed(KARMA_UP)
    conn.feed(PORTAL_UP)
    assert ingest.prints_from_air("COM7") == ("the karma access point", PORTAL)


def test_what_ran_before_the_connection_is_named_from_its_start():
    dev = Device(port="COM7", firmware="lxveos", running_when_ended=(PORTAL,))
    ingest = TargetIngestor(pool=_Pool(), devices=_Devices(dev))
    ingest.attach(_Conn("COM7"), get_protocol("lxveos"))
    assert ingest.prints_from_air("COM7") == (PORTAL,)


def test_not_known_is_told_apart_from_nothing_runs():
    ingest = TargetIngestor(pool=_Pool())
    ingest.attach(_Conn("COM8"), get_protocol("marauder"))
    ingest.attach(_Conn("COM7"), get_protocol("lxveos"))
    assert (ingest.prints_from_air("COM8"), ingest.prints_from_air("COM7")) == (None, ())


def test_nothing_is_known_of_a_port_with_no_parser_no_table_or_no_record():
    ingest = TargetIngestor(pool=_Pool())
    ingest.attach(_Conn("COM8"), get_protocol("marauder"))
    ingest.attach(_Conn("COM9"), _NoRecord())
    for port in ("COM7", "COM8", "COM9"):
        assert ingest.prints_from_air(port) is None, port


def test_nothing_is_known_of_a_relay_whose_inner_board_runs_a_portal():
    dev = Device(port="COM9", firmware="lxvenode")
    ingest, conn, relay = TargetIngestor(pool=_Pool(), devices=_Devices(dev)), _Conn("COM9"), \
        get_protocol("lxvenode")
    relay.set_target_protocol("lxveos")
    ingest.attach(conn, relay)
    conn.feed(PORTAL_UP)
    assert dev.seen_running == (PORTAL,), "the inner board's start line reached the device"
    assert ingest.prints_from_air("COM9") is None


def test_a_record_whose_connection_ended_is_not_known():
    ingest, conn = TargetIngestor(pool=_Pool()), _Conn("COM7")
    ingest.attach(conn, get_protocol("lxveos"))
    conn.feed(PORTAL_UP)
    conn.is_connected = False
    assert ingest.prints_from_air("COM7") is None


def test_a_record_its_owner_no_longer_holds_for_the_port_is_not_known():
    ingest, conn, held = TargetIngestor(pool=_Pool()), _Conn("COM7"), {}
    held["COM7"] = conn
    ingest.reconcile(conn, get_protocol("lxveos"), is_current=lambda: held.get("COM7") is conn)
    conn.feed(PORTAL_UP)
    assert ingest.prints_from_air("COM7") == (PORTAL,)
    held.pop("COM7")
    assert ingest.prints_from_air("COM7") is None, "a new connection is being opened"


@pytest.mark.parametrize("owner_holds", [False, True])
def test_the_first_line_of_a_new_connection_finds_nothing_known(owner_holds):
    dev = Device(port="COM7", firmware="lxveos", connected=True)
    ingest, first, held = TargetIngestor(pool=_Pool(), devices=_Devices(dev)), _Conn("COM7"), {}
    held["COM7"] = first
    ingest.reconcile(first, get_protocol("lxveos"),
                     is_current=lambda: held.get("COM7") is first and first.is_connected)
    first.feed(PORTAL_UP)
    # The board lost power: its connection ends, and a new one is opened on the port.
    first.is_connected = False
    dev.connection_ended()
    if not owner_holds:
        held.pop("COM7")
    second, answers = _Conn("COM7"), []
    # The watch of the gate listens before the port opens, so before any record is attached.
    second.on_line(lambda _line: answers.append(ingest.prints_from_air("COM7")))
    second.feed("lxveos> ")
    assert answers == [None]


def test_a_portal_that_ran_when_the_connection_ended_is_named_on_the_next():
    dev = Device(port="COM7", firmware="lxveos", connected=True)
    ingest, first = TargetIngestor(pool=_Pool(), devices=_Devices(dev)), _Conn("COM7")
    ingest.attach(first, get_protocol("lxveos"))
    first.feed(PORTAL_UP)
    dev.connection_ended()
    first.is_connected = False
    ingest.detach(first)
    assert ingest.prints_from_air("COM7") is None
    ingest.attach(_Conn("COM7"), get_protocol("lxveos"))
    assert ingest.prints_from_air("COM7") == (PORTAL,)


def test_the_ingestor_keeps_no_connection_it_detached():
    ingest, conn = TargetIngestor(pool=_Pool()), _Conn("COM7")
    ingest.attach(conn, get_protocol("lxveos"))
    ingest.detach(conn)
    gone = weakref.ref(conn)
    del conn
    gc.collect()
    assert gone() is None


def test_a_parser_with_no_record_lets_the_last_connection_on_the_port_go():
    ingest, first = TargetIngestor(pool=_Pool()), _Conn("COM7")
    ingest.attach(first, get_protocol("lxveos"))
    ingest.attach(_Conn("COM7"), _NoRecord())
    gone = weakref.ref(first)
    del first
    gc.collect()
    assert gone() is None


def test_the_call_never_waits_on_the_ingestor():
    ingest = TargetIngestor(pool=_Pool())
    conn = _Conn("COM7")
    ingest.attach(conn, get_protocol("lxveos"))
    conn.feed(PORTAL_UP)
    ingest._attachment_lock = ingest._ble_lock = ingest._callbacks = _Untouchable()
    assert ingest.prints_from_air("COM7") == (PORTAL,)
