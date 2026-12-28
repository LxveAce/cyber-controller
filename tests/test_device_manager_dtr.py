"""Only Flipper firmware needs DTR high for its CLI. Its USB bridge has the same identity and
can reset an attached ESP32 into download mode via GPIO0. CYD panels can enter that mode
with DTR and RTS high together. Keep RTS low throughout. A recorder replaces the serial
port.
"""
from __future__ import annotations

import threading

import pytest
from serial.tools.list_ports_common import ListPortInfo

from src.core import device_manager as dm_module
from src.core import serial_handler
from src.core.device_manager import DeviceManager, Origin, _guess_board_type, _line_driver_result
from src.models.device import BoardType, Device
from src.protocols import PROTOCOLS
from tests.test_serial_dtr import RecordingSerial

FIRMWARES = sorted(PROTOCOLS) + ["", "no-such-firmware"]


@pytest.fixture
def ports(monkeypatch):
    """Every ``serial.Serial`` built, by the port it was opened on."""
    built: dict[str, RecordingSerial] = {}

    class Built(RecordingSerial):
        def open(self) -> None:
            built[self.port] = self
            super().open()

    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: Built())
    return built


def _opened(dm: DeviceManager, ports, device: Device) -> dict[str, bool]:
    dm.add_device(device)
    dm.open_connection(device.port)
    try:
        return ports[device.port].at_open
    finally:
        dm.close_connection(device.port)


@pytest.mark.parametrize("forced", [True, False], ids=["a person's choice", "not"])
@pytest.mark.parametrize("board_type", list(BoardType), ids=lambda b: b.name)
def test_only_a_flipper_a_person_chose_opens_with_dtr_high_and_none_with_rts_high(
        ports, board_type, forced):
    # A Flipper named by a probe answers again on each connection before its line goes high.
    dm = DeviceManager()
    wrong = []
    for number, firmware in enumerate(FIRMWARES):
        device = Device(port=f"COM{number + 1}", firmware=firmware, firmware_forced=forced,
                        board_type=board_type)
        wanted = {"dtr": forced and firmware == "flipper", "rts": False}
        if _opened(dm, ports, device) != wanted:
            wrong.append((firmware, ports[device.port].at_open))
    assert wrong == []


def _live(ports, firmware: str, board_type: BoardType = BoardType.UNKNOWN,
          forced: bool = False):
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware=firmware, firmware_forced=forced,
                         board_type=board_type))
    dm.open_connection("COM7")
    return dm, ports["COM7"]


@pytest.mark.parametrize("before, after, moves", [
    ("marauder", "flipper", [("dtr", True)]),
    ("flipper", "marauder", [("dtr", False)]),
    ("", "flipper", [("dtr", True)]),
    ("flipper", "", [("dtr", False)]),
    ("marauder", "bruce", []),
    ("flipper", "flipper", []),
    ("marauder", "marauder", []),
])
def test_a_firmware_a_person_sets_on_a_live_connection_moves_the_line(
        ports, before, after, moves):
    dm, port = _live(ports, before, forced=True)
    try:
        assert dm.set_firmware("COM7", after, forced=True) is True
        assert port.changes == moves
        assert dm.get_device("COM7").firmware == after
        assert dm.get_connection("COM7").line_ending == ("\r" if after == "flipper" else "\n")
    finally:
        dm.close_connection("COM7")


@pytest.mark.parametrize("board_type", [BoardType.FLIPPER_ZERO, BoardType.ESP32])
@pytest.mark.parametrize("before", ["", "marauder"])
def test_a_flippers_firmware_set_without_a_persons_word_raises_no_line(
        ports, board_type, before):
    # The app's own guess, as the retired desktop window makes one from a port's USB identity.
    dm, port = _live(ports, before, board_type)
    try:
        dm.set_firmware("COM7", "flipper")
        assert port.changes == [] and port.dtr is False
        assert dm.get_connection("COM7").line_ending == "\r"
    finally:
        dm.close_connection("COM7")


def test_a_port_with_a_flippers_usb_identity_opens_low_until_it_is_set_a_flipper(ports):
    dm, port = _live(ports, "", BoardType.FLIPPER_ZERO)
    try:
        assert port.at_open == {"dtr": False, "rts": False}
        dm.set_firmware("COM7", "flipper", forced=True)
        assert port.changes == [("dtr", True)]
    finally:
        dm.close_connection("COM7")


def test_a_firmware_a_person_sets_lowers_the_line_on_a_flippers_usb_identity(ports):
    # The Flipper's USB-UART bridge has the Flipper's identity, with an ESP32 wired behind it.
    dm, port = _live(ports, "flipper", BoardType.FLIPPER_ZERO, forced=True)
    try:
        dm.set_firmware("COM7", "marauder", forced=True)
        assert port.at_open["dtr"] is True and port.changes == [("dtr", False)]
        dm.set_firmware("COM7", "", forced=True)
        assert port.changes == [("dtr", False)]
    finally:
        dm.close_connection("COM7")


def test_a_firmware_set_with_no_live_connection_moves_nothing(ports):
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware="marauder"))
    assert dm.set_firmware("COM7", "flipper", forced=True) is True
    assert ports == {}
    dm.open_connection("COM7")
    dm.close_connection("COM7")
    closed = ports["COM7"]
    dm.set_firmware("COM7", "marauder", forced=True)
    assert closed.at_open["dtr"] is True and closed.changes == []


def test_a_port_that_refuses_the_line_still_takes_the_firmware(monkeypatch, caplog):
    from tests.test_serial_dtr import RefusingSerial

    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: RefusingSerial())
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware="marauder"))
    dm.open_connection("COM7")
    changed = []
    dm.on_device_changed(changed.append)
    try:
        with caplog.at_level("WARNING", logger="src.core.serial_handler"):
            assert dm.set_firmware("COM7", "flipper", forced=True) is True
        assert dm.get_device("COM7").firmware == "flipper"
        assert changed == [dm.get_device("COM7")]
        assert "Could not set DTR on COM7" in caplog.text
    finally:
        dm.close_connection("COM7")


@pytest.mark.parametrize("report, requested, expected", [
    (True, True, "accepted"),
    (False, True, "rejected"),
    (True, False, "rejected"),
    (False, False, "unreadable"),
])
def test_line_result_separates_host_report_from_request(report, requested, expected):
    class Adapter:
        dtr_taken = report

    assert _line_driver_result(Adapter(), requested) == expected


def test_unreadable_line_report_is_not_board_proof():
    class Adapter:
        @property
        def dtr_taken(self):
            raise OSError("unavailable")

    assert _line_driver_result(Adapter(), True) == "unreadable"


def test_firmware_choice_records_request_driver_and_unverified_board(ports):
    dm, _ = _live(ports, "marauder", forced=True)
    transition = {}
    try:
        assert dm.set_firmware("COM7", "flipper", forced=True, transition=transition)
        assert transition == {"from": "marauder", "to": "flipper",
                              "line_request": "high", "line_driver": "accepted",
                              "line_board": "unverified"}
    finally:
        dm.close_connection("COM7")


class HeldBoard:
    """Block writes and record their order relative to DTR changes."""

    def __init__(self, port, baud=115200, line_ending="\n", dtr=False):
        self.port, self.line_ending, self.dtr = port, line_ending, dtr
        self.is_connected = False
        self.events: list = []
        self.writing = threading.Event()
        self.release = threading.Event()
        self.state_callbacks = []

    def on_line(self, cb):
        pass

    def on_state_change(self, cb):
        self.state_callbacks.append(cb)

    def remove_state_callback(self, cb):
        self.state_callbacks.remove(cb)

    def connect(self):
        self.is_connected = True

    def disconnect(self):
        self.is_connected = False
        for cb in list(self.state_callbacks):
            cb(False)

    def write(self, text):
        self.dtr_at_write = self.dtr_taken
        self.events.append("write starts")
        self.writing.set()
        self.release.wait()
        self.events.append("write ends")

    def set_dtr(self, value):
        self.events.append(("dtr", value))

    @property
    def dtr_taken(self):
        return self.dtr


class WatchedLock:
    """Signal when a thread tries to acquire the port lock."""

    def __init__(self, lock, thread, asked: threading.Event):
        self._lock, self._thread, self._asked = lock, thread, asked

    def acquire(self, *args, **kwargs):
        if threading.current_thread() is self._thread:
            self._asked.set()
        return self._lock.acquire(*args, **kwargs)

    def release(self):
        self._lock.release()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_exc):
        self.release()


class NotTaken:
    """Fail one thread's attempt to acquire the write lock."""

    def __init__(self, lock, thread):
        self._lock, self._thread = lock, thread

    def acquire(self, *args, **kwargs):
        if threading.current_thread() is self._thread:
            raise AssertionError("a person's firmware choice asked for the port's write lock")
        return self._lock.acquire(*args, **kwargs)

    def release(self):
        self._lock.release()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_exc):
        self.release()


def _setter(monkeypatch):
    """Simulate a manual firmware change from Marauder to Flipper while the worker fails to
    acquire the write lock.
    """
    monkeypatch.setattr(dm_module, "SerialConnection", HeldBoard)
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware="marauder"))
    board = dm.open_connection("COM7")
    done, failed = threading.Event(), []

    def make_it_a_flipper():
        try:
            dm.set_firmware("COM7", "flipper", forced=True)
        except AssertionError as failure:
            failed.append(str(failure))
        finally:
            done.set()

    setter = threading.Thread(target=make_it_a_flipper, daemon=True)
    wire = dm._wires["COM7"]
    wire.lock = NotTaken(wire.lock, setter)
    return dm, board, setter, done, failed


def test_a_firmware_set_during_a_write_leaves_the_write_to_the_connection(monkeypatch):
    # The serial connection sets the line under the lock its writes are made under, so on a
    # real port it moves once the write in flight has gone (test_serial_dtr.py).
    dm, board, setter, done, failed = _setter(monkeypatch)
    writer = threading.Thread(
        target=dm.send_text, args=("COM7", "scanap"), kwargs={"origin": Origin.PERSON},
        daemon=True)
    try:
        writer.start()
        assert board.writing.wait(60)
        setter.start()
        assert done.wait(60)
        assert failed == []
        assert board.events == ["write starts", ("dtr", True)]
    finally:
        board.release.set()
        writer.join(60)
        setter.join(60)
        dm.close_connection("COM7")


def test_the_line_moves_at_once_during_a_run_of_lines(monkeypatch):
    dm, board, setter, done, failed = _setter(monkeypatch)
    board.release.set()
    with dm.hold("COM7", dm.bind("COM7")):
        dm.send_text("COM7", "scanap", origin=Origin.PERSON)
        setter.start()
        assert done.wait(60)
        dm.send_text("COM7", "stopscan", origin=Origin.PERSON)
    setter.join(60)
    assert failed == []
    assert board.events == ["write starts", "write ends", ("dtr", True),
                            "write starts", "write ends"]
    dm.close_connection("COM7")


class Opening:
    """Pause opening the port and record DTR and line ending changes."""

    def __init__(self):
        self.line_ending, self.dtr, self.is_connected = "\n", False, False
        self.connecting = threading.Event()
        self.release = threading.Event()
        self.state_callbacks = []

    def build(self, port, baud=115200, line_ending="\n", dtr=False):
        self.port, self.line_ending, self.dtr = port, line_ending, dtr
        return self

    def on_line(self, cb):
        pass

    def on_state_change(self, cb):
        self.state_callbacks.append(cb)

    def remove_state_callback(self, cb):
        self.state_callbacks.remove(cb)

    def connect(self):
        self.connecting.set()
        self.release.wait()
        self.is_connected = True

    def disconnect(self):
        self.is_connected = False
        for cb in list(self.state_callbacks):
            cb(False)

    def set_dtr(self, value):
        self.dtr = value


@pytest.mark.parametrize("before, board_type, after", [
    ("marauder", BoardType.ESP32, "flipper"),
    ("flipper", BoardType.UNKNOWN, "marauder"),
    ("flipper", BoardType.FLIPPER_ZERO, ""),
])
def test_a_firmware_set_while_the_port_opens_is_applied_once_it_is_open(
        monkeypatch, before, board_type, after):
    board = Opening()
    monkeypatch.setattr(dm_module, "SerialConnection", board.build)
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware=before, firmware_forced=True,
                         board_type=board_type))
    opener = threading.Thread(target=dm.open_connection, args=("COM7",), daemon=True)
    opener.start()
    try:
        assert board.connecting.wait(60)
        dm.set_firmware("COM7", after, forced=True)
    finally:
        board.release.set()
        opener.join(60)
    assert board.dtr is (after == "flipper")
    assert board.line_ending == ("\r" if after == "flipper" else "\n")
    dm.close_connection("COM7")


def test_a_persons_word_given_while_the_port_opens_is_applied_once_it_is_open(monkeypatch):
    # The firmware stays the Flipper's: only who chose it changes.
    board = Opening()
    monkeypatch.setattr(dm_module, "SerialConnection", board.build)
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware="flipper", board_type=BoardType.FLIPPER_ZERO))
    opener = threading.Thread(target=dm.open_connection, args=("COM7",), daemon=True)
    opener.start()
    try:
        assert board.connecting.wait(60)
        dm.set_firmware("COM7", "flipper", forced=True)
    finally:
        board.release.set()
        opener.join(60)
    assert board.dtr is True
    dm.close_connection("COM7")


class HeldAtTheLock(WatchedLock):
    """Pause one thread as it tries to acquire the port lock."""

    def __init__(self, lock, thread, asked: threading.Event, go: threading.Event):
        super().__init__(lock, thread, asked)
        self._go = go

    def acquire(self, *args, **kwargs):
        if threading.current_thread() is self._thread:
            self._asked.set()
            self._go.wait()
        return self._lock.acquire(*args, **kwargs)


def test_of_two_firmwares_set_at_once_the_last_one_set_decides_the_line(monkeypatch):
    monkeypatch.setattr(dm_module, "SerialConnection", HeldBoard)
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", board_type=BoardType.ESP32))
    board = dm.open_connection("COM7")
    asked, go = threading.Event(), threading.Event()
    choice_asked = threading.Event()
    first = threading.Thread(target=dm.set_firmware, args=("COM7", "flipper"),
                             kwargs={"forced": True}, daemon=True)
    second = threading.Thread(target=dm.set_firmware, args=("COM7", "marauder"),
                              kwargs={"forced": True}, daemon=True)
    wire = dm._wires["COM7"]
    wire.line_lock = HeldAtTheLock(wire.line_lock, first, asked, go)
    wire.lock = NotTaken(wire.lock, threading.current_thread())
    dm._firmware_locks["COM7"] = WatchedLock(dm._firmware_locks["COM7"], second, choice_asked)
    first.start()
    try:
        # The second waits for the first to set its line before taking the choice.
        assert asked.wait(60)
        second.start()
        assert choice_asked.wait(60)
        assert dm.get_device("COM7").firmware == "flipper"
    finally:
        go.set()
        first.join(60)
        second.join(60)
    assert not first.is_alive() and not second.is_alive()
    assert dm.get_device("COM7").firmware == "marauder"
    assert board.events[-1] == ("dtr", False) and board.line_ending == "\n"
    wire.lock = wire.lock._lock
    dm.close_connection("COM7")


def test_a_firmware_that_did_not_change_takes_no_lock_and_tells_nothing(monkeypatch):
    monkeypatch.setattr(dm_module, "SerialConnection", HeldBoard)
    dm = DeviceManager()
    dm.add_device(Device(port="COM7", firmware="marauder", firmware_forced=True))
    board = dm.open_connection("COM7")
    asked = threading.Event()
    wire = dm._wires["COM7"]
    wire.line_lock = WatchedLock(wire.line_lock, threading.current_thread(), asked)
    told = []
    dm.on_device_changed(told.append)
    assert dm.set_firmware("COM7", "marauder", forced=True) is True
    assert not asked.is_set() and told == [] and board.events == []
    dm.close_connection("COM7")


def test_who_chose_the_firmware_alone_is_told_and_moves_the_line_on_a_persons_word(ports):
    dm, port = _live(ports, "flipper")
    told = []
    dm.on_device_changed(told.append)
    try:
        dm.set_firmware("COM7", "flipper", forced=True)
        assert told == [dm.get_device("COM7")] and port.changes == [("dtr", True)]
    finally:
        dm.close_connection("COM7")


def test_a_cyd_opens_with_both_lines_low(ports):
    # A CYD panel's port as a scan lists it: the CH340 bridge on the board.
    info = ListPortInfo("COM5", skip_link_detection=True)
    info.vid, info.pid = 0x1A86, 0x7523
    info.description = "USB-SERIAL CH340 (COM5)"
    dm = DeviceManager()
    for firmware in FIRMWARES:
        if firmware == "flipper":
            continue
        device = Device(port="COM5", firmware=firmware, board_type=_guess_board_type(info))
        assert _opened(dm, ports, device) == {"dtr": False, "rts": False}, firmware
