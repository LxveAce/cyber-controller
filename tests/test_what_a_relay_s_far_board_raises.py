"""What the board behind an LxveNode says that makes the app more careful reaches the lamp, read
by the firmware a person named: a portal started, a karma access point started, armed. Named
nothing, the lines are plain text and the lamp says it cannot read that board. A stop the app
did not ask for ends nothing. Naming the firmware sends nothing to any board. Lines are LxveOS's
as lxveos_cli.c of 3b1c401 prints them (:1881, :1967, :2007, :2027), the base passing each on
as it came, or in an rx frame."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import arm_gate
from src.models.device import Device
from src.protocols.lxvenode import LxveNodeProtocol
from tests.test_lxvenode_what_a_frame_may_do import relayed, rx
from tests.test_relayed_firmware import ROUTE, choose, ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

DASH = chr(0x2014)  # the firmware prints an em dash between the parts of these lines
PORTAL = f'evil-portal up: OPEN AP "Lab" {DASH} captive login at http://192.168.4.1/  (armed)'
KARMA = f'karma AP up as "Home" {DASH} captive login at http://192.168.4.1/ (armed)'
STOPPED = "evil-portal stopped (0 credential(s) captured)"
ARMED = "arm state: armed"
NOT_READ = ("COM9 is an LxveNode. The app does not know what the board behind it runs, so it "
            "cannot say whether that board is armed. Name that board's firmware if it is one the "
            "app knows. If it is not, or no board is behind the node, the app cannot say, and "
            "this stays.")


def framed(line: str, framing: str) -> str:
    return rx(line) if framing == "rx" else line


@pytest.mark.parametrize("framing", ["bare", "rx"])
@pytest.mark.parametrize(("line", "running"), [(PORTAL, "the evil portal"),
                                               (KARMA, "the karma access point")])
def test_a_start_behind_a_node_of_lxveos_reaches_the_lamp_with_its_stop_line(
        ws, line, running, framing):  # noqa: F811
    node, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    ws.start()
    conn.emit(framed(line, framing))
    assert node.seen_running == (running,)
    entry = arm_gate.not_known(node)
    assert (entry["why"], entry["what"]) == ("not_taken", [running])
    assert "Type evilportal stop in its terminal" in entry["words"]
    said = ws.client.get("/api/safety-state").get_json()
    assert (said["sure"], said["still_running"]) == (
        False, [{"port": "COM9", "what": [running]}])


@pytest.mark.parametrize("framing", ["bare", "rx"])
def test_armed_behind_a_node_of_lxveos_reaches_the_lamp(ws, framing):  # noqa: F811
    node, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    ws.start()
    conn.emit(framed(ARMED, framing))
    said = ws.client.get("/api/safety-state").get_json()
    assert (node.arm_state, said["armed_boards"][0]["port"]) == ("armed", "COM9")


@pytest.mark.parametrize("line", [PORTAL, KARMA, ARMED])
def test_with_nothing_named_a_start_is_plain_text_and_the_lamp_says_it_cannot_read(
        ws, line):  # noqa: F811
    node, conn = ws.node()
    ws.start()
    conn.emit(line)
    assert (node.seen_running, node.arm_state) == ((), "")
    said = ws.client.get("/api/safety-state").get_json()
    assert (said["sure"], [e["words"] for e in said["not_known"]]) == (False, [NOT_READ])


def test_a_stop_the_app_did_not_ask_for_ends_nothing_behind_a_node(ws):  # noqa: F811
    node, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    conn.emit(PORTAL)
    conn.emit(STOPPED)
    conn.emit(rx(STOPPED))
    assert node.seen_running == ("the evil portal",)


def test_naming_the_far_board_s_firmware_sends_nothing_to_any_board(ws):  # noqa: F811
    _node, conn = ws.node()
    _other, other = ws.node("COM8", "lxveos")
    for name in ("lxveos", "", "marauder", "lxveos"):
        ws.hub.set_relayed_firmware("COM9", name)
    for name in ("nosuch", "lxvenode"):
        with pytest.raises(ValueError):
            ws.hub.set_relayed_firmware("COM9", name)
    ws.start()
    for name in ("lxveos", "", "nosuch", "lxvenode"):
        choose(ws, {"port": "COM9", "firmware": name})
    assert conn.wire == other.wire == []


def test_a_node_spelled_another_way_reads_its_far_board_by_the_firmware_named(ws):  # noqa: F811
    node = Device(port="COM9", firmware="LxveNode", relayed_firmware="lxveos")
    ws.connect(node).emit(ARMED)
    assert node.arm_state == "armed"


# -- the cut of an rx frame, at its edges ------------------------------------------------------

def test_bytes_that_are_no_text_are_read_as_the_reader_reads_them():
    read = relayed("LXVENODE/1 rx payload=" + b"a\n\xffb".hex())
    assert read == ["a", b"\xffb".decode("utf-8", "replace")] == ["a", "\N{REPLACEMENT CHARACTER}b"]


def test_the_base_s_other_spelling_is_cut_alike():
    assert relayed("LXVENODE/1 rx payload=" + "a\r\nb".encode().hex()) == ["a", "b"]


def test_a_payload_as_long_as_a_line_is_cut_into_no_more_lines_than_the_reader_makes():
    # The reader takes at most 64 KiB in a line (serial_handler.py, _MAX_LINE_CHARS). A payload is
    # hex, two letters a byte, so such a line holds at most 32 KiB of text: no more lines than the
    # reader makes of those bytes printed by a board connected directly.
    text = "a\n" * 16_000
    line = rx(text)
    assert len(line) <= 64 * 1024
    assert len(LxveNodeProtocol().frames(line)) == text.count("\n") == 16_000
