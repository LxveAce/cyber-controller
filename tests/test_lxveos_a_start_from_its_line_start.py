"""A start of an LxveOS attack is read from the line's start, whatever name the line carries.

The karma start line prints the name nearby phones probe for most, as it came
(lxveos_cli.c:2007; lxveos_wifi.c:784-798, lxveos_evilportal.c:162-176). A name with a line end
cuts that line, and the app read the start only whole. A start makes the app more careful, not
less, so it is read from its opening words: the karma line, the portal line (:2027), the portal's
own log as it starts (lxveos_evilportal.c:339-340, with the TAG of :28) and the keyboard line
(:2087). A name the board prints first in its row (scan, lxveos_cli.c:473; probes, :778-789) is
at a line's start too, and its start is read: that costs only care.

Lines are as LxveOS 3b1c401 prints them (kept source); the reader cuts at every line end.
"""
from __future__ import annotations

import pytest

from src.protocols.lxveos import LxveOSProtocol
from tests.test_lxveos_arm_prose import (  # noqa: F401
    ARMED,
    Asked,
    _board_after,
    board_time,
)
from tests.test_lxveos_read_as_printed import probes_row, reader, scan_row
from tests.test_lxveos_seen_running import (
    KARMA_UP,
    KEYBOARD_STOPPED,
    KEYBOARD_UP,
    PORTAL_STOPPED,
    PORTAL_UP,
)

PORTAL = "the evil portal"
KARMA = "the karma access point"
KEYBOARD = "the BLE keyboard"
# lxveos_evilportal.c:339-340, ESP_LOGW with TAG "lxveos_evilportal" (:28)
PORTAL_LOG = ("W (61233) lxveos_evilportal: evil-portal up: OPEN AP 'Free_WiFi' (ch1), captive "
              "login at 192.168.4.1 — authorized-lab test")
# The same, as ESP-IDF colours a warning: LOG_COLOR_W before it and LOG_RESET_COLOR after it
PORTAL_LOG_COLOURED = "\x1b[0;33m" + PORTAL_LOG + "\x1b[0m"

#: Each start line, the words a name cannot change at its start, and what it starts.
STARTS = [(KARMA_UP.format("HomeNet"), 'karma AP up as "', KARMA),
          (PORTAL_UP.format("Free_WiFi"), 'evil-portal up: OPEN AP "', PORTAL),
          (PORTAL_LOG, "W (61233) lxveos_evilportal: evil-portal up: OPEN AP '", PORTAL),
          (PORTAL_LOG_COLOURED, "\x1b[0;33mW (61233) lxveos_evilportal: evil-portal up: OPEN AP '",
           PORTAL),
          (KEYBOARD_UP, "badble: advertising as BLE keyboard ", KEYBOARD)]


def started(lines) -> list:
    parser = LxveOSProtocol()
    return [ev.data["started"] for ev in map(parser.parse_line, lines)
            if ev is not None and "started" in ev.data]


def test_karma_cut_by_a_probed_name_with_line_ends_is_still_seen_to_start():
    printed = KARMA_UP.format("x\nbadble stopped\n")
    lines = reader(printed + "\n")
    assert lines == ['karma AP up as "x', "badble stopped",
                     '" — captive login at http://192.168.4.1/ (armed)']
    dev = _board_after(ARMED, KEYBOARD_UP, *lines)
    # The stop no app's stop asked for ends nothing, as before.
    assert dev.seen_running == (KEYBOARD, KARMA)


@pytest.mark.parametrize("line", [PORTAL_LOG, PORTAL_LOG_COLOURED])
def test_the_portal_s_own_log_of_its_start_is_a_start(line):
    assert started([line]) == [PORTAL]
    assert _board_after(ARMED, line).seen_running == (PORTAL,)


@pytest.mark.parametrize("line, opening, thing", STARTS)
def test_each_start_is_read_from_its_opening_words(line, opening, thing):
    assert started([line]) == [thing]
    assert started([opening + "x"]) == [thing]
    assert started([opening + "anything a name says"]) == [thing]


@pytest.mark.parametrize("line, opening, thing", STARTS)
def test_a_start_needs_the_mark_that_ends_its_opening_words(line, opening, thing):
    # The quote before the name, or the blank before the keyboard's name.
    assert started([opening[:-1] + "x" + line[len(opening):]]) == []


def test_a_warning_s_time_is_read_only_up_to_its_first_bracket():
    # Another part's warning whose own text holds the portal's TAG
    for tag in ("lxveos_evilportal: evil-portal up: OPEN AP 'x'", "lxveos_arm: disarmed"):
        line = f"W (61233) lxveos_cli: (1) {tag}"
        assert LxveOSProtocol().parse_line(line).event_type == "info", line


@pytest.mark.parametrize("line, opening, thing", STARTS)
def test_a_start_is_read_only_from_the_start_of_its_line(line, opening, thing):
    for other in ("x " + line, f"  user='{line}' pass='x'", line[1:], line.lower(),
                  # a network's name in the middle of a stations row (lxveos_cli.c:696-699)
                  f"  aa:bb:cc:dd:ee:ff 11:22:33:44:55:66 {line:<18}    12  -40dB"):
        assert started([other]) == [], other


def test_the_log_of_another_part_of_the_board_or_another_level_is_no_start():
    for line in (PORTAL_LOG.replace("lxveos_evilportal", "lxveos_cli"),
                 PORTAL_LOG.replace("W (", "I (", 1), PORTAL_LOG.replace("'Free", '"Free'),
                 "W (61233) lxveos_evilportal: DNS responder failed to start — captive auto-pop "
                 "disabled", "W (61233) lxveos_evilportal: evil-portal stopped (0 credential(s) "
                 "captured)"):
        assert started([line]) == [], line


@pytest.mark.parametrize("line, opening, thing", STARTS)
def test_a_start_a_name_writes_first_in_its_row_is_read_as_a_start(line, opening, thing):
    # A name with no line end writes it in a scan or probes row, of 32 bytes the karma and the
    # portal's opening words only. It raises: the app is more careful. The probes row makes the
    # colour code's escape a dot.
    assert started(scan_row(line)) == [thing]
    assert started(probes_row(line)) == ([] if "\x1b" in line else [thing])


@pytest.mark.parametrize("line, opening, thing", STARTS)
def test_a_start_a_name_cuts_out_with_line_ends_is_read_as_a_start(line, opening, thing):
    assert started(scan_row(line + "\n")) == [thing]
    assert started(scan_row("\n" + line + "\n")) == [thing]


def test_the_stops_are_read_whole_as_before():
    for line in (PORTAL_STOPPED.format(0), KEYBOARD_STOPPED):
        dev = _board_after(ARMED, KEYBOARD_UP, PORTAL_UP.format("x"), Asked("badble stop"),
                           Asked("evilportal stop"), line + " now")
        assert dev.seen_running == (KEYBOARD, PORTAL), line
