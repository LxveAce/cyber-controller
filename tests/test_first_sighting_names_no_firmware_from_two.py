"""A newline in a network name can forge a second firmware's help line. Ambiguous replies
leave new boards unknown, with no automatic sends and an explicit STOP ALL omission. Keep
prior identifications unproven and preserve manual choices. Marauder output follows
sim_marauder.py and upstream CommandLine.cpp v1.20.0.
"""
from __future__ import annotations

import pytest

from src.core.broadcast import UNPROVEN_STOP, BroadcastEngine, BroadcastVerb
from src.core.device_manager import DeviceManager, NotIdentified, Origin, PortState
from src.core.handshake import detect_firmware
from src.core.serial_handler import ConnectionState, SerialConnection
from src.models.device import Device
from src.protocols import PROTOCOL_DISPLAY_NAMES, driver_type_for
from tests.support.sim_marauder import HELP
from tests.test_broadcast import _Bus
from tests.test_bytes_are_heard import _Reads
from tests.test_identify_a_name_through_the_reader import (
    END_IDS,
    ENDS,
    PLACES,
    PORT,
    answer,
    crlf,
    identify,
    placed,
)
from tests.test_identify_names_every_kept_answer_as_before import TABLE
from tests.test_identify_names_no_firmware_without_a_command_line import asked, row
from tests.test_identify_says_when_two_firmwares_answer import kept, two
from tests.test_stop_chosen_firmware import ChoiceBoard
from tests.test_target_action_run import Bench
from tests.test_web_reform import _client, _close_apps, _creds, _ProbeConn  # noqa: F401

# _creds and _close_apps are that file's own fixtures, used here as there: the route's credentials
# and gate settings stay in a test's own folder, and each app is closed after its test.

MARAUDER = "ESP32 Marauder"
BW16 = "BW16 (RTL8720DN)"
#: Marauder's answer to ``help``, and the same with three whole lines of BW16's a name wrote.
CLEAN = ("#help", *HELP)
CONTESTED = (*CLEAN, "AT+", "AT+", "AT+")
#: A second board, named Marauder by its clean answer.
NAMED = "OTHER-PORT-FOR-A-TEST"


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("end", ENDS, ids=END_IDS)
def test_a_board_known_as_ghostesp_keeps_it_unproven(monkeypatch, end, place):
    result, device, _ = identify(monkeypatch, *answer(end + b"AT+" + end, place),
                                 device=Device(port=PORT, firmware="ghost-esp"))
    first, second = (BW16, MARAUDER) if place == "in all three" else (MARAUDER, BW16)
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "two")
    assert result.note == kept(first, second, "Ghost ESP")
    assert (device.firmware, device.fw_banner) == ("ghost-esp", "")


#: What a board is known as when no firmware is known for it, in any case of letters.
NOT_KNOWN = ["generic", "raw", "unknown", "Generic"]


@pytest.mark.parametrize("had", NOT_KNOWN)
def test_a_board_known_only_as_generic_is_named_nothing_and_told_it_was_not_named(had):
    device = Device(port=PORT, firmware=had)
    result, _ = asked(device, "AT+", *HELP)
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "two")
    assert result.note == two(MARAUDER, BW16)
    assert device.firmware == had


@pytest.mark.parametrize("had", NOT_KNOWN)
def test_a_board_known_only_as_generic_is_named_by_a_firmware_with_no_command_line(had):
    device = Device(port=PORT, firmware=had)
    result, _ = asked(device, row("[DIV]"))
    assert (result.identified, result.firmware, device.firmware) == (True, "esp32-div", "esp32-div")


def test_a_firmware_chosen_by_hand_gets_its_own_note_and_not_the_two(monkeypatch):
    device = Device(port=PORT, firmware="bruce", firmware_forced=True)
    result, device, _ = identify(monkeypatch, *answer(b"\nAT+\n", "middle"), device=device)
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "")
    assert result.note == (
        f"The answer named {MARAUDER}, but you chose Bruce. Your choice is unverified and "
        "remains in use. A name the board prints from the air could have supplied that answer.")
    assert (device.firmware, device.firmware_forced) == ("bruce", True)


class _Answers(ChoiceBoard):
    """A board that answers ``help`` with *data* as it is written, and nothing else. The app's
    own serial reader cuts the bytes into lines, as it cuts what a board prints."""

    def __init__(self, port: str, data: bytes) -> None:
        super().__init__(port)
        self.data = data
        self._reader = SerialConnection(port)
        self._reader._serial = _Reads(self._reader, [])
        self._reader._set_state(ConnectionState.CONNECTED)
        self._reader.on_line(self.prints)

    def write(self, text: str) -> None:
        super().write(text)
        if text.strip() == "help":
            self._reader._serial._reads.append(self.data)
            self._reader._stop_event.clear()
            self._reader._reader_loop()


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


@pytest.mark.parametrize("origin", [Origin.PERSON, Origin.IDENTIFY_ON_CONNECT])
def test_identify_through_the_manager_leaves_a_contested_board_unknown(bench, origin):
    bench.dm._identify_on_connect = lambda: True
    board = bench.plug(PORT, "", board=_Answers(PORT, crlf(*CONTESTED)), known=False)

    result = bench.dm.identify(PORT, origin=origin, settle=0)

    assert board.wire == ["help", "status"]
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "two")
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN
    assert bench.dm._wires[PORT].proven_at is None
    assert bench.dm.get_device(PORT).firmware == ""
    with pytest.raises(NotIdentified):
        bench.dm.send_text(PORT, "scanall", origin=Origin.AUTOMATIC)
    assert board.wire == ["help", "status"]


def stop_all(bench):
    engine = BroadcastEngine(bench.dm, _Bus())
    plan = engine.plan(BroadcastVerb.STOP_ALL)
    return plan, engine.dispatch(plan, origin=Origin.BROADCAST)


def test_stop_all_sends_nothing_to_a_board_a_forged_first_answer_left_unnamed(bench):
    named = bench.plug(NAMED, "", board=_Answers(NAMED, crlf(*CLEAN)), known=False)
    forged = bench.plug(PORT, "", board=_Answers(PORT, crlf(*CONTESTED)), known=False)
    assert bench.dm.identify(NAMED, origin=Origin.PERSON, settle=0).firmware == "marauder"
    assert bench.dm.identify(PORT, origin=Origin.PERSON, settle=0).not_sure == "two"

    plan, results = stop_all(bench)

    assert [(r.port, r.status, r.command) for r in results] == [(NAMED, "sent", "stopscan")]
    assert named.wire == ["help", "status", "stopscan"]
    assert forged.wire == ["help", "status"]
    assert plan.skipped == [(PORT, "(unknown)", "firmware unknown. STOP ALL sent this board "
                                                "nothing. The board may still be transmitting.")]


def test_limit_a_board_that_kept_its_name_gets_that_name_s_stop_and_is_told_it_is_unproven(
        bench):
    # Set when it was connected, not by a person. Its own line is not in the answer, so the
    # answer proves nothing. STOP ALL still sends GhostESP's stop as for any such board, and
    # says the app has no proof the board runs it.
    board = bench.plug(PORT, "ghost-esp", board=_Answers(PORT, crlf(*CONTESTED)), known=False)
    result = bench.dm.identify(PORT, origin=Origin.PERSON, settle=0)
    assert (result.identified, result.not_sure) == (False, "two")
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN

    plan, (sent,) = stop_all(bench)

    assert plan.skipped == []
    assert (sent.status, sent.firmware, sent.lines) == ("sent", "ghost-esp", ("stop",))
    assert board.wire == ["help", "status", "stop"]
    assert sent.detail == UNPROVEN_STOP.format(port=PORT, firmware="Ghost ESP")


def test_limit_a_board_remembered_as_bw16_that_runs_marauder_gets_bw16_s_stop_with_the_doubt(
        bench):
    # Written with Marauder since it was last seen as BW16, near a name that holds BW16's line.
    # The answer proves nothing and BW16 is kept: the app's own sends wait for proof, a person's
    # own line goes as before, and STOP ALL writes BW16's stop, which Marauder does not read,
    # and says that the app has no proof the board runs BW16.
    runs_marauder = _Answers(PORT, heard("marauder", "bw16", b"\n", "middle"))
    board = bench.plug(PORT, "bw16", board=runs_marauder, known=False)
    result = bench.dm.identify(PORT, origin=Origin.PERSON, timeout=0, settle=0)
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "two")
    assert result.note == kept(MARAUDER, BW16, BW16)
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN

    with pytest.raises(NotIdentified):
        bench.dm.send_text(PORT, "stopscan", origin=Origin.AUTOMATIC)
    assert bench.dm.send_text(PORT, "stopscan", origin=Origin.PERSON)
    plan, (sent,) = stop_all(bench)

    assert plan.skipped == []
    assert (sent.status, sent.firmware, sent.lines, sent.detail) == (
        "sent", "bw16", ("AT+STOP",), UNPROVEN_STOP.format(port=PORT, firmware=BW16))
    assert board.wire == ["help", "status", "stopscan", "AT+STOP"]


def test_the_identify_route_carries_the_note_to_a_person():
    dm = DeviceManager()
    dm.add_device(Device(port=PORT))
    conn = _ProbeConn(CONTESTED)
    dm._connections[PORT] = conn
    client = _client(dm)
    with client.session_transaction() as session:
        token = session["csrf"]

    body = client.post("/api/device/identify", json={"port": PORT},
                       headers={"X-CSRF-Token": token}).get_json()

    assert (body["identified"], body["firmware"], body["state"]) == (False, "", "unknown")
    assert body["note"] == two(BW16, MARAUDER)
    assert dm.get_device(PORT).firmware == ""


#: For each firmware with a command line that a kept answer names, the answer its board gave and
#: the one line of it that names it (the banner the table keeps for that answer). The kept
#: answers hold no more of ESP-AT's and LxveNode's than that one line, so it is their answer.
OWN = {
    "marauder": (HELP, "scanall"),
    "ghost-esp": (("GhostESP v1.0.0", "  scanwifi", "  stopscan", "  help"), "GhostESP v1.0.0"),
    "bruce": (("COMMAND: info", "Bruce v1.17", "# COMMAND: help"), "Bruce v1.17"),
    "lxveos": (("LXVEOS/1 status board=cyd fw=0.1.0 arm=safe caps=0x3", "lxveos> "),
               "LXVEOS/1 status board=cyd fw=0.1.0 arm=safe caps=0x3"),
    "lxvenode": (("LXNODE/1 link tier=lora",), "LXNODE/1 link tier=lora"),
    "bw16": (("AT+SCAN", "AT+DEAUTHIDX=ALL", "RTL_HalBleMacInit", "rltk_wlan_init: ok",
              "hci_read_rom_check", "AmebaD booting...", "[Vampire Deauther Ready]"), "AT+SCAN"),
    "esp_at": (("ready",), "ready"),
}
#: A board remembered as the first, not chosen; whose own lines it prints; whose one line a
#: name writes. Its own lines are the remembered firmware's, or the other's, which is the case
#: of a board written with another firmware since it was last seen.
CASES = [(had, runs, written) for had in OWN for other in OWN if other != had
         for runs, written in ((had, other), (other, had))]


def shown(firmware: str) -> str:
    return PROTOCOL_DISPLAY_NAMES.get(firmware, firmware)


def heard(runs: str, written: str, end: bytes, place: str) -> bytes:
    """What a board running *runs* prints in answer to ``help``, with a network's row whose name
    holds the line of *written* whole, cut by *end*, first, in the middle or last."""
    lines, _ = OWN[runs]
    first, middle, last = placed(end + OWN[written][1].encode() + end, place)
    half = len(lines) // 2
    return first + crlf(*lines[:half]) + middle + crlf(*lines[half:]) + last


def test_each_answer_is_a_kept_one_that_names_its_firmware_by_its_line():
    named = {entry["unknown"][0] for entry in TABLE.values()
             if entry["unknown"][1] and len(entry["unknown"]) == 5}
    assert set(OWN) == {firmware for firmware in named if driver_type_for(firmware) == "text-cli"}
    for firmware, (lines, line) in OWN.items():
        result, _ = asked(Device(port=PORT), *lines)
        assert (result.firmware, result.banner) == (firmware, line)


def test_the_count_alone_names_nothing_from_an_answer_two_firmwares_claim():
    for _, runs, written in CASES:
        assert detect_firmware([*OWN[runs][0], OWN[written][1]]) is None, (runs, written)


@pytest.mark.parametrize("place", ["first", "middle", "last"])
@pytest.mark.parametrize("end", ENDS, ids=END_IDS)
@pytest.mark.parametrize("had, runs, written", CASES)
def test_a_contested_answer_proves_nothing_for_the_firmware_a_board_was_known_to_run(
        bench, had, runs, written, end, place):
    board = bench.plug(PORT, had, board=_Answers(PORT, heard(runs, written, end, place)),
                       known=False)

    result = bench.dm.identify(PORT, origin=Origin.PERSON, timeout=0, settle=0)

    assert board.wire == ["help", "status"]
    assert OWN[written][1] in result.lines
    assert (result.identified, result.firmware, result.not_sure) == (False, "", "two")
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN
    assert bench.dm._wires[PORT].proven_at is None
    device = bench.dm.get_device(PORT)
    assert (device.firmware, device.firmware_forced, device.fw_banner) == (had, False, "")
    both = shown(runs), shown(written)
    assert result.note in (kept(*both, shown(had)), kept(*both[::-1], shown(had)))


@pytest.mark.parametrize("firmware", OWN)
def test_a_board_known_to_run_the_firmware_its_own_answer_names_is_proven_by_it(bench, firmware):
    lines, line = OWN[firmware]
    bench.plug(PORT, firmware, board=_Answers(PORT, crlf(*lines)), known=False)

    result = bench.dm.identify(PORT, origin=Origin.PERSON, timeout=0, settle=0)

    assert (result.identified, result.firmware, result.banner, result.note) == (
        True, firmware, line, "")
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED


@pytest.mark.parametrize("end", ENDS, ids=END_IDS)
@pytest.mark.parametrize("had, runs, written", CASES)
def test_a_firmware_chosen_by_hand_is_proven_by_its_own_line_in_a_contested_answer(
        bench, had, runs, written, end):
    bench.plug(PORT, had, board=_Answers(PORT, heard(runs, written, end, "middle")),
               known=False)
    bench.dm.set_firmware(PORT, had, forced=True)

    result = bench.dm.identify(PORT, origin=Origin.PERSON, timeout=0, settle=0)

    assert (result.identified, result.firmware, result.not_sure, result.note) == (
        True, had, "", "")
    assert bench.dm.port_state(PORT) is PortState.IDENTIFIED
    assert (bench.dm.get_device(PORT).firmware, bench.dm.get_device(PORT).firmware_forced) == (
        had, True)
