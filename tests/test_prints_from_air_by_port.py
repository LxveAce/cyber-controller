"""What a port's board is known to run that prints what other devices send, asked by the
port's name, by code that holds no parser: the watch of a gate's prompt asks it at the moment it
reads a prompt. Lines are as lxveos_cli.c of 3b1c401 prints them (kept source)."""
from __future__ import annotations

from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols import get_protocol

# lxveos_cli.c:2027
PORTAL_UP = 'evil-portal up: OPEN AP "Free_WiFi" — captive login at http://192.168.4.1/  (armed)'
# lxveos_cli.c:2007
KARMA_UP = 'karma AP up as "HomeNet" — captive login at http://192.168.4.1/ (armed)'


class _Conn:
    def __init__(self, port: str) -> None:
        self.port = port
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
        raise AssertionError("the call took the ingestor's lock")

    def __exit__(self, *_exc):
        return False


def test_what_a_port_s_board_runs_that_prints_from_the_air_is_named():
    ingest = TargetIngestor(pool=_Pool(), devices=_Devices(Device(port="COM7", firmware="lxveos")))
    conn = _Conn("COM7")
    ingest.attach(conn, get_protocol("lxveos"))
    assert ingest.prints_from_air("COM7") == ()
    conn.feed(KARMA_UP)
    conn.feed(PORTAL_UP)
    assert ingest.prints_from_air("COM7") == ("the karma access point", "the evil portal")


def test_what_ran_before_the_connection_is_named_from_its_start():
    dev = Device(port="COM7", firmware="lxveos", running_when_ended=("the evil portal",))
    ingest = TargetIngestor(pool=_Pool(), devices=_Devices(dev))
    ingest.attach(_Conn("COM7"), get_protocol("lxveos"))
    assert ingest.prints_from_air("COM7") == ("the evil portal",)


def test_nothing_is_known_of_a_port_with_no_parser_no_table_or_no_record():
    ingest = TargetIngestor(pool=_Pool())
    ingest.attach(_Conn("COM8"), get_protocol("marauder"))
    ingest.attach(_Conn("COM9"), _NoRecord())
    for port in ("COM7", "COM8", "COM9"):
        assert ingest.prints_from_air(port) == (), port


def test_the_call_never_waits_on_the_ingestor():
    ingest = TargetIngestor(pool=_Pool())
    conn = _Conn("COM7")
    ingest.attach(conn, get_protocol("lxveos"))
    conn.feed(PORTAL_UP)
    ingest._attachment_lock = _Untouchable()
    assert ingest.prints_from_air("COM7") == ("the evil portal",)
