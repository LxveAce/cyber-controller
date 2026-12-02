"""What a Flipper's command line prints that other devices chose, as the Flipper's table says.

A Flipper's command line runs only what the app wrote on the connection, because from firmware 1.3
on the shell starts when DTR goes high and ends when it falls. A Sub-GHz chat prints what it
receives as it came (subghz_cli.c:1050-1065), a line end among it, so a Flipper answers on a line
a device nearby can write. The other commands the table names print text that was not read:
Sub-GHz receive and decode print each decoder's text, the nfc shell has commands of its own,
``log`` prints the system log, ``storage read`` a file's bytes, and other storage commands
print stored names and labels.
"""
from __future__ import annotations

import pytest

from src.core import arm_gate, gps_tracker
from src.core.hearing import Hearing
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols import PROTOCOLS, flipper, get_protocol, lxveos
from tests import test_flipper_stop_lines as stop_lines
from tests.test_prints_from_air_by_port import _Conn, _Devices, _Pool

#: What the app writes to start each of the six, and what the table calls it.
STARTS = {
    "subghz chat": "a Sub-GHz chat",
    "subghz chat 433920000 0": "a Sub-GHz chat",
    "subghz rx": "Sub-GHz receive",
    "subghz rx 433920000 0": "Sub-GHz receive",
    "subghz decode_raw": "Sub-GHz decode",
    "subghz decode_raw /ext/subghz/a.sub": "Sub-GHz decode",
    "nfc": "the nfc shell",
    "nfc scanner": "the nfc shell",
    "log": "the system log",
    "log debug": "the system log",
    "storage read /ext/a.txt": "a file read from storage",
    "storage read_chunks /ext/a.txt 64": "a file read from storage",
    "storage list /ext": "stored names and labels",
    "storage tree /ext": "stored names and labels",
    "storage info /ext": "stored names and labels",
    "storage extract /ext/a.tar /ext/out": "stored names and labels",
}

#: What the app writes that prints nothing a device nearby chose, as the table reads it.
NOT_STARTS = ["subghz tx", "subghz tx 0074BADE 433920000 403 10 0", "subghz tx_from_file a.sub",
              "subghz", "rfid read", "rfid emulate EM4100 0102030405", "ir rx", "ir tx NEC 04 08",
              "device_info", "help", "storage write /ext/a.txt", "nfcx",
              "lognormal", "loader list", "info power", "gpio read pc0", "bt hci_info",
              "\x03\x03\x03", ""]

PORT = "COM8"


def test_the_table_names_seven_things_that_print_from_the_air_with_no_question_and_no_stop():
    table = flipper.HEARS
    assert table.questions == {} and table.stops == {} and table.restarts == frozenset()
    assert table.from_air == frozenset(set(STARTS.values()))
    assert len(table.from_air) == 7
    assert table.at_connect == "" and (table.quiet_s, table.wait_s) == (0, 0)
    assert table.air_writes is True


def test_each_command_that_starts_one_is_known_by_its_first_words():
    assert {" ".join(words): name for words, name in flipper.HEARS.starts.items()} == {
        "subghz chat": "a Sub-GHz chat", "subghz rx": "Sub-GHz receive",
        "subghz decode_raw": "Sub-GHz decode", "nfc": "the nfc shell", "log": "the system log",
        "storage read": "a file read from storage",
        "storage read_chunks": "a file read from storage",
        "storage list": "stored names and labels", "storage tree": "stored names and labels",
        "storage info": "stored names and labels", "storage extract": "stored names and labels"}


def test_the_flipper_s_parser_is_handed_its_table_and_nothing_else_of_its_own():
    assert flipper.FlipperProtocol.HEARS is flipper.HEARS
    assert PROTOCOLS["flipper"].HEARS is flipper.HEARS
    assert get_protocol("flipper").hearing.table is flipper.HEARS
    assert not hasattr(flipper, "PRINTS_FROM_AIR")
    assert not hasattr(flipper.FlipperProtocol, "prints_from_air")


def hearing_after(*commands: str) -> Hearing:
    parser = get_protocol("flipper")
    for command in commands:
        parser.note_command(command)
    return parser.hearing


def test_a_connection_where_the_app_wrote_nothing_has_nothing_that_prints_from_the_air():
    assert hearing_after().prints_from_air() == ()


@pytest.mark.parametrize("command", sorted(STARTS))
def test_a_command_that_prints_from_the_air_makes_it_not_known_what_runs(command):
    assert hearing_after(command).prints_from_air() is None


@pytest.mark.parametrize("command", NOT_STARTS)
def test_any_other_command_leaves_it_known_that_nothing_such_runs(command):
    assert hearing_after(command).prints_from_air() == ()


def test_it_stays_not_known_for_the_rest_of_the_connection():
    # Nothing the app writes ends a chat in the record: three presses end it only if the Flipper
    # took them, and the app cannot know that.
    hearing = hearing_after("subghz chat")
    for command in ("\x03\x03\x03", "device_info", "help", "subghz tx", "rfid read"):
        hearing.note(command, command.split())
        assert hearing.prints_from_air() is None
    assert hearing.prints_from_air() is None


def test_a_command_taken_back_is_still_counted_as_started():
    parser = get_protocol("flipper")
    parser.note_command("subghz rx")
    parser.forget_command("subghz rx")
    assert parser.hearing.prints_from_air() is None


def test_every_one_of_the_six_is_counted_not_only_the_first():
    for command in STARTS:
        assert hearing_after("device_info", command, "help").prints_from_air() is None


def test_a_new_connection_starts_with_a_record_of_its_own():
    hearing_after("subghz chat")
    assert get_protocol("flipper").hearing.prints_from_air() == ()


def attached(*commands: str):
    ingest = TargetIngestor(pool=_Pool(), devices=_Devices(Device(port=PORT, firmware="flipper")))
    conn = _Conn(PORT)
    ingest.attach(conn, get_protocol("flipper"))
    for command in commands:
        ingest.note_command_writing(PORT, command)
    return ingest, conn


def test_through_the_ingestor_a_flipper_s_port_is_known_to_run_nothing_until_one_is_written():
    ingest, _conn = attached()
    assert ingest.prints_from_air(PORT) == ()
    ingest.note_command_writing(PORT, "device_info")
    assert ingest.prints_from_air(PORT) == ()
    ingest.note_command_writing(PORT, "subghz chat 433920000")
    assert ingest.prints_from_air(PORT) is None


@pytest.mark.parametrize("line", [
    "Packets received 4", "Reading stopped", "Writing stopped", "Emulation stopped", "Exit chat",
    ">: ^C", ">: ", "[\x1b[32mnfc\x1b[0m]>: ^C", "Packets received \x1b[0;32m4\x1b[0m",
    " NAME: Emulation stopped", "ets Jun  8 2016 00:22:57", "ESP-ROM:esp32s2-rc4-20191025",
    "Welcome to Flipper Zero Command Line Interface!"])
def test_no_line_a_flipper_prints_starts_or_ends_anything_in_the_record(line):
    ingest, conn = attached()
    conn.feed(line)
    assert ingest.prints_from_air(PORT) == ()
    ingest, conn = attached("subghz rx")
    conn.feed(line)
    assert ingest.prints_from_air(PORT) is None


# -- what reads the table ---------------------------------------------------------------------

def test_the_firmwares_whose_line_the_air_can_write_now_hold_the_flipper():
    assert arm_gate.AIR_WRITES == {"lxveos", "flipper"}


def test_what_prints_from_the_air_in_the_gate_s_view_holds_the_flipper_s_seven():
    assert flipper.HEARS.from_air <= arm_gate.PRINTS_FROM_AIR
    assert arm_gate.PRINTS_FROM_AIR == lxveos.HEARS.from_air | flipper.HEARS.from_air
    assert len(flipper.HEARS.from_air) == 7
    assert not flipper.HEARS.from_air & set(arm_gate.STOP_LINE)


@pytest.mark.parametrize("connected", [True, False])
def test_the_gate_says_of_a_flipper_what_it_says_of_a_board_without_a_table(connected):
    flipper_board = Device(port=PORT, firmware="flipper", connected=connected)
    marauder = Device(port=PORT, firmware="marauder", connected=connected)
    assert PROTOCOLS["marauder"].HEARS is None
    assert arm_gate.not_known(flipper_board) is None
    assert arm_gate.not_known(marauder) is None
    assert arm_gate.lamp([flipper_board], 10.0) == arm_gate.lamp([marauder], 10.0) == {
        "armed_boards": [], "still_running": [], "not_known": []}
    assert arm_gate.view(flipper_board, 10.0) == {
        **arm_gate.view(marauder, 10.0), "supports_arm": False}
    assert arm_gate.before_attack(flipper_board, "subghz tx", 10.0) == arm_gate.DOES_NOT_KNOW
    assert arm_gate.before_attack(flipper_board, "subghz tx", 10.0) == arm_gate.before_attack(
        marauder, "subghz tx", 10.0)


@pytest.mark.parametrize("line", [line for line, _meaning in stop_lines.LINES] + [
    " NAME: Emulation stopped", "x", "[0m", "evil-portal up: OPEN AP \"x\"",
    "karma AP up as \"x\"", "LXVEOS/1 arm state=safe", "arm state: safe"])
def test_a_flipper_s_parser_says_of_no_line_that_something_started_or_ended(line):
    # The gate is handed what a board runs only by an event of those kinds, so a Flipper's
    # six names never reach it, and its table needs no stop line for them.
    event = get_protocol("flipper").parse_line(line)
    assert event is None or event.event_type == "info"


# -- the position a Flipper's port gives ------------------------------------------------------

#: A GGA sentence with a valid checksum, as a GPS module on another board prints it.
GGA = "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47"


def fix_from(*commands: str):
    ingest, _conn = attached(*commands)
    tracker = gps_tracker.GpsTracker(ingest.prints_from_air, clock=lambda: 0.0)
    tracker.update(GGA, PORT)
    return tracker.snapshot()


def test_a_position_from_a_flipper_s_port_is_sure_while_nothing_that_prints_from_the_air_ran():
    said = fix_from("device_info")
    assert said["has_fix"] is True and said["sure"] is True and "why" not in said


def test_a_position_from_a_flipper_s_port_is_not_sure_once_one_was_written():
    said = fix_from("subghz chat 433920000")
    assert said["sure"] is False
    assert said["why"] == (
        f"The position came from {PORT}. The app does not know what {PORT} is running. If it "
        "prints what other devices send, a device nearby could have sent this position as a name.")
