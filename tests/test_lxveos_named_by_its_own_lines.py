"""A board is named LxveOS only by a whole line of LxveOS's own.

Identify asks a board ``help`` and ``status`` and counts, for each firmware, the lines it claims
(handshake.py). LxveOS claimed any line holding ``LxveOS``, ``authorized-use terms`` or
``responsible-use.md``, so a scan row of any board near a network named ``LxveOS`` (6 bytes) was
counted for LxveOS. Now it claims only: an event line of the firmware's grammar, its prompt
``lxveos>`` (lxveos_cli.c:2956), the locked line a locked board answers every command with
(:109), and its boot log (main/lxveos_main.c:29, lxveos_cli.c:2947-2951), coloured as ESP-IDF
colours a log or not.

Lines are as LxveOS 3b1c401 prints them, with the log's TAGs.
"""
from __future__ import annotations

import pytest

from src.core.handshake import detect_firmware
from src.protocols.lxveos import LxveOSProtocol
from tests.test_lxveos_read_as_printed import LINES, STATUS, scan_row

# lxveos_cli.c:109
LOCKED = ("locked — type 'agree' to accept the authorized-use terms (see RESPONSIBLE-USE.md) "
          "first.")
# main/lxveos_main.c:29: ESP_LOGI with TAG "lxveos" (:13)
BANNER = "I (653) lxveos: LxveOS 0.1.0-m0 — by LxveLabs, built by LxveAce"
# lxveos_cli.c:2947-2951: ESP_LOGI and ESP_LOGW with TAG "lxveos_cli"
READY = "I (412) lxveos_cli: LxveOS ready on 'bare_esp32_headless' (ui: headless, boot #7)."
TERMS = ("W (413) lxveos_cli: Authorized, lawful security research & education only. No jammer. "
         "See RESPONSIBLE-USE.md.")
FIRST_RUN = ("W (414) lxveos_cli: First run: commands are LOCKED until you type 'agree' to accept "
             "the authorized-use terms.")
# ESP-IDF's colours: LOG_COLOR_I green, LOG_COLOR_W brown, LOG_RESET_COLOR after the text
COLOURED = ["\x1b[0;32m" + BANNER + "\x1b[0m", "\x1b[0;32m" + READY + "\x1b[0m",
            "\x1b[0;33m" + TERMS + "\x1b[0m", "\x1b[0;33m" + FIRST_RUN + "\x1b[0m"]

#: Every line of LxveOS's own that names it.
OWN = [*LINES, "lxveos>", "lxveos> ", LOCKED, LOCKED.replace("—", "â€”"), BANNER, READY, TERMS,
       FIRST_RUN, *COLOURED]


def claims(line: str) -> bool:
    return LxveOSProtocol().identify(line)


@pytest.mark.parametrize("line", OWN)
def test_each_line_of_lxveos_s_own_names_it(line):
    assert claims(line) is True


@pytest.mark.parametrize("line", [
    "-22 Ch: 1 b4:bf:e9:11:19:ad ESSID: LxveOS",  # a Marauder scan row
    "I like LxveOS", "see responsible-use.md", "SEE RESPONSIBLE-USE.MD",
    "accept the authorized-use terms", "Accept the authorized-use terms to unlock commands",
    "LXVEOS/1 status ok", "LXVEOS/1 status tx=0 -42dB", "fw    : LxveOS 0.1.0-m0",
    "x " + LOCKED, LOCKED + " x", READY.replace("lxveos_cli", "lxveos_arm"),
    READY.replace("I (", "E (", 1), TERMS + " x", "LxveOS", BANNER + " x",
    BANNER.replace("lxveos:", "lxveos_board:"), READY.replace("'", ""),
    # a version longer than 20 digits is no line the firmware prints
    "LXVEOS/" + "1" * 21 + " status arm=safe"])
def test_a_line_that_only_holds_its_words_does_not_name_it(line):
    assert claims(line) is False


def test_a_board_scanning_near_a_network_named_lxveos_is_not_counted_for_lxveos():
    rows = ["-22 Ch: 1 b4:bf:e9:11:19:ad ESSID: LxveOS", *scan_row("LxveOS"),
            *scan_row("I like LxveOS"), *scan_row("responsible-use.md")]
    assert detect_firmware(rows) != "lxveos"


def test_a_locked_board_answering_status_is_named():
    assert detect_firmware([LOCKED, "lxveos>"]) == "lxveos"
    assert detect_firmware([LOCKED]) == "lxveos"


@pytest.mark.parametrize("line", OWN)
def test_a_line_of_its_own_a_name_writes_first_in_its_scan_row_names_nothing(line):
    assert not any(claims(row) for row in scan_row(line))


@pytest.mark.parametrize("line", OWN)
def test_a_line_of_its_own_a_name_cuts_out_with_line_ends_still_names_it(line):
    # Nothing in the line tells it from the board's own.
    assert claims(scan_row(line + "\n")[0]) is True
    assert detect_firmware(scan_row("\n" + line + "\n")) == "lxveos"


def test_the_status_line_alone_names_it():
    assert detect_firmware([STATUS]) == "lxveos"


def changed(line: str, old: str, new: str = "") -> str:
    assert old in line
    return line.replace(old, new, 1)


@pytest.mark.parametrize("line", [
    changed(BANNER, " — ", " "), changed(BANNER, "0.1.0-m0", "0.1 abcdef"),
    changed(BANNER, "(653)", "(1) x (653)"), changed(READY, "(412)", "(1) x (412)"),
    changed(READY, "boot #7", "boot #"), changed(READY, "boot #7", "boot "),
    changed(READY, "(ui: headless", "(ui: a, b"), changed(LOCKED, "locked", "opened"),
    changed(LOCKED, "type 'agree' to accept the authorized-use terms ", ""),
    changed(LOCKED, "(see RESPONSIBLE-USE.md) ", "")])
def test_a_line_of_its_own_with_one_of_its_parts_changed_names_nothing(line):
    # The version is one word (lxveos_cli.h:12), a log's time ends at its first bracket, a ui
    # profile has no comma, and the boot has its number.
    assert claims(line) is False
