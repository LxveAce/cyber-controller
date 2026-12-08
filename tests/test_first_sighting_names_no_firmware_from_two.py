"""A newline in a network name can forge a second firmware's help line. Ambiguous replies
leave new boards unknown, with no automatic sends and an explicit STOP ALL omission. Keep
prior identifications unproven and preserve manual choices. Marauder output follows
sim_marauder.py and upstream CommandLine.cpp v1.20.0.
"""
from __future__ import annotations

import pytest

from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import DeviceManager, NotIdentified, Origin, PortState
from src.models.device import Device
from tests.support.sim_marauder import HELP
from tests.test_broadcast import _Bus
from tests.test_identify_a_name_through_the_reader import (
    END_IDS,
    ENDS,
    PLACES,
    PORT,
    answer,
    identify,
)
from tests.test_identify_names_no_firmware_without_a_command_line import asked, row
from tests.test_identify_says_when_two_firmwares_answer import two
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


def kept(first: str, second: str, had: str) -> str:
    """What a board known to run *had* is told when *first* and *second* claim its lines."""
    return (f"{PORT} printed lines that name both {first} and {second}. A device nearby can send "
            f"a name that looks like a firmware's own line, so the app took neither and kept "
            f"{had}. This answer does not prove it.")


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
    """A board that answers ``help`` with *lines* as it is written, and nothing else."""

    def __init__(self, port: str, lines) -> None:
        super().__init__(port)
        self.lines = lines

    def write(self, text: str) -> None:
        super().write(text)
        if text.strip() == "help":
            for line in self.lines:
                self.prints(line)


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


@pytest.mark.parametrize("origin", [Origin.PERSON, Origin.IDENTIFY_ON_CONNECT])
def test_identify_through_the_manager_leaves_a_contested_board_unknown(bench, origin):
    bench.dm._identify_on_connect = lambda: True
    board = bench.plug(PORT, "", board=_Answers(PORT, CONTESTED), known=False)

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
    named = bench.plug(NAMED, "", board=_Answers(NAMED, CLEAN), known=False)
    forged = bench.plug(PORT, "", board=_Answers(PORT, CONTESTED), known=False)
    assert bench.dm.identify(NAMED, origin=Origin.PERSON, settle=0).firmware == "marauder"
    assert bench.dm.identify(PORT, origin=Origin.PERSON, settle=0).not_sure == "two"

    plan, results = stop_all(bench)

    assert [(r.port, r.status, r.command) for r in results] == [(NAMED, "sent", "stopscan")]
    assert named.wire == ["help", "status", "stopscan"]
    assert forged.wire == ["help", "status"]
    assert plan.skipped == [(PORT, "(unknown)", "firmware unknown. STOP ALL sent this board "
                                                "nothing. The board may still be transmitting.")]


def test_limit_a_board_that_kept_its_name_gets_that_name_s_stop_with_no_word_of_doubt(bench):
    # Set when it was connected, not by a person. Its own line is not in the answer, so the
    # answer proves nothing, and STOP ALL still sends GhostESP's stop as for any such board.
    board = bench.plug(PORT, "ghost-esp", board=_Answers(PORT, CONTESTED), known=False)
    result = bench.dm.identify(PORT, origin=Origin.PERSON, settle=0)
    assert (result.identified, result.not_sure) == (False, "two")
    assert bench.dm.port_state(PORT) is PortState.UNKNOWN

    plan, (sent,) = stop_all(bench)

    assert plan.skipped == []
    assert (sent.status, sent.firmware, sent.lines) == ("sent", "ghost-esp", ("stop",))
    assert board.wire == ["help", "status", "stop"]
    assert sent.detail == ""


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
