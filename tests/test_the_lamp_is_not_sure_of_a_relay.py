"""The lamp is not sure of a board it cannot read. A connected LxveNode relays a board the app
reads only by the firmware a person named for it. Named, and able to be armed, the far board is
never known: the app takes none of its words that would make it less careful, so even its word
that it is armed may be over. Named nothing, the app reads none of the far board's state, and
says so."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import arm_gate
from src.models.device import Device
from tests.test_relayed_firmware import ws  # noqa: F401
from tests.test_the_words_for_a_node_promise_only_what_the_app_does import SAID_ARMED, SAID_NOTHING
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.test_what_a_relay_s_far_board_raises import NOT_READ

NOT_SAID = "COM9 has not said whether it is armed since it was connected. Ask it."


def node(behind: str = "", **said) -> Device:
    return Device(port="COM9", firmware="lxvenode", relayed_firmware=behind, connected=True,
                  **said)


def test_a_relay_of_lxveos_that_has_said_nothing_is_not_known_as_lxveos_is_not():
    direct = Device(port="COM9", firmware="lxveos", connected=True)
    assert arm_gate.not_known(direct) == {"port": "COM9", "why": "not_said", "words": NOT_SAID}
    assert arm_gate.not_known(node("lxveos")) == {"port": "COM9", "why": "relayed",
                                                  "words": SAID_NOTHING}


def test_a_relay_whose_far_board_nobody_named_is_not_known_and_says_why():
    assert arm_gate.not_known(node()) == {"port": "COM9", "why": "not_read", "words": NOT_READ}


def test_a_relay_whose_far_board_said_it_is_armed_is_still_not_known():
    entry = arm_gate.not_known(node("lxveos", arm_state="armed", arm_state_since=0.0))
    assert (entry["why"], entry["words"]) == ("relayed", SAID_ARMED)


@pytest.mark.parametrize("behind", ["marauder", "ghost-esp"])
def test_a_relay_of_a_firmware_with_no_arm_gate_is_read_as_that_board_is(behind):
    assert arm_gate.not_known(Device(port="COM9", firmware=behind, connected=True)) is None
    assert arm_gate.not_known(node(behind)) is None


def test_a_relay_of_a_firmware_with_no_arm_gate_that_said_it_is_armed_is_listed():
    entry = arm_gate.not_known(node("marauder", arm_state="armed", arm_state_since=0.0))
    assert entry["why"] == "relayed"


def test_a_relay_that_is_not_connected_is_not_listed():
    assert arm_gate.not_known(Device(port="COM9", firmware="lxvenode")) is None


def test_a_relay_spelled_another_way_is_not_known_all_the_same():
    spelled = Device(port="COM9", firmware="LxveNode", connected=True)
    assert arm_gate.not_known(spelled)["words"] == NOT_READ


def state(ws):  # noqa: F811
    return ws.client.get("/api/safety-state").get_json()


@pytest.mark.parametrize(("behind", "words", "armed"), [("lxveos", SAID_NOTHING, SAID_ARMED),
                                                        ("", NOT_READ, NOT_READ)])
def test_the_lamp_is_not_sure_of_a_connected_relay_whatever_its_far_board_says(
        ws, behind, words, armed):  # noqa: F811
    _device, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", behind)
    ws.start()
    said = state(ws)
    assert (said["sure"], said["armed"]) == (False, True)
    assert [entry["words"] for entry in said["not_known"]] == [words]
    conn.emit("arm state: armed")
    said = state(ws)
    assert (said["sure"], [entry["words"] for entry in said["not_known"]]) == (False, [armed])
    assert [board["port"] for board in said["armed_boards"]] == (["COM9"] if behind else [])
