"""A Recon survey's command whose send broke off with an error may have reached the board.

The app's send answers 500 for an error it did not foresee, also one raised after the line was
handed to the port. A survey then says that the app cannot tell whether the board took the
command, and where a person stops a scan by hand. A send the app refused before writing (the
Dead Man's Switch gate, no connection) keeps its own reason. No port is opened.
"""
from __future__ import annotations

import pytest

from src.core.recon import radio
from src.core.recon.radio import SEND_NOT_KNOWN, RadioRefused, SendNotKnown
from tests.recon_fakes import FakeBoards
from tests.test_recon_radio import Survey
from tests.test_web_send_gate import PROMPT_LINE, _creds, rig, settings  # noqa: F401


class _Recon:
    """Stands in for the Recon service and keeps the boards the app hands it."""

    def __init__(self) -> None:
        self.boards = None

    def attach_boards(self, boards) -> None:
        self.boards = boards

    def cancel_all(self) -> None:
        pass

    def close(self) -> None:
        pass


def _taken_then_lost(conn):
    """The connection takes the line, then the port fails."""
    def write(text):
        conn.wire.append(text + conn.line_ending)
        raise OSError("transport lost after write")
    return write


@pytest.fixture
def app_boards(rig):  # noqa: F811
    conn = rig.open()
    recon = _Recon()
    rig.start(recon=lambda _start_thread: recon)
    return conn, recon.boards


def test_a_command_whose_send_broke_off_after_the_write_is_said_as_not_known(
        app_boards, monkeypatch):
    conn, boards = app_boards
    monkeypatch.setattr(conn, "write", _taken_then_lost(conn))

    with pytest.raises(SendNotKnown) as caught:
        boards.send("COM7", "scanall")

    assert conn.wire == ["scanall\n"]
    assert str(caught.value) == (
        "Sending scanall to the board on COM7 broke off with an error, so this app cannot tell "
        "whether the board took it. If the board is scanning, send stopscan from the Console.")


def test_a_port_at_its_gate_refuses_the_command_with_its_own_reason(app_boards):
    conn, boards = app_boards
    conn.emit(PROMPT_LINE)

    with pytest.raises(RadioRefused) as caught:
        boards.send("COM7", "scanall")

    assert type(caught.value) is RadioRefused
    assert "Dead Man's Switch" in str(caught.value)
    assert conn.wire == []


def test_a_closed_connection_refuses_the_command_with_its_own_reason(app_boards):
    conn, boards = app_boards
    conn.disconnect()

    with pytest.raises(RadioRefused) as caught:
        boards.send("COM7", "scanall")

    assert type(caught.value) is RadioRefused
    assert str(caught.value) == "No active connection on COM7"
    assert conn.wire == []


class BrokenOff(FakeBoards):
    """Boards whose send of *command* breaks off after the line may have gone."""

    def __init__(self, command: str) -> None:
        super().__init__()
        self.broken = command

    def send(self, port: str, command: str) -> None:
        if command != self.broken:
            return super().send(port, command)
        self.sent.append((port, command))
        raise SendNotKnown(SEND_NOT_KNOWN.format(command=command, port=port))


def test_a_survey_whose_start_broke_off_fails_with_those_words_and_sends_nothing_more():
    boards = BrokenOff("scanall")

    ran = Survey(boards)

    assert (ran.result.state, ran.result.message) == (
        "failed", SEND_NOT_KNOWN.format(command="scanall", port="SIM7"))
    assert boards.sent == [("SIM7", "scanall")] and boards.watched() == 0


def test_a_stop_that_broke_off_is_said_as_not_known_and_not_as_a_board_not_told():
    boards = BrokenOff("stopscan")

    ran = Survey(boards, stop_after=0)

    assert ran.result.state == "done"
    assert ran.result.warnings == [SEND_NOT_KNOWN.format(command="stopscan", port="SIM7")]
    assert boards.sent == [("SIM7", "scanall"), ("SIM7", "stopscan")]


def test_a_stop_the_app_refused_still_says_the_board_could_not_be_told():
    boards = FakeBoards()
    boards.refuse["stopscan"] = "No active connection on SIM7"

    ran = Survey(boards, stop_after=0)

    assert ran.result.warnings == [
        "The board could not be told to stop: No active connection on SIM7"]
    assert radio.SEND_NOT_KNOWN not in ran.result.warnings
