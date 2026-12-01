"""A start of an LxveOS attack is read from the line's start, whatever name the line carries.

The karma start line prints the name nearby phones probe for most, as it came
(lxveos_cli.c:2007; lxveos_wifi.c:784-798, lxveos_evilportal.c:162-176). A name with a line end
cuts that line, and the app read the start only whole. A start makes the app more careful, not
less, so it is read from its opening words: the karma line, the portal line (:2027), the portal's
own log as it starts (lxveos_evilportal.c:339-340, with the TAG of :28) and the keyboard line
(:2087). The board prints each of them from the first column of a line of its own, and a name
first in its row two blanks in (scan, lxveos_cli.c:473; probes, :778-789). The reader hands a
line over with its blanks, so a start is held to the line as the reader gave it: a line that
begins with a blank is no start, whatever follows.

Lines are as LxveOS 3b1c401 prints them (kept source); the reader cuts at every line end.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core import serial_handler
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols.lxveos import LxveOSProtocol
from tests.test_bytes_are_heard import _Reads
from tests.test_lxveos_arm_prose import (  # noqa: F401
    ARMED,
    Asked,
    _board_after,
    _Devices,
    _Pool,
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
def test_a_start_with_a_blank_before_it_is_no_start(line, opening, thing):
    for blank in (" ", "  ", "\t", "\x0b", "\xa0"):
        assert started([blank + line]) == [], repr(blank)
        assert started([blank + opening + "x"]) == [], repr(blank)


@pytest.mark.parametrize("line, opening, thing", STARTS)
def test_a_start_a_name_writes_first_in_its_row_is_no_start(line, opening, thing):
    # A name with no line end stands two blanks into a scan or probes row.
    assert started(scan_row(line)) == []
    assert started(scan_row(opening + "x")) == []
    assert started(probes_row(line)) == []


@pytest.mark.parametrize("line, opening, thing", STARTS)
def test_a_start_a_name_cuts_out_with_line_ends_is_a_start_only_at_the_first_column(
        line, opening, thing):
    # After the row's two blanks it is none. After a line end of its own it stands at the first
    # column, as the board's own line does, and nothing tells the two apart: it raises.
    assert started(scan_row(line + "\n")) == []
    assert started(scan_row("\n" + line + "\n")) == [thing]


#: A port name no system has.
PORT = "NO-SUCH-PORT-FOR-A-TEST"


def _scan(*names: str) -> bytes:
    """What ``scan`` prints for networks called *names* (lxveos_cli.c:470-478)."""
    text = "  %-32s %5s %3s %-8s %s\n" % ("SSID", "RSSI", "CH", "AUTH", "BSSID")
    for name in names:
        text += "  %-32s %4ddB %3u %-8s %s\n" % (name, -42, 6, "wpa2", "aa:bb:cc:dd:ee:ff")
    return text.encode()


def _through_the_reader(monkeypatch, *reads: bytes):
    """An LxveOS board on the app's own serial reader and ingestor after it printed *reads*, and
    the lines the reader handed over."""
    monkeypatch.setattr(serial_handler, "time", SimpleNamespace(monotonic=lambda: 100.0))
    dev = Device(port=PORT, firmware="lxveos")
    conn = SerialConnection(PORT)
    lines: list[str] = []
    conn.on_line(lines.append)
    TargetIngestor(pool=_Pool(), devices=_Devices({PORT: dev})).attach(conn, LxveOSProtocol())
    conn._serial = _Reads(conn, list(reads))
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()
    return dev, lines


@pytest.mark.parametrize("line, opening, thing", STARTS)
def test_the_reader_hands_a_row_over_with_its_blanks_and_its_name_starts_nothing(
        monkeypatch, line, opening, thing):
    for end in ("\n", "\r\n"):
        printed = _scan(opening + "x", line).replace(b"\n", end.encode())
        dev, lines = _through_the_reader(monkeypatch, printed)
        assert lines[1].startswith("  " + opening + "x ") and lines[2].startswith("  " + line)
        assert dev.seen_running == (), repr(end)


@pytest.mark.parametrize("line, opening, thing", STARTS)
def test_the_board_s_own_start_through_the_reader_is_a_start(monkeypatch, line, opening, thing):
    dev, lines = _through_the_reader(monkeypatch, _scan("HomeNet"), (line + "\r\n").encode())
    assert lines[-1] == line
    assert dev.seen_running == (thing,)


def test_the_stops_are_read_whole_as_before():
    for line in (PORTAL_STOPPED.format(0), KEYBOARD_STOPPED):
        dev = _board_after(ARMED, KEYBOARD_UP, PORTAL_UP.format("x"), Asked("badble stop"),
                           Asked("evilportal stop"), line + " now")
        assert dev.seen_running == (KEYBOARD, PORTAL), line


@pytest.mark.parametrize("line, stop, thing", [
    (PORTAL_STOPPED.format(0), "evilportal stop", PORTAL),
    (KEYBOARD_STOPPED, "badble stop", KEYBOARD)])
def test_a_stop_is_read_as_before_with_the_blanks_around_it_taken_off(line, stop, thing):
    # Only a start is held to the first column.
    up = KEYBOARD_UP if thing == KEYBOARD else PORTAL_UP.format("x")
    for given in ("  " + line, line + "  ", "\t" + line + " "):
        assert LxveOSProtocol().parse_line(given).data["stopped"][0] == thing, repr(given)
        assert _board_after(ARMED, up, Asked(stop), given).seen_running == (), repr(given)


@pytest.mark.parametrize("code", [
    "\x1b[2K", "\x1b[0;33", "[0;33m", "\x1b0;33m", "\x1b[0;33x", "\x1b[0,33m", "\x1b[a;33m",
    "x\x1b[0;33m"])
def test_the_portal_s_log_after_anything_but_a_colour_code_is_no_start(code):
    # ESP-IDF puts ESC [ , digits and semicolons and an m before a log line (esp_log.h)
    assert started([code + PORTAL_LOG]) == []
