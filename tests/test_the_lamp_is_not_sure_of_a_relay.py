"""The lamp is not sure of a board it cannot read. A connected LxveNode relays a board the app
reads only by the firmware a person named for it. Named, and able to be armed, the far board is
not known until it says its state, as that board connected directly is not. Named nothing, the
app reads none of the far board's state, and says so."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import arm_gate
from src.models.device import Device
from tests.test_relayed_firmware import ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

NOT_SAID = "COM9 has not said whether it is armed since it was connected. Ask it."
NOT_READ = ("COM9 is an LxveNode. The app does not know what the board behind it runs, so it "
            "cannot say whether that board is armed. Say what it runs.")


def node(behind: str = "", **said) -> Device:
    return Device(port="COM9", firmware="lxvenode", relayed_firmware=behind, connected=True,
                  **said)


def test_a_relay_of_lxveos_that_has_said_nothing_is_not_known_as_lxveos_is():
    direct = Device(port="COM9", firmware="lxveos", connected=True)
    expected = {"port": "COM9", "why": "not_said", "words": NOT_SAID}
    assert arm_gate.not_known(direct) == expected
    assert arm_gate.not_known(node("lxveos")) == expected


def test_a_relay_whose_far_board_nobody_named_is_not_known_and_says_why():
    assert arm_gate.not_known(node()) == {"port": "COM9", "why": "not_read", "words": NOT_READ}


def test_a_relay_whose_far_board_said_a_state_is_known_by_it():
    assert arm_gate.not_known(node("lxveos", arm_state="armed", arm_state_since=0.0)) is None


@pytest.mark.parametrize("behind", ["marauder", "ghost-esp"])
def test_a_relay_of_a_firmware_with_no_arm_gate_is_read_as_that_board_is(behind):
    assert arm_gate.not_known(Device(port="COM9", firmware=behind, connected=True)) is None
    assert arm_gate.not_known(node(behind)) is None


def test_a_relay_that_is_not_connected_is_not_listed():
    assert arm_gate.not_known(Device(port="COM9", firmware="lxvenode")) is None


def test_a_relay_spelled_another_way_is_not_known_all_the_same():
    spelled = Device(port="COM9", firmware="LxveNode", connected=True)
    assert arm_gate.not_known(spelled)["words"] == NOT_READ


def state(ws):  # noqa: F811
    return ws.client.get("/api/safety-state").get_json()


@pytest.mark.parametrize(("behind", "words"), [("lxveos", NOT_SAID), ("", NOT_READ)])
def test_the_lamp_is_not_sure_of_a_connected_relay_until_its_far_board_says(ws, behind, words):  # noqa: F811
    _device, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", behind)
    ws.start()
    said = state(ws)
    assert (said["sure"], said["armed"]) == (False, True)
    assert [entry["words"] for entry in said["not_known"]] == [words]
    conn.emit("arm state: armed")
    said = state(ws)
    if behind:
        assert (said["sure"], said["not_known"]) == (True, [])
        assert [board["port"] for board in said["armed_boards"]] == ["COM9"]
    else:
        assert said["sure"] is False
