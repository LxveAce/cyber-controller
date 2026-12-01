"""A Bluetooth survey whose board prints the names of what it hears, through the app's own reader.

``sniffbt`` prints a device's name byte for byte after ``Device: `` (WiFiScan.cpp:1440-1448 of
v1.20.0), with a line end after the row only in a build with a screen (:1455-1469). A name that
holds line ends writes lines of its own, and the app's reader cuts at every run of CR and LF.

Here the board's bytes go through ``SerialConnection``'s reader loop, the real ingestor and
Marauder's parser, and the survey listens through the same observers the app gives it. No port is
opened. A command the survey or a person sends is noted in the parser before the board answers,
as the device manager does it.

What the firmware prints for a stop (CommandLine.cpp:263-270 and 392): the board echoes every
command as ``#`` and the line, and ``stopscan`` prints ``Stopping WiFi tran/recv``. The parser
takes that line as a stop only within eight lines after the echo of a stopscan the app wrote.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core import serial_handler
from src.core.cross_comm import EventBus, TargetPool
from src.core.recon import radio
from src.core.recon.radio import MODES, BoardInfo
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols.marauder import MarauderProtocol
from tests.test_bytes_are_heard import _Reads

PORT = "NO-SUCH-PORT-FOR-A-TEST"
BLUETOOTH_START = b"StartingBluetooth scan. Stop with stopscan"      # CommandLine.cpp:252-255
STOP_LINE = b"Stopping WiFi tran/recv"                               # CommandLine.cpp:392
# The name's first and last bytes are line ends, so that its text stands whole on lines of its own.
FORGED_WHOLE = b"\n#stopscan\n" + STOP_LINE + b"\n"
# The name opens with text of its own and the forged lines follow inside the row.
FORGED_IN_ROW = b"Tracker\n#stopscan\n" + STOP_LINE


class _Devices:
    def __init__(self, device: Device) -> None:
        self._device = device

    def get_device(self, port: str):
        return self._device if port == self._device.port else None


def row(name: bytes, rssi: int = -60, screen: bool = True) -> bytes:
    """A Bluetooth row as ``sniffbt`` prints it. A build with no screen prints no line end."""
    return b"%d Device: " % rssi + name + (b"\r\n" if screen else b"")


class Board:
    """A Marauder board behind the app's reader. What the survey sends is noted in the parser
    before the board answers, as the device manager notes it, and the answer then comes in as
    the bytes the board prints."""

    def __init__(self, monkeypatch) -> None:
        monkeypatch.setattr(serial_handler, "time", SimpleNamespace(monotonic=lambda: 100.0))
        self.sent: list[str] = []
        self.written: list[str] = []
        self.is_connected = True
        self.answers = {
            "sniffbt": b"#sniffbt\r\n" + BLUETOOTH_START + b"\r\n",
            "stopscan": b"#stopscan\r\n" + STOP_LINE + b"\r\n",
        }
        device = Device(port=PORT, firmware="marauder")
        self.conn = SerialConnection(PORT)
        self.ingestor = TargetIngestor(TargetPool(EventBus()), None, _Devices(device))
        self.ingestor.attach(self.conn, MarauderProtocol())
        self.conn._set_state(ConnectionState.CONNECTED)

    def prints(self, raw: bytes) -> None:
        """The board prints *raw*, and the reader reads it."""
        self.conn._serial = _Reads(self.conn, [raw])
        self.conn._stop_event.clear()
        self.conn._reader_loop()

    def console(self, command: str, answer: bytes | None = None) -> None:
        """A person writes *command* from the Console: the app notes it, the board answers."""
        self.written.append(command)
        self.ingestor.note_command_writing(PORT, command)
        self.prints(self.answers[command] if answer is None else answer)

    # What a survey asks of its boards (radio.Boards).
    def list(self) -> list[BoardInfo]:
        return [BoardInfo(PORT, "v1.20.0")]

    def send(self, port: str, command: str) -> None:
        self.sent.append(command)
        self.console(command)

    def connected(self, port: str) -> bool:
        return self.is_connected

    def watch(self, port: str, heard):
        def on_event(event, from_port):
            if from_port == port:
                heard(event.event_type, event.data, event.raw)

        self.ingestor.add_event_observer(on_event)
        return lambda: self.ingestor.remove_event_observer(on_event)


class Survey:
    """One Bluetooth survey. *at* maps a look the survey makes at its stop flag to what the board
    prints then (bytes) or does (a function). The survey is stopped at look *looks*."""

    def __init__(self, board: Board, at: dict, looks: int = 6) -> None:
        self.board, self.at, self.looks, self.asked = board, at, looks, 0
        self.taken: list[tuple[str, dict]] = []
        self.output: list[str] = []
        self.result = radio.run_survey(
            board, BoardInfo(PORT, "v1.20.0"), MODES["bluetooth"], None, take=self._take,
            on_output=self.output.append, should_cancel=self._cancel, poll_s=0,
            on_host=None, on_progress=None)

    def _take(self, event_type: str, data: dict) -> bool:
        self.taken.append((event_type, data))
        return event_type != "info"

    def _cancel(self) -> bool:
        self.asked += 1
        assert self.asked < 1_000, "the survey went on listening and did not end"
        what = self.at.get(self.asked)
        if callable(what):
            what()
        elif what is not None:
            self.board.prints(what)
        return self.asked > self.looks

    def rows(self) -> list[str]:
        return [data["label"] for kind, data in self.taken if kind == "ble_observation"]


def test_the_board_s_own_start_and_stop_are_read_through_the_reader(monkeypatch):
    board = Board(monkeypatch)

    ran = Survey(board, {2: row(b"Tracker")})

    assert board.sent == ["sniffbt", "stopscan"]
    assert (ran.result.state, ran.result.message, ran.result.warnings) == ("done", "", [])
    assert ran.rows() == ["Tracker"]


# The forged lines come at the first look, in the middle of the wait and at the last look before
# the survey's time is up, in a build with a screen (a line end after the row) and in one without.
WHERE = {"first": 1, "middle": 3, "last": 6}
NAMES = {"inside its row": FORGED_IN_ROW, "whole": FORGED_WHOLE}
# With no echo in front of it, a stop line alone is no stop either.
UNASKED = {**NAMES, "the stop line alone": b"\n" + STOP_LINE + b"\n"}


@pytest.mark.parametrize("screen", [True, False], ids=["a screen", "no screen"])
@pytest.mark.parametrize("name", UNASKED.values(), ids=UNASKED.keys())
@pytest.mark.parametrize("look", WHERE.values(), ids=WHERE.keys())
def test_a_name_that_writes_a_stop_with_no_stopscan_of_the_app_s_is_no_stop(
        monkeypatch, look, name, screen):
    board = Board(monkeypatch)

    ran = Survey(board, {look: row(name, screen=screen)})

    assert ran.asked == ran.looks + 1, "the survey ended before its time was up"
    assert board.sent == ["sniffbt", "stopscan"], "the survey sent its own stop at its end"
    assert (ran.result.state, ran.result.message) == ("done", "")
    assert board.written == ["sniffbt", "stopscan"]


@pytest.mark.parametrize("look", [1, 3], ids=["first", "middle"])
def test_a_stop_a_person_wrote_from_the_console_ends_the_survey_with_no_second_stop(
        monkeypatch, look):
    board = Board(monkeypatch)

    ran = Survey(board, {look: lambda: board.console("stopscan")})

    assert ran.asked <= look + 1
    assert board.sent == ["sniffbt"] and board.written == ["sniffbt", "stopscan"]
    assert (ran.result.state, ran.result.message) == ("done", radio.STOPPED_ELSEWHERE)
    assert ran.result.message == (
        "A stopscan was sent to this board from outside this survey, so the survey ended and "
        "sent no stop of its own. If the board is still scanning, send stopscan from the Console.")


@pytest.mark.parametrize("name", NAMES.values(), ids=NAMES.keys())
@pytest.mark.parametrize("look", [1, 3], ids=["first", "middle"])
def test_a_name_can_still_end_a_survey_after_a_stopscan_the_board_never_took(
        monkeypatch, look, name):
    # What a name with line ends can do: the Console's stopscan went to the port and the board
    # never answered it, then a name writes the echo and the stop line. Nothing in those lines
    # tells them from the board's. The survey ends and says only that a stopscan was sent.
    board = Board(monkeypatch)

    ran = Survey(board, {look: lambda: board.console("stopscan", answer=row(name))})

    assert board.sent == ["sniffbt"]
    assert (ran.result.state, ran.result.message) == ("done", radio.STOPPED_ELSEWHERE)


@pytest.mark.parametrize("answer", [None, row(FORGED_WHOLE)], ids=["the board's", "a name's"])
def test_a_stop_that_comes_after_the_survey_s_time_was_up_is_met_with_the_survey_s_own(
        monkeypatch, answer):
    # The line is read after the survey has looked at its time for the last time, so the survey
    # sends its own stop at once, as it does for any survey whose time is up.
    board = Board(monkeypatch)

    ran = Survey(board, {6: lambda: board.console("stopscan", answer=answer)})

    assert board.sent == ["sniffbt", "stopscan"]
    assert (ran.result.state, ran.result.message, ran.result.warnings) == ("done", "", [])


def test_a_stop_line_a_name_writes_after_the_survey_s_own_stop_changes_nothing(monkeypatch):
    # The board never took the survey's stopscan, and a name writes the echo and the stop line
    # in the wait for it. The app reads a stop, as it does for the board's own.
    real = Board(monkeypatch)
    real_run = Survey(real, {2: row(b"Early")})
    forged = Board(monkeypatch)
    forged.answers["stopscan"] = row(FORGED_WHOLE)

    ran = Survey(forged, {2: row(b"Early")})

    assert forged.sent == ["sniffbt", "stopscan"] and forged.written == forged.sent
    assert (ran.result.state, ran.result.message, ran.result.warnings) == ("done", "", [])
    assert ran.rows() == ["Early"]
    assert (ran.result.state, ran.result.message, ran.result.warnings, ran.rows()) == (
        real_run.result.state, real_run.result.message, real_run.result.warnings, real_run.rows())


@pytest.mark.parametrize("line", [b"X" + STOP_LINE, STOP_LINE + b"X", b"Tracker " + STOP_LINE,
                                  STOP_LINE + b" 4 04"],
                         ids=["text before", "text after", "a name before", "a row's tail after"])
def test_a_line_that_holds_the_stop_line_with_more_is_no_answer_to_the_survey_s_stop(
        monkeypatch, line):
    # The stop line is the board's own only as a whole line. A name or a row's tail beside it
    # makes another line.
    board = Board(monkeypatch)
    board.answers["stopscan"] = b"#stopscan\r\n" + line + b"\r\n"

    ran = Survey(board, {2: row(b"Early")})

    assert board.sent == ["sniffbt", "stopscan"]
    assert (ran.result.state, ran.result.warnings) == ("done", [radio.NOT_CONFIRMED])


def test_a_stop_line_with_no_echo_before_it_is_no_answer_to_the_survey_s_stop(monkeypatch):
    board = Board(monkeypatch)
    board.answers["stopscan"] = row(b"Tracker\n" + STOP_LINE)

    ran = Survey(board, {2: row(b"Early")})

    assert board.sent == ["sniffbt", "stopscan"]
    assert (ran.result.state, ran.result.warnings) == ("done", [radio.NOT_CONFIRMED])
