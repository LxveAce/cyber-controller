"""What an LxveOS board's printing becomes through the app's own serial reader.

The other LxveOS tests cut the board's text into lines with a copy of the reader. These feed the
bytes to ``SerialConnection``'s reader loop and the real ingestor, so a change of how the reader
cuts, decodes or frames a line shows here.

A network's name stands first in its ``scan`` row after two blanks (lxveos_cli.c:473-474), and a
name with no line end in it is no line of the board's. A name with line ends still writes whole
lines, and nothing in such a line tells it from the board's own (the firmware's to close).

Where a start can stand in a line, from the kept source and the console the board runs:

* Every start is a ``printf`` inside its command (lxveos_cli.c:2007, :2027, :2087), and the
  command runs after the console has printed a line end for the Enter that started it
  (ESP-IDF v6.0.2 linenoise.c:1163 in a terminal, :1209 in a dumb one). So a start stands at a
  line's first column, and the firmware prints no prompt before it on its line.
* The console writes the prompt as ``LOG_COLOR_I "lxveos> " LOG_RESET_COLOR`` or, in a dumb
  terminal, ``lxveos> `` (esp_console_common.c:30, :54). The prompt's colour is reset on the
  prompt's own line, and no code of LxveOS prints a colour code or a lone CR of its own. So no
  colour code or prompt stands before a printf start.
* The console writes a CR before every line end (esp_console_repl_chip.c:59, :125, :206), and
  the reader cuts at every run of CR and LF, so a CR before a start only ends the line before it.
* The portal's own log of its start is an ESP_LOGW and does begin with its colour code
  (esp_log.h, LOG_FORMAT), which a rule of the parser reads.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.core import serial_handler
from src.core.handshake import detect_firmware
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols.lxveos import LxveOSProtocol
from tests.test_bytes_are_heard import _Reads
from tests.test_lxveos_a_start_from_its_line_start import (
    KARMA,
    PORTAL,
    PORTAL_LOG,
    PORTAL_LOG_COLOURED,
    STARTS,
    _scan,
)
from tests.test_lxveos_arm_prose import ARMED, Asked, _board_after, board_time  # noqa: F401
from tests.test_lxveos_read_as_printed import STATUS, _Devices, _Kept
from tests.test_lxveos_seen_running import (
    KARMA_UP,
    KEYBOARD_UP,
    PORTAL_STOPPED,
    PORTAL_UP,
)

PORT = "NO-SUCH-PORT-FOR-A-TEST"
PROMPT = "lxveos> "
# esp_console_common.c:30: LOG_COLOR_I before the prompt and LOG_RESET_COLOR after it
PROMPT_COLOURED = "\x1b[0;32mlxveos> \x1b[0m"
# lxveos_evilportal.c:259, an ESP_LOGW of the portal's server task
CREDENTIAL_LOG = "W (61240) lxveos_evilportal: captured credential #1: user='a' pass='b'"
# lxveos_evilportal.c:339-340, as the board logs it
PORTAL_LOG_FOR = ("W (61233) lxveos_evilportal: evil-portal up: OPEN AP '{}' (ch1), captive login "
                  "at 192.168.4.1 — authorized-lab test")


def through_the_reader(monkeypatch, *reads: bytes):
    """An LxveOS board on the app's own serial reader and ingestor after it printed *reads*:
    its device, the pool, the capture list and the lines the reader handed over."""
    monkeypatch.setattr(serial_handler, "time", SimpleNamespace(monotonic=lambda: 100.0))
    dev = Device(port=PORT, firmware="lxveos")
    pool, captures = _Kept(), _Kept()
    conn = SerialConnection(PORT)
    lines: list[str] = []
    conn.on_line(lines.append)
    TargetIngestor(pool, captures, _Devices(dev)).attach(conn, LxveOSProtocol())
    conn._serial = _Reads(conn, list(reads))
    conn._set_state(ConnectionState.CONNECTED)
    conn._reader_loop()
    return dev, pool, captures, lines


def crlf(text: str) -> bytes:
    """What the console writes: a CR before every line end."""
    return text.replace("\n", "\r\n").encode()


STATUS_PRINTED = crlf(STATUS + "\n")


def seen_of(dev: Device) -> dict:
    """What the app shows of a board."""
    return {"telemetry": dict(dev.telemetry), "arm": dev.arm_state, "alert": dict(dev.last_alert),
            "alerts": dev.alert_count, "running": dev.seen_running,
            "capabilities": dev.to_dict().get("runtime_capabilities")}


@pytest.mark.parametrize("name", [
    "LXVEOS/1 status tx=0", "LXVEOS/1 status caps=0x0", "LXVEOS/1 alert kind=deauth",
    "LXVEOS/1 snapshot aps=99", "LXVEOS/1 arm state=safe", "LXVEOS/1 hs bssid=x",
    "LXVEOS/1 pcap", "LXVEOS/1 ap bssid=ab ssid=41"])
@pytest.mark.parametrize("end", ["\n", "\r\n"])
def test_a_network_named_like_an_event_line_changes_nothing_through_the_reader(
        monkeypatch, name, end):
    assert len(name.encode()) <= 32
    armed = crlf(ARMED + "\n")
    before, *_ = through_the_reader(monkeypatch, STATUS_PRINTED, armed)
    dev, pool, captures, lines = through_the_reader(
        monkeypatch, STATUS_PRINTED, armed,
        _scan("HomeNet", name, "Other").replace(b"\n", end.encode()))
    assert any(line.startswith("  " + name) for line in lines)
    assert seen_of(dev) == seen_of(before)
    assert (dev.telemetry["tx"], len(pool), len(captures)) == (True, 0, 0)


@pytest.mark.parametrize("name", ["LxveOS", "LXVEOS/1 x", "lxveos>", PROMPT, "locked"])
def test_a_network_named_like_a_line_of_lxveos_s_own_names_no_board_through_the_reader(
        monkeypatch, name):
    _, _, _, lines = through_the_reader(monkeypatch, _scan("HomeNet", name, "Other"))
    assert detect_firmware(lines) != "lxveos"
    # the status line names the board, and a name beside it adds nothing
    _, _, _, lines = through_the_reader(monkeypatch, STATUS_PRINTED, _scan(name))
    assert detect_firmware(lines) == "lxveos"
    assert [detect_firmware([line]) for line in lines].count("lxveos") == 1


def test_a_network_named_with_line_ends_still_writes_the_board_s_line_through_the_reader(
        monkeypatch):
    # Nothing in such a line tells it from the board's own: the firmware's to close.
    dev, _, _, lines = through_the_reader(
        monkeypatch, STATUS_PRINTED, _scan("\nLXVEOS/1 status tx=0\n"))
    assert "LXVEOS/1 status tx=0" in lines
    assert dev.telemetry["tx"] is False


@pytest.mark.parametrize("line, opening, thing", STARTS)
def test_a_start_at_the_first_column_is_read_after_any_line_end(monkeypatch, line, opening, thing):
    # A CR alone ends a line for the reader, as a CRLF or an LF does.
    for before in (b"\n", b"\r\n", b"\r", b"\n\n", b"\r\r\n"):
        dev, _, _, lines = through_the_reader(
            monkeypatch, _scan("HomeNet"), before + line.encode() + b"\r\n")
        assert lines[-1] == line, before
        assert dev.seen_running == (thing,), before


@pytest.mark.parametrize("line, opening, thing", STARTS)
def test_a_start_on_the_prompt_s_line_is_no_start(monkeypatch, line, opening, thing):
    # The firmware cannot print this: the console ends the prompt's line before a command runs.
    for prompt in (PROMPT, PROMPT_COLOURED, "lxveos>"):
        dev, _, _, lines = through_the_reader(monkeypatch, crlf(prompt + line + "\n"))
        assert lines == [prompt + line]
        assert dev.seen_running == (), repr(prompt)


@pytest.mark.parametrize("line", [KARMA_UP.format("HomeNet"), PORTAL_UP.format("Free_WiFi"),
                                  KEYBOARD_UP])
def test_a_start_after_a_colour_code_is_no_start(monkeypatch, line):
    # The firmware cannot print this: a log's colour ends before its line end, and the prompt's
    # before the echo. Only the portal's own log carries a colour code of its start.
    for code in ("\x1b[0m", "\x1b[0;32m", "\x1b[0;33m"):
        dev, _, _, _ = through_the_reader(monkeypatch, crlf(code + line + "\n"))
        assert dev.seen_running == (), repr(code)


@pytest.mark.parametrize("line", [PORTAL_LOG, PORTAL_LOG_COLOURED])
def test_the_portal_s_own_log_of_its_start_is_read_through_the_reader(monkeypatch, line):
    dev, _, _, _ = through_the_reader(monkeypatch, _scan("HomeNet"), crlf(line + "\n"))
    assert dev.seen_running == (PORTAL,)


def test_a_real_karma_start_is_seen_as_two_things_that_one_stop_ends(monkeypatch):
    # evilportal.c:176 starts the portal under the probed name and logs it (:339-340) before
    # lxveos_cli.c:2007 says the karma access point is up. One access point is up; the app
    # says both, which is the careful side, and both have the one stop line (:1967).
    log = PORTAL_LOG_FOR.format("HomeNet")
    printed = crlf(PROMPT_COLOURED + "evilportal karma\n"
                   "karma: listening 10s for the SSID nearby clients probe for most...\n"
                   "\x1b[0;33m" + log + "\x1b[0m\n" + KARMA_UP.format("HomeNet") + "\n")
    dev, _, _, _ = through_the_reader(monkeypatch, printed)
    assert dev.seen_running == (PORTAL, KARMA)
    stopped = _board_after(ARMED, log, KARMA_UP.format("HomeNet"), Asked("evilportal stop"),
                           PORTAL_STOPPED.format(0))
    assert stopped.seen_running == ()


def _row_cut_by_a_log_line(first: bytes, name: bytes, rest: bytes) -> bytes:
    """A row printed in pieces (lxveos_cli.c:778-789, :1062-1083) with a whole line of another
    task between its first blanks and its name."""
    return first + crlf(CREDENTIAL_LOG + "\n") + name + rest


def test_a_probed_name_set_loose_by_another_task_s_line_reads_as_a_start(monkeypatch):
    # The firmware's to close: a row of `probes` is printed in pieces, so a line of another task
    # can fall between its blanks and the name, and the name then stands at the first column.
    # The ask is one write for a row, as `scan` does (:473).
    name = b'karma AP up as "x'
    assert len(name) <= 32
    row = _row_cut_by_a_log_line(b"  ", name, b" " * 15 + b"     7  -63dB\r\n")
    dev, _, _, lines = through_the_reader(monkeypatch, row)
    assert lines[1].startswith(name.decode())
    assert dev.seen_running == (KARMA,)


def test_an_apaudit_name_set_loose_by_another_task_s_line_reads_as_a_start(monkeypatch):
    name = b'evil-portal up: OPEN AP "x'
    row = _row_cut_by_a_log_line(
        b"  [!] ", name, b"  aa:bb:cc:dd:ee:ff ch6  -50dB \xe2\x80\x94 WEP\r\n")
    dev, _, _, _ = through_the_reader(monkeypatch, row)
    assert dev.seen_running == (PORTAL,)


def test_the_same_names_in_rows_written_whole_start_nothing(monkeypatch):
    for name in (b'karma AP up as "x', b'evil-portal up: OPEN AP "x'):
        row = b"  " + name + b" " * 15 + b"     7  -63dB\r\n"
        dev, _, _, _ = through_the_reader(monkeypatch, crlf(CREDENTIAL_LOG + "\n") + row)
        assert dev.seen_running == ()
