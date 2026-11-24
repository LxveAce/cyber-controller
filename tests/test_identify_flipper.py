"""Identify asks a port with a Flipper's USB identity as a Flipper, and holds DTR high only on
its answer.

A Flipper's command line starts when DTR goes high and takes a line only on CR. When it starts it
prints a drawing, then the line "Welcome to Flipper Zero Command Line Interface!", after a colour
code from firmware 1.3 on, then its version and the prompt. The Flipper's USB-UART bridge has the
same USB identity: there the command line is closed, nothing answers, and DTR goes on to a pin
that can pull the boot pin of an ESP32 wired to it. So identify raises DTR for its probe and sends
its line with CR, the line stays high once the welcome came, and it is low again before identify
answers when it did not.

``serial.Serial`` is stood in for: no port is opened. The stand-ins print what the firmware's
source prints, the drawing included.
"""
from __future__ import annotations

import threading

import pytest

from src.core import device_manager as dm_module
from src.core import handshake, serial_handler
from src.core.device_manager import DeviceManager, Origin, SendRefused
from src.core.handshake import probe_device
from src.models.device import BoardType, Device, Protocol
from src.protocols.flipper import is_cli_welcome
from tests.test_port_identity import Board
from tests.test_serial_dtr import RecordingSerial

SILENT = ("This port has a Flipper Zero's USB identity, but its command line did not answer. It "
          "may be in USB-UART bridge mode, or in use by qFlipper.")

DRAWING = [
    "              _.-------.._                    -,",
    '          .-"```"--..,,_/ /`-,               -,  \\ ',
    "       .:\"          /:/  /'\\  \\     ,_...,  `. |  |",
    "      /       ,----/:/  /`\\ _\\~`_-\"`     _;",
    "     '      / /`\"\"\"'\\ \\ \\.~`_-'      ,-\"'/ ",
    "    |      | |  0    | | .-'      ,/`  /",
    "   |    ,..\\ \\     ,.-\"`       ,/`    /",
    "  ;    :    `/`\"\"\\`           ,/--==,/-----,",
    "  |    `-...|        -.___-Z:_______J...---;",
    "  :         `                           _-'",
    " _L_  _     ___  ___  ___  ___  ____--\"`___  _     ___",
    "| __|| |   |_ _|| _ \\| _ \\| __|| _ \\   / __|| |   |_ _|",
    "| _| | |__  | | |  _/|  _/| _| |   /  | (__ | |__  | |",
    "|_|  |____||___||_|  |_|  |___||_|_\\   \\___||____||___|",
]
ORANGE, WHITE, GREEN, RESET = "\x1b[38;2;255;130;0m", "\x1b[97m", "\x1b[32m", "\x1b[0m"
WELCOME = "Welcome to Flipper Zero Command Line Interface!"

# cli_main_motd, official firmware from 1.3 on (Unleashed and RogueMaster print the same bytes).
MOTD_FROM_1_3 = (
    ORANGE + "\r\n" + "".join(line + "\r\n" for line in DRAWING)
    + "\r\n" + WHITE + "Welcome to Flipper Zero Command Line Interface!\r\n"
    "Read the manual: https://docs.flipper.net/zero/development/cli\r\n"
    "Run `help` or `?` to list available commands\r\n"
    "\r\n" + RESET
    + "Firmware version: dev 1.5.1 (e459e2d9 built on 20-11-2026)\r\n")

# cli_motd of firmware 1.2.0: no colour codes.
MOTD_1_2_0 = (
    "\r\n" + "".join(line + "\r\n" for line in DRAWING)
    + "\r\nWelcome to Flipper Zero Command Line Interface!\r\n"
    "Read the manual: https://docs.flipper.net/development/cli\r\n"
    "Run `help` or `?` to list available commands\r\n"
    "\r\n"
    "Firmware version: 1.2.0 1.2.0 (5b9b9ccd built on 26-07-2024)\r\n")

PROMPT = "\r\n>: "
HELP = ("Available commands:\r\n" + GREEN + "%-30s%-30s%-30s\r\n" % ("?", "bt", "device_info")
        + RESET + "\r\nFind out more: https://docs.flipper.net/zero/development/cli")


class Recorder(RecordingSerial):
    """Notes in ``events``, in order, every line set on the open port and every write."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list = []
        self._out = bytearray()
        self._ready = threading.Condition()

    def _set(self, line: str, value: bool) -> None:
        super()._set(line, value)
        if self.is_open:
            self.events.append((line, value))
            self.line_set(line, value)

    def line_set(self, line: str, value: bool) -> None:
        pass

    def print(self, text: str) -> None:
        with self._ready:
            self._out += text.encode()
            self._ready.notify_all()

    @property
    def in_waiting(self) -> int:
        return len(self._out)

    def read(self, size: int) -> bytes:
        with self._ready:
            if not self._out:
                self._ready.wait(0.01)
            chunk = bytes(self._out[:size])
            del self._out[:size]
            return chunk

    def write(self, payload: bytes) -> int:
        self.events.append(("write", bytes(payload)))
        self.answer(bytes(payload))
        return len(payload)

    def answer(self, payload: bytes) -> None:
        pass

    def written(self) -> bytes:
        return b"".join(event[1] for event in self.events if event[0] == "write")


class FlipperPort(Recorder):
    """A Flipper's USB serial port. Its command line starts when DTR goes high and prints its
    welcome. A real one takes at least 33 ms to start, so a line written as DTR goes high is
    always read after the welcome: this one prints it with the first write that follows. It
    echoes what is typed and runs a line on CR, passing over LF. It answers ``help``, and any
    other line with its prompt. While DTR is low it prints nothing."""

    def __init__(self, motd: str = MOTD_FROM_1_3) -> None:
        super().__init__()
        self.motd = motd
        self.cli = False
        self.starting = False
        self.typed = ""

    def line_set(self, line: str, value: bool) -> None:
        if line == "dtr":
            self.cli = self.starting = value

    def answer(self, payload: bytes) -> None:
        if not self.cli:
            return
        if self.starting:
            self.starting = False
            self.print(self.motd + PROMPT)
        for char in payload.decode():
            if char == "\r":
                said = HELP if self.typed == "help" else ""
                self.typed = ""
                self.print("\r\n" + said + PROMPT)
            elif " " <= char < "\x7f":
                self.typed += char
                self.print(char)


class SilentPort(Recorder):
    """A port with a Flipper's USB identity that answers nothing: its USB-UART bridge with no
    board answering behind it, or a command line that qFlipper holds."""


# What a board behind a Flipper's USB-UART bridge may print: names with the Flipper's words in
# them, and the prompt marker the app's own check of a Flipper takes anywhere in a line.
NAMES = [
    ">: help",
    "BT: Name: Flipper Zero | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55",
    "-62 " + WELCOME,
    WELCOME + " (BLE)",
]


@pytest.mark.parametrize("line", [WHITE + WELCOME, WELCOME], ids=["from 1.3", "1.2.0"])
def test_the_welcome_as_the_firmware_prints_it(line):
    assert is_cli_welcome(line)


@pytest.mark.parametrize("line", NAMES + [
    "",
    "Welcome to Flipper Zero",
    " " + WELCOME,
    WELCOME.lower(),
    GREEN + "nfc" + RESET + WELCOME,
    "Firmware version: dev 1.5.1 (e459e2d9 built on 20-11-2026)",
])
def test_no_other_line_is_the_welcome(line):
    assert not is_cli_welcome(line)


class Lines:
    """A connection whose write prints the drawing at once, as a Flipper's first lines come."""

    def __init__(self) -> None:
        self.wire: list[str] = []
        self._cbs: list = []

    def on_line(self, cb) -> None:
        self._cbs.append(cb)

    def remove_line_callback(self, cb) -> None:
        self._cbs.remove(cb)

    def emit(self, line: str) -> None:
        for cb in list(self._cbs):
            cb(line)

    def write(self, text: str) -> None:
        self.wire.append(text)
        for line in DRAWING:
            self.emit(line)


def welcome_after_pauses(monkeypatch, conn: Lines, count: int) -> None:
    """Hand the probe its pauses: the welcome comes in the *count*-th. A probe that pauses again
    once it came fails at once, instead of waiting out its time."""
    pauses = []
    sleep, probing = handshake.time.sleep, threading.current_thread()

    def pause(seconds):
        if threading.current_thread() is not probing:
            return sleep(seconds)
        assert len(pauses) < count, "the probe waited on after the welcome came"
        pauses.append(seconds)
        if len(pauses) == count:
            conn.emit(WHITE + WELCOME)

    monkeypatch.setattr(handshake.time, "sleep", pause)


def ask_as_a_flipper(conn: Lines, admitted=lambda put: put()):
    return probe_device(conn, Device(port="COM7"), admitted=admitted, timeout=60,
                        expect=("flipper", is_cli_welcome))


def test_the_probe_waits_for_the_welcome_and_not_for_a_pause_after_the_drawing(monkeypatch):
    conn = Lines()
    welcome_after_pauses(monkeypatch, conn, 3)
    result = ask_as_a_flipper(conn)
    assert result.identified and result.firmware == "flipper"
    assert conn.wire == ["help"]


def test_a_welcome_from_before_the_question_does_not_end_the_wait(monkeypatch):
    conn = Lines()
    welcome_after_pauses(monkeypatch, conn, 2)

    def admitted(put):
        conn.emit(WHITE + WELCOME)  # printed before this question was asked
        return put()

    result = ask_as_a_flipper(conn, admitted)
    assert result.identified
    assert result.lines.count(WHITE + WELCOME) == 2


class Noting(Board):
    """A connection that answers ``help`` with *lines* at once, and notes the DTR line set on it
    and the line end of each write."""

    def __init__(self, lines) -> None:
        super().__init__(answers={"help": lines})
        self.lines_set: list[bool] = []
        self.ends: list[str] = []

    def set_dtr(self, value):
        self.lines_set.append(value)

    def write(self, text):
        self.ends.append(self.line_ending)
        super().write(text)


def plug(monkeypatch, port: Recorder, firmware: str = "",
         board_type: BoardType = BoardType.FLIPPER_ZERO):
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM7", firmware=firmware, board_type=board_type))
    conn = dm.open_connection("COM7")
    return dm, conn


@pytest.fixture
def unplug():
    opened: list[DeviceManager] = []
    yield opened.append
    for dm in opened:
        dm.close_connection("COM7")


@pytest.mark.parametrize("motd", [MOTD_FROM_1_3, MOTD_1_2_0], ids=["from 1.3", "1.2.0"])
def test_a_flipper_that_answers_is_identified_and_keeps_dtr_high(monkeypatch, unplug, motd):
    port = FlipperPort(motd)
    dm, conn = plug(monkeypatch, port)
    unplug(dm)
    assert port.at_open == {"dtr": False, "rts": False}

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0)

    assert result.identified and result.firmware == "flipper" and result.note == ""
    assert dm.get_device("COM7").firmware == "flipper"
    assert port.events[:2] == [("dtr", True), ("write", b"help\r")]
    assert port.changes == [("dtr", True)]
    assert conn.line_ending == "\r"


def test_a_flipper_takes_its_line_end_from_then_on(monkeypatch, unplug):
    port = FlipperPort()
    dm, _conn = plug(monkeypatch, port)
    unplug(dm)
    dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0)
    dm.send_text("COM7", "device_info", origin=Origin.PERSON)
    assert port.written() == b"help\rdevice_info\r"


def test_a_port_that_answers_nothing_has_dtr_low_again_when_identify_answers(
        monkeypatch, unplug):
    port = SilentPort()
    dm, conn = plug(monkeypatch, port)
    unplug(dm)

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert not result.identified and result.note == SILENT
    assert port.events == [("dtr", True), ("write", b"help\r"), ("dtr", False)]
    assert port.dtr is False and port.rts is False
    assert dm.get_device("COM7").firmware == ""
    assert conn.line_ending == "\n"


def plug_noting(monkeypatch, board: Noting, firmware: str = "",
                board_type: BoardType = BoardType.FLIPPER_ZERO) -> DeviceManager:
    def build(port, baud=115200, line_ending="\n", dtr=False):
        board.line_ending = line_ending
        return board

    monkeypatch.setattr(dm_module, "SerialConnection", build)
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.add_device(Device(port="COM7", firmware=firmware, board_type=board_type))
    dm.open_connection("COM7")
    return dm


def test_names_that_hold_the_flippers_words_do_not_make_it_a_flipper(monkeypatch):
    board = Noting(NAMES)
    dm = plug_noting(monkeypatch, board)

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert result.lines == tuple(NAMES)
    assert not result.identified and result.note == SILENT
    assert board.lines_set == [True, False] and board.ends == ["\r"]
    assert dm.get_device("COM7").firmware == ""


MARAUDER_HELP = ["ESP32 Marauder v1.9.1", "  scanall", "  sniffpmkid"]


def test_a_firmware_identify_names_moves_the_line_and_the_line_end(monkeypatch):
    # An ESP32 left marked as a Flipper from an earlier time, not by a person's choice.
    board = Noting(MARAUDER_HELP)
    dm = plug_noting(monkeypatch, board, firmware="flipper", board_type=BoardType.ESP32)
    told = []
    dm.on_device_changed(lambda dev: told.append((dev.firmware, board.lines_set[:],
                                                  board.line_ending)))

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert result.identified and result.firmware == "marauder"
    assert dm.get_device("COM7").firmware == "marauder"
    assert dm.get_device("COM7").firmware_forced is False
    assert board.ends == ["\r", "\r"]
    assert board.lines_set == [False] and board.line_ending == "\n"
    assert told == [("marauder", [False], "\n")]


def test_a_firmware_identify_names_is_told_when_nothing_else_about_the_board_changed(
        monkeypatch):
    # A link the app did not open over a serial port of its own, whose health, banner and
    # protocol are already what the probe finds: its firmware is all that changes.
    board = Board(answers={"help": MARAUDER_HELP})
    board.connect()
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.attach_connection(Device(port="COM7", health="alive", fw_banner=MARAUDER_HELP[0],
                                protocol=Protocol.MARAUDER), board)
    told = []
    dm.on_device_changed(lambda dev: told.append(dev.firmware))

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert result.identified and told == ["marauder"]


def test_a_firmware_set_on_a_flippers_usb_identity_is_asked_as_that_firmware(
        monkeypatch, unplug):
    port = SilentPort()
    dm, _conn = plug(monkeypatch, port, firmware="marauder")
    unplug(dm)
    dm.set_firmware("COM7", "marauder", forced=True)

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert result.note == ""
    assert port.events == [("write", b"help\n")]


def test_another_board_is_asked_as_before(monkeypatch, unplug):
    port = SilentPort()
    dm, _conn = plug(monkeypatch, port, board_type=BoardType.ESP32)
    unplug(dm)

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert result.note == ""
    assert port.events == [("write", b"help\n")]


def test_a_probe_that_may_not_write_raises_no_line(monkeypatch, unplug):
    port = FlipperPort()
    dm, _conn = plug(monkeypatch, port)
    unplug(dm)
    with pytest.raises(SendRefused):
        dm.identify("COM7", origin=Origin.AUTOMATIC, timeout=0, settle=0)
    assert port.events == []


