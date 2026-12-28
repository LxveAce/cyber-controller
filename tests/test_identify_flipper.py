"""A Flipper and its USB-UART bridge share a USB identity. The CLI starts with DTR high and reads a
line on CR. Only a complete unknown-command reply containing the fresh random word can
distinguish it from a name printed by a nearby device. In bridge mode DTR can pull an attached
ESP32's boot pin, so Identify lowers it again before returning if the word goes unanswered. No
real port opens here.
"""
from __future__ import annotations

import logging
import re
import threading

import pytest

from src.core import device_manager as dm_module
from src.core import handshake, serial_handler
from src.core.action_resolver import send_held
from src.core.cross_comm import EventBus, TargetPool
from src.core.deadman_auth import GateWatch
from src.core.device_manager import (
    CTRL_C,
    FLIPPER_LINE_LOW,
    GATE_SETTLE_SECONDS,
    DeviceManager,
    NotIdentified,
    Origin,
    PortState,
    SendRefused,
)
from src.core.handshake import probe_device
from src.core.target_ingest import TargetIngestor
from src.models.device import BoardType, Device, Protocol
from src.protocols import flipper
from src.protocols.flipper import answers, new_word
from tests.test_device_manager_dtr import WatchedLock
from tests.test_port_identity import FROM_RADIO, Board
from tests.test_serial_dtr import RecordingSerial

HIGH_ACCEPTED = "DTR requested high; host adapter result: accepted; board pin state: unverified."
LOW_UNREADABLE = "DTR requested low; host adapter result: unreadable; board pin state: unverified."
LOW_REJECTED = "DTR requested low; host adapter result: rejected; board pin state: unverified."
SILENT = ("This port has a Flipper Zero's USB identity, but its command line did not answer. It "
          "may be in USB-UART bridge mode, or in use by qFlipper.")
SILENT_AFTER_AN_ANSWER = (
    "This Flipper Zero answered earlier on this connection, but its command line did not answer "
    "now. It may be busy with a command, in USB-UART bridge mode, or in use by another program. "
    "The app treats it as an unknown board again and has set its DTR line low, so a command it "
    "was running may have ended. It takes lines from the app again once it answers Identify, or "
    "once you mark it as a Flipper Zero. " + LOW_UNREADABLE)
SILENT_DTR_STILL_HIGH = (
    SILENT + " The app asked the port to set its DTR line low, but the port reports its last "
    "accepted DTR setting as high. A command may still be running. " + LOW_REJECTED)
OVERTAKEN = "Another identify of this port started after this one and took its place."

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
ORANGE, WHITE, GREEN, RED, RESET = (
    "\x1b[38;2;255;130;0m", "\x1b[97m", "\x1b[32m", "\x1b[31m", "\x1b[0m")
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

# What the command line prints for a line that is no command, around the name it was given.
# From 1.3.0-rc on (lib/toolbox/cli/shell/cli_shell.c), official and the three forks, in red.
FROM_1_3 = RED + "could not find command `{}`, try `help`" + RESET
# Momentum and RogueMaster, when a command's name is near the line.
NEAR = (RED + "could not find command `{}`, did you mean `help`? Use `help` to list all "
        "available commands" + RESET)
# Up to 1.2.0 (applications/services/cli/cli.c). The bell goes out at once, while the sentence
# waits in the thread's output for the line end of the prompt that follows.
UP_TO_1_2 = "\x07`{}` command not found, use `help` or `?` to list all available commands"

PROMPT = "\r\n>: "
HELP = ("Available commands:\r\n" + GREEN + "%-30s%-30s%-30s\r\n" % ("?", "bt", "device_info")
        + RESET + "\r\nFind out more: https://docs.flipper.net/zero/development/cli")

WORD = "qzxwvkjqzxwvkjqzxwvk"


class Recorder(RecordingSerial):
    """Notes in ``events``, in order, every line set on the open port and every write."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list = []
        self._out = bytearray()
        self._ready = threading.Condition()
        # The reader asks for more bytes only after every listener has seen the last batch.
        self._read_out = True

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
            self._read_out = False
            self._ready.notify_all()

    def wait_read_out(self) -> bool:
        with self._ready:
            return self._ready.wait_for(lambda: self._read_out, 60)

    @property
    def in_waiting(self) -> int:
        return len(self._out)

    def read(self, size: int) -> bytes:
        with self._ready:
            if not self._out:
                self._read_out = True
                self._ready.notify_all()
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
    """A real Flipper takes at least 33 ms to start and buffers input until after the prompt. This
    fake emits the welcome and prompt on the first write with DTR high. Only CR ends a command.
    """

    def __init__(self, motd: str = MOTD_FROM_1_3, sentence: str = FROM_1_3) -> None:
        super().__init__()
        self.motd, self.sentence = motd, sentence
        self.cli = False
        self.starting = False
        self.typed = ""
        # Set once its answer to a word has been read off the port, and so reached every
        # listener of the connection.
        self.answered = threading.Event()
        self._said = False

    def line_set(self, line: str, value: bool) -> None:
        if line == "dtr" and value != self.cli:
            self.cli = self.starting = value

    def answer(self, payload: bytes) -> None:
        if not self.cli:
            return
        if self.starting:
            self.starting = False
            self.print(self.motd + PROMPT)
        for char in payload.decode():
            if char == "\r":
                typed, self.typed = self.typed, ""
                said = HELP if typed == "help" else self.sentence.format(typed)
                self.print("\r\n" + said + PROMPT)
                self._said = self._said or typed != "help"
            elif " " <= char < "\x7f":
                self.typed += char
                self.print(char)

    def read(self, size: int) -> bytes:
        if self._said and not self._out:
            self.answered.set()
        return super().read(size)


def no_waiting_past(monkeypatch, answered: threading.Event) -> None:
    """A wait already in progress may finish after every listener gets the reply. A second wait
    means the probe missed it.
    """
    sleep, probing = handshake.time.sleep, threading.current_thread()
    after = []

    def pause(seconds):
        if threading.current_thread() is probing and answered.is_set():
            after.append(seconds)
            assert len(after) < 2, "the probe waited on after its answer came"
        return sleep(seconds)

    monkeypatch.setattr(handshake.time, "sleep", pause)


class SilentPort(Recorder):
    """A port with a Flipper's USB identity that answers nothing: its USB-UART bridge with no
    board answering behind it, or a command line that qFlipper holds."""


class RefusingHigh(SilentPort):
    def _set(self, line: str, value: bool) -> None:
        if self.is_open and line == "dtr" and value:
            raise OSError("the port refused high DTR")
        super()._set(line, value)


class Printing(Recorder):
    """A board that prints *text* each time a line is written to it, as a board behind a
    Flipper's USB-UART bridge prints the names it hears while it scans."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text

    def answer(self, payload: bytes) -> None:
        self.print(self.text)


# A name or portal entry can contain a line ending, so the reader may see it as a whole line.
FROM_THE_AIR = {
    "the prompt's marker at the end of a scan's row":
        "RSSI: -40 Ch: 6 BSSID: 11:22:33:44:55:66 ESSID: >: \r\n",
    "the prompt's marker inside a scan's row":
        "RSSI: -40 Ch: 6 ESSID: >: x BSSID: 11:22:33:44:55:66\r\n",
    "the welcome as a whole line between two line ends": "\r\n" + WELCOME + "\r\n",
    "the welcome with a line before it": "u: x\n" + WELCOME + "\n",
    "the welcome in colour with lines before it": "-62 AP\r\nu: x\r\n" + WHITE + WELCOME + "\r\n",
    "the echo of a typed help": ">: help\r\n",
    "a Bluetooth name": "BT: Name: Flipper Zero | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55\r\n",
    "the welcome after a signal's strength": "-62 " + WELCOME + "\r\n",
    "the welcome with more after it": WELCOME + " (BLE)\r\n",
    "the sentence for a word guessed": "\r\n" + FROM_1_3.format("abcdefghijklmnopqrst") + "\r\n",
    "the older sentence for a word guessed":
        "\r\n" + UP_TO_1_2.format("abcdefghijklmnopqrst") + "\r\n",
    "the sentence for help": "\r\n" + FROM_1_3.format("help") + "\r\n",
}


@pytest.mark.parametrize("sentence", [FROM_1_3, NEAR, UP_TO_1_2],
                         ids=["from 1.3", "a command near it", "up to 1.2.0"])
def test_the_answer_as_each_firmware_prints_it(sentence):
    assert answers(WORD)(sentence.format(WORD))


@pytest.mark.parametrize("line", [
    "",
    WORD,
    ">: " + WORD,
    FROM_1_3.format(WORD.upper()),
    FROM_1_3.format(WORD + "x"),
    FROM_1_3.format(WORD[:-1]),
    FROM_1_3.format("abcdefghijklmnopqrst"),
    UP_TO_1_2.format("abcdefghijklmnopqrst"),
    UP_TO_1_2.format(WORD)[1:],
    "ESSID: " + FROM_1_3.format(WORD),
    FROM_1_3.format(WORD) + " (BLE)",
    " " + UP_TO_1_2.format(WORD),
    UP_TO_1_2.format(WORD) + "\x07",
    (RED + "could not find command `{}`, try `?`" + RESET).format(WORD),
    (RED + "could not find command `{}`, did you mean `a`b`? Use `help` to list all available "
     "commands" + RESET).format(WORD),
    "`{}` command not found, use `help` or `!` to list all available commands".format(WORD),
    WHITE + WELCOME,
    FROM_1_3.format(WORD).replace("try `help`", "try `anything at all`"),
    FROM_1_3.format(WORD) + "\x1b[ESSID: xm",
    NEAR.format(WORD).replace("to list all available commands", "to list them"),
    "\x07`{}` command not found, use `help` or `!` to list all available commands".format(WORD),
    UP_TO_1_2.format(WORD).replace("to list all available commands", "to list them"),
    "\x1b[ESSID: xm" + FROM_1_3.format(WORD),
])
def test_no_other_line_is_the_answer(line):
    assert not answers(WORD)(line)


def test_a_word_is_twenty_small_letters_and_new_each_time():
    words = {new_word() for _ in range(3)}
    assert len(words) == 3
    assert all(re.fullmatch("[a-z]{20}", word) for word in words)


def test_a_word_comes_from_the_systems_own_source_of_randomness(monkeypatch):
    class System:
        @staticmethod
        def choice(letters):
            assert letters == "abcdefghijklmnopqrstuvwxyz"
            return "q"

    monkeypatch.setattr(flipper, "secrets", System)
    assert new_word() == "q" * 20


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


class Clock:
    """The probe's clock, handed in: its time moves only by the pauses the probe takes."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def answer_after_pauses(monkeypatch, conn: Lines, count: int) -> None:
    """Deliver the reply on the specified pause. Any further pause means the probe missed it."""
    pauses = []

    class Answering(Clock):
        def sleep(self, seconds):
            assert len(pauses) < count, "the probe waited on after the answer came"
            pauses.append(seconds)
            if len(pauses) == count:
                conn.emit(FROM_1_3.format(WORD))
            super().sleep(seconds)

    monkeypatch.setattr(handshake, "time", Answering())


def ask_as_a_flipper(conn: Lines, admitted=lambda put: put()):
    return probe_device(conn, Device(port="COM7"), admitted=admitted, timeout=60,
                        expect=("flipper", WORD, answers(WORD)))


def test_the_probe_sends_the_word_alone_and_waits_for_its_answer(monkeypatch):
    conn = Lines()
    answer_after_pauses(monkeypatch, conn, 3)
    result = ask_as_a_flipper(conn)
    assert result.identified and result.firmware == "flipper"
    assert conn.wire == [WORD]


def test_an_answer_from_before_the_question_does_not_end_the_wait(monkeypatch):
    conn = Lines()
    answer_after_pauses(monkeypatch, conn, 2)

    def admitted(put):
        conn.emit(FROM_1_3.format(WORD))  # printed before this question was asked
        return put()

    result = ask_as_a_flipper(conn, admitted)
    assert result.identified
    assert result.lines.count(FROM_1_3.format(WORD)) == 2


def test_the_answer_is_kept_as_no_banner(monkeypatch):
    conn = Lines()
    answer_after_pauses(monkeypatch, conn, 1)
    result = ask_as_a_flipper(conn)
    assert result.identified and result.banner == ""


def test_an_answer_from_before_the_question_proves_nothing(monkeypatch):
    monkeypatch.setattr(handshake, "time", Clock())
    conn = Lines()

    def admitted(put):
        conn.emit(FROM_1_3.format(WORD))  # printed before this question was asked
        return put()

    result = probe_device(conn, Device(port="COM7"), admitted=admitted, timeout=1,
                          expect=("flipper", WORD, answers(WORD)))
    assert not result.identified and result.firmware == ""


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


class Quiet(Clock):
    """The probe's clock, handed in: it moves on only once all *port* printed has reached every
    listener of the connection."""

    def __init__(self, port: Recorder) -> None:
        super().__init__()
        self.port = port

    def sleep(self, seconds: float) -> None:
        assert self.port.wait_read_out(), "what the board printed was never read"
        super().sleep(seconds)


def plug(monkeypatch, port: Recorder, firmware: str = "",
         board_type: BoardType = BoardType.FLIPPER_ZERO, word: str = WORD,
         setting: bool = False):
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    monkeypatch.setattr(handshake, "time", Quiet(port))
    if isinstance(port, FlipperPort):
        no_waiting_past(monkeypatch, port.answered)
    dm = DeviceManager(identify_on_connect=lambda: setting, probe_word=lambda: word)
    dm.add_device(Device(port="COM7", firmware=firmware, board_type=board_type))
    conn = dm.open_connection("COM7")
    held_once(dm)
    return dm, conn


class HeldOnce:
    """Fail on recursive acquisition instead of letting the test deadlock."""

    def __init__(self, lock) -> None:
        self._lock, self._holder = lock, None

    def acquire(self, *args, **kwargs):
        assert self._holder is not threading.current_thread(), (
            "the line lock was asked for by the thread that holds it")
        taken = self._lock.acquire(*args, **kwargs)
        if taken:
            self._holder = threading.current_thread()
        return taken

    def release(self):
        self._holder = None
        self._lock.release()

    def locked(self):
        return self._lock.locked()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_exc):
        self.release()


def held_once(dm: DeviceManager) -> None:
    wire = dm._wires["COM7"]
    wire.line_lock = HeldOnce(wire.line_lock)


@pytest.fixture
def unplug():
    opened: list[DeviceManager] = []
    yield opened.append
    for dm in opened:
        dm.close_connection("COM7")


@pytest.mark.parametrize("motd, sentence", [
    (MOTD_FROM_1_3, FROM_1_3), (MOTD_FROM_1_3, NEAR), (MOTD_1_2_0, UP_TO_1_2)],
    ids=["from 1.3", "a command near it", "1.2.0"])
def test_a_flipper_that_answers_the_word_is_identified_and_keeps_dtr_high(
        monkeypatch, unplug, motd, sentence):
    port = FlipperPort(motd, sentence)
    dm, conn = plug(monkeypatch, port)
    unplug(dm)
    assert port.at_open == {"dtr": False, "rts": False}

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0)

    assert result.identified and result.firmware == "flipper" and result.note == HIGH_ACCEPTED
    assert dm.get_device("COM7").firmware == "flipper"
    assert port.events[:2] == [("dtr", True), ("write", WORD.encode() + b"\r")]
    assert port.changes == [("dtr", True)]
    assert conn.line_ending == "\r"


def test_a_flipper_whose_welcome_went_by_is_known_by_its_answer(monkeypatch, unplug):
    port = FlipperPort(motd="")
    dm, _conn = plug(monkeypatch, port)
    unplug(dm)
    result = dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0)
    assert result.identified and port.dtr is True


def test_a_flipper_takes_its_line_end_from_then_on(monkeypatch, unplug):
    port = FlipperPort()
    dm, _conn = plug(monkeypatch, port)
    unplug(dm)
    dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0)
    dm.send_text("COM7", "device_info", origin=Origin.PERSON)
    assert port.written() == WORD.encode() + b"\rdevice_info\r"


def test_each_probe_sends_a_word_of_its_own(monkeypatch, unplug):
    port = SilentPort()
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    monkeypatch.setattr(handshake, "time", Quiet(port))
    dm = DeviceManager(identify_on_connect=lambda: False)
    unplug(dm)
    dm.add_device(Device(port="COM7", board_type=BoardType.FLIPPER_ZERO))
    dm.open_connection("COM7")
    for _ in range(2):
        dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)
    first, second = (event[1] for event in port.events if event[0] == "write")
    assert re.fullmatch(b"[a-z]{20}\r", first) and re.fullmatch(b"[a-z]{20}\r", second)
    assert first != second


def test_a_port_that_answers_nothing_has_dtr_low_again_when_identify_answers(
        monkeypatch, unplug):
    port = SilentPort()
    dm, conn = plug(monkeypatch, port)
    unplug(dm)

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert not result.identified and result.note == SILENT + " " + LOW_UNREADABLE
    assert port.events == [("dtr", True), ("write", WORD.encode() + b"\r"), ("dtr", False)]
    assert port.dtr is False and port.rts is False
    assert dm.get_device("COM7").firmware == ""
    assert conn.line_ending == "\n"


class Bridging(FlipperPort):
    """A Flipper that answers until it is put in USB-UART bridge mode on the same connection.
    Then its command line is closed, and an ESP32 wired to it answers nothing."""

    bridge = False

    def answer(self, payload: bytes) -> None:
        if not self.bridge:
            super().answer(payload)


def test_a_flipper_that_answered_and_then_does_not_is_unknown_again_with_its_line_low(
        monkeypatch, unplug):
    port = Bridging()
    dm, _conn = plug(monkeypatch, port)
    unplug(dm)
    assert dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0).identified
    port.bridge = True

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert port.changes == [("dtr", True), ("dtr", False)] and port.dtr is False
    assert dm.port_state("COM7") is PortState.UNKNOWN
    assert not result.identified and result.note == SILENT_AFTER_AN_ANSWER


def test_a_refused_high_set_does_not_report_a_fall(monkeypatch, unplug):
    port = RefusingHigh()
    dm, conn = plug(monkeypatch, port)
    unplug(dm)
    conn.set_dtr(True)
    assert conn.dtr and not conn.dtr_taken

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert not result.identified and result.note == SILENT + " " + LOW_UNREADABLE
    assert dm.port_state("COM7") is PortState.UNKNOWN
    assert not port.dtr and not conn.dtr_taken


def test_a_stand_in_without_accepted_line_state_proves_no_fall(monkeypatch, unplug):
    def build(port, baud=115200, line_ending="\n", dtr=False):
        board = Board(port, baud, line_ending)
        board.dtr = dtr
        return board

    monkeypatch.setattr(dm_module, "SerialConnection", build)
    monkeypatch.setattr(handshake, "time", Clock())
    dm = DeviceManager(identify_on_connect=lambda: False, probe_word=lambda: WORD)
    dm.add_device(Device(port="COM7", board_type=BoardType.FLIPPER_ZERO))
    board = dm.open_connection("COM7")
    unplug(dm)
    board.set_dtr(True)

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert not result.identified and result.note == SILENT + " " + LOW_UNREADABLE
    assert dm.port_state("COM7") is PortState.UNKNOWN


FORGED_AIR_ANSWER = FROM_1_3.format("abcdefghijklmnopqrst")


@pytest.mark.parametrize("name", [
    "AP: " + FORGED_AIR_ANSWER
    + " BSSID: DE:AD:BE:EF:00:11 Ch: 6 RSSI: -42\r\n",
    FORGED_AIR_ANSWER + "\r\nAP: lab\r\n",
    "AP: lab\r\n" + FORGED_AIR_ANSWER + "\r\nAP: next\r\n",
    "AP: lab\r\n" + FORGED_AIR_ANSWER + "\r\n",
], ids=["inside a row", "whole line first", "whole line middle", "whole line last"])
def test_a_name_read_by_the_ingestor_does_not_prove_dtr_fell(monkeypatch, unplug, name):
    class RefusingHighPrinting(Printing):
        def _set(self, line: str, value: bool) -> None:
            if self.is_open and line == "dtr" and value:
                raise OSError("the port refused high DTR")
            super()._set(line, value)

    class Parser:
        protocol_name = "marauder"

        def __init__(self):
            self.lines = []

        def parse_line(self, line):
            self.lines.append(line)
            return None

    port = RefusingHighPrinting(name)
    dm, conn = plug(monkeypatch, port)
    unplug(dm)
    parser = Parser()
    ingestor = TargetIngestor(TargetPool(EventBus()))
    ingestor.attach(conn, parser)
    conn.set_dtr(True)

    try:
        result = dm.identify("COM7", origin=Origin.PERSON, timeout=0.2, settle=0)
        assert lines_of(name) <= set(parser.lines)
        assert not result.identified and result.note == SILENT + " " + LOW_UNREADABLE
        assert dm.port_state("COM7") is PortState.UNKNOWN and not conn.dtr_taken
    finally:
        ingestor.close()


def test_a_refused_low_set_does_not_report_a_fall(monkeypatch, unplug):
    class RefusingLow(Bridging):
        refuse_low = False

        def _set(self, line: str, value: bool) -> None:
            if self.is_open and line == "dtr" and not value and self.refuse_low:
                raise OSError("the port refused low DTR")
            super()._set(line, value)

    port = RefusingLow()
    dm, conn = plug(monkeypatch, port)
    unplug(dm)
    assert dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0).identified
    assert conn.dtr_taken
    port.bridge = port.refuse_low = True

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert not result.identified and result.note == SILENT_DTR_STILL_HIGH
    assert dm.port_state("COM7") is PortState.UNKNOWN
    assert port.dtr and conn.dtr_taken


def test_a_firmware_that_holds_no_line_set_after_a_flippers_answer_lowers_it(
        monkeypatch, unplug):
    # The app's own guess of a firmware, as the desktop window makes one for a board it detects.
    port = FlipperPort()
    dm, _conn = plug(monkeypatch, port)
    unplug(dm)
    assert dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0).identified

    dm.set_firmware("COM7", "marauder")

    assert port.changes == [("dtr", True), ("dtr", False)] and port.dtr is False


def lines_of(text: str) -> set[str]:
    return {line for line in re.split(r"[\r\n]+", text) if line}


@pytest.mark.parametrize("text", FROM_THE_AIR.values(), ids=FROM_THE_AIR.keys())
def test_what_a_board_prints_from_the_air_does_not_make_a_flippers_port_a_flipper(
        monkeypatch, unplug, text):
    port = Printing(text)
    dm, conn = plug(monkeypatch, port)
    unplug(dm)

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0.2, settle=0)

    assert lines_of(text) <= set(result.lines)
    assert not result.identified and result.note == SILENT + " " + LOW_UNREADABLE
    assert dm.get_device("COM7").firmware == ""
    assert port.events == [("dtr", True), ("write", WORD.encode() + b"\r"), ("dtr", False)]
    assert port.dtr is False and port.rts is False


@pytest.mark.parametrize("board_type", [BoardType.ESP32, BoardType.UNKNOWN],
                         ids=["ESP32", "unknown"])
@pytest.mark.parametrize("text", FROM_THE_AIR.values(), ids=FROM_THE_AIR.keys())
def test_what_a_board_prints_from_the_air_names_no_flipper_on_another_port(
        monkeypatch, unplug, text, board_type):
    port = Printing(text)
    dm, _conn = plug(monkeypatch, port, board_type=board_type)
    unplug(dm)

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0.2, settle=0)

    assert lines_of(text) <= set(result.lines)
    assert result.firmware != "flipper" and dm.get_device("COM7").firmware != "flipper"
    assert ("dtr", True) not in port.events
    assert port.dtr is False and port.rts is False


@pytest.mark.parametrize("board_type", [BoardType.FLIPPER_ZERO, BoardType.UNKNOWN],
                         ids=["a Flipper's identity", "another"])
def test_a_board_a_person_marked_a_flipper_is_asked_the_word(monkeypatch, unplug, board_type):
    port = FlipperPort()
    dm, _conn = plug(monkeypatch, port, board_type=board_type)
    unplug(dm)
    dm.set_firmware("COM7", "flipper", forced=True)

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0)

    assert result.identified and dm.port_state("COM7") is PortState.IDENTIFIED
    assert port.events[:2] == [("dtr", True), ("write", WORD.encode() + b"\r")]
    assert port.dtr is True


@pytest.mark.parametrize("board_type, note", [
    (BoardType.FLIPPER_ZERO, SILENT + " " + HIGH_ACCEPTED),
    (BoardType.UNKNOWN, HIGH_ACCEPTED),
], ids=["a Flipper's identity", "another"])
def test_a_board_a_person_marked_a_flipper_keeps_dtr_high_when_it_is_silent(
        monkeypatch, unplug, board_type, note):
    port = SilentPort()
    dm, _conn = plug(monkeypatch, port, board_type=board_type)
    unplug(dm)
    dm.set_firmware("COM7", "flipper", forced=True)

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert not result.identified and result.note == note
    assert port.changes == [("dtr", True)] and port.dtr is True


class Opened:
    """Record the initial DTR level on each open. Only the Flipper answers the word. Its bridge
    stays silent.
    """

    def __init__(self, *kinds: str) -> None:
        self.kinds = list(kinds)
        self.boards: list[Board] = []
        self.built_with: list[bool] = []
        self.answered = threading.Event()

    def __call__(self, port, baud=115200, line_ending="\n", dtr=False):
        said = [FROM_1_3.format(WORD)] if self.kinds.pop(0) == "flipper" else []
        answered = self.answered

        class Answering(Board):
            @property
            def dtr_taken(self):
                return self.is_connected and self.dtr

            def write(self, text):
                self.dtr_at_write = self.dtr_taken
                super().write(text)
                if self.answers.get(text):
                    answered.set()

        board = Answering(port, baud, line_ending, answers={WORD: said})
        board.dtr = dtr
        self.boards.append(board)
        self.built_with.append(dtr)
        return board


def lose(board: Board) -> None:
    """The serial link of *board* dropped, and the device stays in the list."""
    board.is_connected = False
    for cb in list(board._states):
        cb("error")


def opened_twice(monkeypatch, opened: Opened, forced: bool = False):
    """Reopen the port after losing a link on which the Flipper answered."""
    monkeypatch.setattr(dm_module, "SerialConnection", opened)
    monkeypatch.setattr(handshake, "time", Clock())
    no_waiting_past(monkeypatch, opened.answered)
    dm = DeviceManager(identify_on_connect=lambda: False, probe_word=lambda: WORD)
    dm.add_device(Device(port="COM7", board_type=BoardType.FLIPPER_ZERO))
    dm.open_connection("COM7")
    if forced:
        dm.set_firmware("COM7", "flipper", forced=True)
    assert dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0).identified
    assert opened.boards[0].dtr is True and dm.get_device("COM7").firmware == "flipper"
    lose(opened.boards[0])
    dm.open_connection("COM7")
    return dm


def test_a_flipper_a_probe_named_opens_low_on_the_next_connection(monkeypatch):
    # The same port can by then be the Flipper's bridge, with another board behind it.
    opened = Opened("flipper", "bridge")
    dm = opened_twice(monkeypatch, opened)

    assert opened.built_with == [False, False]
    assert opened.boards[1].wire == []
    assert dm.port_state("COM7") is PortState.UNKNOWN


def test_its_line_goes_high_again_when_it_answers_on_that_connection(monkeypatch):
    opened = Opened("flipper", "flipper")
    dm = opened_twice(monkeypatch, opened)

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0)

    assert result.identified and opened.boards[1].wire == [WORD]
    assert opened.boards[1].dtr is True
    assert dm.port_state("COM7") is PortState.IDENTIFIED


def test_its_bridge_on_the_next_connection_is_asked_and_left_low(monkeypatch):
    opened = Opened("flipper", "bridge")
    dm = opened_twice(monkeypatch, opened)

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert not result.identified and result.note == SILENT + " " + LOW_UNREADABLE
    assert opened.boards[1].wire == [WORD] and opened.boards[1].dtr is False
    assert dm.get_device("COM7").firmware == "flipper"


def test_a_board_a_person_marked_a_flipper_opens_high_on_the_next_connection(monkeypatch):
    opened = Opened("flipper", "flipper")
    opened_twice(monkeypatch, opened, forced=True)
    assert opened.built_with == [False, True]


def test_an_answer_holds_only_for_the_link_it_came_on(monkeypatch):
    # Even the same connection object can reconnect to a Flipper in bridge mode.
    opened = Opened("flipper")
    monkeypatch.setattr(dm_module, "SerialConnection", opened)
    monkeypatch.setattr(handshake, "time", Clock())
    no_waiting_past(monkeypatch, opened.answered)
    dm = DeviceManager(identify_on_connect=lambda: False, probe_word=lambda: WORD)
    dm.add_device(Device(port="COM7", board_type=BoardType.FLIPPER_ZERO))
    dm.open_connection("COM7")
    assert dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0).identified
    board = opened.boards[0]
    board.answers = {}
    board.relink()
    assert board.dtr is True

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert not result.identified and result.note == SILENT_AFTER_AN_ANSWER
    assert board.dtr is False


def answered_then_relinked(monkeypatch, setting: bool = False):
    """Reuse the connection object after a link loss. Only the first link answers Identify."""
    opened = Opened("flipper")
    monkeypatch.setattr(dm_module, "SerialConnection", opened)
    monkeypatch.setattr(handshake, "time", Clock())
    no_waiting_past(monkeypatch, opened.answered)
    dm = DeviceManager(identify_on_connect=lambda: setting, probe_word=lambda: WORD)
    dm.add_device(Device(port="COM7", board_type=BoardType.FLIPPER_ZERO))
    dm.open_connection("COM7")
    assert dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0).identified
    board = opened.boards[0]
    board.answers = {}
    board.relink()
    return dm, board


def test_a_mark_taken_back_after_the_link_came_back_lowers_the_line(monkeypatch):
    # The answer came on the link before; only the person's mark held the line since.
    dm, board = answered_then_relinked(monkeypatch)
    dm.set_firmware("COM7", "flipper", forced=True)

    dm.set_firmware("COM7", "flipper", forced=False)

    assert board.dtr is False


def test_identify_on_connect_asks_a_flipper_again_once_its_link_came_back(monkeypatch):
    # The port can be the Flipper's USB-UART bridge by now: its earlier answer proves nothing.
    dm, board = answered_then_relinked(monkeypatch, setting=True)

    result = dm.identify("COM7", origin=Origin.IDENTIFY_ON_CONNECT, timeout=0, settle=0)

    assert board.wire == [WORD, WORD]
    assert not result.identified and board.dtr is False


def test_identify_on_connect_asks_a_node_behind_a_flipper_that_answered(monkeypatch):
    # A node link rides the port of a Flipper that answered: the node is another board.
    opened = Opened("flipper")
    monkeypatch.setattr(dm_module, "SerialConnection", opened)
    monkeypatch.setattr(handshake, "time", Clock())
    no_waiting_past(monkeypatch, opened.answered)
    dm = DeviceManager(identify_on_connect=lambda: True, probe_word=lambda: WORD)
    dm.add_device(Device(port="COM7", board_type=BoardType.FLIPPER_ZERO))
    dm.open_connection("COM7")
    assert dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0).identified
    node = Board(port="NODE1", answers={"help": []})
    node.gateway_port = "COM7"
    node.connect()
    dm.attach_connection(Device(port="NODE1"), node)

    dm.identify("NODE1", origin=Origin.IDENTIFY_ON_CONNECT, timeout=0, settle=0)

    assert node.wire == ["help"]


class NotWaitedFor:
    """Fail if the probe tries to reacquire the write lock while a run holds it after the write."""

    def __init__(self, lock, asking: threading.Thread, sent: threading.Event,
                 said: str = "the probe's end waited for the run that holds the port") -> None:
        self._lock, self._asking, self._sent, self._said = lock, asking, sent, said

    def acquire(self, *args, **kwargs):
        if threading.current_thread() is self._asking and self._sent.is_set():
            raise AssertionError(self._said)
        return self._lock.acquire(*args, **kwargs)

    def release(self):
        self._lock.release()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_exc):
        self.release()


def test_the_line_falls_when_the_probe_ends_whatever_run_took_the_port(monkeypatch, unplug):
    sent, run_holds, let_go = threading.Event(), threading.Event(), threading.Event()
    asking = threading.current_thread()

    class Bridge(SilentPort):
        def answer(self, payload):
            sent.set()
            runner.start()  # a person's macro takes the port as the probe's line goes out

    port = Bridge()
    dm, _conn = plug(monkeypatch, port)
    unplug(dm)

    def run():
        with dm.hold("COM7", dm.bind("COM7")):
            run_holds.set()
            let_go.wait(60)

    runner = threading.Thread(target=run, daemon=True)
    wire = dm._wires["COM7"]
    lock = wire.lock
    wire.lock = NotWaitedFor(lock, asking, sent)

    class RunHolds(Clock):
        def sleep(self, seconds):
            # The probe's wait goes on once the run holds the port.
            assert run_holds.wait(60)
            super().sleep(seconds)

    monkeypatch.setattr(handshake, "time", RunHolds())
    try:
        result = dm.identify("COM7", origin=Origin.PERSON, timeout=1, settle=0)
        assert not let_go.is_set() and run_holds.is_set()
        assert not result.identified and result.note == SILENT + " " + LOW_UNREADABLE
        assert port.events[-1] == ("dtr", False) and port.dtr is False
    finally:
        let_go.set()
        runner.join(60)
        wire.lock = lock


WORD_B = "mnbvcxzlkjhgfdsapoiu"


class LateFlipper(FlipperPort):
    """Delay the second reply until answer_late. Lowering DTR closes the CLI and discards any
    unread word.
    """

    def __init__(self) -> None:
        super().__init__()
        self.second_sent = threading.Event()
        self.pending: list[bytes] = []
        self._pending_lock = threading.Lock()

    def line_set(self, line: str, value: bool) -> None:
        super().line_set(line, value)
        if line == "dtr" and not value:
            with self._pending_lock:
                self.pending.clear()

    def answer(self, payload: bytes) -> None:
        if not payload.startswith(WORD_B.encode()):
            return super().answer(payload)
        with self._pending_lock:
            self.pending.append(payload)
        self.second_sent.set()

    def answer_late(self) -> None:
        with self._pending_lock:
            waiting, self.pending = self.pending, []
        for payload in waiting:
            super().answer(payload)


def test_a_probe_that_no_longer_counts_leaves_the_line_to_the_newer_one(monkeypatch, unplug):
    later, abort = threading.Event(), threading.Event()
    port = LateFlipper()
    words = iter([WORD, WORD_B])
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False, probe_word=lambda: next(words))
    unplug(dm)
    dm.add_device(Device(port="COM7", board_type=BoardType.FLIPPER_ZERO))
    conn = dm.open_connection("COM7")
    second = {}

    def ask_again():
        second["result"] = dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0)

    newer = threading.Thread(target=ask_again, daemon=True)

    def on_line(line):
        # The first probe's answer comes, and before the first probe sees it a second identify
        # of the port starts and its word goes out.
        if line == FROM_1_3.format(WORD):
            newer.start()
            assert port.second_sent.wait(60)

    conn.on_line(on_line)

    class Later(Quiet):
        def sleep(self, seconds):
            # The Flipper reads the second word once the first identify has answered.
            if threading.current_thread() is newer:
                assert later.wait(60)
                if abort.is_set():
                    raise RuntimeError("the test failed; the second probe stops waiting")
                port.answer_late()
            super().sleep(seconds)

    monkeypatch.setattr(handshake, "time", Later(port))
    try:
        first = dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0)
        assert first.stale
        assert ("dtr", False) not in port.events and port.dtr is True
    except BaseException:
        abort.set()
        raise
    finally:
        later.set()
        newer.join(60)
    assert second["result"].identified and second["result"].note == HIGH_ACCEPTED
    assert port.dtr is True and port.events.count(("dtr", True)) == 1


def test_an_older_probes_end_lowers_the_line_under_an_identify_that_waits_behind_a_run(
        monkeypatch, unplug):
    # The older probe asks a port that does not answer. As it waits, a person's run takes the
    # port, and a second identify starts and waits behind the run to write its word.
    port = SilentPort()
    words = iter([WORD, WORD_B])
    monkeypatch.setattr(serial_handler.serial, "Serial", lambda *a, **k: port)
    dm = DeviceManager(identify_on_connect=lambda: False, probe_word=lambda: next(words))
    unplug(dm)
    dm.add_device(Device(port="COM7", board_type=BoardType.FLIPPER_ZERO))
    dm.open_connection("COM7")
    run_holds, let_go, behind = threading.Event(), threading.Event(), threading.Event()

    def run():
        with dm.hold("COM7", dm.bind("COM7")):
            run_holds.set()
            let_go.wait(60)

    runner = threading.Thread(target=run, daemon=True)
    newer = threading.Thread(target=dm.identify, args=("COM7",), daemon=True,
                             kwargs={"origin": Origin.PERSON, "timeout": 1, "settle": 0})
    wire = dm._wires["COM7"]
    wire.lock = WatchedLock(wire.lock, newer, behind)
    asking = threading.current_thread()

    class Meanwhile(Clock):
        def sleep(self, seconds):
            if threading.current_thread() is asking and not runner.is_alive():
                runner.start()
                assert run_holds.wait(60)
                newer.start()
                assert behind.wait(60)
            super().sleep(seconds)

    monkeypatch.setattr(handshake, "time", Meanwhile())
    try:
        result = dm.identify("COM7", origin=Origin.PERSON, timeout=1, settle=0)
        assert result.stale and not let_go.is_set()
        assert port.events == [("dtr", True), ("write", WORD.encode() + b"\r"), ("dtr", False)]
    finally:
        let_go.set()
        runner.join(60)
        newer.join(60)
        wire.lock = wire.lock._lock
    # The newer identify raises the line again in its own write.
    assert port.events[3:] == [
        ("dtr", True), ("write", WORD_B.encode() + b"\r"), ("dtr", False)]


class Ending(Board):
    """Record each line ending. Only CR completes a command. The callbacks let another probe
    intervene between changing the ending and writing a line.
    """

    def __init__(self, port, baud=115200, line_ending="\n", dtr=False):
        self.went: list[tuple[str, str]] = []
        self.answering: set[str] = set()
        self.on_end = lambda value: None
        self.before = lambda text: None
        super().__init__(port, baud, line_ending)
        self.dtr = dtr

    @property
    def dtr_taken(self):
        return self.is_connected and self.dtr

    @property
    def line_ending(self) -> str:
        return self._end

    @line_ending.setter
    def line_ending(self, value: str) -> None:
        self._end = value
        self.on_end(value)

    def write(self, text):
        self.before(text)
        self.dtr_at_write = self.dtr_taken
        self.went.append((text, self._end))
        super().write(text)
        if self._end == "\r" and text in self.answering:
            self.emit(FROM_1_3.format(text))


def test_an_older_probes_end_leaves_the_line_end_to_the_newer_one(monkeypatch):
    built = []

    def build(port, baud=115200, line_ending="\n", dtr=False):
        built.append(Ending(port, baud, line_ending, dtr))
        return built[-1]

    monkeypatch.setattr(dm_module, "SerialConnection", build)
    words = iter([WORD, WORD_B])
    dm = DeviceManager(identify_on_connect=lambda: False, probe_word=lambda: next(words))
    dm.add_device(Device(port="COM7", board_type=BoardType.FLIPPER_ZERO))
    dm.open_connection("COM7")
    port = built[0]
    port.answering.add(WORD_B)
    asking = threading.current_thread()
    end_set, first_done = threading.Event(), threading.Event()
    second = {}

    def ask_again():
        second["result"] = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    newer = threading.Thread(target=ask_again, daemon=True)

    def before(text):
        # The second probe has set the Flipper's line end, and its word is about to go out.
        if threading.current_thread() is newer:
            end_set.set()
            first_done.wait(60)

    port.before = before
    pauses = []

    class Meanwhile(Clock):
        def sleep(self, seconds):
            if threading.current_thread() is asking:
                assert not pauses, "the first probe waited on after its answer came"
                pauses.append(seconds)
                newer.start()
                assert end_set.wait(60)
                port.emit(FROM_1_3.format(WORD))  # the first probe's answer comes now
            super().sleep(seconds)

    monkeypatch.setattr(handshake, "time", Meanwhile())
    try:
        first = dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0)
    finally:
        first_done.set()
        newer.join(60)
    assert first.stale
    assert port.went == [(WORD, "\r"), (WORD_B, "\r")]
    assert second["result"].identified and port.dtr is True


class Noted(Board):
    """Silent port with a Flipper USB identity. Record DTR changes and writes in order, with hooks
    for line changes and new listeners.
    """

    def __init__(self, port, baud=115200, line_ending="\n", dtr=False):
        super().__init__(port, baud, line_ending)
        self.dtr = dtr
        self.events: list = []
        self.on_set = lambda value: None
        self.on_listen = lambda: None

    @property
    def dtr_taken(self):
        return self.is_connected and self.dtr

    def on_line(self, cb):
        super().on_line(cb)
        self.on_listen()

    def set_dtr(self, value):
        self.on_set(value)
        self.events.append(("dtr", value))
        self.dtr = value

    def write(self, text):
        self.dtr_at_write = self.dtr_taken
        self.events.append(("write", text))
        super().write(text)


def plug_noted(monkeypatch, probe_word=lambda: WORD,
               board_type: BoardType = BoardType.FLIPPER_ZERO) -> tuple[DeviceManager, Noted]:
    built: list[Noted] = []

    def build(port, baud=115200, line_ending="\n", dtr=False):
        built.append(Noted(port, baud, line_ending, dtr))
        return built[-1]

    monkeypatch.setattr(dm_module, "SerialConnection", build)
    monkeypatch.setattr(handshake, "time", Clock())
    dm = DeviceManager(identify_on_connect=lambda: False, probe_word=probe_word)
    dm.add_device(Device(port="COM7", board_type=board_type))
    dm.open_connection("COM7")
    held_once(dm)
    return dm, built[0]


class Waited:
    """Signal when the other thread blocks on the port's line lock."""

    def __init__(self, lock, other: list, told: threading.Event) -> None:
        self._lock, self._other, self._told = lock, other, told

    def acquire(self, *args, **kwargs):
        if self._other and threading.current_thread() is self._other[0] and self._lock.locked():
            self._told.set()
        return self._lock.acquire(*args, **kwargs)

    def release(self):
        self._lock.release()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_exc):
        self.release()


def newer_identify(dm: DeviceManager, done: threading.Event) -> threading.Thread:
    def ask():
        try:
            dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)
        finally:
            done.set()

    return threading.Thread(target=ask, daemon=True)


@pytest.mark.parametrize("board_type, newer_wrote", [
    (BoardType.FLIPPER_ZERO, [("dtr", True), ("write", WORD), ("dtr", False)]),
    (BoardType.ESP32, [("write", "help")]),
], ids=["a Flipper's identity", "ESP32"])
def test_a_probe_a_newer_identify_overtook_before_its_write_writes_nothing(
        monkeypatch, board_type, newer_wrote):
    # Only an admitted probe can take the port's turn before this write. See
    # test_identify_refused_cancels_nothing.py.
    dm, port = plug_noted(monkeypatch, board_type=board_type)
    asking, done = threading.current_thread(), threading.Event()
    other = newer_identify(dm, done)

    def on_listen():
        if threading.current_thread() is asking and not done.is_set():
            other.start()
            other.join(60)

    port.on_listen = on_listen

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert done.is_set() and result.stale and result.sent == 0
    assert result.note == OVERTAKEN
    assert port.events == newer_wrote
    assert port.line_ending == "\n"


def test_a_newer_probe_raises_the_line_after_an_older_ones_end_has_set_it(monkeypatch):
    # The board did not answer the older probe. As its end lowers the line, another identify
    # raises it for its own word: that comes after the fall, not before it.
    words = iter([WORD, WORD_B])
    dm, port = plug_noted(monkeypatch, lambda: next(words))
    asking, told = threading.current_thread(), threading.Event()
    other: list[threading.Thread] = []

    def ask_again():
        dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    def on_set(value):
        if threading.current_thread() is asking and not value and not other:
            other.append(threading.Thread(target=ask_again, daemon=True))
            other[0].start()
            assert told.wait(60)

    port.on_set = on_set
    wire = dm._wires["COM7"]
    lock = wire.line_lock
    wire.line_lock = Waited(lock, other, told)
    try:
        dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)
    finally:
        told.set()
        for thread in other:
            thread.join(60)
        wire.line_lock = lock
    assert port.events == [("dtr", True), ("write", WORD), ("dtr", False),
                           ("dtr", True), ("write", WORD_B), ("dtr", False)]


class Before:
    """The port's line lock. The first time the thread *asking* asks for it once *sent* is set,
    *meanwhile* runs first."""

    def __init__(self, lock, asking: threading.Thread, sent, meanwhile) -> None:
        self._lock, self._asking, self._sent, self._meanwhile = lock, asking, sent, meanwhile
        self._ran = False

    def acquire(self, *args, **kwargs):
        if threading.current_thread() is self._asking and self._sent() and not self._ran:
            self._ran = True
            self._meanwhile()
        return self._lock.acquire(*args, **kwargs)

    def release(self):
        self._lock.release()

    def locked(self):
        return self._lock.locked()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_exc):
        self.release()


def test_a_probes_end_leaves_the_line_to_a_newer_one_that_raised_it_meanwhile(monkeypatch):
    # A newer probe raised DTR during cleanup. It now owns both DTR and the line ending.
    words = iter([WORD, WORD_B])
    dm, port = plug_noted(monkeypatch, lambda: next(words))
    asking = threading.current_thread()
    newer_wrote, first_done = threading.Event(), threading.Event()

    def ask_again():
        dm.identify("COM7", origin=Origin.PERSON, timeout=1, settle=0)

    newer = threading.Thread(target=ask_again, daemon=True)

    def meanwhile():
        newer.start()
        assert newer_wrote.wait(60)

    port.on_write = lambda: port.wire[-1] == WORD_B and newer_wrote.set()

    class Waiting(Clock):
        def sleep(self, seconds):
            # The newer probe waits for its answer until the older one has ended.
            if threading.current_thread() is newer:
                assert first_done.wait(60)
            super().sleep(seconds)

    monkeypatch.setattr(handshake, "time", Waiting())
    wire = dm._wires["COM7"]
    lock = wire.line_lock
    wire.line_lock = Before(lock, asking, lambda: WORD in port.wire, meanwhile)
    try:
        dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)
        seen = (port.dtr, port.line_ending)
    finally:
        first_done.set()
        if newer.is_alive():
            newer.join(60)
        wire.line_lock = lock
    assert seen == (True, "\r")
    assert port.events == [("dtr", True), ("write", WORD),
                           ("dtr", True), ("write", WORD_B), ("dtr", False)]


def test_one_ports_line_waits_for_no_other_ports(monkeypatch):
    built: list[Noted] = []

    def build(port, baud=115200, line_ending="\n", dtr=False):
        built.append(Noted(port, baud, line_ending, dtr))
        return built[-1]

    monkeypatch.setattr(dm_module, "SerialConnection", build)
    dm = DeviceManager(identify_on_connect=lambda: False)
    for name in ("COM7", "COM8"):
        dm.add_device(Device(port=name))
        dm.open_connection(name)
    first, second = built
    other = threading.Thread(target=dm.set_firmware, args=("COM8", "flipper"),
                             kwargs={"forced": True}, daemon=True)
    # Set when COM8's line is set, or when the other thread finds COM8's line lock held.
    either, got = threading.Event(), []
    wire = dm._wires["COM8"]
    lock = wire.line_lock
    wire.line_lock = Waited(lock, [other], either)
    second.on_set = lambda value: (got.append(value), either.set())

    def on_set(value):
        # While COM7's line is being set, a person marks the board on COM8 a Flipper.
        other.start()
        assert either.wait(60)
        assert got == [True], "COM8's line waited for COM7's"

    first.on_set = on_set
    try:
        dm.set_firmware("COM7", "flipper", forced=True)
    finally:
        either.set()
        if other.is_alive():
            other.join(60)
        wire.line_lock = lock
    assert first.dtr is True and second.dtr is True


@pytest.mark.parametrize("wait_for_report", [True, False], ids=["after-report", "racing"])
def test_a_board_marked_a_flipper_as_identify_ends_keeps_its_line_high(
        monkeypatch, wait_for_report):
    # In the race the queued change can win as soon as Identify releases the line lock.
    reported = threading.Event()
    dm, port = plug_noted(monkeypatch)
    asking, told = threading.current_thread(), threading.Event()
    other: list[threading.Thread] = []

    def mark():
        try:
            dm.set_firmware("COM7", "flipper", forced=True)
        finally:
            told.set()

    def on_set(value):
        if threading.current_thread() is not asking:
            if wait_for_report:
                assert reported.wait(60)
        elif not value and not other:
            other.append(threading.Thread(target=mark, daemon=True))
            other[0].start()
            assert told.wait(60)

    port.on_set = on_set
    wire = dm._wires["COM7"]
    lock = wire.line_lock
    wire.line_lock = Waited(lock, other, told)
    try:
        result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)
    finally:
        reported.set()
        told.set()
        for thread in other:
            thread.join(60)
        wire.line_lock = lock
    assert not result.identified
    if wait_for_report:
        assert result.note == SILENT + " " + LOW_UNREADABLE
    else:
        assert result.note in (SILENT + " " + LOW_UNREADABLE, SILENT_DTR_STILL_HIGH)
    assert len(other) == 1 and not other[0].is_alive()
    assert port.events[-1] == ("dtr", True) and port.dtr is True


def test_a_persons_word_during_identifys_wait_moves_the_line_at_once(monkeypatch):
    # The person knows an ESP32 is behind the Flipper's USB-UART bridge, and marks it so while
    # identify waits for a Flipper's answer.
    dm, port = plug_noted(monkeypatch)
    asking, seen = threading.current_thread(), []

    class Marked(Clock):
        def sleep(self, seconds):
            if threading.current_thread() is asking and not seen:
                person = threading.Thread(target=dm.set_firmware, args=("COM7", "marauder"),
                                          kwargs={"forced": True}, daemon=True)
                person.start()
                person.join(60)
                seen.append((port.dtr, port.line_ending))
            super().sleep(seconds)

    monkeypatch.setattr(handshake, "time", Marked())

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=1, settle=0)

    assert seen == [(False, "\n")]
    assert result.stale and result.note == ""
    # The probe the person overtook leaves the line alone at its end.
    assert port.events == [("dtr", True), ("write", WORD), ("dtr", False)]
    assert port.line_ending == "\n"


def test_a_persons_word_moves_the_line_at_once_while_a_run_holds_the_port(monkeypatch):
    # As identify waits for a Flipper's answer, a person's macro takes the port, and the person
    # marks the board a Marauder.
    dm, port = plug_noted(monkeypatch)
    asking, seen, failed = threading.current_thread(), [], []
    run_holds, let_go, always = threading.Event(), threading.Event(), threading.Event()
    always.set()

    def run():
        with dm.hold("COM7", dm.bind("COM7")):
            run_holds.set()
            let_go.wait(60)

    def mark():
        try:
            dm.set_firmware("COM7", "marauder", forced=True)
        except AssertionError as failure:
            failed.append(str(failure))

    runner = threading.Thread(target=run, daemon=True)
    person = threading.Thread(target=mark, daemon=True)
    wire = dm._wires["COM7"]
    lock = wire.lock
    wire.lock = NotWaitedFor(lock, person, always, "the person's word waited for the run")

    class Marked(Clock):
        def sleep(self, seconds):
            if threading.current_thread() is asking and not seen:
                runner.start()
                assert run_holds.wait(60)
                person.start()
                person.join(60)
                seen.append((port.dtr, port.line_ending))
            super().sleep(seconds)

    monkeypatch.setattr(handshake, "time", Marked())
    try:
        result = dm.identify("COM7", origin=Origin.PERSON, timeout=1, settle=0)
        assert not let_go.is_set()
    finally:
        let_go.set()
        runner.join(60)
        wire.lock = lock
    assert failed == []
    assert seen == [(False, "\n")]
    assert result.stale
    assert port.events == [("dtr", True), ("write", WORD), ("dtr", False)]


def test_a_probe_sets_a_flippers_line_end_with_its_line(monkeypatch):
    # Setting the line ending after releasing the lock could undo the user's choice.
    built: list[Ending] = []

    def build(port, baud=115200, line_ending="\n", dtr=False):
        built.append(Ending(port, baud, line_ending, dtr))
        return built[-1]

    monkeypatch.setattr(dm_module, "SerialConnection", build)
    monkeypatch.setattr(handshake, "time", Clock())
    dm = DeviceManager(identify_on_connect=lambda: False, probe_word=lambda: WORD)
    dm.add_device(Device(port="COM7", board_type=BoardType.FLIPPER_ZERO))
    dm.open_connection("COM7")
    port, wire = built[0], dm._wires["COM7"]
    held = []
    port.on_end = lambda value: held.append((value, wire.line_lock.locked()))

    dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert held == [("\r", True), ("\n", True)]


@pytest.mark.parametrize("gateway", [False, True],
                         ids=["on its own", "behind a port the app opened"])
def test_a_link_the_app_did_not_open_is_asked_as_before_when_marked_a_flipper(
        monkeypatch, gateway):
    # A node behind a gateway has no DTR line of its own and must leave the gateway's line alone.
    opened = Opened("bridge")
    monkeypatch.setattr(dm_module, "SerialConnection", opened)
    monkeypatch.setattr(handshake, "time", Clock())
    dm = DeviceManager(identify_on_connect=lambda: False, probe_word=lambda: WORD)
    board = Board(port="NODE1", answers={"help": []})
    if gateway:
        dm.add_device(Device(port="COM7"))
        dm.open_connection("COM7")
        board.gateway_port = "COM7"
    board.connect()
    dm.attach_connection(Device(port="NODE1", firmware="flipper", firmware_forced=True), board)

    result = dm.identify("NODE1", origin=Origin.PERSON, timeout=0, settle=0)

    assert board.wire == ["help"] and not hasattr(board, "dtr")
    assert result.note == ""
    assert [opened_board.dtr for opened_board in opened.boards] == [False] * gateway


def test_the_word_is_written_to_the_board_and_nowhere_else(monkeypatch, unplug, caplog):
    port = FlipperPort()
    dm, _conn = plug(monkeypatch, port)
    unplug(dm)
    told = []
    dm.on_device_changed(lambda dev: told.append(repr(dev)))

    with caplog.at_level(logging.DEBUG):
        result = dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0)

    assert result.identified
    assert WORD.encode() in port.written()
    assert WORD not in caplog.text
    assert WORD not in result.banner + result.note + repr(dm.get_device("COM7")) + "".join(told)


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


def plug_noting(monkeypatch, board: Noting, firmware: str = "",
                board_type: BoardType = BoardType.FLIPPER_ZERO) -> DeviceManager:
    def build(port, baud=115200, line_ending="\n", dtr=False):
        board.line_ending = line_ending
        return board

    monkeypatch.setattr(dm_module, "SerialConnection", build)
    monkeypatch.setattr(handshake, "time", Clock())
    dm = DeviceManager(identify_on_connect=lambda: False, probe_word=lambda: WORD)
    dm.add_device(Device(port="COM7", firmware=firmware, board_type=board_type))
    dm.open_connection("COM7")
    return dm


def test_another_firmware_identify_names_is_no_flippers_answer(monkeypatch):
    # The app takes the board for a Flipper later by itself: nothing has answered as one.
    board = Noting(MARAUDER_HELP)
    dm = plug_noting(monkeypatch, board, board_type=BoardType.ESP32)
    assert dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0).identified

    dm.set_firmware("COM7", "flipper")

    assert True not in board.lines_set


def test_a_firmware_identify_names_is_told_when_nothing_else_about_the_board_changed(
        monkeypatch):
    # A link the app did not open over a serial port of its own, whose health, banner and
    # protocol are already what the probe finds: its firmware is all that changes.
    board = Board(answers={"help": MARAUDER_HELP})
    board.connect()
    monkeypatch.setattr(handshake, "time", Clock())
    dm = DeviceManager(identify_on_connect=lambda: False)
    dm.attach_connection(Device(port="COM7", health="alive", fw_banner=MARAUDER_HELP[0],
                                protocol=Protocol.MARAUDER), board)
    told = []
    dm.on_device_changed(lambda dev: told.append(dev.firmware))

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert result.identified and told == ["marauder"]


def test_a_stream_firmwares_frame_raises_no_line_and_is_no_flippers_answer(monkeypatch):
    # A Meshtastic node behind a Flipper's USB-UART bridge, its firmware set by the app and not
    # by a person. It answers the frame, which is no Flipper's answer.
    dm, port = plug_noted(monkeypatch)
    port._frame = FROM_RADIO
    dm.set_firmware("COM7", "meshtastic")

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert result.identified and result.firmware == "meshtastic"
    assert len(port.frames) == 1 and port.wire == []
    assert ("dtr", True) not in port.events
    dm.set_firmware("COM7", "flipper")
    assert port.dtr is False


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


@pytest.mark.parametrize("board_type, events, note", [
    (BoardType.FLIPPER_ZERO,
     [("dtr", True), ("write", WORD.encode() + b"\r"), ("dtr", False)],
     SILENT + " " + LOW_UNREADABLE),
    (BoardType.ESP32, [("write", b"help\n")], ""),
    (BoardType.UNKNOWN, [("write", b"help\n")], ""),
], ids=["a Flipper's identity", "ESP32", "unknown"])
def test_identify_on_connect_with_the_setting_on_asks_only_a_flippers_port_the_word(
        monkeypatch, unplug, board_type, events, note):
    # A person turned on "Identify boards as soon as they connect". Nothing answers.
    port = SilentPort()
    dm, _conn = plug(monkeypatch, port, board_type=board_type, setting=True)
    unplug(dm)

    result = dm.identify("COM7", origin=Origin.IDENTIFY_ON_CONNECT, timeout=0, settle=0)

    assert port.events == events and port.dtr is False and port.rts is False
    assert not result.identified and result.note == note


@pytest.mark.parametrize("setting, why", [
    (False, "turned off in Settings"), (True, "answered as a Flipper Zero on this connection")],
    ids=["setting off", "setting on"])
def test_identify_on_connect_does_not_ask_a_flipper_that_answered_on_this_connection(
        monkeypatch, unplug, setting, why):
    # The Flipper answered Identify, and is now busy with a command that keeps it from
    # answering. The person presses Connect in a second panel on the port the first one holds.
    port = Bridging()
    dm, _conn = plug(monkeypatch, port, setting=setting)
    unplug(dm)
    assert dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0).identified
    port.bridge = True

    with pytest.raises(SendRefused, match=why):
        dm.identify("COM7", origin=Origin.IDENTIFY_ON_CONNECT, timeout=0, settle=0)

    assert port.written() == WORD.encode() + b"\r"
    assert port.changes == [("dtr", True)] and port.dtr is True
    assert dm.port_state("COM7") is PortState.IDENTIFIED


def test_identify_on_connect_with_the_setting_off_writes_nothing_to_a_board_known_before(
        monkeypatch):
    board = Noting(MARAUDER_HELP)
    dm = plug_noting(monkeypatch, board, board_type=BoardType.ESP32)
    assert dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0).identified
    before = list(board.wire)

    with pytest.raises(SendRefused, match="turned off in Settings"):
        dm.identify("COM7", origin=Origin.IDENTIFY_ON_CONNECT, timeout=0, settle=0)

    assert board.wire == before
    assert dm.port_state("COM7") is PortState.IDENTIFIED


def test_a_probe_that_breaks_after_its_word_leaves_the_line_low(monkeypatch, unplug):
    port = SilentPort()
    dm, _conn = plug(monkeypatch, port)
    unplug(dm)

    def breaks(conn, device, *, admitted, **_kwargs):
        admitted(lambda: conn.write(WORD))
        raise RuntimeError("the probe broke after its word went out")

    monkeypatch.setattr(handshake, "probe_device", breaks)
    with pytest.raises(RuntimeError):
        dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert port.events == [("dtr", True), ("write", WORD.encode() + b"\r"), ("dtr", False)]
    assert dm._wires["COM7"].asker is None


def test_a_gate_that_answers_the_word_leaves_the_port_gated_and_its_line_low(monkeypatch):
    # A board at a Dead Man's Switch gate behind a Flipper's USB-UART bridge takes the word for
    # a wrong password.
    dm, port = plug_noted(monkeypatch)
    port.answers = {WORD: ["suicide-gate: wrong. attempts left: 4"]}

    result = dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0)

    assert result.gated and not result.identified
    assert port.events == [("dtr", True), ("write", WORD), ("dtr", False)]
    assert dm.port_state("COM7") is PortState.GATED


def test_a_probe_that_may_not_write_raises_no_line(monkeypatch, unplug):
    port = FlipperPort()
    dm, _conn = plug(monkeypatch, port)
    unplug(dm)
    with pytest.raises(SendRefused):
        dm.identify("COM7", origin=Origin.AUTOMATIC, timeout=0, settle=0)
    assert port.events == []


def test_ctrl_c_goes_to_a_flipper_as_a_line_does_and_moves_no_dtr_line(monkeypatch, unplug):
    # A keypress follows the same admission and pacing rules as a line. It must leave DTR alone.
    # The fake records gate waits without sleeping.
    paced: list[float] = []
    monkeypatch.setattr(GateWatch, "wait_for_prompt",
                        lambda watch, timeout: paced.append(timeout) or watch.gated)
    port = Bridging()
    dm, conn = plug(monkeypatch, port)
    unplug(dm)

    def run(origin: Origin, *lines: str):
        return send_held(dm, "COM7", dm.bind("COM7"), lines, origin)

    assert dm.identify("COM7", origin=Origin.PERSON, timeout=60, settle=0).identified
    port.events.clear()
    paced.clear()

    assert run(Origin.AUTOMATIC, "help", CTRL_C * 3) == ("sent", 2, "")
    assert port.events == [("write", b"help\r"), ("write", b"\x03\x03\x03")]
    assert paced == [] and port.dtr is True and conn.line_ending == "\r"

    port.bridge = True
    assert dm.identify("COM7", origin=Origin.PERSON, timeout=0, settle=0).note == (
        SILENT_AFTER_AN_ANSWER)
    port.events.clear()
    paced.clear()

    refused = ("refused", 0, str(NotIdentified("COM7")))
    assert run(Origin.AUTOMATIC, CTRL_C) == refused
    assert run(Origin.AUTOMATIC, "help") == refused
    assert port.events == []

    # A person's lines go with the line low, and the run says the line was low.
    assert run(Origin.PERSON, "help", CTRL_C * 2) == (
        "sent", 2, FLIPPER_LINE_LOW.format(port="COM7"))
    assert port.events == [("write", b"help\r"), ("write", b"\x03\x03")]
    assert paced == [GATE_SETTLE_SECONDS] and port.dtr is False
