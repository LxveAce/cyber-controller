"""The suite's guard against a serial port of this machine (``tests/conftest.py``).

Opening a port moves the lines that reset a board, and the firmware on the other end takes what
is written for input. No test may open one. These tests open none either: the guard refuses the
open before the system is asked. The one name they hand to an open cannot be a port, so that a
broken guard ends in a missing port and in nothing else.
"""
from __future__ import annotations

import sys
import threading

import pytest
from conftest import refusing_serial_ports

serial = pytest.importorskip("serial")
#: No port can be called this. Should the guard ever fail, the system finds no such port.
PORT = "NO-SUCH-PORT-FOR-A-TEST"
REFUSAL = "opens no serial port of this machine"


def test_a_port_opened_by_its_name_is_refused(_no_serial_port_of_this_machine):
    """The one test that is meant to try. It takes back what the guard noted."""
    tried = _no_serial_port_of_this_machine

    with pytest.raises(serial.SerialException, match=REFUSAL):
        serial.Serial(PORT, 115200, timeout=0.1)

    assert tried == [PORT]
    tried.clear()


def test_every_way_to_the_same_open_is_refused(_no_serial_port_of_this_machine):
    tried = _no_serial_port_of_this_machine
    later = serial.Serial()
    later.port = PORT

    with pytest.raises(serial.SerialException, match=REFUSAL):
        later.open()
    with pytest.raises(serial.SerialException, match=REFUSAL):
        serial.serial_for_url(PORT)
    held = serial.serial_for_url(PORT, do_not_open=True)
    with pytest.raises(serial.SerialException, match=REFUSAL):
        held.open()

    assert tried == [PORT, PORT, PORT] and not later.is_open and not held.is_open
    tried.clear()


def test_a_class_made_of_the_port_class_is_refused_too(_no_serial_port_of_this_machine):
    class Mine(serial.Serial):
        pass

    with pytest.raises(serial.SerialException, match=REFUSAL):
        Mine(PORT)

    assert _no_serial_port_of_this_machine == [PORT]
    _no_serial_port_of_this_machine.clear()


def test_a_test_that_opened_a_port_fails_when_it_ends():
    """The guard, driven by hand: what it noted makes its end an assertion that fails."""
    guard = refusing_serial_ports()
    tried = next(guard)
    with pytest.raises(serial.SerialException):
        serial.Serial(PORT)

    with pytest.raises(AssertionError) as failed:
        next(guard)

    said = str(failed.value)
    assert said.startswith(f"the test opened a serial port of this machine: {PORT}")
    assert tried == [PORT]


def test_a_test_that_opened_none_ends_well():
    guard = refusing_serial_ports()
    assert next(guard) == []

    with pytest.raises(StopIteration):
        next(guard)


def test_what_one_test_tried_is_not_held_against_the_next():
    first = refusing_serial_ports()
    next(first)
    with pytest.raises(serial.SerialException):
        serial.Serial(PORT)
    with pytest.raises(AssertionError):
        next(first)

    second = refusing_serial_ports()
    assert next(second) == []
    with pytest.raises(StopIteration):
        next(second)


def test_a_port_stays_closed_when_no_test_is_watching(_no_serial_port_of_this_machine):
    """A thread that a test left behind opens nothing either: the refusal is for the whole run."""
    inner = refusing_serial_ports()
    next(inner)
    with pytest.raises(StopIteration):
        next(inner)
    failed: list[str] = []

    def left_behind():
        try:
            serial.Serial(PORT)
        except serial.SerialException as refused:
            failed.append(str(refused))

    thread = threading.Thread(target=left_behind)
    thread.start()
    thread.join(10)

    assert len(failed) == 1 and REFUSAL in failed[0]
    assert _no_serial_port_of_this_machine == [PORT], "it is held against the test that runs now"
    _no_serial_port_of_this_machine.clear()


def test_the_machine_has_no_serial_ports_to_list():
    """Whatever is plugged in. Listing touches no board, but a test that read the real list
    would depend on the machine, and code that goes on to open what it found is stopped only
    at the open."""
    from serial.tools import list_ports

    assert list_ports.comports is not sys._cc_device_guards["ports"], (
        "the list of the machine is not what the app is handed")
    assert list_ports.comports() == []
    assert list_ports.comports(include_links=True) == []
    assert list(list_ports.grep("USB")) == []


def test_the_app_finds_no_port_either():
    from src.core import device_detect
    from src.core.device_manager import DeviceManager

    assert DeviceManager.scan_ports() == []
    assert DeviceManager.autodetect_esp_port() is None
    assert device_detect.enumerate_ports() == []


def test_a_list_a_test_puts_in_its_place_is_its_own_business(monkeypatch):
    from serial.tools import list_ports

    monkeypatch.setattr(list_ports, "comports", lambda: ["a port of the test"])

    assert list_ports.comports() == ["a port of the test"]


class _Listed:
    def __init__(self, device):
        self.device = device


def test_the_port_the_run_was_started_with_is_the_one_port_in_the_list(monkeypatch):
    """A developer who asks for the tests on a real board gets that board in the list, and
    nothing else that is plugged in."""
    from serial.tools import list_ports

    record = sys._cc_device_guards
    asked: list = []

    def real_list(*args, **kwargs):
        asked.append((args, kwargs))
        return [_Listed("ANOTHER-PORT"), _Listed("LIVE-port-OF-a-test"), _Listed("COM-OTHER")]

    monkeypatch.setitem(record, "ports", real_list)
    monkeypatch.setitem(record, "live_port", "Live-Port-Of-A-Test")

    assert [port.device for port in list_ports.comports(include_links=True)] == [
        "LIVE-port-OF-a-test"], "the name of a port is not held to its case"
    assert asked == [((), {"include_links": True})]


def test_with_no_port_asked_for_the_real_list_is_not_read(monkeypatch):
    from serial.tools import list_ports

    record = sys._cc_device_guards
    monkeypatch.setitem(record, "live_port", "")
    monkeypatch.setitem(record, "ports", lambda *a, **k: pytest.fail("the real list was read"))

    assert list_ports.comports() == []


def test_a_port_that_is_not_of_the_machine_opens_as_always():
    loop = serial.serial_for_url("loop://", timeout=1)
    try:
        loop.write(b"ping")
        assert loop.read(4) == b"ping"
    finally:
        loop.close()


def test_a_class_a_test_puts_in_its_place_is_its_own_business(monkeypatch):
    class Stand:
        def __init__(self, port, *args, **kwargs):
            self.port, self.is_open = port, True

    monkeypatch.setattr(serial, "Serial", Stand)

    assert serial.Serial("COM3").is_open


def test_the_port_the_run_was_started_with_is_let_through(monkeypatch):
    """``CC_LIVE_PORT`` is how a developer asks for the tests on a real board."""
    record = sys._cc_device_guards
    opened: list[str] = []
    monkeypatch.setitem(record, "live_port", "Live-Port-Of-A-Test")
    monkeypatch.setitem(record, "open", lambda port: opened.append(port.port))
    asked = serial.Serial()
    asked.port = "LIVE-PORT-OF-A-TEST"

    asked.open()

    assert opened == ["LIVE-PORT-OF-A-TEST"], "the name of a port is not held to its case"


def test_no_other_port_is_let_through_with_it(monkeypatch, _no_serial_port_of_this_machine):
    record = sys._cc_device_guards
    monkeypatch.setitem(record, "live_port", "LIVE-PORT-OF-A-TEST")
    monkeypatch.setitem(record, "open", lambda port: pytest.fail("a port was opened"))

    with pytest.raises(serial.SerialException, match=REFUSAL):
        serial.Serial(PORT)
    with pytest.raises(serial.SerialException, match=REFUSAL):
        serial.Serial("LIVE-PORT-OF-A-TEST-2")

    _no_serial_port_of_this_machine.clear()


def test_a_test_that_sets_the_variable_opens_nothing_by_it(monkeypatch,
                                                          _no_serial_port_of_this_machine):
    """The variable is read once, when the run starts. One test of the suite sets it to the name
    of a port that must never be touched, to see that it is not handed on."""
    monkeypatch.setenv("CC_LIVE_PORT", PORT)

    with pytest.raises(serial.SerialException, match=REFUSAL):
        serial.Serial(PORT)

    _no_serial_port_of_this_machine.clear()


def test_with_no_port_asked_for_none_is_let_through(monkeypatch, _no_serial_port_of_this_machine):
    record = sys._cc_device_guards
    monkeypatch.setitem(record, "live_port", "")
    nameless = serial.Serial()

    with pytest.raises(serial.SerialException):
        nameless.open()

    _no_serial_port_of_this_machine.clear()
