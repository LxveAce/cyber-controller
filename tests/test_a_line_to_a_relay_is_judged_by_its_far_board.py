"""A line typed to an LxveNode goes on to the board behind it (lxvenode_main.c:71-75 of 5e38ac0).
When a person said what that board runs, a line that firmware's catalog has is judged as that
firmware judges it: its attack asks, as it does on that board connected directly, and its stop
goes without a question. Any other line, and every line to a node with nothing chosen, is judged
by the worst reading of every firmware's catalog. A board that is no node is judged as before.
Nothing here is refused that went before: this is the question and its label, never a block."""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import arm_gate, safety
from src.core.cross_comm import RoutingRule
from src.core.macro_recorder import Macro, MacroRecorder, MacroStep, macro_danger
from src.models.device import Device
from src.protocols import PROTOCOLS, get_protocol
from src.protocols.base import CommandInfo
from src.protocols.lxvenode import LxveNodeProtocol
from tests.ports import identified
from tests.test_relayed_firmware import rx, ws  # noqa: F401
from tests.test_web_send_gate import PROMPT_LINE, _see_ap
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

# LxveOS's catalog (src/protocols/lxveos.py): an attack that is labelled only there, and the stop
# that ends the portal, an exact entry that transmits nothing.
ATTACK = 'badble "STRING hi"'
STOP = "evilportal stop"
# The node's own command, which LxveOS's catalog does not have.
NODE_LINE = "tier lora"


@pytest.fixture
def relay(ws):  # noqa: F811
    """COM9, an LxveNode a person said relays an LxveOS board, and COM8, an LxveOS board
    connected directly. Gives the two stand-in connections."""
    _node, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    _direct, direct = ws.node("COM8", "lxveos")
    return conn, direct


def typed(ws, port, command, **extra):  # noqa: F811
    answer = ws.post("/api/command", {"port": port, "command": command, **extra})
    return answer.status_code, answer.get_json()


def test_an_attack_of_the_far_board_asks_as_it_does_on_that_board_connected_directly(ws, relay):  # noqa: F811
    conn, direct = relay
    ws.start()
    for port in ("COM9", "COM8"):
        status, body = typed(ws, port, ATTACK)
        assert (status, body["needs_confirm"], body["danger"]) == (403, True, "lab-only"), port
    assert conn.wire == direct.wire == []
    assert typed(ws, "COM9", ATTACK, confirm=True)[0] == 200
    assert conn.wire == [ATTACK + "\n"]


@pytest.mark.parametrize(("state", "words"), [
    ("safe", "last said it is not armed"),
    ("pending", "waiting for its arm code"),
    ("armed", "does not know whether this board is armed"),
    ("", "does not know whether this board is armed"),
])
def test_a_relay_consent_names_what_the_far_board_last_said(ws, relay, state, words):  # noqa: F811
    conn, direct = relay
    ws.start()
    for port in ("COM9", "COM8"):
        ws.dm.get_device(port).arm_state = state
    for port in ("COM9", "COM8"):
        status, body = typed(ws, port, ATTACK)
        assert status == 403
        assert body["arm_state"] == state
        assert words in body["label"]
        if port == "COM9":
            assert arm_gate.NOT_TAKEN_BEHIND in body["label"]
            if state == "armed":
                assert arm_gate.BEHIND_ARMED.format(port) in body["label"]
        else:
            assert arm_gate.NOT_TAKEN_BEHIND not in body["label"]
    assert conn.wire == direct.wire == []


def test_a_relay_without_a_chosen_arm_firmware_adds_no_arm_state(ws):  # noqa: F811
    _node, conn = ws.node()
    ws.start()
    status, body = typed(ws, "COM9", ATTACK)
    assert status == 403 and "arm_state" not in body
    assert conn.wire == []


@pytest.mark.parametrize("placement", ["before", "between", "after"])
@pytest.mark.parametrize("line", ["arm state: safe", PROMPT_LINE,
                                   "evil-portal stopped (0 credential(s) captured)"])
@pytest.mark.parametrize("end", [None, "\n", "\r\n", "\r"])
def test_a_name_with_a_far_board_line_does_not_lower_relay_consent(
        ws, placement, line, end):  # noqa: F811
    node, conn = ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    ws.start()
    conn.emit("arm state: armed")
    node.seen_running = ("the evil portal",)
    before = typed(ws, "COM9", ATTACK)[1]["label"]

    name = f"SSID {line} x" if end is None else f"SSID{end}{line}{end}x"
    frame = rx(f"  {name} -40dB WPA2_PSK aa:bb:cc:dd:ee:ff")
    prompt_at_line_start = line == PROMPT_LINE and end is not None
    if placement == "before":
        conn.emit(frame)
    conn._reply = ([frame] if placement == "between" else []) + [rx("arm state: armed")]
    assert typed(ws, "COM9", "arm status")[0] == (
        409 if prompt_at_line_start and placement == "before" else 200)
    conn._reply = []
    if placement == "after":
        conn.emit(frame)

    status, body = typed(ws, "COM9", ATTACK)
    assert node.arm_state == "armed"
    assert node.seen_running == ("the evil portal",)
    if prompt_at_line_start:
        assert status == 409
        assert ws.dm.gate("COM9") is not None
    else:
        assert status == 403
        assert body["arm_state"] == "armed"
        assert body["label"] == before


def test_the_far_board_s_stop_goes_without_a_question(ws, relay):  # noqa: F811
    conn, direct = relay
    ws.start()
    for port, wire in (("COM9", conn), ("COM8", direct)):
        assert typed(ws, port, STOP)[0] == 200, port
        assert wire.wire == [STOP + "\n"]


def test_a_line_the_far_board_s_catalog_lacks_is_judged_by_the_worst_reading(ws, relay):  # noqa: F811
    conn, _direct = relay
    ws.start()
    assert typed(ws, "COM9", NODE_LINE)[0] == 200
    status, body = typed(ws, "COM9", "jam 2.4")
    assert (status, body["danger"]) == (403, "illegal-tx")
    assert conn.wire == [NODE_LINE + "\n"]


def test_a_node_with_nothing_chosen_asks_for_the_attack_and_the_stop(ws):  # noqa: F811
    _node, conn = ws.node()
    ws.start()
    for line in (ATTACK, STOP):
        status, body = typed(ws, "COM9", line)
        assert (status, body["danger"]) == (403, "lab-only"), line
    assert conn.wire == []


def test_a_broadcast_to_a_relay_asks_for_the_far_board_s_attack(ws, relay):  # noqa: F811
    conn, _direct = relay
    ws.start()
    answer = ws.post("/api/broadcast", {"command": ATTACK, "ports": ["COM9"]})
    assert (answer.status_code, answer.get_json()["needs_confirm"]) == (403, True)
    assert ws.post("/api/broadcast", {"command": STOP, "ports": ["COM9"]}).status_code == 200
    assert conn.wire == [STOP + "\n"]


def test_a_rule_for_a_relay_asks_for_the_far_board_s_attack(ws, relay):  # noqa: F811
    ws.start(auto_router=ws.hub.router)
    rule = {"name": "r", "command_template": ATTACK, "device_port": "COM9", "cooldown": 0}
    answer = ws.post("/api/rules", rule)
    assert (answer.status_code, answer.get_json()["danger"]) == (403, "lab-only")
    assert ws.post("/api/rules", {**rule, "consent": True}).status_code == 201
    assert ws.client.get("/api/rules").get_json()[0]["offensive"] is True
    stop = {**rule, "name": "s", "command_template": STOP}
    assert ws.post("/api/rules", stop).status_code == 201


def test_a_rule_that_fires_at_a_relay_is_judged_by_the_far_board(ws, relay):  # noqa: F811
    conn, _direct = relay
    identified(ws.dm, "COM9")
    refused: list = []
    ws.bus.subscribe("route.refused", lambda _topic, payload: refused.append(payload))
    ws.hub.router.add_rule(RoutingRule(name="r", command_template=ATTACK, device_port="COM9",
                                       enabled=True, cooldown=0))
    _see_ap(ws)
    assert conn.wire == []
    assert [payload["rule"] for payload in refused] == ["r"]


def test_a_macro_for_a_relay_asks_for_the_far_board_s_attack(ws, relay, tmp_path):  # noqa: F811
    conn, _direct = relay
    recorder = MacroRecorder(macros_dir=tmp_path / "macros")
    recorder.save_macro(Macro(name="Recorded", steps=[MacroStep(command=ATTACK)]))
    ws.start(macro_recorder=recorder)
    answer = ws.post("/api/macros/run", {"name": "Recorded", "port": "COM9"})
    assert (answer.status_code, answer.get_json()["needs_confirm"]) == (403, True)
    assert conn.wire == []


def test_an_attack_sent_to_a_relay_of_an_armed_board_is_counted_as_one():
    node = Device(port="COM9", firmware="lxvenode", relayed_firmware="lxveos",
                  arm_state="armed", arm_state_since=0.0)
    arm_gate.note_sent(node, ATTACK, 5.0)
    assert node.attack_sent_at == 5.0


# -- the one function, for every firmware with a catalog -------------------------------------

def _catalogs() -> list[tuple[str, list[str]]]:
    named = []
    for name in sorted(PROTOCOLS):
        lines = [info.name for info in get_protocol(name).cached_commands()]
        if lines:
            named.append((name, lines))
    return named


CATALOGS = _catalogs()
TYPED = (ATTACK, STOP, NODE_LINE, "jam 2.4", "attack -t deauth", "scan", "")


def test_named_worst_catalog_reading_matches_an_unknown_relay_for_every_catalog_line():
    for _firmware, lines in CATALOGS:
        for line in lines:
            assert safety.worst_catalog_danger(line) == safety.command_danger(line, "lxvenode")


@pytest.mark.parametrize(("firmware", "lines"), CATALOGS, ids=[name for name, _ in CATALOGS])
def test_a_board_that_is_no_relay_is_judged_as_before_whatever_its_record_holds(
        firmware, lines):
    if firmware == "lxvenode":
        pytest.skip("an LxveNode is the relay")
    board = Device(port="COM7", firmware=firmware, relayed_firmware="lxveos")
    for line in (*lines, *TYPED):
        assert (safety.command_danger(line, board.firmware, board.relays)
                == safety.command_danger(line, firmware)), line


@pytest.mark.parametrize(("firmware", "lines"), CATALOGS, ids=[name for name, _ in CATALOGS])
def test_a_line_of_the_chosen_firmware_s_catalog_is_judged_as_on_that_board(firmware, lines):
    node = Device(port="COM9", firmware="lxvenode", relayed_firmware=firmware)
    for line in lines:
        assert (safety.command_danger(line, node.firmware, node.relays)
                == safety.command_danger(line, firmware)), line


def test_a_relay_spelled_another_way_is_still_a_relay():
    node = Device(port="COM9", firmware="LxveNode", relayed_firmware="lxveos")
    assert node.relays == "lxveos"
    assert safety.command_danger(ATTACK, node.firmware, node.relays) == "lab-only"


def test_a_line_the_far_board_s_catalog_lacks_keeps_the_node_s_own_label(monkeypatch):
    # No entry of the node's catalog has a label today, so one is given to it here.
    beam = CommandInfo("beam", "Node", "A command of the node's own", danger="lab-only")
    monkeypatch.setattr(LxveNodeProtocol, "cached_commands", lambda self: [beam])
    node = Device(port="COM9", firmware="lxvenode", relayed_firmware="lxveos")
    assert safety.command_danger("beam on", node.firmware, node.relays) == "lab-only"


# The far board's stop reads as safe on that board and as lab-only by the worst reading, so a
# gate that leaves the named firmware out asks for it.

def test_a_macro_of_the_far_board_s_stop_runs_without_a_question(ws, relay, tmp_path):  # noqa: F811
    recorder = MacroRecorder(macros_dir=tmp_path / "macros")
    recorder.save_macro(Macro(name="Stop", steps=[MacroStep(command=STOP)]))
    ws.start(macro_recorder=recorder)
    answer = ws.post("/api/macros/run", {"name": "Stop", "port": "COM9"})
    assert (answer.status_code, answer.get_json()["offensive"]) == (202, False)


def test_a_rule_of_the_far_board_s_stop_is_no_attack(ws, relay):  # noqa: F811
    ws.start(auto_router=ws.hub.router)
    rule = {"name": "s", "command_template": STOP, "device_port": "COM9", "cooldown": 0}
    assert ws.post("/api/rules", rule).status_code == 201
    assert ws.client.get("/api/rules").get_json()[0]["offensive"] is False


def test_a_rule_that_fires_the_far_board_s_stop_at_a_relay_writes_it(ws, relay):  # noqa: F811
    conn, _direct = relay
    identified(ws.dm, "COM9")
    refused: list = []
    ws.bus.subscribe("route.refused", lambda _topic, payload: refused.append(payload))
    ws.hub.router.add_rule(RoutingRule(name="s", command_template=STOP, device_port="COM9",
                                       enabled=True, cooldown=0))
    _see_ap(ws)
    assert (conn.wire, refused) == ([STOP + "\n"], [])


def test_the_far_board_s_stop_sent_to_an_armed_relay_is_not_counted_as_an_attack():
    node = Device(port="COM9", firmware="lxvenode", relayed_firmware="lxveos",
                  arm_state="armed", arm_state_since=0.0)
    arm_gate.note_sent(node, STOP, 5.0)
    assert node.attack_sent_at is None


def test_a_macro_of_the_far_board_s_stop_is_judged_safe_step_by_step():
    macro = Macro(name="m", steps=[MacroStep(command=STOP)])
    assert macro_danger(macro, "lxvenode", "lxveos") == ""


def test_a_macro_for_a_relay_is_judged_by_the_far_board_step_by_step():
    macro = Macro(name="m", steps=[MacroStep(command="scan"), MacroStep(command=ATTACK)])
    assert macro_danger(macro, "lxvenode", "lxveos") == "lab-only"
    assert macro_danger(macro, "lxvenode") == "lab-only"
