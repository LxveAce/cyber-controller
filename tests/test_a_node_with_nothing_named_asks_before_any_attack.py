"""With no far board named, confirmation uses the highest danger rating across all catalogs,
including the node's transmit minimum. A named firmware can decide only for commands in its
catalog. The rating can trigger a question but cannot block a send.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.core import safety
from src.core.cross_comm import RoutingRule
from src.models.device import Device
from src.protocols import PROTOCOLS, get_protocol
from tests.ports import identified
from tests.test_a_line_to_a_relay_is_judged_by_its_far_board import ATTACK, CATALOGS, TYPED, typed
from tests.test_relayed_firmware import ws  # noqa: F401
from tests.test_web_send_gate import _see_ap
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401

OTHERS = sorted(name for name in PROTOCOLS if name != "lxvenode")
LINES = sorted({line for _firmware, lines in CATALOGS for line in lines} | set(TYPED))


def worst(line: str) -> str:
    """The most dangerous reading of *line* by the catalog of any firmware but the node's."""
    return safety.worst_of(*(safety.command_danger(line, name) for name in OTHERS))


def test_an_attack_typed_to_a_node_with_nothing_named_asks(ws):  # noqa: F811
    _node, conn = ws.node()
    ws.start()
    status, body = typed(ws, "COM9", ATTACK)
    assert (status, body["needs_confirm"], body["danger"]) == (403, True, "lab-only")
    assert conn.wire == []
    assert typed(ws, "COM9", ATTACK, confirm=True)[0] == 200
    assert conn.wire == [ATTACK + "\n"]


def test_a_node_back_on_its_port_with_no_serial_number_asks_all_the_same(ws):  # noqa: F811
    ws.node()
    ws.hub.set_relayed_firmware("COM9", "lxveos")
    ws.dm.remove_device("COM9", gone=True)
    conn = ws.connect(Device(port="COM9", firmware="lxvenode", serial_number=""))
    ws.start()
    status, body = typed(ws, "COM9", ATTACK)
    assert (status, body["needs_confirm"]) == (403, True)
    assert conn.wire == []


def test_a_rule_that_fires_at_a_node_with_nothing_named_is_held_for_its_attack(ws):  # noqa: F811
    _node, conn = ws.node()
    identified(ws.dm, "COM9")
    refused: list = []
    ws.bus.subscribe("route.refused", lambda _topic, payload: refused.append(payload))
    ws.hub.router.add_rule(RoutingRule(name="r", command_template=ATTACK, device_port="COM9",
                                       enabled=True, cooldown=0))
    _see_ap(ws)
    assert conn.wire == []
    assert [payload["rule"] for payload in refused] == ["r"]


def test_a_node_spelled_another_way_with_nothing_named_asks_all_the_same():
    node = Device(port="COM9", firmware="LxveNode")
    assert safety.command_danger(ATTACK, node.firmware, node.relays) == "lab-only"


def test_every_line_to_a_node_with_nothing_named_reads_as_the_worst_of_every_catalog():
    node = Device(port="COM9", firmware="lxvenode")
    for line in LINES:
        assert safety.command_danger(line, node.firmware, node.relays) == worst(line), line


def test_a_line_the_named_firmware_lacks_reads_as_the_worst_of_every_catalog():
    node = Device(port="COM9", firmware="lxvenode", relayed_firmware="lxveos")
    lxveos = get_protocol("lxveos")
    lacked = [line for line in LINES if lxveos.command_info(line) is None]
    assert lacked
    for line in lacked:
        assert safety.command_danger(line, node.firmware, node.relays) == worst(line), line
