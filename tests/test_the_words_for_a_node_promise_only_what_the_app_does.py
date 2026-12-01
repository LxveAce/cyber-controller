"""Behind an LxveNode the app takes no word of the far board that would make it less careful: a
relay's lines carry no seal, and anyone near either board can write "safe" or "stopped". So the
lamp never tells a person to ask that board, nor that typing a line changes what the app shows.
What the far board said that calls for care stays until the node's port is disconnected, and the
person checks the board itself. Lines are LxveOS's as lxveos_cli.c of 3b1c401 prints them
(:1881, :1967, :2007)."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import arm_gate
from src.core.device_manager import Origin
from src.models.device import Device
from tests.test_relayed_firmware import ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.test_what_a_relay_s_far_board_raises import ARMED, NOT_READ, PORTAL, STOPPED

ATTACK = 'badble "STRING hi"'
NOT_TAKEN = ("The app does not take the word of a board behind an LxveNode that it is safe or "
             "that something stopped, since anyone near either board can write that line. Check "
             "the board itself.")
STAYS = "What that board said that calls for care stays until COM9 is disconnected. "
SAID_NOTHING = ("The board behind COM9 has not said whether it is armed since it was connected. "
                + NOT_TAKEN)
SAID_ARMED = "The board behind COM9 said it is armed. " + STAYS + NOT_TAKEN
SAW_PORTAL = ("The app saw the evil portal start on the board behind COM9. Type evilportal stop "
              "in its terminal to stop it. " + STAYS + NOT_TAKEN)
ENDED = ("COM9 was running the evil portal when its connection ended, and the app did not see "
         "it stop. It may still be sending. " + NOT_TAKEN)


def node(behind: str = "lxveos", **said) -> Device:
    return Device(port="COM9", firmware="lxvenode", relayed_firmware=behind,
                  **{"connected": True, **said})


def state(ws):  # noqa: F811
    return ws.client.get("/api/safety-state").get_json()


def test_a_named_relay_that_said_nothing_is_not_told_to_ask_it():
    assert arm_gate.not_known(node()) == {"port": "COM9", "why": "relayed",
                                          "words": SAID_NOTHING}


def test_the_arm_view_of_a_node_never_tells_a_person_to_ask_it():
    for device, words in ((node(), SAID_NOTHING),
                          (node(arm_state="armed", arm_state_since=0.0), SAID_ARMED)):
        assert arm_gate.view(device, 500.0)["words"] == words


def test_an_armed_relay_stays_armed_until_its_port_is_disconnected(ws):  # noqa: F811
    device, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    ws.start()
    conn.emit(ARMED)
    ws.dm.send_text("COM9", "disarm", origin=Origin.PERSON)
    conn.emit("arm state: safe")
    said = state(ws)
    assert (device.arm_state, said["sure"], said["armed"]) == ("armed", False, True)
    assert [board["port"] for board in said["armed_boards"]] == ["COM9"]
    assert said["not_known"] == [{"port": "COM9", "why": "relayed", "words": SAID_ARMED}]
    ws.dm.close_connection("COM9")
    said = state(ws)
    assert (said["armed_boards"], [entry["why"] for entry in said["not_known"]]) == (
        [], ["ended_armed"])


def test_a_portal_behind_a_relay_is_told_how_to_stop_and_that_the_stop_is_not_taken(ws):  # noqa: F811
    device, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    ws.start()
    conn.emit(PORTAL)
    ws.dm.send_text("COM9", "evilportal stop", origin=Origin.PERSON)
    conn.emit(STOPPED)
    said = state(ws)
    assert device.seen_running == ("the evil portal",)
    assert said["not_known"] == [{"port": "COM9", "why": "not_taken",
                                  "what": ["the evil portal"], "words": SAW_PORTAL}]


@pytest.mark.parametrize("connected", [True, False])
def test_what_ran_behind_a_node_when_its_connection_ended_is_checked_at_the_board(connected):
    entry = arm_gate.not_known(node(connected=connected, running_when_ended=("the evil portal",)))
    assert (entry["why"], entry["words"]) == ("ended_running", ENDED)


def test_a_far_lxveos_word_lower_than_armed_is_never_sure_through_a_node():
    direct = Device(port="COM9", firmware="lxveos", connected=True, arm_state="safe")
    unsure = arm_gate.UNSURE.format(arm_gate.LAST_SAID["safe"], arm_gate.WHEN_CONFIRMED)
    assert arm_gate.before_attack(direct, ATTACK, 0.0) == unsure
    assert arm_gate.before_attack(node(arm_state="safe"), ATTACK, 0.0) == unsure


def test_a_node_with_nothing_named_says_what_a_person_can_truly_do(ws):  # noqa: F811
    device, _conn = ws.node()
    for name in ("generic", "nosuch"):
        with pytest.raises(ValueError):
            ws.hub.set_relayed_firmware("COM9", name)
    assert arm_gate.not_known(device) == {"port": "COM9", "why": "not_read", "words": NOT_READ}
    assert arm_gate.view(device, 0.0)["words"] == NOT_READ
