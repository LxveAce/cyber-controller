"""A macro's check, met by what a Bluetooth name writes, through the app's own reader.

A step with an ``expected_response`` waits for the lines the board's port prints after the step
was sent and goes on when the pattern is found in them. ``sniffbt`` prints a device's name byte
for byte (WiFiScan.cpp:1440-1448 of v1.20.0), and the app's reader cuts at every run of CR and
LF, so a name with line ends writes lines of its own. Nothing in such a line tells it from the
board's. The run goes on, and says that the app cannot be sure the board itself answered.

The bytes go through ``SerialConnection``'s reader loop into the ``ReplyReader`` the web route
makes. No port is opened.
"""
from __future__ import annotations

import pytest

from src.core.macro_recorder import CHECK_MET_NOT_SURE, Macro, MacroRecorder, MacroStep, ReplyReader
from tests.test_recon_a_name_through_the_reader import Board, row

# The line the check waits for: the first of scanall's start line (CommandLine.cpp:985-986).
WANTED = "Scanning for APs"
CHECK = MacroStep(command="scanap", expected_response=WANTED)
THEN = MacroStep(command="stopscan")
NAMES = {"inside its row": b"Tracker\n" + WANTED.encode() + b" and Stations\nx",
         "whole": b"\n" + WANTED.encode() + b"\n"}


def played(monkeypatch, tmp_path, replies: list[bytes], steps=(CHECK, THEN)):
    """A macro of *steps* played on a board that prints *replies*, one after each step. Gives what
    was sent and how the run ended."""
    monkeypatch.setattr(ReplyReader, "QUIET_SECONDS", 0.0)
    board = Board(monkeypatch)
    reader = ReplyReader()
    board.conn.on_line(reader.feed)
    sent, done = [], []

    def send(command: str) -> None:
        reader.clear()
        sent.append(command)
        board.prints(replies[len(sent) - 1])

    MacroRecorder(macros_dir=tmp_path).play(
        Macro(name="Checked", device_protocol="marauder", steps=list(steps)), send_command=send,
        read_response=reader.read, complete_callback=lambda ok, msg: done.append((ok, msg)),
        async_=False)
    return sent, done


@pytest.mark.parametrize("screen", [True, False], ids=["a screen", "no screen"])
@pytest.mark.parametrize("name", NAMES.values(), ids=NAMES.keys())
@pytest.mark.parametrize("place", ["first", "middle", "last"])
def test_a_name_that_writes_the_line_a_check_waits_for_lets_the_next_step_go_and_is_said(
        monkeypatch, tmp_path, place, name, screen):
    rows = [row(b"One", screen=True), row(b"Two", screen=True)]
    rows.insert({"first": 0, "middle": 1, "last": 2}[place], row(name, screen=screen))

    sent, done = played(monkeypatch, tmp_path, [b"".join(rows), b""])

    assert sent == ["scanap", "stopscan"]
    assert done == [(True, CHECK_MET_NOT_SURE)]


def test_the_boards_own_line_meets_the_check_and_the_run_says_the_same(monkeypatch, tmp_path):
    # The app cannot tell this answer from a name's, so the words are the same.
    board_says = b"#scanap\r\nScanning for APs and Stations. Stop with stopscan\r\n"

    sent, done = played(monkeypatch, tmp_path, [board_says, b""])

    assert sent == ["scanap", "stopscan"]
    assert done == [(True, CHECK_MET_NOT_SURE)]


def test_a_name_that_writes_only_a_part_of_the_line_meets_nothing_and_the_run_stops(
        monkeypatch, tmp_path):
    sent, done = played(monkeypatch, tmp_path, [row(b"Scanning for AP") + b"#scanap\r\n", b""])

    assert sent == ["scanap"]
    assert done == [(False, f"step 1/2: response did not match {WANTED!r}")]


def test_names_that_fill_the_reader_before_the_board_answers_stop_the_run(monkeypatch, tmp_path):
    # The reader keeps 8192 characters of a step's reply. Rows of names fill that before the
    # board's own line arrives, so the check is not met, and the run stops on the careful side.
    filling = b"".join(row(b"x" * 246) for _ in range(40))
    assert len(filling) > ReplyReader.MAX_CHARS
    board_says = b"#scanap\r\nScanning for APs and Stations. Stop with stopscan\r\n"

    sent, done = played(monkeypatch, tmp_path, [filling + board_says, b""])

    assert sent == ["scanap"]
    assert done == [(False, f"step 1/2: response did not match {WANTED!r}")]


def test_a_macro_with_no_check_is_as_it_was_whatever_the_board_prints(monkeypatch, tmp_path):
    plain = [MacroStep(command="scanap"), THEN]

    sent, done = played(monkeypatch, tmp_path, [row(NAMES["whole"]), b""], steps=plain)

    assert sent == ["scanap", "stopscan"]
    assert done == [(True, "Playback complete")]
