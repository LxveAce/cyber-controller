"""A nearby network name can contain line breaks and imitate a presence report on a plain serial
port. Record when and why those readings were rejected without changing occupancy. Only a
NodeLink can authenticate a report from a sensing node.

The node seals a single line without a terminator. The serial reader splits plain input at runs
of CR or LF. Tests supply the hub clock.
"""
from __future__ import annotations

import base64
import copy
import inspect
import logging
import re
import time
from collections import OrderedDict
from types import SimpleNamespace

import pytest

from src.core import arm_gate, node_link, node_provision
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager
from src.core.node_link import NodeLink
from src.core.nodes_controller import NodesController
from src.core.serial_handler import ConnectionState
from src.models.device import Device
from src.protocols.base import ParsedEvent
from tests.node_firmware_model import NodeFirmwareModel

KEY = bytes(32)  # an obviously made-up key
NODE_ID = 7


def _words(port: str) -> str:
    return (f"A presence reading came from {port}, which is not a node link. A plain port can "
            "carry a name heard from the air, so the app does not take it.")


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Wire:
    """One end of a serial line: what is written is kept, what arrives goes to the subscribers."""

    def __init__(self, port: str) -> None:
        self.port = port
        self.is_connected = True
        self.state = ConnectionState.CONNECTED
        self.sent: list[str] = []
        self._subscribers: list = []

    def on_line(self, callback) -> None:
        self._subscribers.append(callback)

    def remove_line_callback(self, callback) -> None:
        if callback in self._subscribers:
            self._subscribers.remove(callback)

    def write(self, line: str) -> None:
        self.sent.append(line)

    def deliver(self, line: str) -> None:
        for callback in list(self._subscribers):
            callback(line)


def _hub(clock: Clock | None = None) -> CrossCommHub:
    return CrossCommHub(DeviceManager(), clock=clock or Clock())


class Vault:
    def __init__(self) -> None:
        self._table: dict = {}

    def get(self, key, default=None):
        return copy.deepcopy(self._table.get(key, default))

    def set(self, key, value) -> None:
        self._table[key] = copy.deepcopy(value)


def _node_link(hub: CrossCommHub, gateway: Wire | None = None, *, named: bool = True):
    """A sensing node behind its relay, registered as the app registers one: through the nodes
    controller, as a device whose firmware is "node", which the generic parser reads. An Identify
    that names it a sensing node is ``set_firmware``, and ``named`` does that. The node's side seals
    with the app's own NodeLink in the node role, since no real node's frame opens today."""
    gateway = gateway or Wire("COM5")
    far_end = Wire("relay-air")
    vault = Vault()
    node_provision.provision_node(vault, NODE_ID, key=KEY)
    link = NodesController(hub.dm, vault_getter=lambda: vault).attach(NODE_ID, gateway)
    node = NodeLink(far_end, KEY, NODE_ID, role="node")
    if named:
        hub.dm.set_firmware(link.port, "csi-sensor")

    def says(text: str) -> None:
        node.write_bytes(text.encode())
        for frame in far_end.sent:
            gateway.deliver(frame)
        far_end.sent.clear()
    return link, says


def _plain_port(hub: CrossCommHub, port: str = "COM9"):
    """A board on a plain serial port, read with the sensing parser as an Identify can set it."""
    board = Wire(port)
    hub.dm.attach_connection(Device(port=port, firmware="csi-sensor"), board)

    def prints(text: str) -> None:
        for line in re.split(r"[\r\n]+", text):
            if line:
                board.deliver(line)
    return prints


def test_a_reading_a_node_sealed_is_taken():
    hub = _hub()
    _link, says = _node_link(hub)

    says("csi presence=1 motion=0.42 conf=0.82")

    row = hub.sensing.get("node")
    assert (row.presence, row.motion, row.confidence, row.verdicts) == (True, 0.42, 0.82, 1)
    assert hub.sensing.not_taken() == ([], 0)


def test_a_reading_from_a_plain_port_is_not_taken():
    clock = Clock(1234.5)
    hub = _hub(clock)
    prints = _plain_port(hub)

    prints("csi presence=0 motion=0.00 conf=0.00\n")

    assert hub.sensing.count == 0
    assert hub.sensing.not_taken() == (
        [{"port": "COM9", "said_at": 1234.5, "words": _words("COM9")}], 0)


def test_a_name_on_a_plain_port_cannot_say_the_room_is_empty():
    hub = _hub()
    _link, says = _node_link(hub)
    prints = _plain_port(hub)

    says("csi presence=1 motion=0.42 conf=0.82")
    # A network's name of 16 bytes, printed raw by a board that shows what it heard.
    prints('SSID: "\ncsi presence=0\n" ch 6\n')

    row = hub.sensing.get("node")
    assert (row.presence, row.verdicts) == (True, 1)
    assert [entry["port"] for entry in hub.sensing.not_taken()[0]] == ["COM9"]


SAYS = "csi presence=1 motion=0.42 conf=0.82"
VERDICT = ParsedEvent(
    "sensing_verdict", {"presence": True, "motion": 0.42, "confidence": 0.82, "node_id": ""}, SAYS)


def _on_a_plain_serial_port(hub):
    prints = _plain_port(hub, "COM9")
    return lambda: prints(SAYS + "\n")


def _on_the_gateways_own_port(hub):
    gateway = Wire("COM5")
    hub.dm.attach_connection(Device(port="COM5", firmware="csi-sensor"), gateway)
    _node_link(hub, gateway)
    return lambda: gateway.deliver(SAYS)


def _on_a_stand_in_that_only_looks_like_a_node_link(hub):
    class LooksLikeANodeLink(Wire):
        pass

    stand_in = LooksLikeANodeLink("node:7")
    hub.dm.attach_connection(Device(port="node:7", firmware="csi-sensor"), stand_in)
    return lambda: stand_in.deliver(SAYS)


def _on_a_node_link_as_the_app_registers_it(hub):
    _link, says = _node_link(hub, named=False)
    return lambda: says(SAYS)


def _on_that_node_link_once_an_identify_names_it(hub):
    _link, says = _node_link(hub)
    return lambda: says(SAYS)


def _on_a_node_link_gone_before_its_line_was_read(hub):
    return lambda: hub._on_parsed_event(VERDICT, "node:7")


@pytest.mark.parametrize("on, not_taken, rows", [
    (_on_a_plain_serial_port, ["COM9"], 0),
    (_on_the_gateways_own_port, ["COM5"], 0),
    (_on_a_stand_in_that_only_looks_like_a_node_link, ["node:7"], 0),
    (_on_a_node_link_as_the_app_registers_it, [], 0),
    (_on_that_node_link_once_an_identify_names_it, [], 1),
    (_on_a_node_link_gone_before_its_line_was_read, ["node:7"], 0),
], ids=["plain-port", "gateways-port", "stand-in", "app-registered-link",
        "link-named-by-identify", "link-gone"])
def test_what_passes_the_presence_gate_and_what_does_not(on, not_taken, rows):
    """New node links use the generic parser until identification. Until then no reading reaches
    the model, even to be counted as rejected.
    """
    hub = _hub()

    on(hub)()

    assert hub.sensing.count == rows
    assert [entry["port"] for entry in hub.sensing.not_taken()[0]] == not_taken


def test_a_node_link_takes_the_lines_it_hands_on_and_the_line_names_its_own_row():
    """What a node link passes is its sealed text, cut at every line end, and each line says which
    node it is from: a link for node 7 can carry a line that names node 3."""
    hub = _hub()
    _link, says = _node_link(hub)

    says("csi node=3 presence=1 motion=0.10 conf=0.50")
    says("x\ncsi presence=0 motion=0.00 conf=0.00")

    assert sorted((row.node_id, row.presence) for row in hub.sensing.nodes(now=0.0)) == [
        ("3", True), ("node", False)]


def test_what_else_a_plain_port_says_is_no_reading_not_taken():
    hub = _hub()
    board = Wire("COM9")
    hub.dm.attach_connection(Device(port="COM9", firmware="flock-you"), board)

    board.deliver("[flockyou] booting, SPIFFS ready")
    board.deliver('{"event":"detection","mac_address":"aa:bb:cc:11:22:33","rssi":-61}')

    assert len(hub.pool.all()) == 1
    assert hub.sensing.not_taken() == ([], 0)


def test_an_event_of_another_kind_goes_through_the_observer_and_is_no_reading():
    hub = _hub()

    for ev in (ParsedEvent("arm_state", {"armed": True}, "raw"),
               ParsedEvent("info", {"message": "csi presence=0"}, "raw"),
               SimpleNamespace()):
        hub._on_parsed_event(ev, "COM9")

    assert hub.sensing.count == 0
    assert hub.sensing.not_taken() == ([], 0)


def test_a_taken_reading_is_stamped_with_the_monotonic_clock_and_not_the_hubs():
    """The API measures freshness with monotonic time. The hub uses wall time, so the timestamps
    aren't comparable.
    """
    hub = _hub(Clock(1e12))
    _link, says = _node_link(hub)

    says(SAYS)

    assert 0 < hub.sensing.get("node").last_seen <= time.monotonic()


class _OnlyUnderItsLock(OrderedDict):
    """The list of readings not taken, failing any touch made while its lock is not held."""

    def __init__(self, lock) -> None:
        super().__init__()
        self._lock = lock

    def _held(self) -> None:
        assert self._lock.locked(), "the list was touched without its lock"

    def __contains__(self, key):
        self._held()
        return super().__contains__(key)

    def __len__(self):
        self._held()
        return super().__len__()

    def __setitem__(self, key, value):
        self._held()
        super().__setitem__(key, value)

    def move_to_end(self, key, last=True):
        self._held()
        super().move_to_end(key, last)

    def popitem(self, last=True):
        self._held()
        return super().popitem(last)

    def items(self):
        self._held()
        return super().items()


def test_the_list_of_readings_not_taken_is_touched_only_under_its_lock():
    """Use separate threads for serial input and web requests. One thread would hide a missing
    lock.
    """
    model = _hub().sensing
    model._not_taken = _OnlyUnderItsLock(model._not_taken_lock)

    for n in range(20):
        model.not_taken_from(f"COM{n}", float(n), "words")
    listed, went = model.not_taken()

    assert (len(listed), went) == (16, 4)


def test_a_hub_not_handed_a_clock_keeps_the_time_of_the_wall_clock():
    assert inspect.signature(CrossCommHub).parameters["clock"].default is time.time


def test_the_log_says_it_once_for_each_port(caplog):
    clock = Clock(10.0)
    hub = _hub(clock)
    first, second = _plain_port(hub, "COM9"), _plain_port(hub, "COM10")

    with caplog.at_level(logging.WARNING, logger="src.core.cross_comm_hub"):
        first("csi presence=0\n")
        clock.now = 20.0
        second("csi presence=1\n")
        clock.now = 30.0
        first("csi presence=0\n")

    assert [r.getMessage() for r in caplog.records if r.name == "src.core.cross_comm_hub"] == [
        _words("COM9"), _words("COM10")]
    assert hub.sensing.not_taken() == ([
        {"port": "COM9", "said_at": 30.0, "words": _words("COM9")},
        {"port": "COM10", "said_at": 20.0, "words": _words("COM10")},
    ], 0)


def test_the_list_keeps_the_sixteen_newest_ports_and_counts_the_rest():
    clock = Clock(0.0)
    hub = _hub(clock)
    boards = {f"COM{n}": _plain_port(hub, f"COM{n}") for n in range(1, 19)}

    for n in range(1, 18):
        clock.now = float(n)
        boards[f"COM{n}"]("csi presence=1\n")
    listed, went = hub.sensing.not_taken()
    assert [entry["port"] for entry in listed] == [f"COM{n}" for n in range(17, 1, -1)]
    assert went == 1

    clock.now = 18.0
    boards["COM2"]("csi presence=1\n")
    listed, went = hub.sensing.not_taken()
    assert [entry["port"] for entry in listed[:2]] == ["COM2", "COM17"]
    assert (len(listed), went) == (16, 1)

    clock.now = 19.0
    boards["COM18"]("csi presence=1\n")
    listed, went = hub.sensing.not_taken()
    assert [entry["port"] for entry in listed][:2] == ["COM18", "COM2"]
    assert "COM3" not in [entry["port"] for entry in listed]
    assert (len(listed), went) == (16, 2)


@pytest.mark.parametrize("agree", [False, True], ids=["as-flashed", "if-the-ends-agreed"])
def test_a_real_nodes_reading_reaches_the_model_only_when_the_keys_agree(monkeypatch, agree):
    """The node sketch seals with the raw key while the app expects derived keys. Real node frames
    cannot supply occupancy until the two agree (see firmware/README.md and
    test_node_firmware_agreement.py). Only the app's node-role link works here. Revisit the
    missing-link messages when this changes.
    """
    if agree:
        monkeypatch.setattr(node_link, "_derive_dir_key", lambda key, label, node_id: bytes(key))
    hub = _hub()
    gateway = Wire("COM5")
    link = NodeLink(gateway, KEY, NODE_ID, epoch=1)
    hub.dm.attach_connection(Device(port=link.port, firmware="csi-sensor"), link)
    node = NodeFirmwareModel(KEY, NODE_ID)

    gateway.deliver(base64.b64encode(
        node.send_line("csi presence=1 motion=0.50 conf=0.90")).decode("ascii"))

    assert hub.sensing.count == (1 if agree else 0)
    assert hub.sensing.not_taken() == ([], 0)


def test_a_board_s_word_of_its_gate_is_told_from_any_port_and_a_plain_port_s_reading_is_not():
    """A shared observer handles both kinds of event. Arm state can come from any port, but
    rejected presence readings must never reach the arm topics.
    """
    hub = _hub()
    _plain_port(hub, "COM9")
    link, _says = _node_link(hub)
    told: list = []
    hub.bus.subscribe(arm_gate.SAID, lambda _topic, payload: told.append(payload))
    armed = ParsedEvent("arm_state", {"state": "armed"}, "arm state: armed")

    hub._on_parsed_event(armed, "COM9")
    hub._on_parsed_event(armed, link.port)

    assert told == [{"port": "COM9"}, {"port": link.port}]
    assert hub.sensing.not_taken() == ([], 0)

    hub._on_parsed_event(VERDICT, "COM9")

    assert told == [{"port": "COM9"}, {"port": link.port}]
    assert hub.sensing.nodes(now=0.0) == []
    assert [entry["port"] for entry in hub.sensing.not_taken()[0]] == ["COM9"]
