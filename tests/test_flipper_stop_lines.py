"""What a Flipper prints when a command ends or its prompt takes a press, read as a whole line.

The firmware prints each of these lines itself (subghz_cli.c:380, :545, :1119, lfrfid_cli.c:119,
:225, :252, cli_shell_line.c:137-147 and :43-47, nfc_cli.c:13). A Sub-GHz chat prints what another
device sent as it came, a line end and an escape among it, so any of them can also be written by
a name from the air. The reading gives what a line means when a Flipper prints it, never that
the Flipper stopped.
"""
from __future__ import annotations

import pytest

from src.protocols import flipper

ESC = "\x1b"
NFC_PROMPT = f"[{ESC}[32mnfc{ESC}[0m]>: ^C"

#: Each line a Flipper prints as the firmware prints it, and what it means.
LINES = [
    ("Packets received 0", "its Sub-GHz receive ends"),
    ("Packets received 4", "its Sub-GHz receive ends"),
    ("Packets received 18446744073709551615", "its Sub-GHz receive ends"),
    (f"Packets received {ESC}[0;32m4{ESC}[0m", "its Sub-GHz decode ends"),
    ("Reading stopped", "its RFID read ends"),
    ("Writing stopped", "its RFID write ends"),
    ("Emulation stopped", "its RFID emulation ends"),
    ("Exit chat", "its Sub-GHz chat ends, after it sent its leave message"),
    (">: ^C", "its prompt takes a press, with no command running at its command line"),
    (">: ", "its prompt takes a press, with no command running at its command line"),
    (NFC_PROMPT, "its nfc shell takes a press, which does not leave that shell"),
]


@pytest.mark.parametrize(("line", "meaning"), LINES)
def test_each_line_a_flipper_prints_gives_what_it_means(line, meaning):
    assert flipper.stop_answer(line) == meaning


@pytest.mark.parametrize("line", [line for line, _meaning in LINES])
def test_no_meaning_says_the_flipper_stopped(line):
    assert "stop" not in flipper.stop_answer(line)


@pytest.mark.parametrize("line", [line for line, _meaning in LINES])
@pytest.mark.parametrize("name", ["NAME", "x", " "])
def test_a_line_inside_a_chat_line_is_not_read(line, name):
    # A chat prints "\r", 80 blanks, "\r ", the message and its line end, so the line the app
    # gets starts with one blank. A name before or after the line is no Flipper's line either.
    assert flipper.stop_answer(f" {name}: {line}") is None
    assert flipper.stop_answer(f" {line}") is None
    assert flipper.stop_answer(f"{name} {line}") is None
    assert flipper.stop_answer(f"{line} {name}") is None
    assert flipper.stop_answer(f"{line}{name}") is None


@pytest.mark.parametrize("line", [
    " NAME: Emulation stopped",
    "Emulation stopped by user",
    "xx Packets received 3",
    "Packets received 3 extra",
    "Packets received 3.5",
    "Packets received -3",
    "Packets received",
    "Packets received ",
    "Packets received x",
    "Packets received ٣",
    ">: ^C^C",
    ">: ^C ",
    ">: ^c",
    ">: ^",
    ">: ^X",
    ">: xx",
    ">:  ",
    "Reading stopped by user",
    "Writing stopped by user",
    ">: help",
    ">:",
    "[nfc]>: ^C",
    f"[{ESC}[32mnfc{ESC}[0m]>: ",
    f"[{ESC}[32mnfc{ESC}[0m]>: help",
    f"{ESC}[32m{NFC_PROMPT}",
    "",
    " ",
    "reading stopped",
    "Reading Stopped",
    "Exit chat now",
    "Exit  chat",
])
def test_any_other_line_is_not_read(line):
    assert flipper.stop_answer(line) is None


@pytest.mark.parametrize("line", [
    f"Packets received {ESC}[0;32m4",
    f"Packets received 4{ESC}[0m",
    f"Packets received {ESC}[32m4{ESC}[0m",
    f"Packets received {ESC}[0;32m{ESC}[0m",
    f"{ESC}[0;32mPackets received 4{ESC}[0m",
    f"{ESC}[32mReading stopped{ESC}[0m",
    f"{ESC}[0mExit chat",
    f">: ^C{ESC}[0m",
    f"{ESC}[0m>: ^C",
    f"[{ESC}[31mnfc{ESC}[0m]>: ^C",
    f"[{ESC}[32mnfcx{ESC}[0m]>: ^C",
    f"[{ESC}[32mir{ESC}[0m]>: ^C",
    f"[{ESC}[32m{ESC}[0m]>: ^C",
    f"[{ESC}[32mnfc]>: ^C",
    f"[{ESC}[32mnfc{ESC}[0m]: ^C",
])
def test_a_colour_code_is_taken_only_where_the_firmware_prints_one(line):
    assert flipper.stop_answer(line) is None


def test_a_line_with_a_line_end_in_it_is_not_one_line_of_the_flipper():
    # The reader cuts at every CR and LF, so a line never holds one. A line that does is not
    # the firmware's.
    for line in ("Exit chat\n", "Exit chat\r", "\rExit chat", "Reading stopped\r\n",
                 "Packets received 4\n"):
        assert flipper.stop_answer(line) is None


@pytest.mark.parametrize(("line", "shown"), [
    ("Packets received 4", "Packets received 4"),
    (f"Packets received {ESC}[0;32m4{ESC}[0m", "Packets received 4"),
    ("Exit chat", "Exit chat"),
    (">: ^C", ">: ^C"),
    (">: ", ">: "),
    (NFC_PROMPT, "[nfc]>: ^C"),
])
def test_a_line_is_shown_without_its_colour_codes(line, shown):
    assert flipper.without_colour(line) == shown
