"""An earlier scan can report its start after the survey begins listening. Counting it as the
survey's own start could make the app stop someone else's scan. A line read before the command
but delivered afterwards can still be mistaken for a reply.

Use a controlled clock and simulated boards, including serial input through the ingestor and
Marauder parser. No port opens.
"""
from __future__ import annotations

import threading

import pytest

from src.core.recon import radio
from src.core.recon.radio import MODES, BoardInfo
from tests.recon_fakes import (
    BLUETOOTH_START,
    SCANALL_START,
    STOP_LINE,
    Clock,
    FakeBoards,
    ap_row,
    echo,
)
from tests.test_bytes_are_heard import _Reads
from tests.test_recon_a_name_through_the_reader import FORGED_WHOLE, PORT, Board, row
from tests.test_recon_radio import Survey, names

#: The most a test waits for another thread to get somewhere. It ends a test that would hang, and
#: no test is paced by it.
HAND_OVER_LIMIT = 60.0

STARTS = {"wifi": ("ap_list_restarted", {"cause": "scanall"}, SCANALL_START),
          "bluetooth": ("scan_started", {"scan": "bluetooth"}, BLUETOOTH_START)}


class ScanAlreadyGoing(FakeBoards):
    """Boards whose board was told to scan a moment before the survey: what that scan printed
    reaches the survey once it listens, before its own command goes."""

    def __init__(self, *printed: tuple) -> None:
        super().__init__()
        self.printed = list(printed)

    def watch(self, port: str, heard):
        unwatch = super().watch(port, heard)
        for parsed in self.printed:
            self.hear(port, *parsed)
        return unwatch


@pytest.mark.parametrize("mode", MODES)
def test_a_start_heard_before_the_survey_s_command_does_not_start_the_survey(mode):
    command = MODES[mode].command
    boards = ScanAlreadyGoing(echo(command), STARTS[mode])
    boards.answers[command] = [echo(command)]         # busy with that scan, it starts no other

    ran = Survey(boards, mode=mode, during=[ap_row()], seconds=5, clock=Clock())

    assert (ran.result.state, ran.result.message) == ("failed", radio.NOT_STARTED)
    assert boards.sent == [("SIM7", command)], "the survey stopped a scan it did not start"
    assert ran.taken == []
    assert ran.output == ["#" + command, STARTS[mode][2], "#" + command]
    assert boards.watched() == 0


@pytest.mark.parametrize("mode", MODES)
def test_the_survey_s_own_start_after_one_heard_before_it_starts_the_survey(mode):
    command = MODES[mode].command
    boards = ScanAlreadyGoing(echo(command), STARTS[mode])

    ran = Survey(boards, mode=mode, stop_after=0)

    assert boards.sent == [("SIM7", command), ("SIM7", "stopscan")]
    assert (ran.result.state, ran.result.message) == ("done", "")
    assert ran.output.count(STARTS[mode][2]) == 2


def test_a_stop_line_heard_before_the_survey_s_stopscan_is_no_answer_to_it():
    # The survey's last look takes both lines in and ends the listening, so both are still
    # unread when its stopscan goes. The board then only echoes the stopscan.
    boards = FakeBoards()
    boards.answers["stopscan"] = [echo("stopscan")]

    ran = Survey(boards, during=[ap_row(), ("scan_stopped", {}, STOP_LINE)], stop_after=0)

    assert boards.sent == [("SIM7", "scanall"), ("SIM7", "stopscan")]
    assert (ran.result.state, ran.result.warnings) == ("done", [radio.NOT_CONFIRMED])
    assert names(ran.taken) == ["HomeNet"], "a row heard before the stopscan is a sighting"
    assert [kind for kind, _data in ran.taken] == ["ap_found", "info"]
    assert ran.output == ["#scanall", SCANALL_START, ap_row()[2], STOP_LINE, "#stopscan"]


def test_a_survey_that_sends_twice_waits_past_the_second_send_too():
    # The stop line and the echo of the stopscan come inside the send: the answer stands.
    boards = FakeBoards()

    ran = Survey(boards, during=[ap_row()], stop_after=1)

    assert (ran.result.state, ran.result.warnings) == ("done", [])
    assert ran.output == ["#scanall", SCANALL_START, ap_row()[2], "#stopscan", STOP_LINE]


STARTS_PRINTED = {"wifi": SCANALL_START.encode(), "bluetooth": BLUETOOTH_START.encode()}


def forged(command: str, start: bytes) -> dict[str, bytes]:
    """A name that writes the echo of *command* and *start* after it: whole, on lines of its own,
    and following text of its own inside its row."""
    cmd = command.encode()
    return {"whole": b"\n#" + cmd + b"\n" + start + b"\n",
            "inside its row": b"Tracker\n#" + cmd + b"\n" + start}


class ReadBoard(Board):
    """A board behind the app's reader that answers scanall and sniffbt. *on_watch* is what
    reaches the app once the survey listens and before its command goes."""

    def __init__(self, monkeypatch, on_watch=None) -> None:
        super().__init__(monkeypatch)
        self.answers["scanall"] = b"#scanall\r\n" + SCANALL_START.encode() + b"\r\n"
        self.on_watch = on_watch

    def watch(self, port: str, heard):
        unwatch = super().watch(port, heard)
        if self.on_watch is not None:
            self.on_watch()
        return unwatch


class ReadSurvey:
    """One survey through the reader. *at* maps a look at the stop flag to what the board prints
    then. The survey is stopped at look *looks*."""

    def __init__(self, board: ReadBoard, mode: str, at=None, looks: int = 3) -> None:
        self.board, self.at, self.looks, self.asked = board, at or {}, looks, 0
        self.taken: list[tuple[str, dict]] = []
        self.output: list[str] = []
        self.result = radio.run_survey(
            board, BoardInfo(PORT, "v1.20.0"), MODES[mode], None, take=self._take,
            on_output=self.output.append, should_cancel=self._cancel, clock=Clock(), poll_s=0,
            on_host=None, on_progress=None)

    def _take(self, event_type: str, data: dict) -> bool:
        self.taken.append((event_type, data))
        return event_type != "info"

    def _cancel(self) -> bool:
        self.asked += 1
        assert self.asked < 1_000, "the survey went on listening and did not end"
        if self.asked in self.at:
            self.board.prints(self.at[self.asked])
        return self.asked > self.looks


SCREENS = {"a screen": True, "no screen": False}
NAME_FORMS = ["whole", "inside its row"]


def test_known_limit_a_start_read_before_the_command_and_handed_on_after_it_is_taken(
        monkeypatch):
    # The mark of a send goes among the lines handed on to the job. A person's scan printed its
    # start, and the reader holds that line when the survey's command goes: it is handed on
    # behind the mark and taken as the command's answer. The board, busy, starts nothing new,
    # and the survey runs and sends stopscan at its end. Telling the two apart needs each line
    # to carry the order in which it was read, from the serial layer up.
    board = ReadBoard(monkeypatch)
    board.ingestor.note_command_writing(PORT, "scanall")
    board.conn._serial = _Reads(board.conn, [b"#scanall\n" + SCANALL_START.encode() + b"\n"])
    board.conn._stop_event.clear()
    hand_on = board.conn._emit_line
    read, release, handed = threading.Event(), threading.Event(), threading.Event()

    def held(line):
        if line == SCANALL_START:
            read.set()
            release.wait(HAND_OVER_LIMIT)
        hand_on(line)
        if line == SCANALL_START:
            handed.set()

    def send(_port, command):
        board.sent.append(command)
        if command == "scanall":
            board.ingestor.note_command_writing(PORT, command)
            release.set()
            assert handed.wait(HAND_OVER_LIMIT), "the reader did not hand the line on"

    monkeypatch.setattr(board.conn, "_emit_line", held)
    reader = threading.Thread(target=board.conn._reader_loop)
    reader.start()
    try:
        assert read.wait(HAND_OVER_LIMIT), "the reader did not read the line"
        monkeypatch.setattr(board, "send", send)
        ran = ReadSurvey(board, "wifi", looks=0)
    finally:
        release.set()
        reader.join(HAND_OVER_LIMIT)

    assert (ran.result.state, ran.result.message) == ("done", "")
    assert board.sent == ["scanall", "stopscan"]


@pytest.mark.parametrize("mode", MODES)
def test_the_board_s_own_start_of_a_person_s_scan_heard_before_the_command_starts_nothing(
        monkeypatch, mode):
    command = MODES[mode].command
    board = ReadBoard(monkeypatch)
    started = board.answers[command]                  # the board's echo and its start line
    board.on_watch = lambda: board.console(command, answer=started)
    board.answers[command] = b"#" + command.encode() + b"\r\n"

    ran = ReadSurvey(board, mode)

    assert (ran.result.state, ran.result.message) == ("failed", radio.NOT_STARTED)
    assert board.sent == [command]
    assert board.written == [command, command]
    assert STARTS_PRINTED[mode].decode() in ran.output


@pytest.mark.parametrize("screen", SCREENS.values(), ids=SCREENS.keys())
@pytest.mark.parametrize("form", NAME_FORMS)
@pytest.mark.parametrize("mode", MODES)
def test_a_name_that_writes_a_start_before_the_survey_s_command_starts_nothing(
        monkeypatch, mode, form, screen):
    # A person's command was noted and the board printed nothing yet. A name writes its echo
    # and the start line once the survey listens, before the survey's command goes.
    command = MODES[mode].command
    name = forged(command, STARTS_PRINTED[mode])[form]
    board = ReadBoard(monkeypatch)
    board.console(command, answer=b"")
    board.on_watch = lambda: board.prints(row(name, screen=screen))
    board.answers[command] = b"#" + command.encode() + b"\r\n"

    ran = ReadSurvey(board, mode)

    assert (ran.result.state, ran.result.message) == ("failed", radio.NOT_STARTED)
    assert board.sent == [command] and board.written == [command, command]


@pytest.mark.parametrize("screen", SCREENS.values(), ids=SCREENS.keys())
@pytest.mark.parametrize("form", NAME_FORMS)
@pytest.mark.parametrize("mode", MODES)
def test_known_limit_a_name_that_writes_a_start_before_the_board_s_own_echo_is_taken(
        monkeypatch, mode, form, screen):
    # Between the survey's note of its command and the board's echo of it, a name
    # can write the echo and a whole start line, and nothing tells them from the board's. The
    # survey then runs and stops the board at its end, as it does for the board's own start.
    command = MODES[mode].command
    name = forged(command, STARTS_PRINTED[mode])[form]
    board = ReadBoard(monkeypatch)
    board.answers[command] = row(name, screen=screen) + b"#" + command.encode() + b"\r\n"

    ran = ReadSurvey(board, mode)

    whole_line = form == "whole" or screen
    if whole_line:
        assert (ran.result.state, ran.result.message) == ("done", "")
        assert board.sent == [command, "stopscan"]
    else:
        # The start line has no line end of its own: the board's echo is read on its end, and
        # the line is no start line.
        assert (ran.result.state, ran.result.message) == ("failed", radio.NOT_STARTED)
        assert board.sent == [command]


@pytest.mark.parametrize("screen", SCREENS.values(), ids=SCREENS.keys())
@pytest.mark.parametrize("form", NAME_FORMS)
@pytest.mark.parametrize("mode", MODES)
def test_a_name_that_writes_a_start_after_the_board_s_own_echo_starts_nothing(
        monkeypatch, mode, form, screen):
    command = MODES[mode].command
    name = forged(command, STARTS_PRINTED[mode])[form]
    board = ReadBoard(monkeypatch)
    board.answers[command] = b"#" + command.encode() + b"\r\n" + row(name, screen=screen)

    ran = ReadSurvey(board, mode)

    assert (ran.result.state, ran.result.message) == ("failed", radio.NOT_STARTED)
    assert board.sent == [command]


WHERE = {"first": 1, "middle": 2, "last": 3}


@pytest.mark.parametrize("look", WHERE.values(), ids=WHERE.keys())
@pytest.mark.parametrize("screen", SCREENS.values(), ids=SCREENS.keys())
@pytest.mark.parametrize("form", NAME_FORMS)
@pytest.mark.parametrize("mode", MODES)
def test_a_name_that_writes_a_start_while_the_survey_listens_changes_nothing(
        monkeypatch, mode, form, screen, look):
    command = MODES[mode].command
    name = forged(command, STARTS_PRINTED[mode])[form]
    board = ReadBoard(monkeypatch)

    ran = ReadSurvey(board, mode, at={look: row(name, screen=screen)})

    assert ran.asked == ran.looks + 1, "the survey ended before its time was up"
    assert board.sent == [command, "stopscan"]
    assert (ran.result.state, ran.result.message, ran.result.warnings) == ("done", "", [])


def test_known_limit_a_stop_line_a_name_wrote_is_taken_as_the_board_s_own_stop(monkeypatch):
    # The board takes no stopscan and prints a row whose name writes the echo of a stopscan and
    # the stop line. Nothing tells those lines from the board's, so the survey says nothing of
    # a stop the board never confirmed.
    board = ReadBoard(monkeypatch)
    board.answers["stopscan"] = row(FORGED_WHOLE)

    ran = ReadSurvey(board, "bluetooth", looks=0)

    assert board.sent == ["sniffbt", "stopscan"]
    assert (ran.result.state, ran.result.message, ran.result.warnings) == ("done", "", [])
