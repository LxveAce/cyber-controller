"""Simulated boards on simulated ports: the connection that stands in for a serial port, the
Marauder model, and what the app makes of both.

The gate model has its own file, ``test_sim_gate.py``. CL is ``CommandLine.cpp`` and WS is
``WiFiScan.cpp`` in ESP32 Marauder v1.20.0.
"""
from __future__ import annotations

import copy
import functools
import json
import threading
import time
from pathlib import Path

import pytest
import serial
import serial.tools.list_ports

from src.config import settings as app_settings
from src.core import device_manager as dm_module
from src.core.cross_comm import EventBus, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager, Origin, PortState, SendRefused
from src.core.flash_engine import FlashEngine
from src.core.serial_handler import ConnectionState
from src.models.device import Device
from src.protocols.marauder import MarauderProtocol
from tests.support.sim_devices import SimConnection, plug
from tests.support.sim_gate import PROMPT, BootLog, Gate, Silent, wrong_line
from tests.support.sim_marauder import BLUETOOTH_START
from tests.support.sim_marauder import (
    ARP_BANNER,
    ARP_START,
    HELP,
    PING_BANNER,
    PING_START,
    PORT_BANNER,
    PORTS_START,
    QUIET_STREET,
    SCANALL_START,
    SERVICE_START,
    STOP_LINE,
    AccessPoint,
    Lan,
    LanHost,
    Marauder,
    Station,
)

PERSON = Origin.PERSON
FIXTURE = Path(__file__).parent / "fixtures" / "marauder" / "v1_20_0_lines.json"


def heard(conn):
    """Collect what the connection delivers."""
    lines: list[str] = []
    conn.on_line(lines.append)
    return lines


def wait_until(check, what, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.005)
    pytest.fail(f"timed out waiting for {what}")


def lines_of(printed):
    return [item.line for item in printed if item.line]


# ── the connection, delivering at once ────────────────────────────────

def test_a_written_line_reaches_the_board_as_bytes_with_its_terminator():
    board = Marauder()
    conn = SimConnection("SIM1", board, line_ending="\r\n")
    lines = heard(conn)
    conn.connect()

    conn.write("help\n")

    assert conn.written == ["help\r\n"]
    assert lines[0] == "#help" and lines[-1] == HELP[-1]


def test_a_control_character_is_refused_and_nothing_reaches_the_board():
    gate = Gate("hunter2")
    gate.power_on(0.0)
    conn = SimConnection("SIM1", gate)
    conn.connect()

    for text in ("two\nlines", "bell\x07", "tab\there", "\x7f"):
        with pytest.raises(ValueError):
            conn.write(text)

    assert conn.written == [] and gate.attempts_spent == 0


def test_writing_to_a_closed_port_raises_and_reaches_nothing():
    gate = Gate("hunter2")
    gate.power_on(0.0)
    conn = SimConnection("SIM1", gate)

    with pytest.raises(RuntimeError):
        conn.write("help")
    conn.connect()
    conn.disconnect()
    with pytest.raises(RuntimeError):
        conn.write("help")

    assert gate.attempts_spent == 0


def test_an_empty_line_is_not_delivered():
    # The serial reader drops them (serial_handler.py, the reader loop). The gate prints one
    # in front of its prompt.
    conn = SimConnection("SIM1", Gate("hunter2"))
    lines = heard(conn)
    conn.connect()

    conn.power_on()

    assert lines == [PROMPT]


def test_opening_the_port_does_not_restart_the_board_and_closed_ports_hear_nothing():
    conn = SimConnection("SIM1", Gate("hunter2"))
    lines = heard(conn)

    conn.power_on()                    # it boots with nobody listening
    conn.connect()
    assert lines == [], "the prompt went by before the port was open"

    conn.disconnect()
    conn.typed(b"nope\n")
    conn.connect()
    assert lines == [] and conn.board.attempts_spent == 1


def test_bytes_typed_from_somewhere_else_reach_the_board_and_are_not_the_apps_writes():
    conn = SimConnection("SIM1", Gate("hunter2"))
    lines = heard(conn)
    conn.connect()

    conn.typed(b"nope\n")

    assert lines == [wrong_line(4)] and conn.written == []


def test_a_listener_that_raises_does_not_stop_the_others():
    conn = SimConnection("SIM1", Gate("hunter2"))
    conn.on_line(lambda line: 1 / 0)
    lines = heard(conn)
    conn.connect()

    conn.power_on()

    assert lines == [PROMPT]
    assert [type(error) for error in conn.listener_errors] == [ZeroDivisionError]


def test_state_listeners_are_told_when_the_port_opens_and_closes():
    conn = SimConnection("SIM1", Silent())
    states = []
    conn.on_state_change(states.append)

    conn.connect()
    conn.disconnect()

    assert states == [ConnectionState.CONNECTED, ConnectionState.DISCONNECTED]


def test_advance_moves_a_board_that_prints_by_itself():
    board = Marauder(row_seconds=1.0)
    conn = SimConnection("SIM1", board)
    lines = heard(conn)
    conn.connect()
    conn.write("scanall")
    del lines[:]

    conn.advance(2.5)
    assert len(lines) == 2
    conn.advance(10)
    assert len(lines) == len(QUIET_STREET)


# ── the connection, delivering on its own thread ──────────────────────

@pytest.fixture
def threaded():
    made = []

    def make(board, **options):
        conn = SimConnection("SIM1", board, speed=options.pop("speed", 400), **options)
        made.append(conn)
        return conn
    yield make
    for conn in made:
        conn.close()
        assert conn.listener_errors == []


def test_lines_come_on_the_connections_thread_in_the_boards_order(threaded):
    gate = Gate("hunter2", max_attempts=9)
    conn = threaded(gate)
    got: list[tuple[str, str]] = []
    conn.on_line(lambda line: got.append((threading.current_thread().name, line)))
    conn.connect()
    conn.power_on()

    conn.write("nope")
    conn.write("SM_STATUS")          # read after the backoff, so printed after the refusal

    wait_until(lambda: len(got) == 3, "three lines")
    assert [line for _thread, line in got] == [PROMPT, wrong_line(8), gate.status_line()]
    assert {thread for thread, _line in got} == {"sim-SIM1"}


def test_a_line_is_not_delivered_before_its_time(threaded):
    gate = Gate("hunter2")
    conn = threaded(gate, speed=5)          # the half second of backoff takes a tenth
    lines = heard(conn)
    conn.connect()
    conn.power_on()
    wait_until(lambda: lines == [PROMPT], "the prompt")

    started = time.monotonic()
    conn.write("nope")
    conn.write("SM_STATUS")
    wait_until(lambda: len(lines) == 3, "the status line")

    assert time.monotonic() - started >= 0.09


def test_a_scan_prints_rows_as_time_passes_with_nothing_written(threaded):
    board = Marauder()
    conn = threaded(board)
    lines = heard(conn)
    conn.connect()

    conn.write("scanall")

    wait_until(lambda: len(lines) == 2 + len(QUIET_STREET), "the rows")
    assert conn.written == ["scanall\n"]
    assert lines[1] == SCANALL_START and lines[2].startswith("> -52 Ch: 6 ")


def test_advance_also_moves_a_threaded_board(threaded):
    conn = threaded(Marauder(row_seconds=3600.0), speed=1)
    lines = heard(conn)
    conn.connect()
    conn.write("scanall")
    wait_until(lambda: len(lines) == 2, "the start line")

    conn.advance(3600.0 * len(QUIET_STREET))

    wait_until(lambda: len(lines) == 2 + len(QUIET_STREET), "the rows")


def test_what_a_board_printed_before_its_port_was_opened_is_not_heard_later(threaded):
    # A prompt that went by with nobody listening must not turn up when the port opens: the app
    # would take the board for one that is asking now.
    gate = Gate("hunter2")
    conn = threaded(BootLog(["boot"], gate, seconds=2.0), speed=1)
    lines = heard(conn)
    conn.power_on()
    conn.advance(10)

    conn.connect()
    conn.write("SM_STATUS")

    wait_until(lambda: lines, "the status line")
    assert lines == [gate.status_line()]


def test_a_port_opened_while_the_board_starts_hears_the_rest_of_it(threaded):
    conn = threaded(BootLog(["one", "two", "three", "four"], Gate("hunter2"), seconds=4.0),
                    speed=1)
    lines = heard(conn)
    conn.power_on()
    conn.advance(1.5)               # "one" and "two" went by

    conn.connect()
    conn.advance(10)

    wait_until(lambda: len(lines) == 3, "the rest of the boot")
    assert lines == ["three", "four", PROMPT]


def test_a_reset_discards_what_the_board_had_still_to_print(threaded):
    conn = threaded(BootLog(["one", "two", "three", "four"], Gate("hunter2"), seconds=4.0),
                    speed=1)
    lines = heard(conn)
    conn.connect()
    conn.power_on()
    wait_until(lambda: lines == ["one"], "the first line")

    conn.power_on()                 # reset in the middle of the log
    conn.advance(10)

    wait_until(lambda: PROMPT in lines, "the prompt")
    assert lines == ["one", "one", "two", "three", "four", PROMPT]


def test_a_closed_connection_delivers_nothing_more():
    conn = SimConnection("SIM1", Marauder(), speed=400)
    lines = heard(conn)
    conn.connect()
    conn.write("scanall")

    conn.close()
    seen = len(lines)
    time.sleep(0.05)

    assert len(lines) == seen and not conn._thread.is_alive()


# ── where the app looks for ports ─────────────────────────────────────

def test_the_port_scan_lists_the_simulated_boards_and_nothing_else(monkeypatch):
    plug({"SIM1": Marauder(), "SIM2": Gate("hunter2")}, monkeypatch.setattr)

    found = DeviceManager.scan_ports()

    assert [device.port for device in found] == ["SIM1", "SIM2"]
    assert all("Simulated" in device.name for device in found)


def test_the_manager_opens_the_simulated_connection_and_no_real_port_can_be_opened(monkeypatch):
    conns = plug({"SIM1": Marauder()}, monkeypatch.setattr)
    manager = DeviceManager(identify_on_connect=lambda: False)
    manager.add_device(Device(port="SIM1"))
    manager.add_device(Device(port="NOT-A-PORT"))

    assert manager.open_connection("SIM1") is conns["SIM1"]
    assert conns["SIM1"].is_connected
    with pytest.raises(serial.SerialException, match="not a simulated port"):
        manager.open_connection("NOT-A-PORT")
    # The refusal has to be the plug's own. A real open of a missing port fails too, and a test
    # that settled for that would let the guard be removed unnoticed.
    with pytest.raises(serial.SerialException, match="no real serial port is opened"):
        serial.Serial("NOT-A-PORT")


def test_a_simulated_text_board_has_no_byte_channel(monkeypatch):
    gate = Gate("hunter2")
    gate.power_on(0.0)
    conns = plug({"SIM1": gate}, monkeypatch.setattr)
    manager = DeviceManager(identify_on_connect=lambda: False)
    manager.add_device(Device(port="SIM1"))
    conn = manager.open_connection("SIM1")

    with pytest.raises(SendRefused):
        manager.send_bytes("SIM1", conn, b"\x94\xc3\x00\x00", origin=PERSON)

    assert conns["SIM1"].written == [] and gate.attempts_spent == 0


def test_unplugging_is_the_end_of_the_test(monkeypatch):
    real = serial.tools.list_ports.comports, dm_module.SerialConnection, serial.Serial
    with monkeypatch.context() as patch:
        plug({"SIM1": Silent()}, patch.setattr)
        assert dm_module.SerialConnection is not real[1]
    assert (serial.tools.list_ports.comports, dm_module.SerialConnection, serial.Serial) == real


# ── the hazard, through the real device manager ───────────────────────

@pytest.fixture
def rack(monkeypatch):
    """Plug boards in and give back a manager that has them registered."""
    def rack_(boards, **options):
        conns = plug(boards, monkeypatch.setattr, **options)
        manager = DeviceManager(identify_on_connect=lambda: False)
        for device in manager.scan_ports():
            manager.add_device(device)
        return manager, conns
    return rack_


def test_connecting_to_a_gate_that_booted_earlier_sends_nothing_and_looks_idle(rack):
    gate = Gate("hunter2")
    gate.power_on(0.0)
    manager, conns = rack({"SIM1": gate})

    manager.open_connection("SIM1")

    assert manager.listen("SIM1", settle=0.05) is PortState.UNKNOWN
    assert conns["SIM1"].written == [] and gate.attempts_spent == 0


def test_identify_on_that_gate_costs_an_attempt(rack):
    # This documents the hazard. A gate that printed its prompt before the port opened is
    # silent, so the app cannot tell it from an idle board, and the probe's first line is read
    # as a password. The refusal then gates the port, which stops the second line.
    gate = Gate("hunter2")
    gate.power_on(0.0)
    manager, conns = rack({"SIM1": gate})
    manager.open_connection("SIM1")

    result = manager.identify("SIM1", origin=PERSON, timeout=0.2, settle=0)

    assert conns["SIM1"].written == ["help\n"]
    assert gate.attempts_spent == 1
    assert result.gated and not result.identified
    assert manager.port_state("SIM1") is PortState.GATED
    assert manager.gate("SIM1").attempts_left == 4


def test_a_board_that_is_still_starting_shows_its_gate_once_it_is_up(rack):
    gate = Gate("hunter2")
    board = BootLog(["ets Jul 29 2019 12:21:46", "rst:0x1 (POWERON_RESET),boot:0x13"], gate,
                    seconds=2.0)
    manager, conns = rack({"SIM1": board}, speed=400)
    try:
        manager.open_connection("SIM1")
        conns["SIM1"].power_on()

        assert manager.listen("SIM1", settle=5) is PortState.GATED
        assert manager.gate("SIM1").prompt == PROMPT
        assert conns["SIM1"].written == [] and gate.attempts_spent == 0
    finally:
        conns["SIM1"].close()


# ── the Marauder model ────────────────────────────────────────────────

def session(board, *steps):
    """Run (time, bytes) steps and return every line the board printed, as a reader frames
    them: no empty lines."""
    out = []
    for now, data in steps:
        out += lines_of(board.write(data, now) if data is not None else board.due(now))
    return out


def test_the_banner_names_the_firmware_and_its_version():
    """CL:62-68."""
    assert lines_of(Marauder().power_on(0.0)) == [
        "--------------------------------", "         ESP32 Marauder      ",
        "            v1.20.0", "       By: justcallmekoko", "--------------------------------"]


def test_each_command_is_echoed_and_the_prompt_comes_in_front_of_the_next_line():
    """CL:270 echoes. CL:85-86 prints the prompt with no line end after every command."""
    board = Marauder()
    board.power_on(0.0)

    assert session(board, (1.0, b"stopscan\n")) == ["> #stopscan", STOP_LINE]
    assert session(board, (2.0, b"stopscan\n")) == ["> #stopscan", STOP_LINE]


def test_an_empty_line_prints_nothing_and_no_prompt():
    """CL:265 returns before the echo, and CL:85 prints no prompt for it."""
    board = Marauder()

    assert session(board, (1.0, b"\n"), (2.0, b"  \r\n")) == []
    assert session(board, (3.0, b"stopscan\n")) == ["#stopscan", STOP_LINE]


def test_help_prints_the_firmwares_own_list_and_identifies_it():
    """CL:277-369. The app knows a Marauder by `scanall` and `sniffpmkid` in that list."""
    board = Marauder()

    out = session(board, (1.0, b"help\n"))

    assert out == ["#help", *HELP]
    assert HELP[0] == "============ Commands ============" and HELP[-1] == "=" * 34
    assert "scanall" in HELP and len(HELP) == 70
    assert any(MarauderProtocol().identify(line) for line in out)


def test_a_line_with_cr_lf_is_trimmed_and_one_without_lf_is_read_after_a_second():
    """CL:74-78: read to LF, then trim. The Stream read gives up after its one second."""
    board = Marauder()

    assert session(board, (1.0, b"stopscan\r\n")) == ["#stopscan", STOP_LINE]
    assert session(board, (2.0, b"stops"), (2.5, b"can")) == []
    out = board.due(3.0)
    assert [(item.at, item.line) for item in out] == [(3.0, "> #stopscan"), (3.0, STOP_LINE)]


def test_scanall_prints_each_sighting_once_in_the_formats_of_the_firmware():
    """CL:985-986 start line. WS:7582-7678 access point rows. WS:7791-7807 station rows."""
    board = Marauder(row_seconds=1.0)

    out = session(board, (10.0, b"scanall\n"), (99.0, None))

    assert out == [
        "#scanall", SCANALL_START,
        "> -52 Ch: 6 02:00:00:aa:bb:01 ESSID: HomeNet 11 04 ",
        "-61 Ch: 11 02:00:00:aa:bb:02 ESSID: Cafe Guest 1A FF ",
        "1: ap: 02:00:00:aa:bb:01 -> sta: 02:00:00:cc:dd:01",
        "-80 Ch: 3 02:00:00:aa:bb:04 ESSID:  02:00:00:aa:bb:04 11 04 ",
        "2: sta: 02:00:00:cc:dd:02 -> ap: 02:00:00:aa:bb:02",
    ]
    assert [ap.bssid for ap in board.access_points] == [
        "02:00:00:aa:bb:01", "02:00:00:aa:bb:02", "02:00:00:aa:bb:04"]
    assert board.due(1000.0) == [], "each sighting is printed once"


def test_rows_come_one_at_a_time():
    board = Marauder(row_seconds=2.0)
    board.write(b"scanall\n", 10.0)

    assert [item.at for item in board.due(15.0)] == [12.0, 14.0]
    assert [item.at for item in board.due(16.0)] == [16.0]


def test_a_scanall_during_a_scan_is_echoed_and_ignored():
    """CL:759: the scan commands are inside `if (!wifi_scan_obj.scanning())`. The echo is not."""
    board = Marauder(row_seconds=1.0)
    session(board, (10.0, b"scanall\n"), (12.5, None))

    out = session(board, (12.6, b"scanall\n"), (99.0, None))

    assert out[0] == "#scanall" and SCANALL_START not in out
    assert len(board.access_points) == 3, "the list was not started again"


def test_stopscan_ends_the_rows_and_a_new_scanall_starts_the_list_again():
    """CL:374-392. WS:4410 makes a new access point list. The station list is kept."""
    board = Marauder(row_seconds=1.0)
    session(board, (10.0, b"scanall\n"), (13.5, None))
    assert len(board.access_points) == 2 and len(board.stations) == 1

    assert session(board, (13.6, b"stopscan\n"), (99.0, None)) == ["#stopscan", STOP_LINE]

    out = session(board, (100.0, b"scanall\n"), (199.0, None))
    assert out[:2] == ["> #scanall", SCANALL_START]
    assert len([row for row in out if "ESSID:" in row]) == 3, \
        "the list is new, so the two access points of the first scan are printed again"
    assert [row for row in out if " -> " in row] == [
        "2: sta: 02:00:00:cc:dd:02 -> ap: 02:00:00:aa:bb:02"], "the first station is known"
    assert len(board.access_points) == 3 and len(board.stations) == 2


def test_an_access_point_the_board_could_not_keep_has_no_capability_bytes_and_no_place():
    """WS:7631-7676."""
    board = Marauder([AccessPoint("02:00:00:aa:bb:05", "NoRoom", 9, -75, kept=False),
                      AccessPoint("02:00:00:aa:bb:01", "HomeNet", 6, -52)], row_seconds=1.0)

    out = session(board, (0.0, b"scanall\n"), (9.0, None))

    assert out[2:] == ["> -75 Ch: 9 02:00:00:aa:bb:05 ESSID: NoRoom ",
                       "-52 Ch: 6 02:00:00:aa:bb:01 ESSID: HomeNet 11 04 "]
    assert [ap.name for ap in board.access_points] == ["HomeNet"]


def test_a_station_of_an_access_point_that_is_not_listed_prints_nothing():
    board = Marauder([Station("02:00:00:cc:dd:09", ap="02:00:00:aa:bb:77"),
                      Station("ff:ff:ff:ff:ff:ff", ap="02:00:00:aa:bb:77")], row_seconds=1.0)

    assert session(board, (0.0, b"scanall\n"), (9.0, None)) == ["#scanall", SCANALL_START]


def test_a_command_the_model_does_not_know_is_echoed_and_set_aside():
    board = Marauder()

    assert session(board, (1.0, b"clearlist -a\n")) == ["#clearlist -a"]
    assert board.unmodelled == ["clearlist -a"]


def test_a_restart_empties_both_lists():
    board = Marauder(row_seconds=1.0)
    session(board, (0.0, b"scanall\n"), (9.0, None))

    board.power_on(20.0)

    assert board.access_points == [] and board.stations == [] and not board.scanning


def test_the_rows_are_the_ones_the_parser_fixture_was_built_from():
    """The fixture of unit M1 and this model were both read from the source. They must agree."""
    fixture = {entry["what"]: entry["line"] for entry in json.loads(
        FIXTURE.read_text(encoding="utf-8"))["lines"]}
    board = Marauder([
        AccessPoint("02:00:00:aa:bb:01", "HomeNet", 6, -52),
        AccessPoint("02:00:00:aa:bb:02", "Cafe Guest", 11, -61, capability=(0x1A, 0xFF)),
        AccessPoint("02:00:00:aa:bb:03", "Room 12 34", 1, -70, capability=(0x31, 0x04)),
        AccessPoint("02:00:00:aa:bb:04", "", 3, -80),
        AccessPoint("02:00:00:aa:bb:05", "NoRoom", 9, -75, kept=False),
        Station("02:00:00:cc:dd:08", ap="02:00:00:aa:bb:02"),
        Station("02:00:00:cc:dd:09", ap="02:00:00:aa:bb:02"),
        Station("02:00:00:cc:dd:01", ap="02:00:00:aa:bb:01"),
        Station("02:00:00:cc:dd:02", ap="02:00:00:aa:bb:01", from_ap=False),
    ], row_seconds=1.0)

    rows = session(board, (0.0, b"scanall\n"), (99.0, None))[2:]

    assert rows[0] == fixture["a prompt printed without a line end can come first"]
    assert rows[0][2:] == fixture["scanall access point with its two capability bytes"]
    assert rows[1] == fixture["capability bytes are hex, so A to F are not part of the name"]
    assert rows[2] == fixture["a name that ends in two numbers keeps them"]
    assert rows[3] == fixture["a hidden name is printed as the address, and is no name"]
    assert rows[4] == fixture[
        "without the two bytes the firmware did not keep it, so it has no number"]
    assert rows[7] == fixture["station seen as the receiver"]
    assert rows[8] == fixture["station seen as the sender"]


# ── what the app's own parser makes of the model ──────────────────────

def test_the_parser_gives_each_access_point_its_place_in_the_boards_list():
    # A row the board did not keep ends the numbering, so it comes last here.
    air = [
        AccessPoint("02:00:00:aa:bb:01", "HomeNet", 6, -52),
        AccessPoint("02:00:00:aa:bb:04", "", 3, -80),
        AccessPoint("02:00:00:aa:bb:02", "Cafe Guest", 11, -61, capability=(0x1A, 0xFF)),
        AccessPoint("02:00:00:aa:bb:05", "NoRoom", 9, -75, kept=False),
        Station("02:00:00:cc:dd:01", ap="02:00:00:aa:bb:01"),
        Station("02:00:00:cc:dd:02", ap="02:00:00:aa:bb:02", from_ap=False),
    ]
    board = Marauder(air, row_seconds=1.0)
    parser = MarauderProtocol()
    lines = lines_of(board.power_on(0.0))
    parser.note_command("scanall")
    lines += session(board, (1.0, b"scanall\n"), (99.0, None))

    events = [event for event in map(parser.parse_line, lines) if event is not None]

    kinds = [event.event_type for event in events]
    assert kinds.count("ap_list_restarted") == 1
    found = {event.data["bssid"]: event.data for event in events if event.event_type == "ap_found"}
    assert set(found) == {ap.bssid for ap in air if isinstance(ap, AccessPoint)}
    for place, ap in enumerate(board.access_points):
        assert found[ap.bssid]["index"] == place, ap.name
        assert found[ap.bssid]["ssid"] == ap.name and found[ap.bssid]["rssi"] == ap.rssi
    assert "index" not in found["02:00:00:aa:bb:05"], "the board did not keep it"
    clients = [event.data for event in events if event.event_type == "client_found"]
    assert [(c["client_mac"], c["ap_mac"]) for c in clients] == [
        ("02:00:00:cc:dd:01", "02:00:00:aa:bb:01"), ("02:00:00:cc:dd:02", "02:00:00:aa:bb:02")]
    assert not [event for event in events if event.event_type in ("error", "unknown")]


def test_a_scan_the_host_did_not_start_gives_no_places():
    # Someone typed scanall at the board from another program. The parser saw no command of
    # the host's, so it cannot know the list started again.
    board = Marauder(row_seconds=1.0)
    parser = MarauderProtocol()

    events = [parser.parse_line(line)
              for line in session(board, (1.0, b"scanall\n"), (99.0, None))]

    found = [event.data for event in events if event and event.event_type == "ap_found"]
    assert len(found) == 3 and not any("index" in data for data in found)


# ── through the real app ──────────────────────────────────────────────

@pytest.fixture
def workspace(monkeypatch, tmp_path):
    """The web app with simulated boards plugged in and a signed-in client."""
    pytest.importorskip("flask")
    from src.ui.web import app as webapp

    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    state = copy.deepcopy(app_settings.DEFAULTS)
    monkeypatch.setattr(app_settings, "load_settings", lambda: copy.deepcopy(state))
    apps = []

    def start(boards, **options):
        conns = plug(boards, monkeypatch.setattr, **options)
        manager = DeviceManager()
        for name, kwargs in (("listen", {"settle": 0.02}), ("unlock_gate", {"settle": 0.02}),
                             ("identify", {"settle": 0, "timeout": 0.2})):
            monkeypatch.setattr(manager, name, functools.partial(getattr(manager, name), **kwargs))
        bus = EventBus()
        pool = TargetPool(bus)
        hub = CrossCommHub(manager, bus, pool)      # it reads each board's lines into the pool
        app, _sio = webapp.create_app(manager, FlashEngine(), bus, pool, auto_router=hub.router)
        apps.append(app)
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"

        def post(path, body):
            return client.post(path, json=body, headers={"X-CSRF-Token": "tok"})
        return client, post, conns
    yield start
    for app in apps:
        app.extensions["cc_begin_close"]()


def test_the_app_lists_connects_identifies_and_scans_a_simulated_marauder(workspace):
    board = Marauder(row_seconds=1.0)
    client, post, conns = workspace({"SIM1": board})

    listed = {row["port"]: row for row in client.get("/api/devices").get_json()}
    assert "SIM1" in listed and listed["SIM1"]["connected"] is False

    assert post("/api/connect", {"port": "SIM1"}).status_code == 200
    assert conns["SIM1"].written == [], "connecting sent nothing"
    identified = post("/api/device/identify", {"port": "SIM1"}).get_json()
    assert identified["identified"] is True and identified["firmware"] == "marauder"

    assert post("/api/command", {"port": "SIM1", "command": "scanall"}).status_code == 200
    conns["SIM1"].advance(60)

    targets = client.get("/api/targets").get_json()
    places = {target["mac"]: target.get("extra", {}).get("index") for target in targets
              if target["target_type"] == "ap"}
    assert places == {ap.bssid: place for place, ap in enumerate(board.access_points)}
    assert sorted(target["mac"] for target in targets if target["target_type"] == "client") == [
        "02:00:00:cc:dd:01", "02:00:00:cc:dd:02"]
    assert board.unmodelled == [] or board.unmodelled == ["status"]


def test_the_app_unlocks_a_gate_and_reaches_the_marauder_behind_it(workspace):
    behind = Marauder(row_seconds=1.0)
    gate = Gate("sm_secret", behind=behind)
    client, post, conns = workspace({"SIM1": gate})
    post("/api/connect", {"port": "SIM1"})
    conns["SIM1"].power_on()

    assert post("/api/device/gate-unlock", {"port": "SIM1", "password": "nope"}).get_json()[
        "status"] == "refused"
    assert post("/api/device/gate-unlock", {"port": "SIM1", "password": "sm_secret"}).get_json()[
        "unlocked"] is True
    assert post("/api/device/identify", {"port": "SIM1"}).get_json()["identified"] is True
    post("/api/command", {"port": "SIM1", "command": "scanall"})
    conns["SIM1"].advance(60)

    assert gate.attempts_spent == 1, "one wrong password was typed"
    assert not gate.erased and len(behind.access_points) == 3
    assert len([t for t in client.get("/api/targets").get_json() if t["target_type"] == "ap"]) == 3


# ── the Marauder model's Bluetooth scan ───────────────────────────────

def test_a_bluetooth_scan_on_a_build_with_a_screen_prints_a_row_to_a_line():
    """CL:1391 start line. WS:1437-1463 rows: one for each device, by its name or else its
    address. A device heard again prints nothing (WS:1404-1414)."""
    board = Marauder(row_seconds=1.0, screen=True)

    out = session(board, (10.0, b"sniffbt\n"), (99.0, None))

    assert out == ["#sniffbt", BLUETOOTH_START, "> -60 Device: Tracker",
                   "-72 Device: 02:00:00:ee:ff:02"]
    assert [device.address for device in board.ble_devices] == [
        "02:00:00:ee:ff:01", "02:00:00:ee:ff:02"]
    assert board.access_points == [], "a Bluetooth scan heard the Wi-Fi air"


def test_a_build_with_no_screen_prints_bluetooth_rows_with_no_line_end():
    """WS:1455-1469: the line end is inside #ifdef HAS_SCREEN. The rows reach a reader in
    front of the next line the board ends, which here is the echo of the stop."""
    board = Marauder(row_seconds=1.0)

    assert session(board, (10.0, b"sniffbt\n"), (99.0, None)) == ["#sniffbt", BLUETOOTH_START]
    assert session(board, (100.0, b"stopscan\n")) == [
        "> -60 Device: Tracker-72 Device: 02:00:00:ee:ff:02#stopscan", STOP_LINE]
    assert board.scanning is False


def test_a_stop_on_a_build_with_a_screen_prints_the_size_of_its_buffer_first():
    """WS:3352, in front of CL:392."""
    board = Marauder(row_seconds=1.0, screen=True)
    session(board, (10.0, b"scanall\n"))

    assert session(board, (10.5, b"stopscan\n")) == ["> #stopscan", "0", STOP_LINE]


def test_a_bluetooth_scan_does_not_start_while_a_scan_runs_and_a_typed_one_is_not_modelled():
    """CL:759 holds for sniffbt too. The forms with -t are other scans with other rows."""
    board = Marauder(row_seconds=1.0, screen=True)
    session(board, (10.0, b"scanall\n"))

    out = session(board, (10.1, b"sniffbt\n"), (10.2, b"sniffbt -t airtag\n"), (10.9, None))

    assert out == ["> #sniffbt", "> #sniffbt -t airtag"]
    assert board.unmodelled == ["sniffbt -t airtag"] and board.ble_devices == []


def test_a_wifi_scan_after_a_bluetooth_scan_hears_the_wifi_air_again():
    board = Marauder(row_seconds=1.0, screen=True)
    session(board, (10.0, b"sniffbt\n"), (20.0, None), (20.1, b"stopscan\n"))

    out = session(board, (30.0, b"scanall\n"), (99.0, None))

    assert len([row for row in out if "ESSID:" in row]) == 3 and "Device:" not in "".join(out)


# ── a scan of the network the board has joined ────────────────────────

# A /29: the addresses .17 to .22, of which .20 is the board's own.
LAN = Lan(ip="192.168.1.20", netmask="255.255.255.248", hosts=(
    LanHost("192.168.1.17", open_ports=(22, 80)),
    LanHost("192.168.1.19", ping=False),
    LanHost("192.168.1.22", open_ports=(2000,)),
))
OWN = ["IP address: 192.168.1.20", "Gateway: 192.168.1.1", "Netmask: 255.255.255.248",
       "MAC: 02:00:00:11:22:33"]


def results(lines):
    """Lines without the prompt. The firmware prints it with no line end after each command
    (CL:85-87), so the first line a scan prints by itself arrives behind it."""
    return [line.removeprefix("> ") for line in lines]


@pytest.mark.parametrize("command", ["pingscan", "arpscan", "portscan -s ssh", "portscan -a -t 0"])
def test_a_board_that_has_joined_no_network_echoes_the_command_and_does_nothing(command):
    """CL:1557: the whole block is inside `if (wifi_scan_obj.wifi_connected)`."""
    board = Marauder()

    out = session(board, (10.0, command.encode() + b"\n"), (99.0, None))

    assert out == ["#" + command] and board.scanning is False and board.unmodelled == []


def test_the_subnet_is_walked_in_order_without_the_board_s_own_address():
    """utils.h:220-230 and WS:11541-11550."""
    assert LAN.addresses() == ["192.168.1.17", "192.168.1.18", "192.168.1.19", "192.168.1.21",
                               "192.168.1.22"]
    assert len(Lan().addresses()) == 253 and "192.168.1.50" not in Lan().addresses()


def test_a_ping_sweep_prints_its_start_its_own_lease_and_each_address_that_answers():
    """CL:1560, WS:3906-3916, 11719-11740."""
    board = Marauder(lan=LAN, ping_seconds=1.0)

    at_once = session(board, (10.0, b"pingscan\n"))
    first = session(board, (10.02, None))
    not_yet = session(board, (13.0, None))
    last = session(board, (13.1, None))
    after = session(board, (999.0, None))

    assert at_once == ["#pingscan", PING_START, PING_BANNER, *OWN]
    assert first == ["> 192.168.1.17"], "an address that answers is printed at once"
    assert not_yet == [], "three addresses that do not answer take a wait each"
    assert last == ["192.168.1.22"]
    assert after == [], "the firmware prints nothing when the sweep is finished"
    assert board.ip_list == ["192.168.1.17", "192.168.1.22"]
    assert board.scanning is True, "the scan stays the board's mode until it is stopped"


def test_an_arp_sweep_prints_every_address_that_is_there_also_one_that_answers_no_ping():
    """WS:11636-11710: with fewer than ten addresses they are all read at the end."""
    board = Marauder(lan=LAN)

    at_once = session(board, (10.0, b"arpscan\n"))
    while_asking = session(board, (10.49, None))
    rest = session(board, (99.0, None))

    assert at_once == ["#arpscan", ARP_START, ARP_BANNER, *OWN]
    assert while_asking == [], "five requests of 100 ms each"
    assert rest == ["> 192.168.1.17", "192.168.1.19", "192.168.1.22"]
    assert board.ip_list == ["192.168.1.17", "192.168.1.19", "192.168.1.22"]


def test_an_arp_sweep_of_a_larger_subnet_prints_ten_addresses_at_a_time():
    lan = Lan(ip="192.168.1.30", netmask="255.255.255.224", hosts=(
        LanHost("192.168.1.2"), LanHost("192.168.1.9"), LanHost("192.168.1.11")))
    board = Marauder(lan=lan)
    session(board, (10.0, b"arpscan\n"))

    before = session(board, (11.2, None))      # nine requests and most of the tenth
    ten = session(board, (11.36, None))        # the tenth, and 250 ms more
    more = session(board, (99.0, None))

    assert (before, results(ten), more) == ([], ["192.168.1.2", "192.168.1.9"], ["192.168.1.11"])


def test_a_service_sweep_prints_each_address_that_is_there_and_each_port_that_is_open():
    """CL:1640-1660, WS:11760-11770."""
    board = Marauder(lan=LAN)

    at_once = session(board, (10.0, b"portscan -s ssh\n"))
    rest = session(board, (99.0, None))

    assert at_once == ["#portscan -s ssh", SERVICE_START, PORT_BANNER, *OWN]
    assert results(rest) == ["192.168.1.17", "192.168.1.17: 22", "192.168.1.19", "192.168.1.22"]
    assert board.ip_list == [], "this sweep does not fill the board's list"


def test_the_service_is_read_in_any_case_and_an_unknown_one_starts_nothing():
    board = Marauder(lan=LAN)

    assert session(board, (10.0, b"portscan -s gopher\n"), (11.0, b"portscan -s\n"),
                   (12.0, b"portscan\n"), (50.0, None)) == [
        "#portscan -s gopher", "> #portscan -s", "> #portscan"]
    assert board.scanning is False
    assert session(board, (60.0, b"portscan -s HtTp\n"))[:2] == [
        "> #portscan -s HtTp", SERVICE_START]


def test_every_port_of_one_address_is_tried_with_a_line_at_each_thousandth():
    """CL:1617-1633, WS:11780-11801."""
    board = Marauder(lan=LAN, connect_seconds=0.001)
    session(board, (10.0, b"pingscan\n"), (20.0, None), (20.1, b"stopscan\n"))

    at_once = session(board, (30.0, b"portscan -a -t 0\n"))
    rest = results(session(board, (999.0, None)))

    assert at_once == ["> #portscan -a -t 0", PORTS_START.format("192.168.1.17"), PORT_BANNER, *OWN]
    progress = [line for line in rest if line.startswith("Checking IP: ")]
    assert len(progress) == 65 and progress[0] == "Checking IP: 192.168.1.17 Port: 1000"
    assert progress[-1] == "Checking IP: 192.168.1.17 Port: 65000"
    assert [line for line in rest if line not in progress] == ["192.168.1.17: 22",
                                                              "192.168.1.17: 80"]
    assert rest.index("192.168.1.17: 80") < rest.index(progress[0])


@pytest.mark.parametrize("command", ["portscan -a -t 2", "portscan -t 0", "portscan -a -t"])
def test_a_number_that_is_not_in_the_list_or_no_a_starts_nothing(command):
    board = Marauder(lan=LAN)
    session(board, (10.0, b"pingscan\n"), (20.0, None), (20.1, b"stopscan\n"))
    assert len(board.ip_list) == 2

    out = session(board, (30.0, command.encode() + b"\n"), (99.0, None))

    # `portscan -a -t` with nothing behind it reads the number as 0, as toInt() does.
    started = command == "portscan -a -t"
    assert (out[1:2] == [PORTS_START.format("192.168.1.17")]) is started
    assert board.scanning is started


def test_the_address_list_is_printed_with_the_number_of_each_address():
    """CL:1715-1718."""
    board = Marauder(lan=LAN)
    session(board, (10.0, b"arpscan\n"), (20.0, None))

    assert session(board, (21.0, b"list -i\n")) == [
        "#list -i", "[0] 192.168.1.17", "[1] 192.168.1.19", "[2] 192.168.1.22"]
    assert Marauder().unmodelled == [] and session(Marauder(), (1.0, b"list -i\n")) == ["#list -i"]


def test_a_stop_ends_a_scan_of_the_network_and_a_new_sweep_starts_its_list_again():
    board = Marauder(lan=LAN, ping_seconds=1.0)
    session(board, (10.0, b"pingscan\n"), (10.5, None))

    stopped = session(board, (10.6, b"stopscan\n"), (99.0, None))
    idle = board.scanning
    again = session(board, (100.0, b"arpscan\n"), (199.0, None))

    assert stopped == ["#stopscan", STOP_LINE] and idle is False
    assert results(again)[-3:] == ["192.168.1.17", "192.168.1.19", "192.168.1.22"]
    assert board.ip_list == ["192.168.1.17", "192.168.1.19", "192.168.1.22"]


def test_a_finished_sweep_that_was_not_stopped_still_keeps_other_scans_from_starting():
    """CL:759: the mode stays the scan's until stopscan, and scanall starts nothing meanwhile."""
    board = Marauder(lan=LAN)
    session(board, (10.0, b"arpscan\n"), (99.0, None))

    assert session(board, (100.0, b"scanall\n"), (150.0, None)) == ["#scanall"]
    assert session(board, (151.0, b"stopscan\n"), (152.0, b"scanall\n"))[-1] == SCANALL_START


def test_a_scan_of_the_network_takes_the_place_of_a_wifi_scan_and_prints_no_rows_of_it():
    board = Marauder(lan=LAN, row_seconds=1.0)
    session(board, (10.0, b"scanall\n"), (11.5, None))

    out = session(board, (12.0, b"arpscan\n"), (99.0, None))

    # The rows the Wi-Fi scan heard before the command come in front of its echo.
    after = results(out[out.index("#arpscan"):])
    assert "ESSID:" in "".join(out) and "ESSID:" not in "".join(after)
    assert after[-3:] == ["192.168.1.17", "192.168.1.19", "192.168.1.22"]
